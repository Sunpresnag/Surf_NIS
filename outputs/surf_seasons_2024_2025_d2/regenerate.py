"""Rebuild the D+2 dataset from the frozen v3 release. Python 3.12 and NumPy 2.3.5."""

import argparse
import csv
import hashlib
import json
import runpy
import shutil
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np


ROOT = Path(__file__).resolve().parent
DEFAULT_SOURCE = ROOT.parent / "surf_merged_2024_2025_v3"
SOURCE_FILES = (
    "Product_Dictionary.csv", "latent_trace.csv", "External_Factors.csv", "Event_Facts.csv",
    "baseline_v1/calibration_config.json", "baseline_v1/generate_surf.py",
    "inputs/external_model_config.json", "update_surf.py",
)
CSV_FILES = (
    "daily.csv", "orders.csv", "receipts.csv", "batches.csv", "features_d2.csv",
    "simulation_truth.csv", "Product_Dictionary.csv", "External_Factors.csv",
)
ONE_DAY = timedelta(days=1)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def dated_quantity(rows, field):
    return {(r["date"], r["sku_id"]): int(r[field]) for r in rows}


@dataclass
class Batch:
    order_id: str
    sku: str
    received_at: datetime
    expiry_date: date
    received_qty: int
    remaining: int
    sold_day_0: int = 0
    sold_day_1: int = 0
    wasted: int = 0

    def sell(self, day, demand):
        sold = min(self.remaining, demand)
        self.remaining -= sold
        if day == self.received_at.date():
            self.sold_day_0 += sold
        else:
            self.sold_day_1 += sold
        return sold

    def export(self, cutoff_hour):
        expires_at = self.received_at.replace(
            year=self.expiry_date.year, month=self.expiry_date.month, day=self.expiry_date.day,
            hour=cutoff_hour,
        )
        return dict(batch_id=f"B-{self.order_id}", order_id=self.order_id, sku_id=self.sku,
                    received_at=self.received_at.isoformat(), expires_at=expires_at.isoformat(),
                    received_qty=self.received_qty, sold_day_0_qty=self.sold_day_0,
                    sold_day_1_qty=self.sold_day_1, wasted_qty=self.wasted,
                    closing_stock_qty=self.remaining)


def sell(lots, day, demand):
    remaining_demand = demand
    for lot in lots:
        remaining_demand -= lot.sell(day, remaining_demand)
    return demand - remaining_demand


def place_quantity(life, opening_next, receipt_next, planned_next, planned_target,
                   planned_following, before_next, before_target, before_following):
    # Forecast the usable carryover from the order already in transit for D+1.
    old_after_morning = max(0, opening_next - before_next * planned_next)
    consumed_new = max(0, (1 - before_next) * planned_next - old_after_morning)
    carry_at_target = max(0, receipt_next - consumed_new - before_target * planned_target)
    if life == 1:
        carry_at_target = 0
    target_afternoon = max(0, (1 - before_target) * planned_target - carry_at_target)
    following_morning = before_following * planned_following if life == 2 else 0
    return round(target_afternoon + following_morning)


def regenerate(source, output, assumptions_file=ROOT / "assumptions.json"):
    source, output = source.resolve(), output.resolve()
    if output.is_relative_to(source):
        raise ValueError("Choose an output directory outside the v3 release.")
    manifest = read_json(ROOT / "inputs_sha256.json")
    if set(manifest) != set(SOURCE_FILES):
        raise ValueError("Incomplete frozen input manifest.")
    for filename, expected in manifest.items():
        if sha256(source / filename) != expected:
            raise ValueError(f"Unexpected v3 input content: {filename}")

    rules = read_json(assumptions_file)
    if rules["lead_days"] != 2 or rules["order_days"] != list(range(7)):
        raise ValueError("The order policy projects the next receipt under daily D+2.")
    zone = ZoneInfo(rules["timezone"])
    cutoff_hour, receipt_hour = rules["order_after_close_hour"], rules["receipt_hour"]
    assert 0 < receipt_hour < 12 and cutoff_hour == 23
    assert rules["initial_stock_qty"] == rules["initial_in_transit_qty"] == 0
    cutoff = time(cutoff_hour, tzinfo=zone)
    acceptance = time(receipt_hour, tzinfo=zone)

    cfg = read_json(source / "baseline_v1/calibration_config.json")
    params = read_json(source / "inputs/external_model_config.json")
    calendar = runpy.run_path(str(source / "baseline_v1/generate_surf.py"))["calendar"]
    hour_weights = runpy.run_path(str(source / "update_surf.py"))["hour_weights"]
    calendar = lru_cache(maxsize=None)(calendar)
    catalog = {row["sku_id"]: row for row in read_csv(source / "Product_Dictionary.csv")}
    planning_reference = {p["sku_id"]: p["reference_daily_orders"] for p in cfg["products"]}
    latent = dated_quantity(read_csv(source / "latent_trace.csv"), "updated_potential_demand")
    daily_externals = {row["date"]: row for row in read_csv(source / "External_Factors.csv")}
    announced = [row for row in read_csv(source / "Event_Facts.csv")
                 if row["included_in_model"] == "1" and row["announced_date"]]
    start, end = date.fromisoformat(cfg["start"]), date.fromisoformat(cfg["end"])
    days = [start + i * ONE_DAY for i in range((end - start).days + 1)]
    assert len(catalog) == 25 and set(catalog) == set(planning_reference)
    assert set(latent) == {(day.isoformat(), sku) for day in days for sku in catalog}

    @lru_cache(maxsize=None)
    def before_share(category, day):
        weights = hour_weights(params["category_coefficients"][category], day)
        return float(sum(weights[:receipt_hour]))

    @lru_cache(maxsize=None)
    def forecast(sku, day):
        return (planning_reference[sku] * cfg["weekday_factors"][day.weekday()]
                * cfg["month_factors"][day.month - 1] * calendar(day)["holiday_factor"]
                * (1 + cfg["annual_growth_2025"] * (day.year >= 2025)))

    @lru_cache(maxsize=None)
    def known_events(as_of_date, target_date):
        # Day-only announcement records must precede the order date.
        return [r for r in announced if r["announced_date"] < as_of_date
                and r["start_date"] <= target_date <= r["end_date"]]

    rng = np.random.default_rng(rules["intraday_seed"])
    pending = defaultdict(dict)
    stock = defaultdict(list)
    sales = {}
    daily, orders, receipts, ledger, features, truth = [], [], [], [], [], []

    for day in days:
        ds = day.isoformat()
        tomorrow, target_day, following = day + ONE_DAY, day + 2 * ONE_DAY, day + 3 * ONE_DAY
        target = target_day.isoformat()
        ordered_at = datetime.combine(day, cutoff).isoformat()
        target_arrival = datetime.combine(target_day, acceptance).isoformat()
        today_arrivals = pending.pop(day, {})
        tomorrow_arrivals = pending.get(tomorrow, {})
        for sku, item in catalog.items():
            life, category = int(item["shelf_life_days"]), item["category"]
            available = stock[sku]
            opening = sum(lot.remaining for lot in available)
            demand = latent[ds, sku]
            demand_before = int(rng.binomial(demand, before_share(category, day)))
            demand_after = demand - demand_before
            sold_before = sell(available, day, demand_before)

            arriving_order = today_arrivals.get(sku)
            received = arriving_order["ordered_qty"] if arriving_order else 0
            if arriving_order:
                batch = Batch(arriving_order["order_id"], sku, datetime.combine(day, acceptance),
                              day + (life - 1) * ONE_DAY, received, received)
                available.append(batch)
                ledger.append(batch)
                receipts.append(dict(receipt_id=f"R-{batch.order_id}", order_id=batch.order_id,
                                     batch_id=f"B-{batch.order_id}", sku_id=sku,
                                     received_at=batch.received_at.isoformat(), received_qty=received))
            sold_after = sell(available, day, demand_after)
            wasted = 0
            for lot in available:
                if lot.expiry_date == day:
                    lot.wasted = lot.remaining
                    wasted += lot.remaining
                    lot.remaining = 0
            stock[sku] = [lot for lot in available if lot.remaining]
            closing = sum(lot.remaining for lot in stock[sku])
            sold = sold_before + sold_after
            sales[day, sku] = sold

            scheduled = tomorrow_arrivals.get(sku)
            known_next_receipt = scheduled["ordered_qty"] if scheduled else 0
            quantity = place_quantity(
                life, closing, known_next_receipt, forecast(sku, tomorrow),
                forecast(sku, target_day), forecast(sku, following), before_share(category, tomorrow),
                before_share(category, target_day), before_share(category, following),
            )
            if quantity:
                order = dict(order_id=f"O-{day:%Y%m%d}-{sku}", sku_id=sku, ordered_at=ordered_at,
                             scheduled_receipt_at=target_arrival, ordered_qty=quantity,
                             outside_observation_window=int(target_day > end))
                orders.append(order)
                pending[target_day][sku] = order

            daily.append(dict(date=ds, sku_id=sku, product_name=item["product_name"],
                              category=category, opening_stock_qty=opening, placed_qty=quantity,
                              received_qty=received, sold_before_arrival_qty=sold_before,
                              sold_after_arrival_qty=sold_after, sold_qty=sold, wasted_qty=wasted,
                              closing_stock_qty=closing, closing_in_transit_qty=known_next_receipt + quantity))
            truth.append(dict(date=ds, sku_id=sku, potential_demand_qty=demand,
                              demand_before_arrival_qty=demand_before, demand_after_arrival_qty=demand_after,
                              unmet_demand_qty=demand - sold))

            if target_day <= end:
                cal = calendar(target_day)
                ext = daily_externals[target]
                events = known_events(ds, target)
                close_events = [event for event in events if int(event["distance_m"]) <= 1500]
                features.append(dict(as_of_date=ds, as_of_at=ordered_at, target_date=target, sku_id=sku,
                                     closing_stock_as_of_qty=closing, sold_as_of_qty=sold,
                                     sold_7_days_before_as_of_qty=sales.get((day - 7 * ONE_DAY, sku)),
                                     known_receipt_d1_qty=known_next_receipt,
                                     target_weekday=target_day.weekday(), target_month=target_day.month,
                                     target_is_day_off=cal["is_day_off"], target_is_holiday=cal["is_holiday"],
                                     target_long_weekend=ext["is_long_weekend"],
                                     target_tourism_season_prior=ext["tourist_activity_index"],
                                     target_nearby_announced_events=len(close_events),
                                     target_announced_road_closure=int(any(e["road_closure_flag"] == "1" for e in close_events)),
                                     target_announced_metro_restriction=int(any(e["metro_exit_restriction_flag"] == "1" for e in events))))

    output.mkdir(parents=True, exist_ok=True)
    for name, table in zip(CSV_FILES[:6], (daily, orders, receipts,
                           [b.export(cutoff_hour) for b in ledger], features, truth), strict=True):
        write_csv(output / name, table)
    for name in CSV_FILES[6:]:
        shutil.copyfile(source / name, output / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=ROOT)
    arguments = parser.parse_args()
    regenerate(arguments.source, arguments.output)
