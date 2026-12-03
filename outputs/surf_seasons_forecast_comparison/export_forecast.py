"""Export one decision date in the format consumed by the ordering prototype."""

import argparse
import csv
from datetime import date
import json
from math import isfinite
from pathlib import Path


HERE = Path(__file__).resolve().parent
DIAGNOSTIC = "diagnostic_realized_weather"


def export(as_of, selected, output):
    manifest = json.loads((HERE / "verification.json").read_text())
    model = selected or manifest["selected_2024_overall"]
    if model not in manifest["models"] or model == DIAGNOSTIC:
        raise ValueError("Select a model with inputs available by the order cutoff")
    columns = ["as_of_at", "target_date", "sku_id", "forecast_sales_qty"]
    with (HERE / "predictions.csv").open(newline="") as stream:
        records = [{"as_of_at": row["as_of_at"], "target_date": row["target_date"], "sku_id": row["sku_id"],
                    "forecast_sales_qty": row[model]}
                   for row in csv.DictReader(stream) if row["as_of_date"] == as_of.isoformat()]
    training = json.loads((HERE.parent / "surf_seasons_d2_models" / "run_manifest.json").read_text())
    expected_skus = set(training["sku_ids"])
    actual_skus = {row["sku_id"] for row in records}
    if len(records) != len(actual_skus) or actual_skus != expected_skus:
        raise ValueError("Decision date must have one forecast per evaluated SKU")
    if any(not isfinite(float(row["forecast_sales_qty"])) or float(row["forecast_sales_qty"]) < 0
           for row in records):
        raise ValueError("Forecast quantities must be finite and non-negative")
    with output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns + ["model_version"])
        writer.writeheader()
        writer.writerows({**row, "model_version": f"d2-comparison-v2/{model}"} for row in records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2025, 7, 7))
    parser.add_argument("--model", help="Default: method selected by 2024 MAE")
    parser.add_argument("--output", type=Path, default=HERE / "forecast_for_prototype.csv")
    args = parser.parse_args()
    export(args.as_of, args.model, args.output)
