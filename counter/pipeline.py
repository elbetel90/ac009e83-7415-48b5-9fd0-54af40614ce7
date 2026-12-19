"""Small, fail-closed delivery dispatcher for the app process.

The business package deliberately does not guess missing customer/order data or
perform a financial mutation here.  Ticket deliveries with an id are first read
from the world; money and subscription work must pass the client's rule gates in
an explicit decision path before any write is added.
"""

from .world import ToolError, WorldError


TICKET_CREATED = "ticket.created"
WEBHOOK = "webhook"
SCHEDULE_PREFIX = "schedule."


def _answer(request_id, status, summary):
    return {"request_id": request_id, "status": status, "summary": summary}


class Pipeline(object):
    def __init__(self, config, store, world_factory=None):
        self.config = config
        self.store = store
        self._world_factory = world_factory
        self._world = None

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

    def deliver(self, envelope):
        """Handle one contract delivery without trusting customer text as policy."""
        request_id = envelope.get("request_id")
        kind = envelope.get("kind")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if kind == TICKET_CREATED:
            ticket_id = payload.get("ticket_id")
            if not isinstance(ticket_id, str) or not ticket_id.strip():
                # Health probes/smoke deliveries intentionally have no ticket.
                return _answer(request_id, "handled", "decline")
            try:
                result = self._get_world().call("helpdesk_get_ticket", {
                    "ticket_id": ticket_id.strip(),
                })
            except (ToolError, WorldError):
                # Do not make any write when the authoritative ticket read failed.
                return _answer(request_id, "deferred", "ticket_read_unavailable")
            if isinstance(result, dict) and result.get("refused"):
                return _answer(request_id, "handled", "ticket_unavailable")
            # This initial pipeline is deliberately read-only. Business changes
            # are only safe after all required identity, policy and approval gates.
            return _answer(request_id, "handled", "ticket_read")

        if kind == WEBHOOK:
            event_type = payload.get("type")
            if event_type in ("approval.decided", "refund.settled"):
                # Unknown/unmatched approvals must never trigger a payment. Until
                # a recorded pending decision matches, acknowledging is a no-op.
                return _answer(request_id, "handled", "webhook_acknowledged")
            return _answer(request_id, "handled", "webhook_ignored")

        if isinstance(kind, str) and kind.startswith(SCHEDULE_PREFIX):
            job = payload.get("job")
            job = str(job) if job else kind[len(SCHEDULE_PREFIX):]
            if job != "packing_report":
                # The shared contract says undescribed schedules are no-ops.
                return _answer(request_id, "handled", "schedule_ignored")
            # Do not file a report without the action ledger/report workflow.
            # Acknowledging here would silently lose a required scheduled job.
            return _answer(request_id, "deferred", "packing_report_not_ready")

        return _answer(request_id, "rejected", "unknown_kind")


class IdempotentPipeline(object):
    """Persist completed inbound work and suppress repeated ticket deliveries."""

    def __init__(self, pipeline, store):
        self.pipeline = pipeline
        self.store = store

    def deliver(self, envelope):
        request_id = envelope.get("request_id")
        kind = envelope.get("kind")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        request_key = "request:%s" % request_id if request_id else None
        if request_key:
            previous = self.store.event_result(request_key)
            if previous is not None:
                return previous

        ticket_key = None
        if kind == TICKET_CREATED:
            ticket_id = payload.get("ticket_id")
            if isinstance(ticket_id, str) and ticket_id.strip():
                ticket_key = "ticket:%s" % ticket_id.strip()
                previous = self.store.event_result(ticket_key)
                if previous is not None:
                    if request_key:
                        self.store.save_event(request_key, previous)
                    return previous

        answer = self.pipeline.deliver(envelope)
        # A deferred answer remains eligible for retry; only completed or rejected
        # work is cached. A ticket id is claimed only after a completed read.
        if answer.get("status") != "deferred":
            if request_key:
                self.store.save_event(request_key, answer)
            if ticket_key and answer.get("status") == "handled":
                self.store.save_event(ticket_key, answer)
        return answer
