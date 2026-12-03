"""Exercise the IAS data interface without touching the working database or CSVs."""

import argparse
import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory

from demo_data import record_demo
from import_data import DEFAULT_RELEASE, import_release
from storage import (DataError, database, describe, evaluation_actuals, history, record_decision,
                     scenario_prices, snapshot, trace_run)

CONTROL_DATE = "2025-07-07"


def expect_error(action, message):
    try:
        action()
    except DataError as exc:
        assert message in str(exc), str(exc)
        return str(exc)
    raise AssertionError(f"Ожидалась ошибка {message!r}")


def edit_daily(folder, field, value, *, renew_hash=True):
    file = folder / "daily.csv"
    with file.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        records = list(reader)
        names = reader.fieldnames
    old = records[0][field]
    records[0][field] = value
    with file.open("w", encoding="utf-8-sig", newline="") as csv_file:
        output = csv.DictWriter(csv_file, fieldnames=names)
        output.writeheader()
        output.writerows(records)
    if renew_hash:
        manifest = folder / "verification.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["csv_hashes"]["daily.csv"] = hashlib.sha256(file.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(data), encoding="utf-8")
    return old


def expect_counts(path, version, count=1):
    with database(path) as db:
        assert not list(db.execute("PRAGMA foreign_key_check"))
        assert db.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == count
        assert db.execute("SELECT COUNT(*) FROM days WHERE release_id=?", (version,)).fetchone()[0] == 18275
        assert db.execute("SELECT COUNT(*) FROM stock_at_close WHERE release_id=?", (version,)).fetchone()[0] > 0
        assert db.execute("SELECT SUM(sold_qty),SUM(wasted_qty) FROM days WHERE release_id=?",
                          (version,)).fetchone()[:] == (27988, 6523)


def check_snapshot(path, release_id):
    context = snapshot(CONTROL_DATE, path=path)
    assert context["release_id"] == release_id
    assert context["as_of_at"] == "2025-07-07T23:00:00+03:00" and context["target_date"] == "2025-07-09"
    assert len(context["features"]) == len(context["products"]) == 25
    assert context["weather_forecast"] is None
    assert all(row["ordered_at"] < context["as_of_at"] < row["scheduled_receipt_at"] for row in context["pending"])
    assert all(row["received_at"] <= context["as_of_at"] < row["expires_at"] for row in context["stock"])
    assert all(row["announced_date"] < CONTROL_DATE for row in context["events"])
    assert all(row["ordered_at"][:10] < CONTROL_DATE for row in context["pending"])
    by_sku = {r["sku_id"]: r for r in context["features"]}
    for sku, feature in by_sku.items():
        lots = sum(r["usable_qty"] for r in context["stock"] if r["sku_id"] == sku)
        arrivals = sum(r["ordered_qty"] for r in context["pending"] if r["sku_id"] == sku
                       and r["scheduled_receipt_at"].startswith("2025-07-08"))
        assert lots == feature["closing_stock_as_of_qty"] and arrivals == feature["known_receipt_d1_qty"]
    closed = history(CONTROL_DATE, path=path, sku_id="SURF_004")
    assert closed[-1]["date"] == CONTROL_DATE and closed[-1]["sold_qty"] == by_sku["SURF_004"]["sold_as_of_qty"]
    payload = json.dumps(context)
    assert all(field not in payload for field in ("potential_demand_qty", "unmet_demand_qty", "temp_mean",
                                                  "sold_day_1_qty", "outside_observation_window"))
    expect_error(lambda: evaluation_actuals(context["target_date"], observed_through=CONTROL_DATE, path=path),
                 "после её закрытия")
    facts = evaluation_actuals(context["target_date"], observed_through=context["target_date"], path=path)
    assert len(facts) == 25 and "potential_demand_qty" in facts[0]
    return {"as_of_at": context["as_of_at"], "target_date": context["target_date"], "sku_count": len(by_sku),
            "pending_orders": len(context["pending"]), "usable_lots": len(context["stock"]),
            "announced_events": len(context["events"]), "weather_available": False,
            "SURF_004": {key: by_sku["SURF_004"][key] for key in ("sold_as_of_qty", "closing_stock_as_of_qty",
                                                                 "known_receipt_d1_qty", "source_row")}}


def verify():
    with TemporaryDirectory(prefix="nis-ias15-") as folder:
        root = Path(folder)
        db = root / "test.sqlite3"
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: import_release(db), range(2)))
        assert {first["status"], second["status"]} == {"imported", "unchanged"}
        version = first["release_id"]
        assert second["release_id"] == version
        assert import_release(db)["status"] == "unchanged"
        expect_counts(db, version)
        assert len(scenario_prices(path=db)) == 25
        assert next(p for p in scenario_prices(path=db) if p["sku_id"] == "SURF_005")["purchase_kopecks"] == 25935
        cut = check_snapshot(db, version)

        corrupt = root / "corrupt"
        copytree(DEFAULT_RELEASE, corrupt, ignore=lambda _path, names: [name for name in names if name.endswith(".xlsx")])
        errors = {}
        edit_daily(corrupt, "sku_id", "SURF_UNKNOWN", renew_hash=False)
        errors["checksum"] = expect_error(lambda: import_release(db, release=corrupt), "SHA-256")
        edit_daily(corrupt, "sku_id", "SURF_UNKNOWN")
        errors["unknown_sku"] = expect_error(lambda: import_release(db, release=corrupt), "SKU SURF_UNKNOWN отсутствует")
        copy2(DEFAULT_RELEASE / "daily.csv", corrupt / "daily.csv")
        edit_daily(corrupt, "closing_stock_qty", "99")
        errors["unbalanced_day"] = expect_error(lambda: import_release(db, release=corrupt), "не сходится дневной баланс")
        assert describe(db)["active_release"] == version
        assert sum(row["status"] == "rejected" for row in describe(db)["imports"]) == len(errors)
        expect_counts(db, version)

        demo = record_demo(db)
        run_id = demo["run_id"]
        assert demo == record_demo(db)
        kwargs = {"path": db, "decided_at": "2024-12-30T23:05:00+03:00"}
        expect_error(lambda: record_decision(run_id, "SURF_004", 3, **kwargs), "причину")
        decision = record_decision(run_id, "SURF_004", 3, reason="Учебная корректировка", decision_id="test-1", **kwargs)
        assert decision == record_decision(run_id, "SURF_004", 3, reason="Учебная корректировка", decision_id="test-1", **kwargs)

        archive = root / "weather.csv"
        archive.write_text("target_date,published_at,temp_open_mean,precip_open_mm,wind_open_mean_ms\n"
                           "2025-07-09,2025-07-07T19:59:00Z,25,0,1\n"
                           "2025-07-09,2025-07-07T23:00:00+03:00,26,0.1,2\n"
                           "2025-07-09,2025-07-07T20:00:00.100000Z,50,0,2\n"
                           "2025-07-09,2025-07-08T10:00:00+03:00,99,0,2\n", encoding="utf-8")
        alternate = import_release(db, weather_archive=archive)
        assert alternate["status"] == "imported" and alternate["release_id"] != version
        weather = snapshot(CONTROL_DATE, path=db)["weather_forecast"]
        assert weather["temp_open_mean"] == 26 and weather["published_at"] == "2025-07-07T23:00:00+03:00"
        saved = trace_run(run_id, path=db, sku_id="SURF_004")
        assert saved["run"]["release_id"] == version and saved["snapshot"]["weather_forecast"] is None
        assert abs(saved["forecasts"][0]["forecast_sales_qty"] - 2.8251939397244787) < 1e-12
        assert saved["recommendations"][0]["recommended_order_qty"] == 4
        assert len(saved["decisions"]) == 1 and saved["decisions"][0]["manager_order_qty"] == 3
        evidence = next(s for s in saved["sources"] if s["source"] == "daily.csv")
        assert len(evidence["sha256"]) == 64 and evidence["row_count"] == 18275
        expect_counts(db, version, 2)
        assert import_release(db)["status"] == "reactivated"
        assert snapshot(CONTROL_DATE, path=db)["weather_forecast"] is None and describe(db)["active_release"] == version
        return {"passed": True, "release_id": version, "counts": first["row_counts"], "control_snapshot": cut,
                "rejected_inputs": errors, "concurrent_repeat": "одна версия и неизменное число строк",
                "weather_validation": "проверены публикации до отсечения, в отсечение и после него, включая доли секунды",
                "activation": "вторая версия активирована, исходная затем восстановлена, старый расчёт доступен",
                "control_run": {"run_id": run_id, "sku_count": demo["sku_count"], "sku": "SURF_004",
                                "forecast": saved["forecasts"][0]["forecast_sales_qty"], "recommendation": 4,
                                "test_manager_order": 3, "daily_source_sha256": evidence["sha256"]}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    result = json.dumps(verify(), ensure_ascii=False, indent=2) + "\n"
    if options.output:
        options.output.write_text(result, encoding="utf-8")
    print(result, end="")
