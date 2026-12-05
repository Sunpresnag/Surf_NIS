"""Приёмка исходного Manager. Аргумент — путь к распакованному Surf_NIS-main."""
import argparse
import csv
import io
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True


def test(project):
    project = project.resolve()
    module = project / "outputs" / "surf_seasons_ias"
    if not (module / "manager.py").exists():
        raise ValueError("Укажите корень исходного Surf_NIS-main с каталогом outputs/surf_seasons_ias.")
    sys.path.insert(0, str(module))
    from manager import CONTROL_DAY, Manager
    from import_data import import_release
    from storage import DataError

    def export(manager, plan):
        return list(csv.DictReader(io.StringIO(manager.export(plan).decode("utf-8-sig"))))

    def fails(action, reason):
        try:
            action()
        except DataError as err:
            if reason not in str(err):
                raise AssertionError(str(err)) from err
            return str(err)
        raise AssertionError("Ожидался отказ: " + reason)

    observations = {}
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "control.sqlite"
        assert import_release(path)["status"] == "imported"
        manager = Manager(path)
        plan = manager.calculate(CONTROL_DAY, "boosting_events")
        sku = "SURF_004"
        result = plan["items"][sku]
        assert result["closing_stock_qty"] == 1 and result["known_receipt_d1_qty"] == 3
        assert abs(result["forecast_sales_qty"] - 2.8251939397244787) < 1e-10
        assert result["recommended_order_qty"] == 4 and result["receipt_if_ordered_at"] == "2025-01-01T11:00:00+03:00"
        observations["M01"] = {"forecast": result["forecast_sales_qty"], "stock": 1, "incoming": 3, "order": 4,
                               "receipt": result["receipt_if_ordered_at"]}
        zero = plan["items"]["SURF_001"]
        assert zero["closing_stock_qty"] == 0 and zero["recommended_order_qty"] == 1
        observations["M02"] = {"stock": zero["closing_stock_qty"], "order": zero["recommended_order_qty"]}
        observations["M03"] = fails(lambda: manager.decide(plan, sku, 3, ""), "причину")
        reason = "Контрольная корректировка"
        manager.decide(plan, sku, 3, reason)
        reopened = Manager(path)
        restored = reopened.calculate(CONTROL_DAY, "boosting_events")
        rows = export(reopened, restored)
        assert len(rows) == 1
        line = rows[0]
        assert (line["sku_id"], line["recommended_order_qty"], line["quantity"], line["manager_reason"]) == (sku, "4", "3", reason)
        assert line["receipt_at"] == result["receipt_if_ordered_at"]
        observations["M04"] = {k: line[k] for k in ("sku_id", "recommended_order_qty", "quantity", "manager_reason", "receipt_at")}
        missing = reopened.calculate(CONTROL_DAY, "boosting_events", missing_sku=sku)
        omitted = missing["items"][sku]
        assert omitted["status"] == "missing_stock_snapshot" and omitted["closing_stock_qty"] is None
        assert omitted["recommended_order_qty"] is None and omitted["forecast_sales_qty"] == result["forecast_sales_qty"]
        fails(lambda: reopened.decide(missing, sku, 3, reason), "требуется расчёт")
        assert not export(reopened, missing) and export(reopened, restored) == rows
        observations["M05"] = {"status": omitted["status"], "stock": None, "order": None, "forecast": omitted["forecast_sales_qty"], "csv_rows": 0}
        excluded = plan["items"]["SURF_028"]
        assert excluded["status"] == "not_admitted" and excluded["recommended_order_qty"] is None
        fails(lambda: reopened.decide(plan, "SURF_028", 1, reason), "требуется расчёт")
        observations["M06"] = excluded["status"]
    return observations


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    print(json.dumps(test(parser.parse_args().project), ensure_ascii=False, indent=2))
