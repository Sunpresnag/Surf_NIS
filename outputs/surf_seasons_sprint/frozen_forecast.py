"""Refit the registered GLM and boosting candidates once, using 2024 labels only."""

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "surf_seasons_d2_models"))

from run_forecast import (
    BOOSTING, GLM, TEST_START, TEST_END, check_inputs, design_matrix, feature_panel,
    fit_predict, forecast_records, load_release, metric_records, validate_forecasts,
)
import numpy as np
import pandas as pd

TRAIN_THROUGH = pd.Timestamp("2024-12-30")


def predict(panel):
    train_count = int(panel["target_date"].le(TRAIN_THROUGH).sum())
    rows = np.flatnonzero(panel["target_date"].between(TEST_START, TEST_END))
    if not panel["target_date"].iloc[:train_count].le(TRAIN_THROUGH).all():
        raise ValueError("Training rows must precede every test row")
    base, extra, _ = design_matrix(panel)
    forecasts = fit_predict(base, extra, panel["sold_qty"].to_numpy(), train_count, rows)
    return rows, forecasts, train_count


def run(output):
    daily, features, facts, scope, hashes = load_release()
    panel = feature_panel(daily, features, scope)
    check_inputs(daily, features, facts, scope, panel)
    rows, forecasts, train_count = predict(panel)
    predictions = forecast_records(panel, rows, forecasts, "2025_frozen_2024")
    validate_forecasts(predictions, panel, panel.index.isin(rows), 7300)

    # Perturb held-out labels while keeping the as-of feature matrix unchanged.
    # The raw-history checks above separately verify lag and announcement timing.
    changed = panel.copy()
    changed.loc[changed["target_date"].gt(TRAIN_THROUGH), "sold_qty"] += 1000
    _, perturbed, _ = predict(changed)
    for model, prediction in forecasts.items():
        np.testing.assert_array_equal(prediction, perturbed[model])

    output.mkdir(parents=True, exist_ok=True)
    predictions.to_csv(output / "frozen_predictions.csv", index=False)
    metrics = metric_records(predictions)
    metrics.to_csv(output / "frozen_metrics.csv", index=False)
    proof = {
        "training_target_from": panel["target_date"].iloc[0].date().isoformat(),
        "training_target_through": TRAIN_THROUGH.date().isoformat(),
        "training_rows": train_count,
        "rows_per_method_2025": len(rows),
        "fit_once_per_trainable_method": True,
        "daily_features_use_closed_history": True,
        "held_out_label_perturbation_passed": True,
        "sales_target": "sold_qty",
        "period_previously_used": True,
        "boosting_settings": BOOSTING,
        "poisson_settings": GLM,
        "input_sha256": hashes,
    }
    (output / "frozen_forecast.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(metrics.loc[metrics["group"].eq("all"), ["model", "n", "mae", "wape", "bias"]].to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)
