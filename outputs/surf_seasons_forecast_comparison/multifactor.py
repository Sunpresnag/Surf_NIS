"""Compare nested inputs in D+2 boosting forecasts with daily refits."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

from seasonal import HERE, TARGETS
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from run_forecast import (
    EVENTS, KEY, RELEASE, TWO_DAYS, design_matrix, feature_panel, load_release, verified_csv,
)

OTHER_CALENDAR = ["is_working_saturday", "is_school_holiday", "is_long_weekend", "tourist_activity_index"]
WEATHER = ["temp_open_mean", "precip_open_mm", "wind_open_mean_ms"]
PROFILE = ["same_weekday_median", "same_weekday_mean_8"]
VARIANTS = ("boost_history_calendar", "boost_events", "boost_weather", "diagnostic_realized_weather")
SEED = 20261115
GRID = (
    {"loss": "absolute_error", "max_iter": 130, "max_leaf_nodes": 7, "learning_rate": 0.08,
     "min_samples_leaf": 30, "l2_regularization": 3},
    {"loss": "absolute_error", "max_iter": 175, "max_leaf_nodes": 15, "learning_rate": 0.06,
     "min_samples_leaf": 40, "l2_regularization": 5},
    {"loss": "poisson", "max_iter": 130, "max_leaf_nodes": 7, "learning_rate": 0.08,
     "min_samples_leaf": 30, "l2_regularization": 3},
)


def load_context():
    daily, features, events, scope, hashes = load_release()
    checked = json.loads((RELEASE / "verification.json").read_text())["csv_hashes"]
    external = verified_csv(RELEASE / "External_Factors.csv", checked["External_Factors.csv"])
    return daily, features, events, scope, external, hashes | {"External_Factors.csv": checked["External_Factors.csv"]}


def read_archived_weather(path):
    data = pd.read_csv(path, parse_dates=["target_date"])
    fields = ["target_date", "published_at", *WEATHER]
    if not set(fields).issubset(data.columns) or data["target_date"].duplicated().any():
        raise ValueError("Expected one archived forecast per target date and a publication timestamp")
    timestamp_text = data["published_at"].astype("string")
    if not timestamp_text.str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", regex=True, na=False).all():
        raise ValueError("Every publication timestamp needs a timezone offset")
    published = pd.to_datetime(timestamp_text, utc=True, errors="raise")
    cutoff = ((data["target_date"] - TWO_DAYS + pd.Timedelta(hours=23))
              .dt.tz_localize("Europe/Moscow").dt.tz_convert("UTC"))
    if not published.le(cutoff).all() or not np.isfinite(data[WEATHER]).all().all():
        raise ValueError("An archived weather value is missing or published after D")
    return data.set_index("target_date")[WEATHER]


def build(daily, features, scope, external, archived=None):
    panel = feature_panel(daily, features, scope)
    profile = daily.loc[daily["sku_id"].isin(scope), ["date", "sku_id", "sold_qty"]].copy()
    profile["target_date"] = pd.to_datetime(profile.pop("date"))
    profile.sort_values(KEY, inplace=True)
    profile["weekday"] = profile["target_date"].dt.dayofweek
    by_weekday = profile.groupby(["sku_id", "weekday"])["sold_qty"]
    profile["same_weekday_median"] = by_weekday.transform(lambda s: s.shift().expanding().median())
    profile["same_weekday_mean_8"] = by_weekday.transform(lambda s: s.shift().rolling(8, min_periods=1).mean())
    panel = panel.merge(profile[[*KEY, *PROFILE]], on=KEY, validate="one_to_one")
    ext = external.copy()
    ext.index = pd.DatetimeIndex(pd.to_datetime(ext["date"]), name="date")
    dates = pd.DatetimeIndex(panel["target_date"])
    base, _, feature_names = design_matrix(panel)
    calendar = ext.loc[dates, OTHER_CALENDAR].copy()
    calendar["school_holiday_unknown"] = calendar["is_school_holiday"].isna()
    calendar["is_school_holiday"] = calendar["is_school_holiday"].fillna(0)
    context = np.column_stack([base, panel[PROFILE].to_numpy(float), calendar.to_numpy(float)])
    with_events = np.column_stack([context, panel[EVENTS].to_numpy(float)])
    climatology = ext.loc[dates, ["temp_climate_normal"]].to_numpy(float)
    if archived is None:
        weather_dates = dates - pd.Timedelta(days=9)
        weather = ext.loc[weather_dates, WEATHER].to_numpy(float)
        weather_source = "climate_1991_2020_and_D_minus_7"
    else:
        weather = archived.reindex(dates)[WEATHER].to_numpy(float)
        weather_source = "timestamped_pre_cutoff_forecast_archive"
    actual_target_weather = ext.loc[dates, WEATHER].to_numpy(float)
    designs = {
        VARIANTS[0]: context,
        VARIANTS[1]: with_events,
        VARIANTS[2]: np.column_stack([with_events, climatology, weather]),
        VARIANTS[3]: np.column_stack([with_events, climatology, actual_target_weather]),
    }
    if any(not np.isfinite(x).all() for x in designs.values()):
        raise ValueError("Each model requires complete, finite inputs")
    all_features = feature_names + PROFILE + calendar.columns.tolist() + EVENTS + ["temp_climate_normal", *WEATHER]
    return panel, designs, all_features, weather_source


def fit(matrix, labels, n_train, rows, params):
    model = HistGradientBoostingRegressor(**params, early_stopping=False, random_state=SEED)
    model.fit(matrix[:n_train], labels[:n_train])
    preds = model.predict(matrix[rows])
    if not np.isfinite(preds).all():
        raise ValueError("Non-finite boosting forecast")
    return np.maximum(0, preds)


def select_settings(panel, designs):
    dates = pd.DatetimeIndex(panel["target_date"])
    y = panel["sold_qty"].to_numpy()
    matrix = designs["boost_weather"]
    validation = panel["target_date"].between("2024-09-01", "2024-12-30")
    scores = []
    for i, config in enumerate(GRID):
        errors = []
        for month in pd.period_range("2024-09", "2024-12", freq="M"):
            mask = validation & panel["target_date"].dt.to_period("M").eq(month)
            rows = np.flatnonzero(mask)
            available = dates.searchsorted(month.start_time - TWO_DAYS, side="right")
            preds = fit(matrix, y, available, rows, config)
            errors.extend(np.abs(preds - y[rows]))
        scores.append({"configuration": i, "n": len(errors), "mae_2024": float(np.mean(errors)), **config})
    best = min(scores, key=lambda row: row["mae_2024"])
    return GRID[best["configuration"]], scores


def verify_future_invariance(daily, features, scope, external, archived, panel, designs, params):
    cutoff = pd.Timestamp("2025-07-07")
    target = cutoff + TWO_DAYS
    changed_daily, changed_external = daily.copy(), external.copy()
    date_str = cutoff.date().isoformat()
    changed_daily.loc[changed_daily["date"].gt(date_str), "sold_qty"] += 100
    changed_external.loc[changed_external["date"].gt(date_str), WEATHER] += 100
    other_panel, other, _, _ = build(changed_daily, features, scope, changed_external, archived)
    through = panel["target_date"].le(cutoff)
    rows = np.flatnonzero(panel["target_date"].eq(target))
    n_train = int(through.sum())
    np.testing.assert_array_equal(panel.loc[through, "sold_qty"], other_panel.loc[through, "sold_qty"])
    for name in VARIANTS[:-1]:
        np.testing.assert_array_equal(designs[name][:n_train], other[name][:n_train])
        np.testing.assert_array_equal(designs[name][rows], other[name][rows])
    name = "boost_weather"
    previous = fit(designs[name], panel["sold_qty"].to_numpy(), n_train, rows, params)
    perturbed = fit(other[name], other_panel["sold_qty"].to_numpy(), n_train, rows, params)
    np.testing.assert_array_equal(previous, perturbed)
    if np.array_equal(designs[VARIANTS[-1]][rows], other[VARIANTS[-1]][rows]):
        raise ValueError("Diagnostic weather should respond to a change on T")


def daily_outputs(panel, designs, params, jobs):
    dates = pd.DatetimeIndex(panel["target_date"])
    labels = panel["sold_qty"].to_numpy()
    groups = panel.groupby("target_date").indices

    def forecast(target):
        cutoff = target - TWO_DAYS
        n_train = dates.searchsorted(cutoff, side="right")
        rows = groups[target]
        if dates[n_train - 1] != cutoff or dates[rows[0]] != target or n_train >= rows[0]:
            raise ValueError(f"Bad temporal split {cutoff} -> {target}")
        info = panel.iloc[rows][[*KEY, "as_of_at", "category", "sold_qty"]].copy()
        info["split"] = "validation" if target.year == 2024 else "test"
        info["n_train_boost"] = n_train
        info["last_train_label"] = cutoff
        info["seasonal_naive"] = panel.iloc[rows]["sales_d_minus_5"].to_numpy()
        info["last_closed_sales"] = panel.iloc[rows]["sales_d_minus_0"].to_numpy()
        info["event_day"] = panel.iloc[rows][EVENTS].ne(0).any(axis=1).to_numpy()
        for name, matrix in designs.items():
            info[name] = fit(matrix, labels, n_train, rows, params)
        return info

    collected = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for i, result in enumerate(pool.map(forecast, TARGETS), start=1):
            collected.append(result)
            if i % 60 == 0 or i == len(TARGETS):
                print(f"Boosting: {i}/{len(TARGETS)} days.", flush=True)
    return pd.concat(collected, ignore_index=True)


def main(jobs, archive):
    daily, features, _, scope, external, hashes = load_context()
    archived = read_archived_weather(archive) if archive else None
    panel, designs, names, weather_source = build(daily, features, scope, external, archived)
    params, tuning = select_settings(panel, designs)
    print(f"Selected from 2024 only: {params}", flush=True)
    verify_future_invariance(daily, features, scope, external, archived, panel, designs, params)
    predictions = daily_outputs(panel, designs, params, jobs)
    daily_counts = predictions.groupby("split").size().to_dict()
    if daily_counts != {"test": 7300, "validation": 2420} or predictions.duplicated(KEY).any():
        raise ValueError("Incorrect comparison window")
    predictions.to_csv(HERE / "multifactor_predictions.csv", index=False)
    pd.DataFrame(tuning).to_csv(HERE / "validation_configurations.csv", index=False)
    metadata = {"selected_params": params, "features": names, "weather_source": weather_source,
                "diagnostic_weather": "completed target-day reanalysis, unavailable at D",
                "input_hashes": hashes, "future_perturbation_passed": True, "daily_counts": daily_counts,
                "tuning_windows": "monthly validation 2024-09 through 2024-12-30",
                "daily_refit": "all 121 validation dates and 365 test dates"}
    if archive:
        import hashlib
        metadata["archived_weather_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    (HERE / "multifactor_manifest.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--weather-archive", type=Path)
    args = parser.parse_args()
    main(args.jobs, args.weather_archive)
