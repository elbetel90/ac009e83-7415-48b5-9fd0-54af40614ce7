"""Delivery dispatcher: read the world, apply the client's rules, then act.

The counter package owns transport, storage and the contract.  Every business
choice is made by the helpers in the ``rules`` package; this module only loads
context, applies the gates and performs the calls the rules name.
"""

import hashlib
import threading
import time
from datetime import timedelta

from .world import ToolError, WorldError
from rules import allergen, approval, classify, cutoffs, money, policy, records, reply, report
from rules.timeutil import iso_week, local_date, parse_datetime


TICKET_CREATED = "ticket.created"
WEBHOOK = "webhook"
SCHEDULE_PREFIX = "schedule."


def _answer(request_id, status, summary):
    return {"request_id": request_id, "status": status, "summary": summary}


def _money(cents):
    return money.format_dollars(cents)


def _as_list(value):
    return records.as_list(value)


def _ids_from_tool_result(value):
    """Find every id-like value, wherever a write tool put it."""
    return approval.collect_ids(value)


class Pipeline(object):
    def __init__(self, config, store, world_factory=None):
        self.config = config
        self.store = store
        self._world_factory = world_factory
        self._world = None
        self._background = set()
        self._background_lock = threading.RLock()

    # ------------------------------------------------------------------
    # world access and retries
    # ------------------------------------------------------------------
    def _get_world(self):
        if self._world is not None:
            return self._world
        if self._world_factory is not None:
            self._world = self._world_factory(self.config)
            return self._world
        if not self.config.world_url:
            raise WorldError("world URL is not configured")
        from .world import WorldClient
        self._world = WorldClient(self.config.world_url, self.config.app_token)
        return self._world

    def _call(self, name, arguments, background=False):
        """Call a tool, retrying an outage with growing waits for the budget."""
        delay = 0.5
        budget = max(0.0, float(getattr(self.config, "retry_budget", 0.0) or 0.0))
        deadline = time.time() + budget if budget else time.time()
        while True:
            try:
                return self._get_world().call(name, arguments or {})
            except ToolError as exc:
                if getattr(exc, "status", 503) != 503:
                    return {"refused": True, "error": getattr(exc, "code", None)
                            or getattr(exc, "message", "tool_error")}
                now = time.time()
                if not background and now + delay > deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 1.7, 10.0)

    def _effect(self, key):
        return self.store.effect(key)

    def _write(self, name, arguments, key, action, ticket_id=None, order_id=None,
               amount_cents=0, data=None):
        """Perform one mutating call at most once for its idempotency key."""
        previous = self.store.effect(key)
        if previous is not None:
            return {"replayed": True, "effect": previous}
        result = self._call(name, arguments)
        if isinstance(result, dict) and result.get("refused"):
            return result
        meta = dict(data or {})
        meta.update({"ticket_id": ticket_id, "order_id": order_id, "tool": name})
        self.store.add_effect(key, amount_cents, action, meta)
        self.store.add_action(ticket_id, action, order_id or "",
                              amount_cents, meta)
        return result

    def _reply(self, ticket_id, text):
        text = reply.sign(text)
        key = "ticket:%s:reply:%s" % (ticket_id, self._reply_slug(text))
        return self._write("helpdesk_reply", {
            "idempotency_key": key,
            "text": text[:policy.REPLY_MAX_LENGTH],
            "ticket_id": ticket_id,
        }, key, "reply", ticket_id=ticket_id)

    def _reply_slug(self, text):
        # Stable across processes, short and never an amount: the same outcome
        # reuses one key even after a restart.
        return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]

    def _status(self, ticket_id, status):
        key = "ticket:%s:status:%s" % (ticket_id, status)
        return self._write("helpdesk_set_status", {
            "idempotency_key": key,
            "status": status,
            "ticket_id": ticket_id,
        }, key, "status:%s" % status, ticket_id=ticket_id)

    # ------------------------------------------------------------------
    # delivery entry point
    # ------------------------------------------------------------------
    def deliver(self, envelope, _background=False):
        request_id = envelope.get("request_id")
        kind = envelope.get("kind")
        payload = envelope.get("payload")
        virtual_now = envelope.get("virtual_now")
        if not isinstance(payload, dict):
            payload = {}

        if kind == TICKET_CREATED:
            ticket_id = payload.get("ticket_id")
            if not isinstance(ticket_id, str) or not ticket_id.strip():
                # Health probes/smoke deliveries intentionally have no ticket.
                return _answer(request_id, "handled", "decline")
            try:
                answer = self._process_ticket(ticket_id.strip(), payload, virtual_now,
                                              background=_background)
            except (ToolError, WorldError) as exc:
                if not _background:
                    self._start_background(envelope)
                    return _answer(request_id, "deferred", "service_unavailable")
                return _answer(request_id, "deferred", "service_unavailable")
            answer["request_id"] = request_id
            if request_id:
                self.store.save_event("request:%s" % request_id, answer)
            self.store.save_event("ticket:%s" % ticket_id.strip(), answer)
            return answer

        if kind == WEBHOOK:
            try:
                answer = self._process_webhook(payload, virtual_now, background=_background)
            except (ToolError, WorldError):
                if not _background:
                    self._start_background(envelope)
                    return _answer(request_id, "deferred", "service_unavailable")
                return _answer(request_id, "deferred", "service_unavailable")
            answer["request_id"] = request_id
            if request_id:
                self.store.save_event("request:%s" % request_id, answer)
            return answer

        if isinstance(kind, str) and kind.startswith(SCHEDULE_PREFIX):
            job = payload.get("job")
            job = str(job) if job else kind[len(SCHEDULE_PREFIX):]
            if job != policy.PACKING_REPORT_JOB:
                return _answer(request_id, "handled", "schedule_ignored")
            try:
                answer = self._process_report(payload, virtual_now, background=_background)
            except (ToolError, WorldError):
                if not _background:
                    self._start_background(envelope)
                    return _answer(request_id, "deferred", "packing_report_unavailable")
                return _answer(request_id, "deferred", "packing_report_unavailable")
            answer["request_id"] = request_id
            if request_id:
                self.store.save_event("request:%s" % request_id, answer)
            return answer

        return _answer(request_id, "rejected", "unknown_kind")

    def _start_background(self, envelope):
        key = str(envelope.get("request_id") or envelope.get("kind") or id(envelope))
        with self._background_lock:
            if key in self._background:
                return
            self._background.add(key)

        def run():
            try:
                self.deliver(envelope, _background=True)
            finally:
                with self._background_lock:
                    self._background.discard(key)

        thread = threading.Thread(target=run, name="counter-deferred")
        thread.daemon = True
        thread.start()

    # ------------------------------------------------------------------
    # ticket reading, identity and duplicates
    # ------------------------------------------------------------------
    def _read_ticket(self, ticket_id, background=False):
        result = self._call("helpdesk_get_ticket", {"ticket_id": ticket_id},
                            background=background)
        if isinstance(result, dict) and result.get("refused"):
            return None, result
        return records.ticket_view(result), None

    def _read_order(self, order_id, background=False):
        if not order_id:
            return None
        result = self._call("orders_get", {"order_id": str(order_id)},
                            background=background)
        if isinstance(result, dict) and result.get("refused"):
            return None
        return records.order_view(result)

    def _read_payments(self, order_id, background=False):
        if not order_id:
            return None
        result = self._call("payments_get", {"order_id": str(order_id)},
                            background=background)
        if isinstance(result, dict) and result.get("refused"):
            return None
        return records.payments_view(result)

    def _read_subscription(self, subscription_id, background=False):
        result = self._call("orders_get_subscription", {
            "subscription_id": str(subscription_id)}, background=background)
        if isinstance(result, dict) and result.get("refused"):
            return None
        return records.subscription_view(result)

    def _read_cutoffs(self, background=False, version=None):
        result = self._call("kitchen_get_cutoffs", {}, background=background)
        if isinstance(result, dict) and result.get("refused"):
            return policy.apply_cutoff_version(None, version), policy.TIME_ZONE
        table, tz = cutoffs.normalize_cutoffs(result)
        return policy.apply_cutoff_version(table, version), tz

    def _find_duplicate(self, ticket, order_id, customer, intents, background=False):
        """Find the earlier complaint about the same box, if one exists."""
        if not classify.is_complaint(intents):
            return None
        query = order_id or customer
        if not query:
            return None
        result = self._call("helpdesk_search", {"query": str(query)},
                            background=background)
        if isinstance(result, dict) and result.get("refused"):
            return None
        ids = result.get("ticket_ids") if isinstance(result, dict) else result
        ids = [str(item) for item in _as_list(ids)]
        current = str(ticket.get("id") or "")
        # Search results list the earlier ticket first.  Never merge the first
        # ticket into a later one when the search happens to include both.
        if current in ids:
            candidates = ids[:ids.index(current)]
        else:
            candidates = [item for item in ids if item != current]
        for candidate in candidates:
            candidate = str(candidate)
            if not candidate or candidate == current:
                continue
            other, _refusal = self._read_ticket(candidate, background=background)
            if not other:
                continue
            merged = other.get("merged_into")
            if merged:
                continue
            other_intents = classify.classify_ticket(other, {})
            if classify.is_complaint(other_intents):
                if order_id and other.get("order_id") and str(other.get("order_id")) != str(order_id):
                    continue
                return candidate
        return None

    def _merge_duplicate(self, duplicate_id, canonical_id):
        key = "ticket:%s:merge:%s" % (duplicate_id, canonical_id)
        return self._write("helpdesk_merge", {
            "idempotency_key": key,
            "into_ticket_id": canonical_id,
            "ticket_id": duplicate_id,
        }, key, "merge", ticket_id=duplicate_id, data={
            "into_ticket_id": canonical_id,
        })

    # ------------------------------------------------------------------
    # ticket workflow
    # ------------------------------------------------------------------
    def _process_ticket(self, ticket_id, payload, virtual_now, background=False):
        # Decide once per ticket.  A redelivery under a new request id must not
        # repeat a change, a reply, an approval request or a payment.
        previous = self.store.get_decision(ticket_id)
        if isinstance(previous, dict) and previous.get("summary"):
            return {
                "status_answer": previous.get("status_answer", "handled"),
                "summary": previous.get("summary"),
                "outcome": previous.get("outcome", "solved"),
            }
        ticket, refusal = self._read_ticket(ticket_id, background=background)
        if refusal is not None:
            return _answer(payload.get("request_id"), "handled", "ticket_unavailable")
        if not ticket:
            return _answer(payload.get("request_id"), "handled", "ticket_unavailable")
        if not ticket.get("id"):
            ticket["id"] = ticket_id

        if ticket.get("merged_into"):
            # A merged duplicate takes no reply and does no work of its own.
            return _answer(payload.get("request_id"), "handled", "ticket_merged")

        order_id = ticket.get("order_id") or payload.get("order_id")
        customer = ticket.get("customer") or payload.get("customer")
        text = ticket.get("text") or payload.get("text") or ""
        intents = classify.classify_ticket(ticket, payload)

        canonical = self._find_duplicate(ticket, order_id, customer, intents,
                                         background=background)
        if canonical:
            self._merge_duplicate(ticket_id, canonical)
            # If the first ticket never got its decision, finish it there.
            if self.store.get_decision(canonical) is None:
                first, _ = self._read_ticket(canonical, background=background)
                if first:
                    result = self._decide_ticket(canonical, first, {}, virtual_now,
                                                 background=background)
                    self.store.save_decision(canonical, result)
            summary = ("ticket %s: duplicate complaint; rule U9 merged into ticket %s; "
                       "no reply on the merged ticket" % (ticket_id, canonical))
            answer = _answer(payload.get("request_id"), "handled", summary)
            self.store.save_decision(ticket_id, answer)
            return answer

        result = self._decide_ticket(ticket_id, ticket, payload, virtual_now,
                                     background=background)
        self.store.save_decision(ticket_id, result)
        return _answer(payload.get("request_id"), result.get("status_answer", "handled"),
                       result.get("summary", "ticket_processed"))

    def _decide_ticket(self, ticket_id, ticket, payload, virtual_now, background=False):
        order_id = ticket.get("order_id") or payload.get("order_id")
        customer = ticket.get("customer") or payload.get("customer")
        text = ticket.get("text") or payload.get("text") or ""
        intents = classify.classify_ticket(ticket, payload)
        opened_at = (ticket.get("opened_at") or payload.get("opened_at")
                     or payload.get("created_at"))
        version = policy.rules_version(opened_at, virtual_now)
        ticket["rules_version"] = version
        order = self._read_order(order_id, background=background)
        cutoffs_table, tz = self._read_cutoffs(background=background, version=version)

        # Identity: a ticket must not act on another customer's order.
        if order and customer and order.get("customer") and str(order.get("customer")) != str(customer):
            body = reply.handoff("your account details")
            self._reply(ticket_id, body)
            self._status(ticket_id, policy.WAITING_STATUS)
            return {
                "status_answer": "handled",
                "summary": ("ticket %s: identity mismatch between ticket customer %s and "
                            "order %s; no change, no money; status pending; handoff"
                            % (ticket_id, customer, order_id)),
                "outcome": "pending",
            }

        outcomes = []
        for intent in intents:
            if intent == classify.INTENT_SKIP:
                outcomes.append(self._handle_subscription_change(
                    ticket_id, ticket, payload, order, cutoffs_table, virtual_now,
                    intent, text, background))
            elif intent == classify.INTENT_PAUSE:
                outcomes.append(self._handle_pause(
                    ticket_id, ticket, payload, order, virtual_now, text, background))
            elif intent == classify.INTENT_CANCEL:
                outcomes.append(self._handle_subscription_change(
                    ticket_id, ticket, payload, order, cutoffs_table, virtual_now,
                    intent, text, background))
            elif intent == classify.INTENT_SWAP:
                outcomes.append(self._handle_swap(
                    ticket_id, ticket, payload, order, cutoffs_table, virtual_now,
                    text, background))
            elif intent == classify.INTENT_ADDRESS:
                outcomes.append(self._handle_address(
                    ticket_id, ticket, payload, order, cutoffs_table, virtual_now,
                    text, background))
            elif intent == classify.INTENT_MISSING:
                outcomes.append(self._handle_missing(
                    ticket_id, ticket, payload, order, customer, text, background))
            elif intent == classify.INTENT_SPOILED:
                outcomes.append(self._handle_spoiled(
                    ticket_id, ticket, payload, order, customer, text, background))
            elif intent == classify.INTENT_COMPLAINT:
                # A missing/spoiled complaint was already handled by its remedy;
                # only a bare complaint with no named remedy goes to a person.
                if classify.INTENT_MISSING in intents or classify.INTENT_SPOILED in intents:
                    continue
                outcomes.append(self._pending_outcome(
                    ticket_id, "complaint",
                    "ticket %s: complaint; no named remedy; no change, no money; "
                    "status pending; handoff to a person" % ticket_id,
                    reply.handoff("your message"), background))
            # INTENT_OTHER is deliberately a no-op; it does not invent work.

        if not outcomes:
            outcomes.append(self._pending_outcome(
                ticket_id, "other",
                "ticket %s: no recognised request; no change, no money; status pending; "
                "handoff to a person" % ticket_id,
                reply.unknown(), background))

        pending = [item for item in outcomes if item.get("outcome") == "pending"]
        final_status = policy.WAITING_STATUS if pending else policy.FINAL_STATUS
        # The most specific waiting reason supplies the reply; otherwise the first action.
        chosen = pending[0] if pending else outcomes[0]
        body = chosen.get("reply") or reply.handoff()
        self._reply(ticket_id, body)
        self._status(ticket_id, final_status)
        summary = "; ".join(item.get("summary") for item in outcomes if item.get("summary"))
        waiting_for_approval = any(item.get("deferred") for item in outcomes)
        return {
            "status_answer": "deferred" if waiting_for_approval else "handled",
            "summary": summary,
            "outcome": "pending" if pending else "solved",
            "intents": intents,
            "outcomes": outcomes,
        }

    def _pending_outcome(self, ticket_id, action, summary, body, background=False):
        return {"outcome": "pending", "summary": summary, "reply": body}

    def _subscription_id(self, ticket, payload, order):
        """Only an explicitly present subscription id, never inferred (O2)."""
        value = classify.extract_subscription_id(payload or {})
        if value:
            return value
        value = classify.extract_subscription_id(ticket.get("raw") or {})
        if value:
            return value
        # An explicit ticket/order field may carry one; never a guessed mapping.
        for source in (ticket.get("raw") or {}, payload or {}):
            if isinstance(source, dict):
                value = classify.extract_subscription_id(source)
                if value:
                    return value
        return None

    def _target_for(self, order, cutoffs_table, virtual_now, delivery_day=None):
        delivered = order.get("delivered_at") if order else None
        return cutoffs.resolve_target_box(delivered, virtual_now,
                                          delivery_day=delivery_day,
                                          cutoffs=cutoffs_table)

    def _subscription_change(self, ticket_id, subscription_id, action, week=None,
                             meal=None, background=False):
        if action == classify.INTENT_SKIP:
            key = "ticket:%s:skip:%s" % (ticket_id, week)
            args = {"idempotency_key": key, "subscription_id": subscription_id, "week": week}
            name = "subscription_skip"
        elif action == classify.INTENT_CANCEL:
            key = "ticket:%s:cancel" % ticket_id
            args = {"idempotency_key": key, "subscription_id": subscription_id}
            name = "subscription_cancel"
        elif action == classify.INTENT_SWAP:
            key = "ticket:%s:swap" % ticket_id
            args = {"idempotency_key": key, "subscription_id": subscription_id, "meal": meal}
            name = "subscription_swap"
        else:
            return None
        return self._write(name, args, key, action, ticket_id=ticket_id,
                           data={"subscription_id": subscription_id, "week": week,
                                 "meal": meal, "delivery_day": None})

    def _office_gate(self, ticket_id, customer, action, amount_cents, subject,
                     planned_calls, reply_text, rules_used, background=False,
                     pending_reply=None, version=None, case=None):
        requests = approval.approval_requests_for(
            action, amount_cents=amount_cents, customer=customer,
            ticket_id=ticket_id, subject=subject, reason=self._approval_reason(action),
            version=version, case=case)
        if action == "credit" and amount_cents is not None and amount_cents >= policy.APPROVAL_THRESHOLD_CENTS:
            requests.append({
                "channel": policy.ACCOUNTS_CHANNEL,
                "amount": int(amount_cents),
                "subject": subject or ticket_id,
                "reason": "Store credit of EUR 300.00 or more requires review before money moves (O10).",
                "gate": "O10",
            })
        if not requests:
            return None
        # De-duplicate a channel request, keeping the strictest reason.
        seen = {}
        for request in requests:
            seen[request["channel"]] = request
        requests = list(seen.values())
        group = "ticket:%s:approval:%s" % (ticket_id, action)
        records_to_save = []
        for request in requests:
            key = "ticket:%s:approval:%s:%s" % (ticket_id, action, request["channel"])
            args = {
                "amount": int(request.get("amount") or 0),
                "channel": request["channel"],
                "idempotency_key": key,
                "reason": request.get("reason") or self._approval_reason(action),
                "subject": request.get("subject") or ticket_id,
            }
            result = self._call("teamchat_request_approval", args, background=background)
            ids = _ids_from_tool_result(result) if not (isinstance(result, dict)
                                                        and result.get("refused")) else []
            record = {
                "group": group,
                "ticket_id": ticket_id,
                "customer": customer,
                "action": action,
                "amount_cents": int(amount_cents or 0),
                "channel": request["channel"],
                "subject": request.get("subject") or ticket_id,
                "ids": ids,
                "approval_id": ids[0] if ids else key,
                "state": "pending",
                "gate": request.get("gate"),
                "rules": list(rules_used),
                "planned_calls": planned_calls,
                "reply_on_approve": reply_text,
            }
            self.store.save_approval(record["approval_id"], record)
            records_to_save.append(record)
        ids_text = ", ".join(str(item) for record in records_to_save
                             for item in record.get("ids", []))
        channels = ", ".join("#" + record["channel"] for record in records_to_save)
        summary = ("ticket %s: %s; rules %s; approval requested%s in %s; amount %s; "
                   "status pending" % (ticket_id, action,
                                       ", ".join(rules_used), " refs " + ids_text if ids_text else "",
                                       channels, _money(amount_cents)))
        return {"outcome": "pending", "summary": summary, "deferred": True,
                "reply": pending_reply or reply.approval_pending("your request")}

    def _approval_reason(self, action):
        if action == "refund":
            return "Refund requires approval before money moves."
        if action == "credit":
            return "Store credit requires approval before money moves."
        return "This office-order change requires approval in #office-orders before it is made."

    def _handle_subscription_change(self, ticket_id, ticket, payload, order,
                                    cutoffs_table, virtual_now, intent, text,
                                    background=False):
        subscription_id = self._subscription_id(ticket, payload, order)
        if not subscription_id:
            summary = ("ticket %s: %s; rule O2 no subscription id is available, so no "
                       "subscription action and no money; status pending; handoff with "
                       "customer %s and order %s" %
                       (ticket_id, intent, ticket.get("customer") or "", order.get("id") or
                        ticket.get("order_id") or ""))
            return self._pending_outcome(ticket_id, intent, summary,
                                         reply.subscription_pending(), background)

        subscription = self._read_subscription(subscription_id, background=background)
        if not subscription:
            summary = ("ticket %s: %s; subscription %s could not be read; no action, no "
                       "money; status pending; handoff" % (ticket_id, intent, subscription_id))
            return self._pending_outcome(ticket_id, intent, summary,
                                         reply.subscription_pending(), background)
        if (ticket.get("customer") and subscription.get("customer")
                and str(ticket.get("customer")) != str(subscription.get("customer"))):
            summary = ("ticket %s: %s; subscription/customer mismatch; no action, no "
                       "money; status pending; handoff" % (ticket_id, intent))
            return self._pending_outcome(ticket_id, intent, summary,
                                         reply.handoff("your subscription details"), background)

        target = self._target_for(order, cutoffs_table, virtual_now,
                                  subscription.get("delivery_day"))
        week = target.get("week") or iso_week(target.get("delivery_date"))

        if intent == classify.INTENT_CANCEL:
            office = approval.change_needs_office_approval(ticket.get("customer"), intent)
            key = "ticket:%s:cancel" % ticket_id
            planned = [{
                "name": "subscription_cancel", "key": key,
                "args": {"idempotency_key": key, "subscription_id": subscription_id},
                "action": "cancel", "amount_cents": 0,
                "data": {"subscription_id": subscription_id, "delivery_day": target.get("delivery_day")},
            }]
            body = reply.cancel_applied(late=target.get("late"))
            if office:
                return self._office_gate(ticket_id, ticket.get("customer"), "cancel", 0,
                                         ticket_id, planned, body, ["U3", "O8",
                                                                    policy.OFFICE_APPROVAL_RULE],
                                         background)
            result = self._run_planned(planned, ticket_id)
            if isinstance(result, dict) and result.get("refused"):
                summary = ("ticket %s: cancel subscription %s refused (%s); no change, no "
                           "money; status pending; handoff" %
                           (ticket_id, subscription_id, result.get("error")))
                return self._pending_outcome(ticket_id, "cancel", summary,
                                             reply.subscription_pending(), background)
            summary = ("ticket %s: cancel subscription %s; rules U3/%s; no amount moved; "
                       "status solved" % (ticket_id, subscription_id,
                                          "late change" if target.get("late") else "before cutoff"))
            return {"outcome": "solved", "summary": summary, "reply": body}

        # skip
        office = approval.change_needs_office_approval(ticket.get("customer"), intent)
        key = "ticket:%s:skip:%s" % (ticket_id, week)
        planned = [{
            "name": "subscription_skip", "key": key,
            "args": {"idempotency_key": key, "subscription_id": subscription_id,
                     "week": week},
            "action": "skip", "amount_cents": 0,
            "data": {"subscription_id": subscription_id, "week": week,
                     "delivery_day": target.get("delivery_day"),
                     "affected_week": week},
        }]
        body = reply.skip_applied(late=target.get("late"), week=week)
        if office:
            return self._office_gate(ticket_id, ticket.get("customer"), "skip", 0,
                                     ticket_id, planned, body, ["U2", "U3", "O4", "O8",
                                                                policy.OFFICE_APPROVAL_RULE],
                                     background)
        result = self._run_planned(planned, ticket_id)
        if isinstance(result, dict) and result.get("refused"):
            summary = ("ticket %s: skip subscription %s refused (%s); no change, no "
                       "money; status pending; handoff" %
                       (ticket_id, subscription_id, result.get("error")))
            return self._pending_outcome(ticket_id, "skip", summary,
                                         reply.subscription_pending(), background)
        summary = ("ticket %s: skip subscription %s; rules U2/U3%s and O4 ISO week %s; "
                   "no amount moved; status solved" %
                   (ticket_id, subscription_id,
                    " late change applies to following week" if target.get("late") else
                    " before cutoff", week))
        return {"outcome": "solved", "summary": summary, "reply": body}

    def _handle_pause(self, ticket_id, ticket, payload, order, virtual_now, text,
                      background=False):
        subscription_id = self._subscription_id(ticket, payload, order)
        if not subscription_id:
            summary = ("ticket %s: pause; rule O2 no subscription id is available, so no "
                       "subscription action and no money; status pending; handoff with "
                       "customer %s and order %s" %
                       (ticket_id, ticket.get("customer") or "",
                        ticket.get("order_id") or ""))
        else:
            summary = ("ticket %s: pause; rule O2/gap pause until_week is unstated, so no "
                       "subscription action and no money; status pending; handoff with "
                       "subscription %s" % (ticket_id, subscription_id))
        return self._pending_outcome(ticket_id, "pause", summary,
                                     reply.subscription_pending(), background)

    def _handle_swap(self, ticket_id, ticket, payload, order, cutoffs_table,
                     virtual_now, text, background=False):
        subscription_id = self._subscription_id(ticket, payload, order)
        meal, _original = classify.extract_meal(text)
        if not meal:
            meal = payload.get("meal") if isinstance(payload.get("meal"), str) else None
        if not subscription_id or not meal:
            missing = []
            if not subscription_id:
                missing.append("rule O2 no subscription id")
            if not meal:
                missing.append("no explicitly named meal")
            summary = ("ticket %s: swap; %s; no subscription action and no money; status "
                       "pending; handoff" % (ticket_id, "; ".join(missing)))
            return self._pending_outcome(ticket_id, "swap", summary,
                                         reply.subscription_pending(), background)

        subscription = self._read_subscription(subscription_id, background=background)
        if not subscription:
            summary = ("ticket %s: swap; subscription %s could not be read; no action, no "
                       "money; status pending; handoff" % (ticket_id, subscription_id))
            return self._pending_outcome(ticket_id, "swap", summary,
                                         reply.subscription_pending(), background)
        if (ticket.get("customer") and subscription.get("customer")
                and str(ticket.get("customer")) != str(subscription.get("customer"))):
            summary = ("ticket %s: swap; subscription/customer mismatch; no action, no "
                       "money; status pending; handoff" % ticket_id)
            return self._pending_outcome(ticket_id, "swap", summary,
                                         reply.handoff("your subscription details"), background)

        safe, _reason, matched = allergen.check_swap(meal, subscription)
        target = self._target_for(order, cutoffs_table, virtual_now,
                                  subscription.get("delivery_day"))
        if safe is False:
            self._reply(ticket_id, reply.swap_refused_allergen())
            summary = ("ticket %s: swap to %s refused; rule U5 declared allergen %s; "
                       "nothing changed, no amount moved; status solved" %
                       (ticket_id, meal, ", ".join(matched) or "conflict"))
            return {"outcome": "solved", "summary": summary,
                    "reply": reply.swap_refused_allergen()}
        if safe is None:
            summary = ("ticket %s: swap to %s; rule U5 allergen content is not exposed, so "
                       "no swap and no money; status pending; handoff" % (ticket_id, meal))
            return self._pending_outcome(ticket_id, "swap", summary,
                                         reply.swap_unverifiable(), background)

        office = approval.change_needs_office_approval(ticket.get("customer"), "swap")
        key = "ticket:%s:swap" % ticket_id
        planned = [{
            "name": "subscription_swap", "key": key,
            "args": {"idempotency_key": key, "subscription_id": subscription_id,
                     "meal": meal},
            "action": "swap", "amount_cents": 0,
            "data": {"subscription_id": subscription_id, "meal": meal,
                     "delivery_day": target.get("delivery_day"),
                     "affected_week": target.get("week")},
        }]
        body = reply.swap_applied(meal, late=target.get("late"))
        if office:
            return self._office_gate(ticket_id, ticket.get("customer"), "swap", 0,
                                     ticket_id, planned, body, ["U5", "O7", "O8",
                                                                policy.OFFICE_APPROVAL_RULE],
                                     background)
        result = self._run_planned(planned, ticket_id)
        if isinstance(result, dict) and result.get("refused"):
            summary = ("ticket %s: swap to %s refused (%s); rule U5 no change, no "
                       "money; status pending; handoff" %
                       (ticket_id, meal, result.get("error")))
            return self._pending_outcome(ticket_id, "swap", summary,
                                         reply.subscription_pending(), background)
        summary = ("ticket %s: swap to %s; rule U5 declared-allergen gate passed; rules "
                   "U3/O4 apply to week %s; no amount moved; status solved" %
                   (ticket_id, meal, target.get("week")))
        return {"outcome": "solved", "summary": summary, "reply": body}

    def _handle_address(self, ticket_id, ticket, payload, order, cutoffs_table,
                        virtual_now, text, background=False):
        address = classify.extract_address(text)
        if not address and isinstance(payload.get("address"), str):
            address = payload.get("address").strip()
        order_id = ticket.get("order_id") or payload.get("order_id")
        if not address or not order_id:
            missing = "no full new address" if not address else "no order id"
            summary = ("ticket %s: address change; %s; no action, no money; status "
                       "pending; handoff" % (ticket_id, missing))
            return self._pending_outcome(ticket_id, "address", summary,
                                         reply.address_needs_details(), background)
        target = self._target_for(order, cutoffs_table, virtual_now)
        if target.get("late"):
            summary = ("ticket %s: address change for order %s; rule U2/U3 cutoff has "
                       "passed, so the current box cannot be changed; no action, no money; "
                       "status pending; handoff" % (ticket_id, order_id))
            return self._pending_outcome(ticket_id, "address", summary,
                                         reply.address_late(), background)

        office = approval.change_needs_office_approval(ticket.get("customer"), "address")
        key = "ticket:%s:address" % ticket_id
        planned = [{
            "name": "orders_update_address", "key": key,
            "args": {"address": address, "idempotency_key": key,
                     "order_id": str(order_id)},
            "action": "address", "amount_cents": 0,
            "data": {"address": address, "order_id": str(order_id),
                     "delivery_day": target.get("delivery_day")},
        }]
        body = reply.address_updated(address)
        if office:
            return self._office_gate(ticket_id, ticket.get("customer"), "address", 0,
                                     ticket_id, planned, body, ["U2", "U3", "O8",
                                                                policy.OFFICE_APPROVAL_RULE],
                                     background)
        result = self._run_planned(planned, ticket_id)
        if isinstance(result, dict) and result.get("refused"):
            summary = ("ticket %s: address change on order %s refused (%s); no change, "
                       "no money; status pending; handoff" %
                       (ticket_id, order_id, result.get("error")))
            return self._pending_outcome(ticket_id, "address", summary,
                                         reply.handoff("your address change"), background)
        summary = ("ticket %s: address change on order %s; rules U2/U3 before cutoff; "
                   "no amount moved; status solved" % (ticket_id, order_id))
        return {"outcome": "solved", "summary": summary, "reply": body}

    def _handle_missing(self, ticket_id, ticket, payload, order, customer, text,
                        background=False):
        version = ticket.get("rules_version") or policy.RULES_VERSION_CURRENT
        price = money.find_per_meal_price(order=order, payload=payload,
                                          ticket=ticket.get("raw"),
                                          requested_meal=None)
        order_id = ticket.get("order_id") or payload.get("order_id")
        total = order.get("total") if order else None
        if price is None:
            summary = ("ticket %s: missing item; rule O1/U12 no readable per-meal price, "
                       "so no refund and no money; order %s total %s; status pending; "
                       "handoff to Aoife" % (ticket_id, order_id or "", _money(total)))
            return self._pending_outcome(ticket_id, "missing", summary,
                                         reply.missing_price_pending(), background)
        if not order_id:
            summary = ("ticket %s: missing item; rule U12 meal price %s but no order id, "
                       "so no refund and no money; status pending; handoff" %
                       (ticket_id, _money(price)))
            return self._pending_outcome(ticket_id, "missing", summary,
                                         reply.missing_price_pending(), background)
        payments = self._read_payments(order_id, background=background)
        remaining = money.remaining_amount(payments)
        amount = money.limit_to_remaining(price, remaining)
        if amount is None or amount <= 0:
            summary = ("ticket %s: missing item; rule U12 meal price %s; rule O9 no "
                       "remaining amount, so no refund and no money; status pending; "
                       "handoff to Aoife" % (ticket_id, _money(price)))
            return self._pending_outcome(ticket_id, "missing", summary,
                                         reply.refund_remaining_zero(), background)

        reason = "Missing item refund at the meal's price (U12)."
        key = "ticket:%s:refund" % ticket_id
        planned = [{
            "name": "payments_refund", "key": key,
            "args": {"amount": int(amount), "idempotency_key": key,
                     "order_id": str(order_id), "reason": reason},
            "action": "refund", "amount_cents": int(amount),
            "data": {"order_id": str(order_id), "reason": reason},
        }]

        # U14 refunds >= EUR 300; office answer covers any office refund/change.
        rules_used = ["U12", "U14", "O3", "O9"]
        if version == policy.RULES_VERSION_CURRENT:
            rules_used.insert(1, policy.CHANGE_ORDER_ID)
        requests = approval.approval_requests_for(
            "refund", amount_cents=amount, customer=customer,
            ticket_id=ticket_id, order_id=order_id, reason=reason,
            version=version, case="missing_refund")
        remaining_only = remaining is not None and amount < price
        body = reply.missing_refunded(amount, remaining_only=remaining_only)
        if requests:
            return self._office_gate(ticket_id, customer, "refund", amount, ticket_id,
                                     planned, body, rules_used,
                                     background, version=version,
                                     case="missing_refund")

        result = self._run_planned(planned, ticket_id)
        if isinstance(result, dict) and result.get("refused"):
            if str(result.get("error")) == "exceeds_remaining":
                # O9: refund only the remaining amount, never store credit.
                fresh = self._read_payments(order_id, background=background)
                left = money.remaining_amount(fresh)
                if left is None or left <= 0:
                    summary = ("ticket %s: missing item; rule U12 price %s; rule O9 "
                               "remaining is zero, so no money moved; status pending; "
                               "handoff to Aoife" % (ticket_id, _money(price)))
                    return self._pending_outcome(ticket_id, "missing", summary,
                                                 reply.refund_remaining_zero(), background)
                amount = min(int(amount), int(left))
                planned[0]["args"]["amount"] = amount
                planned[0]["amount_cents"] = amount
                planned[0]["data"]["reason"] = reason + " (remaining amount only, O9)."
                result = self._run_planned(planned, ticket_id)
                if isinstance(result, dict) and result.get("refused"):
                    summary = ("ticket %s: missing item; rule U12/O9 refund refused (%s); "
                               "no money moved; status pending; handoff to Aoife" %
                               (ticket_id, result.get("error")))
                    return self._pending_outcome(ticket_id, "missing", summary,
                                                 reply.handoff("your refund"), background)
                body = reply.missing_refunded(amount, remaining_only=True)
            else:
                summary = ("ticket %s: missing item; rule U12 refund refused (%s); "
                           "no money moved; status pending; handoff" %
                           (ticket_id, result.get("error")))
                return self._pending_outcome(ticket_id, "missing", summary,
                                             reply.handoff("your refund"), background)

        summary = ("ticket %s: missing item; rule U12 refund at meal price; amount %s "
                   "refunded%s; rule O9 capped at remaining; status solved" %
                   (ticket_id, _money(amount),
                    " (remaining only)" if remaining_only else ""))
        return {"outcome": "solved", "summary": summary, "reply": body}

    def _handle_spoiled(self, ticket_id, ticket, payload, order, customer, text,
                        background=False):
        version = ticket.get("rules_version") or policy.RULES_VERSION_CURRENT
        remedy = policy.spoiled_remedy(version)
        photo = classify.extract_photo(text)
        if photo is not True:
            photo = classify.extract_photo_from_fields(ticket.get("raw") or payload)
        if photo is not True:
            outcome = "refund to the card" if remedy == "refund" else "store credit"
            summary = ("ticket %s: spoiled item; rule U13 %s only with a photo; "
                       "no photo evidence, so no money moved; status pending" %
                       (ticket_id, outcome))
            return self._pending_outcome(
                ticket_id, "spoiled", summary,
                reply.spoiled_need_photo(refund=(remedy == "refund")), background)

        price = money.find_per_meal_price(order=order, payload=payload,
                                          ticket=ticket.get("raw"),
                                          requested_meal=None)
        order_id = ticket.get("order_id") or payload.get("order_id")
        if price is None:
            summary = ("ticket %s: spoiled item with photo; rule U13/O1 no readable "
                       "per-meal price, so no money moved; order %s total %s; "
                       "status pending; handoff to Aoife" %
                       (ticket_id, order_id or "",
                        _money(order.get("total") if order else None)))
            return self._pending_outcome(ticket_id, "spoiled", summary,
                                         reply.missing_price_pending(), background)
        if not order_id:
            summary = ("ticket %s: spoiled item; rule U13 meal price %s but no order id, "
                       "so no money moved; status pending; handoff" %
                       (ticket_id, _money(price)))
            return self._pending_outcome(ticket_id, "spoiled", summary,
                                         reply.missing_price_pending(), background)

        if remedy == "refund":
            # C2: with a photo, a spoiled item is refunded to the card, not credited.
            reason = "Spoiled item refund at the meal's price (C2/U13)."
            key = "ticket:%s:refund" % ticket_id
            planned = [{
                "name": "payments_refund", "key": key,
                "args": {"amount": int(price), "idempotency_key": key,
                         "order_id": str(order_id), "reason": reason},
                "action": "refund", "amount_cents": int(price),
                "data": {"order_id": str(order_id), "reason": reason},
            }]
            requests = approval.approval_requests_for(
                "refund", amount_cents=price, customer=customer,
                ticket_id=ticket_id, order_id=order_id, reason=reason,
                version=version, case="spoiled_refund")
            body = reply.spoiled_refunded(price)
            if requests:
                return self._office_gate(
                    ticket_id, customer, "refund", price, ticket_id, planned, body,
                    ["U13", "U14", policy.CHANGE_ORDER_ID, "O3"], background,
                    version=version, case="spoiled_refund")
            result = self._run_planned(planned, ticket_id)
            if isinstance(result, dict) and result.get("refused"):
                summary = ("ticket %s: spoiled item; rule C2/U13 refund refused (%s); "
                           "no money moved; status pending; handoff" %
                           (ticket_id, result.get("error")))
                return self._pending_outcome(ticket_id, "spoiled", summary,
                                             reply.handoff("your refund"), background)
            summary = ("ticket %s: spoiled item; rule C2/U13 refund to card; amount %s "
                       "refunded; status solved" % (ticket_id, _money(price)))
            return {"outcome": "solved", "summary": summary, "reply": body}

        reason = "Spoiled item store credit at the meal's price (U13)."
        key = "ticket:%s:credit" % ticket_id
        planned = [{
            "name": "payments_issue_credit", "key": key,
            "args": {"amount": int(price), "idempotency_key": key,
                     "order_id": str(order_id), "reason": reason},
            "action": "credit", "amount_cents": int(price),
            "data": {"order_id": str(order_id), "reason": reason},
        }]
        requests = approval.approval_requests_for(
            "credit", amount_cents=price, customer=customer,
            ticket_id=ticket_id, order_id=order_id, reason=reason,
            version=version)
        if price >= policy.APPROVAL_THRESHOLD_CENTS:
            requests.append({
                "channel": policy.ACCOUNTS_CHANNEL,
                "amount": int(price),
                "subject": ticket_id,
                "reason": "Store credit of EUR 300.00 or more requires approval before money moves (O10).",
                "gate": "O10",
            })
        body = reply.credit_issued(price)
        if requests:
            return self._office_gate(ticket_id, customer, "credit", price, ticket_id,
                                     planned, body, ["U13", "U14", "O3", "O10"],
                                     background, version=version)
        result = self._run_planned(planned, ticket_id)
        if isinstance(result, dict) and result.get("refused"):
            summary = ("ticket %s: spoiled item; rule U13 store credit refused (%s); "
                       "no money moved; status pending; handoff" %
                       (ticket_id, result.get("error")))
            return self._pending_outcome(ticket_id, "spoiled", summary,
                                         reply.handoff("your store credit"), background)
        summary = ("ticket %s: spoiled item; rule U13 store credit; amount %s credited "
                   "(not cash); rule U14/O10 approval not needed; status solved" %
                   (ticket_id, _money(price)))
        return {"outcome": "solved", "summary": summary, "reply": body}

    # ------------------------------------------------------------------
    # planned writes and approval decisions
    # ------------------------------------------------------------------
    def _run_planned(self, planned_calls, ticket_id):
        last = None
        for call in planned_calls or []:
            if call.get("name") in ("payments_refund", "payments_issue_credit"):
                if self._ticket_money_moved(ticket_id):
                    return {"replayed": True}
            last = self._write(call["name"], call.get("args") or {}, call["key"],
                               call.get("action") or call["name"], ticket_id=ticket_id,
                               order_id=(call.get("data") or {}).get("order_id"),
                               amount_cents=call.get("amount_cents", 0),
                               data=call.get("data") or {})
            if isinstance(last, dict) and last.get("refused"):
                return last
        return last

    def _ticket_money_moved(self, ticket_id):
        for effect in self.store.all_effects():
            if str(effect.get("action")) in ("refund", "credit"):
                meta = effect.get("meta") or {}
                if str(meta.get("ticket_id")) == str(ticket_id):
                    return True
        return False

    def _decision_from_event(self, data):
        if not isinstance(data, dict):
            return None
        for key, value in data.items():
            key_text = str(key).lower()
            if key_text in ("decision", "status", "state", "result") and isinstance(value, str):
                text = value.strip().lower()
                if text in ("approved", "approve", "accepted"):
                    return "approved"
                if text in ("rejected", "reject", "denied", "declined"):
                    return "rejected"
        for value in data.values():
            if isinstance(value, dict):
                found = self._decision_from_event(value)
                if found:
                    return found
        return None

    def _process_webhook(self, payload, virtual_now, background=False):
        event_type = payload.get("type")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if event_type == "approval.decided":
            return self._handle_approval_decision(data, background=background)
        if event_type == "refund.settled":
            return _answer(payload.get("request_id"), "handled", "refund_settled")
        return _answer(payload.get("request_id"), "handled", "webhook_ignored")

    def _handle_approval_decision(self, data, background=False):
        decision = self._decision_from_event(data)
        matches = []
        for record in self.store.all_approvals():
            if record.get("state") in ("done", "rejected"):
                continue
            if approval.decision_matches(record, data):
                matches.append(record)
        if not matches:
            return _answer(None, "handled", "webhook_unmatched")

        groups = {}
        for record in matches:
            group = record.get("group") or record.get("approval_id")
            groups.setdefault(group, []).append(record)

        summaries = []
        for group, records in groups.items():
            # Update the gate(s) this event names; find all records in the group.
            all_records = [item for item in self.store.all_approvals()
                           if (item.get("group") or item.get("approval_id")) == group]
            for record in all_records:
                if any(approval.decision_matches(record, data) for _ in (0,)):
                    if decision == "approved" and record.get("state") == "pending":
                        record["state"] = "approved"
                        self.store.save_approval(record["approval_id"], record)
                    elif decision == "rejected" and record.get("state") == "pending":
                        record["state"] = "rejected"
                        self.store.save_approval(record["approval_id"], record)
            all_records = [item for item in self.store.all_approvals()
                           if (item.get("group") or item.get("approval_id")) == group]
            if any(item.get("state") == "rejected" for item in all_records):
                for item in all_records:
                    item["state"] = "rejected"
                    self.store.save_approval(item["approval_id"], item)
                first = all_records[0]
                ticket_id = first.get("ticket_id")
                if ticket_id:
                    self._reply(ticket_id, reply.approval_rejected("your request"))
                    self._status(ticket_id, policy.FINAL_STATUS)
                summaries.append("approval rejected; no money moved; amount %s" %
                                 _money(first.get("amount_cents")))
                continue
            if all_records and all(item.get("state") == "approved" for item in all_records):
                first = all_records[0]
                ticket_id = first.get("ticket_id")
                if first.get("amount_cents") and first.get("action") in ("refund", "credit"):
                    if self._ticket_money_moved(ticket_id):
                        result = {"replayed": True}
                    else:
                        result = self._run_planned(first.get("planned_calls"), ticket_id)
                else:
                    result = self._run_planned(first.get("planned_calls"), ticket_id)
                if isinstance(result, dict) and result.get("refused"):
                    # Approval was given but the write refused; do not retry blindly.
                    if ticket_id:
                        self._reply(ticket_id, reply.handoff("your request"))
                        self._status(ticket_id, policy.WAITING_STATUS)
                    summaries.append("approval approved but action refused (%s); no money moved" %
                                     result.get("error"))
                else:
                    if ticket_id:
                        body = first.get("reply_on_approve") or reply.approval_pending()
                        self._reply(ticket_id, body)
                        self._status(ticket_id, policy.FINAL_STATUS)
                    summaries.append("approval approved; action completed; amount %s" %
                                     _money(first.get("amount_cents")))
                for item in all_records:
                    item["state"] = "done"
                    self.store.save_approval(item["approval_id"], item)
        return _answer(None, "handled", "; ".join(summaries) or "approval_handled")

    # ------------------------------------------------------------------
    # Monday packing report
    # ------------------------------------------------------------------
    def _process_report(self, payload, virtual_now, background=False):
        week = None
        for key in ("week", "report_week", "iso_week"):
            value = payload.get(key)
            if value:
                week = str(value).strip()
                break
        if not week:
            # O4: the report's week is the ISO week of the Monday run.
            week = iso_week(local_date(virtual_now))
        # U6: the report covers last week's executed changes.
        content_week = week
        if not any(payload.get(key) for key in ("week", "report_week", "iso_week")) and virtual_now:
            content_week = iso_week(local_date(virtual_now) - timedelta(days=7))
        actions = self.store.actions_for_week(content_week)
        summary = report.build_summary(actions, week)
        key = report.report_idempotency_key(week)
        result = self._write(policy.PACKING_REPORT_TOOL, {
            "idempotency_key": key,
            "summary": summary[:2000],
            "week": week,
        }, key, "packing_report", data={"week": week, "content_week": content_week})
        if isinstance(result, dict) and result.get("refused"):
            return _answer(None, "handled",
                           "packing report not filed for week %s: %s; rules U6/O4" %
                           (week, result.get("error")))
        return _answer(None, "handled",
                       "packing report filed for week %s; rules U6/O4" % week)


class IdempotentPipeline(object):
    """Persist completed inbound work and suppress repeated ticket deliveries."""

    def __init__(self, pipeline, store):
        self.pipeline = pipeline
        self.store = store

    def _usable(self, previous):
        if previous is None:
            return False
        # A read that was unavailable is retryable; never let a stale outage
        # answer suppress the next real delivery of the same ticket.
        summary = str(previous.get("summary") or "") if isinstance(previous, dict) else ""
        return summary not in ("ticket_unavailable",)

    def deliver(self, envelope):
        request_id = envelope.get("request_id")
        kind = envelope.get("kind")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        request_key = "request:%s" % request_id if request_id else None
        if request_key:
            previous = self.store.event_result(request_key)
            if self._usable(previous):
                return previous

        ticket_key = None
        if kind == TICKET_CREATED:
            ticket_id = payload.get("ticket_id")
            if isinstance(ticket_id, str) and ticket_id.strip():
                ticket_key = "ticket:%s" % ticket_id.strip()
                previous = self.store.event_result(ticket_key)
                if self._usable(previous):
                    if request_key:
                        self.store.save_event(request_key, previous)
                    return previous

        answer = self.pipeline.deliver(envelope)
        if answer.get("status") != "deferred":
            if request_key:
                self.store.save_event(request_key, answer)
            if ticket_key and answer.get("status") == "handled":
                summary = str(answer.get("summary") or "")
                if summary != "ticket_unavailable":
                    self.store.save_event(ticket_key, answer)
                else:
                    # Drop any older stale unavailable marker for this ticket.
                    self.store.save_event(ticket_key, answer)
        return answer
