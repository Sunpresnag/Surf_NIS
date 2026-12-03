"""Reproduce the technical defense example from the canonical inputs."""

import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
OUT = HERE.parent
PROCUREMENT = OUT / "surf_seasons_d2_procurement"
IAS = OUT / "surf_seasons_ias"
ECON = OUT / "surf_seasons_d2_procurement_econ"
FORECAST = OUT / "surf_seasons_forecast_comparison"
EDA = OUT / "surf_seasons_d2_eda"
RELEASE = OUT / "surf_seasons_2024_2025_d2"
sys.path[:0] = [str(PROCUREMENT), str(IAS), str(FORECAST), str(ECON)]

from run_procurement import Batch, ForecastPolicy, Shipment, pristine_inputs
from run_forecast import EVENTS, HISTORY, available_events, design_matrix, feature_panel
from seasonal import fit_series
from import_data import DEFAULT_EVENTS, import_release
from manager import Manager
from policy import money_choice, read_costs
from storage import evaluation_actuals, snapshot, trace_run

SKU = "SURF_003"
DAY = date(2024, 12, 30)
TARGET = DAY + timedelta(days=2)


def rows_at(frame, field, day):
    result = frame.loc[frame["sku_id"].eq(SKU) & frame[field].eq(day.isoformat())]
    assert len(result) == 1
    return result.iloc[0]


def recorded(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_hashes(base, checksums):
    for name, expected in checksums.items():
        assert hashlib.sha256((base / name).read_bytes()).hexdigest() == expected, name


def quick_forecasts(daily, features, core, manifest):
    cutoff, target = DAY.isoformat(), TARGET.isoformat()
    archived = rows_at(pd.read_csv(FORECAST / "predictions.csv"), "target_date", TARGET)
    episodic = (daily.loc[daily["sku_id"].eq(SKU) & daily["date"].le(cutoff)]
                .set_index("date")["sold_qty"].sort_index())
    dates = [(TARGET - timedelta(days=7 * n)).isoformat() for n in range(1, 54)
             if (TARGET - timedelta(days=7 * n)) >= date.fromisoformat(episodic.index[0])]
    weekly = int(episodic[dates[0]])
    med = float(median(episodic.loc[dates]))
    assert weekly == archived["seasonal_naive"] and med == archived["weekday_median"]
    previous = pd.read_csv(FORECAST / "seasonal_predictions.csv")
    start = previous.loc[previous["sku_id"].eq(SKU) & previous["target_date"].lt(target)].iloc[-1]["theta_7"]
    sarima, theta, status, fit = fit_series(episodic.to_numpy(float), [start])
    assert abs(sarima - archived["sarima"]) < 1e-7 and status == archived["fit_status"]
    assert len(episodic) == archived["n_train"]

    limited = daily.loc[daily["date"].le(target)].copy()
    limited.loc[limited["date"].gt(cutoff), "sold_qty"] = np.nan
    panel = feature_panel(limited, features, core)
    mark = panel["target_date"].eq(pd.Timestamp(TARGET)) & panel["sku_id"].eq(SKU)
    row = panel.loc[mark].iloc[0]
    assert row["as_of_at"].startswith(cutoff) and pd.isna(row["sold_qty"])
    lagged = {f"sales_d_minus_{n}": int(episodic[(DAY - timedelta(days=n)).isoformat()]) for n in (0, 5, 7, 14, 27)}
    for interval in (7, 28):
        expected = sum(episodic[(DAY - timedelta(days=n)).isoformat()] for n in range(interval)) / interval
        lagged[f"sales_mean_{interval}"] = expected
    assert all(abs(row[field] - value) < 1e-10 for field, value in lagged.items())

    perturbed = daily.loc[daily["date"].le(target)].copy()
    perturbed.loc[perturbed["date"].gt(cutoff), "sold_qty"] += 1000
    altered = feature_panel(perturbed, features, core)
    known = [*HISTORY, *EVENTS, "target_weekday", "target_month", "target_is_day_off", "target_is_holiday"]
    pd.testing.assert_frame_equal(panel.loc[mark, known], altered.loc[mark, known])
    before = panel["target_date"].le(pd.Timestamp(DAY))
    pd.testing.assert_frame_equal(panel.loc[before], altered.loc[before], check_dtype=False)
    exact_order = json.loads((PROCUREMENT / "verification.json").read_text())["selected_method"]
    assert exact_order == "boosting_events"
    boost = float(ForecastPolicy(daily, features, core, manifest).forecast(DAY)[SKU])
    original = pd.read_csv(OUT / "surf_seasons_d2_models" / "predictions.csv").query("model == 'boosting_events'")
    v1 = float(rows_at(original, "target_date", TARGET)["forecast_sales_qty"])
    assert abs(v1 - boost) < 1e-7
    _, _, columns = design_matrix(panel)
    assert columns == manifest["calendar_sku_design"]
    diagnostics = pd.read_csv(FORECAST / "seasonal_diagnostics.csv").set_index("sku_id").loc[SKU]
    return {"features_recomputed": lagged, "forecast_rows": {"seasonal_naive": weekly, "weekday_median": med,
             "sarima_one_sku_refit": sarima, "boosting_events_v1_refit": boost,
             **{key: float(archived[key]) for key in ("boost_history_calendar", "boost_events", "boost_weather")}},
            "weekly_reference_date": dates[0], "weekday_observations": len(dates),
            "sarima": {"n_train": len(episodic), "theta": theta, "fit_status": status,
                       "residual_ljung_box_p2024_lag14": float(diagnostics["ljung_box_lag14_p_2024"]),
                       "fitted_forecast": float(fit.forecast(2)[1]), "training_ends": cutoff},
            "boost": {"n_train": int(before.sum()), "training_ends": cutoff, "loss": manifest["boosting"]["loss"],
                      "matches_registry": True},
            "perturbation_check": {"all_future_sales_shift_qty": 1000, "target_features_identical": True,
                                   "training_rows_identical": True}}


def econ_trace():
    proof = recorded(ECON / "verification.json")
    assert proof["passed"]
    check_hashes(ECON, proof["outputs_sha256"])
    published = recorded(ECON / "trace_example.json")
    assert published["sku_id"] == SKU and published["as_of_date"] == DAY.isoformat()
    freeze = recorded(ECON / "frozen_2024.json")
    errors = freeze["scenarios"][published["forecast_method"]][SKU]
    rates = read_costs(recorded(OUT / "surf_seasons_finance" / "rates_sku_constant.json"),
                       list(recorded(OUT / "surf_seasons_finance" / "rates_sku_constant.json")["rates"]))
    lots = [Batch(x["order_id"], SKU, datetime.fromisoformat(x["received_date"]), date.fromisoformat(x["expires_date"]),
                  x["quantity"], x["quantity"]) for x in published["lots"]]
    known = tuple(Shipment(SKU, date.fromisoformat(x["placed_on"]), x["quantity"]) if x else None
                  for x in published["known"])
    selected, options, _ = money_choice(DAY, SKU, published["life_days"], lots, known, published["calendar_qty"],
                                        published["radius"], published["forecast_d1_d2_d3"],
                                        published["morning_share"], errors, rates[SKU])
    assert selected["quantity"] == published["selected_qty"]
    assert [x["total_loss_kopecks_sum"] for x in options] == [x["total_loss_kopecks_sum"] for x in published["candidates"]]
    by_sku = pd.read_csv(ECON / "by_sku_2025.csv", dtype={"result_delta_rub": str})
    annual = by_sku.loc[by_sku["sku_id"].eq(SKU) & by_sku["policy"].isin(("baseline", published["policy"]))]
    return {"selected_policy": proof["decision_after_2025"], "diagnostic_run": published["policy"],
            "cost": asdict(rates[SKU]), "diagnostic_decision": selected, "options": options, "scenarios": len(errors),
            "realized_evaluation": published["realized_target_day_evaluation"],
            "annual_sku_policies": annual[["policy", "sold_qty", "unmet_demand_qty", "wasted_qty", "result_delta_rub"]].to_dict("records")}


def run():
    daily, features, core, _, manifest, _ = pristine_inputs()
    forecast_check = recorded(FORECAST / "verification.json")
    check_hashes(FORECAST, forecast_check["code_sha256"])
    eda = recorded(EDA / "metrics.json")
    check_hashes(RELEASE, eda["input_csv_hashes"])
    comparison = pd.read_csv(FORECAST / "metrics.csv")
    models = ["seasonal_naive", "weekday_median", "sarima", "boost_history_calendar", "boost_events", "boost_weather"]
    subset = comparison.loc[comparison["split"].eq("test") & comparison["group"].eq("all") & comparison["model"].isin(models)]
    assert set(subset["model"]) == set(models) and subset["n"].eq(7300).all()
    results = quick_forecasts(daily, features, core, manifest)
    source_features = rows_at(features, "as_of_date", DAY)
    with TemporaryDirectory(prefix="nis-trace-") as temp:
        db = Path(temp) / "trace.sqlite3"
        version = import_release(db)["release_id"]
        manager = Manager(db)
        plan = manager.calculate(DAY, "boosting_events")
        item = plan["items"][SKU]
        source = snapshot(DAY.isoformat(), path=db, sku_id=SKU)
        observations = source["features"][0]
        assert observations["known_receipt_d1_qty"] == source_features["known_receipt_d1_qty"]
        assert observations["closing_stock_as_of_qty"] == source_features["closing_stock_as_of_qty"]
        assert abs(item["forecast_sales_qty"] - results["forecast_rows"]["boosting_events_v1_refit"]) < 1e-7
        assert source["weather_forecast"] is None
        event_rows = pd.read_csv(DEFAULT_EVENTS)
        assert available_events(event_rows, DAY.isoformat(), TARGET.isoformat()) == tuple(int(observations[name]) for name in EVENTS)
        assert all(event["announced_date"] < DAY.isoformat() for event in source["events"])
        manager.decide(plan, SKU, 0, "Учебная корректировка")
        log = trace_run(plan["run_id"], path=db, sku_id=SKU)
        assert log["recommendations"][0]["recommended_order_qty"] == 1 and log["decisions"][0]["manager_order_qty"] == 0
        assert not manager.decisions(plan["run_id"])[SKU]["manager_order_qty"]
        realized = evaluation_actuals(TARGET.isoformat(), observed_through=TARGET.isoformat(), path=db, sku_id=SKU)[0]
        past_weather = rows_at_external(DAY - timedelta(days=7))
        assert past_weather["date"] < DAY.isoformat()
    actual = rows_at(daily, "date", DAY)
    return {"passed": True, "sku_id": SKU, "release_id": version, "as_of_at": observations["as_of_at"],
            "target": TARGET.isoformat(), "historical_day": {key: int(actual[key]) for key in
                                                    ("sold_qty", "received_qty", "wasted_qty", "closing_stock_qty")},
            "features_source": observations, "known_events": source["events"], "calendar": source["calendar"],
            "weather_proxy": past_weather, "archived_weather_available": False, **results,
            "test_metrics": subset[["model", "n", "mae", "wape", "seasonal_mase", "rmse", "bias"]].to_dict("records"),
            "ui": {"recommended": item["recommended_order_qty"], "manager_choice_in_test": 0,
                   "conditional_new_batch_waste": item["conditional_waste_qty"], "known_receipt_d1": item["known_receipt_d1_qty"],
                   "receipt_at": item["receipt_if_ordered_at"], "status": item["status"]},
            "base_realized_target": realized, "economic_comparison": econ_trace()}


def rows_at_external(day):
    past = pd.read_csv(RELEASE / "External_Factors.csv").set_index("date")
    fields = ["temp_open_mean", "precip_open_mm", "wind_open_mean_ms"]
    return {"date": day.isoformat()} | {key: float(past.loc[day.isoformat(), key]) for key in fields}


def plot(path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.dates import MonthLocator, DateFormatter

    daily = pd.read_csv(RELEASE / "daily.csv").groupby("date")["sold_qty"].sum()
    demand = pd.read_csv(RELEASE / "simulation_truth.csv").groupby("date")["potential_demand_qty"].sum()
    marks = pd.read_csv(EDA / "anomalies.csv")
    figure, axes = plt.subplots(2, 1, figsize=(11.5, 5.4), sharex=True, layout="constrained")
    for ax, (series, name) in zip(axes, ((daily, "Продажи"), (demand, "Потенциальный спрос в симуляции"))):
        ax.plot(pd.to_datetime(series.index), series, color="#286562", lw=0.75)
        flagged = marks[marks["series"].eq(series.name) & marks["direction"].isin(("high", "low"))]
        points = pd.to_datetime(flagged["date"])
        assert list(series.loc[flagged["date"]]) == list(flagged["value"])
        ax.scatter(points, flagged["value"], s=25, color="#b8582c", label=f"За порогами 1,5 × IQR · {len(flagged)}")
        ax.set_ylabel(f"{name}, шт.")
        ax.margins(x=0.015)
        ax.grid(color="#dce5e5", linewidth=0.7)
        ax.legend(loc="upper left", frameon=False)
        ax.spines[["top", "right"]].set_visible(False)
    axes[-1].xaxis.set_major_locator(MonthLocator(interval=3))
    axes[-1].xaxis.set_major_formatter(DateFormatter("%m.%Y"))
    axes[-1].set_xlabel("Дата")
    figure.suptitle("Дневные отклонения в синтетических данных Surf Coffee Seasons")
    figure.savefig(path, dpi=160)
    plt.close(figure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plot", type=Path)
    options = parser.parse_args()
    result = run()
    if options.plot:
        plot(options.plot)
    encoded = json.dumps(result, ensure_ascii=False, indent=2, default=float) + "\n"
    if options.output:
        options.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
