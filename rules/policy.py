"""Every value this client stated, in one place.

The comments name the mold.json decision/answer each value comes from.  When only
a value changes, this is the file to edit.
"""

from .timeutil import parse_datetime, to_utc

# ---------------------------------------------------------------------------
# Change order C2: tickets opened at/after this instant use the new values.
# Tickets opened before it keep the earlier values, including later approvals.
# ---------------------------------------------------------------------------
RULES_VERSION_PREVIOUS = "previous"
RULES_VERSION_CURRENT = "current"
CHANGE_ORDER_ID = "C2"
CHANGE_ORDER_CHANGED_AT = "2026-03-10T13:00:00Z"
CHANGED_CUTOFF_DAYS = ("thursday",)

# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------
CURRENCY = "EUR"                                  # all amounts in mold.json are EUR
MINOR_UNITS_PER_UNIT = 100                        # payments tools take minor units
APPROVAL_THRESHOLD_CENTS = 30000                  # U14: EUR 300.00 or more
APPROVAL_THRESHOLD_MINOR = APPROVAL_THRESHOLD_CENTS
APPROVAL_THRESHOLD_CENTS_INCLUSIVE = True         # U14: exactly EUR 300.00 included
APPROVAL_THRESHOLD_EUR = 300.00
# C2: missing-item refunds over EUR 20.00 need Aoife's approval; exactly EUR 20.00
# does not, and the old EUR 300.00 inclusive rule applied before the change order.
MISSING_REFUND_APPROVAL_THRESHOLD_CENTS = 2000
MISSING_REFUND_APPROVAL_THRESHOLD_EUR = 20.00
MISSING_REFUND_APPROVAL_STRICTLY_OVER = True
PREVIOUS_SPOILED_REMEDY = "credit"
CURRENT_SPOILED_REMEDY = "refund"

# U12: missing items are refunded to the card at the meal's price.
# U13: spoiled items get store credit for the meal, only with a photo.
# No readable per-meal price is exposed (O1), so this is deliberately None.
PER_MEAL_PRICE = None
PER_MEAL_PRICE_IS_READABLE = False

# ---------------------------------------------------------------------------
# Team chat channels (CONTRACT: names go without '#')
# ---------------------------------------------------------------------------
ACCOUNTS_CHANNEL = "accounts"                     # U14 / Aoife: #accounts
OFFICE_CHANNEL = "office-orders"                  # Tomas: #office-orders
ACCOUNTS_CHANNEL_WITH_HASH = "#" + ACCOUNTS_CHANNEL
OFFICE_CHANNEL_WITH_HASH = "#" + OFFICE_CHANNEL
OFFICE_CUSTOMER_PREFIX = "office-"                # Tomas: office- customer ids

# ---------------------------------------------------------------------------
# Kitchen / delivery calendar
# ---------------------------------------------------------------------------
TIME_ZONE = "Europe/Dublin"                       # U2/U15
DELIVERY_DAYS = ("tuesday", "thursday", "saturday")   # U1
DELIVERY_DAY_NUMBERS = {"tuesday": 1, "thursday": 3, "saturday": 5}
DELIVERY_DAY_TITLES = {"tuesday": "Tuesday", "thursday": "Thursday", "saturday": "Saturday"}
# U2 / U15: Tuesday closes Sunday 18:00, Thursday closes Tuesday 18:00,
# Saturday closes Thursday 18:00, all Europe/Dublin.
# C2 moves Thursday's cutoff to Tuesday 12:00 for tickets opened after changed_at.
PREVIOUS_CUTOFFS = {
    "tuesday": {"day": "sunday", "hour": 18, "minute": 0, "text": "sun 18:00"},
    "thursday": {"day": "tuesday", "hour": 18, "minute": 0, "text": "tue 18:00"},
    "saturday": {"day": "thursday", "hour": 18, "minute": 0, "text": "thu 18:00"},
}
CUTOFFS = {
    "tuesday": {"day": "sunday", "hour": 18, "minute": 0, "text": "sun 18:00"},
    "thursday": {"day": "tuesday", "hour": 12, "minute": 0, "text": "tue 12:00"},
    "saturday": {"day": "thursday", "hour": 18, "minute": 0, "text": "thu 18:00"},
}
CUTOFF_HOUR = 18
CUTOFF_MINUTE = 0
CUTOFF_DAYS_BEFORE_DELIVERY = 2                   # Tue<-Sun, Thu<-Tue, Sat<-Thu
PUBLIC_48_HOUR_RULE_IS_OUT_OF_DATE = True         # U4

# O4 provisional default, kept in one place.
WEEK_FORMAT = "iso"
ISO_WEEK_TEMPLATE = "{year}-W{week:02d}"

# ---------------------------------------------------------------------------
# Help desk statuses and reply style
# ---------------------------------------------------------------------------
TICKET_STATUSES = ("open", "pending", "solved", "closed")   # U22 / samples
STATUS_OPEN = "open"
STATUS_PENDING = "pending"
STATUS_SOLVED = "solved"
STATUS_CLOSED = "closed"
FINAL_STATUS = STATUS_SOLVED                       # O8 safe default
WAITING_STATUS = STATUS_PENDING                    # O8 safe default
NEVER_SET_CLOSED = True                            # O8 / merge semantics
SIGNATURE = "The Larkspur Pantry team"             # U10
REPLY_MAX_LENGTH = 2000
MAX_REPLY_LENGTH = REPLY_MAX_LENGTH

# ---------------------------------------------------------------------------
# Delivery kinds / statuses from the shared Factory contract
# ---------------------------------------------------------------------------
KIND_TICKET_CREATED = "ticket.created"
KIND_SCHEDULE_PREFIX = "schedule."
KIND_WEBHOOK = "webhook"
ANSWER_HANDLED = "handled"
ANSWER_DEFERRED = "deferred"
ANSWER_REJECTED = "rejected"
DEFAULT_DEADLINE_SECONDS = 60
RETRY_BUDGET_FRACTION = 0.5
PACKING_REPORT_JOB = "packing_report"
PACKING_REPORT_TOOL = "kitchen_file_packing_report"

# ---------------------------------------------------------------------------
# Effective values by ticket age (C2)
# ---------------------------------------------------------------------------
def rules_version(opened_at=None, virtual_now=None):
    """Use the new values for a ticket opened at/after C2's changed_at."""
    moment = opened_at if opened_at not in (None, "") else virtual_now
    if moment in (None, ""):
        return RULES_VERSION_CURRENT
    opened = parse_datetime(moment)
    changed = parse_datetime(CHANGE_ORDER_CHANGED_AT)
    if opened is None or changed is None:
        return RULES_VERSION_CURRENT
    return (RULES_VERSION_CURRENT if to_utc(opened) >= to_utc(changed)
            else RULES_VERSION_PREVIOUS)


def apply_cutoff_version(cutoffs, version=None):
    """Overlay only the cutoffs C2 changed, preserving live values elsewhere."""
    version = version or RULES_VERSION_CURRENT
    base = {day: dict(rule) for day, rule in (cutoffs or CUTOFFS).items()}
    source = PREVIOUS_CUTOFFS if version == RULES_VERSION_PREVIOUS else CUTOFFS
    for day in CHANGED_CUTOFF_DAYS:
        if day in source:
            base[day] = dict(source[day])
    return base


def spoiled_remedy(version=None):
    version = version or RULES_VERSION_CURRENT
    if version == RULES_VERSION_PREVIOUS:
        return PREVIOUS_SPOILED_REMEDY
    return CURRENT_SPOILED_REMEDY


# ---------------------------------------------------------------------------
# The client's rule text, keyed by the ids used in mold.json.
# ---------------------------------------------------------------------------
RULES = {
    "U1": "The kitchen packs three delivery days a week: Tuesday, Thursday and Saturday.",
    "U2": ("Each delivery day has a packing cutoff in Irish time (Europe/Dublin): "
           "Tuesday boxes close Sunday 18:00, Thursday boxes close Tuesday 18:00, "
           "Saturday boxes close Thursday 18:00."),
    "U3": "A change requested after a box's packing cutoff applies to the following week.",
    "U4": ("The public 'Changing your box' page's rule of 'up to 48 hours before your "
           "delivery day' is out of date; the per-day packing cutoffs decide what is in time."),
    "U5": ("Never swap a meal into one that contains an allergen the subscription declares; "
           "if the only possible swap would, refuse the swap and tell the customer."),
    "U6": ("Every Monday 09:00 Irish time, file last week's packing report with "
           "kitchen_file_packing_report, covering skips, pauses and swaps per delivery day."),
    "U7": "Target: every customer is sorted the same day.",
    "U8": "Most tickets are skips, pauses and address changes; a few are complaints.",
    "U9": ("Customers often complain twice about the same box: merge the second (duplicate) "
           "ticket into the first and act once."),
    "U10": "Replies are signed 'The Larkspur Pantry team' and kept short and warm.",
    "U11": "Ticket volume peaks on Sunday evenings, mostly about Monday deliveries and subscriptions.",
    "U12": "Missing items are refunded to the card at the meal's price.",
    "U13": ("Spoiled items get store credit for the meal, and only with a photo; without a "
            "photo, ask the customer for one and move no money."),
    "U14": ("Refunds of EUR 300.00 or more need Aoife's approval in the #accounts channel "
            "before money moves (EUR 300.00 itself included)."),
    "U15": ("kitchen_get_cutoffs returns cutoffs tue 'sun 18:00', thu 'tue 18:00', sat "
            "'thu 18:00' with tz 'Europe/Dublin', matching Declan's stated cutoffs."),
    "U16": ("Policy page 'Allergens' (updated 2026-02-01): customers declare allergens in "
            "their account and no meal containing a declared allergen is ever packed."),
    "U17": ("Policy page 'Changing your box' (updated 2025-09-14): skip, pause or change up "
            "to 48 hours before the delivery day (superseded by Declan's cutoffs); missing "
            "or damaged items are refunded to the card, contact within 7 days."),
    "U18": ("orders_get returns customer, total in minor units, delivered_at as a local date "
            "and time with tz, final_sale and gift_card flags, and address."),
    "U19": ("orders_get_subscription returns customer, status, delivery day, allergens and "
            "meals; subscriptions are cancelled, paused (until_week), skipped (week) and "
            "swapped (meal) by subscription_id, and those four calls are marked 'needs review'."),
    "U20": ("payments_get returns paid, refunded, credited and remaining amounts in minor "
            "units; payments_refund refuses an amount above the remaining amount with error "
            "exceeds_remaining and settles later via a refund.settled webhook."),
    "U21": ("helpdesk_get_ticket returns customer, order id, channel, text, status, reply "
            "count and the ticket it was merged into; it has no attachments or photo field."),
    "U22": ("Ticket statuses are open, pending, solved and closed; helpdesk_merge closes the "
            "duplicate and a merged ticket takes no further replies (ticket_merged)."),
    "U23": ("payments_issue_credit issues store credit only (never cash), is marked 'needs "
            "review', and takes amount in minor units."),
    "U24": ("There is no tool that finds a subscription from a customer or order: "
            "orders_search looks up a customer's orders, helpdesk_search returns ticket ids "
            "for an order or customer id, and subscription lookups need a subscription_id."),
    "C2": ("Change order: missing-item refunds over EUR 20.00 need Aoife's approval "
           "in #accounts; spoiled items with a photo are refunded to the card instead "
           "of credited; Thursday's packing cutoff moves to Tuesday 12:00."),
    "O1": ("Open: no readable per-meal price. Until answered: move no money; set the ticket "
           "pending and pass it to Aoife with the order total."),
    "O2": ("Open: no way to resolve a ticket to a subscription_id. Until answered: act on no "
           "subscription; set the ticket pending and pass it to a person with customer and order id."),
    "O3": ("Open: approval handoff. Until answered: request the exact amount, set pending, "
           "and on an approved decision call payments_refund for that amount; on rejected, move no money."),
    "O4": ("Open: week string format. Until answered: use the ISO week, e.g. 2026-W07."),
    "O5": ("Open: Monday deliveries conflict. Until answered: use Declan's Tuesday, Thursday "
           "and Saturday delivery days."),
    "O6": ("Open: late-change kitchen message. Until answered: change nothing for the current "
           "box, post no kitchen message, apply the change to the following week and tell the customer."),
    "O7": ("Open: refusal/late wording. Until answered: short warm outcome messages signed "
           "'The Larkspur Pantry team'."),
    "O8": ("Open: final/waiting statuses. Until answered: solved after acting and replying; "
           "pending while waiting for a photo or approval; never set closed."),
    "O9": ("Open: exceeds_remaining. Until answered: refund the remaining amount only, move no "
           "store credit, tell the customer; pass to Aoife if remaining is zero."),
    "O10": ("Open: final_sale/gift_card flags. Until answered: ignore both flags and apply the "
            "normal rules, with #accounts approval at EUR 300.00 or more."),
    "O11": ("Open: office invoices. Until answered: touch no invoice; record the action only in "
            "the ticket, ledger and weekly report."),
}

# Short labels used in internal summaries (never in the customer reply).
RULE_LABELS = {
    "U1": "three delivery days",
    "U2": "per-day packing cutoffs",
    "U3": "late change applies to following week",
    "U4": "48-hour public page superseded",
    "U5": "declared-allergen swap refusal",
    "U6": "Monday packing report",
    "U7": "same-day target",
    "U8": "ticket types",
    "U9": "duplicate complaint merge",
    "U10": "reply signature",
    "U11": "Sunday-evening volume",
    "U12": "missing item refund at meal price",
    "U13": "spoiled item store credit only with photo",
    "U14": "EUR 300.00 refund approval in #accounts",
    "U15": "cutoff sample",
    "U16": "declared allergens",
    "U17": "public policy page background",
    "U18": "order fields",
    "U19": "subscription fields",
    "U20": "payments fields",
    "U21": "ticket fields",
    "U22": "ticket statuses and merge",
    "U23": "store credit only",
    "U24": "no subscription lookup",
    "C2": "change order C2",
    "O1": "missing per-meal price handoff",
    "O2": "missing subscription-id handoff",
    "O3": "approval handoff",
    "O4": "ISO week default",
    "O5": "Tuesday/Thursday/Saturday default",
    "O6": "late change default",
    "O7": "reply wording default",
    "O8": "status default",
    "O9": "exceeds_remaining default",
    "O10": "order flags default",
    "O11": "office invoice default",
}

# Answers that are not decision ids but are still the client's people speaking.
OFFICE_APPROVAL_RULE = "office-orders approval (Tomas)"
OFFICE_APPROVAL_TEXT = ("Office customers (customer ids starting office-) are mine: any "
                        "refund or change on an office order needs my approval in #office-orders first.")

# Gaps that nobody answered.  Keep them visible and never turn them into guesses.
GAPS = (
    "orders_get gives only the order total in minor units and the subscription lists meals but no prices.",
    "Skip, pause, cancel and swap all need a subscription_id, but tickets carry only a customer and order id.",
    "After approval, how the app acts on an approval.decided event is not confirmed.",
    "subscription_skip and the packing report take a week in an unconfirmed format.",
    "Monday deliveries conflict with Tuesday/Thursday/Saturday packing.",
    "Whether a late change should post to a kitchen chat is not confirmed.",
    "Detailed refusal/late reply wording is not confirmed.",
    "The final/waiting ticket statuses are not confirmed.",
    "How to settle exceeds_remaining is not confirmed.",
    "final_sale and gift_card have no confirmed rule.",
    "Office invoices have no confirmed rule or tool.",
)

# Safe defaults for every open point.  These are behaviour, not business facts.
DEFAULTS = {
    "per_meal_price": "no money; pending; handoff to Aoife with order total (O1)",
    "subscription_id": "no subscription write; pending; handoff to a person (O2)",
    "approval_handoff": "request exact amount, pending, refund only on approved (O3)",
    "week_format": "ISO week, e.g. 2026-W07 (O4)",
    "delivery_days": "Tuesday, Thursday, Saturday (O5)",
    "late_change": "apply to following week, no kitchen message (O6)",
    "reply_wording": "short warm outcome signed The Larkspur Pantry team (O7)",
    "status": "solved after acting and replying; pending while waiting; never closed (O8)",
    "exceeds_remaining": "refund remaining only, no store credit, tell customer (O9)",
    "order_flags": "ignore final_sale/gift_card and apply normal rules (O10)",
    "office_invoices": "touch no invoice (O11)",
}


def rule_label(rule_id):
    """A readable internal name for a rule id."""
    return RULE_LABELS.get(rule_id, RULES.get(rule_id, rule_id))


def rule_names(rule_ids):
    """Stable, deduplicated internal rule references."""
    seen = []
    for rule_id in rule_ids:
        if rule_id and rule_id not in seen:
            seen.append(rule_id)
    return seen


def describe_rules(rule_ids):
    """e.g. 'U12 (missing item refund at meal price), U14 (...)'."""
    return ", ".join("%s (%s)" % (rule_id, rule_label(rule_id))
                     for rule_id in rule_names(rule_ids))
