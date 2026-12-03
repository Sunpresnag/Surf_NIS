"""Compare a weekday-median forecast under the original D+2 ordering rule."""

from datetime import date
import json
from pathlib import Path
from statistics import median

from run_procurement import (
    DAY, FIRST_ORDER, FIRST_TARGET, HERE, LATE_SKU, LAST_ORDER, MODEL_DIR,
    CalendarPolicy, ForecastPolicy, aggregate, pristine_inputs, sha256,
    simulate, validate_baseline, validate_comparability,
)
import pandas as pd

FORECAST_DIR = HERE.parent / "surf_seasons_forecast_comparison"
OUTPUT = HERE.parent / "surf_seasons_d2_procurement_median"
METHOD = "weekday_median"
FIRST_HISTORY = date(2024, 1, 1)


class MedianPolicy(ForecastPolicy):
    """Replace only the D+2 forecast; the original order projection is inherited."""

    def __init__(self, daily, features, scope, manifest, first_order=FIRST_ORDER):
        known = daily.loc[daily["date"].le(first_order.isoformat())]
        super().__init__(known, features, scope, manifest)
        self.history_log = []
        self.closed_day = first_order

    def observe(self, day, sales):
        if day != self.closed_day + DAY or not set(self.main_skus).issubset(sales):
            raise ValueError("Expected consecutive closed sales with complete SKU coverage")
        self.sales.update({(day, sku): sold for sku, sold in sales.items()})
        self.closed_day = day

    def forecast(self, day):
        if day != self.closed_day:
            raise ValueError("Forecast must be based on the state at the current cutoff")
        target = day + 2 * DAY
        newest = target - 7 * DAY
        steps = (newest - FIRST_HISTORY).days // 7 + 1
        dates = [newest - 7 * k * DAY for k in range(steps)]
        output = {}
        for sku in self.main_skus:
            values = [self.sales[past, sku] for past in dates]
            estimate = float(median(values))
            output[sku] = estimate
            self.history_log.append({
                "sku_id": sku, "as_of_date": day.isoformat(), "target_date": target.isoformat(),
                "last_history_day": newest.isoformat(), "weekday_observations": len(values),
                "weekday_sales_in_history": sum(values), "forecast_sales_qty": estimate,
            })
        return output


def check_previous_run():
    proof = json.loads((HERE / "verification.json").read_text())
    previous = {
        "source_code_sha256": HERE / "run_procurement.py",
        "recommendation_code_sha256": HERE / "recommend_order.py",
        "forecast_manifest_sha256": MODEL_DIR / "run_manifest.json",
    }
    for key, path in previous.items():
        if sha256(path) != proof[key]:
            raise ValueError(f"Original experiment has changed: {path}")
    selected = json.loads((FORECAST_DIR / "verification.json").read_text())
    if selected["selected_2024_overall"] != METHOD:
        raise ValueError("Forecast differs from the model selected on 2024")
    return proof


def verify_median(daily, history, replay):
    """Independently rebuild same-weekday medians using the realized path of this policy."""
    available = daily.loc[daily["date"].le(FIRST_ORDER.isoformat()),
                          ["date", "sku_id", "sold_qty"]].copy()
    # The common bridge day follows FIRST_ORDER and is outside the target metrics.
    bridge = (FIRST_TARGET - DAY).isoformat()
    bridge_sales = daily.loc[daily["date"].eq(bridge), ["date", "sku_id", "sold_qty"]]
    merged = pd.concat([available, bridge_sales, replay[["date", "sku_id", "sold_qty"]]], ignore_index=True)
    if merged.duplicated(["date", "sku_id"]).any():
        raise ValueError("Duplicate labels during independent verification")
    sales = {(date.fromisoformat(row.date), row.sku_id): int(row.sold_qty)
             for row in merged.itertuples(index=False)}
    for row in history.itertuples(index=False):
        target, cutoff = date.fromisoformat(row.target_date), date.fromisoformat(row.as_of_date)
        previous = target - 7 * DAY
        values = [sales[previous - k * 7 * DAY, row.sku_id] for k in range(row.weekday_observations)]
        assert previous == cutoff - 5 * DAY and previous.isoformat() == row.last_history_day
        assert previous - (len(values) - 1) * 7 * DAY >= FIRST_HISTORY > previous - len(values) * 7 * DAY
        assert sum(values) == row.weekday_sales_in_history and median(values) == row.forecast_sales_qty
    return len(history)


def first_forecast(history):
    model = pd.read_csv(FORECAST_DIR / "predictions.csv")
    original = model.loc[model["target_date"].eq(FIRST_TARGET.isoformat()), ["sku_id", METHOD]].set_index("sku_id")
    first = history.loc[history["target_date"].eq(FIRST_TARGET.isoformat()),
                        ["sku_id", "forecast_sales_qty"]].set_index("sku_id")
    pd.testing.assert_series_equal(original[METHOD], first["forecast_sales_qty"], check_names=False)


def match_orders(movements, decisions):
    selected = decisions[["target_date", "sku_id", "quantity", "order_id"]].rename(columns={
        "target_date": "date", "quantity": "received_qty", "order_id": "receipt_order_id",
    })
    columns = ["received_qty", "receipt_order_id"]
    key = ["date", "sku_id"]
    pd.testing.assert_frame_equal(movements.set_index(key)[columns].sort_index(),
                                  selected.set_index(key)[columns].sort_index())


def main():
    prior = check_previous_run()
    daily, features, core, tables, manifest, catalog = pristine_inputs()
    scope = sorted([*core, LATE_SKU])
    demand = {(date.fromisoformat(r.date), r.sku_id): (r.demand_before_arrival_qty, r.demand_after_arrival_qty)
              for r in tables["simulation_truth.csv"].itertuples(index=False) if r.sku_id in scope}

    baseline, base_orders, initial = simulate("baseline", CalendarPolicy(), tables, scope, catalog, demand)
    parity = validate_baseline(baseline, base_orders, daily, tables["orders.csv"], scope)
    saved = pd.read_csv(HERE / "movements.csv")
    csv_types = {"receipt_order_id": "string"}
    pd.testing.assert_frame_equal(baseline.astype(csv_types), saved.loc[saved["policy"].eq("baseline")]
                                  .astype(csv_types).reset_index(drop=True))
    old = saved.loc[saved["policy"].eq("recommendation")].copy()
    validate_comparability(baseline, old)

    median_policy = MedianPolicy(daily, features, core, manifest)
    new, orders, new_initial = simulate("recommendation", median_policy, tables, scope, catalog, demand)
    assert initial == new_initial == prior["common_initial_state"]
    validate_comparability(baseline, new)
    history = pd.DataFrame(median_policy.history_log)
    assert history["as_of_date"].nunique() == (LAST_ORDER - FIRST_ORDER).days + 1
    first_forecast(history)
    match_orders(new, orders)
    checked = verify_median(daily, history, new)
    assert checked == 7300
    counts = history.groupby("as_of_date").size()
    assert counts.eq(20).all() and len(counts) == 365

    old["policy"] = "boosting_v1"
    new["policy"] = orders["policy"] = "weekday_median_v2"
    totals, finance = aggregate(pd.concat([baseline, old, new], ignore_index=True))
    all_rows = totals.loc[totals["group"].eq("all")].set_index("policy")
    base = all_rows.loc["baseline"]
    v1 = all_rows.loc["boosting_v1"]
    v2 = all_rows.loc["weekday_median_v2"]
    assert abs(v1["unmet_share"] - base["unmet_share"] - prior["unmet_share_delta"]) < 1e-12
    assert v1["wasted_qty"] - base["wasted_qty"] == prior["waste_delta"]
    numerator = int(v2["unmet_demand_qty"] - base["unmet_demand_qty"])
    waste = int(v2["wasted_qty"] - base["wasted_qty"])
    proof = {
        "passed": True, "method": METHOD, "changed_input": "D+2 forecast for core 20 SKU",
        "original_procurement_verification_sha256": sha256(HERE / "verification.json"),
        "forecast_v2_verification_sha256": sha256(FORECAST_DIR / "verification.json"),
        "source_sha256": sha256(Path(__file__)), "same_initial_state": initial,
        "baseline_reproduced": parity, "common_comparison_rows": int(base["pairs"]),
        "daily_forecast_cutoffs": len(counts), "owned_history_predictions_verified": checked,
        "first_forecast_matches_v2_on_common_history": True, "every_receipt_matches_placed_order": True,
        "median_vs_baseline_unmet_units": numerator, "median_vs_baseline_wasted_units": waste,
        "median_meets_h3": numerator < 0 and waste <= 0,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, frame in (("comparison", totals), ("finance_volumes", finance), ("movements", new),
                        ("decisions", orders), ("forecast_history", history)):
        frame.to_csv(OUTPUT / f"{name}.csv", index=False)
    (OUTPUT / "verification.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n")
    print(all_rows[["pairs", "sold_qty", "wasted_qty", "unmet_share"]].to_string())


if __name__ == "__main__":
    main()
