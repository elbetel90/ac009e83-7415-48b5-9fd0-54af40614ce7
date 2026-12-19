"""The allergen gate for swaps (U5, U16, G14)."""

import re

from .records import as_list, first

_ALIASES = {
    "peanut": ("peanut", "peanuts", "groundnut", "groundnuts"),
    "nut": ("nut", "nuts", "tree nut", "tree nuts", "almond", "almonds", "cashew",
            "cashews", "hazelnut", "hazelnuts", "walnut", "walnuts", "pecan",
            "pecans", "pistachio", "pistachios"),
    "milk": ("milk", "dairy", "lactose", "cheese", "butter", "cream"),
    "egg": ("egg", "eggs"),
    "wheat": ("wheat", "gluten", "flour", "bread", "pasta"),
    "soy": ("soy", "soya", "soybean", "soybeans"),
    "fish": ("fish", "cod", "salmon", "tuna", "haddock", "anchovy", "anchovies"),
    "shellfish": ("shellfish", "prawn", "prawns", "shrimp", "crab", "lobster",
                  "mussel", "mussels", "oyster", "oysters"),
    "sesame": ("sesame", "tahini"),
    "mustard": ("mustard",),
    "celery": ("celery",),
    "sulphite": ("sulphite", "sulphites", "sulfite", "sulfites", "sulphur dioxide"),
    "lupin": ("lupin", "lupine"),
    "mollusc": ("mollusc", "molluscs", "mollusk", "mollusks", "squid", "octopus"),
}


def _text(value):
    return str(value or "").strip().lower()


def declared_allergens(subscription):
    if not isinstance(subscription, dict):
        return []
    raw = first(subscription, ("allergens", "declared_allergens", "allergies"))
    return [_text(item) for item in as_list(raw) if _text(item)]


def _allergen_family(term):
    term = _text(term)
    for family, names in _ALIASES.items():
        if any(term == name or re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(name), term)
               for name in names):
            return family
    return term


def declared_families(subscription):
    return set(_allergen_family(item) for item in declared_allergens(subscription))


def meal_name(meal):
    if isinstance(meal, dict):
        return _text(first(meal, ("name", "meal", "title", "id")))
    return _text(meal)


def meal_allergens_from(meal):
    if not isinstance(meal, dict):
        return None
    for key in ("allergens", "contains", "allergen", "contains_allergens"):
        if key in meal and meal[key] is not None:
            return [_text(item) for item in as_list(meal[key]) if _text(item)]
    return None


def _mapping_for(subscription):
    if not isinstance(subscription, dict):
        return {}
    mapping = first(subscription, ("meal_allergens", "meal_allergens_map", "allergen_map"))
    if isinstance(mapping, dict):
        return {_text(key): [_text(item) for item in as_list(value) if _text(item)]
                for key, value in mapping.items()}
    return {}


def _meals(subscription):
    if not isinstance(subscription, dict):
        return []
    return as_list(first(subscription, ("meals", "meal_names", "items")))


def _known_meal_allergens(requested_meal, subscription):
    """Return (known, allergens) for a requested meal, or (False, []) if unknown."""
    requested = _text(requested_meal)
    if not requested:
        return False, []
    for meal in _meals(subscription):
        name = meal_name(meal)
        if name and (name == requested or requested in name or name in requested):
            allergens = meal_allergens_from(meal)
            if allergens is not None:
                return True, allergens
    mapping = _mapping_for(subscription)
    for name, allergens in mapping.items():
        if name == requested or requested in name or name in requested:
            return True, allergens
    return False, []


def _current_meal_names(subscription):
    names = set()
    for meal in _meals(subscription):
        name = meal_name(meal)
        if name:
            names.add(name)
    return names


def check_swap(requested_meal, subscription):
    """Return (safe, reason, matched_allergens).

    safe is True only when the requested meal is known to be free of declared
    allergens.  safe is False when it contains one.  safe is None when the meal's
    allergen content cannot be verified; the caller must then refuse/escalate.
    """
    requested = _text(requested_meal)
    if not requested:
        return None, "no requested meal", []
    declared = declared_families(subscription)
    if not declared:
        # No declared allergen: the specific allergen rule has nothing to block,
        # but the meal still has to be an explicit, known target.
        known, allergens = _known_meal_allergens(requested, subscription)
        if known or requested in _current_meal_names(subscription):
            return True, "no declared allergens", []
        return None, "requested meal allergen content is not exposed", []

    known, allergens = _known_meal_allergens(requested, subscription)
    if known:
        families = set(_allergen_family(item) for item in allergens)
        matched = sorted(declared & families)
        if matched:
            return False, "requested meal contains a declared allergen", matched
        return True, "requested meal is declared-allergen free", []

    # The meal name itself can spell a declared allergen (e.g. 'Peanut Curry').
    matched = []
    for family in declared:
        names = _ALIASES.get(family, (family,))
        if any(re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(name), requested)
               for name in names):
            matched.append(family)
    if matched:
        return False, "requested meal name contains a declared allergen", sorted(matched)

    # A meal already in the subscription's current list is safe to keep/swap to.
    if requested in _current_meal_names(subscription):
        return True, "requested meal is already on the subscription", []

    return None, "requested meal allergen content is not exposed", []


def contains_declared_allergen(requested_meal, subscription):
    safe, _reason, matched = check_swap(requested_meal, subscription)
    return safe is False, matched
