"""The Monday packing report (U6, O4)."""

from datetime import timedelta

from . import policy
from .timeutil import iso_week, local_date

REPORT_ACTIONS = ("skip", "pause", "swap")


def report_week(virtual_now=None, payload=None):
    """The week a scheduled run files, preferring the job's explicit week."""
    if isinstance(payload, dict):
        for key in ("week", "report_week", "iso_week"):
            value = payload.get(key)
            if value:
                return str(value).strip()
    if virtual_now:
        # O4: the week passed to kitchen_file_packing_report is the ISO week of
        # the Monday run.  U6 decides which actions the summary describes.
        return iso_week(local_date(virtual_now))
    return None


def _action_day(action):
    day = action.get("delivery_day") or action.get("day")
    if day:
        day = str(day).lower()
        if day in policy.DELIVERY_DAY_TITLES:
            return day
    return "unscheduled"


def build_summary(actions, week=None):
    """Group executed skips, pauses and swaps by delivery day."""
    grouped = {day: [] for day in policy.DELIVERY_DAYS}
    extra = {}
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        kind = str(action.get("action") or action.get("kind") or "").lower()
        if kind not in REPORT_ACTIONS:
            continue
        day = _action_day(action)
        bucket = grouped.get(day)
        if bucket is None:
            bucket = extra.setdefault(day, [])
        ticket = action.get("ticket_id") or action.get("ticket") or ""
        order = action.get("order_id") or action.get("order") or ""
        affected_week = action.get("affected_week") or action.get("week") or ""
        affected_date = action.get("delivery_date") or action.get("date") or ""
        late = bool(action.get("late"))
        bits = [kind]
        if ticket:
            bits.append("ticket %s" % ticket)
        if order:
            bits.append("order %s" % order)
        if affected_date:
            bits.append("box %s" % affected_date)
        if affected_week:
            bits.append("week %s" % affected_week)
        if late:
            bits.append("late change")
        bucket.append(" - ".join(bits))

    lines = ["Packing report %s" % (week or "")]
    for day in policy.DELIVERY_DAYS:
        title = policy.DELIVERY_DAY_TITLES[day]
        items = grouped.get(day) or []
        if items:
            lines.append("%s: %s" % (title, "; ".join(items)))
        else:
            lines.append("%s: none" % title)
    for day, items in extra.items():
        lines.append("%s: %s" % (day.title(), "; ".join(items)))
    if not any(grouped.values()) and not extra:
        lines.append("No skips, pauses or swaps were executed.")
    return "\n".join(lines)


def report_idempotency_key(week):
    return "report:%s" % (week or "unknown")
