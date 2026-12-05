"""Evaluate the site's D+2 HGB on frozen, normalized external sales."""

import argparse
import csv
from dataclasses import dataclass
from datetime import timedelta
import hashlib
import json
from math import floor, sqrt
from pathlib import Path
from statistics import median
import sys

import numpy as np
import pandas as pd
import sklearn

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "web" / "planner" / "forecast_service"))
import engine

TEST_DAYS = 21
DAY = timedelta(days=1)
WORKING_START = 6
WORKING_END = 21
HGB = "site_hgb"
ENRICHED_HGB = "hgb_availability"
METHODS = (HGB, ENRICHED_HGB, "t_minus_7", "median4")
COMPLETE = "no_stockout_06_21"
OTHER = "other"
REQUIRED_HOURLY = {"store_id", "product_id", "date", "hour", "sales", "stockout"}


def series_key(store_id, product_id):
    return f"S{store_id}-P{product_id}"


def read_hourly(path):
    """Return complete daily targets, leaving quantities in source normalized units."""
    hourly = pd.read_csv(path, dtype={"store_id": "string", "product_id": "string"})
    missing_columns = REQUIRED_HOURLY - set(hourly.columns)
    if missing_columns:
        raise ValueError(f"Hourly CSV lacks fields: {sorted(missing_columns)}")
    if hourly.empty or hourly[list(REQUIRED_HOURLY)].isna().any().any():
        raise ValueError("An hourly row has missing required data, or the file is empty.")
    hourly["date"] = pd.to_datetime(hourly["date"], format="%Y-%m-%d", errors="raise").dt.date
    if not hourly["hour"].isin(range(24)).all() or not hourly["stockout"].isin((0, 1)).all():
        raise ValueError("Expected hours 0..23 and binary stockout flags.")
    if not np.isfinite(hourly["sales"]).all() or (hourly["sales"] < 0).any():
        raise ValueError("Expected finite, nonnegative normalized sales.")
    if "split" not in hourly:
        hourly["split"] = "unspecified"
    if hourly["split"].isna().any():
        raise ValueError("An hourly row has a missing source split label.")

    day_key = ["store_id", "product_id", "date"]
    if hourly.duplicated([*day_key, "hour"]).any():
        raise ValueError("Duplicate store–product–date–hour key in source CSV.")
    work_window = hourly["hour"].between(WORKING_START, WORKING_END)
    hourly["work_stockout"] = work_window & hourly["stockout"].eq(1)
    hourly["sold_before_11"] = hourly["sales"].where(hourly["hour"] < 11, 0)
    daily = hourly.groupby(day_key, as_index=False).agg(
        sold=("sales", "sum"), sold_before_11=("sold_before_11", "sum"), hours=("hour", "size"),
        work_stockout_hours=("work_stockout", "sum"), split=("split", "first"), splits=("split", "nunique"),
    )
    if (daily["splits"] != 1).any():
        raise ValueError("A store–product–date appears in multiple source splits.")
    incomplete_days = int(daily["hours"].ne(24).sum())
    daily = daily.loc[daily["hours"].eq(24)].drop(columns=["splits", "hours"]).copy()
    if daily.empty:
        raise ValueError("No complete 24-hour observations after validation.")
    daily["sku"] = [series_key(row.store_id, row.product_id) for row in daily.itertuples()]
    if daily["sku"].nunique() != daily[["store_id", "product_id"]].drop_duplicates().shape[0]:
        raise ValueError("The compound store–product key is ambiguous.")
    daily["work_stockout_share"] = daily["work_stockout_hours"] / (WORKING_END - WORKING_START + 1)
    daily["stockout_group"] = np.where(daily["work_stockout_hours"].eq(0), COMPLETE, OTHER)
    daily.attrs.update(source_hour_rows=len(hourly), incomplete_days_excluded=incomplete_days)
    return daily


def sales_history(daily):
    histories = {}
    for row in daily.itertuples():
        # The site's upload validator accepts integers; the same feature and estimation
        # logic runs here on the unrounded normalized observations instead.
        histories.setdefault(row.sku, {})[row.date] = engine.Sale(float(row.sold), engine.close(row.date))
    return histories


def availability_history(daily):
    histories = {}
    for row in daily.itertuples():
        histories.setdefault(row.sku, {})[row.date] = float(row.work_stockout_share)
    return histories


def model_features(sku, sales, cutoff, target, availability_by_sku):
    row = engine.features(sku, sales, cutoff, target)
    if row is not None and availability_by_sku is not None:
        history = availability_by_sku.get(sku, {})
        shares = [history.get(cutoff - offset * DAY) for offset in range(engine.HISTORY_DAYS)]
        if any(value is None for value in shares):
            raise ValueError(f"Missing historical availability flags for {sku} on {cutoff}.")
        row.update(engine.stockout_features(shares))
    return row


def site_matrix(rows, include_availability=False):
    frame = pd.DataFrame(rows)
    base, _, names = engine.design_matrix(frame)
    consumed = [name != "target_is_holiday" for name in names]
    matrix = base[:, consumed]
    columns = tuple(name for name, keep in zip(names, consumed, strict=True) if keep)
    if include_availability:
        matrix = np.column_stack([matrix, frame[list(engine.AVAILABILITY_FEATURES)].to_numpy(dtype=float)])
        columns += engine.AVAILABILITY_FEATURES
    return matrix, columns


@dataclass
class FrozenSiteHgb:
    model: object
    anchors: dict
    columns: tuple
    training_rows: int
    include_availability: bool = False

    def predict(self, sales_by_sku, cutoff, availability_by_sku=None):
        if self.include_availability != (availability_by_sku is not None):
            raise ValueError("Availability features must be passed consistently with training.")
        target = cutoff + engine.LEAD
        candidates = []
        for sku in self.anchors:
            features = model_features(sku, sales_by_sku.get(sku, {}), cutoff, target, availability_by_sku)
            if features is not None:
                candidates.append(features)
        if not candidates:
            return {}
        # Anchor rows carry only the already-known SKU vocabulary through the site's
        # drop-first encoder, including when a SKU lacks features on this target date.
        matrix, names = site_matrix([*self.anchors.values(), *candidates], self.include_availability)
        if names != self.columns:
            raise ValueError("The prediction encoder differs from the frozen fit encoder.")
        with engine.threadpool_limits(limits=1):
            values = self.model.predict(matrix[len(self.anchors):])
        if not np.isfinite(values).all():
            raise ValueError("Nonfinite model forecasts.")
        return {row["sku_id"]: max(0.0, float(value)) for row, value in zip(candidates, values, strict=True)}


def fit_site_hgb(sales_by_sku, train_cutoff, availability_by_sku=None):
    training = []
    anchors = {}
    training_availability = engine.close(train_cutoff)
    for sku, sales in sorted(sales_by_sku.items()):
        for target, label in sorted(sales.items()):
            if target > train_cutoff or label.available_at > training_availability:
                continue
            features = model_features(sku, sales, target - engine.LEAD, target, availability_by_sku)
            if features is not None:
                anchors.setdefault(sku, features)
                training.append((features, label.quantity))
    if len(training) < engine.MIN_TRAINING:
        raise ValueError(f"At least {engine.MIN_TRAINING} available training targets are needed.")
    training.sort(key=lambda pair: (pair[0]["target_date"], pair[0]["sku_id"]))
    rows, labels = zip(*training, strict=True)
    include_availability = availability_by_sku is not None
    matrix, names = site_matrix(rows, include_availability)
    with engine.threadpool_limits(limits=1):
        model = engine.HistGradientBoostingRegressor(**engine.BOOSTING).fit(matrix, labels)
    return FrozenSiteHgb(model, anchors, names, len(training), include_availability)


def weekday_baselines(sales, target, cutoff):
    values = []
    availability = engine.close(cutoff)
    for weeks in range(1, 5):
        record = sales.get(target - timedelta(days=7 * weeks))
        values.append(record.quantity if record and record.available_at <= availability else None)
    monthly_median = median(values) if all(value is not None for value in values) else None
    return values[0], monthly_median


def score(group, method, rows):
    actual = [row["actual"] for row in rows]
    predicted = [row[method] for row in rows]
    errors = [abs(a - p) for a, p in zip(actual, predicted, strict=True)]
    total_actual = sum(actual)
    return dict(group=group, method=method, n=len(rows), mae=(sum(errors) / len(rows) if errors else None),
                rmse=(sqrt(sum(error**2 for error in errors) / len(rows)) if errors else None),
                wape=(sum(errors) / total_actual if total_actual else None), actual_total=total_actual,
                forecast_total=sum(predicted))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), delimiter=";" if path.name.startswith("demo-") else ",")
        writer.writeheader()
        writer.writerows(rows)


def make_demo(daily, train_cutoff, target, training_skus, output):
    demo_skus = sorted(training_skus)[:2]
    if len(demo_skus) != 2:
        raise ValueError("The site demo needs two training SKUs for enough training targets.")
    closed = daily.loc[daily["sku"].isin(demo_skus) & daily["date"].le(train_cutoff)].sort_values(["date", "sku"])
    positive = closed.loc[closed["sold"].gt(0), "sold"]
    if positive.empty:
        raise ValueError("No positive historical sales for a demonstrative scale.")
    scale = 8 / float(positive.median())
    to_demo_qty = lambda quantity: floor(quantity * scale + 0.5)
    stocked_sku = demo_skus[0]
    stock_lots = [{"quantity": 2, "expires_on": (train_cutoff + DAY).isoformat()}]
    inventory = {"sku": stocked_sku, "shelf_life_days": 2, "morning_share": 0.25, "stock_lots": stock_lots,
                 "incoming_d1_qty": 4, "incoming_d2_qty": 4}
    input_rows = []
    for entry in closed.itertuples():
        row = dict(date=entry.date.isoformat(), sku=entry.sku, quantity=to_demo_qty(entry.sold),
                   available_at=engine.close(entry.date).astimezone(engine.MOSCOW).isoformat(),
                   stockout_hours=entry.work_stockout_hours,
                   projected_usable_qty="", min_qty="", max_qty="", shelf_life_days="", morning_share="", stock_lots="",
                   incoming_d1_qty="", incoming_d2_qty="", data_note="Условные штуки из нормированных продаж")
        if entry.date == train_cutoff and entry.sku == stocked_sku:
            row.update({name: value for name, value in inventory.items() if name != "sku"})
            row["stock_lots"] = json.dumps(stock_lots, ensure_ascii=False, separators=(",", ":"))
            row["data_note"] += ". Партии, поставки и срок годности заданы в учебном сценарии"
        input_rows.append(row)

    actual_targets = daily.loc[daily["sku"].isin(demo_skus) & daily["date"].eq(target)].sort_values("sku")
    if len(actual_targets) != len(demo_skus):
        raise ValueError("The chosen demo target lacks observations for its two SKUs.")
    demo_facts = [dict(date=row.date.isoformat(), sku=row.sku, sold_qty=to_demo_qty(row.sold), received_qty="",
                       wasted_qty="", opening_stock_qty="", closing_stock_qty="", unmet_demand_qty="",
                       data_note="Наблюдавшиеся нормированные продажи в условных штуках, складские факты отсутствуют")
                  for row in actual_targets.itertuples()]
    request = {"cutoff": train_cutoff.isoformat(), "inventory": [inventory], "rows": [
        {key: row[key] for key in ("date", "sku", "quantity", "available_at", "stockout_hours")} for row in input_rows
    ]}
    browser_calculation = engine.forecast(request)
    browser_availability = engine.forecast(dict(request, use_availability=True))
    for calculation, method in ((browser_calculation, engine.METHOD),
                                (browser_availability, engine.AVAILABILITY_METHOD)):
        if calculation["method"] != method or any(row["status"] != "ok" for row in calculation["predictions"]):
            raise ValueError(f"The demo cannot produce the advertised forecasts for {method}.")
        stock = next(row for row in calculation["predictions"] if row["sku"] == stocked_sku)
        if stock["order"]["quantity"] is None:
            raise ValueError(f"The demo scenario does not produce a FIFO recommendation for {method}.")

    write_csv(output / "demo-sales.csv", input_rows)
    write_csv(output / "demo-actuals.csv", demo_facts)
    return {"cutoff": train_cutoff.isoformat(), "target": target.isoformat(), "sku": demo_skus,
            "inventory_is_scenario": True, "inventory": inventory, "conditional_units_per_normalized_unit": scale,
            "scale_rule": "8 / медиана положительных продаж двух показанных SKU до даты D, затем округление половин вверх",
            "stockout_hours": "Сумма исходных флагов отсутствия с 06:00 по 21:59 в тот же день",
            "historical_actuals": demo_facts, "site_result": browser_calculation,
            "site_availability_result": browser_availability}


def evaluate(source, output):
    daily = read_hourly(source)
    histories = sales_history(daily)
    stockout_histories = availability_history(daily)
    end = max(daily["date"])
    start = end - (TEST_DAYS - 1) * DAY
    train_cutoff = start - engine.LEAD
    fitted = fit_site_hgb(histories, train_cutoff)
    fitted_enriched = fit_site_hgb(histories, train_cutoff, stockout_histories)
    if fitted.training_rows != fitted_enriched.training_rows or fitted.anchors.keys() != fitted_enriched.anchors.keys():
        raise ValueError("Base and enriched HGB must fit the same observations.")
    held_out = daily.loc[daily["date"].between(start, end)]
    common = []
    availability = dict.fromkeys(METHODS, 0)
    for target, observed in held_out.groupby("date", sort=True):
        cutoff = target - engine.LEAD
        hgb = fitted.predict(histories, cutoff)
        hgb_availability = fitted_enriched.predict(histories, cutoff, stockout_histories)
        if hgb.keys() != hgb_availability.keys():
            raise ValueError("Base and enriched HGB must predict the same targets.")
        for row in observed.itertuples():
            last_week, historical_median = weekday_baselines(histories[row.sku], target, cutoff)
            forecasts = {HGB: hgb.get(row.sku), ENRICHED_HGB: hgb_availability.get(row.sku),
                         "t_minus_7": last_week, "median4": historical_median}
            for method, value in forecasts.items():
                availability[method] += int(value is not None)
            if all(value is not None for value in forecasts.values()):
                common.append(dict(target_date=target.isoformat(), cutoff=cutoff.isoformat(), sku=row.sku,
                                   group=row.stockout_group, work_stockout_hours=row.work_stockout_hours,
                                   actual=row.sold, **forecasts))
    if not common:
        raise ValueError("No common evaluation targets for the four methods.")

    groups = {"all": common, COMPLETE: [r for r in common if r["group"] == COMPLETE],
              OTHER: [r for r in common if r["group"] == OTHER]}
    metrics = [score(group, method, targets) for group, targets in groups.items() for method in METHODS]
    weekly_metrics = []
    for offset in range(0, TEST_DAYS, 7):
        week_start = (start + offset * DAY).isoformat()
        week_end = (start + (offset + 6) * DAY).isoformat()
        week_rows = [row for row in common if week_start <= row["target_date"] <= week_end]
        weekly_metrics.append(dict(start=week_start, end=week_end,
                                   metrics=[score("all", method, week_rows) for method in METHODS]))
    original_eval = daily.loc[daily["split"].str.lower().isin(("eval", "evaluation", "test")), "date"]
    with source.open("rb") as handle:
        source_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    protocol = {
        "target": "Сумма наблюдаемых нормированных продаж за полные календарные сутки",
        "test_start": start.isoformat(), "test_end": end.isoformat(), "test_calendar_days": TEST_DAYS,
        "train_cutoff": train_cutoff.isoformat(), "horizon_days": engine.LEAD.days,
        "source_official_eval_start": min(original_eval).isoformat() if len(original_eval) else None,
        "source_official_eval_end": max(original_eval).isoformat() if len(original_eval) else None,
        "source_file_sha256": source_hash,
        "availability": "Решение принимается после завершения всех 24 часов исходной даты D. "
                        "Часовой пояс и фактические времена публикации неизвестны. Отметка закрытия движка задаёт порядок по датам. "
                        "Обучение заморожено в D первой тестовой цели. Лаги используют только закрытые к D даты.",
        "train_features": "Признаки сайта на D = T−2, без признака праздника. Прогнозные лаги берутся из уже закрытых дат.",
        "hgb_availability_features": "Доля часов отсутствия с 06:00 по 21:59 на D, среднее за 7 и 28 закрытых дней, включая D. "
                                     "В бенчмарке те же фиксированные обучающие строки и параметры, что у бустинга без учёта наличия.",
        "groups": {COMPLETE: "Ноль флагов отсутствия за все 16 исходных часов 06:00–21:59",
                   OTHER: "Хотя бы один флаг отсутствия за эти 16 часов"},
        "weekly_metrics": "Три последовательные полные недели внутри теста. Описательная разбивка на тех же общих строках.",
        "estimator": engine.MODEL, "hgb_parameters": engine.BOOSTING, "scikit_learn_version": sklearn.__version__,
        "website_features": "web/planner/forecast_service/engine.py:features",
        "website_encoder": "outputs/surf_seasons_d2_models/run_forecast.py:design_matrix",
        "interpretation": "Прокси внешней проверки наблюдаемых продаж на ограниченной выборке из другого источника. "
                          "Отсутствие флага за рассматриваемые часы не доказывает наблюдаемость полного спроса.",
    }
    coverage = dict(series=len(histories), stores=int(daily["store_id"].nunique()), series_ids=sorted(histories),
                    source_hour_rows=daily.attrs["source_hour_rows"], complete_days=len(daily),
                    incomplete_days_excluded=daily.attrs["incomplete_days_excluded"], training_rows=fitted.training_rows,
                    training_series=len(fitted.anchors), held_out_observed=len(held_out),
                    method_coverages=availability, common=len(common), groups={key: len(rows) for key, rows in groups.items()})
    output.mkdir(parents=True, exist_ok=True)
    demo = make_demo(daily, train_cutoff, start, fitted.anchors, output)
    write_csv(output / "forecast_metrics.csv", metrics)
    write_csv(output / "forecast_predictions.csv", common)
    result = dict(protocol=protocol, coverage=coverage, metrics=metrics, weekly_metrics=weekly_metrics, demo=demo)
    (output / "forecast_metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "source" / "hourly.csv.gz")
    parser.add_argument("--output", type=Path, default=HERE)
    args = parser.parse_args()
    result = evaluate(args.source, args.output)
    print(json.dumps({key: result[key] for key in ("protocol", "coverage", "metrics")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
