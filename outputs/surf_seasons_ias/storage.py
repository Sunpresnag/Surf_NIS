"""Local data interface for point-in-time calculations and their audit trail."""

import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFAULT_DB = HERE / "seasons.sqlite3"
ZONE = ZoneInfo("Europe/Moscow")
DAY = timedelta(days=1)
CLOSE = time(23)
RECEIPT = time(11)


class DataError(ValueError):
    """Invalid input or missing data for a requested calculation."""


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise DataError("Укажите смещение часового пояса в метке времени.")
    return parsed.astimezone(ZONE).isoformat(timespec="microseconds").replace(".000000", "")


def at(day, clock=CLOSE):
    return datetime.combine(day, clock, ZONE).isoformat()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(dump(value).encode("utf-8")).hexdigest()


@contextmanager
def database(path, *, initialize=False, write=False):
    path = Path(path).resolve()
    if initialize:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise DataError(f"Хранилище не найдено: {path}. Сначала выполните импорт.")
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if initialize:
            connection.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def rows(db, sql, params=()):
    return [dict(row) for row in db.execute(sql, params)]


def active_release(db):
    result = db.execute("SELECT release_id FROM active_release").fetchone()
    if result is None:
        raise DataError("В хранилище нет активного проверенного выпуска.")
    return result["release_id"]


def describe(path=DEFAULT_DB, *, release_id=None):
    with database(path) as db:
        release = db.execute("SELECT release_id FROM active_release").fetchone()
        version = release["release_id"] if release else None
        return {"active_release": version,
                "sources": rows(db, "SELECT source,path,sha256,row_count FROM sources WHERE release_id=? ORDER BY source",
                                (release_id or version,)),
                "imports": rows(db, "SELECT * FROM imports ORDER BY import_id DESC LIMIT 10")}


def catalogue(*, path=DEFAULT_DB, release_id=None):
    """Provide the published date range and product list to read-only callers."""
    with database(path) as db:
        version = release_id or active_release(db)
        release = db.execute("SELECT release_id,imported_at,first_date,last_date FROM releases WHERE release_id=?",
                             (version,)).fetchone()
        if release is None:
            raise DataError("Выпуск не найден.")
        return dict(release) | {"products": rows(db, """SELECT sku_id,product_name,category,shelf_life_days
            FROM products WHERE release_id=? ORDER BY category, product_name, sku_id""", (version,))}


def recorded_errors(start_date, observed_through, *, path=DEFAULT_DB, release_id=None):
    """Return journal forecasts joined to sales already closed within the requested dates."""
    first, last = (date.fromisoformat(value).isoformat() for value in (start_date, observed_through))
    with database(path) as db:
        return rows(db, """SELECT r.run_id,r.model_version,r.as_of_at,r.target_date,f.sku_id,
            f.forecast_sales_qty,d.sold_qty
            FROM runs r JOIN forecasts f USING(run_id,release_id)
            JOIN days d ON d.release_id=r.release_id AND d.sku_id=f.sku_id AND d.date=r.target_date
            WHERE r.release_id=? AND r.target_date BETWEEN ? AND ? AND f.forecast_sales_qty IS NOT NULL
            ORDER BY r.target_date,f.sku_id,r.created_at,r.run_id""", (release_id or active_release(db), first, last))


def history(as_of_date, *, path=DEFAULT_DB, release_id=None, start_date=None, sku_id=None):
    """Return only already closed daily observations, including their source row."""
    cutoff = date.fromisoformat(as_of_date).isoformat()
    start = date.fromisoformat(start_date).isoformat() if start_date else "0001-01-01"
    query = """SELECT d.date,d.sku_id,p.product_name,p.category,d.available_at,d.opening_stock_qty,
        d.received_qty,d.sold_before_arrival_qty,d.sold_after_arrival_qty,d.sold_qty,
        d.wasted_qty,d.closing_stock_qty,d.source_row
        FROM days d JOIN products p USING(release_id,sku_id)
        WHERE d.release_id=? AND d.date BETWEEN ? AND ? AND (? IS NULL OR d.sku_id=?)
        ORDER BY d.date,d.sku_id"""
    with database(path) as db:
        return rows(db, query, (release_id or active_release(db), start, cutoff, sku_id, sku_id))


def _snapshot(db, day, release_id, sku_id=None):
    d = date.fromisoformat(day)
    day, cutoff, target = d.isoformat(), at(d), (d + 2 * DAY).isoformat()
    products = rows(db, "SELECT sku_id,product_name,category,unit,shelf_life_days,source_row FROM products "
                    "WHERE release_id=? AND (? IS NULL OR sku_id=?) ORDER BY sku_id", (release_id, sku_id, sku_id))
    features = rows(db, "SELECT * FROM features WHERE release_id=? AND as_of_date=? AND "
                    "(? IS NULL OR sku_id=?) ORDER BY sku_id", (release_id, day, sku_id, sku_id))
    if not products or len(features) != len(products):
        raise DataError(f"Нет среза D+2 на закрытие {day} для {sku_id or 'выпуска'}.")

    lots = rows(db, """SELECT s.sku_id,s.batch_id,b.received_at,b.expires_at,s.usable_qty,b.source_row
        FROM stock_at_close s JOIN batches b USING(release_id,batch_id)
        WHERE s.release_id=? AND s.date=? AND (? IS NULL OR s.sku_id=?)
        ORDER BY s.sku_id,b.received_at,b.batch_id""", (release_id, day, sku_id, sku_id))
    # The baseline order stamped at D 23:00 is the decision being simulated.
    pending = rows(db, """SELECT o.order_id,o.sku_id,o.ordered_at,o.scheduled_receipt_at,o.ordered_qty,o.source_row
        FROM orders o WHERE o.release_id=? AND o.ordered_at<?
          AND (? IS NULL OR o.sku_id=?)
          AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.release_id=o.release_id
                          AND r.order_id=o.order_id AND r.received_at<=?)
        ORDER BY o.sku_id,o.scheduled_receipt_at,o.order_id""", (release_id, cutoff, sku_id, sku_id, cutoff))
    calendar = dict(db.execute("SELECT * FROM calendar WHERE release_id=? AND date=?", (release_id, target)).fetchone())
    events = rows(db, """SELECT event_id,event_name,start_date,end_date,announced_date,distance_m,
        major_event_flag,road_closure_flag,metro_exit_restriction_flag,source_id,source_url,source_row
        FROM events WHERE release_id=? AND included_in_model=1 AND announced_date<?
          AND start_date<=? AND end_date>=? ORDER BY event_id""", (release_id, day, target, target))
    weather = rows(db, """SELECT target_date,published_at,temp_open_mean,precip_open_mm,wind_open_mean_ms,source_row
        FROM weather_forecasts WHERE release_id=? AND target_date=? AND published_at<=?
        ORDER BY published_at DESC LIMIT 1""", (release_id, target, cutoff))
    return {"release_id": release_id, "as_of_at": cutoff, "target_date": target, "products": products,
            "features": features, "stock": lots, "pending": pending, "calendar": calendar,
            "events": events, "weather_forecast": weather[0] if weather else None}


def snapshot(as_of_date, *, path=DEFAULT_DB, release_id=None, sku_id=None):
    """Read one consistent D+2 snapshot. Prices and evaluation tables are separate."""
    with database(path) as db:
        return _snapshot(db, as_of_date, release_id or active_release(db), sku_id)


def scenario_prices(*, path=DEFAULT_DB, release_id=None):
    """The user's retrospective constant-price scenario, stored in kopecks."""
    with database(path) as db:
        return rows(db, """SELECT sku_id,purchase_kopecks,sale_kopecks,disposal_kopecks
            FROM prices WHERE release_id=? ORDER BY sku_id""", (release_id or active_release(db),))


def evaluation_actuals(target_date, *, observed_through, path=DEFAULT_DB, release_id=None, sku_id=None):
    """Join closed actuals and synthetic demand for evaluation, never for recommendations."""
    target = date.fromisoformat(target_date).isoformat()
    if target > date.fromisoformat(observed_through).isoformat():
        raise DataError("Факты целевой даты доступны после её закрытия.")
    with database(path) as db:
        return rows(db, """SELECT d.date,d.sku_id,d.available_at,d.sold_qty,d.received_qty,d.wasted_qty,
            d.closing_stock_qty,e.potential_demand_qty,e.unmet_demand_qty,d.source_row,e.source_row AS demand_source_row
            FROM days d JOIN evaluation_demand e USING(release_id,date,sku_id)
            WHERE d.release_id=? AND d.date=? AND (? IS NULL OR d.sku_id=?) ORDER BY d.sku_id""",
                    (release_id or active_release(db), target, sku_id, sku_id))


def _quantity(value):
    if type(value) is not int or value < 0:
        raise DataError("Количество заказа должно быть целым числом от нуля.")
    return value


def record_run(release_id, as_of_date, model_version, forecasts, *, path=DEFAULT_DB, policy_version=None,
               recommendations=(), parameters=None, artifacts=None, run_id=None):
    """Record one forecast per SKU and optional recommendations as an immutable run."""
    if not model_version or (recommendations and not policy_version):
        raise DataError("Запишите версию модели и правила для рекомендаций.")
    predictions = []
    seen = set()
    for sku, qty in sorted(forecasts.items()):
        if qty is not None and (isinstance(qty, bool) or not math.isfinite(float(qty)) or float(qty) < 0):
            raise DataError(f"{sku}: прогноз должен быть конечным неотрицательным числом.")
        predictions.append((sku, None if qty is None else float(qty)))
    decisions = []
    for item in sorted(recommendations, key=lambda row: row["sku_id"]):
        sku = item["sku_id"]
        if sku in seen or sku not in forecasts or not item.get("status"):
            raise DataError(f"{sku}: рекомендация требует единственной строки прогноза и статуса.")
        seen.add(sku)
        qty = item.get("recommended_order_qty")
        arrival = item.get("receipt_if_ordered_at")
        decisions.append((sku, None if qty is None else _quantity(qty), timestamp(arrival) if arrival else None,
                          item["status"], item.get("explanation")))
    run_id = run_id or uuid4().hex
    parameters_json, artifacts_json = dump(parameters or {}), dump(artifacts or {})
    with database(path, write=True) as db:
        context = _snapshot(db, as_of_date, release_id)
        product_ids = {row["sku_id"] for row in context["products"]}
        if not predictions or not set(forecasts) <= product_ids:
            raise DataError("Прогноз должен содержать известные SKU выбранного выпуска.")
        target = date.fromisoformat(context["target_date"])
        if any(t and t != at(target, RECEIPT) for _, _, t, _, _ in decisions):
            raise DataError("Плановая приёмка рекомендации должна соответствовать D+2 в 11:00 МСК.")
        signature = fingerprint((release_id, context["as_of_at"], model_version, policy_version, parameters_json,
                                 artifacts_json, predictions, decisions))
        previous = db.execute("SELECT result_sha256 FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if previous:
            if previous["result_sha256"] != signature:
                raise DataError(f"run_id {run_id} уже связан с другим расчётом.")
            return run_id
        db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            run_id, release_id, context["as_of_at"], context["target_date"], now(), model_version, policy_version,
            parameters_json, artifacts_json, fingerprint(context), signature))
        db.executemany("INSERT INTO forecasts VALUES (?,?,?,?)",
                       [(run_id, release_id, sku, qty) for sku, qty in predictions])
        db.executemany("INSERT INTO recommendations VALUES (?,?,?,?,?,?)",
                       [(run_id, *decision) for decision in decisions])
    return run_id


def record_decision(run_id, sku_id, quantity, *, decided_at, path=DEFAULT_DB,
                    reason=None, decision_id=None, skip_if_latest_matches=False):
    quantity = _quantity(quantity)
    decided_at = timestamp(decided_at)
    decision_id = decision_id or uuid4().hex
    values = (decision_id, run_id, sku_id, decided_at, quantity, reason)
    with database(path, write=True) as db:
        item = db.execute("""SELECT r.as_of_at,a.recommended_order_qty FROM runs r
            JOIN recommendations a USING(run_id) WHERE r.run_id=? AND a.sku_id=?""", (run_id, sku_id)).fetchone()
        if item is None or datetime.fromisoformat(decided_at) < datetime.fromisoformat(item["as_of_at"]):
            raise DataError("Решение требует существующей рекомендации и времени после отсечения.")
        if item["recommended_order_qty"] != quantity and not (reason and reason.strip()):
            raise DataError("Укажите причину изменения рекомендации.")
        prior = db.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
        if prior is not None and tuple(prior) != values:
            raise DataError(f"decision_id {decision_id} уже связан с другим решением.")
        if prior is None:
            if skip_if_latest_matches:
                latest = db.execute("""SELECT decision_id,manager_order_qty,reason FROM decisions
                                      WHERE run_id=? AND sku_id=? ORDER BY decided_at DESC,rowid DESC LIMIT 1""",
                                    (run_id, sku_id)).fetchone()
                if latest is not None and (latest["manager_order_qty"], latest["reason"]) == (quantity, reason):
                    return latest["decision_id"]
            db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?)", values)
    return decision_id


def latest_decisions(run_id, *, path=DEFAULT_DB):
    """Return the last recorded decision for each SKU of one run."""
    with database(path) as db:
        ordered = rows(db, "SELECT * FROM decisions WHERE run_id=? ORDER BY decided_at,rowid", (run_id,))
        return {row["sku_id"]: row for row in ordered}


def trace_run(run_id, *, path=DEFAULT_DB, sku_id=None):
    """Read the recorded output, inputs and source checksums for a past calculation."""
    with database(path) as db:
        row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise DataError(f"Расчёт {run_id} отсутствует.")
        run = dict(row)
        version, day = run["release_id"], run["as_of_at"][:10]
        for name in ("parameters", "artifacts"):
            run[name] = json.loads(run.pop(name + "_json"))
        args = (run_id, sku_id, sku_id)
        source_log = rows(db, "SELECT * FROM sources WHERE release_id=? ORDER BY source", (version,))
        inputs = _snapshot(db, day, version)
        if fingerprint(inputs) != run["snapshot_sha256"]:
            raise DataError(f"Входной срез расчёта {run_id} изменился.")
        return {"run": run, "sources": source_log, "snapshot": inputs if sku_id is None else _snapshot(db, day, version, sku_id),
                "forecasts": rows(db, "SELECT * FROM forecasts WHERE run_id=? AND (? IS NULL OR sku_id=?) ORDER BY sku_id", args),
                "recommendations": rows(db, "SELECT * FROM recommendations WHERE run_id=? AND (? IS NULL OR sku_id=?) ORDER BY sku_id", args),
                "decisions": rows(db, "SELECT * FROM decisions WHERE run_id=? AND (? IS NULL OR sku_id=?) "
                                  "ORDER BY decided_at, rowid", args)}
