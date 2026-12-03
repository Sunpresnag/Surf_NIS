"""Apply the financial calculator to the verified 2025 simulation volumes."""

import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path

from calculate import calculate


HERE = Path(__file__).resolve().parent
VOLUMES = HERE.parent / "surf_seasons_d2_procurement" / "finance_volumes.csv"
FIELDS = {
    "opening": "opening_stock_qty", "received": "received_qty", "sold": "sold_qty",
    "wasted": "wasted_qty", "closing": "closing_stock_qty", "unmet": "unmet_demand_qty",
}
POLICIES = ("baseline", "recommendation")


def load_volumes(path, comparison="recommendation"):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if comparison == "baseline":
        raise ValueError("The candidate must differ from the baseline policy")
    if comparison != "recommendation":
        rows = [r for r in rows if r["policy"] in ("baseline", comparison)]
        for row in rows:
            if row["policy"] == comparison:
                row["policy"] = "recommendation"
    if not rows or {r["policy"] for r in rows} != set(POLICIES):
        raise ValueError("Both simulated policies are required")
    periods = {(r["date_from"], r["date_to"]) for r in rows}
    if len(periods) != 1:
        raise ValueError("Physical volumes must cover a common period")
    start, end = periods.pop()
    return {
        "date_from": start, "date_to": end, "volume_source": f"{path.name} (baseline, {comparison})",
        **{policy: {"items": [{"sku_id": r["sku_id"], **{output: int(r[origin])
                                                       for output, origin in FIELDS.items()}}
                               for r in rows if r["policy"] == policy]} for policy in POLICIES},
    }


def inputs(volumes, settings):
    return {**volumes, **{name: settings[name] for name in ("rates", "status", "price_source", "cost_source")},
            **{p: {**volumes[p], **{cost: settings[p][cost] for cost in ("operating_cost", "setup_cost")}}
               for p in POLICIES}}


def sensitivity(volumes):
    skus = [r["sku_id"] for r in volumes["baseline"]["items"]]
    results = []
    for price in (120, 150, 200):
        cost = 100
        settings = {
            "status": "Условная чувствительность",
            "price_source": "Условные цены 120/150/200 ₽, закупка 100 ₽",
            "cost_source": "Дополнительные затраты на решение и утилизацию приняты равными нулю для чувствительности",
            "rates": {sku: {"sale_price": price, "purchase_price": cost, "disposal_rate": 0} for sku in skus},
            **{p: {"operating_cost": 0, "setup_cost": 0} for p in POLICIES},
        }
        result = calculate(inputs(volumes, settings))
        for policy, metrics in result.items():
            results.append({"date_from": volumes["date_from"], "date_to": volumes["date_to"],
                            "status": settings["status"], "policy": policy, "sale_price": price,
                            "purchase_price": cost, "disposal_rate": 0, **metrics})
    return results


def template(volumes):
    return {
        "status": "",
        "price_source": "",
        "cost_source": "",
        "rates": {r["sku_id"]: {"sale_price": None, "purchase_price": None, "disposal_rate": None}
                  for r in volumes["baseline"]["items"]},
        **{p: {"operating_cost": None, "setup_cost": None} for p in POLICIES},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--volumes", type=Path, default=VOLUMES)
    parser.add_argument("--comparison-policy", default="recommendation",
                        help="Name of the candidate policy in a multi-policy CSV")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rates", type=Path, help="JSON with sources, SKU rates and costs by policy")
    mode.add_argument("--template", action="store_true", help="Print an empty rates template with every simulated SKU")
    parser.add_argument("--output", type=Path, default=HERE / "sensitivity.csv")
    args = parser.parse_args()
    volumes = load_volumes(args.volumes, args.comparison_policy)
    if args.rates:
        settings = json.loads(args.rates.read_text(), parse_float=Decimal)
        print(json.dumps(calculate(inputs(volumes, settings)), ensure_ascii=False, indent=2, default=str))
    elif args.template:
        print(json.dumps(template(volumes), ensure_ascii=False, indent=2))
    else:
        rows = sensitivity(volumes)
        with args.output.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
