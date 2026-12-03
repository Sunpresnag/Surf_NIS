"""Calculate a D+2 order from expected sales and the stock available at closing."""

from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil, isfinite


DAY = timedelta(days=1)


@dataclass
class ProjectedLot:
    remaining: float
    expires_on: date


@dataclass(frozen=True)
class Recommendation:
    quantity: int | None
    status: str
    unmet_target_afternoon: float = 0
    unmet_following_morning: float = 0
    unmet_target_morning: float = 0


def consume(lots, demand):
    """Consume projected stock in FIFO order and return projected unmet sales."""
    for lot in lots:
        supplied = min(demand, lot.remaining)
        lot.remaining -= supplied
        demand -= supplied
    return demand


def close(lots, day):
    return [lot for lot in lots if lot.remaining > 0 and lot.expires_on > day]


def valid_quantity(needed, pack, minimum, cap):
    if needed == 0:
        return 0, "zero_order"
    minimum_pack = ceil(max(1, minimum) / pack) * pack
    quantity = ceil(max(minimum_pack, needed) / pack) * pack
    if cap is None or quantity <= cap:
        return quantity, "recommended"
    allowed = cap // pack * pack
    if allowed < minimum_pack:
        return None, "package_constraints_conflict"
    return allowed, "quantity_capped"


def recommend(day, life, stock, scheduled, expected, *, pack=1, minimum=0, cap=None):
    """Project tomorrow, the target date and the following morning without the new order."""
    if stock is None:
        return Recommendation(None, "missing_stock_snapshot")
    if scheduled is None:
        return Recommendation(None, "missing_delivery_schedule")
    if expected is None:
        return Recommendation(None, "missing_forecast")
    if (life not in (1, 2) or pack < 1 or minimum < 0 or (cap is not None and cap < 0)
            or len(expected) != 5 or any(not isfinite(qty) or qty < 0 for qty in expected)):
        raise ValueError("Invalid shelf life, ordering limits or forecast")
    tomorrow, target = day + DAY, day + 2 * DAY
    lots = [ProjectedLot(lot.remaining, lot.expires_on) for lot in stock]
    if any(lot.remaining < 0 or lot.expires_on <= day for lot in lots):
        raise ValueError("Stock snapshot must contain only usable lots at cutoff")
    for delivery, quantity in scheduled.items():
        if delivery not in (tomorrow, target) or quantity < 0:
            raise ValueError("Unexpected known delivery in the projection window")

    consume(lots, expected[0])
    if scheduled.get(tomorrow):
        lots.append(ProjectedLot(scheduled[tomorrow], tomorrow + (life - 1) * DAY))
    consume(lots, expected[1])
    lots = close(lots, tomorrow)

    unmet_target_morning = consume(lots, expected[2])
    if scheduled.get(target):
        lots.append(ProjectedLot(scheduled[target], target + (life - 1) * DAY))
    unmet_target = consume(lots, expected[3])
    lots = close(lots, target)
    unmet_following = consume(lots, expected[4]) if life == 2 else 0
    # Suppress floating-point noise at whole unit boundaries.
    units = max(0, ceil(unmet_target + unmet_following - 1e-12))
    quantity, status = valid_quantity(units, pack, minimum, cap)
    return Recommendation(quantity, status, unmet_target, unmet_following, unmet_target_morning)


def control_cases():
    day = date(2025, 7, 7)
    cases = [
        ("expiry_before_target", 2, [ProjectedLot(1, day + DAY)], {}, (0, 0, 0, 2, 0), {}, 2, "recommended"),
        ("known_delivery_once", 2, [], {day + DAY: 4}, (0, 1, 1, 3, 2), {}, 3, "recommended"),
        ("shortage_before_receipt", 1, [], {}, (0, 0, 1, 2, 0), {}, 2, "recommended"),
        ("package_constraints", 1, [], {}, (0, 0, 0, 3, 0), {"pack": 4, "cap": 3}, None,
         "package_constraints_conflict"),
        ("missing_snapshot", 1, None, {}, (0, 0, 0, 2, 0), {}, None, "missing_stock_snapshot"),
        ("missing_schedule", 1, [], None, (0, 0, 0, 2, 0), {}, None, "missing_delivery_schedule"),
        ("zero_order", 1, [], {}, (0, 0, 0, 0, 0), {}, 0, "zero_order"),
    ]
    evidence = []
    for name, life, stock, schedule, demand, limits, quantity, status in cases:
        result = recommend(day, life, stock, schedule, demand, **limits)
        assert (result.quantity, result.status) == (quantity, status), name
        evidence.append({"case": name, **vars(result)})
    assert evidence[1]["unmet_target_afternoon"] == 1 and evidence[1]["unmet_following_morning"] == 2
    assert evidence[2]["unmet_target_morning"] == 1
    return evidence


if __name__ == "__main__":
    import json

    print(json.dumps(control_cases(), ensure_ascii=False, indent=2))
