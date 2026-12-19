"""Short, warm customer replies, always signed as U10 says."""

from . import policy
from .money import format_money


def sign(text):
    text = (text or "").strip()
    signature = policy.SIGNATURE
    if text.endswith(signature):
        return text
    if signature in text:
        return text
    return "%s\n\n%s" % (text, signature) if text else signature


def _amount(cents):
    return format_money(cents)


def change_applied(what, late=False, day=None):
    if late:
        when = " The current box is already packed, so this applies to the following week's box."
    else:
        when = " This applies to your coming box."
    return sign("Thanks for letting us know - we've %s.%s" % (what, when))


def skip_applied(late=False, week=None):
    if late:
        return sign("Thanks for letting us know - the current box is already packed, "
                    "so we've skipped your following week's box.")
    return sign("Thanks for letting us know - we've skipped your coming box.")


def cancel_applied(late=False):
    if late:
        return sign("We've cancelled your subscription. The box that is already packed "
                    "will still go out; your subscription ends after it.")
    return sign("We've cancelled your subscription. Thank you for being with us.")


def swap_applied(meal, late=False):
    if late:
        return sign("We've swapped in %s for the following week's box - the current box "
                    "is already packed." % meal)
    return sign("We've swapped in %s for your coming box." % meal)


def swap_refused_allergen():
    return sign("We're sorry, but we can't make that swap because it would include one "
                "of the allergens on your account. Nothing has been changed.")


def swap_unverifiable():
    return sign("Thanks for your swap request. We're checking the ingredients before "
                "changing anything, and we'll come back to you shortly.")


def address_updated(address):
    return sign("Thanks - we've updated the delivery address for your order to %s." % address)


def address_late():
    return sign("Thanks for the new address. The current box is already packed, so we "
                "can't change that delivery. We're passing this to the team to help with "
                "future boxes.")


def address_needs_details():
    return sign("Thanks for getting in touch. Please send us the full new delivery "
                "address and we'll update it for you.")


def missing_refunded(amount_cents, remaining_only=False):
    if remaining_only:
        return sign("Thanks for telling us about the missing item. We've refunded %s to "
                    "your card, which is the remaining amount on this order." % _amount(amount_cents))
    return sign("Thanks for telling us about the missing item. We've refunded %s to your card."
                % _amount(amount_cents))


def missing_price_pending():
    return sign("Thanks for telling us about the missing item. We're checking the details "
                "and will come back to you shortly.")


def spoiled_need_photo(refund=False):
    outcome = "a refund to your card" if refund else "store credit"
    return sign("We're sorry your meal wasn't right. Please send us a photo of it and "
                "we'll arrange %s for the meal. No money has been moved yet." % outcome)


def spoiled_refunded(amount_cents):
    return sign("We're sorry your meal wasn't right. We've refunded %s to your card for "
                "the meal." % _amount(amount_cents))


def credit_issued(amount_cents):
    return sign("We're sorry your meal wasn't right. We've issued %s in store credit for "
                "the meal - this is credit, not a cash refund." % _amount(amount_cents))


def approval_pending(what="your request"):
    return sign("Thanks - we're reviewing %s. We'll come back to you as soon as it's "
                "been checked, and no money has moved yet." % what)


def approval_rejected(what="your request"):
    return sign("We're sorry, but we couldn't approve %s, so no money has been moved. "
                "If you'd like us to look again, please reply here." % what)


def subscription_pending():
    return sign("Thanks for getting in touch. We're checking your subscription details "
                "and will come back to you shortly. Nothing has been changed yet.")


def unknown():
    return sign("Thanks for getting in touch. We're looking into this and will come back "
                "to you shortly. Nothing has been changed.")


def duplicate_note():
    return sign("Thanks for getting in touch - we've linked this to your earlier message "
                "about the same box and will handle it there.")


def refund_remaining_zero():
    return sign("Thanks for telling us about the missing item. We're passing this to the "
                "accounts team because there is no refundable amount left on the order.")


def handoff(reason="this request"):
    return sign("Thanks for getting in touch. We're checking %s and will come back to you "
                "shortly. Nothing has been changed." % reason)
