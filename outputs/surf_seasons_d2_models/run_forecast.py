"""Evaluate daily D+2 sales forecasts with an expanding training window."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import warnings

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

import numpy as np
import pandas as pd
import scipy
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import PoissonRegressor


HERE = Path(__file__).resolve().parent
RELEASE = HERE.parent / "surf_seasons_2024_2025_d2"
EVENT_FACTS = HERE.parent / "surf_merged_2024_2025_v3" / "Event_Facts.csv"
VALIDATION_CUTOFF = pd.Timestamp("2024-08-30")
VALIDATION_START = "2024-09-01"
VALIDATION_END = "2024-12-30"
TEST_START = "2025-01-01"
TEST_END = "2025-12-31"
TWO_DAYS = pd.Timedelta(days=2)
LAGS = (0, 5, 7, 14, 27)
EVENTS = ["target_nearby_announced_events", "target_announced_road_closure",
          "target_announced_metro_restriction"]
CATEGORICAL = ["sku_id", "target_weekday", "target_month"]
FLAGS = ["target_is_day_off", "target_is_holiday"]
HISTORY = [f"sales_d_minus_{lag}" for lag in LAGS] + ["sales_mean_7", "sales_mean_28"]
REFERENCES = ("seasonal_naive", "last_closed_sales")
CANDIDATES = ("poisson_glm", "boosting", "boosting_events")
METHODS = REFERENCES + CANDIDATES
BOOSTING = {
    "loss": "absolute_error", "max_iter": 160, "max_leaf_nodes": 15,
    "learning_rate": 0.06, "l2_regularization": 5, "min_samples_leaf": 40,
    "early_stopping": False, "random_state": 20261115,
}
GLM = {"alpha": 0, "solver": "newton-cholesky", "max_iter": 100, "tol": 1e-8}
KEY = ["target_date", "sku_id"]


def verified_csv(path, expected, **kwargs):
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"Unexpected content in {path}")
    return pd.read_csv(path, **kwargs)


def load_release():
    verified = json.loads((RELEASE / "verification.json").read_text())["csv_hashes"]
    expected = json.loads((RELEASE / "inputs_sha256.json").read_text())
    names = ["daily.csv", "receipts.csv", "features_d2.csv"]
    daily, receipts, features = [verified_csv(RELEASE / name, verified[name]) for name in names]
    events = verified_csv(EVENT_FACTS, expected[EVENT_FACTS.name])
    scope = sorted(receipts.loc[(receipts["received_qty"] > 0)
                                & receipts["received_at"].str.startswith("2024"), "sku_id"].unique())
    known_scope = set(receipts.loc[(receipts["received_qty"] > 0)
                                  & (receipts["received_at"].str[:10] <= "2024-08-30"), "sku_id"])
    if len(scope) != 20 or set(scope) != known_scope:
        raise ValueError("Unexpected scope at the start of validation")
    input_hashes = {name: verified[name] for name in names}
    return daily, features, events, scope, input_hashes | {EVENT_FACTS.name: expected[EVENT_FACTS.name]}


def available_events(events, cutoff, target):
    active = events.loc[events["included_in_model"].eq(1)
                        & events["announced_date"].fillna("9999-12-31").lt(cutoff)
                        & events["start_date"].le(target) & events["end_date"].ge(target)]
    nearby = active.loc[active["distance_m"].le(1500)]
    return len(nearby), int(nearby["road_closure_flag"].eq(1).any()), int(
        active["metro_exit_restriction_flag"].eq(1).any()
    )


def feature_panel(daily, features, scope):
    history = daily.loc[daily["sku_id"].isin(scope), ["date", "sku_id", "category", "sold_qty"]].copy()
    history["target_date"] = pd.to_datetime(history.pop("date"), format="%Y-%m-%d")
    history.sort_values(["sku_id", "target_date"], inplace=True)
    coverage = history.groupby("sku_id")["target_date"]
    if (history.duplicated(KEY).any()
            or not coverage.diff().dropna().eq(pd.Timedelta(days=1)).all()):
        raise ValueError("Expected a complete daily sales panel")
    sales = history.groupby("sku_id")["sold_qty"]
    for lag in LAGS:
        history[f"sales_d_minus_{lag}"] = sales.shift(2 + lag)
    for window in (7, 28):
        history[f"sales_mean_{window}"] = sales.transform(
            lambda values: values.shift(2).rolling(window).mean()
        )
    known = features.loc[features["sku_id"].isin(scope),
                         [*KEY, "as_of_at", *CATEGORICAL[1:], *FLAGS, *EVENTS]].copy()
    known["target_date"] = pd.to_datetime(known["target_date"], format="%Y-%m-%d")
    panel = history.dropna(subset=HISTORY).merge(known, on=KEY, validate="one_to_one")
    if len(panel) != len(history.dropna(subset=HISTORY)):
        raise ValueError("Missing calendar or announcement features")
    panel.sort_values(KEY, inplace=True, ignore_index=True)
    cutoff = panel["target_date"] - TWO_DAYS
    if not panel["as_of_at"].eq(cutoff.dt.strftime("%Y-%m-%dT23:00:00+03:00")).all():
        raise ValueError("Dates do not match the D+2 order schedule")
    return panel


def design_matrix(panel):
    # Vocabularies are known at design time. Use one reference level per categorical feature.
    for name, levels in (
        ("sku_id", sorted(panel["sku_id"].unique())),
        ("target_weekday", list(range(7))),
        ("target_month", list(range(1, 13))),
    ):
        if not panel[name].isin(levels).all():
            raise ValueError(f"Unknown value in {name}")
    frame = panel[[*CATEGORICAL, *FLAGS, *HISTORY]].copy()
    frame["target_weekday"] = pd.Categorical(frame["target_weekday"], categories=range(7))
    frame["target_month"] = pd.Categorical(frame["target_month"], categories=range(1, 13))
    matrix = pd.get_dummies(frame, columns=CATEGORICAL, drop_first=True, dtype=float)
    base = matrix.to_numpy(dtype=float)
    extra = np.column_stack([base, panel[EVENTS].to_numpy(dtype=float)])
    return base, extra, matrix.columns.tolist()


def check_inputs(daily, features, facts, scope, panel):
    unique = features.drop_duplicates("target_date")
    for row in unique.itertuples(index=False):
        actual = available_events(facts, row.as_of_date, row.target_date)
        if actual != tuple(getattr(row, name) for name in EVENTS):
            raise ValueError(f"Event announcement audit failed for {row.target_date}")
    for cutoff in ("2024-12-30", "2025-07-07", "2025-12-29"):
        changed = daily.copy()
        changed.loc[changed["date"].gt(cutoff), "sold_qty"] += 100
        new_panel = feature_panel(changed, features, scope)
        target = pd.Timestamp(cutoff) + TWO_DAYS
        through_cutoff = panel["target_date"].le(cutoff)
        at_target = panel["target_date"].eq(target)
        pd.testing.assert_frame_equal(panel.loc[through_cutoff], new_panel.loc[through_cutoff])
        columns = [*CATEGORICAL, *FLAGS, *HISTORY, *EVENTS]
        pd.testing.assert_frame_equal(panel.loc[at_target, columns], new_panel.loc[at_target, columns])
        event = facts.iloc[[0]].copy()
        event["announced_date"] = (pd.Timestamp(cutoff) + pd.Timedelta(days=1)).date().isoformat()
        target_string = target.date().isoformat()
        event[["start_date", "end_date"]] = target_string
        event[["included_in_model", "distance_m", "road_closure_flag",
               "metro_exit_restriction_flag"]] = [1, 100, 1, 1]
        combined = pd.concat([facts, event], ignore_index=True)
        if available_events(facts, cutoff, target_string) != available_events(combined, cutoff, target_string):
            raise ValueError(f"Future announcement changed the features at {cutoff}")
    print(f"Verified event flags on {len(unique)} dates and future-input perturbations on three dates.",
          flush=True)


def fit_predict(base, extra, labels, n_train, rows):
    # Months not yet observed in the training window retain the reference-level effect.
    varying = np.ptp(base[:n_train], axis=0) > 0
    glm = PoissonRegressor(**GLM)
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        glm.fit(base[:n_train, varying], labels[:n_train])
    outputs = {"poisson_glm": glm.predict(base[rows][:, varying])}
    for name, matrix in (("boosting", base), ("boosting_events", extra)):
        model = HistGradientBoostingRegressor(**BOOSTING).fit(matrix[:n_train], labels[:n_train])
        outputs[name] = model.predict(matrix[rows])
    for name, forecast in outputs.items():
        if not np.isfinite(forecast).all():
            raise ValueError(f"Non-finite output from {name}")
    return {name: np.maximum(0, forecast) for name, forecast in outputs.items()}


def forecast_records(panel, rows, predictions, split):
    block = panel.iloc[rows][["as_of_at", *KEY, "category", "sold_qty", *EVENTS]].copy()
    block["has_announced_event"] = block[EVENTS].ne(0).any(axis=1)
    block.drop(columns=EVENTS, inplace=True)
    baseline = {
        "seasonal_naive": panel.iloc[rows]["sales_d_minus_5"].to_numpy(),
        "last_closed_sales": panel.iloc[rows]["sales_d_minus_0"].to_numpy(),
    }
    return pd.concat([
        block.assign(split=split, model=name, forecast_sales_qty=forecast)
        for name, forecast in (baseline | predictions).items()
    ], ignore_index=True)


def metric_records(forecasts):
    output = []
    for (split, model), rows in forecasts.groupby(["split", "model"], sort=False):
        subsets = [("all", rows), ("announced_event", rows.loc[rows["has_announced_event"]])]
        subsets += list(rows.groupby("category", sort=True))
        for group, subset in subsets:
            error = subset["forecast_sales_qty"] - subset["sold_qty"]
            sales = int(subset["sold_qty"].sum())
            absolute_error = error.abs().sum()
            output.append(dict(split=split, model=model, group=group, n=len(subset),
                               n_dates=subset["target_date"].nunique(), sold_sum=sales,
                               mae=absolute_error / len(subset) if len(subset) else None,
                               wape=absolute_error / sales if sales else None,
                               bias=error.mean() if len(subset) else None))
    return pd.DataFrame(output)


def validate_forecasts(forecasts, panel, selection, n_total):
    expected = pd.MultiIndex.from_frame(panel.loc[selection, KEY])
    if len(expected) != n_total:
        raise ValueError(f"Expected {n_total} comparison pairs")
    for model in METHODS:
        actual = pd.MultiIndex.from_frame(forecasts.loc[forecasts["model"].eq(model), KEY])
        if not actual.equals(expected):
            raise ValueError(f"Different comparison keys for {model}")


def run(jobs, output):
    daily, features, facts, scope, input_hashes = load_release()
    panel = feature_panel(daily, features, scope)
    check_inputs(daily, features, facts, scope, panel)
    base, extra, columns = design_matrix(panel)
    labels = panel["sold_qty"].to_numpy()
    dates = pd.DatetimeIndex(panel["target_date"])
    validation = panel["target_date"].between(VALIDATION_START, VALIDATION_END)
    validation_rows = np.flatnonzero(validation)
    validation_count = dates.searchsorted(VALIDATION_CUTOFF, side="right")
    if validation_count != 4280:
        raise ValueError("Unexpected development training window")
    initial = fit_predict(base, extra, labels, validation_count, validation_rows)
    validation_results = forecast_records(panel, validation_rows, initial, "validation")
    validate_forecasts(validation_results, panel, validation, 2420)
    validation_scores = metric_records(validation_results).query("group == 'all'").set_index("model")["mae"]
    reference = min(REFERENCES, key=validation_scores.__getitem__)
    candidate = min(CANDIDATES, key=validation_scores.__getitem__)
    procurement = min((reference, candidate), key=validation_scores.__getitem__)
    print(f"Locked on 2024 validation: reference={reference}, candidate={candidate}, "
          f"procurement={procurement}.", flush=True)

    def forecast_day(target):
        cutoff = target - TWO_DAYS
        n_train = dates.searchsorted(cutoff, side="right")
        first = dates.searchsorted(target, side="left")
        last = dates.searchsorted(target, side="right")
        if dates[n_train - 1] != cutoff or last - first != len(scope):
            raise ValueError(f"Invalid daily training or target for {target}")
        rows = np.arange(first, last)
        forecasts = fit_predict(base, extra, labels, n_train, rows)
        audit = dict(target_date=target.date().isoformat(), as_of_date=cutoff.date().isoformat(),
                     last_train_label=dates[n_train - 1].date().isoformat(),
                     n_train=int(n_train), train_2025_labels=int(n_train - dates.searchsorted(TEST_START)),
                     n_test=len(rows))
        audit["train_2025_labels"] = max(0, audit["train_2025_labels"])
        return forecast_records(panel, rows, forecasts, "test_daily_refit"), audit

    test_days = pd.date_range(TEST_START, TEST_END)
    test, history = [], []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for i, (forecast, audit) in enumerate(pool.map(forecast_day, test_days), start=1):
            test.append(forecast)
            history.append(audit)
            if i % 30 == 0 or i == len(test_days):
                print(f"Daily refits evaluated: {i}/{len(test_days)}.", flush=True)
    test_results = pd.concat(test, ignore_index=True)
    validate_forecasts(test_results, panel, panel["target_date"].between(TEST_START, TEST_END), 7300)
    forecasts = pd.concat([validation_results, test_results], ignore_index=True)
    metrics = metric_records(forecasts)
    test_mae = metrics.query("split == 'test_daily_refit' and group == 'all'").set_index("model")["mae"]
    manifest = {
        "train_schedule": "refit from scratch at each D on expanding window from 2024-01-30 through D",
        "validation_label_cutoff": VALIDATION_CUTOFF.date().isoformat(),
        "validation_dates": [VALIDATION_START, VALIDATION_END], "test_dates": [TEST_START, TEST_END],
        "calendar_sku_design": columns, "event_columns": EVENTS,
        "sku_ids": scope, "horizon_calendar_days": 2, "boosting": BOOSTING, "poisson_glm": GLM,
        "validation_selected_reference": reference, "validation_selected_candidate": candidate,
        "validation_selected_procurement_method": procurement,
        "H1_delta_mae_candidate_minus_reference": float(test_mae[candidate] - test_mae[reference]),
        "H2_delta_mae_events_minus_no_events": float(test_mae["boosting_events"] - test_mae["boosting"]),
        "input_hashes": input_hashes,
        "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "versions": {"python": platform.python_version(), "sklearn": sklearn.__version__,
                     "numpy": np.__version__, "pandas": pd.__version__, "scipy": scipy.__version__},
    }
    output.mkdir(parents=True, exist_ok=True)
    forecasts.to_csv(output / "predictions.csv", index=False)
    metrics.to_csv(output / "metrics.csv", index=False)
    pd.DataFrame(history).to_csv(output / "training_windows.csv", index=False)
    (output / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    run(args.jobs, args.output)
