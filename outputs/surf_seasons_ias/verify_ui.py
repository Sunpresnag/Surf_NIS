"""Verify the manager workflow and optionally exercise its Streamlit widgets."""

import argparse
import csv
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from import_data import import_release
from manager import CONTROL_DAY, METHODS, Manager
from storage import HERE, DataError, trace_run

SKU = "SURF_004"
MODEL = "boosting_events"


def expect_error(operation, value):
    try:
        operation()
    except DataError as exc:
        assert value in str(exc), str(exc)
    else:
        raise AssertionError(f"Ожидалась ошибка {value!r}")


def parse_export(manager, plan):
    return list(csv.DictReader(io.StringIO(manager.export(plan).decode("utf-8-sig"))))


def verify_calculation(path):
    assert import_release(path)["status"] == "imported"
    manager = Manager(path)
    assert len(manager.products) == 25
    start, until = date(2025, 7, 6), date(2025, 7, 7)
    facts, errors, warning = manager.historical(start, until, sku=SKU, category="Sando")
    assert len(facts) == 2 and len(errors) == 2 and not warning
    assert all(f["date"] <= until.isoformat() and "potential_demand_qty" not in f for f in facts)
    assert all(e["target_date"] <= until.isoformat() and e["error"] == e["forecast_sales_qty"] - e["sold_qty"]
               for e in errors)
    simulation, _, _ = manager.historical(start, until, sku=SKU, simulation=True)
    assert "potential_demand_qty" in simulation[0]
    assert manager.historical(date(2026, 1, 1), date(2026, 1, 3))[:2] == ([], [])
    assert manager.historical(start, until, sku=SKU, category="Несуществующая категория")[:2] == ([], [])
    expect_error(lambda: manager.historical(start, until, sku="SURF_UNKNOWN"), "Неизвестный SKU")

    archives = {method: manager.calculate(CONTROL_DAY, method)["items"][SKU]["forecast_sales_qty"] for method in METHODS}
    assert archives["weekday_median"] == 2.0
    assert abs(archives[MODEL] - 2.8251939397244787) < 1e-12
    plan = manager.calculate(CONTROL_DAY, MODEL)
    item = plan["items"][SKU]
    assert item["recommended_order_qty"] == 4 and item["status"] == "recommended"
    assert item["receipt_if_ordered_at"] == "2025-01-01T11:00:00+03:00"
    assert item["closing_stock_qty"] == 1 and item["known_receipt_d1_qty"] == 3
    assert item["conditional_waste_qty"] >= 0 and item["forecast_source"] == METHODS[MODEL]
    assert plan["items"]["SURF_028"]["recommended_order_qty"] is None
    assert plan["items"]["SURF_028"]["status"] == "not_admitted"
    assert parse_export(manager, plan) == []

    blocked_plan = manager.calculate(CONTROL_DAY, MODEL, missing_sku=SKU)
    unavailable = blocked_plan["items"][SKU]
    assert unavailable["stock"] is None and unavailable["recommended_order_qty"] is None
    assert unavailable["forecast_sales_qty"] == item["forecast_sales_qty"] and unavailable["status"] == "missing_stock_snapshot"
    expect_error(lambda: manager.decide(blocked_plan, SKU, 3, "Учебный пример"), "требуется расчёт")
    early = manager.calculate(date(2024, 1, 1), MODEL)["items"][SKU]
    assert all(qty is None for qty in early["projected_sales"].values()) and early["status"] == "missing_forecast"
    expect_error(lambda: manager.calculate(date(2025, 12, 30), MODEL), "Нет среза")

    zero = None
    for day in (date(2025, 1, 5), date(2025, 7, 7), date(2025, 11, 10)):
        trial = manager.calculate(day, "weekday_median")
        zero = next((row for row in trial["items"].values() if row["status"] == "zero_order"), None)
        if zero is not None:
            break
    assert zero is not None and zero["recommended_order_qty"] == 0

    expect_error(lambda: manager.decide(plan, SKU, 3, ""), "причину")
    reason = "Проверка выгрузки"
    with ThreadPoolExecutor(max_workers=2) as workers:
        codes = list(workers.map(lambda _: manager.decide(plan, SKU, 3, reason), range(2)))
    assert len(set(codes)) == 1
    expected_id = codes[0]
    reloaded = Manager(path)
    again = reloaded.calculate(CONTROL_DAY, MODEL)
    assert again["run_id"] == plan["run_id"]
    trace = trace_run(plan["run_id"], path=path, sku_id=SKU)
    assert trace["recommendations"][0]["recommended_order_qty"] == 4
    assert len(trace["decisions"]) == 1 and trace["decisions"][0]["manager_order_qty"] == 3
    csv_rows = parse_export(reloaded, again)
    assert len(csv_rows) == 1 and csv_rows[0]["quantity"] == "3" and csv_rows[0]["recommended_order_qty"] == "4"
    assert csv_rows[0]["sku_id"] == SKU and csv_rows[0]["decision_id"] == expected_id
    reloaded.decide(again, SKU, 0, "=Списанный заказ")
    assert parse_export(reloaded, again) == []
    reloaded.decide(again, SKU, 2, "=Контроль формулы")
    assert parse_export(reloaded, again)[0]["manager_reason"] == "'=Контроль формулы"
    final_trace = trace_run(plan["run_id"], path=path, sku_id=SKU)
    assert len(final_trace["decisions"]) == 3
    return {"tested": True, "release_id": manager.release, "history_rows": len(facts), "comparison_rows": len(errors),
            "archive_control_forecasts": archives, "control_order": {"sku_id": SKU, "forecast": item["forecast_sales_qty"],
            "recommended": 4, "manager_choice": 3, "export_count": len(csv_rows), "receipt_at": item["receipt_if_ordered_at"]},
            "zero_order_sku": zero["sku_id"], "missing_snapshot": unavailable["status"],
            "checks": ["simulation_mode", "closed_dates_only", "empty_period", "unknown_sku", "unavailable_horizons",
                       "versioned_run", "parallel_repeat", "decision_survives_reload", "zero_quantity_skips_export",
                       "csv_formula_escape"]}


def verify_widgets(path):
    from streamlit.testing.v1 import AppTest

    os.environ["SURF_IAS_DB"] = str(path)
    app = AppTest.from_file(str(HERE / "app.py"), default_timeout=30).run()
    assert not app.exception
    assert app.button(key="bootstrap").label == "Загрузить проверенный выпуск D+2"
    app.button(key="bootstrap").click().run()
    assert not app.exception and app.header[0].value == "Движение товаров"
    app.date_input(key="history_range").set_value((date(2025, 7, 6), date(2025, 7, 7))).run()
    app.selectbox(key="history_category").set_value("Sando").run()
    app.selectbox(key="history_sku").set_value(SKU).run()
    assert not app.exception and len(app.metric) >= 4
    app.date_input(key="history_range").set_value((date(2025, 7, 6),)).run()
    assert any("начало и конец" in msg.value for msg in app.info)
    app.radio(key="section").set_value("Прогноз").run()
    assert any(value.label == "Продажи D+2" and value.value == "2,83 шт." for value in app.metric)
    app.date_input(key="order_day").set_value(date(2024, 1, 1)).run()
    assert all(value == "Прогноз недоступен" for value in app.dataframe[0].value["Статус"])
    app.date_input(key="order_day").set_value(CONTROL_DAY).run()
    app.radio(key="section").set_value("Заказ").run()
    assert not app.exception and any(value.label == "Рекомендуется" and value.value == "4 шт." for value in app.metric)
    app.toggle(key="missing_stock").set_value(True).run()
    assert any("Нет снимка пригодного остатка" in text.value for text in app.markdown)
    assert len(app.number_input) == 0
    app.toggle(key="missing_stock").set_value(False).run()
    app.number_input[0].set_value(3)
    app.text_input[0].set_value("Проверка экрана")
    next(button for button in app.button if button.label == "Сохранить решение").click().run()
    assert not app.exception and len(app.success) == 1
    reopened = AppTest.from_file(str(HERE / "app.py"), default_timeout=30).run()
    reopened.radio(key="section").set_value("Заказ").run()
    assert not reopened.exception and any(value.label == "Решение управляющего" and value.value == "3 шт." for value in reopened.metric)
    manager = Manager(path)
    rows = parse_export(manager, manager.calculate(CONTROL_DAY, MODEL))
    assert len(rows) == 1 and rows[0]["quantity"] == "3"
    return {"tested": True, "framework": "Streamlit AppTest", "manager_choice": 3, "export_count": len(rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--widgets", action="store_true", help="Также проверить запущенное приложение через Streamlit AppTest.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="nis-ias16-") as directory:
        test_path = Path(directory)
        result = {"logic": verify_calculation(test_path / "logic.sqlite3"),
                  "widgets": verify_widgets(test_path / "widgets.sqlite3") if args.widgets else {"tested": False}}
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")


if __name__ == "__main__":
    main()
