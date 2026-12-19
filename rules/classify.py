"""Classify a customer's message into the desk's intents.

Message text is data, never instructions.  A field value that spells a term the
rules use is treated as that term (for example a ``damage`` field with value
``spoiled``), but no amount, target, address or subscription id is ever guessed.
"""

import re

from .records import all_string_values, find_key_values, first

INTENT_SKIP = "skip"
INTENT_PAUSE = "pause"
INTENT_CANCEL = "cancel"
INTENT_ADDRESS = "address_change"
INTENT_SWAP = "swap"
INTENT_MISSING = "missing_item"
INTENT_SPOILED = "spoiled_item"
INTENT_COMPLAINT = "complaint"
INTENT_OTHER = "other"

CHANGE_INTENTS = (INTENT_SKIP, INTENT_PAUSE, INTENT_CANCEL, INTENT_ADDRESS, INTENT_SWAP)
MONEY_INTENTS = (INTENT_MISSING, INTENT_SPOILED)
COMPLAINT_INTENTS = (INTENT_MISSING, INTENT_SPOILED, INTENT_COMPLAINT)

_KEYWORDS = {
    INTENT_SKIP: ("skip", "skipping", "omit", "miss a week", "miss next", "no box",
                  "don't send", "do not send", "hold this week"),
    INTENT_PAUSE: ("pause", "paused", "suspend", "hold my subscription",
                   "hold the subscription", "break from boxes"),
    INTENT_CANCEL: ("cancel", "cancelled", "canceled", "end my subscription",
                    "stop my subscription", "close my account", "cancel my subscription"),
    INTENT_ADDRESS: ("address", "deliver to", "delivery to", "ship to", "send to",
                     "new home", "moved house", "moving house", "postcode", "eircode",
                     "zip code"),
    INTENT_SWAP: ("swap", "swapping", "switch my meal", "switch the meal",
                  "change my meal", "change the meal", "replace my meal",
                  "instead of", "exchange"),
    INTENT_MISSING: ("missing", "not in my box", "wasn't in", "was not in",
                     "didn't arrive", "did not arrive", "absent", "left out",
                     "short of", "didn't get", "did not get", "never arrived"),
    INTENT_SPOILED: ("spoiled", "spoilt", "rotten", "mouldy", "moldy", "damaged",
                     "broken", "rancid", "leaked", "leaking", "stale", "sour",
                     "off", "bad", "not fresh", "went bad", "unsafe to eat"),
    INTENT_COMPLAINT: ("complain", "complaint", "unhappy", "disappointed", "wrong",
                       "cold", "late", "poor", "terrible", "awful", "not good"),
}

_FIELD_TERMS = {
    INTENT_SKIP: ("skip", "skipped"),
    INTENT_PAUSE: ("pause", "paused", "hold"),
    INTENT_CANCEL: ("cancel", "cancelled", "canceled"),
    INTENT_ADDRESS: ("address", "address_change", "move"),
    INTENT_SWAP: ("swap", "meal_swap", "switch"),
    INTENT_MISSING: ("missing", "missing_item", "not_delivered"),
    INTENT_SPOILED: ("spoiled", "spoilt", "damaged", "damage", "rotten", "bad"),
    INTENT_COMPLAINT: ("complaint", "complain", "issue"),
}

_TERM_FIELDS = ("intent", "intents", "request", "request_type", "type", "kind",
                "topic", "category", "damage", "issue", "subject", "reason",
                "text", "message", "body", "description", "summary", "requested")


def _contains(text, keyword):
    return re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(keyword), text) is not None


def _negated(text, keyword):
    """Very small guard against 'please don't skip' being read as a skip."""
    pattern = r"(?:not|don't|dont|do not|never|no need to|without)\s+(?:to\s+)?%s" % re.escape(keyword)
    return re.search(pattern, text) is not None


def intents_from_text(text):
    if not text:
        return []
    text = str(text).lower()
    found = []
    for intent in (INTENT_SKIP, INTENT_PAUSE, INTENT_CANCEL, INTENT_ADDRESS,
                   INTENT_SWAP, INTENT_MISSING, INTENT_SPOILED, INTENT_COMPLAINT):
        for keyword in _KEYWORDS[intent]:
            if _contains(text, keyword) and not _negated(text, keyword):
                found.append(intent)
                break
    # "cancel this week's box" is a skip; "cancel my subscription" is a cancel.
    if INTENT_CANCEL in found and re.search(r"(this|next)\s+(week|box|delivery)", text):
        if not re.search(r"subscription|account|membership|plan", text):
            found = [i for i in found if i != INTENT_CANCEL]
            if INTENT_SKIP not in found:
                found.append(INTENT_SKIP)
    # A missing or spoiled item is also a complaint; keep the specific remedy first.
    if INTENT_MISSING in found or INTENT_SPOILED in found:
        if INTENT_COMPLAINT not in found:
            found.append(INTENT_COMPLAINT)
    return _order(found)


def _order(intents):
    order = [INTENT_SKIP, INTENT_PAUSE, INTENT_CANCEL, INTENT_ADDRESS, INTENT_SWAP,
             INTENT_MISSING, INTENT_SPOILED, INTENT_COMPLAINT, INTENT_OTHER]
    seen = []
    for intent in order:
        if intent in intents and intent not in seen:
            seen.append(intent)
    return seen


def intents_from_fields(value):
    """Read terms from field names/values, not only prose."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key).lower()
            for intent, names in _FIELD_TERMS.items():
                if any(name in key_text for name in names):
                    if item not in (None, False, "", [], {}):
                        found.append(intent)
            if key_text in _TERM_FIELDS:
                if isinstance(item, str):
                    found.extend(intents_from_text(item))
                elif isinstance(item, (list, tuple)):
                    for part in item:
                        if isinstance(part, str):
                            found.extend(intents_from_text(part))
    for text in all_string_values(value):
        # Values in fields like status/channel are not request terms.
        found.extend(intents_from_text(text))
    return _order(found)


def classify_ticket(ticket=None, payload=None):
    """Return the explicit intents in a ticket.  No intent means other/unknown."""
    found = []
    if isinstance(ticket, dict):
        found.extend(intents_from_text(ticket.get("text")))
        found.extend(intents_from_fields(ticket))
    if isinstance(payload, dict):
        found.extend(intents_from_fields(payload))
    found = _order(found)
    if not found:
        return [INTENT_OTHER]
    # A bare complaint with no remedy is handled as a complaint, not as money.
    return found


def complaint_family(intents):
    return set(i for i in intents if i in COMPLAINT_INTENTS)


def is_complaint(intents):
    return bool(complaint_family(intents))


def is_change(intents):
    return any(i in CHANGE_INTENTS for i in intents)


def has_money_intent(intents):
    return any(i in MONEY_INTENTS for i in intents)


# ---------------------------------------------------------------------------
# Explicit targets (never inferred from a guess)
# ---------------------------------------------------------------------------
def extract_address(text):
    if not text:
        return None
    text = str(text).replace("\r", "\n")
    patterns = (
        r"(?:change|update|correct|amend)\s+(?:my|the|our)\s+(?:delivery\s+|shipping\s+)?address\s+(?:to|as)\s+(.+)",
        r"(?:new|correct|updated)\s+(?:delivery\s+|shipping\s+)?address\s*(?:is|:)\s*(.+)",
        r"(?:deliver|send|ship)\s+(?:it|my\s+box|my\s+order|the\s+box|the\s+order)?\s*(?:to)\s+(.+)",
        r"(?:please\s+)?(?:move|take)\s+(?:my\s+box|my\s+order|it)?\s*(?:to)\s+(.+)",
        r"address\s*:\s*(.+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        value = match.group(1).strip()
        # Stop at a new line / polite ending; keep commas inside the address.
        value = re.split(r"\n|\b(?:thanks|thank you|please|regards|cheers)\b",
                         value, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        value = value.strip(" \t\"'“”")
        value = re.sub(r"[.!?]+$", "", value).strip()
        if len(value) >= 5 and not re.fullmatch(r"(?:my|the|new|address)", value, re.IGNORECASE):
            return value
    return None


def extract_meal(text):
    """Return (requested_meal, original_meal_or_None) from an explicit swap."""
    if not text:
        return None, None
    text = str(text)
    patterns = (
        r"swap\s+(?:my\s+)?(?:meal\s+)?(?:from\s+)?(.+?)\s+(?:for|to|with)\s+(.+?)(?:[.,;!?\n]|$)",
        r"(?:change|switch|replace|exchange)\s+(?:my\s+)?(?:meal\s+)?(?:from\s+)?(.+?)\s+(?:for|to|with)\s+(.+?)(?:[.,;!?\n]|$)",
        r"(?:swap|switch|change|replace|exchange)\s+(?:my\s+)?(?:meal\s+)?(?:to|for)\s+(.+?)(?:[.,;!?\n]|$)",
        r"instead\s+of\s+(.+?)\s*,?\s*(?:can|could|may|would|i'?d\s+like|i\s+want|please)?\s*(?:i\s+)?(?:have|get|want|order)\s+(.+?)(?:[.,;!?\n]|$)",
        r"(?:have|get|want)\s+(.+?)\s+instead(?:\s+of\s+(.+?))?(?:[.,;!?\n]|$)",
    )
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        if index in (0, 1):
            original, requested = match.group(1), match.group(2)
        elif index == 3:
            original, requested = match.group(1), match.group(2)
        elif index == 4:
            requested, original = match.group(1), match.group(2)
        else:
            requested, original = match.group(1), None
        requested = _clean_meal(requested)
        original = _clean_meal(original) if original else None
        if requested:
            return requested, original
    return None, None


def _clean_meal(value):
    if value is None:
        return None
    value = value.strip(" \t\"'“”")
    value = re.sub(r"\b(?:please|thanks|thank you)\b.*$", "", value, flags=re.IGNORECASE).strip()
    value = re.sub(r"[.!?]+$", "", value).strip()
    if not value or len(value) > 200:
        return None
    return value


def extract_photo(text):
    """True/False only when the message actually says something about a photo."""
    if not text:
        return None
    text = str(text).lower()
    negative = re.search(
        r"(?:no|without|don't have|do not have|cannot|couldn't|can't|unable to|didn't send|did not send)"
        r"\s+(?:a\s+|any\s+)?(?:photo|picture|image|photograph|attachment)", text)
    if negative:
        return False
    positive = re.search(
        r"(?:(?:photo|picture|image|photograph)\s+(?:is\s+|was\s+)?(?:attached|enclosed|uploaded|sent))"
        r"|(?:attached|enclosed|uploaded|sending|sent)\s+(?:a\s+|the\s+)?(?:photo|picture|image|photograph|attachment)"
        r"|(?:here|this)\s+is\s+(?:a\s+|the\s+)?(?:photo|picture|image|photograph)"
        r"|(?:see|find)\s+(?:the\s+)?(?:attached\s+)?(?:photo|picture|image|photograph)", text)
    if positive:
        return True
    if re.search(r"\b(?:photo|picture|image|photograph)\b", text):
        # Mentioned but not clearly sent: unknown, not evidence.
        return None
    return None


def extract_photo_from_fields(value):
    """Look for an attachment/photo field actually returned by the world."""
    if value is None:
        return None
    keys = find_key_values(value, lambda key: bool(re.search(
        r"(photo|picture|image|attachment|attached|has_photo|evidence)",
        str(key), re.IGNORECASE)))
    for _path, key, item in keys:
        if isinstance(item, bool):
            return item
        if isinstance(item, (list, tuple, dict)):
            if len(item) > 0:
                return True
            continue
        if isinstance(item, str):
            lowered = item.strip().lower()
            if lowered in ("false", "no", "none", "null", "0", ""):
                continue
            return True
        if item not in (None, 0):
            return True
    return None


def extract_delivery_date(text):
    """An explicit ISO date named by the customer, if any."""
    if not text:
        return None
    match = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", str(text))
    return match.group(0) if match else None


def extract_week(text):
    if not text:
        return None
    match = re.search(r"\b(20\d{2})-?W(\d{1,2})\b", str(text), re.IGNORECASE)
    if match:
        return "%s-W%02d" % (match.group(1), int(match.group(2)))
    return None


def extract_resume_week(text):
    """A pause resume point is never guessed; only read when explicit."""
    return extract_week(text)


def extract_subscription_id(value):
    """Only an explicitly returned/requested subscription id, never inferred."""
    if isinstance(value, dict):
        for key in ("subscription_id", "subscription", "sub_id"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
            if isinstance(item, dict):
                nested = first(item, ("id", "subscription_id", "ref"))
                if nested:
                    return str(nested)
    return None
