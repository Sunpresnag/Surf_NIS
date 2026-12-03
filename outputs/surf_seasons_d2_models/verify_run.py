"""Verify the saved daily D+2 evaluation and report the separate cold-start series."""

import json

from run_forecast import (
    HERE, KEY, METHODS, TEST_END, TEST_START, TWO_DAYS, design_matrix, feature_panel,
    fit_predict, load_release,
)
import numpy as np
import pandas as pd


def check_daily_refits(predictions, history, manifest):
    train_begin = pd.Timestamp("2024-01-30")
    test_label_begin = pd.Timestamp(TEST_START)
    targets = pd.Series(pd.date_range(TEST_START, TEST_END))
    expected_d = targets - TWO_DAYS
    sku_count = len(manifest["sku_ids"])
    pd.testing.assert_series_equal(history["target_date"], targets, check_names=False)
    for column in ("as_of_date", "last_train_label"):
        pd.testing.assert_series_equal(history[column], expected_d, check_names=False)
    expected_train = (expected_d - train_begin).dt.days.add(1).mul(sku_count)
    expected_2025 = (expected_d - test_label_begin).dt.days.add(1).clip(lower=0).mul(sku_count)
    pd.testing.assert_series_equal(history["n_train"], expected_train, check_names=False)
    pd.testing.assert_series_equal(history["train_2025_labels"], expected_2025, check_names=False)
    assert history["n_test"].eq(sku_count).all()

    test = predictions.loc[predictions["split"].eq("test_daily_refit")]
    assert set(test["model"]) == set(METHODS)
    expected_keys = pd.MultiIndex.from_product([targets, manifest["sku_ids"]], names=KEY)
    for _, group in test.groupby("model"):
        keys = pd.MultiIndex.from_frame(group[KEY])
        assert keys.equals(expected_keys)
        assert np.isfinite(group["forecast_sales_qty"]).all()
        assert group["forecast_sales_qty"].ge(0).all()
        expected_cutoffs = (group["target_date"] - TWO_DAYS).dt.strftime("%Y-%m-%dT23:00:00+03:00")
        assert group["as_of_at"].eq(expected_cutoffs).all()


def check_forecast_against_future_changes(daily, features, scope, predictions):
    cutoff = pd.Timestamp("2024-12-30")
    target = cutoff + TWO_DAYS
    changed_daily = daily.copy()
    changed_daily.loc[changed_daily["date"].gt(cutoff.date().isoformat()), "sold_qty"] += 100
    changed = feature_panel(changed_daily, features, scope)
    rows = np.flatnonzero(changed["target_date"].eq(target))
    n_train = changed["target_date"].le(cutoff).sum()
    base, extra, _ = design_matrix(changed)
    refit = fit_predict(base, extra, changed["sold_qty"].to_numpy(), n_train, rows)
    saved = predictions.loc[predictions["target_date"].eq(target)]
    for model, forecast in refit.items():
        expected = saved.loc[saved["model"].eq(model), "forecast_sales_qty"].to_numpy()
        np.testing.assert_allclose(forecast, expected, rtol=1e-12, atol=1e-12)


def cold_start(daily):
    sku = "SURF_028"
    admitted = pd.Timestamp("2025-07-04")
    targets = pd.Series(pd.date_range(admitted + TWO_DAYS, TEST_END), name="target_date")
    history = daily.loc[daily["sku_id"].eq(sku)].set_index("date")["sold_qty"]
    sources = targets - pd.Timedelta(days=7)
    weekly = [int(history[day.date().isoformat()]) if day >= admitted else 0 for day in sources]
    result = pd.DataFrame({"sku_id": sku, "target_date": targets, "as_of_date": targets - TWO_DAYS,
                           "weekly_source_date": sources.where(sources.ge(admitted)),
                           "sold_qty": history.reindex(targets.dt.strftime("%Y-%m-%d")).to_numpy(),
                           "forecast_sales_qty": weekly})
    if len(result) != 179 or result["sold_qty"].isna().any():
        raise ValueError("Incomplete cold-start test scope")
    result.to_csv(HERE / "cold_start.csv", index=False)
    error = result["forecast_sales_qty"] - result["sold_qty"]
    return {"sku_id": sku, "n": len(result), "sold_sum": int(result["sold_qty"].sum()),
            "mae": float(error.abs().mean()), "bias": float(error.mean())}


def main():
    manifest = json.loads((HERE / "run_manifest.json").read_text())
    predictions = pd.read_csv(HERE / "predictions.csv", parse_dates=["target_date"])
    history = pd.read_csv(HERE / "training_windows.csv",
                          parse_dates=["target_date", "as_of_date", "last_train_label"])
    daily, features, _, scope, _ = load_release()
    check_daily_refits(predictions, history, manifest)
    check_forecast_against_future_changes(daily, features, scope, predictions)
    example_days = history.iloc[[0, 1, 2, -1]].copy()
    for name in ("target_date", "as_of_date", "last_train_label"):
        example_days[name] = example_days[name].dt.strftime("%Y-%m-%d")
    evidence = {
        "passed": True, "daily_cutoffs": len(history), "methods": list(METHODS),
        "test_rows_per_method": len(history) * len(scope),
        "boundary_examples": example_days.to_dict("records"),
        "prediction_invariance_after_2024_12_30": True,
        "cold_start": cold_start(daily),
    }
    (HERE / "verification.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(f"Verified {len(history)} expanding windows, future-sales invariance and 179 cold-start forecasts.")


if __name__ == "__main__":
    main()
