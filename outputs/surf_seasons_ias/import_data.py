"""Verify and atomically activate a Surf Coffee Seasons D+2 release."""

import argparse
import csv
import hashlib
import io
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from storage import (CLOSE, DAY, DEFAULT_DB, HERE, RECEIPT, DataError, at, database,
                     describe, dump, fingerprint, now, snapshot, timestamp, trace_run)

DEFAULT_RELEASE = HERE.parent / "surf_seasons_2024_2025_d2"
DEFAULT_EVENTS = HERE.parent / "surf_merged_2024_2025_v3" / "Event_Facts.csv"
DEFAULT_PRICES = HERE.parent / "surf_seasons_finance" / "rates_sku_constant.json"
DAILY = ("opening_stock_qty placed_qty received_qty sold_before_arrival_qty sold_after_arrival_qty "
         "sold_qty wasted_qty closing_stock_qty closing_in_transit_qty").split()
BATCH_OUT = "sold_day_0_qty sold_day_1_qty wasted_qty closing_stock_qty".split()
CALENDAR = "is_weekend is_public_holiday is_day_off is_working_saturday is_long_weekend is_school_holiday".split()
EVENT_FLAGS = "major_event_flag road_closure_flag metro_exit_restriction_flag included_in_model".split()
WEATHER = "temp_open_mean precip_open_mm wind_open_mean_ms".split()
FEATURE_FLAGS = "target_is_day_off target_is_holiday target_long_weekend target_announced_road_closure target_announced_metro_restriction".split()


def required(condition, context, problem):
    if not condition:
        raise DataError(f"{context}: {problem}.")


def integer(text):
    if text is None or not text.isascii() or not text.isdecimal():
        raise DataError("ожидалось целое неотрицательное число")
    return int(text)


def flag(text):
    if text not in ("0", "1"):
        raise DataError("ожидался признак 0 или 1")
    return int(text)


def iso_date(text):
    value = date.fromisoformat(text).isoformat()
    if value != text:
        raise DataError("ожидалась дата YYYY-MM-DD")
    return value


def real(text):
    value = float(text)
    if not math.isfinite(value):
        raise DataError("ожидалось конечное число")
    return value


def text_value(text):
    if not text or not text.strip():
        raise DataError("обязательное поле пусто")
    return text


def optional(convert):
    return lambda value: None if value == "" else convert(value)


def fields(convert, names):
    return dict.fromkeys(names.split() if isinstance(names, str) else names, convert)


SPECS = {
    "Product_Dictionary.csv": (("sku_id",), {
        **fields(text_value, "sku_id product_name category unit"), "shelf_life_days": integer}),
    "daily.csv": (("date", "sku_id"), {
        "date": iso_date, **fields(text_value, "sku_id product_name category"), **fields(integer, DAILY)}),
    "orders.csv": (("order_id",), {
        **fields(text_value, "order_id sku_id"), **fields(timestamp, "ordered_at scheduled_receipt_at"),
        "ordered_qty": integer, "outside_observation_window": flag}),
    "receipts.csv": (("receipt_id",), {
        **fields(text_value, "receipt_id order_id batch_id sku_id"), "received_at": timestamp, "received_qty": integer}),
    "batches.csv": (("batch_id",), {
        **fields(text_value, "batch_id order_id sku_id"), **fields(timestamp, "received_at expires_at"),
        **fields(integer, ["received_qty", *BATCH_OUT])}),
    "features_d2.csv": (("as_of_date", "sku_id"), {
        **fields(iso_date, "as_of_date target_date"), "as_of_at": timestamp, "sku_id": text_value,
        **fields(integer, "closing_stock_as_of_qty sold_as_of_qty known_receipt_d1_qty target_weekday target_month target_nearby_announced_events"),
        "sold_7_days_before_as_of_qty": optional(integer), **fields(flag, FEATURE_FLAGS),
        "target_tourism_season_prior": real}),
    "simulation_truth.csv": (("date", "sku_id"), {
        "date": iso_date, "sku_id": text_value,
        **fields(integer, "potential_demand_qty demand_before_arrival_qty demand_after_arrival_qty unmet_demand_qty")}),
    "External_Factors.csv": (("date",), {
        "date": iso_date, **fields(flag, CALENDAR[:-1]), "is_school_holiday": optional(flag),
        **fields(str, "school_holiday_status holiday_name")}),
    "Event_Facts.csv": (("event_id",), {
        **fields(text_value, "event_id event_name"), **fields(iso_date, "start_date end_date"),
        "announced_date": optional(iso_date), "distance_m": optional(integer), **fields(flag, EVENT_FLAGS),
        **fields(str, "source_id source_url")}),
    "weather_archive": (("target_date", "published_at"), {
        "target_date": iso_date, "published_at": timestamp, **fields(real, WEATHER)}),
}


class ReleaseInput:
    def __init__(self):
        self.sources = {}

    def read(self, source, path, expected=None):
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if expected is not None:
            required(sha == expected, path.name, "SHA-256 отличается от подтверждённого выпуска")
        self.sources[source] = [str(path.resolve()), sha, 1]
        return data.decode("utf-8-sig")

    def csv(self, name, path, expected=None):
        key, spec = SPECS[name]
        reader = csv.DictReader(io.StringIO(self.read(name, path, expected), newline=""), strict=True)
        names = reader.fieldnames or []
        required(len(set(names)) == len(names) and spec.keys() <= set(names), path.name,
                 f"неполные или повторяющиеся заголовки, отсутствуют {sorted(spec.keys() - set(names))}")
        result = {}
        for line, row in enumerate(reader, start=2):
            context = f"{path.name}, запись {line}"
            required(None not in row and None not in row.values(), context, "число столбцов отличается от заголовка")
            values = {}
            for field, convert in spec.items():
                try:
                    values[field] = convert(row[field])
                except (ValueError, TypeError, OverflowError) as exc:
                    raise DataError(f"{context}, {field}={row[field]!r}: {exc}") from exc
            ids = tuple(values[k] for k in key)
            ids = ids[0] if len(ids) == 1 else ids
            required(ids not in result, context, f"повтор ключа {ids}")
            values["source_row"] = line
            if name == "External_Factors.csv":
                values["raw"] = row
            result[ids] = values
        self.sources[name][2] = len(result)
        return result

    def json(self, name, path):
        return json.loads(self.read(name, path), parse_float=Decimal if name == "prices" else float)


def seen_skus(data, products):
    for name, records in data.items():
        if name == "Product_Dictionary.csv":
            continue
        for row in records.values():
            if "sku_id" in row:
                required(row["sku_id"] in products, f"{name}, запись {row['source_row']}",
                         f"SKU {row['sku_id']} отсутствует в справочнике")


def check_shipments(data, products, first, last):
    orders, batches, receipts = (data[f"{name}.csv"] for name in ("orders", "batches", "receipts"))
    placed, arrived = {}, {}
    by_order = {}
    for key, order in orders.items():
        order_day = date.fromisoformat(order["ordered_at"][:10])
        delivery = order_day + 2 * DAY
        daily_key = (order_day.isoformat(), order["sku_id"])
        required(first <= order_day <= last and order["ordered_at"] == at(order_day) and
                 order["scheduled_receipt_at"] == at(delivery, RECEIPT), f"Заказ {key}", "нарушено правило D+2")
        required(order["ordered_qty"] > 0 and daily_key not in placed and
                 order["outside_observation_window"] == (delivery > last), f"Заказ {key}", "ошибка количества, дня или границы периода")
        placed[daily_key] = order["ordered_qty"]

    for receipt in receipts.values():
        key, batch_id, receipt_id = (receipt[k] for k in ("order_id", "batch_id", "receipt_id"))
        order, batch = orders.get(key), batches.get(batch_id)
        required(order and batch and key not in by_order, f"Приёмка {receipt_id}", "нет однозначной связи с заказом и партией")
        sku, moment, qty = (receipt[k] for k in ("sku_id", "received_at", "received_qty"))
        day = date.fromisoformat(moment[:10])
        expiry = day + (products[sku]["shelf_life_days"] - 1) * DAY
        required(batch["order_id"] == key and sku == order["sku_id"] == batch["sku_id"] and
                 moment == order["scheduled_receipt_at"] == batch["received_at"] and
                 qty == order["ordered_qty"] == batch["received_qty"] and not order["outside_observation_window"],
                 f"Приёмка {receipt_id}", "SKU, время или количество не совпали с заказом и партией")
        required(batch["expires_at"] == at(expiry), f"Партия {batch_id}", "срок истекает вне правила годности")
        by_order[key] = batch_id
        arrived[day.isoformat(), sku] = batch
    required(set(by_order) == {key for key, r in orders.items() if not r["outside_observation_window"]} and
             set(by_order.values()) == set(batches), "Поставки", "внутренние заказы должны иметь одну приёмку и партию")
    return placed, arrived


def consume(lots, quantity, day, batch_sales, context):
    remaining = quantity
    for batch, balance in lots:
        taken = min(balance[0], remaining)
        age = (day - date.fromisoformat(batch["received_at"][:10])).days
        batch_sales[batch["batch_id"]][age] += taken
        balance[0] -= taken
        remaining -= taken
    required(remaining == 0, context, "продажи превышают пригодный запас в интервале")


def replay(data, products, dates, placed, arrived):
    """Rebuild quantities known at each close from receipts and observed sales."""
    result, batch_ledger = [], defaultdict(lambda: [0, 0, 0, 0])
    for sku in products:
        lots, transit, closing = [], 0, 0
        for day in dates:
            key = (day.isoformat(), sku)
            row = data["daily.csv"][key]
            context = f"daily.csv, {key[0]}, {sku}"
            demand = data["simulation_truth.csv"][key]
            batch = arrived.get(key)
            placed_qty = placed.get(key, 0)
            received_qty = batch["received_qty"] if batch else 0
            sold, wasted = row["sold_qty"], row["wasted_qty"]
            before, after = row["sold_before_arrival_qty"], row["sold_after_arrival_qty"]
            required(row["opening_stock_qty"] == closing and row["placed_qty"] == placed_qty and
                     row["received_qty"] == received_qty and sold == before + after and
                     closing + received_qty - sold - wasted == row["closing_stock_qty"], context, "не сходится дневной баланс")
            required((row["product_name"], row["category"]) == (products[sku]["product_name"], products[sku]["category"]),
                     context, "название или категория отличаются от справочника")
            required(demand["potential_demand_qty"] == demand["demand_before_arrival_qty"] + demand["demand_after_arrival_qty"]
                     and before <= demand["demand_before_arrival_qty"] and after <= demand["demand_after_arrival_qty"]
                     and demand["unmet_demand_qty"] == demand["potential_demand_qty"] - sold,
                     context, "не сходится отдельный контур спроса")
            consume(lots, before, day, batch_ledger, context)
            if batch:
                lots.append((batch, [received_qty]))
            consume(lots, after, day, batch_ledger, context)
            retained, expired = [], 0
            for lot, balance in lots:
                item, qty = lot["batch_id"], balance[0]
                if lot["expires_at"][:10] == key[0]:
                    expired += qty
                    batch_ledger[item][2] += qty
                elif qty:
                    retained.append((lot, balance))
                    result.append(dict(date=key[0], sku_id=sku, batch_id=item, usable_qty=qty))
            lots = retained
            closing = sum(balance[0] for _, balance in lots)
            transit += placed_qty - received_qty
            required(expired == wasted and closing == row["closing_stock_qty"] and
                     transit >= 0 and transit == row["closing_in_transit_qty"], context, "не сходится FIFO, списание или запас в пути")
        for lot, balance in lots:
            batch_ledger[lot["batch_id"]][3] = balance[0]
    for batch_id, batch in data["batches.csv"].items():
        observed = [batch[field] for field in BATCH_OUT]
        required(batch_ledger[batch_id] == observed and sum(observed) == batch["received_qty"],
                 f"Партия {batch_id}", "не сходится итоговый баланс партии")
    return result


def check_features(data, dates, products, placed):
    expected = {(day.isoformat(), sku) for day in dates[:-2] for sku in products}
    features, daily, context = (data[name] for name in ("features_d2.csv", "daily.csv", "External_Factors.csv"))
    events = list(data["Event_Facts.csv"].values())
    required(set(features) == expected, "features_d2.csv", "неполная сетка D × SKU")
    known_by_day = {}
    for day in dates[:-2]:
        date_key, target = day.isoformat(), (day + 2 * DAY).isoformat()
        visible = [e for e in events if e["included_in_model"] and e["announced_date"] and
                   e["announced_date"] < date_key and e["start_date"] <= target <= e["end_date"]]
        nearby = [e for e in visible if e["distance_m"] is not None and e["distance_m"] <= 1500]
        known_by_day[date_key] = (len(nearby), int(any(e["road_closure_flag"] for e in nearby)),
                                  int(any(e["metro_exit_restriction_flag"] for e in visible)))
    for (d, sku), row in features.items():
        day = date.fromisoformat(d)
        target = day + 2 * DAY
        current, previous = daily[d, sku], daily.get(((day - 7 * DAY).isoformat(), sku))
        cal = context[target.isoformat()]
        actual = (row["as_of_at"], row["target_date"], row["closing_stock_as_of_qty"], row["sold_as_of_qty"],
                  row["sold_7_days_before_as_of_qty"], row["known_receipt_d1_qty"], row["target_weekday"], row["target_month"],
                  row["target_is_day_off"], row["target_is_holiday"], row["target_long_weekend"],
                  row["target_nearby_announced_events"], row["target_announced_road_closure"], row["target_announced_metro_restriction"])
        expected = (at(day), target.isoformat(), current["closing_stock_qty"], current["sold_qty"],
                    previous["sold_qty"] if previous else None, placed.get(((day - DAY).isoformat(), sku), 0),
                    target.weekday(), target.month, cal["is_day_off"], cal["is_public_holiday"], cal["is_long_weekend"],
                    *known_by_day[d])
        required(actual == expected, f"features_d2.csv, {d}, {sku}", "признаки не совпадают с данными на дату заказа")


def kopecks(amount):
    try:
        decimal = Decimal(str(amount)) * 100
        if decimal.is_finite() and 0 <= decimal <= 2**63 - 1 and decimal == decimal.to_integral_value():
            return int(decimal)
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        pass
    raise DataError(f"Неверная цена в рублях: {amount!r}.")


def prepare(release, events, prices, archive):
    source = ReleaseInput()
    verification = source.json("verification", release / "verification.json")
    parents = source.json("inputs_sha256", release / "inputs_sha256.json")
    assumptions = source.json("assumptions", release / "assumptions.json")
    required(verification.get("passed") is True, "verification.json", "выпуск не подтверждён")
    rules = {"store": "Surf Coffee Seasons", "timezone": "Europe/Moscow", "order_days": list(range(7)),
             "lead_days": 2, "order_after_close_hour": CLOSE.hour, "receipt_hour": RECEIPT.hour,
             "initial_stock_qty": 0, "initial_in_transit_qty": 0}
    required(all(assumptions.get(k) == v for k, v in rules.items()), "assumptions.json", "допущения выходят за формат текущего D+2")
    expected_csv = set(SPECS) - {"Event_Facts.csv", "weather_archive"}
    hashes = verification["csv_hashes"]
    required(set(hashes) == expected_csv and isinstance(parents.get("Event_Facts.csv"), str) and
             all(isinstance(sha, str) and len(sha) == 64 for sha in hashes.values()),
             "Паспорт D+2", "отсутствуют обязательные контрольные суммы")
    data = {name: source.csv(name, release / name, hashes[name]) for name in sorted(expected_csv)}
    data["Event_Facts.csv"] = source.csv("Event_Facts.csv", events, parents["Event_Facts.csv"])
    weather = source.csv("weather_archive", archive) if archive else {}

    products = data["Product_Dictionary.csv"]
    required(len(products) == verification["sku_count"] == 25, "Product_Dictionary.csv", "ожидалось 25 SKU")
    for sku, row in products.items():
        required(row["unit"] == "шт" and row["shelf_life_days"] in (1, 2), sku, "единица или годность несовместимы с выпуском")
    seen_skus(data, products)
    daily = data["daily.csv"]
    day_keys = sorted({d for d, _ in daily})
    required(bool(day_keys), "daily.csv", "нет закрытых дней")
    first, last = map(date.fromisoformat, (day_keys[0], day_keys[-1]))
    dates = [first + i * DAY for i in range((last - first).days + 1)]
    expected = {(d.isoformat(), sku) for d in dates for sku in products}
    required(len(dates) >= 3 and len(dates) == verification["dates"] and len(daily) == verification["daily_rows"] and
             set(daily) == set(data["simulation_truth.csv"]) == expected and set(day_keys) == set(data["External_Factors.csv"]),
             "Дневные таблицы", "пропущена пара дата × SKU или дата календаря")
    for name in ("orders", "receipts", "batches"):
        required(len(data[name + ".csv"]) == verification[name], name, "число строк отличается от паспорта")
    for event in data["Event_Facts.csv"].values():
        required(event["start_date"] <= event["end_date"], event["event_id"], "перепутаны даты события")
    for row in weather.values():
        required(day_keys[0] <= row["target_date"] <= day_keys[-1] and
                 row["published_at"][:10] < row["target_date"] and
                 row["precip_open_mm"] >= 0 and row["wind_open_mean_ms"] >= 0,
                 f"Архив погоды, запись {row['source_row']}", "требуется датированный прогноз с допустимыми измерениями")
    rates = source.json("prices", prices)["rates"]
    required(set(rates) == set(products), prices.name, "цены должны покрывать все SKU выпуска")
    source.sources["prices"][2] = len(rates)
    price_rows = [dict(sku_id=sku, purchase_kopecks=kopecks(row["purchase_price"]),
                       sale_kopecks=kopecks(row["sale_price"]), disposal_kopecks=kopecks(row["disposal_rate"]))
                  for sku, row in rates.items()]

    placed, arrived = check_shipments(data, products, first, last)
    stock = replay(data, products, dates, placed, arrived)
    check_features(data, dates, products, placed)
    required(len(data["features_d2.csv"]) == verification["feature_rows"], "features_d2.csv", "число строк отличается от паспорта")
    version = fingerprint({name: entry[1] for name, entry in source.sources.items()})
    batches = list(data["batches.csv"].values())
    day_rows = [dict(date=row["date"], sku_id=row["sku_id"], available_at=at(date.fromisoformat(row["date"])),
                     source_row=row["source_row"], **{k: row[k] for k in DAILY}) for row in daily.values()]
    external = list(data["External_Factors.csv"].values())
    tables = {
        "products": list(products.values()), "prices": price_rows, "days": day_rows,
        "orders": list(data["orders.csv"].values()),
        "batches": [{k: v for k, v in row.items() if k not in BATCH_OUT} for row in batches],
        "receipts": list(data["receipts.csv"].values()), "stock_at_close": stock,
        "calendar": [{k: v for k, v in row.items() if k != "raw"} for row in external],
        "events": list(data["Event_Facts.csv"].values()), "weather_forecasts": list(weather.values()),
        "features": list(data["features_d2.csv"].values()), "evaluation_demand": list(data["simulation_truth.csv"].values()),
        "evaluation_batches": [dict(batch_id=row["batch_id"], **{k: row[k] for k in BATCH_OUT}) for row in batches],
        "evaluation_external": [dict(date=row["date"], payload_json=dump(row["raw"]), source_row=row["source_row"])
                                for row in external],
    }
    return version, first.isoformat(), last.isoformat(), assumptions, source.sources, tables


def insert_table(db, table, version, records):
    if not records:
        return
    fields = tuple(records[0])
    placeholders = ",".join("?" for _ in range(len(fields) + 1))
    db.executemany(f"INSERT INTO {table}(release_id,{','.join(fields)}) VALUES ({placeholders})",
                   ((version, *(row[f] for f in fields)) for row in records))


def import_release(path=DEFAULT_DB, *, release=DEFAULT_RELEASE, events=DEFAULT_EVENTS,
                   prices=DEFAULT_PRICES, weather_archive=None):
    release, events, prices = map(Path, (release, events, prices))
    archive = Path(weather_archive) if weather_archive is not None else None
    origin, attempted_at = str(release.resolve()), now()
    try:
        version, first, last, assumptions, sources, tables = prepare(release, events, prices, archive)
        with database(path, initialize=True, write=True) as db:
            exists = db.execute("SELECT 1 FROM releases WHERE release_id=?", (version,)).fetchone()
            if not exists:
                db.execute("INSERT INTO releases VALUES (?,?,?,?,?)", (version, attempted_at, first, last, dump(assumptions)))
                db.executemany("INSERT INTO sources VALUES (?,?,?,?,?)",
                               ((version, name, *entry) for name, entry in sources.items()))
                for table, records in tables.items():
                    insert_table(db, table, version, records)
            previous = db.execute("SELECT release_id FROM active_release").fetchone()
            status = ("imported" if not exists else "unchanged" if previous and previous[0] == version else "reactivated")
            db.execute("INSERT INTO active_release VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET release_id=excluded.release_id",
                       (version,))
            db.execute("INSERT INTO imports(attempted_at,release_id,source_path,status) VALUES (?,?,?,?)",
                       (attempted_at, version, origin, status))
    except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error) as exc:
        error = str(exc) if isinstance(exc, DataError) else f"Не удалось загрузить выпуск {origin}: {exc}"
        with database(path, initialize=True, write=True) as db:
            db.execute("INSERT INTO imports(attempted_at,source_path,status,message) VALUES (?,?,'rejected',?)",
                       (attempted_at, origin, error))
        raise DataError(error) from exc
    return {"status": status, "release_id": version, "first_date": first, "last_date": last,
            "row_counts": {name: entry[2] for name, entry in sources.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    subs = parser.add_subparsers(dest="command", required=True)
    load = subs.add_parser("import", help="Проверить CSV и активировать выпуск")
    for field, default in (("release", DEFAULT_RELEASE), ("events", DEFAULT_EVENTS), ("prices", DEFAULT_PRICES),
                           ("weather-archive", None)):
        load.add_argument("--" + field, type=Path, default=default)
    subs.add_parser("status", help="Показать журнал загрузок и источники")
    snap = subs.add_parser("snapshot", help="Получить доступные к закрытию D сведения")
    snap.add_argument("date")
    snap.add_argument("--sku")
    subs.add_parser("record-demo", help="Записать проверенный архивный расчёт на 30.12.2024")
    trace = subs.add_parser("trace", help="Получить источники и строки сохранённого расчёта")
    trace.add_argument("run_id")
    trace.add_argument("--sku")
    args = parser.parse_args()
    try:
        match args.command:
            case "import":
                out = import_release(args.db, release=args.release, events=args.events, prices=args.prices,
                                     weather_archive=args.weather_archive)
            case "status":
                out = describe(args.db)
            case "snapshot":
                out = snapshot(args.date, path=args.db, sku_id=args.sku)
            case "record-demo":
                from demo_data import record_demo

                out = record_demo(args.db)
            case "trace":
                out = trace_run(args.run_id, path=args.db, sku_id=args.sku)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    except (DataError, ValueError, sqlite3.Error) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
