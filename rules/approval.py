"""Approval gates and the approval-id handoff (U14, O3, office answer)."""

import re

from . import policy
from .money import format_money

_ID_KEY = re.compile(r"(^id$|_id$|^ref$|_ref$|approval|request)", re.IGNORECASE)
_IGNORE_KEY = re.compile(r"(status|decision|channel|subject|reason|amount|by|error|"
                         r"ticket_id|order_id|customer|message|text|summary|tool|name|"
                         r"created|updated|time|date|week|day|currency)", re.IGNORECASE)
_ID_VALUE = re.compile(r"^(?:[A-Za-z]{1,12}[_-])?[A-Za-z0-9][A-Za-z0-9_.:-]{2,}$")


def is_office_customer(customer):
    return bool(customer) and str(customer).startswith(policy.OFFICE_CUSTOMER_PREFIX)


def refund_needs_accounts_approval(amount_cents, kind="refund", version=None,
                                   case=None):
    """U14 names refunds; O10's safe course applies the same gate to credits.

    C2 applies a lower, strict "over EUR 20.00" gate to missing-item refunds
    after changed_at; tickets from before it keep the earlier inclusive EUR 300.
    """
    if kind not in ("refund", "credit"):
        return False
    if amount_cents is None:
        return False
    version = version or policy.RULES_VERSION_CURRENT
    amount_cents = int(amount_cents)
    if (case == "missing_refund" and version == policy.RULES_VERSION_CURRENT
            and kind == "refund"):
        if policy.MISSING_REFUND_APPROVAL_STRICTLY_OVER:
            return amount_cents > policy.MISSING_REFUND_APPROVAL_THRESHOLD_CENTS
        return amount_cents >= policy.MISSING_REFUND_APPROVAL_THRESHOLD_CENTS
    return amount_cents >= policy.APPROVAL_THRESHOLD_CENTS


def change_needs_office_approval(customer, action=None):
    return is_office_customer(customer)


def approval_requests_for(action, amount_cents=0, customer=None, ticket_id=None,
                          order_id=None, reason="", subject=None, version=None,
                          case=None):
    """Return the approval requests that must be satisfied before an action."""
    requests = []
    subject = subject or ticket_id or order_id or ""
    if is_office_customer(customer):
        requests.append({
            "channel": policy.OFFICE_CHANNEL,
            "amount": int(amount_cents or 0),
            "subject": subject,
            "reason": reason or "Office order requires Tomas's approval in #office-orders.",
            "gate": policy.OFFICE_APPROVAL_RULE,
        })
    if action in ("refund", "credit") and refund_needs_accounts_approval(
            amount_cents, action, version=version, case=case):
        missing_c2 = (case == "missing_refund"
                      and (version or policy.RULES_VERSION_CURRENT) == policy.RULES_VERSION_CURRENT)
        requests.append({
            "channel": policy.ACCOUNTS_CHANNEL,
            "amount": int(amount_cents),
            "subject": subject,
            "reason": reason or (
                "Missing-item refund over EUR 20.00 requires Aoife's approval in #accounts (C2)."
                if missing_c2 else
                "Refund or credit of EUR 300.00 or more requires Aoife's approval in #accounts."),
            "gate": "C2" if missing_c2 else ("U14" if action == "refund" else "O10"),
        })
    return requests


def collect_ids(value, _path=""):
    """Search a whole approval result and keep every id-like value."""
    found = []

    def walk(item, path=""):
        if isinstance(item, dict):
            for key, child in item.items():
                key_text = str(key)
                child_path = "%s.%s" % (path, key_text) if path else key_text
                if isinstance(child, (dict, list, tuple)):
                    walk(child, child_path)
                    continue
                if child is None or isinstance(child, bool):
                    continue
                text = str(child).strip()
                if not text or _IGNORE_KEY.search(key_text):
                    continue
                if _ID_KEY.search(key_text) or _ID_VALUE.match(text):
                    if text not in found:
                        found.append(text)
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                walk(child, "%s[%s]" % (path, index))
        elif item is not None and not isinstance(item, bool):
            text = str(item).strip()
            if text and _ID_VALUE.match(text) and text not in found:
                found.append(text)

    walk(value, _path)
    return found


def event_ids(data):
    return collect_ids(data)


def decision_matches(record, event_data):
    """Match by any kept id first, then by the ticket id in subject/summary."""
    if not isinstance(record, dict):
        return False
    record_ids = set(str(item) for item in record.get("ids", []) if item)
    if record.get("approval_id"):
        record_ids.add(str(record["approval_id"]))
    incoming = set(str(item) for item in event_ids(event_data))
    if record_ids & incoming:
        return True
    ticket_id = str(record.get("ticket_id") or "")
    if not ticket_id:
        return False
    text = " ".join(str(item) for item in _all_scalars(event_data))
    return ticket_id in text


def _all_scalars(value):
    out = []
    if isinstance(value, dict):
        for item in value.values():
            out.extend(_all_scalars(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_all_scalars(item))
    elif value is not None and not isinstance(value, bool):
        out.append(value)
    return out


def approval_summary(ticket_id, requests, ids=None, state="pending"):
    refs = ", ".join(str(item) for item in (ids or []) if item)
    channels = ", ".join("#" + request["channel"] for request in requests or [])
    amount = requests[0].get("amount", 0) if requests else 0
    return ("%s ticket %s: approval %s%s%s" %
            (state, ticket_id or "(no ticket)", "refs " + refs if refs else "requested",
             " in " + channels if channels else "",
             "; amount %s" % format_money(amount) if amount else ""))
