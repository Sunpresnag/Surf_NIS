"""Fit D+2 calendar boosting to an upload and optionally calculate a FIFO order."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "outputs" / module) for module in (
    "surf_seasons_d2_models", "surf_seasons_d2_procurement",
)]

from recommend_order import DAY, ProjectedLot, recommend
from run_forecast import BOOSTING, EVENTS, HISTORY, LAGS, design_matrix

import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


METHOD = "boosting_calendar"
MODEL = "HistGradientBoostingRegressor"
MAX_BODY = 2 * 1024 * 1024
MAX_ROWS = 15_000
MAX_PRODUCTS = 100
MAX_SKU_LENGTH = 80
MAX_STOCK_LOTS = 100
MAX_QUANTITY = 9_007_199_254_740_991
MIN_TRAINING = 2 * BOOSTING["min_samples_leaf"]
HISTORY_DAYS = 28
LEAD = 2 * DAY
MOSCOW = ZoneInfo("Europe/Moscow")
ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ISO_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


class InputError(ValueError):
    """The request cannot be evaluated as an uploaded sales panel."""


@dataclass(frozen=True)
class Sale:
    quantity: int
    available_at: datetime


@dataclass(frozen=True)
class Inventory:
    shelf_life_days: int
    morning_share: float
    stock_lots: tuple[ProjectedLot, ...]
    incoming_d1_qty: int
    incoming_d2_qty: int


@lru_cache(maxsize=1024)
def close(day):
    return datetime.combine(day, time(23), tzinfo=MOSCOW).astimezone(timezone.utc)


def parse_date(value):
    if not isinstance(value, str) or not ISO_DAY.fullmatch(value):
        raise InputError("Дата должна быть в формате YYYY-MM-DD.")
    try:
        day = date.fromisoformat(value)
        if not 2 <= day.year <= 9998:
            raise ValueError
    except ValueError:
        raise InputError("Некорректная календарная дата.") from None
    return day


def parse_availability(value, day):
    if not isinstance(value, str) or not ISO_TIMESTAMP.fullmatch(value):
        raise InputError("Укажите available_at в формате ISO 8601 с часовым поясом.")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise InputError("Некорректное время available_at.") from None
    if instant < close(day):
        raise InputError("Время available_at не может предшествовать закрытию дня продаж в 23:00 МСК.")
    return instant


def parse_sku(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_SKU_LENGTH
            or value != value.strip() or not value.isprintable()):
        raise InputError(f"Укажите артикул длиной от 1 до {MAX_SKU_LENGTH} символов без внешних пробелов.")
    return value


def parse_quantity(value, field):
    if type(value) not in (int, float) or not 0 <= value <= MAX_QUANTITY or int(value) != value:
        raise InputError(f"Поле {field} должно содержать целое неотрицательное количество.")
    return int(value)


def parse_upload(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        raise InputError("Передайте дату отсечения cutoff и массив строк rows.")
    cutoff = parse_date(payload.get("cutoff"))
    rows = payload["rows"]
    if len(rows) > MAX_ROWS:
        raise InputError(f"Загрузите не более {MAX_ROWS:,} строк.".replace(",", " "))
    cutoff_at = close(cutoff)
    known = defaultdict(dict)
    for row in rows:
        if not isinstance(row, dict):
            raise InputError("Каждая строка должна содержать date, sku, quantity и available_at.")
        day = parse_date(row.get("date"))
        sku = parse_sku(row.get("sku"))
        quantity = parse_quantity(row.get("quantity"), "quantity")
        available_at = parse_availability(row.get("available_at"), day)
        if day > cutoff or available_at > cutoff_at:
            continue
        if day in known[sku]:
            raise InputError("В данных есть несколько строк с одним артикулом и датой продаж.")
        known[sku][day] = Sale(quantity, available_at)
    if len(known) > MAX_PRODUCTS:
        raise InputError(f"В расчёте может быть не более {MAX_PRODUCTS} артикулов.")
    return cutoff, known


def parse_inventory(rows, cutoff, known):
    if not isinstance(rows, list) or len(rows) > MAX_PRODUCTS:
        raise InputError(f"Передайте inventory как массив снимков максимум для {MAX_PRODUCTS} артикулов.")
    inventory = {}
    for row in rows:
        if not isinstance(row, dict):
            raise InputError("Каждый снимок inventory должен быть объектом с данными одного артикула.")
        sku = parse_sku(row.get("sku"))
        if sku not in known:
            raise InputError("В inventory есть артикул, по которому к дате отсечения нет доступных продаж.")
        if sku in inventory:
            raise InputError("В inventory есть несколько снимков одного артикула.")
        life = row.get("shelf_life_days")
        if type(life) is not int or life not in (1, 2):
            raise InputError("В shelf_life_days укажите срок годности 1 или 2 дня.")
        share = row.get("morning_share")
        if type(share) not in (int, float) or not 0 <= share <= 1:
            raise InputError("В morning_share укажите долю утренних продаж от 0 до 1.")
        batches = row.get("stock_lots")
        if not isinstance(batches, list) or len(batches) > MAX_STOCK_LOTS:
            raise InputError(f"В stock_lots передайте до {MAX_STOCK_LOTS} партий или пустой массив при нулевом запасе.")
        lots = []
        for batch in batches:
            if not isinstance(batch, dict):
                raise InputError("В каждой партии stock_lots укажите quantity и expires_on.")
            expiry = parse_date(batch.get("expires_on"))
            if expiry <= cutoff:
                raise InputError("Дата годности expires_on должна быть позже даты закрытия.")
            lots.append(ProjectedLot(parse_quantity(batch.get("quantity"), "stock_lots.quantity"), expiry))
        tomorrow = parse_quantity(row.get("incoming_d1_qty"), "incoming_d1_qty")
        target = parse_quantity(row.get("incoming_d2_qty"), "incoming_d2_qty")
        if sum(lot.remaining for lot in lots) + tomorrow + target > MAX_QUANTITY:
            raise InputError("Суммарное количество товара в запасе и поставках слишком велико.")
        inventory[sku] = Inventory(life, float(share), tuple(sorted(lots, key=lambda lot: lot.expires_on)), tomorrow, target)
    return inventory


def order_result(quantity=None, status="missing_inventory", after=None, following=None, before=None):
    return {"quantity": quantity, "status": status, "need_after_receipt": after,
            "need_next_morning": following, "shortage_before_delivery": before}


def recommend_order(cutoff, sales, forecast_quantity, inventory):
    if inventory is None:
        return order_result()
    if forecast_quantity is None:
        return order_result(status="insufficient_forecast")
    # Each side day uses the closed sale for that same weekday in the preceding week.
    d1, d3 = sales.get(cutoff - 6 * DAY), sales.get(cutoff - 4 * DAY)
    if d1 is None or d3 is None:
        return order_result(status="insufficient_sales_history")
    share = inventory.morning_share
    expected = (share * d1.quantity, (1 - share) * d1.quantity,
                share * forecast_quantity, (1 - share) * forecast_quantity, share * d3.quantity)
    deliveries = {cutoff + DAY: inventory.incoming_d1_qty, cutoff + LEAD: inventory.incoming_d2_qty}
    result = recommend(cutoff, inventory.shelf_life_days, inventory.stock_lots, deliveries, expected)
    if result.quantity is not None and result.quantity > MAX_QUANTITY:
        raise InputError("Расчётное количество заказа слишком велико.")
    return order_result(result.quantity, result.status, result.unmet_target_afternoon,
                        result.unmet_following_morning, result.unmet_target_morning)


def features(sku, sales, as_of, target):
    as_of_at = close(as_of)
    history = []
    for offset in range(HISTORY_DAYS):
        record = sales.get(as_of - timedelta(days=offset))
        if record is None or record.available_at > as_of_at:
            return None
        history.append(record.quantity)
    weekday = target.weekday()
    sales_features = [history[lag] for lag in LAGS] + [sum(history[:7]) / 7, sum(history) / HISTORY_DAYS]
    return {
        "target_date": target,
        "sku_id": sku,
        "target_weekday": weekday,
        "target_month": target.month,
        "target_is_day_off": int(weekday >= 5),
        "target_is_holiday": 0,
        **dict(zip(HISTORY, sales_features, strict=True)),
        **dict.fromkeys(EVENTS, 0),
    }


def forecast(payload):
    cutoff, known = parse_upload(payload)
    inventory = parse_inventory(payload["inventory"], cutoff, known) if "inventory" in payload else None
    target = cutoff + LEAD
    training = []
    candidates = []
    predictions = {}
    for sku in sorted(known):
        sales = known[sku]
        for day in sorted(sales):
            row = features(sku, sales, day - LEAD, day)
            if row is not None:
                training.append({**row, "quantity": sales[day].quantity})
        row = features(sku, sales, cutoff, target)
        predictions[sku] = {"sku": sku, "forecast": None,
                            "status": "insufficient_history" if row is None else "insufficient_training"}
        if row is not None:
            candidates.append(row)

    if candidates and len(training) >= MIN_TRAINING:
        training.sort(key=lambda row: (row["target_date"], row["sku_id"]))
        n_train = len(training)
        matrix, _, columns = design_matrix(pd.DataFrame([*training, *candidates]))
        # The shared encoder expects the research holiday field. No such input is supplied here.
        matrix = matrix[:, [name != "target_is_holiday" for name in columns]]
        labels = [row["quantity"] for row in training]
        with threadpool_limits(limits=1):
            model = HistGradientBoostingRegressor(**BOOSTING).fit(matrix[:n_train], labels)
            forecasts = model.predict(matrix[n_train:])
        for row, value in zip(candidates, forecasts, strict=True):
            if not isfinite(value):
                raise RuntimeError("Non-finite model output")
            predictions[row["sku_id"]].update(forecast=max(0.0, float(value)), status="ok")

    if inventory is not None:
        for sku, prediction in predictions.items():
            prediction["order"] = recommend_order(cutoff, known[sku], prediction["forecast"], inventory.get(sku))
    return {"method": METHOD, "model": MODEL, "cutoff": cutoff.isoformat(), "target": target.isoformat(),
            "training_rows": len(training), "predictions": list(predictions.values())}


def main():
    if sys.argv[1:] == ["--check"]:
        return 0
    try:
        payload = sys.stdin.buffer.read(MAX_BODY + 1)
        if len(payload) > MAX_BODY:
            raise InputError("Размер запроса не должен превышать 2 МиБ.")
        result = forecast(json.loads(payload.decode("utf-8")))
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        result = {"error": "Передайте корректный JSON в кодировке UTF-8."}
    except InputError as error:
        result = {"error": str(error)}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
