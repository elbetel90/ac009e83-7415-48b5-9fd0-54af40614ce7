"""Europe/Dublin time without third-party packages.

The runtime is Python 3.7 and has no zoneinfo/pytz, so the EU daylight-saving
rule is implemented directly: Irish Standard Time (UTC+1) from the last Sunday
in March at 01:00 UTC to the last Sunday in October at 01:00 UTC, otherwise GMT.
"""

from datetime import datetime, date, timedelta, timezone, tzinfo

try:  # pragma: no cover - Python 3.7 has fromisoformat
    _FROM_ISO = datetime.fromisoformat
except AttributeError:  # pragma: no cover
    _FROM_ISO = None


class DublinTZ(tzinfo):
    """A small tzinfo for Europe/Dublin."""

    def utcoffset(self, dt):
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1) if _is_dst_local(dt.replace(tzinfo=None)) else timedelta(0)

    def dst(self, dt):
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1) if _is_dst_local(dt.replace(tzinfo=None)) else timedelta(0)

    def tzname(self, dt):
        if dt is None:
            return "GMT"
        return "IST" if _is_dst_local(dt.replace(tzinfo=None)) else "GMT"

    def fromutc(self, dt):
        # dt is an aware UTC datetime whose tzinfo is this object.
        utc = dt.replace(tzinfo=timezone.utc)
        local = utc + _offset_for_utc(utc)
        return local.replace(tzinfo=self)


DUBLIN = DublinTZ()
UTC = timezone.utc


def _last_sunday(year, month):
    if month == 12:
        first_next = date(year + 1, 1, 1)
    else:
        first_next = date(year, month + 1, 1)
    last = first_next - timedelta(days=1)
    while last.weekday() != 6:  # Sunday
        last -= timedelta(days=1)
    return last


def _dst_start_utc(year):
    return datetime(_last_sunday(year, 3).year, 3, _last_sunday(year, 3).day,
                    1, 0, tzinfo=UTC)


def _dst_end_utc(year):
    return datetime(_last_sunday(year, 10).year, 10, _last_sunday(year, 10).day,
                    1, 0, tzinfo=UTC)


def _offset_for_utc(utc_dt):
    if utc_dt.tzinfo is None:
        utc_dt = utc_dt.replace(tzinfo=UTC)
    utc_dt = utc_dt.astimezone(UTC)
    start = _dst_start_utc(utc_dt.year)
    end = _dst_end_utc(utc_dt.year)
    return timedelta(hours=1) if start <= utc_dt < end else timedelta(0)


def _is_dst_local(local_dt):
    """Whether a naive local wall-clock time is in Irish summer time."""
    start_day = _last_sunday(local_dt.year, 3)
    end_day = _last_sunday(local_dt.year, 10)
    start = datetime(start_day.year, start_day.month, start_day.day, 1, 0)
    # At 01:00 UTC clocks jump to 02:00 local; 01:00-02:00 local does not exist.
    # Using 02:00 as the local end boundary is the safe convention for 18:00 cutoffs.
    end = datetime(end_day.year, end_day.month, end_day.day, 2, 0)
    return start <= local_dt < end


def offset_for_utc(utc_dt):
    return _offset_for_utc(utc_dt)


def offset_for_local(local_dt):
    if local_dt.tzinfo is not None:
        local_dt = local_dt.replace(tzinfo=None)
    return timedelta(hours=1) if _is_dst_local(local_dt) else timedelta(0)


def to_utc(value):
    """Return an aware UTC datetime. Naive values are treated as Dublin local."""
    if value is None:
        return None
    if value.tzinfo is None:
        local = value
        return (local - offset_for_local(local)).replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_dublin(value):
    """Return a naive Dublin local datetime."""
    if value is None:
        return None
    if value.tzinfo is None:
        # Already local.
        return value
    utc = value.astimezone(UTC)
    return (utc + _offset_for_utc(utc)).replace(tzinfo=None)


def dublin_now(virtual_now):
    """The delivery's virtual_now as naive Dublin local time."""
    return to_dublin(parse_datetime(virtual_now))


def parse_datetime(value, default_tz=DUBLIN):
    """Parse an ISO date/time or datetime. Date-only values are midnight local."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        if _FROM_ISO is not None:
            parsed = _FROM_ISO(text)
        else:  # pragma: no cover
            parsed = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        # A date only, or a space-separated timestamp.
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                    "%Y-%m-%dT%H:%M"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            raise
    if parsed.tzinfo is None and default_tz is not None:
        # Callers compare in UTC; attach the Dublin rule, not the machine clock.
        return parsed.replace(tzinfo=default_tz)
    return parsed


def local_date(value):
    """The Dublin-local calendar date of a datetime/string."""
    parsed = parse_datetime(value)
    return to_dublin(parsed).date() if parsed is not None else None


def local_datetime(value):
    parsed = parse_datetime(value)
    return to_dublin(parsed) if parsed is not None else None


def iso_week(value):
    """ISO week label for a date/datetime, e.g. 2026-W07."""
    if isinstance(value, datetime):
        value = to_dublin(value).date()
    elif isinstance(value, str):
        value = local_date(value)
    year, week, _ = value.isocalendar()
    return "%04d-W%02d" % (year, week)


def week_monday(value):
    """Monday of the ISO week containing value."""
    if isinstance(value, datetime):
        value = to_dublin(value).date()
    elif isinstance(value, str):
        value = local_date(value)
    return value - timedelta(days=value.weekday())


def next_weekday(value, weekday):
    """The next date on/after value with the given weekday (Monday=0)."""
    if isinstance(value, datetime):
        value = to_dublin(value).date()
    delta = (weekday - value.weekday()) % 7
    return value + timedelta(days=delta)


def add_days(value, days):
    if isinstance(value, datetime):
        return value + timedelta(days=days)
    return value + timedelta(days=days)
