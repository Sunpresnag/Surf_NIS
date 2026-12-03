"""Regression checks for the forecast CSV consumed by ordering."""

import csv
from datetime import date
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import export_forecast

DAY = date(2025, 7, 7)


class ExportTests(unittest.TestCase):
    def test_export_matches_reference(self):
        with TemporaryDirectory() as temp:
            output = Path(temp) / "order.csv"
            export_forecast.export(DAY, None, output)
            self.assertEqual(output.read_bytes(),
                             (export_forecast.HERE / "forecast_for_prototype.csv").read_bytes())

    def test_duplicate_sku_leaves_previous_file_untouched(self):
        original = export_forecast.HERE
        with TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / original.name
            folder.mkdir()
            model_dir = root / "surf_seasons_d2_models"
            model_dir.mkdir()
            copy2(original / "verification.json", folder)
            copy2(original.parent / model_dir.name / "run_manifest.json", model_dir)
            with (original / "predictions.csv").open(newline="") as handle:
                reader = csv.DictReader(handle)
                rows = [row for row in reader if row["as_of_date"] == DAY.isoformat()]
            self.assertGreater(len(rows), 1)
            rows[1]["sku_id"] = rows[0]["sku_id"]
            with (folder / "predictions.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=reader.fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            output = root / "order.csv"
            output.write_text("Previous verified export\n")
            with patch.object(export_forecast, "HERE", folder):
                with self.assertRaisesRegex(ValueError, "one forecast per evaluated SKU"):
                    export_forecast.export(DAY, None, output)
            self.assertEqual(output.read_text(), "Previous verified export\n")


if __name__ == "__main__":
    unittest.main()
