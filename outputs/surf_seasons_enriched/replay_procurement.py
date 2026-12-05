"""Replay Surf FIFO on normalized public hourly sales, with simulated supply."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import mean, median, quantiles
import json
import math
import random
import sys

import pandas as pd

HERE = Path(__file__).resolve().parent
SURF = HERE.parent / "surf_seasons_2024_2025_d2"
sys.path.insert(0, str(HERE.parent / "surf_seasons_d2_procurement"))
from recommend_order import DAY, ProjectedLot, close, consume, recommend

POLICIES = ("calendar_median", "site_hgb", "min_max", "calendar_guard")
DEMAND_VARIANTS = ("observed_lower", "imputed")
SCENARIOS = ("on_time_full", "disruptions")
SEED = 20261205
TEST_DAYS = 21


@dataclass(frozen=True)
class Calibration:
    sku: str
    surf_sku: str
    life: int
    multiplier: float
    external_daily_mean: float
    surf_daily_mean: float
    morning_share: float
    morning_mean: float
    afternoon_mean: float
    weekdays: dict
    minimum: int
    maximum: int


@dataclass(frozen=True)
class Shipment:
    sku: str
    placed_on: date
    scheduled_on: date
    quantity: int
    shifted: bool = False


def dates_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def halves(hourly, sku, days, multiplier):
    """Use earlier available hours only. Return observed and partially imputed daily intervals."""
    patterns, hours = defaultdict(list), defaultdict(list)
    result = {}
    groups = {day: rows for day, rows in hourly.groupby("date", sort=False)}
    for day in days:
        rows = groups[day].sort_values("hour")
        observed, adjusted = [0.0, 0.0], [0.0, 0.0]
        for row in rows.itertuples(index=False):
            interval = int(row.hour >= 11)
            key = (day.weekday(), row.hour)
            value = row.sales
            observed[interval] += value
            if row.stockout:
                earlier = patterns[key] if len(patterns[key]) >= 2 else hours[row.hour]
                if not earlier:
                    earlier = patterns[key]
                if earlier:
                    value = max(value, median(earlier))
            else:
                patterns[key].append(value)
                hours[row.hour].append(value)
            adjusted[interval] += value
        def rounded(values):
            return tuple(math.floor(value * multiplier + 0.5) for value in values)
        result[day, sku] = rounded(observed), rounded(adjusted)
    return result


def load_and_calibrate(input_path):
    hourly = pd.read_csv(input_path, dtype={"store_id": str, "product_id": str}, parse_dates=["date"])
    hourly["date"] = hourly["date"].dt.date
    hourly["sku"] = "S" + hourly["store_id"] + "-P" + hourly["product_id"]
    keys = ["sku", "date", "hour"]
    required = ["store_id", "product_id", "date", "hour", "sales", "stockout"]
    if (hourly.empty or hourly[required].isna().any().any() or hourly.duplicated(keys).any()
        or not hourly["hour"].isin(range(24)).all() or not hourly["stockout"].isin([0, 1]).all()
        or not hourly["sales"].map(math.isfinite).all() or hourly["sales"].lt(0).any()):
        raise ValueError("Expected complete nonnegative hourly sales and binary stockout flags")
    days = dates_between(hourly["date"].min(), hourly["date"].max())
    scopes = dict(tuple(hourly.groupby("sku")))
    expected_hours = 24 * len(days)
    if any(len(part) != expected_hours for part in scopes.values()) or len(days) <= TEST_DAYS + 29:
        raise ValueError("Every product needs the same contiguous calendar and 24 input hours a day")
    first = days[-TEST_DAYS]
    calibration_end = first - 2 * DAY
    first_train = hourly.loc[hourly["date"].le(calibration_end)]
    external_means = first_train.groupby("sku")["sales"].sum() / len(dates_between(days[0], calibration_end))
    surf = pd.read_csv(SURF / "daily.csv")
    surf_train = surf.loc[surf["date"].between("2024-01-01", calibration_end.isoformat())]
    supplied = surf_train.loc[surf_train["received_qty"].gt(0), "sku_id"].unique()
    surf_means = surf_train.loc[surf_train["sku_id"].isin(supplied)].groupby("sku_id")["sold_qty"].mean()
    catalog = pd.read_csv(SURF / "Product_Dictionary.csv").set_index("sku_id")
    if len(scopes) != len(surf_means) or (external_means <= 0).any():
        raise ValueError("Expected 20 positively observed external products for the fixed 20-SKU scale mapping")

    def rank(series):
        return sorted(series.index, key=lambda sku: (series[sku], sku))

    daily, calibration = {}, {}
    train_days = dates_between(days[0], calibration_end)
    for sku, surf_sku in zip(rank(external_means), rank(surf_means), strict=True):
        scale = surf_means[surf_sku] / external_means[sku]
        daily.update(halves(scopes[sku], sku, days, scale))
        observed = [daily[day, sku][0] for day in train_days]
        early, late = zip(*observed, strict=True)
        life = int(catalog.at[surf_sku, "shelf_life_days"])
        if life not in (1, 2):
            raise ValueError(f"Unsupported reference shelf life: {surf_sku}")
        service = late if life == 1 else [tail + next_morning for tail, next_morning in zip(late[:-1], early[1:], strict=True)]
        _, p50, p75 = quantiles(service, n=4, method="inclusive")
        minimum = max(1, math.ceil(p50))
        maximum = max(minimum + 1, math.ceil(p75))
        totals = [sum(pair) for pair in observed]
        weekdays = {weekday: median(total for day, total in zip(train_days, totals, strict=True) if day.weekday() == weekday)
                    for weekday in range(7)}
        share = sum(early) / sum(totals) if sum(totals) else 0
        calibration[sku] = Calibration(sku, surf_sku, life, float(scale), float(external_means[sku]), float(surf_means[surf_sku]),
                                       share, mean(early), mean(late), weekdays, minimum, maximum)
    return days, first, calibration_end, daily, calibration, hourly


def days_events(skus, start, end):
    rng = random.Random(SEED)
    events = {}
    for day in dates_between(start, end):
        for sku in skus:
            draw = rng.random()
            events[day, sku] = "delay_1d" if draw < .12 else "delay_2d" if draw < .16 else "fill_70pct" if draw < .26 else "full"
    return events


def fifo_decision(day, item, forecast, tomorrow, following, lots, scheduled):
    share = item.morning_share
    expected = (share * tomorrow, (1 - share) * tomorrow, share * forecast,
                (1 - share) * forecast, share * following)
    return recommend(day, item.life, lots, scheduled, expected).quantity


def minmax_decision(day, item, lots, scheduled):
    tomorrow = day + DAY
    projection = [ProjectedLot(lot.remaining, lot.expires_on) for lot in lots]
    consume(projection, item.morning_mean)
    if scheduled.get(tomorrow):
        projection.append(ProjectedLot(scheduled[tomorrow], tomorrow + (item.life - 1) * DAY))
    consume(projection, item.afternoon_mean)
    projection = close(projection, tomorrow)
    consume(projection, item.morning_mean)
    target_stock = sum(lot.remaining for lot in projection) + scheduled.get(day + 2 * DAY, 0)
    return max(0, math.ceil(item.maximum - target_stock - 1e-12)) if target_stock + 1e-12 < item.minimum else 0


def choose_orders(policy, day, calibration, lots, pipeline, sales, model):
    if any(max(history) > day for history in sales.values()):
        raise AssertionError("Future sale visible at the order cutoff")
    target = day + 2 * DAY
    model_forecasts = model.predict(sales, day) if policy in ("site_hgb", "calendar_guard") else {}
    orders = {}
    for sku, item in calibration.items():
        scheduled = {
            due: sum(shipment.quantity for shipment in pipeline.get(due, []) if shipment.sku == sku)
            for due in (day + DAY, target)
        }
        calendar = tuple(item.weekdays[date_.weekday()] for date_ in (day + DAY, target, target + DAY))
        if policy == "min_max":
            quantity = minmax_decision(day, item, lots[sku], scheduled)
        elif policy == "calendar_median":
            quantity = fifo_decision(day, item, calendar[1], calendar[0], calendar[2], lots[sku], scheduled)
        else:
            if sku not in model_forecasts:
                raise AssertionError(f"Missing HGB prediction for complete history: {sku} at {day}")
            a = sales[sku][day - 6 * DAY].quantity
            c = sales[sku][day - 4 * DAY].quantity if item.life == 2 else 0
            quantity = fifo_decision(day, item, model_forecasts[sku], a, c, lots[sku], scheduled)
            if policy == "calendar_guard":
                base = fifo_decision(day, item, calendar[1], calendar[0], calendar[2], lots[sku], scheduled)
                quantity = max(quantity, math.ceil(base / 2))
        if quantity is None or quantity < 0:
            raise AssertionError(f"Invalid order: {sku}, {day}, {quantity}")
        orders[sku] = quantity
        if quantity:
            pipeline[target].append(Shipment(sku, day, target, quantity))
    return orders


def pending_units(pipeline, sku):
    return sum(shipment.quantity for shipments in pipeline.values() for shipment in shipments if shipment.sku == sku)


def deliver(day, due, pipeline, events):
    arrivals, cancelled, delayed, received_late = Counter(), Counter(), Counter(), Counter()
    for shipment in due:
        sku, quantity = shipment.sku, shipment.quantity
        event = events.get((shipment.scheduled_on, sku), "full") if not shipment.shifted else "full"
        if event.startswith("delay"):
            lateness = 1 if event == "delay_1d" else 2
            pipeline[day + lateness * DAY].append(Shipment(sku, shipment.placed_on, shipment.scheduled_on, quantity, True))
            delayed[sku] += quantity
            continue
        received = quantity * 7 // 10 if event == "fill_70pct" else quantity
        arrivals[sku] += received
        cancelled[sku] += quantity - received
        if shipment.shifted:
            received_late[sku] += received
    return arrivals, cancelled, delayed, received_late


def replay(policy, variant, scenario, days, cutoff, first, daily, calibration, model, original_sales, events, sale_class, close_time):
    sales = deepcopy(original_sales)
    lots = {sku: [] for sku in calibration}
    pipeline = defaultdict(list)
    bridge = cutoff + DAY
    for sku, item in calibration.items():
        if item.life == 2:
            lots[sku].append(ProjectedLot(math.ceil(item.morning_mean), bridge))
        quantity = math.ceil(item.weekdays[bridge.weekday()])
        if quantity:
            pipeline[bridge].append(Shipment(sku, cutoff - DAY, bridge, quantity))

    # Save the expected quantity by contractual delivery day, independently of actual receipt.
    orders_by_target = {first: choose_orders(policy, cutoff, calibration, lots, pipeline, sales, model)}
    results = []
    variant_index = DEMAND_VARIANTS.index(variant)
    for day in dates_between(bridge, days[-1]):
        opening_stock = {sku: int(sum(lot.remaining for lot in lots[sku])) for sku in calibration}
        opening_pending = {sku: pending_units(pipeline, sku) for sku in calibration}
        before = {}
        for sku in calibration:
            demand = daily[day, sku][variant_index if day >= first else 0]
            before[sku] = demand, int(consume(lots[sku], demand[0]))
        expected_today = Counter()
        due = pipeline.pop(day, [])
        for shipment in due:
            expected_today[shipment.sku] += shipment.quantity
        arrivals, cancelled, delayed, received_late = deliver(day, due, pipeline, events)
        movements = {}
        for sku, item in calibration.items():
            (am, pm), unmet_am = before[sku]
            if arrivals[sku]:
                lots[sku].append(ProjectedLot(arrivals[sku], day + (item.life - 1) * DAY))
            unmet_pm = int(consume(lots[sku], pm))
            sold = am + pm - unmet_am - unmet_pm
            wasted = int(sum(lot.remaining for lot in lots[sku] if lot.expires_on == day))
            lots[sku] = close(lots[sku], day)
            closing = int(sum(lot.remaining for lot in lots[sku]))
            sales[sku][day] = sale_class(sold, close_time(day))
            if opening_stock[sku] + arrivals[sku] != sold + wasted + closing:
                raise AssertionError(f"Stock out of balance {policy}: {sku} on {day}")
            if expected_today[sku] != arrivals[sku] + cancelled[sku] + delayed[sku]:
                raise AssertionError(f"Due shipments out of balance {policy}: {sku} on {day}")
            movements[sku] = (am, pm, unmet_am, unmet_pm, sold, wasted, closing)
        today_orders = Counter()
        if day + 2 * DAY <= days[-1]:
            today_orders.update(choose_orders(policy, day, calibration, lots, pipeline, sales, model))
            orders_by_target[day + 2 * DAY] = dict(today_orders)
        for sku, movement in movements.items():
            ending_pending = pending_units(pipeline, sku)
            if opening_pending[sku] + today_orders[sku] != arrivals[sku] + cancelled[sku] + ending_pending:
                raise AssertionError(f"Pipeline out of balance {policy}: {sku} on {day}")
            if day < first:
                continue
            am, pm, unmet_am, unmet_pm, sold, wasted, closing = movement
            results.append({
                "demand_variant": variant, "delivery_scenario": scenario, "policy": policy, "date": day.isoformat(), "sku": sku,
                "demand_qty": am + pm, "demand_before_receipt_qty": am, "sold_qty": sold, "unmet_qty": unmet_am + unmet_pm,
                "before_receipt_unmet_qty": unmet_am, "received_qty": arrivals[sku], "waste_qty": wasted,
                "ordered_qty": orders_by_target[day][sku],
                "placed_in_period_qty": today_orders[sku], "opening_stock_qty": opening_stock[sku], "closing_stock_qty": closing,
                "opening_pending_qty": opening_pending[sku], "closing_pending_qty": ending_pending,
                "expected_receipts_today_qty": expected_today[sku], "supplier_cancelled_qty": cancelled[sku],
                "supplier_delayed_qty": delayed[sku], "received_late_qty": received_late[sku]
            })
    return results


def table(rows, breakdown=()):
    keys = ["demand_variant", "delivery_scenario", "policy", *breakdown]
    sums = ["demand_qty", "demand_before_receipt_qty", "sold_qty", "unmet_qty", "before_receipt_unmet_qty",
            "received_qty", "waste_qty", "ordered_qty", "placed_in_period_qty",
            "supplier_cancelled_qty", "supplier_delayed_qty", "received_late_qty"]
    records = []
    for group, part in rows.groupby(keys, sort=False):
        totals = part[sums].sum().astype(int).to_dict()
        start = part.loc[part["date"].eq(part["date"].min())]
        end = part.loc[part["date"].eq(part["date"].max())]
        snapshots = {**start[["opening_stock_qty", "opening_pending_qty"]].sum().astype(int).to_dict(),
                     **end[["closing_stock_qty", "closing_pending_qty"]].sum().astype(int).to_dict()}
        if totals["sold_qty"] + totals["unmet_qty"] != totals["demand_qty"]:
            raise AssertionError("Demand accounting differs")
        if snapshots["opening_stock_qty"] + totals["received_qty"] != totals["sold_qty"] + totals["waste_qty"] + snapshots["closing_stock_qty"]:
            raise AssertionError("Aggregate stock out of balance")
        if snapshots["opening_pending_qty"] + totals["placed_in_period_qty"] != (
            totals["received_qty"] + totals["supplier_cancelled_qty"] + snapshots["closing_pending_qty"]
        ):
            raise AssertionError("Aggregate pipeline out of balance")
        records.append({
            **dict(zip(keys, group, strict=True)), "n_days": part["date"].nunique(), "n_sku": part["sku"].nunique(),
            **totals, **snapshots, "unmet_share": totals["unmet_qty"] / totals["demand_qty"] if totals["demand_qty"] else None,
            "waste_share_of_receipts": totals["waste_qty"] / totals["received_qty"] if totals["received_qty"] else None,
            "waste_share_of_available": totals["waste_qty"] / (snapshots["opening_stock_qty"] + totals["received_qty"])
            if snapshots["opening_stock_qty"] + totals["received_qty"] else None
        })
    return pd.DataFrame(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "source" / "hourly.csv.gz")
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    from evaluate_forecasts import fit_site_hgb
    from engine import Sale, close as close_time

    days, first, cutoff, daily, calibration, hourly = load_and_calibrate(args.input)
    skus = list(calibration.keys())
    common_sales = {
        sku: {day: Sale(sum(daily[day, sku][0]), close_time(day)) for day in dates_between(days[0], cutoff)}
        for sku in skus
    }
    model = fit_site_hgb(common_sales, cutoff)
    disruptions = days_events(skus, first, days[-1])
    rows = pd.DataFrame([
        move
        for variant in DEMAND_VARIANTS for scenario in SCENARIOS for policy in POLICIES
        for move in replay(policy, variant, scenario, days, cutoff, first, daily, calibration, model,
                           common_sales, disruptions if scenario == "disruptions" else {}, Sale, close_time)
    ])
    counts = rows.groupby(["demand_variant", "delivery_scenario", "policy"]).size()
    if not counts.eq(TEST_DAYS * len(skus)).all():
        raise AssertionError("Inconsistent test keys")
    for _, group in rows.groupby("demand_variant"):
        check = group.groupby(["date", "sku"])["demand_qty"]
        if not check.nunique().eq(1).all() or not check.size().eq(len(SCENARIOS) * len(POLICIES)).all():
            raise AssertionError("The four policies did not face the same demand")
    initial = rows.loc[rows["date"].eq(first.isoformat())].groupby("sku")["opening_stock_qty"]
    if not initial.nunique().eq(1).all():
        raise AssertionError("Policies did not start the test with the same on-hand stock")
    args.output.mkdir(parents=True, exist_ok=True)
    table(rows).to_csv(args.output / "procurement_summary.csv", index=False)
    table(rows, ["sku"]).to_csv(args.output / "procurement_by_sku.csv", index=False)
    rows.to_csv(args.output / "procurement_movements.csv", index=False)
    pd.DataFrame([{
        "sku": row.sku, "surf_reference_sku": row.surf_sku, "external_train_daily_mean_normalized": row.external_daily_mean,
        "surf_2024_daily_mean_model_units": row.surf_daily_mean, "scale": row.multiplier,
        "shelf_life_days": row.life, "morning_share": row.morning_share, "morning_mean": row.morning_mean,
        "afternoon_mean": row.afternoon_mean, "min_qty": row.minimum, "max_qty": row.maximum,
    } for row in calibration.values()]).to_csv(args.output / "procurement_calibration.csv", index=False)
    source_splits = {str(split): {"first": str(group["date"].min()), "last": str(group["date"].max())}
                     for split, group in hourly.groupby("split")} if "split" in hourly else {}
    test_days = dates_between(first, days[-1])
    manifest = {
        "input_sha256": sha256(args.input.read_bytes()).hexdigest(),
        "train_start": days[0].isoformat(), "train_label_cutoff": cutoff.isoformat(),
        "test_days": TEST_DAYS, "test_start": first.isoformat(), "test_end": days[-1].isoformat(),
        "source_splits": source_splits, "skus": skus, "hgb_training_rows": model.training_rows,
        "surf_scale_start": "2024-01-01", "surf_scale_end": cutoff.isoformat(),
        "units": "synthetic integer pieces scaled by rank to pre-cutoff 2024 Surf daily-sales means; not real items",
        "imputed_additional_qty": sum(sum(daily[day, sku][1]) - sum(daily[day, sku][0]) for day in test_days for sku in skus),
        "test_observed_stockout_hours": int(hourly.loc[hourly["date"].ge(first), "stockout"].sum()),
        "stress_seed": SEED, "stress_opportunities": dict(Counter(disruptions.values())),
        "verified_balances": ["on_hand", "demand", "ordered_and_in_transit", "receipts_due"],
        "raw_operations": "Hourly sales and stockout are from source; opportunities, shelf lives, orders, stock, receipts, and waste are simulated.",
    }
    (args.output / "procurement_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(table(rows).to_string(index=False))


if __name__ == "__main__":
    main()
