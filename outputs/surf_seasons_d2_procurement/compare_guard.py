"""Calibrate D+2 order floors in 2024 and replay the frozen rule in 2025."""

from collections import defaultdict
from datetime import date, datetime
from fractions import Fraction
import json
from math import ceil
from pathlib import Path

from compare_median import MedianPolicy, OUTPUT as MEDIAN_OUTPUT, match_orders, verify_median
from run_procurement import (
    Batch, CalendarPolicy, DAY, FIRST_TARGET, HERE, LATE_ORDER, LATE_SKU, LATE_TARGET, PLACEMENT,
    Shipment, aggregate, move_day, pristine_inputs, sha256, simulate, validate_comparability,
)
import pandas as pd


OUTPUT = HERE.parent / "surf_seasons_d2_procurement_guard"
CAL_FIRST = date(2024, 9, 1)
CAL_LAST = date(2024, 12, 30)
CAL_CUTOFF = CAL_FIRST - 2 * DAY
FLOORS = (Fraction(1, 2), Fraction(3, 4), Fraction(1))
MEASURES = ["unmet_demand_qty", "wasted_qty", "sold_qty", "potential_demand_qty"]


class GuardedMedianPolicy(MedianPolicy):
    def __init__(self, *args, calendar, levels, starter=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.calendar = calendar
        self.levels = levels
        self.starter = starter

    def orders(self, day, lots, pending, catalog, scope):
        medians = super().orders(day, lots, pending, catalog, scope)
        calendar = self.calendar.orders(day, lots, pending, catalog, scope)
        output = {}
        for sku in scope:
            suggested = medians[sku]
            baseline = calendar[sku]
            if sku == LATE_SKU:
                is_starter = self.starter and day == LATE_ORDER and suggested["quantity"] == 0
                order = dict(suggested)
                if is_starter:
                    order.update(quantity=1, status="starter_order")
                floor = int(is_starter)
                rule = "starter" if is_starter else "late_weekly"
            elif sku not in self.levels:
                order = dict(baseline)
                floor = baseline["quantity"]
                rule = "calendar"
            else:
                floor = ceil(self.levels[sku] * baseline["quantity"])
                order = dict(suggested)
                if floor > order["quantity"]:
                    order.update(quantity=floor, status="guard_floor")
                rule = f"floor_{self.levels[sku]}"
            output[sku] = {**order, "calendar_order_qty": baseline["quantity"],
                           "median_order_qty": suggested["quantity"], "order_floor_qty": floor, "rule": rule}
        return output


def opening_state(tables, scope):
    cutoff = datetime.combine(CAL_CUTOFF, PLACEMENT)
    lots, pending = defaultdict(list), defaultdict(dict)
    for row in tables["batches.csv"].itertuples(index=False):
        received, expires = datetime.fromisoformat(row.received_at), datetime.fromisoformat(row.expires_at)
        if row.sku_id in scope and received <= cutoff < expires:
            assert received.date() == CAL_CUTOFF
            remaining = row.received_qty - row.sold_day_0_qty
            if remaining > 0:
                lots[row.sku_id].append(Batch(row.order_id, row.sku_id, received, expires.date(),
                                              row.received_qty, remaining, row.sold_day_0_qty))
    for row in tables["orders.csv"].itertuples(index=False):
        placed = datetime.fromisoformat(row.ordered_at)
        arriving = datetime.fromisoformat(row.scheduled_receipt_at)
        if row.sku_id in scope and placed < cutoff < arriving:
            pending[arriving.date()][row.sku_id] = Shipment(row.sku_id, placed.date(), row.ordered_qty)
    return lots, pending


def calibrate_replay(policy, tables, scope, catalog, demand):
    """Replay the 2024 calibration window using the original movement function."""
    lots, pending = opening_state(tables, scope)
    movements = []
    for day in pd.date_range(CAL_CUTOFF, CAL_LAST).date:
        if day > CAL_CUTOFF:
            arrivals = pending.pop(day, {})
            today = {sku: move_day(day, sku, lots[sku], arrivals.get(sku),
                                   int(catalog.loc[sku, "shelf_life_days"]), demand[day, sku])
                     for sku in scope}
            if isinstance(policy, MedianPolicy):
                policy.observe(day, {sku: row["sold_qty"] for sku, row in today.items()})
            if day >= CAL_FIRST:
                movements.extend({"date": day.isoformat(), "sku_id": sku, **row} for sku, row in today.items())
        target = day + 2 * DAY
        if target <= CAL_LAST:
            selected = policy.orders(day, lots, pending, catalog, scope)
            for sku, decision in selected.items():
                qty = decision["quantity"]
                if qty:
                    assert sku not in pending[target]
                    pending[target][sku] = Shipment(sku, day, qty)
    assert not any(pending.values())
    return pd.DataFrame(movements)


def score_calibration(base, candidates):
    summary = pd.concat([
        rows.groupby("sku_id")[MEASURES].sum().assign(candidate=name).reset_index()
        for name, rows in [("calendar", base), *((str(a), r) for a, r in candidates.items())]
    ], ignore_index=True)
    baseline = summary.loc[summary["candidate"].eq("calendar")].set_index("sku_id")
    for col in ("unmet_demand_qty", "wasted_qty"):
        summary[f"{col}_delta"] = summary[col] - summary["sku_id"].map(baseline[col])
    summary["eligible"] = summary["unmet_demand_qty_delta"].lt(0) & summary["wasted_qty_delta"].le(0)
    levels = {}
    for sku, rows in summary.loc[summary["eligible"]].groupby("sku_id"):
        options = (rows.assign(level=rows["candidate"].map(Fraction))
                   .sort_values(["unmet_demand_qty", "wasted_qty", "level"]))
        levels[sku] = options.iloc[0]["level"]
    summary["selected"] = [candidate == str(levels[sku]) if sku in levels else candidate == "calendar"
                           for sku, candidate in zip(summary["sku_id"], summary["candidate"], strict=True)]
    return summary, levels


def check_calibration(base, candidates, daily, scope):
    fields = ["received_qty", "sold_before_arrival_qty", "sold_after_arrival_qty", "sold_qty",
              "wasted_qty", "opening_stock_qty", "closing_stock_qty"]
    start, end = CAL_FIRST.isoformat(), CAL_LAST.isoformat()
    original = daily.loc[daily["date"].between(start, end) & daily["sku_id"].isin(scope)]
    key = ["date", "sku_id"]
    pd.testing.assert_frame_equal(base.set_index(key)[fields], original.set_index(key)[fields].sort_index())
    for frame in candidates.values():
        pd.testing.assert_series_equal(base.set_index(key)["potential_demand_qty"],
                                       frame.set_index(key)["potential_demand_qty"])


def compare_variant(daily, policy, tables, scope, catalog, demand, baseline, name):
    movements, decisions, initial = simulate("recommendation", policy, tables, scope, catalog, demand)
    validate_comparability(baseline, movements)
    match_orders(movements, decisions)
    history = pd.DataFrame(policy.history_log)
    assert verify_median(daily, history, movements) == 7300
    movements["policy"] = decisions["policy"] = name
    return movements, decisions, initial


def main():
    daily, features, main_skus, tables, manifest, catalog = pristine_inputs()
    median_proof = json.loads((MEDIAN_OUTPUT / "verification.json").read_text())
    if median_proof["source_sha256"] != sha256(HERE / "compare_median.py"):
        raise ValueError("Rerun the median comparison to update its proof")
    scope = sorted([*main_skus, LATE_SKU])
    truth = tables["simulation_truth.csv"]
    demand = {(date.fromisoformat(r.date), r.sku_id): (r.demand_before_arrival_qty, r.demand_after_arrival_qty)
              for r in truth.itertuples(index=False) if r.sku_id in scope}
    calendar = CalendarPolicy()
    base_2024 = calibrate_replay(calendar, tables, main_skus, catalog, demand)
    cal = {level: calibrate_replay(GuardedMedianPolicy(
        daily, features, main_skus, manifest, first_order=CAL_CUTOFF, calendar=calendar,
        levels=dict.fromkeys(main_skus, level)), tables, main_skus, catalog, demand) for level in FLOORS}
    check_calibration(base_2024, cal, daily, main_skus)
    scores, levels = score_calibration(base_2024, cal)
    print(f"Frozen after 2024 calibration: {len(levels)} SKU with an eligible guard.", flush=True)

    baseline, _, starting = simulate("baseline", calendar, tables, scope, catalog, demand)
    stored = pd.read_csv(HERE / "movements.csv")
    old = stored.loc[stored["policy"].eq("recommendation")].assign(policy="boosting_v1")
    median_replay = pd.read_csv(MEDIAN_OUTPUT / "movements.csv")
    median_proof_cols = ["sold_qty", "wasted_qty", "unmet_demand_qty", "received_qty"]
    stored_base = stored.loc[stored["policy"].eq("baseline")].reset_index(drop=True)
    pd.testing.assert_frame_equal(stored_base[median_proof_cols], baseline[median_proof_cols])
    guards = []
    decisions = []
    for starter in (False, True):
        label = "guard_with_starter" if starter else "guard_only"
        policy = GuardedMedianPolicy(daily, features, main_skus, manifest, calendar=calendar,
                                    levels=levels, starter=starter)
        result, orders, initial = compare_variant(daily, policy, tables, scope, catalog, demand, baseline, label)
        assert starting == initial
        guards.append(result)
        decisions.append(orders)
    stock_fields = ["date", "sku_id", *MEASURES, "received_qty", "closing_stock_qty"]
    pd.testing.assert_frame_equal(guards[0].loc[guards[0]["sku_id"].ne(LATE_SKU), stock_fields].reset_index(drop=True),
                                  guards[1].loc[guards[1]["sku_id"].ne(LATE_SKU), stock_fields].reset_index(drop=True))
    fallback = set(main_skus) - set(levels)
    pd.testing.assert_frame_equal(guards[0].loc[guards[0]["sku_id"].isin(fallback), stock_fields].reset_index(drop=True),
                                  baseline.loc[baseline["sku_id"].isin(fallback), stock_fields].reset_index(drop=True))
    all_orders = pd.concat(decisions, ignore_index=True)
    start_row = all_orders.loc[all_orders["status"].eq("starter_order")]
    assert len(start_row) == 1 and start_row.iloc[0]["sku_id"] == LATE_SKU and start_row.iloc[0]["quantity"] == 1
    summary, volumes = aggregate(pd.concat([baseline, old, median_replay, *guards], ignore_index=True))
    totals = summary.loc[summary["group"].eq("all")].set_index("policy")
    base = totals.loc["baseline"]
    metrics = {}
    for label in ("guard_only", "guard_with_starter"):
        delta_unmet = int(totals.loc[label, "unmet_demand_qty"] - base["unmet_demand_qty"])
        delta_waste = int(totals.loc[label, "wasted_qty"] - base["wasted_qty"])
        metrics[label] = {"delta_unmet_units": delta_unmet, "delta_wasted_units": delta_waste,
                          "meets_h3": delta_unmet < 0 and delta_waste <= 0}
    proof = {"passed": True, "calibration_window": [CAL_FIRST.isoformat(), CAL_LAST.isoformat()],
             "test_window": ["2025-01-01", "2025-12-31"], "calibration_keys": len(base_2024),
             "validated_test_pairs": int(base["pairs"]), "percent_of_calendar_order_tested": [50, 75, 100],
             "selected_floors": {sku: str(level) for sku, level in levels.items()},
             "fallback_calendar": sorted(fallback), "same_core_with_starter": True,
             "starter_sku": LATE_SKU, "starter_order_date": LATE_ORDER.isoformat(),
             "starter_receipt_date": LATE_TARGET.isoformat(), "rated_policies": metrics,
             "initial_conditions": starting, "code_sha256": sha256(Path(__file__)),
             "median_verification_sha256": sha256(MEDIAN_OUTPUT / "verification.json")}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    files = {"calibration_by_sku": scores, "comparison": summary, "finance_volumes": volumes,
             "decisions": all_orders, "movements": pd.concat(guards, ignore_index=True)}
    for name, frame in files.items():
        frame.to_csv(OUTPUT / f"{name}.csv", index=False)
    (OUTPUT / "verification.json").write_text(json.dumps(proof, indent=2, ensure_ascii=False) + "\n")
    print(totals[["pairs", "sold_qty", "wasted_qty", "unmet_share"]].to_string(), flush=True)


if __name__ == "__main__":
    main()
