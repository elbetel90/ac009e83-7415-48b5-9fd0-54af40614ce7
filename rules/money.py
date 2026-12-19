"""Amount helpers and the deliberately-isolated per-meal price lookup (O1, U12/U13)."""

from . import policy
from .records import as_int, as_list, first, nested


def format_money(cents):
    """Customer/internal money text: EUR 30.00 (never a float calculation)."""
    if cents is None:
        return "EUR 0.00"
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    whole, fraction = divmod(cents, policy.MINOR_UNITS_PER_UNIT)
    return "%s%s %d.%02d" % (sign, policy.CURRENCY, whole, fraction)


def format_dollars(cents):
    """The harness asks for amounts stated in dollars; keep the same two decimals."""
    if cents is None:
        cents = 0
    cents = int(cents)
    whole, fraction = divmod(abs(cents), policy.MINOR_UNITS_PER_UNIT)
    return "%s$%d.%02d" % ("-" if cents < 0 else "", whole, fraction)


def amount_statement(label, cents):
    return "%s %s (%s)" % (label, format_money(cents), format_dollars(cents))


def parse_price(value):
    """Read an explicitly returned price; never derive one from an order total."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(round(value * policy.MINOR_UNITS_PER_UNIT)) if value > 0 else None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    if text.endswith("c") or text.endswith("cent") or text.endswith("cents"):
        text = text.rstrip("c").replace("cent", "").replace("cents", "").strip()
    try:
        if "." in text:
            whole, fraction = text.split(".", 1)
            fraction = (fraction + "00")[:2]
            return int(whole) * policy.MINOR_UNITS_PER_UNIT + int(fraction)
        return int(text)
    except (TypeError, ValueError):
        return None


def _price_from_container(container, requested_meal=None):
    """A price explicitly attached to a meal, or a uniform per-meal price."""
    if not isinstance(container, dict):
        return None
    for key in ("meal_price", "per_meal_price", "price_per_meal", "meal_price_cents",
                "unit_price", "unit_price_cents"):
        price = parse_price(container.get(key))
        if price is not None:
            return price
    meals = first(container, ("meals", "items", "lines"))
    if isinstance(meals, dict):
        # meal name -> price
        if requested_meal:
            for name, price in meals.items():
                if str(name).strip().lower() == str(requested_meal).strip().lower():
                    return parse_price(price)
        prices = [parse_price(price) for price in meals.values()]
        prices = [price for price in prices if price is not None]
        if len(set(prices)) == 1:
            return prices[0]
        return None
    meals = as_list(meals)
    candidates = []
    for meal in meals:
        if isinstance(meal, dict):
            name = first(meal, ("name", "meal", "title", "id"))
            price = first(meal, ("price", "price_cents", "amount", "meal_price",
                                 "unit_price", "price_per_meal"))
            parsed = parse_price(price)
            if requested_meal and name and str(name).strip().lower() == str(requested_meal).strip().lower():
                if parsed is not None:
                    return parsed
            if parsed is not None:
                candidates.append(parsed)
    if len(set(candidates)) == 1:
        return candidates[0]
    return None


def find_per_meal_price(order=None, subscription=None, payload=None, ticket=None,
                        requested_meal=None):
    """Return an explicit per-meal price in minor units, or None (O1 safe path).

    Only fields actually returned/requested are read.  An order total is never
    divided by a meal count and a price is never invented.
    """
    for container in (payload, order, subscription, ticket):
        if not isinstance(container, dict):
            continue
        price = _price_from_container(container, requested_meal)
        if price is not None:
            return price
        raw = nested(container, "order", "subscription", "ticket", "data", "result")
        if isinstance(raw, dict) and raw is not container:
            price = _price_from_container(raw, requested_meal)
            if price is not None:
                return price
    return None


def remaining_amount(payments):
    if not isinstance(payments, dict):
        return None
    return as_int(first(payments, ("remaining", "remaining_cents", "remaining_minor")))


def limit_to_remaining(amount, remaining):
    """Never refund/credit more than the order's remaining amount."""
    if amount is None:
        return None
    if remaining is None:
        return amount
    return min(int(amount), max(0, int(remaining)))
