"""Read-only views over the world's real result fields.

A field that was not returned is unknown.  These helpers never invent a value:
they only try the names the client's samples and contract use, plus the obvious
nested ``{"ticket": ...}``/``{"order": ...}`` wrapper.
"""

from datetime import date, datetime


def first(mapping, names, default=None):
    if not isinstance(mapping, dict):
        return default
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def nested(result, *keys):
    """Return the first nested dict under keys, or the result itself."""
    if isinstance(result, dict):
        for key in keys:
            value = result.get(key)
            if isinstance(value, dict):
                return value
    return result


def as_int(value, default=None):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        try:
            return int(round(float(str(value).strip()) * 100))
        except (TypeError, ValueError):
            return default


def as_bool(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "1", "y"):
        return True
    if text in ("false", "no", "0", "n"):
        return False
    return default


def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if "," in text:
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]
    return [value]


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


_OPENED_KEYS = ("opened_at", "created_at", "created", "opened", "submitted_at",
                "received_at", "timestamp")


def ticket_view(result):
    """Normalise helpdesk_get_ticket: top-level text is the customer's message."""
    source = nested(result, "ticket", "data", "result")
    if not isinstance(source, dict):
        source = {}
    top_text = result.get("text") if isinstance(result, dict) else None
    nested_text = first(source, ("text", "message", "body", "description"), "")
    opened_at = first(source, _OPENED_KEYS)
    if opened_at in (None, "") and isinstance(result, dict):
        opened_at = first(result, _OPENED_KEYS)
    merged = first(source, ("merged_into", "merged_into_ticket_id", "merge_target",
                            "merged_into_id", "canonical_ticket_id"))
    if isinstance(merged, dict):
        merged = first(merged, ("id", "ticket_id", "ref"))
    return {
        "raw": source,
        "id": first(source, ("id", "ticket_id", "ticket", "ref")),
        "customer": first(source, ("customer", "customer_id", "customer_ref")),
        "order_id": first(source, ("order_id", "order", "order_ref")),
        "channel": first(source, ("channel", "source")),
        "text": top_text if top_text not in (None, "") else nested_text,
        "status": first(source, ("status", "state")),
        "reply_count": first(source, ("reply_count", "replies", "replyCount")),
        "merged_into": merged,
        "opened_at": opened_at,
    }


def order_view(result):
    source = nested(result, "order", "data", "result")
    if not isinstance(source, dict):
        source = {}
    return {
        "raw": source,
        "id": first(source, ("id", "order_id", "order", "ref")),
        "customer": first(source, ("customer", "customer_id", "customer_ref")),
        "total": as_int(first(source, ("total", "total_minor", "total_cents",
                                       "amount", "order_total"))),
        "delivered_at": first(source, ("delivered_at", "delivery_at", "delivery_date",
                                       "delivered", "date")),
        "tz": first(source, ("tz", "timezone", "time_zone")),
        "final_sale": as_bool(first(source, ("final_sale", "finalSale"))),
        "gift_card": as_bool(first(source, ("gift_card", "giftCard"))),
        "address": first(source, ("address", "delivery_address", "shipping_address")),
        "subscription_id": first(source, ("subscription_id", "subscription", "sub_id")),
        "meals": first(source, ("meals", "items", "lines")),
        "meal_price": first(source, ("meal_price", "per_meal_price", "price_per_meal",
                                     "meal_price_cents", "unit_price", "unit_price_cents")),
    }


def payments_view(result):
    source = nested(result, "payments", "payment", "data", "result")
    if not isinstance(source, dict):
        source = {}
    return {
        "raw": source,
        "paid": as_int(first(source, ("paid", "paid_cents", "paid_minor"))),
        "refunded": as_int(first(source, ("refunded", "refunded_cents", "refunded_minor"))),
        "credited": as_int(first(source, ("credited", "credited_cents", "credited_minor"))),
        "remaining": as_int(first(source, ("remaining", "remaining_cents",
                                           "remaining_minor", "refundable"))),
    }


def subscription_view(result):
    source = nested(result, "subscription", "data", "result")
    if not isinstance(source, dict):
        source = {}
    return {
        "raw": source,
        "id": first(source, ("id", "subscription_id", "subscription", "ref")),
        "customer": first(source, ("customer", "customer_id", "customer_ref")),
        "status": first(source, ("status", "state")),
        "delivery_day": first(source, ("delivery_day", "delivery_day_name", "day")),
        "allergens": as_list(first(source, ("allergens", "declared_allergens",
                                            "allergies"))),
        "meals": as_list(first(source, ("meals", "meal_names", "items"))),
        "meal_allergens": first(source, ("meal_allergens", "meal_allergens_map",
                                         "allergen_map")),
    }


def cutoffs_view(result):
    from .cutoffs import normalize_cutoffs
    return normalize_cutoffs(result)


def all_string_values(value, _seen=None):
    """Every string in a nested result, useful for reading a term from a field."""
    if _seen is None:
        _seen = set()
    ident = id(value)
    if ident in _seen:
        return []
    _seen.add(ident)
    out = []
    if isinstance(value, dict):
        for key, item in value.items():
            out.extend(all_string_values(item, _seen))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(all_string_values(item, _seen))
    elif isinstance(value, str):
        out.append(value)
    return out


def find_key_values(value, key_predicate, _path=""):
    """Yield (path, key, value) for every dict entry whose key matches."""
    out = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = "%s.%s" % (_path, key) if _path else str(key)
            if key_predicate(str(key)):
                out.append((path, str(key), item))
            out.extend(find_key_values(item, key_predicate, path))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            out.extend(find_key_values(item, key_predicate, "%s[%s]" % (_path, index)))
    return out


def find_values(value, predicate):
    out = []
    if isinstance(value, dict):
        for item in value.values():
            out.extend(find_values(item, predicate))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(find_values(item, predicate))
    elif predicate(value):
        out.append(value)
    return out


def date_text(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return as_text(value)
