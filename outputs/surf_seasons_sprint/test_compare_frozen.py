"""Regression checks for availability and partial weather archive comparisons."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from compare_frozen import (
    ARCHIVE_METHODS, TRAIN_END, WEATHER, archived_weather, compare_archived_weather,
    load_context, sales_design, select_settings,
)


class WeatherArchiveTests(unittest.TestCase):
    def test_uses_the_latest_available_issue_and_local_target_date(self):
        rows = pd.DataFrame({
            "valid_at": ["2025-01-01T21:00:00Z"] * 3,
            "issued_at": ["2024-12-31T16:00:00Z", "2024-12-31T19:00:00Z", "2024-12-31T19:30:00Z"],
            "available_at": ["2024-12-31T17:00:00Z", "2024-12-31T20:00:00Z", "2024-12-31T20:00:01Z"],
            "source": ["fixture"] * 3,
            **dict.fromkeys(WEATHER, [1, 2, 999]),
        })
        with TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            rows.to_csv(path, index=False)
            archive, source = archived_weather(path)
        self.assertEqual(source, "fixture")
        self.assertEqual(list(archive.index), [pd.Timestamp("2025-01-02")])
        self.assertEqual(archive.iloc[0][WEATHER[0]], 2)
        self.assertEqual(archive.iloc[0]["available_at"], pd.Timestamp("2024-12-31T20:00:00Z"))

    def test_partial_archive_uses_the_same_keys_as_proxy(self):
        daily, features, _, scope, external, _ = load_context()
        panel, designs, _, _, _ = sales_design(daily, features, scope, external)
        settings, _ = select_settings(panel, designs)
        selected = pd.to_datetime(["2024-07-01", "2024-07-03", "2024-08-01", "2024-08-03", "2024-09-01",
                                   "2024-09-03", "2024-10-01", "2024-10-03",
                                   "2025-02-01", "2025-07-01"])
        records = []
        for day in selected:
            cutoff = ((day - pd.Timedelta(days=2)).tz_localize("Europe/Moscow") + pd.Timedelta(hours=23))
            row_idx = panel.index[panel["target_date"].eq(day)][0]
            proxy = designs["boost_weather"][row_idx, -len(WEATHER):]
            record = {
                "valid_at": day.tz_localize("Europe/Moscow").isoformat(),
                "issued_at": (cutoff - pd.Timedelta(hours=1)).isoformat(),
                "available_at": cutoff.isoformat(), "source": "fixture", **dict(zip(WEATHER, proxy, strict=True)),
            }
            records.append(record)
            records.append({
                **record, "available_at": (cutoff + pd.Timedelta(seconds=1)).isoformat(),
                "issued_at": cutoff.isoformat(), **dict.fromkeys(WEATHER, 999),
            })
        with TemporaryDirectory() as directory:
            path = Path(directory) / "weather.csv"
            pd.DataFrame(records).to_csv(path, index=False)
            future_rows = panel[panel["target_date"].gt(TRAIN_END)]
            info, tables = compare_archived_weather(path, future_rows, panel, designs, settings, daily, scope)
        self.assertEqual(info["status"], "evaluated")
        self.assertEqual((info["train_pairs"], info["test_pairs"]), (160, 40))
        predictions = tables["weather_archive_2025"]
        self.assertEqual(len(predictions), 40)
        self.assertEqual(set(predictions["target_date"]), set(selected[-2:]))
        self.assertEqual(set(tables["weather_archive_metrics"]["model"]), set(ARCHIVE_METHODS))
        pd.testing.assert_series_equal(predictions["proxy_same_rows"], predictions["archive_same_rows"],
                                       check_names=False)


if __name__ == "__main__":
    unittest.main()
