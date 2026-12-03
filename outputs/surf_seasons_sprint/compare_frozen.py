"""Evaluate fixed D+2 sales and conditional writeoff models on the same held-out dates."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import platform
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "surf_seasons_forecast_comparison"))

from seasonal import SEASONAL_ORDER, SARIMAX, fit_series
from multifactor import EVENTS, PROFILE, VARIANTS, WEATHER, build, fit, load_context, select_settings
from summarize import WEIGHTS, paired_blocks
from run_forecast import HISTORY, KEY, TWO_DAYS, check_inputs
import numpy as np
import pandas as pd
import scipy
import sklearn
import statsmodels

TRAIN_END = pd.Timestamp("2024-12-30")
TEST_DAYS = pd.date_range("2025-01-01", "2025-12-31")
BOOSTERS = ("boost_history", *VARIANTS)
SALES_BASE = ("seasonal_naive", "weekday_median", "sarima")
WRITE_OFF_BASE = ("zero", "seasonal_naive")
STOCK = ["closing_stock_as_of_qty", "known_receipt_d1_qty", "planned_d2_qty"]
WASTE_LAGS = ["waste_as_of_qty", "waste_t_minus_7_qty"]
WASTE_SETTINGS = dict(loss="poisson", max_iter=130, max_leaf_nodes=7,
                      learning_rate=0.08, min_samples_leaf=30, l2_regularization=3)
ARCHIVE_METHODS = ("events_same_rows", "proxy_same_rows", "archive_same_rows")
ARCHIVE_TIMES = ["valid_at", "issued_at", "available_at"]
SCORE_COLUMNS = ["target", "group", "model", "n", "n_dates", "positive_share", "actual_total", "forecast_total",
                 "mae", "rmse", "bias", "wape", "seasonal_mase", "n_sku_mase"]


def fixed_sarima(known, theta, scale):
    model = SARIMAX(known, order=(0, 0, 0), seasonal_order=SEASONAL_ORDER,
                    simple_differencing=True, concentrate_scale=False)
    prediction = model.filter([theta, scale]).forecast(2)[1]
    return max(0.0, float(known[-6] + prediction))


def seasonal_forecasts(daily, scope, first, last, fit_end, jobs):
    days = pd.date_range(first, last)
    history = daily.pivot(index="date", columns="sku_id", values="sold_qty").loc[:, scope]
    history.index = pd.to_datetime(history.index)
    if not history.index.equals(pd.date_range(history.index[0], history.index[-1])):
        raise ValueError("Regular closed sales history is required")
    training = history.loc[:fit_end]
    if training.index[-1] != fit_end or fit_end > days[0] - TWO_DAYS:
        raise ValueError("Seasonal fit must use only labels available for the first forecast")
    medians = training.groupby(training.index.dayofweek).median()
    index = history.index
    cutoffs = index.searchsorted(days - TWO_DAYS, side="right")
    if not index[cutoffs - 1].equals(days - TWO_DAYS):
        raise ValueError("Missing SARIMA state-update day")

    def one_sku(sku):
        y_fit = training[sku].to_numpy(float)
        initial, theta, status, result = fit_series(y_fit)
        sales = history[sku].to_numpy(float)
        scale = float(result.scale) if result is not None else None
        if scale is not None:
            np.testing.assert_allclose(fixed_sarima(y_fit, theta, scale), initial, atol=1e-10)
        forecast = [fixed_sarima(sales[:n], theta, scale) if scale is not None else float(sales[n-6])
                    for n in cutoffs]
        return pd.DataFrame({"sku_id": sku, "target_date": days, "sarima": forecast,
                             "weekday_median": medians.loc[days.dayofweek, sku].to_numpy(),
                             "theta_7": theta, "innovation_variance": scale, "sarima_fit_status": status,
                             "seasonal_fit_through": fit_end})

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return pd.concat(pool.map(one_sku, scope), ignore_index=True)


def sales_design(daily, features, scope, external):
    panel, designs, names, weather_source = build(daily, features, scope, external)
    columns = [i for i, name in enumerate(names) if name in HISTORY or name.startswith("sku_id_")]
    return panel, {"boost_history": designs[VARIANTS[0]][:, columns], **designs}, names, columns, weather_source


def sales_block(panel, designs, daily, scope, params, first, last, fit_end, jobs):
    dates = pd.DatetimeIndex(panel["target_date"])
    rows = np.flatnonzero(dates.to_series(index=panel.index).between(first, last))
    train_count = dates.searchsorted(fit_end, side="right")
    if train_count == 0 or dates[train_count - 1] != fit_end or fit_end > first - TWO_DAYS:
        raise ValueError("Invalid boosting cutoff")
    result = panel.iloc[rows][[*KEY, "as_of_at", "category", "sold_qty"]].copy()
    result["event_day"] = panel.iloc[rows][EVENTS].ne(0).any(axis=1).to_numpy()
    result["fit_through"] = fit_end
    result["seasonal_naive"] = panel.iloc[rows]["sales_d_minus_5"].to_numpy()
    forecasts = {name: fit(designs[name], panel["sold_qty"].to_numpy(), train_count, rows, params)
                 for name in BOOSTERS}
    result = result.assign(**forecasts)
    seasonal = seasonal_forecasts(daily, scope, first, last, fit_end, jobs)
    return result.merge(seasonal, on=KEY, validate="one_to_one").sort_values(KEY, ignore_index=True)


def choose_sales(validation):
    def mae(values):
        return float((values - validation["sold_qty"]).abs().mean())

    scores = {name: mae(validation[name]) for name in (*SALES_BASE, *BOOSTERS)}
    operational_boosters = BOOSTERS[:-1]
    top_booster = min(operational_boosters, key=scores.get)
    weights = {weight: mae(weight * validation[top_booster] + (1 - weight) * validation["sarima"])
               for weight in WEIGHTS}
    weight = min(weights, key=weights.get)
    scores["hybrid"] = weights[weight]
    methods = (*SALES_BASE, *operational_boosters, "hybrid")
    return scores, top_booster, weight, weights, min(methods, key=scores.get)


def archived_weather(path):
    rows = pd.read_csv(path)
    required = {*ARCHIVE_TIMES, "source", *WEATHER}
    if required.difference(rows.columns) or rows.empty:
        raise ValueError("Weather archive must contain timestamps, one source and all weather fields")
    if rows["source"].isna().any() or rows["source"].str.strip().eq("").any() or rows["source"].nunique() != 1:
        raise ValueError("Use one named weather source per archive")
    for field in ARCHIVE_TIMES:
        if not rows[field].astype("string").str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", na=False).all():
            raise ValueError(f"{field} requires a timezone offset")
        rows[field] = pd.to_datetime(rows[field], utc=True, format="mixed")
    if not np.isfinite(rows[WEATHER].to_numpy(float)).all() or rows["issued_at"].gt(rows["available_at"]).any():
        raise ValueError("Invalid weather data or availability before issue")
    zone = "Europe/Moscow"
    rows["target_date"] = rows["valid_at"].dt.tz_convert(zone).dt.normalize().dt.tz_localize(None)
    cutoff = (rows["target_date"] - TWO_DAYS + pd.Timedelta(hours=23)).dt.tz_localize(zone)
    valid = rows.loc[rows["available_at"].le(cutoff)].sort_values(["target_date", "issued_at", "available_at"])
    if valid.duplicated(["target_date", "issued_at", "available_at"]).any():
        raise ValueError("Ambiguous weather records for a target day and release")
    eligible = valid.drop_duplicates("target_date", keep="last").set_index("target_date")
    return eligible, rows["source"].iloc[0]


def empty_archive_tables():
    return {"weather_archive_2025": pd.DataFrame(columns=[
        *KEY, "as_of_at", "category", "sold_qty", *ARCHIVE_METHODS, *ARCHIVE_TIMES, "source",
    ]), "weather_archive_metrics": pd.DataFrame(columns=SCORE_COLUMNS)}


def compare_archived_weather(path, sales, panel, designs, settings, daily, scope):
    archive, source = archived_weather(path)
    weather = archive.reindex(panel["target_date"])[WEATHER].to_numpy(float)
    covered = np.isfinite(weather).all(axis=1)
    training = covered & panel["target_date"].le(TRAIN_END)
    test = covered & panel["target_date"].isin(TEST_DAYS)
    info = {
        "archive_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source": source, "timestamp_output_timezone": "UTC",
        "train_pairs": int(training.sum()), "test_pairs": int(test.sum()),
        "train_days": panel.loc[training, "target_date"].nunique(),
        "test_days": panel.loc[test, "target_date"].nunique(),
    }
    if training.sum() < 2 * settings["min_samples_leaf"] or not test.any():
        return info | {"status": "insufficient_coverage"}, empty_archive_tables()
    both = training | test
    n_train = int(training.sum())
    test_rows = np.arange(n_train, int(both.sum()))
    choices = {
        "events_same_rows": designs["boost_events"],
        "proxy_same_rows": designs["boost_weather"],
        "archive_same_rows": np.column_stack([designs["boost_weather"][:, :-len(WEATHER)], weather]),
    }
    subset = sales.loc[sales["target_date"].isin(panel.loc[test, "target_date"]),
                       [*KEY, "as_of_at", "category", "sold_qty"]].copy()
    if not subset[KEY].reset_index(drop=True).equals(panel.loc[test, KEY].reset_index(drop=True)):
        raise ValueError("Incomplete or unordered shared weather evaluation keys")
    labels = panel.loc[both, "sold_qty"].to_numpy()
    for method, matrix in choices.items():
        subset[method] = fit(matrix[both], labels, n_train, test_rows, settings)
    releases = archive.loc[archive.index.isin(subset["target_date"]), [*ARCHIVE_TIMES, "source"]]
    subset = subset.join(releases, on="target_date", validate="many_to_one")
    report = scores(subset, daily, scope, "sold_qty", choices)
    return info | {"status": "evaluated"}, {"weather_archive_2025": subset, "weather_archive_metrics": report}


def writeoff_panel(panel, daily, features, scope):
    # The already chosen D+2 quantity is a scenario input. Realized receipts and
    # demand from D+1 onward are unavailable and excluded from the design.
    actual = daily.loc[daily["sku_id"].isin(scope), ["date", "sku_id", "placed_qty", "wasted_qty"]].copy()
    actual["target_date"] = pd.to_datetime(actual.pop("date"))
    actual.sort_values(["sku_id", "target_date"], inplace=True)
    for lag, column in zip((2, 7), WASTE_LAGS, strict=True):
        actual[column] = actual.groupby("sku_id")["wasted_qty"].shift(lag)
    plan = actual[[*KEY, "placed_qty"]].rename(columns={"placed_qty": "planned_d2_qty"})
    plan["target_date"] += TWO_DAYS
    state = features[[*KEY, *STOCK[:-1]]].copy()
    state["target_date"] = pd.to_datetime(state["target_date"])
    enriched = (panel.merge(actual[[*KEY, "wasted_qty", *WASTE_LAGS]], on=KEY, validate="one_to_one")
                .merge(plan, on=KEY, validate="one_to_one").merge(state, on=KEY, validate="one_to_one"))
    if not enriched[KEY].equals(panel[KEY]):
        raise ValueError("Conditional writeoff inputs lost forecast keys")
    return enriched


def writeoff_block(waste, matrix, first, last, fit_end):
    through = waste["target_date"].le(fit_end)
    rows = np.flatnonzero(waste["target_date"].between(first, last))
    if fit_end > first - TWO_DAYS or not through.any():
        raise ValueError("Invalid writeoff cutoff")
    subset = waste.iloc[rows][[*KEY, "category", "as_of_at", "wasted_qty", *STOCK]].copy()
    subset["fit_through"] = fit_end
    subset["zero"] = 0.0
    subset["seasonal_naive"] = waste.iloc[rows][WASTE_LAGS[1]].to_numpy()
    subset["boost_poisson"] = fit(matrix, waste["wasted_qty"].to_numpy(), int(through.sum()), rows, WASTE_SETTINGS)
    return subset


def writeoff_design(panel, designs, daily, features, scope):
    waste = writeoff_panel(panel, daily, features, scope)
    matrix = np.column_stack([designs["boost_events"], waste[[*STOCK, *WASTE_LAGS]].to_numpy(float)])
    return waste, matrix


def scores(frame, daily, scope, target, methods):
    training = daily.loc[daily["sku_id"].isin(scope) & daily["date"].le(TRAIN_END.date().isoformat())]
    scale = (training.sort_values(["sku_id", "date"]).groupby("sku_id")[target]
             .apply(lambda s: s.diff(7).abs().mean()).replace(0, np.nan))
    groups = [("all", frame), ("positive_actual", frame.loc[frame[target].gt(0)])]
    if "event_day" in frame:
        groups.append(("announced_event", frame.loc[frame["event_day"]]))
    groups += [(f"category:{key}", rows) for key, rows in frame.groupby("category")]
    groups += [(f"sku:{key}", rows) for key, rows in frame.groupby("sku_id")]
    groups += [(f"month:{key}", rows) for key, rows in frame.groupby(frame["target_date"].dt.month)]
    results = []
    for group, rows in groups:
        if rows.empty:
            continue
        actual = rows[target]
        for name in methods:
            error = rows[name] - actual
            scaled = error.abs().div(rows["sku_id"].map(scale)).groupby(rows["sku_id"]).mean().dropna()
            results.append({
                "target": target, "group": group, "model": name, "n": len(rows), "n_dates": rows["target_date"].nunique(),
                "positive_share": float(actual.gt(0).mean()), "actual_total": int(actual.sum()),
                "forecast_total": float(rows[name].sum()), "mae": float(error.abs().mean()),
                "rmse": float(np.sqrt(error.pow(2).mean())), "bias": float(error.mean()),
                "wape": float(error.abs().sum() / actual.sum()) if actual.sum() else None,
                "seasonal_mase": float(scaled.mean()) if len(scaled) else None, "n_sku_mase": len(scaled),
            })
    return pd.DataFrame(results, columns=SCORE_COLUMNS)


def verify_time_boundary(daily, features, scope, external, design, selected_params, jobs):
    cutoff = pd.Timestamp("2025-07-07")
    target = cutoff + TWO_DAYS
    changed = daily.copy()
    changed.loc[changed["date"].gt(cutoff.date().isoformat()), ["sold_qty", "wasted_qty", "placed_qty"]] += 1000
    changed_external = external.copy()
    changed_external.loc[changed_external["date"].gt(cutoff.date().isoformat()), WEATHER] += 1000
    changed_features = features.copy()
    future = pd.to_datetime(changed_features["as_of_date"]).gt(cutoff)
    changed_features.loc[future, STOCK[:-1]] += 1000
    panel, matrices = design
    other, other_matrices, _, _, _ = sales_design(changed, changed_features, scope, changed_external)
    row = panel["target_date"].eq(target)
    for name in BOOSTERS[:-1]:
        np.testing.assert_array_equal(matrices[name][row], other_matrices[name][row])
    if np.array_equal(matrices[VARIANTS[-1]][row], other_matrices[VARIANTS[-1]][row]):
        raise ValueError("The retrospective target-day weather diagnostic must respond to changed weather")

    before = sales_block(panel, matrices, daily, scope, selected_params, target, target, TRAIN_END, jobs)
    after = sales_block(other, other_matrices, changed, scope, selected_params, target, target, TRAIN_END, jobs)
    operational = [*SALES_BASE, *BOOSTERS[:-1]]
    pd.testing.assert_frame_equal(before[operational], after[operational])
    waste, matrix = writeoff_design(panel, matrices, daily, features, scope)
    changed_waste, changed_matrix = writeoff_design(other, other_matrices, changed, changed_features, scope)
    baseline_waste = writeoff_block(waste, matrix, target, target, TRAIN_END)
    altered_waste = writeoff_block(changed_waste, changed_matrix, target, target, TRAIN_END)
    prediction_columns = [*WRITE_OFF_BASE, "boost_poisson", *STOCK]
    pd.testing.assert_frame_equal(baseline_waste[prediction_columns], altered_waste[prediction_columns])


def run(output, jobs, archive_path):
    daily, features, facts, scope, external, hashes = load_context()
    panel, designs, names, history_columns, weather = sales_design(daily, features, scope, external)
    check_inputs(daily, features, facts, scope, panel.drop(columns=PROFILE))
    settings, tuning = select_settings(panel, designs)
    windows = [(month.start_time, min(month.end_time.normalize(), TRAIN_END))
               for month in pd.period_range("2024-09", "2024-12", freq="M")]
    validation = pd.concat([sales_block(panel, designs, daily, scope, settings, first, last,
                                       first - TWO_DAYS, jobs) for first, last in windows], ignore_index=True)
    chosen_scores, booster, weight, weights, winner = choose_sales(validation)
    validation["hybrid"] = weight * validation[booster] + (1 - weight) * validation["sarima"]
    print(f"Validation winner: {winner}. Computing the 2025 forecasts.", flush=True)
    sales = sales_block(panel, designs, daily, scope, settings, TEST_DAYS[0], TEST_DAYS[-1], TRAIN_END, jobs)
    sales["hybrid"] = weight * sales[booster] + (1 - weight) * sales["sarima"]
    waste_panel, waste_matrix = writeoff_design(panel, designs, daily, features, scope)
    waste_validation = pd.concat([writeoff_block(waste_panel, waste_matrix, first, last, first - TWO_DAYS)
                                  for first, last in windows], ignore_index=True)
    waste = writeoff_block(waste_panel, waste_matrix, TEST_DAYS[0], TEST_DAYS[-1], TRAIN_END)
    waste_models = (*WRITE_OFF_BASE, "boost_poisson")
    waste_selection = {name: float((waste_validation[name] - waste_validation["wasted_qty"]).abs().mean())
                       for name in waste_models}

    expected = pd.MultiIndex.from_product([TEST_DAYS, scope], names=KEY)
    for frame in (sales, waste):
        if not pd.MultiIndex.from_frame(frame[KEY]).equals(expected):
            raise ValueError("Mismatched keys across forecast targets")
    validate_keys = pd.MultiIndex.from_product([
        pd.date_range("2024-09-01", TRAIN_END), scope,
    ], names=KEY)
    for frame in (validation, waste_validation):
        if not pd.MultiIndex.from_frame(frame[KEY]).equals(validate_keys):
            raise ValueError("Mismatched monthly validation keys")
    verify_time_boundary(daily, features, scope, external, (panel, designs), settings, jobs)
    sales_scores = scores(sales, daily, scope, "sold_qty", (*SALES_BASE, *BOOSTERS, "hybrid"))
    waste_scores = scores(waste, daily, scope, "wasted_qty", waste_models)
    comparisons = paired_blocks(sales, [
        ("weekday_median", "seasonal_naive"), ("sarima", "weekday_median"),
        ("boost_history_calendar", "boost_history"), ("boost_events", "boost_history_calendar"),
        ("boost_weather", "boost_events"), ("hybrid", "weekday_median"),
    ])
    archive_info, archive_tables = (compare_archived_weather(archive_path, sales, panel, designs,
                                                              settings, daily, scope)
                                    if archive_path is not None else ({"status": "not_supplied"}, empty_archive_tables()))
    metadata = {
        "sales_and_writeoff_train_through": TRAIN_END.date().isoformat(),
        "sales_and_writeoff_boosting_train_rows": int(panel["target_date"].le(TRAIN_END).sum()),
        "forecast_cutoff": "D at 23:00 Europe/Moscow",
        "target": "D+2",
        "sales_boosting_settings": settings, "sales_tuning_2024": tuning,
        "sales_validation_mae_2024": chosen_scores, "sales_selected_2024": winner,
        "hybrid_boosting_component": booster, "hybrid_weight": weight, "hybrid_grid_mae_2024": weights,
        "sarima_order": [0, 0, 0], "sarima_seasonal_order": SEASONAL_ORDER,
        "validation_windows": [{"first_target": first.date().isoformat(), "last_target": last.date().isoformat(),
                                "last_fit_label": (first - TWO_DAYS).date().isoformat()}
                               for first, last in windows],
        "sales_boosting_history_features": [names[i] for i in history_columns],
        "sales_boosting_full_feature_list": names,
        "writeoff_features": {"sales_subset": "boost_events", "additional": [*STOCK, *WASTE_LAGS]},
        "writeoff_settings": WASTE_SETTINGS,
        "writeoffs_validation_mae_2024": waste_selection,
        "writeoffs_selected_by_mae_2024": min(waste_models, key=waste_selection.get),
        "writeoff_policy": "conditional on the original calendar quantity placed for D+2, treated as scenario input",
        "weather": weather,
        "weather_archive": archive_info,
        "post_cutoff_perturbation_passed": True,
        "shared_keys_test": len(expected), "shared_keys_sales_validation": len(validate_keys),
        "reuses_previously_explored_synthetic_2025": True, "input_sha256": hashes,
        "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "pandas": pd.__version__, "scipy": scipy.__version__,
                     "statsmodels": statsmodels.__version__, "scikit_learn": sklearn.__version__},
    }
    output.mkdir(parents=True, exist_ok=True)
    tables = {"sales_2024_validation": validation, "sales_2025": sales,
              "writeoffs_2024_validation": waste_validation, "writeoffs_2025": waste,
              "sales_metrics": sales_scores, "writeoff_metrics": waste_scores,
              "sales_paired_differences": pd.DataFrame(comparisons), **archive_tables}
    for name, frame in tables.items():
        frame.to_csv(output / f"{name}.csv", index=False)
    (output / "manifest.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n")
    table = pd.concat([sales_scores.loc[sales_scores["group"].eq("all")],
                       waste_scores.loc[waste_scores["group"].isin(("all", "positive_actual"))]])
    print(table[["target", "group", "model", "mae", "wape", "bias"]].to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--weather-archive", type=Path)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    run(args.output, args.jobs, args.weather_archive)
