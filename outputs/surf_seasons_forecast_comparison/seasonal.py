"""Univariate D+2 forecasts with a daily seasonal-MA refit per SKU."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import os
import sys
import warnings

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "surf_seasons_d2_models"))

import numpy as np
import pandas as pd
from statsmodels.stats.diagnostic import acorr_ljungbox
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.statespace.sarimax import SARIMAX
from statsmodels.tsa.stattools import acf

from run_forecast import load_release

VALIDATION_LAST = pd.Timestamp("2024-12-30")
TARGETS = pd.date_range("2024-09-01", "2025-12-31").difference(pd.DatetimeIndex(["2024-12-31"]))
SEASONAL_ORDER = (0, 1, 1, 7)


def fit_series(known, starting=None):
    differences = known[7:] - known[:-7]
    if np.all(differences == 0):
        return float(known[-6]), 0.0, "constant_seasonal_difference", None
    model = SARIMAX(known, order=(0, 0, 0), seasonal_order=SEASONAL_ORDER,
                    simple_differencing=True, concentrate_scale=True)
    result = model.fit(start_params=starting, disp=False, maxiter=40)
    status = "lbfgs"
    if not result.mle_retvals["converged"]:
        result = model.fit(method="powell", start_params=result.params, disp=False, maxiter=65)
        status = "powell"
    if not result.mle_retvals["converged"] or not np.isfinite(result.params).all():
        raise RuntimeError("Seasonal MA did not converge")
    forecast = result.forecast(2)
    # With simple_differencing statsmodels forecasts the difference scale.
    return max(0.0, float(known[-6] + forecast[1])), float(result.params[0]), status, result


def by_sku(sku, group):
    group = group.sort_values("date").set_index("date")
    d = pd.DatetimeIndex(pd.to_datetime(group.index))
    if not d.equals(pd.date_range(d.min(), d.max())):
        raise ValueError(f"Expected a regular daily grid for {sku}")
    sales = group["sold_qty"].to_numpy(float)
    rows, theta = [], None
    for target in TARGETS:
        cutoff = target - pd.Timedelta(days=2)
        n_train = d.searchsorted(cutoff, side="right")
        known = sales[:n_train]
        if d[n_train - 1] != cutoff or n_train < 52:
            raise ValueError(f"Insufficient history for {sku} on {cutoff}")
        estimate, theta, status, _ = fit_series(known, [theta] if theta is not None else None)
        same_weekday = known[-6::-7]
        rows.append({"sku_id": sku, "target_date": target, "as_of_date": cutoff,
                     "sarima": estimate, "weekday_median": float(np.median(same_weekday)),
                     "theta_7": theta, "fit_status": status, "n_train": int(n_train)})
    history_2024 = sales[d <= VALIDATION_LAST]
    _, fitted_theta, _, result = fit_series(history_2024)
    lagged = acf(history_2024, nlags=14, fft=True)
    residual_p = (float(acorr_ljungbox(result.resid[14:], lags=[14], model_df=1,
                                     return_df=True)["lb_pvalue"].iloc[0]) if result is not None else None)
    diagnose = {"sku_id": sku, "n_2024": len(history_2024), "mean_sales": history_2024.mean(),
                "zero_share": (history_2024 == 0).mean(), "acf_1": lagged[1], "acf_7": lagged[7],
                "acf_14": lagged[14], "theta_7_2024": fitted_theta,
                "ljung_box_lag14_p_2024": residual_p}
    return rows, diagnose


def main(jobs):
    daily, _, _, scope, _ = load_release()
    inputs = [(sku, daily.loc[daily["sku_id"].eq(sku)]) for sku in scope]
    warnings.filterwarnings("ignore", category=ConvergenceWarning)
    forecast_rows, diagnostics = [], []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for i, (rows, info) in enumerate(pool.map(lambda pair: by_sku(*pair), inputs), start=1):
            forecast_rows.extend(rows)
            diagnostics.append(info)
            if i % 5 == 0:
                print(f"SARIMA: {i}/{len(inputs)} SKU.", flush=True)
    forecasts = pd.DataFrame(forecast_rows).sort_values(["target_date", "sku_id"])
    assert len(forecasts) == len(TARGETS) * len(scope)
    assert forecasts["sarima"].ge(0).all()
    forecasts.to_csv(HERE / "seasonal_predictions.csv", index=False)
    pd.DataFrame(diagnostics).to_csv(HERE / "seasonal_diagnostics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    main(args.jobs)
