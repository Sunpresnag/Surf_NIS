"""Calibrate an arrival-stock Min–Max policy in 2024 and replay it in 2025."""

import argparse
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import json
from math import ceil
from pathlib import Path
from statistics import mean, quantiles
import sys

import pandas as pd

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE.parent
RATES = OUTPUTS / "surf_seasons_finance" / "rates_sku_constant.json"
CALIBRATION_START = "2024-01-03"
CALIBRATION_END = "2024-12-30"
sys.path[:0] = [str(OUTPUTS / folder) for folder in (
    "surf_seasons_d2_procurement", "surf_seasons_d2_procurement_econ",
)]

from policy import read_costs
from recommend_order import DAY, ProjectedLot, close, consume
from run_procurement import (
    CalendarPolicy, FIRST_TARGET, LAST_TARGET, LATE_ORDER, LATE_SKU, LATE_TARGET,
    aggregate, pristine_inputs, sha256, simulate, validate_baseline, validate_comparability,
)


@dataclass(frozen=True)
class Limits:
    sku_id: str
    shelf_life_days: int
    observations: int
    morning_sales_mean: float
    afternoon_sales_mean: float
    service_sales_p50: float
    service_sales_p75: float
    min_stock: int
    max_stock: int


def calibrate(daily, core, catalog):
    historical = daily.loc[daily["date"].between(CALIBRATION_START, CALIBRATION_END)]
    dates = pd.date_range(CALIBRATION_START, CALIBRATION_END)
    limits = {}
    for sku in core:
        rows = historical.loc[historical["sku_id"].eq(sku)].sort_values("date")
        if not pd.DatetimeIndex(rows["date"]).equals(dates):
            raise ValueError(f"Incomplete calibration dates for {sku}")
        before = rows["sold_before_arrival_qty"].astype(int).tolist()
        after = rows["sold_after_arrival_qty"].astype(int).tolist()
        life = int(catalog.loc[sku, "shelf_life_days"])
        if life == 1:
            service_sales = after
        elif life == 2:
            service_sales = [late + early for late, early in zip(after[:-1], before[1:], strict=True)]
        else:
            raise ValueError(f"Unsupported shelf life for {sku}")
        _, p50, p75 = quantiles(service_sales, n=4, method="inclusive")
        minimum = max(1, ceil(p50))
        maximum = max(minimum + 1, ceil(p75))
        limits[sku] = Limits(sku, life, len(service_sales), mean(before), mean(after),
                             p50, p75, minimum, maximum)
    return limits


def arrival_position(day, stock, transit, limits):
    tomorrow = day + DAY
    projection = [ProjectedLot(lot.remaining, lot.expiry_date) for lot in stock]
    consume(projection, limits.morning_sales_mean)
    if transit:
        projection.append(ProjectedLot(transit, tomorrow + (limits.shelf_life_days - 1) * DAY))
    consume(projection, limits.afternoon_sales_mean)
    projection = close(projection, tomorrow)
    consume(projection, limits.morning_sales_mean)
    return sum(lot.remaining for lot in projection)


class MinMaxPolicy:
    def __init__(self, limits, calendar):
        self.limits = limits
        self.calendar = calendar

    def orders(self, day, lots, pending, catalog, scope):
        result = {}
        tomorrow, target = day + DAY, day + 2 * DAY
        incoming = pending.get(tomorrow, {})
        for sku in scope:
            if sku == LATE_SKU:
                result[sku] = self.calendar.orders(day, lots, pending, catalog, [sku])[sku]
                continue
            limits = self.limits[sku]
            shipment = incoming.get(sku)
            # The common fixed-lead-time simulator places at most one order for each arrival.
            if sku in pending.get(target, {}):
                raise ValueError(f"An order already exists for {sku} arriving on {target}")
            position = arrival_position(day, lots[sku], shipment.quantity if shipment else 0, limits)
            quantity = ceil(limits.max_stock - position - 1e-12) if position + 1e-12 < limits.min_stock else 0
            result[sku] = {"quantity": quantity, "status": "recommended" if quantity else "zero_order",
                           "projected_arrival_stock_qty": position}
        return result


def run(output, rates_path):
    daily, _, core, snapshots, _, catalog = pristine_inputs()
    calendar = CalendarPolicy()
    limits = calibrate(daily, core, catalog)
    scope = sorted([*core, LATE_SKU])
    demand = {(date.fromisoformat(row.date), row.sku_id):
              (row.demand_before_arrival_qty, row.demand_after_arrival_qty)
              for row in snapshots["simulation_truth.csv"].itertuples(index=False) if row.sku_id in scope}

    base, base_decisions, initial = simulate("calendar", calendar, snapshots, scope, catalog, demand)
    proposed, proposed_decisions, proposed_initial = simulate(
        "minmax", MinMaxPolicy(limits, calendar), snapshots, scope, catalog, demand,
    )
    baseline_checks = validate_baseline(base, base_decisions, daily, snapshots["orders.csv"], scope)
    validate_comparability(base, proposed)
    if initial != proposed_initial:
        raise ValueError("Initial conditions differ")
    pd.testing.assert_frame_equal(
        base.loc[base["sku_id"].eq(LATE_SKU)].drop(columns="policy").reset_index(drop=True),
        proposed.loc[proposed["sku_id"].eq(LATE_SKU)].drop(columns="policy").reset_index(drop=True),
    )

    comparisons, by_sku = aggregate(pd.concat([base, proposed], ignore_index=True))
    all_skus = comparisons.loc[comparisons["group"].eq("all")].set_index("policy")
    rates = read_costs(json.loads(rates_path.read_text(encoding="utf-8"), parse_float=Decimal), catalog.index)
    by_sku["writeoff_cost_kopecks"] = by_sku["wasted_qty"] * by_sku["sku_id"].map(
        {sku: cost.writeoff for sku, cost in rates.items()},
    )
    by_sku["lost_margin_kopecks"] = by_sku["unmet_demand_qty"] * by_sku["sku_id"].map(
        {sku: cost.shortage for sku, cost in rates.items()},
    )
    by_sku["loss_kopecks"] = by_sku["writeoff_cost_kopecks"] + by_sku["lost_margin_kopecks"]
    cash_fields = ["writeoff_cost_kopecks", "lost_margin_kopecks", "loss_kopecks"]
    all_skus = all_skus.join(by_sku.groupby("policy")[cash_fields].sum()).drop(columns="group")
    base_row = all_skus.loc["calendar"].to_dict()
    comparison = all_skus.loc["minmax"].to_dict()
    first = proposed_decisions.loc[
        proposed_decisions["target_date"].eq(FIRST_TARGET.isoformat()) & proposed_decisions["sku_id"].eq("SURF_004")
    ].iloc[0].to_dict()
    limits_rows = [asdict(item) for item in limits.values()]
    summary = {
        "train": {"start": CALIBRATION_START, "end_inclusive": CALIBRATION_END, "sku_count": len(limits),
                  "inputs": "observed sales before and after 11:00 MSK"},
        "test": {"start": FIRST_TARGET.isoformat(), "end_inclusive": LAST_TARGET.isoformat(), "sku_count": len(scope),
                 "pairs_per_policy": comparison["pairs"], "common_initial_state": initial,
                 "historical_period_previously_used": True, "baseline_parity": baseline_checks},
        "cold_start": {"sku_id": LATE_SKU, "policy": "calendar", "first_order": LATE_ORDER.isoformat(),
                       "first_arrival": LATE_TARGET.isoformat()},
        "baseline": base_row,
        "comparison": comparison,
        "economy": {
            "gross_product_gain_rub": (base_row["loss_kopecks"] - comparison["loss_kopecks"]) / 100,
            "writeoff_cost_delta_rub": (comparison["writeoff_cost_kopecks"] - base_row["writeoff_cost_kopecks"]) / 100,
            "lost_margin_delta_rub": (comparison["lost_margin_kopecks"] - base_row["lost_margin_kopecks"]) / 100,
            "additional_cost_rub": None,
            "net_gain_rub": None,
            "rates_sha256": sha256(rates_path),
        },
        "limits": limits_rows,
        "example": {"sku_id": "SURF_004", "as_of_at": first["as_of_at"], "target_date": first["target_date"],
                    "closing_stock_as_of_qty": first["closing_stock_as_of_qty"],
                    "known_receipt_d1_qty": first["known_receipt_d1_qty"],
                    "projected_arrival_stock_qty": first["projected_arrival_stock_qty"],
                    "min_stock": limits["SURF_004"].min_stock, "max_stock": limits["SURF_004"].max_stock,
                    "order_qty": first["quantity"]},
    }
    output.mkdir(parents=True, exist_ok=True)
    all_skus.to_csv(output / "comparison.csv")
    by_sku.to_csv(output / "by_sku_2025.csv", index=False)
    pd.DataFrame(limits_rows).to_csv(output / "rules_2024.csv", index=False)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(all_skus[["sold_qty", "unmet_demand_qty", "wasted_qty", "unmet_share", "loss_kopecks"]].to_string())
    print(f"Change in gross product result: {summary['economy']['gross_product_gain_rub']:.2f} RUB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--rates", type=Path, default=RATES)
    arguments = parser.parse_args()
    run(arguments.output, arguments.rates)
