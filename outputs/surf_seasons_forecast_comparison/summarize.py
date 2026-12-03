"""Score aligned forecasts, select on 2024 and compare errors by day blocks."""

import hashlib
import json
import platform

from seasonal import HERE, SEASONAL_ORDER, TARGETS
from multifactor import VARIANTS
import numpy as np
import pandas as pd
import scipy
import sklearn
import statsmodels

from run_forecast import KEY, load_release


BASELINES = ("seasonal_naive", "last_closed_sales")
CLASSICAL = ("weekday_median", "sarima")
WEIGHTS = (0.25, 0.5, 0.75)
BLOCK = 7
RESAMPLES = 3000


def score(frame, model, scale):
    error = frame[model] - frame["sold_qty"]
    sales = frame["sold_qty"].sum()
    scaled = error.abs().div(frame["sku_id"].map(scale).replace(0, np.nan))
    coverage = frame.loc[scaled.notna(), "sku_id"].nunique()
    return {"n": len(frame), "n_dates": frame["target_date"].nunique(),
            "n_zero": int(frame["sold_qty"].eq(0).sum()), "sold_sum": int(sales),
            "mae": error.abs().mean(), "rmse": (error.pow(2).mean()) ** 0.5, "bias": error.mean(),
            "wape": error.abs().sum() / sales if sales else None,
            "seasonal_mase": scaled.groupby(frame["sku_id"]).mean().dropna().mean() if coverage else None,
            "n_sku_mase": coverage}


def training_scale(daily, scope, cutoff):
    data = daily.loc[daily["sku_id"].isin(scope) & daily["date"].le(cutoff)].sort_values(["sku_id", "date"])
    return data.groupby("sku_id")["sold_qty"].apply(lambda obs: obs.diff(7).abs().mean())


def selection(frame):
    valid = frame.loc[frame["split"].eq("validation")]
    operational = VARIANTS[:-1]
    model_mae = lambda model: (valid[model] - valid["sold_qty"]).abs().mean()
    advanced = min(operational, key=model_mae)
    errors = [{"boost_weight": w,
               "mae": float((w * valid[advanced] + (1 - w) * valid["sarima"] - valid["sold_qty"]).abs().mean())}
              for w in WEIGHTS]
    weight = min(errors, key=lambda row: row["mae"])["boost_weight"]
    frame["hybrid"] = weight * frame[advanced] + (1 - weight) * frame["sarima"]
    hybrid_mae = next(row["mae"] for row in errors if row["boost_weight"] == weight)
    validation_winner = min((*BASELINES, *CLASSICAL, *operational, "hybrid"),
                            key=lambda name: hybrid_mae if name == "hybrid" else model_mae(name))
    return advanced, weight, errors, validation_winner


def paired_blocks(frame, model_pairs):
    rng = np.random.default_rng(20261115)
    y = frame["sold_qty"]
    n_days = frame["target_date"].nunique()
    starts = rng.integers(0, n_days, size=(RESAMPLES, (n_days + BLOCK - 1) // BLOCK))
    sample = ((starts[..., None] + np.arange(BLOCK)) % n_days).reshape(RESAMPLES, -1)[:, :n_days]
    comparisons = []
    for left, right in model_pairs:
        difference = (frame[left] - y).abs() - (frame[right] - y).abs()
        daily = difference.groupby(frame["target_date"]).mean().to_numpy()
        lo, hi = np.quantile(daily[sample].mean(axis=1), [0.025, 0.975])
        comparisons.append({"model": left, "reference": right, "delta_mae": float(daily.mean()),
                            "lower_paired_95": float(lo), "upper_paired_95": float(hi),
                            "block_days": BLOCK, "resamples": RESAMPLES})
    return comparisons


def main():
    daily, _, _, scope, _ = load_release()
    seasonal = pd.read_csv(HERE / "seasonal_predictions.csv", parse_dates=["target_date", "as_of_date"])
    multi = pd.read_csv(HERE / "multifactor_predictions.csv", parse_dates=["target_date", "last_train_label"])
    common = multi.merge(seasonal, on=KEY, validate="one_to_one").sort_values(KEY, ignore_index=True)
    exact = pd.MultiIndex.from_product([TARGETS, scope], names=KEY)
    assert pd.MultiIndex.from_frame(common[KEY]).equals(exact)
    assert common["last_train_label"].eq(common["as_of_date"]).all()
    assert (common["target_date"] - common["as_of_date"]).dt.days.eq(2).all()
    assert common["as_of_at"].eq(common["as_of_date"].dt.strftime("%Y-%m-%dT23:00:00+03:00")).all()
    begin = pd.Timestamp("2024-01-01")
    assert common["n_train"].eq((common["as_of_date"] - begin).dt.days.add(1)).all()
    assert common["n_train_boost"].eq((common["as_of_date"] - pd.Timestamp("2024-01-30")).dt.days.add(1).mul(20)).all()
    advanced, weight, weights, preferred = selection(common)
    methods = (*BASELINES, *CLASSICAL, *VARIANTS, "hybrid")
    scores = []
    for name, part in common.groupby("split"):
        scale = training_scale(daily, scope, "2024-12-30" if name == "test" else "2024-08-30")
        subsets = [("all", part), ("announced_event", part.loc[part["event_day"]])]
        subsets += [(f"category:{category}", rows) for category, rows in part.groupby("category")]
        subsets += [(f"month:{month}", rows) for month, rows in part.groupby(part["target_date"].dt.month)]
        for group, rows in subsets:
            comparison = score(rows, "seasonal_naive", scale)["mae"]
            for model in methods:
                item = score(rows, model, scale)
                item["mae_improvement_vs_weekly"] = 1 - item["mae"] / comparison if comparison else None
                scores.append(dict(split=name, model=model, group=group, **item))
    test = common.loc[common["split"].eq("test")]
    pairs = [("weekday_median", "seasonal_naive"), ("sarima", "seasonal_naive"),
             (advanced, "seasonal_naive"), (advanced, "sarima"), (advanced, "weekday_median"),
             ("boost_events", "boost_history_calendar"), ("boost_weather", "boost_events"),
             ("diagnostic_realized_weather", "boost_events"), ("hybrid", advanced)]
    comparisons = paired_blocks(test, pairs)
    archive = json.loads((HERE / "multifactor_manifest.json").read_text())
    proof = {
        "run": "second forecasting iteration; 2025 previously evaluated in v1",
        "models": list(methods), "classical_seasonal_order": list(SEASONAL_ORDER),
        "selected_2024_advanced": advanced, "selected_2024_overall": preferred,
        "ensemble_boost_weight": weight, "ensemble_weight_scores_2024": weights,
        "fit_status_counts": {str(k): int(v) for k, v in common["fit_status"].value_counts().items()},
        "weather_source": archive["weather_source"],
        "checked_same_keys": True, "checked_training_cutoffs": True,
        "weather_future_perturbation_passed": archive["future_perturbation_passed"],
        "n_test": len(test), "n_test_zero_sales": int(test["sold_qty"].eq(0).sum()),
        "n_test_event_days": test.loc[test["event_day"], "target_date"].nunique(),
        "versions": {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
                     "scipy": scipy.__version__, "sklearn": sklearn.__version__, "statsmodels": statsmodels.__version__},
        "code_sha256": {f: hashlib.sha256((HERE / f).read_bytes()).hexdigest()
                         for f in ("seasonal.py", "multifactor.py", "summarize.py")},
    }
    (HERE / "verification.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n")
    result = pd.DataFrame(scores)
    result.to_csv(HERE / "metrics.csv", index=False)
    pd.DataFrame(comparisons).to_csv(HERE / "paired_differences.csv", index=False)
    common.to_csv(HERE / "predictions.csv", index=False)
    print(result.loc[result["group"].eq("all")][["split", "model", "mae", "seasonal_mase", "wape", "bias"]]
          .to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
