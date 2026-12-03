"""Point-in-time forecasts, procurement and decisions for the manager's app."""

import csv
import hashlib
import io
import json
from collections import defaultdict
from datetime import date, datetime
from functools import lru_cache
from math import isfinite
from pathlib import Path
import sys

from storage import (DAY, DEFAULT_DB, HERE, RECEIPT, ROOT, ZONE, DataError, at, catalogue,
                     describe, evaluation_actuals, fingerprint, history, latest_decisions, record_decision,
                     record_run, recorded_errors, snapshot)

PROCUREMENT = HERE.parent / "surf_seasons_d2_procurement"
sys.path.append(str(PROCUREMENT))
from recommend_order import ProjectedLot, close, consume, recommend

COMPARISON = HERE.parent / "surf_seasons_forecast_comparison"
FIRST = HERE.parent / "surf_seasons_d2_models"
CONTROL_DAY = date(2024, 12, 30)
LATE_SKU = "SURF_028"
LATE_ADMISSION = date(2025, 7, 4)
EVAL_MODE = "simulated_d2_order"
METHODS = {
    "weekday_median": "Медиана по дню недели",
    "sarima": "Недельная SARIMA",
    "boost_weather": "Бустинг с событиями и погодным прокси",
    "boosting_events": "Бустинг с событиями · контрольная версия",
}
STATUS = {
    "recommended": "Количество рассчитано",
    "zero_order": "Заказ не требуется",
    "not_admitted": "SKU ещё не допущен к заказу",
    "outside_scope": "SKU вне контура модели",
    "missing_stock_snapshot": "Нет снимка пригодного остатка",
    "missing_delivery_schedule": "Нет подтверждённого графика приёмок",
    "missing_forecast": "Прогноз недоступен",
}
CSV_FIELDS = ("sku_id", "product_name", "quantity", "receipt_at", "as_of_at", "target_date",
              "recommended_order_qty", "manager_reason", "run_id", "decision_id")


def _artifact(path):
    return {"path": str(path.relative_to(ROOT)), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@lru_cache(maxsize=6)
def _archive(predictions_path, file_hash, long_format):
    data = predictions_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != file_hash:
        raise DataError("Файл прогнозов изменился при чтении.")
    source = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    predictions = {}
    for row in source:
        models = {row["model"]: row["forecast_sales_qty"]} if long_format else {
            method: row[method] for method in METHODS if method != "boosting_events"}
        for method, value in models.items():
            if method in METHODS and value:
                key = (row["as_of_at"], row["target_date"], row["sku_id"], method)
                if key in predictions:
                    raise DataError(f"Повтор ключа прогноза {key}.")
                qty = float(value)
                cutoff = date.fromisoformat(row["as_of_at"][:10])
                if row["as_of_at"] != at(cutoff) or row["target_date"] != (cutoff + 2 * DAY).isoformat() or not isfinite(qty) or qty < 0:
                    raise DataError(f"Дата или количество прогноза не соответствуют D+2: {key}.")
                if not long_format and row["last_train_label"] != cutoff.isoformat():
                    raise DataError(f"Последняя обучающая метка не совпадает с отсечением: {key}.")
                predictions[key] = qty
    return predictions


def _sales_share(history_rows, scope, cutoff):
    totals = defaultdict(lambda: [0, 0])
    latest = min(cutoff, CONTROL_DAY).isoformat()
    for row in history_rows:
        if row["date"] <= latest and row["sku_id"] in scope:
            group = totals[row["category"]]
            group[0] += row["sold_before_arrival_qty"]
            group[1] += row["sold_qty"]
    total_sales = sum(n for _, n in totals.values())
    return ({group: before / sold for group, (before, sold) in totals.items() if sold},
            sum(n for n, _ in totals.values()) / total_sales if total_sales else None, latest)


def _new_lot_waste(d, life, stock, pending, projected, qty, share):
    """Predict waste of the proposed delivery under the same deterministic FIFO scenario."""
    tomorrow, target, following = d + DAY, d + 2 * DAY, d + 3 * DAY
    arrival_lot = ProjectedLot(qty, target + (life - 1) * DAY)
    lots = [ProjectedLot(lot.remaining, lot.expires_on) for lot in stock]
    for current in (tomorrow, target, following):
        sales = projected[current]
        consume(lots, sales * share)
        if pending.get(current):
            lots.append(ProjectedLot(pending[current], current + (life - 1) * DAY))
        if current == target:
            lots.append(arrival_lot)
        consume(lots, sales * (1 - share))
        if current == arrival_lot.expires_on:
            return arrival_lot.remaining
        lots = close(lots, current)


class Manager:
    """Read a fixed release, calculate D+2 and save only explicit decisions."""

    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)
        self.info = catalogue(path=self.path)
        self.release = self.info["release_id"]
        self.products = {item["sku_id"]: item for item in self.info["products"]}
        self.first_date = date.fromisoformat(self.info["first_date"])
        self.last_date = date.fromisoformat(self.info["last_date"])
        self.last_cutoff = self.last_date - 2 * DAY
        manifest = FIRST / "run_manifest.json"
        self.first_manifest = json.loads(manifest.read_text(encoding="utf-8"))
        self.scope = frozenset(self.first_manifest["sku_ids"])
        if not self.scope <= self.products.keys():
            raise DataError("В справочнике выпуска отсутствуют SKU из паспорта модели.")

    def _product(self, sku):
        if sku not in self.products:
            raise DataError(f"Неизвестный SKU {sku}.")
        return self.products[sku]

    def _models(self, method):
        if method not in METHODS:
            raise DataError("Неизвестный метод прогноза.")
        first = method == "boosting_events"
        folder = FIRST if first else COMPARISON
        manifest_path = folder / ("run_manifest.json" if first else "multifactor_manifest.json")
        preds_path = folder / "predictions.csv"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sources = {item["source"]: item["sha256"] for item in describe(self.path, release_id=self.release)["sources"]}
        paths = {"predictions": preds_path, "forecast_manifest": manifest_path,
                 "scope_manifest": FIRST / "run_manifest.json"}
        for key, item in paths.items():
            if not item.is_file():
                raise DataError(f"Отсутствует артефакт {key}.")
        artifacts = {name: _artifact(item) for name, item in paths.items()}
        if not all(sources.get(name) == sha for name, sha in manifest["input_hashes"].items()):
            return {}, artifacts, "Архив прогнозов относится к другому выпуску данных."
        predictions = _archive(preds_path, artifacts["predictions"]["sha256"], first)
        return predictions, artifacts, ""

    def historical(self, start, end, *, sku=None, category=None, simulation=False, method="weekday_median"):
        if sku is not None:
            self._product(sku)
        if end < start:
            raise DataError("Конец периода должен приходиться на начало или позже.")
        observations = history(end.isoformat(), path=self.path, release_id=self.release, start_date=start.isoformat(), sku_id=sku)
        observations = [row for row in observations if not category or row["category"] == category]
        if not observations:
            return [], [], ""
        predictions, _, mismatch = self._models(method)
        saved = recorded_errors(start.isoformat(), end.isoformat(), path=self.path, release_id=self.release)
        closed = {(row["date"], row["sku_id"]): row for row in observations}
        deviations = []
        for (cutoff, target, item, variant), value in predictions.items():
            fact = closed.get((target, item))
            if variant == method and fact is not None:
                deviations.append(dict(target_date=target, as_of_at=cutoff, sku_id=item, forecast_sales_qty=value,
                                       sold_qty=fact["sold_qty"], error=value - fact["sold_qty"],
                                       source=METHODS[method]))
        for row in saved:
            if (row["target_date"], row["sku_id"]) in closed:
                deviations.append(row | {"source": row["model_version"], "error": row["forecast_sales_qty"] - row["sold_qty"]})
        deviations.sort(key=lambda row: (row["target_date"], row["sku_id"], row["source"]))
        if simulation:
            for day in sorted({row["date"] for row in observations}):
                facts = evaluation_actuals(day, observed_through=end.isoformat(), path=self.path, release_id=self.release, sku_id=sku)
                for fact in facts:
                    row = closed.get((day, fact["sku_id"]))
                    if row is not None:
                        row.update({field: fact[field] for field in ("potential_demand_qty", "unmet_demand_qty")})
        return observations, deviations, mismatch

    def calculate(self, day, method, *, missing_sku=None):
        if missing_sku is not None:
            self._product(missing_sku)
        context = snapshot(day.isoformat(), path=self.path, release_id=self.release)
        target = date.fromisoformat(context["target_date"])
        forecasts, artifacts, mismatch = self._models(method)
        observations = history(day.isoformat(), path=self.path, release_id=self.release)
        sold = {(row["date"], row["sku_id"]): row["sold_qty"] for row in observations}
        shares, default, share_cutoff = _sales_share(observations, self.scope, day)
        policy = _artifact(PROCUREMENT / "recommend_order.py")
        artifacts.update({"procurement_rule": policy, "manager_adapter": _artifact(HERE / "manager.py")})
        results = {}
        for sku, product in self.products.items():
            available = sku in self.scope or sku == LATE_SKU and day >= LATE_ADMISSION
            lots = [row for row in context["stock"] if row["sku_id"] == sku]
            deliveries = [row for row in context["pending"] if row["sku_id"] == sku]
            projected = {d: sold.get(((d - 7 * DAY).isoformat(), sku)) for d in (day + DAY, target, day + 3 * DAY)}
            prediction = projected[target] if sku == LATE_SKU else forecasts.get((context["as_of_at"], target.isoformat(), sku, method))
            projected[target] = prediction
            share = shares.get(product["category"], default)
            results[sku] = self._recommend(day, product, projected, lots, deliveries, share, available, missing_sku, method)
        model = ("d2-first/" if method == "boosting_events" else "d2-comparison-v2/") + method
        parameters = {"mode": EVAL_MODE, "side_horizons": "same_weekday_last_week", "morning_share_through": share_cutoff,
                      "fallback_late_sku": "same_weekday_last_week", "late_admitted": LATE_ADMISSION.isoformat(),
                      "demo_missing_stock": missing_sku}
        version = "fifod2/" + policy["sha256"]
        run_id = "ias-" + fingerprint((self.release, context["as_of_at"], model, version, parameters, artifacts))[:24]
        return {"day": day, "as_of_at": context["as_of_at"], "target": target, "items": results, "model": model,
                "method": method, "policy": version, "parameters": parameters, "artifacts": artifacts,
                "run_id": run_id, "warning": mismatch}

    def _recommend(self, day, product, projected, lots, deliveries, share, available, missing_sku, method):
        sku = product["sku_id"]
        life = product["shelf_life_days"]
        tomorrow, target, following = day + DAY, day + 2 * DAY, day + 3 * DAY
        stock = None if sku == missing_sku else [ProjectedLot(row["usable_qty"], date.fromisoformat(row["expires_at"][:10]))
                                                  for row in lots]
        planned = defaultdict(int)
        for item in deliveries:
            d = date.fromisoformat(item["scheduled_receipt_at"][:10])
            if d in (tomorrow, target):
                planned[d] += item["ordered_qty"]
        forecast_source = "Продажи того же дня неделей ранее" if sku == LATE_SKU else METHODS[method]
        qty, waste = None, None
        if not available:
            status = "not_admitted" if sku == LATE_SKU else "outside_scope"
            projected = dict.fromkeys(projected)
            explanation = "Для этой даты позиция исключена из расчёта заказа."
        else:
            d1, d2, d3 = (projected[d] for d in (tomorrow, target, following))
            can_project = share is not None and all(value is not None for value in (d1, d2, d3))
            expected = (share * d1, (1 - share) * d1, share * d2, (1 - share) * d2, share * d3) if can_project else None
            decision = recommend(day, life, stock, dict(planned), expected)
            qty, status = decision.quantity, decision.status
            explanations = []
            if qty is not None:
                waste = _new_lot_waste(day, life, stock, planned, projected, qty, share)
                explanations = [
                    f"{decision.unmet_target_afternoon:.2f} шт. потребности после 11:00 на D+2",
                    f"{decision.unmet_following_morning:.2f} шт. до 11:00 на D+3" if life == 2 else "срок годности 1 день",
                ]
                if decision.unmet_target_morning > 1e-9:
                    explanations.append(f"{decision.unmet_target_morning:.2f} шт. ожидаемого дефицита до приёмки D+2")
            elif status == "missing_stock_snapshot":
                explanations.append("Количество рассчитывается после загрузки пригодных партий. Прогноз сохранён.")
            else:
                explanations.append("Для расчёта нужны прогноз на D+2 и недельные ориентиры для соседних дней.")
            explanation = " · ".join(explanations)
        return {"sku_id": sku, "product_name": product["product_name"], "category": product["category"],
                "forecast_sales_qty": projected[target], "projected_sales": projected, "forecast_source": forecast_source,
                "stock": lots if stock is not None else None, "incoming": deliveries,
                "known_receipt_d1_qty": planned[tomorrow], "closing_stock_qty": sum(row["usable_qty"] for row in lots) if stock is not None else None,
                "recommended_order_qty": qty, "receipt_if_ordered_at": at(target, RECEIPT), "conditional_waste_qty": waste,
                "status": status, "explanation": explanation}

    def save_run(self, plan):
        if plan["parameters"]["demo_missing_stock"] is not None:
            raise DataError("Учебный режим пропуска снимка не записывает заказ.")
        items = plan["items"]
        return record_run(self.release, plan["day"].isoformat(), plan["model"],
                          {sku: row["forecast_sales_qty"] for sku, row in items.items()},
                          path=self.path, policy_version=plan["policy"], recommendations=list(items.values()),
                          parameters=plan["parameters"], artifacts=plan["artifacts"], run_id=plan["run_id"])

    def decisions(self, run_id):
        return latest_decisions(run_id, path=self.path)

    def decide(self, plan, sku, quantity, reason):
        self._product(sku)
        item = plan["items"][sku]
        if item["recommended_order_qty"] is None:
            raise DataError("Для этой позиции сначала требуется расчёт рекомендации.")
        reason = reason.strip()
        if quantity != item["recommended_order_qty"] and not reason:
            raise DataError("Укажите причину изменения рекомендации.")
        run_id = self.save_run(plan)
        return record_decision(run_id, sku, quantity, path=self.path, decided_at=datetime.now(ZONE).isoformat(),
                               reason=reason or None, skip_if_latest_matches=True)

    def export(self, plan):
        items = plan["items"]
        decisions = self.decisions(plan["run_id"])
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for sku, row in sorted(decisions.items()):
            amount = row["manager_order_qty"]
            if amount == 0:
                continue
            item = items[sku]
            writer.writerow(dict(sku_id=sku, product_name=safe_cell(item["product_name"]), quantity=amount,
                                 receipt_at=item["receipt_if_ordered_at"], as_of_at=plan["as_of_at"],
                                 target_date=plan["target"].isoformat(), recommended_order_qty=item["recommended_order_qty"],
                                 manager_reason=safe_cell(row["reason"]), run_id=plan["run_id"], decision_id=row["decision_id"]))
        return stream.getvalue().encode("utf-8-sig")


def safe_cell(value):
    if value and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value
