"""Load the archived first procurement demo into the IAS audit trail."""

import csv
import hashlib
import json

from storage import DEFAULT_DB, HERE, ROOT, DataError, describe, record_run, snapshot

PROCUREMENT = HERE.parent / "surf_seasons_d2_procurement"
MODELS = HERE.parent / "surf_seasons_d2_models"


def artifact(path):
    return {"path": str(path.relative_to(ROOT)), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def record_demo(path=DEFAULT_DB):
    release = describe(path)
    version = release["active_release"]
    if version is None:
        raise DataError("Сначала импортируйте проверенный выпуск D+2.")
    source = PROCUREMENT / "demo_recommendation.csv"
    manifest_path = MODELS / "run_manifest.json"
    audit_path = PROCUREMENT / "verification.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    files = {
        "demo_csv": source, "demo_code": PROCUREMENT / "demo.py",
        "model_manifest": manifest_path, "forecast_code": MODELS / "run_forecast.py",
        "procurement_audit": audit_path, "replay_code": PROCUREMENT / "run_procurement.py",
        "recommendation_code": PROCUREMENT / "recommend_order.py",
    }
    artifacts = {key: artifact(file) for key, file in files.items()}
    source_hashes = {row["source"]: row["sha256"] for row in release["sources"]}
    compatible_inputs = all(source_hashes.get(name) == sha for name, sha in manifest["input_hashes"].items())
    compatible_code = (artifacts["model_manifest"]["sha256"] == audit["forecast_manifest_sha256"] and
                       artifacts["replay_code"]["sha256"] == audit["source_code_sha256"] and
                       artifacts["recommendation_code"]["sha256"] == audit["recommendation_code_sha256"] and
                       artifacts["forecast_code"]["sha256"] == manifest["source_sha256"])
    if not audit["passed"] or not compatible_inputs or not compatible_code:
        raise DataError("Архив DEMO не соответствует входам или контрольным суммам исходного прогона.")
    with source.open(encoding="utf-8-sig", newline="") as file:
        source_rows = list(csv.DictReader(file))
    day = "2024-12-30"
    context = snapshot(day, path=path, release_id=version)
    features = {row["sku_id"]: row for row in context["features"]}
    forecasts, recommendations = {}, []
    for row in source_rows:
        sku = row["sku_id"]
        inputs = features.get(sku)
        if (sku in forecasts or inputs is None or row["as_of_at"] != context["as_of_at"] or
                row["target_date"] != context["target_date"] or
                int(row["closing_stock_as_of_qty"]) != inputs["closing_stock_as_of_qty"] or
                int(row["known_receipt_d1_qty"]) != inputs["known_receipt_d1_qty"]):
            raise DataError(f"Архив DEMO и срез SQLite расходятся для {sku}.")
        raw_forecast, raw_qty = row["forecast_sales_qty"], row["recommended_order_qty"]
        forecasts[sku] = float(raw_forecast) if raw_forecast else None
        recommendations.append({"sku_id": sku, "recommended_order_qty": int(raw_qty) if raw_qty else None,
                                "receipt_if_ordered_at": row["receipt_if_ordered_at"], "status": row["status"]})
    if len(forecasts) != 21:
        raise DataError("Архив DEMO должен содержать 21 SKU.")
    run_id = record_run(version, day, "d2-first/" + audit["selected_method"], forecasts, path=path,
                        policy_version="d2-first/" + artifacts["recommendation_code"]["sha256"],
                        recommendations=recommendations,
                        parameters={"mode": "archived_demo", "model": manifest["boosting"],
                                    "early_sales_share_2024": audit["early_sales_share_2024"]},
                        artifacts=artifacts, run_id=f"demo-2024-12-30-{version[:16]}")
    return {"run_id": run_id, "sku_count": len(forecasts)}
