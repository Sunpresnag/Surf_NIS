"""Checks for point-in-time training and the actual HTTP model worker."""

from datetime import date, timedelta
from http.client import HTTPConnection
import json
from random import Random
from threading import Thread
import unittest

from engine import (
    AVAILABILITY_FEATURES, AVAILABILITY_METHOD, InputError, METHOD, MIN_TRAINING, features, forecast, parse_upload,
)
from server import ForecastServer, MAX_BODY


def sale(day, sku="A", quantity=3, lag=0):
    return {"date": day.isoformat(), "sku": sku, "quantity": quantity,
            "available_at": f"{day + timedelta(days=lag)}T20:00:00Z"}


def upload(days, quantity=3):
    start = date(2025, 1, 1)
    rows = [sale(start + timedelta(days=offset), quantity=quantity) for offset in range(days)]
    return {"cutoff": rows[-1]["date"], "rows": rows}


def upload_availability(days, quantity=3):
    data = upload(days, quantity)
    data["use_availability"] = True
    for row in data["rows"]:
        row["stockout_hours"] = 0
    return data


def stock(sku="A", **changes):
    return {"sku": sku, "shelf_life_days": 2, "morning_share": 0.25, "stock_lots": [],
            "incoming_d1_qty": 0, "incoming_d2_qty": 0, **changes}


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

    def test_fifo_accounts_for_expiry_and_confirmed_receipt(self):
        data = upload(110)
        tomorrow = date.fromisoformat(data["cutoff"]) + timedelta(days=1)
        lot = {"quantity": 5, "expires_on": tomorrow.isoformat()}
        data["inventory"] = [stock(stock_lots=[lot], incoming_d2_qty=1)]
        first = forecast(data)["predictions"][0]
        self.assertEqual(first["forecast"], 3)
        self.assertEqual(first["order"], {"quantity": 2, "status": "recommended", "need_after_receipt": 1.25,
                                         "need_next_morning": 0.75, "shortage_before_delivery": 0.75})
        lot["expires_on"] = (tomorrow + timedelta(days=1)).isoformat()
        second = forecast(data)["predictions"][0]
        self.assertEqual(second["forecast"], 3)
        self.assertEqual(second["order"], {"quantity": 1, "status": "recommended", "need_after_receipt": 0,
                                          "need_next_morning": 0.75, "shortage_before_delivery": 0})

    def test_fifo_uses_side_weekdays_from_sales_and_the_stock_share(self):
        data = upload(140)
        for offset, quantity in ((6, 8), (4, 7)):
            data["rows"][-1 - offset]["quantity"] = quantity
        data["inventory"] = [stock()]
        row = forecast(data)["predictions"][0]
        self.assertAlmostEqual(row["order"]["shortage_before_delivery"], .25 * row["forecast"])
        self.assertAlmostEqual(row["order"]["need_after_receipt"], .75 * row["forecast"])
        self.assertEqual(row["order"]["need_next_morning"], 1.75)
        data["inventory"] = [stock(shelf_life_days=1)]
        self.assertEqual(forecast(data)["predictions"][0]["order"]["need_next_morning"], 0)
        data["inventory"] = [stock(incoming_d1_qty=20)]
        self.assertEqual(forecast(data)["predictions"][0]["order"]["shortage_before_delivery"], 0)

    def test_fifo_distinguishes_confirmed_zero_from_unknown_inputs(self):
        data = upload(110)
        missing = forecast({**data, "inventory": []})["predictions"][0]["order"]
        self.assertEqual((missing["status"], missing["quantity"], missing["need_after_receipt"]),
                         ("missing_inventory", None, None))
        zero = forecast({**data, "inventory": [stock(incoming_d1_qty=10, incoming_d2_qty=10)]})["predictions"][0]["order"]
        self.assertEqual((zero["status"], zero["quantity"]), ("zero_order", 0))
        short = forecast({**upload(27), "inventory": [stock()]})["predictions"][0]["order"]
        self.assertEqual((short["status"], short["quantity"]), ("insufficient_forecast", None))

    def test_inventory_requires_known_unique_products_and_explicit_snapshot(self):
        data = upload(30)
        for snapshots, field in (
            ([stock("UNKNOWN")], "нет доступных продаж"),
            ([stock(), stock()], "несколько снимков"),
            ([stock(incoming_d2_qty=None)], "incoming_d2_qty"),
            ([stock(stock_lots=[{"quantity": 1, "expires_on": data["cutoff"]}])], "expires_on"),
            ([stock(morning_share=1.01)], "morning_share"),
            ([stock(shelf_life_days=3)], "shelf_life_days"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(InputError, field):
                forecast({**data, "inventory": snapshots})


class AvailabilityTests(unittest.TestCase):
    def test_features_match_closed_day_and_recent_stockout_shares(self):
        data = upload_availability(45)
        data["rows"][-1]["stockout_hours"] = 16
        data["rows"][-4]["stockout_hours"] = 8
        data["rows"][-10]["stockout_hours"] = 4
        data["rows"][-28]["stockout_hours"] = 16
        data["rows"][-29]["stockout_hours"] = 16
        cutoff, known = parse_upload(data)
        row = features("A", known["A"], cutoff, cutoff + timedelta(days=2), use_availability=True)
        self.assertEqual([row[column] for column in AVAILABILITY_FEATURES], [1, 1.5 / 7, 2.75 / 28])

    def test_missing_flags_remove_windows_and_do_not_replace_zero(self):
        data = upload_availability(140)
        data["rows"][60].pop("stockout_hours")
        result = forecast(data)
        self.assertEqual(result["training_rows"], 111 - 28)
        self.assertEqual(result["predictions"], [{"sku": "A", "forecast": 3.0, "status": "ok"}])
        data["rows"][-1]["stockout_hours"] = None
        result = forecast(data)
        self.assertEqual(result["method"], AVAILABILITY_METHOD)
        self.assertEqual(result["training_rows"], 111 - 28)
        self.assertEqual(result["predictions"], [{"sku": "A", "forecast": None, "status": "insufficient_history"}])
        self.assertEqual(forecast(upload_availability(108))["predictions"][0]["status"], "insufficient_training")

    def test_future_and_late_stockout_data_cannot_change_forecast(self):
        data = upload_availability(140)
        cutoff = date.fromisoformat(data["cutoff"])
        extra = [
            {**sale(cutoff + timedelta(days=1), quantity=999), "stockout_hours": 16},
            {**sale(cutoff, sku="FUTURE_ONLY", quantity=999, lag=1), "stockout_hours": 16},
        ]
        self.assertEqual(forecast(data), forecast({**data, "rows": [*data["rows"], *extra]}))
        day = date.fromisoformat(data["rows"][29]["date"])
        data["rows"][29]["available_at"] = f"{day + timedelta(days=1)}T20:00:00Z"
        data["rows"][29]["stockout_hours"] = 16
        _, known = parse_upload(data)
        self.assertIsNone(features("A", known["A"], day, day + timedelta(days=2), use_availability=True))
        next_day = day + timedelta(days=1)
        row = features("A", known["A"], next_day, next_day + timedelta(days=2), use_availability=True)
        self.assertEqual(row["stockout_share_mean_7"], 1 / 7)

    def test_model_uses_the_opted_in_availability_columns(self):
        data = upload_availability(200)
        generator = Random(231)
        flags = [generator.choice([0, 16]) for _ in data["rows"]]
        for i, row in enumerate(data["rows"]):
            row["stockout_hours"] = flags[i]
            row["quantity"] = 2 if i >= 2 and flags[i - 2] else 11
        data["rows"][-1]["stockout_hours"] = 0
        high = forecast(data)
        data["rows"][-1]["stockout_hours"] = 16
        low = forecast(data)
        self.assertEqual(high["training_rows"], low["training_rows"])
        self.assertGreater(high["predictions"][0]["forecast"], low["predictions"][0]["forecast"] + 3)

    def test_invalid_opt_in_is_rejected_without_affecting_legacy_requests(self):
        data = upload_availability(109)
        for value in (True, -1, 17, "0", 1.5):
            data["rows"][-1]["stockout_hours"] = value
            with self.subTest(value=value), self.assertRaisesRegex(InputError, "stockout_hours"):
                forecast(data)
        with self.assertRaisesRegex(InputError, "use_availability"):
            forecast({**data, "use_availability": "true"})
        base = forecast({**data, "use_availability": False})
        self.assertEqual(base["method"], METHOD)
        self.assertEqual(base, forecast(upload(109)))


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

    def test_post_trains_enriched_variant_and_keeps_fifo_response(self):
        payload = {**upload_availability(110), "inventory": [stock()]}
        status, cache, body = self.request("POST", "/api/forecast", json.dumps(payload).encode(),
                                            {"Content-Type": "application/json"})
        self.assertEqual((status, cache, body["method"]), (200, "no-store", AVAILABILITY_METHOD))
        prediction = body["predictions"][0]
        self.assertEqual((prediction["status"], prediction["forecast"], prediction["order"]["quantity"]), ("ok", 3, 3))

    def test_post_returns_fifo_order_with_inventory(self):
        payload = {**upload(110), "inventory": [stock()]}
        status, _, body = self.request("POST", "/api/forecast", json.dumps(payload).encode(),
                                       {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(body["predictions"][0]["order"], {"quantity": 3, "status": "recommended",
                                                          "need_after_receipt": 2.25, "need_next_morning": 0.75,
                                                          "shortage_before_delivery": 0.75})


if __name__ == "__main__":
    unittest.main()
