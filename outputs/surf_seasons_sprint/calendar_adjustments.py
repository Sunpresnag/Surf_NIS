"""Calibrate small calendar adjustments on 2024 and replay the frozen rule in 2025."""

import argparse
from collections import defaultdict
from datetime import date
from itertools import product
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
OUT = HERE.parent
sys.path[:0] = [str(OUT / "surf_seasons_d2_procurement_econ"),
                str(OUT / "surf_seasons_d2_procurement")]

from policy import read_costs
from run_procurement import (
    CalendarPolicy, DAY, LATE_SKU, Shipment, move_day, pristine_inputs, simulate,
    validate_baseline, validate_comparability,
)
import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp

RATES = OUT / "surf_seasons_finance" / "rates_sku_constant.json"
CALIBRATION = ((date(2024, 7, 1), date(2024, 9, 30)),
               (date(2024, 10, 1), date(2024, 12, 30)))
BASE = (0, 0)
CHOICES = list(product((-1, 0, 1), repeat=2))
FIELDS = ["received_qty", "sold_qty", "wasted_qty", "unmet_demand_qty", "potential_demand_qty"]
OBSERVED_FIELDS = ["received_qty", "sold_qty", "wasted_qty"]


class CalendarAdjusted:
    def __init__(self, base, adjustments):
        self.base = base
        self.adjustments = adjustments

    def orders(self, day, lots, pending, catalog, scope):
        result = self.base.orders(day, lots, pending, catalog, scope)
        weekend = (day + 2 * DAY).weekday() >= 5
        for sku, order in result.items():
            offset = self.adjustments.get(sku, BASE)[weekend]
            order["quantity"] = max(0, order["quantity"] + offset)
            order["status"] = "recommended" if order["quantity"] else "zero_order"
        return result


def replay_calibration(policy, sku, item, catalog, demand):
    lots = defaultdict(list)
    pending = defaultdict(dict)
    day, last = date(2024, 1, 1), CALIBRATION[-1][1]
    totals = [dict.fromkeys(FIELDS, 0) for _ in CALIBRATION]
    while day <= last:
        shipment = pending.pop(day, {}).get(sku)
        movements = move_day(day, sku, lots[sku], shipment, int(item.shelf_life_days), demand[day, sku])
        for index, (first, end) in enumerate(CALIBRATION):
            if first <= day <= end:
                for key in FIELDS:
                    totals[index][key] += movements[key]
        target = day + 2 * DAY
        if target <= last:
            # All candidates share the calendar baseline until the first evaluated receipt.
            method = policy if target >= CALIBRATION[0][0] else policy.base
            quantity = method.orders(day, lots, pending, catalog, [sku])[sku]["quantity"]
            if quantity:
                pending[target][sku] = Shipment(sku, day, quantity)
        day += DAY
    return totals


def economic_fields(counts, cost):
    return {**counts,
            "writeoff_cost_kopecks": counts["wasted_qty"] * cost.writeoff,
            "lost_margin_kopecks": counts["unmet_demand_qty"] * cost.shortage,
            "loss_kopecks": counts["wasted_qty"] * cost.writeoff
            + counts["unmet_demand_qty"] * cost.shortage}


def select_calendar(calendar, core, catalog, demand, costs, daily, writeoff_buffer):
    records, candidates = [], []
    delta_fields = ("loss_kopecks", "unmet_demand_qty", "wasted_qty", "writeoff_cost_kopecks")
    baseline_waste = np.zeros((2, 2), dtype=int)
    for sku in core:
        outcomes = {}
        for offsets in CHOICES:
            policy = CalendarAdjusted(calendar, {sku: offsets})
            outcomes[offsets] = [economic_fields(counts, costs[sku]) for counts in
                                 replay_calibration(policy, sku, catalog.loc[sku], catalog, demand)]
        for (first, last), counts in zip(CALIBRATION, outcomes[BASE], strict=True):
            actual = daily.loc[daily["sku_id"].eq(sku)
                               & daily["date"].between(first.isoformat(), last.isoformat()), OBSERVED_FIELDS].sum()
            if any(counts[field] != actual[field] for field in OBSERVED_FIELDS):
                raise ValueError(f"Calendar calibration parity failed for {sku} in {first}–{last}")
        baseline_waste += [[counts[field] for field in delta_fields[2:]] for counts in outcomes[BASE]]
        for offsets, outcome in outcomes.items():
            candidate = {"sku": sku, "offsets": offsets, "quarters": []}
            for index, counts in enumerate(outcome):
                delta = {field: counts[field] - outcomes[BASE][index][field] for field in delta_fields}
                candidate["quarters"].append(list(delta.values()))
                records.append({"sku_id": sku, "weekday_offset": offsets[0], "weekend_offset": offsets[1],
                                "target_from": CALIBRATION[index][0].isoformat(), **counts,
                                **{f"delta_{field}": value for field, value in delta.items()}})
            candidates.append(candidate)

    # Optimize the portfolio. One adjustment per SKU. Each quarter must preserve
    # availability, writeoffs and product result on the common synthetic demand.
    changes = np.array([item["quarters"] for item in candidates])
    sku_rows = np.array([[item["sku"] == sku for item in candidates] for sku in core], dtype=int)
    constraints = np.concatenate([sku_rows, changes[:, 0].T, changes[:, 1].T])
    count = len(candidates)
    objective = changes[:, :, 0].sum(axis=1) * (2 * len(core) + 1)
    objective += [sum(abs(x) for x in item["offsets"]) for item in candidates]
    quarter_limits = np.column_stack((np.zeros((2, 2), dtype=int),
                                      -np.ceil(baseline_waste * writeoff_buffer).astype(int)))
    limits = np.concatenate([np.ones(len(core)), quarter_limits.ravel()])
    result = milp(objective, integrality=np.ones(count), bounds=Bounds(0, 1),
                  constraints=LinearConstraint(constraints, [1] * len(core) + [-np.inf] * 8, limits))
    if not result.success:
        raise RuntimeError(result.message)
    selected = np.rint(result.x).astype(int)
    if not np.all(sku_rows @ selected == 1) or np.any(constraints @ selected > limits):
        raise ValueError("Solver returned an infeasible portfolio")
    adjustments = {item["sku"]: item["offsets"] for item, flag in zip(candidates, selected, strict=True)
                   if flag and item["offsets"] != BASE}
    return adjustments, pd.DataFrame(records)


def totals_2025(frame, costs):
    rows = []
    for sku, group in frame.loc[frame["in_evaluation"]].groupby("sku_id"):
        counts = {name: int(group[name].sum()) for name in FIELDS}
        rows.append({"sku_id": sku, **economic_fields(counts, costs[sku])})
    return pd.DataFrame(rows).set_index("sku_id")


def stress_tests(calendar, candidate, snapshots, scope, catalog, demand, costs):
    results = []
    for name in ("demand_minus_10_percent", "demand_plus_10_percent", "earlier_demand"):
        rng = np.random.default_rng(20261203)
        shocked = demand.copy()
        for (day, sku), (morning, evening) in sorted(demand.items()):
            if day.year != 2025:
                continue
            if name == "demand_minus_10_percent":
                changed = rng.binomial([morning, evening], 0.9)
            elif name == "demand_plus_10_percent":
                changed = [morning, evening] + rng.poisson(np.array([morning, evening]) * 0.1)
            else:
                moved = rng.binomial(evening, 0.1)
                changed = [morning + moved, evening - moved]
            shocked[day, sku] = tuple(map(int, changed))
        base, _, _ = simulate("calendar", calendar, snapshots, scope, catalog, shocked)
        proposed, _, _ = simulate("adjusted_calendar", candidate, snapshots, scope, catalog, shocked)
        validate_comparability(base, proposed)
        delta = totals_2025(proposed, costs).sum() - totals_2025(base, costs).sum()
        results.append({"scenario": name, "gross_product_gain_rub": -delta["loss_kopecks"] / 100,
                        "writeoff_cost_delta_rub": delta["writeoff_cost_kopecks"] / 100,
                        "writeoffs_qty_delta": delta["wasted_qty"],
                        "stockout_qty_delta": delta["unmet_demand_qty"]})
    return pd.DataFrame(results)


def run(output, rates_path, additional_cost_rub, writeoff_buffer):
    daily, _, core, snapshots, _, catalog = pristine_inputs()
    scope = sorted([*core, LATE_SKU])
    costs = read_costs(json.loads(rates_path.read_text()), catalog.index)
    demand = {(date.fromisoformat(row.date), row.sku_id):
              (row.demand_before_arrival_qty, row.demand_after_arrival_qty)
              for row in snapshots["simulation_truth.csv"].itertuples(index=False) if row.sku_id in scope}
    calendar = CalendarPolicy()
    if np.any([calendar.reference[sku] <= 0 for sku in core]):
        raise ValueError("Adjustments are allowed for eligible SKUs with a positive calendar reference")
    adjustments, calibration = select_calendar(calendar, core, catalog, demand, costs, daily, writeoff_buffer)
    output.mkdir(parents=True, exist_ok=True)
    calibration.to_csv(output / "calibration.csv", index=False)
    frozen = {"offsets_by_sku": adjustments, "target_days": ["weekday", "weekend"],
              "calibration_windows": [[first.isoformat(), last.isoformat()] for first, last in CALIBRATION],
              "source_of_outcomes": "synthetic counterfactual FIFO replay",
              "minimum_writeoff_reduction_in_each_calibration_quarter": writeoff_buffer,
              "offset_grid_units": [-1, 0, 1]}
    (output / "adjustments_2024.json").write_text(json.dumps(frozen, indent=2) + "\n")

    baseline, baseline_orders, initial = simulate("calendar", calendar, snapshots, scope, catalog, demand)
    policy = CalendarAdjusted(calendar, adjustments)
    candidate, _, comparison_initial = simulate("adjusted_calendar", policy, snapshots, scope, catalog, demand)
    parity = validate_baseline(baseline, baseline_orders, daily, snapshots["orders.csv"], scope)
    if initial != comparison_initial:
        raise ValueError("Different initial conditions")
    validate_comparability(baseline, candidate)
    outcomes = pd.concat({"calendar": totals_2025(baseline, costs),
                          "adjusted_calendar": totals_2025(candidate, costs)}, names=["policy"])
    outcomes.to_csv(output / "by_sku_2025.csv")
    totals = outcomes.groupby("policy", sort=False).sum()
    totals["unmet_share"] = totals["unmet_demand_qty"] / totals["potential_demand_qty"]
    totals.to_csv(output / "policies_2025.csv")
    delta = totals.loc["adjusted_calendar"] - totals.loc["calendar"]
    gross = -float(delta["loss_kopecks"]) / 100
    net = None if additional_cost_rub is None else round(gross - additional_cost_rub, 2)
    proof = {
        "historical_period_previously_used": True,
        "calibration_selects_before_2025_replay": True,
        "compared_pairs_per_policy": int(baseline["in_evaluation"].sum()),
        "reproduced_calendar": parity, "common_initial_state": initial,
        "skus_adjusted": len(adjustments),
        "writeoffs_qty_delta": int(delta["wasted_qty"]),
        "stockout_qty_delta": int(delta["unmet_demand_qty"]),
        "stockout_percentage_points_delta": float(delta["unmet_share"]) * 100,
        "writeoff_cost_delta_rub": float(delta["writeoff_cost_kopecks"]) / 100,
        "gross_product_gain_rub": gross,
        "additional_cost_rub": additional_cost_rub,
        "net_gain_rub": net,
        "passes_retro_operational_gates": bool(
            gross > 0 and delta["wasted_qty"] <= 0 and delta["writeoff_cost_kopecks"] <= 0
            and delta["unmet_demand_qty"] < 0
        ),
    }
    (output / "economy.json").write_text(json.dumps(proof, indent=2) + "\n")
    stress = stress_tests(calendar, policy, snapshots, scope, catalog, demand, costs)
    stress.to_csv(output / "stress_2025.csv", index=False)
    print(totals.to_string())
    print(json.dumps(proof, indent=2))
    print(stress.to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rates", type=Path, default=RATES)
    parser.add_argument("--additional-cost-rub", type=float)
    parser.add_argument("--writeoff-buffer", type=float, default=0.03)
    args = parser.parse_args()
    if args.additional_cost_rub is not None and (
        not np.isfinite(args.additional_cost_rub) or args.additional_cost_rub < 0
    ):
        parser.error("--additional-cost-rub must be finite and non-negative")
    if not 0 <= args.writeoff_buffer < 1:
        parser.error("--writeoff-buffer must be in [0, 1)")
    run(args.output, args.rates, args.additional_cost_rub, args.writeoff_buffer)
