"""Verify the D+2 release with an independent FIFO replay and an optional XLSX readback."""

import argparse
import json
import math
import runpy
from collections import defaultdict, deque
from datetime import date, datetime, time, timedelta
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from regenerate import (CSV_FILES, DEFAULT_SOURCE, ROOT, dated_quantity, read_csv,
                        read_json, regenerate, sha256)


WORKBOOK = "Surf_Seasons_SYNTHETIC_2024_2025_D2.xlsx"
SHEETS = dict(zip(CSV_FILES, ("Данные", "Заказы", "Приёмки", "Партии", "Признаки D+2",
                                "Спрос симуляции", "Товары", "Внешние факторы"), strict=True))
DAY = timedelta(days=1)
DATE_FIELDS = {"date", "as_of_date", "target_date"}


def index(rows, *key):
    result = {tuple(row[field] for field in key): row for row in rows}
    assert len(result) == len(rows), f"Duplicate key: {key}"
    return result


def parse_value(field, value):
    if not value:
        return None
    if field in DATE_FIELDS:
        return datetime.fromisoformat(value)
    if field.endswith("_at"):
        return datetime.fromisoformat(value).replace(tzinfo=None)
    try:
        return float(value)
    except ValueError:
        return value


def verify_xlsx(path, tables, totals, last_day):
    from openpyxl import load_workbook

    with ZipFile(path) as archive:
        assert archive.testzip() is None
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        native_headers = []
        for name in archive.namelist():
            if name.startswith("xl/tables/") and name.endswith(".xml"):
                node = ElementTree.fromstring(archive.read(name))
                native_headers.append(tuple(field.get("name") for field in node.findall("s:tableColumns/s:tableColumn", ns)))
        assert sorted(native_headers) == sorted(tuple(rows[0]) for rows in tables.values())
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        assert book.sheetnames == ["Сводка", *SHEETS.values()]
        for filename, name in SHEETS.items():
            expected = tables[filename]
            headers = tuple(expected[0])
            sheet = book[name]
            actual_rows = sheet.iter_rows(min_row=5, min_col=2, max_col=1 + len(headers), values_only=True)
            assert next(actual_rows) == headers, name
            for n, (actual, csv_row) in enumerate(zip_longest(actual_rows, expected), start=6):
                assert actual is not None and csv_row is not None, (name, n, "row count")
                for field, cell in zip(headers, actual, strict=True):
                    reference = parse_value(field, csv_row[field])
                    matches = (isinstance(cell, (int, float)) and math.isclose(cell, reference, abs_tol=1e-10)
                               if isinstance(reference, float) else cell == reference)
                    assert matches, (name, n, field, cell, reference)
        summary = book["Сводка"]
        keys = ("placed_qty", "received_qty", "sold_qty", "wasted_qty", "closing_stock_qty",
                "closing_in_transit_qty", "potential_demand_qty", "unmet_demand_qty")
        for row, key in enumerate(keys, start=6):
            assert summary[f"C{row}"].value == totals[key], (key, summary[f"C{row}"].value)
        assert math.isclose(summary["C14"].value, totals["unmet_demand_qty"] / totals["potential_demand_qty"])
        assert summary["C15"].value == summary["C16"].value == 0
        assert summary["F7"].value == last_day
    finally:
        book.close()


def verify(root, source, skip_workbook):
    rules = read_json(ROOT / "assumptions.json")
    zone = ZoneInfo(rules["timezone"])
    config = read_json(source / "baseline_v1/calibration_config.json")
    external_config = read_json(source / "inputs/external_model_config.json")
    calendar = runpy.run_path(str(source / "baseline_v1/generate_surf.py"))["calendar"]
    start, end = date.fromisoformat(config["start"]), date.fromisoformat(config["end"])
    dates = [start + n * DAY for n in range((end - start).days + 1)]
    tables = {name: read_csv(root / name) for name in CSV_FILES}
    sku = index(tables["Product_Dictionary.csv"], "sku_id")
    daily = index(tables["daily.csv"], "date", "sku_id")
    truth = index(tables["simulation_truth.csv"], "date", "sku_id")
    external = index(tables["External_Factors.csv"], "date")
    keys = {(day.isoformat(), item) for day in dates for (item,) in sku}
    assert len(sku) == 25 and set(daily) == set(truth) == keys
    assert set(external) == {(day.isoformat(),) for day in dates}
    assert dated_quantity(tables["simulation_truth.csv"], "potential_demand_qty") == dated_quantity(
        read_csv(source / "latent_trace.csv"), "updated_potential_demand")

    orders = index(tables["orders.csv"], "order_id")
    receipts = index(tables["receipts.csv"], "order_id")
    batches = index(tables["batches.csv"], "order_id")
    index(tables["receipts.csv"], "receipt_id")
    index(tables["batches.csv"], "batch_id")
    assert set(receipts) == set(batches) <= set(orders)
    placed = defaultdict(int)
    scheduled = defaultdict(int)
    received_at = {}
    monday_orders = weekend_orders = 0
    for order_key, row in orders.items():
        ordered_at = datetime.fromisoformat(row["ordered_at"])
        arrival_at = datetime.fromisoformat(row["scheduled_receipt_at"])
        d, a = ordered_at.date(), arrival_at.date()
        item, quantity = row["sku_id"], int(row["ordered_qty"])
        assert (item,) in sku and quantity > 0 and start <= d <= end
        assert a == d + 2 * DAY and ordered_at == datetime.combine(d, time(23), zone)
        assert arrival_at == datetime.combine(a, time(rules["receipt_hour"]), zone) and arrival_at.hour < 12
        assert arrival_at.utcoffset() == ordered_at.utcoffset() == timedelta(hours=3)
        monday_orders += d.weekday() == 0 and a.weekday() == 2
        weekend_orders += d.weekday() >= 5 and a.weekday() < 5
        placed[d, item] += quantity
        scheduled[a, item] += quantity
        assert int(row["outside_observation_window"]) == (a > end)
        if a > end:
            assert order_key not in receipts
            continue
        receipt, batch = receipts[order_key], batches[order_key]
        assert (a, item) not in received_at
        received_at[a, item] = order_key
        assert receipt["received_at"] == batch["received_at"] == row["scheduled_receipt_at"]
        assert receipt["sku_id"] == batch["sku_id"] == item and receipt["batch_id"] == batch["batch_id"]
        assert int(receipt["received_qty"]) == int(batch["received_qty"]) == quantity
        life = int(sku[item,]["shelf_life_days"])
        expiry = datetime.combine(a + (life - 1) * DAY, time(23), zone)
        assert datetime.fromisoformat(batch["expires_at"]) == expiry
    index(tables["orders.csv"], "ordered_at", "sku_id")
    assert monday_orders and weekend_orders

    for (item,), product in sku.items():
        fifo = deque()
        balances = defaultdict(lambda: [0, 0, 0, 0])
        closing = transit = 0
        for day in dates:
            key = day.isoformat(), item
            row, demand_row = daily[key], truth[key]
            assert row["product_name"] == product["product_name"] and row["category"] == product["category"]
            demand = int(demand_row["potential_demand_qty"])
            pre = int(demand_row["demand_before_arrival_qty"])
            post = int(demand_row["demand_after_arrival_qty"])
            assert min(pre, post) >= 0 and pre + post == demand
            batch_key = received_at.get((day, item))
            qty_in = scheduled[day, item]
            inbound = placed[day, item]
            assert int(row["opening_stock_qty"]) == closing
            assert int(row["received_qty"]) == qty_in and int(row["placed_qty"]) == inbound
            for after_arrival, need, sales_col in ((False, pre, "sold_before_arrival_qty"),
                                                  (True, post, "sold_after_arrival_qty")):
                if after_arrival and batch_key:
                    fifo.append((batch_key, day))
                    balances[batch_key][3] = qty_in
                left = need
                for code, received_day in fifo:
                    entry = balances[code]
                    sold = min(entry[3], left)
                    entry[3] -= sold
                    entry[(day - received_day).days] += sold
                    left -= sold
                assert int(row[sales_col]) == need - left, (item, day, sales_col)
            spent = 0
            while fifo and datetime.fromisoformat(batches[fifo[0][0]]["expires_at"]).date() <= day:
                expired, _ = fifo.popleft()
                entry = balances[expired]
                spent += entry[3]
                entry[2], entry[3] = entry[3], 0
            sold = int(row["sold_before_arrival_qty"]) + int(row["sold_after_arrival_qty"])
            closing = sum(balances[code][3] for code, _ in fifo)
            transit += inbound - qty_in
            assert int(row["sold_qty"]) == sold and int(demand_row["unmet_demand_qty"]) == demand - sold >= 0
            assert int(row["wasted_qty"]) == spent and int(row["closing_stock_qty"]) == closing
            assert int(row["opening_stock_qty"]) + qty_in - sold - spent == closing
            assert int(row["closing_in_transit_qty"]) == transit >= 0
        for code, values in balances.items():
            batch = batches[code]
            exported = [int(batch[f]) for f in ("sold_day_0_qty", "sold_day_1_qty", "wasted_qty", "closing_stock_qty")]
            assert values == exported and sum(values) == int(batch["received_qty"])

    features = index(tables["features_d2.csv"], "as_of_date", "sku_id")
    assert set(features) == {(day.isoformat(), item) for day in dates[:-2] for (item,) in sku}
    feature_fields = (
        "as_of_date", "as_of_at", "target_date", "sku_id", "closing_stock_as_of_qty", "sold_as_of_qty",
        "sold_7_days_before_as_of_qty", "known_receipt_d1_qty", "target_weekday", "target_month",
        "target_is_day_off", "target_is_holiday", "target_long_weekend", "target_tourism_season_prior",
        "target_nearby_announced_events", "target_announced_road_closure", "target_announced_metro_restriction",
    )
    assert tuple(next(iter(features.values()))) == feature_fields
    source_events = read_csv(source / "Event_Facts.csv")
    for (as_of, item), row in features.items():
        d, target_day = date.fromisoformat(as_of), date.fromisoformat(row["target_date"])
        target = row["target_date"]
        assert target_day == d + 2 * DAY
        assert datetime.fromisoformat(row["as_of_at"]) == datetime.combine(d, time(23), zone)
        assert row["closing_stock_as_of_qty"] == daily[as_of, item]["closing_stock_qty"]
        assert row["sold_as_of_qty"] == daily[as_of, item]["sold_qty"]
        prior = (d - 7 * DAY).isoformat()
        assert row["sold_7_days_before_as_of_qty"] == daily.get((prior, item), {}).get("sold_qty", "")
        # A receipt on D+1 must be from the order placed on D−1.
        assert int(row["known_receipt_d1_qty"]) == placed[d - DAY, item] == scheduled[d + DAY, item]
        assert int(row["target_weekday"]) == target_day.weekday() and int(row["target_month"]) == target_day.month
        assert int(row["target_is_day_off"]) == calendar(target_day)["is_day_off"]
        assert int(row["target_is_holiday"]) == calendar(target_day)["is_holiday"]
        assert row["target_long_weekend"] == external[target,]["is_long_weekend"]
        assert float(row["target_tourism_season_prior"]) == external_config["tourist_month_index"][target_day.month - 1]
        known = [r for r in source_events if r["included_in_model"] == "1" and r["announced_date"]
                 and r["announced_date"] < as_of and r["start_date"] <= target <= r["end_date"]]
        nearby = [r for r in known if int(r["distance_m"]) <= 1500]
        assert int(row["target_nearby_announced_events"]) == len(nearby)
        assert bool(int(row["target_announced_road_closure"])) == any(r["road_closure_flag"] == "1" for r in nearby)
        assert bool(int(row["target_announced_metro_restriction"])) == any(r["metro_exit_restriction_flag"] == "1" for r in known)

    totals = {k: sum(int(r[k]) for r in daily.values()) for k in (
        "placed_qty", "received_qty", "sold_before_arrival_qty", "sold_after_arrival_qty", "sold_qty", "wasted_qty")}
    totals.update({k: sum(int(daily[end.isoformat(), item][k]) for (item,) in sku)
                   for k in ("closing_stock_qty", "closing_in_transit_qty")})
    totals.update({k: sum(int(r[k]) for r in truth.values()) for k in ("potential_demand_qty", "unmet_demand_qty")})
    assert totals["placed_qty"] - totals["received_qty"] == totals["closing_in_transit_qty"]
    assert totals["received_qty"] - totals["sold_qty"] - totals["wasted_qty"] == totals["closing_stock_qty"]
    with TemporaryDirectory(prefix="surf-d2-verify-") as temp:
        test = Path(temp)
        regenerate(source, test)
        csv_hashes = {name: sha256(root / name) for name in CSV_FILES}
        assert csv_hashes == {name: sha256(test / name) for name in CSV_FILES}
    result = dict(
        passed=True, sku_count=len(sku), dates=len(dates), daily_rows=len(daily), feature_rows=len(features),
        orders=len(orders), receipts=len(receipts), batches=len(batches), monday_to_wednesday_orders=monday_orders,
        weekend_to_workweek_orders=weekend_orders, orders_outside_window=len(orders) - len(receipts),
        checks=["full_calendar_and_unique_keys", "v3_latent_demand_preserved", "order_to_receipt_D_plus_2_before_noon",
                "order_pipeline_and_period_edges", "independent_FIFO_before_and_after_receipt", "batch_expiry_and_balance",
                "daily_stock_balance_and_sales_bounds", "features_available_as_of_order", "csv_regeneration_byte_exact"],
        totals=totals, csv_hashes=csv_hashes,
    )
    if not skip_workbook:
        verify_xlsx(root / WORKBOOK, tables, totals, datetime.combine(end, time()))
        result["checks"].append("xlsx_all_data_tables_and_summary_match_csv")
        result["xlsx_sha256"] = sha256(root / WORKBOOK)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--csv-only", action="store_true")
    args = parser.parse_args()
    result = verify(args.root, args.source, args.csv_only)
    print(json.dumps(result, indent=2, ensure_ascii=False))
