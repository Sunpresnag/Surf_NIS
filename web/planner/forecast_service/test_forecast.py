"""Checks for point-in-time training and the actual HTTP model worker."""

from datetime import date, timedelta
from http.client import HTTPConnection
import json
from threading import Thread
import unittest

from engine import MIN_TRAINING, features, forecast, parse_upload
from server import ForecastServer, MAX_BODY


def sale(day, sku="A", quantity=3, lag=0):
    return {"date": day.isoformat(), "sku": sku, "quantity": quantity,
            "available_at": f"{day + timedelta(days=lag)}T20:00:00Z"}


def upload(days, quantity=3):
    start = date(2025, 1, 1)
    rows = [sale(start + timedelta(days=offset), quantity=quantity) for offset in range(days)]
    return {"cutoff": rows[-1]["date"], "rows": rows}


class ForecastTests(unittest.TestCase):
    def test_real_model_uses_uploaded_quantities(self):
        low = forecast(upload(140, quantity=3))
        high = forecast(upload(140, quantity=11))
        self.assertEqual(low["training_rows"], 111)
        self.assertEqual(low["target"], "2025-05-22")
        self.assertEqual(low["predictions"], [{"sku": "A", "forecast": 3.0, "status": "ok"}])
        self.assertEqual(high["predictions"], [{"sku": "A", "forecast": 11.0, "status": "ok"}])

    def test_future_and_unavailable_sales_do_not_change_forecast(self):
        data = upload(140)
        cutoff = date.fromisoformat(data["cutoff"])
        baseline = forecast(data)
        edited = {**data, "rows": [*data["rows"], sale(cutoff + timedelta(days=1), quantity=999),
                                  sale(cutoff, sku="FUTURE_ONLY", quantity=1000, lag=1)]}
        self.assertEqual(forecast(edited), baseline)

    def test_each_training_feature_uses_its_own_cutoff(self):
        data = upload(50)
        day = date(2025, 1, 29)
        data["rows"][28] = sale(day, quantity=99, lag=1)
        _, known = parse_upload(data)
        self.assertIsNone(features("A", known["A"], day, day + timedelta(days=2)))
        next_day = day + timedelta(days=1)
        next_features = features("A", known["A"], next_day, next_day + timedelta(days=2))
        self.assertEqual(next_features["sales_mean_7"], (99 + 6 * 3) / 7)

    def test_requires_80_training_rows_and_28_recent_observations(self):
        data = upload(108)
        result = forecast(data)
        self.assertEqual(result["training_rows"], MIN_TRAINING - 1)
        self.assertEqual(result["predictions"], [{"sku": "A", "forecast": None, "status": "insufficient_training"}])
        data = upload(109)
        data["rows"].append(sale(date.fromisoformat(data["cutoff"]), sku="SPARSE"))
        result = forecast(data)
        self.assertEqual(result["training_rows"], MIN_TRAINING)
        self.assertEqual(result["predictions"], [{"sku": "A", "forecast": 3.0, "status": "ok"},
                                                  {"sku": "SPARSE", "forecast": None, "status": "insufficient_history"}])

    def test_unavailable_label_is_not_counted(self):
        data = upload(109)
        cutoff = date.fromisoformat(data["cutoff"])
        data["rows"][-1] = sale(cutoff, quantity=999, lag=1)
        result = forecast(data)
        self.assertEqual(result["training_rows"], MIN_TRAINING - 1)
        self.assertEqual(result["predictions"], [{"sku": "A", "forecast": None, "status": "insufficient_history"}])


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ForecastServer(("127.0.0.1", 0))
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.getheader("Cache-Control"), json.loads(response.read())
        finally:
            connection.close()

    def test_post_runs_real_model_and_forbids_caching(self):
        response = self.request("POST", "/api/forecast", json.dumps(upload(110)).encode(),
                                {"Content-Type": "application/json"})
        status, cache, body = response
        self.assertEqual((status, cache), (200, "no-store"))
        self.assertEqual(body["model"], "HistGradientBoostingRegressor")
        self.assertEqual(body["predictions"], [{"sku": "A", "forecast": 3.0, "status": "ok"}])

    def test_rejects_bad_json_and_oversize_content(self):
        status, _, body = self.request("POST", "/api/forecast", b"{", {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)
        status, _, body = self.request("POST", "/api/forecast", b"", {"Content-Type": "application/json",
                                                                      "Content-Length": str(MAX_BODY + 1)})
        self.assertEqual(status, 413)
        self.assertIn("error", body)


if __name__ == "__main__":
    unittest.main()
