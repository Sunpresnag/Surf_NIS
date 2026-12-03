"""Generate a manager's recommendation table for the first D+2 decision."""

import argparse
from datetime import datetime
from pathlib import Path

from recommend_order import DAY, recommend
from run_procurement import FIRST_ORDER, HERE, LATE_SKU, PLACEMENT, RECEIPT, ForecastPolicy, initial_state, pristine_inputs
import pandas as pd


STATUS = {
    "recommended": "Количество рассчитано",
    "zero_order": "Заказ не требуется",
    "not_admitted": "Позиция ещё не допущена к заказу",
    "missing_stock_snapshot": "Требуется снимок пригодного остатка",
}


def run(output, missing_stock_sku, override, reason):
    daily, features, main_skus, tables, manifest, catalog = pristine_inputs()
    scope = sorted([*main_skus, LATE_SKU])
    lots, pending = initial_state(tables, scope)
    policy = ForecastPolicy(daily, features, main_skus, manifest)
    orders = policy.orders(FIRST_ORDER, lots, pending, catalog, scope)
    if missing_stock_sku and missing_stock_sku not in main_skus:
        raise ValueError("Choose an admitted SKU for the missing-stock control")
    if override is not None:
        sku, quantity = override
        if sku not in main_skus or sku == missing_stock_sku or quantity < 0 or not reason:
            raise ValueError("Enter an admitted SKU, a nonnegative amount and a reason for the correction")

    tomorrow, target = FIRST_ORDER + DAY, FIRST_ORDER + 2 * DAY
    rows = []
    for sku in scope:
        order = orders[sku]
        status, quantity = order["status"], order["quantity"]
        if sku == missing_stock_sku:
            missing = recommend(FIRST_ORDER, int(catalog.loc[sku, "shelf_life_days"]), None, {}, None)
            status, quantity = missing.status, missing.quantity
        chosen = override[1] if override is not None and sku == override[0] else None
        reason_text = reason if chosen is not None else None
        delivery = pending.get(tomorrow, {}).get(sku)
        rows.append({
            "as_of_at": datetime.combine(FIRST_ORDER, PLACEMENT).isoformat(),
            "target_date": target.isoformat(),
            "receipt_if_ordered_at": datetime.combine(target, RECEIPT).isoformat(),
            "sku_id": sku, "product_name": catalog.loc[sku, "product_name"],
            "forecast_sales_qty": order["forecast_sales_qty"],
            "closing_stock_as_of_qty": sum(lot.remaining for lot in lots[sku]) if sku != missing_stock_sku else None,
            "known_receipt_d1_qty": delivery.quantity if delivery else 0,
            "recommended_order_qty": quantity, "manager_order_qty": chosen,
            "status": STATUS[status], "manager_reason": reason_text,
        })
    data = pd.DataFrame(rows)
    for column in ("closing_stock_as_of_qty", "recommended_order_qty", "manager_order_qty"):
        data[column] = data[column].astype("Int64")
    data.to_csv(output, encoding="utf-8-sig", index=False)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "demo_recommendation.csv")
    parser.add_argument("--missing-stock-sku")
    parser.add_argument("--manager-order", nargs=2, metavar=("SKU", "QTY"))
    parser.add_argument("--reason")
    args = parser.parse_args()
    override = (args.manager_order[0], int(args.manager_order[1])) if args.manager_order else None
    table = run(args.output, args.missing_stock_sku, override, args.reason)
    print(f"{len(table)} SKU. Результат сохранён в {args.output}.")
