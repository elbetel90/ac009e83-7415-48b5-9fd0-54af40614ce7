"""Delivery days, packing cutoffs and target-box resolution (U1-U4, U15, O4-O6)."""

from datetime import date, datetime, timedelta

from . import policy
from .timeutil import (DUBLIN, UTC, add_days, iso_week, local_date, local_datetime,
                       next_weekday, parse_datetime, to_utc)


def delivery_day_name(value):
    """Tuesday/Thursday/Saturday name for a date or datetime."""
    if isinstance(value, str):
        value = local_date(value)
    if isinstance(value, datetime):
        value = value.date()
    for name, number in policy.DELIVERY_DAY_NUMBERS.items():
        if value.weekday() == number:
            return name
    return None


def normalize_day(value):
    if value is None:
        return None
    text = str(value).strip().lower()
    aliases = {
        "tue": "tuesday", "tues": "tuesday", "tuesday": "tuesday",
        "thu": "thursday", "thur": "thursday", "thurs": "thursday",
        "thursday": "thursday",
        "sat": "saturday", "saturday": "saturday",
    }
    return aliases.get(text)


def cutoff_for_delivery(delivery_date, cutoffs=None, tz=None):
    """Aware UTC cutoff for a delivery date (Tuesday -> Sunday 18:00 Dublin)."""
    if isinstance(delivery_date, datetime):
        delivery_date = local_date(delivery_date)
    if isinstance(delivery_date, str):
        delivery_date = local_date(delivery_date)
    day = delivery_day_name(delivery_date)
    rule = (cutoffs or policy.CUTOFFS).get(day) if day else None
    if not rule:
        # U2 fallback: every box closes two days before delivery at 18:00.
        cutoff_date = delivery_date - timedelta(days=policy.CUTOFF_DAYS_BEFORE_DELIVERY)
        hour = policy.CUTOFF_HOUR
        minute = policy.CUTOFF_MINUTE
    else:
        cutoff_day = rule.get("day")
        cutoff_date = _previous_weekday(delivery_date, cutoff_day)
        hour = int(rule.get("hour", policy.CUTOFF_HOUR))
        minute = int(rule.get("minute", policy.CUTOFF_MINUTE))
    local = datetime(cutoff_date.year, cutoff_date.month, cutoff_date.day, hour, minute)
    return to_utc(local)


def _previous_weekday(value, day_name):
    numbers = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
               "friday": 4, "saturday": 5, "sunday": 6}
    target = numbers.get(str(day_name).lower())
    if target is None:
        return value - timedelta(days=2)
    delta = (value.weekday() - target) % 7
    if delta == 0:
        delta = 7
    return value - timedelta(days=delta)


def normalize_cutoffs(result):
    """Read kitchen_get_cutoffs without inventing fields."""
    if not isinstance(result, dict):
        return None, policy.TIME_ZONE
    source = result.get("cutoffs") if isinstance(result.get("cutoffs"), dict) else result
    tz = result.get("tz") or policy.TIME_ZONE
    normalized = {}
    for key, value in (source or {}).items():
        day = normalize_day(key)
        if not day:
            continue
        if isinstance(value, dict):
            normalized[day] = {
                "day": str(value.get("day", policy.CUTOFFS[day]["day"])).lower(),
                "hour": int(value.get("hour", policy.CUTOFF_HOUR)),
                "minute": int(value.get("minute", policy.CUTOFF_MINUTE)),
                "text": value.get("text", policy.CUTOFFS[day]["text"]),
            }
        elif isinstance(value, str):
            # e.g. "sun 18:00"
            parts = value.replace(":", " ").split()
            if len(parts) >= 2:
                normalized[day] = {
                    "day": normalize_weekday(parts[0]) or policy.CUTOFFS[day]["day"],
                    "hour": int(parts[1]),
                    "minute": int(parts[2]) if len(parts) > 2 else 0,
                    "text": value,
                }
    return (normalized or None), tz


def normalize_weekday(value):
    text = str(value).strip().lower()
    for name in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
        if text.startswith(name[:3]):
            return name
    return None


def is_after_cutoff(delivery_date, now, cutoffs=None):
    cutoff = cutoff_for_delivery(delivery_date, cutoffs)
    return to_utc(parse_datetime(now)) >= cutoff


def next_delivery_date(delivery_day, now):
    """The next occurrence of a delivery day on/after the local date of now."""
    today = local_date(now)
    number = policy.DELIVERY_DAY_NUMBERS[delivery_day]
    return next_weekday(today, number)


def resolve_target_box(order_delivered_at, now, delivery_day=None, cutoffs=None):
    """Return the box a change should affect.

    ``order_delivered_at`` is the linked order's delivery date/time when present.
    If it is still in the future it is the coming box.  If it has passed, the next
    occurrence of that delivery day is used.  A request after the cutoff targets
    the following week's box (U3/O6).
    """
    now_utc = to_utc(parse_datetime(now))
    day = normalize_day(delivery_day) or delivery_day_name(order_delivered_at)
    linked = local_date(order_delivered_at) if order_delivered_at else None
    today = local_date(now)

    if linked is not None and linked >= today:
        candidate = linked
    elif day:
        candidate = next_delivery_date(day, now)
    elif linked is not None:
        candidate = linked
    else:
        candidate = today

    day = delivery_day_name(candidate) or day
    cutoff = cutoff_for_delivery(candidate, cutoffs)
    late = now_utc >= cutoff
    affected = candidate + timedelta(days=7) if late else candidate
    affected_day = delivery_day_name(affected) or day
    return {
        "delivery_date": affected,
        "delivery_day": affected_day,
        "cutoff": cutoff,
        "late": late,
        "coming_box": candidate,
        "coming_box_cutoff": cutoff,
        "week": iso_week(affected),
        "coming_week": iso_week(candidate),
    }


def week_for_box(delivery_date):
    return iso_week(delivery_date)


def parse_week(value):
    """Validate/return an ISO week-like value, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 8 and text[4:6] == "-W" and text[:4].isdigit() and text[6:].isdigit():
        return text
    return text
