#!/usr/bin/env python3
"""Calculate a scenario comparison for the NIS financial model."""
import argparse
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


def nonnegative(value, label):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"{label}: a number is required") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{label}: use a finite nonnegative value")
    return amount


def quantity(record, field):
    amount = nonnegative(record[field], field)
    if amount != amount.to_integral_value():
        raise ValueError(f"{field}: use whole units")
    return amount


def calculate(data):
    if date.fromisoformat(data["date_from"]) > date.fromisoformat(data["date_to"]):
        raise ValueError("date_from must precede or equal date_to")
    for key in ("volume_source", "price_source", "cost_source", "status"):
        if not data[key].strip():
            raise ValueError(f"{key}: a source or status is required")
    totals = {}
    comparable_input = None
    keys = ("revenue", "received_cost", "depletion_cost", "waste_value",
            "disposal_cost", "unmet_margin")
    for policy in ("baseline", "recommendation"):
        record = data[policy]
        result = dict.fromkeys(keys, Decimal(0))
        opening_and_demand = {}
        for row in record["items"]:
            sku = row["sku_id"]
            if not sku or sku in opening_and_demand:
                raise ValueError(f"{policy}: missing or repeated SKU {sku!r}")
            opening, received, sold, wasted, closing, unmet = (
                quantity(row, field) for field in
                ("opening", "received", "sold", "wasted", "closing", "unmet")
            )
            if opening + received != sold + wasted + closing:
                raise ValueError(f"{policy}, {sku}: stock balance failed")
            opening_and_demand[sku] = (opening, sold + unmet)
            rates = data["rates"][sku]
            price, cost, disposal = (
                nonnegative(rates[field], f"{sku}, {field}") for field in
                ("sale_price", "purchase_price", "disposal_rate")
            )
            result["revenue"] += sold * price
            result["received_cost"] += received * cost
            result["depletion_cost"] += (opening + received - closing) * cost
            result["waste_value"] += wasted * cost
            result["disposal_cost"] += wasted * disposal
            result["unmet_margin"] += unmet * (price - cost)
        if not opening_and_demand:
            raise ValueError(f"{policy}: at least one SKU is required")
        if comparable_input is not None and opening_and_demand != comparable_input:
            raise ValueError("SKU, opening stock and total demand must match per SKU")
        comparable_input = opening_and_demand
        operating = nonnegative(record["operating_cost"], f"{policy}, operating_cost")
        setup = nonnegative(record["setup_cost"], f"{policy}, setup_cost")
        result["operating_cost"] = operating
        result["setup_cost"] = setup
        result["operating_result"] = (result["revenue"] - result["depletion_cost"]
                                      - result["disposal_cost"] - operating)
        result["net_result"] = result["operating_result"] - setup
        totals[policy] = result
    totals["difference"] = {metric: totals["recommendation"][metric] - value
                            for metric, value in totals["baseline"].items()}
    return totals


def example(template=False):
    def policy(received, sold, wasted, closing, unmet, operating, setup):
        return {
            "items": [{
                "sku_id": "EXAMPLE", "opening": 2, "received": received,
                "sold": sold, "wasted": wasted, "closing": closing, "unmet": unmet,
            }],
            "operating_cost": operating, "setup_cost": setup,
        }
    data = {
        "date_from": "2025-01-01", "date_to": "2025-01-31",
        "volume_source": "Ручной контрольный пример §3.4.1",
        "price_source": "Условные цены контрольного примера",
        "cost_source": "Условные расходы контрольного примера",
        "status": "Учебный пример",
        "rates": {"EXAMPLE": {"sale_price": 300, "purchase_price": 180, "disposal_rate": 10}},
        "baseline": policy(10, 8, 3, 1, 4, 0, 0),
        "recommendation": policy(9, 10, 1, 0, 2, 50, 200),
    }
    if template:
        for key in ("date_from", "date_to", "volume_source", "price_source", "cost_source", "status"):
            data[key] = ""
        data["rates"]["EXAMPLE"] = dict.fromkeys(data["rates"]["EXAMPLE"])
        for name in ("baseline", "recommendation"):
            record = data[name]
            record["operating_cost"] = record["setup_cost"] = None
            item = record["items"][0]
            record["items"] = [{field: "EXAMPLE" if field == "sku_id" else None for field in item}]
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("file", type=Path, nargs="?")
    inputs.add_argument("--example", action="store_true")
    inputs.add_argument("--template", action="store_true")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_text(), parse_float=Decimal) if args.file else example(args.template)
        if args.template:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        totals = calculate(data)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"Входные данные: {error}\n")
    context = {key: data[key] for key in
               ("date_from", "date_to", "status", "volume_source", "price_source", "cost_source")}
    print(json.dumps(context | totals, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
