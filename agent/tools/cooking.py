"""Preview and apply confirmed ingredient use against exact pantry lots."""

from datetime import date
from decimal import Decimal
from math import isfinite

from .ingredient_names import normalize_name
from .recipe_search import ingredient_conversion, lot_date_priority, seasoning_teaspoons_per_unit, validate_pantry


def _validate(pantry, as_of_date):
    issue = validate_pantry(pantry)
    if issue:
        raise ValueError(issue["message"])
    try:
        if date.fromisoformat(as_of_date).isoformat() == as_of_date:
            return
    except (TypeError, ValueError):
        pass
    raise ValueError("Enter a valid planning date before recording what you cooked.")


def _usable(lot, as_of_date):
    expiry = lot.get("expires_on")
    return lot["quantity"] > 0 and (not expiry or expiry >= as_of_date)


def suggested_usage(pantry, ingredients, as_of_date):
    _validate(pantry, as_of_date)
    if not isinstance(ingredients, list):
        raise ValueError("Recipe ingredients must be a list.")
    if validate_pantry(ingredients):
        raise ValueError("Recipe amounts need a name, quantity and supported unit.")
    # Use the same date priority as recipe recommendations.
    order = sorted(
        (i for i, lot in enumerate(pantry) if _usable(lot, as_of_date)),
        key=lambda i: lot_date_priority(pantry[i]),
    )
    used = {i: Decimal(0) for i in order}
    for item in ingredients:
        name = normalize_name(item["name"])
        remaining = Decimal(str(item["quantity"]))
        for i in order:
            lot = pantry[i]
            if name != normalize_name(lot["name"]):
                continue
            factor = ingredient_conversion(name, lot["unit"], item["unit"])
            if factor is None:
                continue
            lot_factor = Decimal(str(factor))
            amount = min(remaining / lot_factor, Decimal(str(lot["quantity"])) - used[i])
            used[i] += amount
            remaining -= amount * lot_factor
            if remaining <= Decimal("0.000000001"):
                break
    lots = []
    for index in order:
        item = pantry[index]
        estimate = {"index": index, "quantity": float(used[index])}
        if item['unit'] != 'tsp':
            teaspoons = seasoning_teaspoons_per_unit(normalize_name(item['name']), item['unit'])
            if teaspoons is not None:
                estimate['teaspoons_per_unit'] = teaspoons
        lots.append(estimate)
    return lots


def deduct_usage(pantry, usage, as_of_date):
    _validate(pantry, as_of_date)
    if not isinstance(usage, list) or not usage:
        raise ValueError("Enter a positive amount for at least one ingredient you used.")
    deductions = {}
    for entry in usage:
        if not isinstance(entry, dict) or entry.keys() != {"index", "quantity"}:
            raise ValueError("Select a pantry lot and enter its actual amount used.")
        index, amount = entry["index"], entry["quantity"]
        if type(index) is not int or index in deductions or not 0 <= index < len(pantry):
            raise ValueError("Each pantry lot can appear once. Reopen the cooking form and try again.")
        if type(amount) not in (int, float) or not 0 < amount <= pantry[index]["quantity"] or not isfinite(amount):
            raise ValueError(f"Enter an amount within the available stock of {pantry[index]['name']}.")
        if not _usable(pantry[index], as_of_date):
            raise ValueError(f"{pantry[index]['name']} is expired or unavailable on the planning date.")
        deductions[index] = amount

    updated = []
    for index, lot in enumerate(pantry):
        if index not in deductions:
            updated.append(lot)
            continue
        left = Decimal(str(lot["quantity"])) - Decimal(str(deductions[index]))
        if left > 0:
            updated.append({**lot, "quantity": float(left)})
    return updated
