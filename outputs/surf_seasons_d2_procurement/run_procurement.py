"""Replay calendar and forecast-driven D+2 policies on the same demand path."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time
from functools import lru_cache
import json
from pathlib import Path
import runpy
import sys
from zoneinfo import ZoneInfo

from recommend_order import DAY, ProjectedLot, control_cases, recommend

HERE = Path(__file__).resolve().parent
MODEL_DIR = HERE.parent / "surf_seasons_d2_models"
RELEASE = HERE.parent / "surf_seasons_2024_2025_d2"
SOURCE = HERE.parent / "surf_merged_2024_2025_v3"
sys.path[:0] = [str(MODEL_DIR), str(RELEASE)]

from run_forecast import design_matrix, feature_panel, load_release, verified_csv
from regenerate import Batch, place_quantity, sell, sha256
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

FIRST_ORDER = date(2024, 12, 30)
FIRST_TARGET = date(2025, 1, 1)
LAST_TARGET = date(2025, 12, 31)
LAST_ORDER = LAST_TARGET - 2 * DAY
LATE_SKU = "SURF_028"
LATE_ORDER = date(2025, 7, 4)
LATE_TARGET = LATE_ORDER + 2 * DAY
ZONE = ZoneInfo("Europe/Moscow")
PLACEMENT = time(23, tzinfo=ZONE)
RECEIPT = time(11, tzinfo=ZONE)


@dataclass(frozen=True)
class Shipment:
    sku_id: str
    placed_on: date
    quantity: int

    @property
    def order_id(self):
        return f"O-{self.placed_on:%Y%m%d}-{self.sku_id}"


def pristine_inputs():
    daily, features, _, main_skus, model_hashes = load_release()
    checked = json.loads((RELEASE / "verification.json").read_text())["csv_hashes"]
    snapshots = {name: verified_csv(RELEASE / name, checked[name]) for name in
                 ("batches.csv", "orders.csv", "simulation_truth.csv", "Product_Dictionary.csv")}
    forecast = json.loads((MODEL_DIR / "run_manifest.json").read_text())
    if forecast["input_hashes"] != model_hashes or forecast["sku_ids"] != main_skus:
        raise ValueError("Forecast inputs differ from the selected model's inputs")
    if forecast["source_sha256"] != sha256(MODEL_DIR / "run_forecast.py"):
        raise ValueError("Forecast code differs from the selected model's code")
    if forecast["validation_selected_procurement_method"] != "boosting_events":
        raise ValueError("This implementation uses the registered boosting-with-events policy")
    catalog = snapshots["Product_Dictionary.csv"].set_index("sku_id")
    return daily, features, main_skus, snapshots, forecast, catalog


def initial_state(tables, scope):
    lots, pending = defaultdict(list), defaultdict(dict)
    cutoff = datetime.combine(FIRST_ORDER, PLACEMENT)
    for row in tables["batches.csv"].itertuples(index=False):
        if row.sku_id not in scope:
            continue
        received, expires = datetime.fromisoformat(row.received_at), datetime.fromisoformat(row.expires_at)
        if received <= cutoff < expires:
            if received.date() != FIRST_ORDER:
                raise ValueError("Initial snapshot reconstruction assumes shelf life at most two days")
            remainder = row.received_qty - row.sold_day_0_qty
            if remainder > 0:
                lots[row.sku_id].append(Batch(row.order_id, row.sku_id, received, expires.date(),
                                              row.received_qty, remainder, row.sold_day_0_qty))
    for row in tables["orders.csv"].itertuples(index=False):
        if row.sku_id not in scope:
            continue
        placed, receipt = datetime.fromisoformat(row.ordered_at), datetime.fromisoformat(row.scheduled_receipt_at)
        if placed < cutoff < receipt:
            pending[receipt.date()][row.sku_id] = Shipment(row.sku_id, placed.date(), row.ordered_qty)
    return lots, pending


class CalendarPolicy:
    def __init__(self):
        expected = json.loads((RELEASE / "inputs_sha256.json").read_text())
        names = ("baseline_v1/calibration_config.json", "inputs/external_model_config.json",
                 "baseline_v1/generate_surf.py", "update_surf.py")
        for name in names:
            if sha256(SOURCE / name) != expected[name]:
                raise ValueError(f"Unverified baseline input {name}")
        self.config = json.loads((SOURCE / names[0]).read_text())
        parameters = json.loads((SOURCE / names[1]).read_text())
        self.category_parameters = parameters["category_coefficients"]
        self.calendar = lru_cache(maxsize=None)(runpy.run_path(str(SOURCE / names[2]))["calendar"])
        self.hour_weights = runpy.run_path(str(SOURCE / names[3]))["hour_weights"]
        self.reference = {r["sku_id"]: r["reference_daily_orders"] for r in self.config["products"]}

    @lru_cache(maxsize=None)
    def before(self, category, day):
        return float(sum(self.hour_weights(self.category_parameters[category], day)[:11]))

    def demand(self, sku, day):
        return (self.reference[sku] * self.config["weekday_factors"][day.weekday()]
                * self.config["month_factors"][day.month - 1] * self.calendar(day)["holiday_factor"]
                * (1 + self.config["annual_growth_2025"] * (day.year >= 2025)))

    def orders(self, day, lots, pending, catalog, scope):
        tomorrow, target, following = day + DAY, day + 2 * DAY, day + 3 * DAY
        result = {}
        for sku in scope:
            item = catalog.loc[sku]
            incoming = pending.get(tomorrow, {}).get(sku)
            forecast = self.demand(sku, target)
            quantity = place_quantity(
                int(item.shelf_life_days), sum(lot.remaining for lot in lots[sku]),
                incoming.quantity if incoming else 0, self.demand(sku, tomorrow), forecast,
                self.demand(sku, following), self.before(item.category, tomorrow),
                self.before(item.category, target), self.before(item.category, following),
            )
            result[sku] = {"quantity": quantity, "forecast_sales_qty": forecast,
                           "status": "recommended" if quantity else "zero_order"}
        return result


class ForecastPolicy:
    def __init__(self, source_daily, features, main_skus, manifest):
        cutoff = FIRST_ORDER.isoformat()
        raw = source_daily[["date", "sku_id", "category", "sold_qty", "sold_before_arrival_qty"]]
        historical = raw.loc[raw["date"].le(cutoff)].copy()
        self.sales = {(date.fromisoformat(row.date), row.sku_id): row.sold_qty
                      for row in historical.itertuples(index=False)}
        fit_history = historical.loc[historical["sku_id"].isin(main_skus)]
        totals = fit_history.groupby("category")[["sold_qty", "sold_before_arrival_qty"]].sum()
        self.default_share = fit_history["sold_before_arrival_qty"].sum() / fit_history["sold_qty"].sum()
        self.shares = (totals["sold_before_arrival_qty"] / totals["sold_qty"].replace(0, np.nan)).dropna().to_dict()
        self.panel_source = raw.loc[raw["sku_id"].isin(main_skus), ["date", "sku_id", "category", "sold_qty"]].copy()
        self.panel_source.loc[self.panel_source["date"].gt(cutoff), "sold_qty"] = np.nan
        self.features = features
        self.main_skus = main_skus
        self.manifest = manifest
        self.refit_log = []

    def observe(self, day, sales):
        self.sales.update({(day, sku): sold for sku, sold in sales.items()})
        is_day = self.panel_source["date"].eq(day.isoformat())
        self.panel_source.loc[is_day, "sold_qty"] = self.panel_source.loc[is_day, "sku_id"].map(sales).to_numpy()

    def weekly(self, sku, target):
        source = target - 7 * DAY
        if sku == LATE_SKU and source < LATE_ORDER:
            return 0
        return self.sales[source, sku]

    def forecast(self, day):
        target = day + 2 * DAY
        panel = feature_panel(self.panel_source.loc[self.panel_source["date"].le(target.isoformat())],
                              self.features, self.main_skus)
        _, matrix, columns = design_matrix(panel)
        if columns != self.manifest["calendar_sku_design"]:
            raise ValueError("Simulated design does not match the registered forecasting design")
        train = panel["target_date"].le(pd.Timestamp(day))
        evaluation = panel["target_date"].eq(pd.Timestamp(target))
        if (not panel.loc[train, "sold_qty"].notna().all() or not panel.loc[evaluation, "sold_qty"].isna().all()
                or evaluation.sum() != len(self.main_skus)):
            raise ValueError(f"Missing historical labels or visible target label at {day}")
        model = HistGradientBoostingRegressor(**self.manifest["boosting"])
        model.fit(matrix[train], panel.loc[train, "sold_qty"])
        result = np.maximum(0, model.predict(matrix[evaluation]))
        self.refit_log.append({"as_of_date": day.isoformat(), "target_date": target.isoformat(),
                               "last_train_label": day.isoformat(), "n_train": int(train.sum()),
                               "sales_2025_in_train": int(panel.loc[train & panel["target_date"].dt.year.eq(2025),
                                                                    "sold_qty"].sum())})
        return dict(zip(panel.loc[evaluation, "sku_id"], result, strict=True))

    def orders(self, day, lots, pending, catalog, scope):
        tomorrow, target, following = day + DAY, day + 2 * DAY, day + 3 * DAY
        forecasts = self.forecast(day)
        result = {}
        for sku in scope:
            if sku == LATE_SKU and day < LATE_ORDER:
                result[sku] = {"quantity": 0, "forecast_sales_qty": None, "status": "not_admitted"}
                continue
            forecast = self.weekly(sku, target) if sku == LATE_SKU else forecasts[sku]
            item = catalog.loc[sku]
            share = self.shares.get(item.category, self.default_share)
            next_sales, following_sales = self.weekly(sku, tomorrow), self.weekly(sku, following)
            stock = [ProjectedLot(lot.remaining, lot.expiry_date) for lot in lots[sku]]
            scheduled = {day_: pending[day_][sku].quantity for day_ in (tomorrow, target)
                         if sku in pending.get(day_, {})}
            intervals = (share * next_sales, (1 - share) * next_sales,
                         share * forecast, (1 - share) * forecast, share * following_sales)
            order = recommend(day, int(item.shelf_life_days), stock, scheduled, intervals)
            result[sku] = {**vars(order), "forecast_sales_qty": forecast,
                           "estimated_target_morning": intervals[2], "estimated_target_afternoon": intervals[3],
                           "estimated_following_morning": intervals[4]}
        return result


def move_day(day, sku, lots, shipment, life, demand):
    opening = sum(lot.remaining for lot in lots)
    before, after = demand
    sold_before = sell(lots, day, before)
    received = shipment.quantity if shipment else 0
    if shipment:
        if shipment.placed_on + 2 * DAY != day:
            raise ValueError(f"Broken D+2 link for {shipment.order_id}")
        lots.append(Batch(shipment.order_id, sku, datetime.combine(day, RECEIPT),
                          day + (life - 1) * DAY, received, received))
    sold_after = sell(lots, day, after)
    expired = [lot for lot in lots if lot.expiry_date == day]
    wasted = sum(lot.remaining for lot in expired)
    if any(lot.expiry_date < day for lot in lots):
        raise ValueError(f"Expired lot in active stock for {sku} at {day}")
    lots[:] = [lot for lot in lots if lot.expiry_date > day and lot.remaining]
    sold, available = sold_before + sold_after, sum(lot.remaining for lot in lots)
    if not (opening + received == sold + wasted + available and 0 <= sold_before <= before
            and 0 <= sold_after <= after and available >= 0):
        raise ValueError(f"Invalid movement for {sku} at {day}")
    return dict(opening_stock_qty=opening, received_qty=received, sold_before_arrival_qty=sold_before,
                sold_after_arrival_qty=sold_after, sold_qty=sold, wasted_qty=wasted,
                closing_stock_qty=available, demand_before_arrival_qty=before,
                demand_after_arrival_qty=after, potential_demand_qty=before + after,
                unmet_demand_qty=before + after - sold,
                unmet_before_arrival_qty=before - sold_before, unmet_after_arrival_qty=after - sold_after,
                receipt_order_id=shipment.order_id if shipment else None)


def simulate(name, policy, tables, scope, catalog, demand):
    lots, pending = initial_state(tables, scope)
    initial = {"stock": sum(lot.remaining for group in lots.values() for lot in group),
               "incoming_units": sum(s.quantity for group in pending.values() for s in group.values()),
               "incoming_shipments": sum(len(group) for group in pending.values())}
    if initial != {"stock": 11, "incoming_units": 23, "incoming_shipments": 12}:
        raise ValueError(f"Unexpected common initial state: {initial}")
    movements, decisions = [], []
    for day in pd.date_range(FIRST_ORDER, LAST_TARGET).date:
        today = {}
        if day > FIRST_ORDER:
            shipments = pending.pop(day, {})
            for sku in scope:
                today[sku] = move_day(day, sku, lots[sku], shipments.get(sku),
                                      int(catalog.loc[sku, "shelf_life_days"]), demand[day, sku])
            if name == "recommendation":
                policy.observe(day, {sku: row["sold_qty"] for sku, row in today.items()})

        if day <= LAST_ORDER:
            target = day + 2 * DAY
            day_orders = policy.orders(day, lots, pending, catalog, scope)
            for sku, order in day_orders.items():
                quantity = order["quantity"]
                if quantity is None or quantity < 0 or (sku == LATE_SKU and day < LATE_ORDER and quantity):
                    raise ValueError(f"Invalid scenario order for {sku} at {day}")
                known_tomorrow = pending.get(day + DAY, {}).get(sku)
                order_id = None
                if quantity:
                    if sku in pending[target]:
                        raise ValueError(f"Duplicate order for {sku} with receipt {target}")
                    shipment = Shipment(sku, day, quantity)
                    pending[target][sku] = shipment
                    order_id = shipment.order_id
                decisions.append({"policy": name, "as_of_at": datetime.combine(day, PLACEMENT).isoformat(),
                                  "target_date": target.isoformat(), "sku_id": sku, "order_id": order_id,
                                  "receipt_if_ordered_at": datetime.combine(target, RECEIPT).isoformat(),
                                  "closing_stock_as_of_qty": sum(lot.remaining for lot in lots[sku]),
                                  "known_receipt_d1_qty": known_tomorrow.quantity if known_tomorrow else 0,
                                  **order})
        else:
            day_orders = {}
        for sku, row in today.items():
            if day >= FIRST_TARGET:
                movements.append({"policy": name, "date": day.isoformat(), "sku_id": sku,
                                  "category": catalog.loc[sku, "category"],
                                  "in_evaluation": sku != LATE_SKU or day >= LATE_TARGET, **row,
                                  "placed_qty": day_orders[sku]["quantity"] if sku in day_orders else 0,
                                  "closing_in_transit_qty": sum(shipment[sku].quantity for shipment in pending.values()
                                                                if sku in shipment)})
        if name == "recommendation" and (day - FIRST_ORDER).days % 60 == 59:
            print(f"Recommendation days simulated: {(day - FIRST_ORDER).days + 1}", flush=True)
    if any(pending.values()):
        raise ValueError("External-horizon orders remained after the final receipt date")
    return pd.DataFrame(movements), pd.DataFrame(decisions), initial


def validate_baseline(replay, decisions, release, orders, scope):
    key = ["date", "sku_id"]
    compare = ["opening_stock_qty", "received_qty", "sold_before_arrival_qty", "sold_after_arrival_qty",
               "sold_qty", "wasted_qty", "closing_stock_qty"]
    original = release.loc[release["date"].ge(FIRST_TARGET.isoformat()) & release["sku_id"].isin(scope)]
    pd.testing.assert_frame_equal(replay.set_index(key)[compare].sort_index(),
                                  original.set_index(key)[compare].sort_index())
    actual = decisions.loc[decisions["quantity"].gt(0)].rename(columns={
        "as_of_at": "ordered_at", "receipt_if_ordered_at": "scheduled_receipt_at", "quantity": "ordered_qty"
    })
    expected = orders.loc[orders["ordered_at"].str[:10].between(FIRST_ORDER.isoformat(), LAST_ORDER.isoformat())
                          & orders["sku_id"].isin(scope)]
    columns = ["sku_id", "ordered_at", "scheduled_receipt_at", "ordered_qty"]
    for frame in (actual, expected):
        assert frame["order_id"].is_unique
    pd.testing.assert_frame_equal(actual.set_index("order_id")[columns].sort_index(),
                                  expected.set_index("order_id")[columns].sort_index())
    return {"matching_day_sku_rows": len(original), "matching_positive_orders": len(actual),
            "matching_movement_fields": compare}


def validate_comparability(base, proposed):
    key = ["date", "sku_id"]
    columns = ["in_evaluation", "demand_before_arrival_qty", "demand_after_arrival_qty", "potential_demand_qty"]
    pd.testing.assert_frame_equal(base.set_index(key)[columns], proposed.set_index(key)[columns])
    for data in (base, proposed):
        if data.duplicated(key).any() or data["in_evaluation"].sum() != 7479:
            raise ValueError("Wrong analysis population")
        first_open = data.loc[data["date"].eq(FIRST_TARGET.isoformat()), ["sku_id", "opening_stock_qty"]]
        if data["unmet_demand_qty"].sum() != (data["potential_demand_qty"] - data["sold_qty"]).sum():
            raise ValueError("Unmet sales mismatch")
        if data is base:
            initial = first_open
        else:
            pd.testing.assert_frame_equal(initial.reset_index(drop=True), first_open.reset_index(drop=True))


def aggregate(movements):
    evaluated = movements.loc[movements["in_evaluation"]]
    totals, finance = [], []
    sums = ["potential_demand_qty", "received_qty", "sold_qty", "wasted_qty",
            "unmet_demand_qty", "unmet_before_arrival_qty", "unmet_after_arrival_qty"]
    for name, rows in evaluated.groupby("policy", sort=False):
        scopes = [("all", rows), ("core_20", rows.loc[rows["sku_id"].ne(LATE_SKU)]),
                  ("late_sku", rows.loc[rows["sku_id"].eq(LATE_SKU)])]
        scopes += [(f"category:{category}", group) for category, group in rows.groupby("category")]
        for group, part in scopes:
            summary = part[sums].sum().to_dict()
            potential, receipts = summary["potential_demand_qty"], summary["received_qty"]
            total_daily_stock = part.groupby("date")["closing_stock_qty"].sum()
            totals.append({"policy": name, "group": group, "date_from": part["date"].min(),
                           "date_to": part["date"].max(), "pairs": len(part), **summary,
                           "unmet_share": summary["unmet_demand_qty"] / potential if potential else None,
                           "waste_share": summary["wasted_qty"] / receipts if receipts else None,
                           "mean_closing_stock_qty": float(total_daily_stock.mean())})
        for sku, part in rows.groupby("sku_id"):
            sums_by_sku = part[sums].sum().to_dict()
            opening, closing = int(part.iloc[0]["opening_stock_qty"]), int(part.iloc[-1]["closing_stock_qty"])
            if opening + sums_by_sku["received_qty"] != sums_by_sku["sold_qty"] + sums_by_sku["wasted_qty"] + closing:
                raise ValueError(f"Period balance differs for {sku} in {name}")
            finance.append({"policy": name, "sku_id": sku, "date_from": FIRST_TARGET.isoformat(),
                            "date_to": LAST_TARGET.isoformat(), "first_eligible_date": part["date"].min(),
                            "opening_stock_qty": opening, **sums_by_sku, "closing_stock_qty": closing})
    return pd.DataFrame(totals), pd.DataFrame(finance)


def verify_first_forecast(decisions):
    original = pd.read_csv(MODEL_DIR / "predictions.csv")
    model = "boosting_events"
    target = FIRST_TARGET.isoformat()
    recorded = original.loc[original["target_date"].eq(target) & original["model"].eq(model)].set_index("sku_id")
    observed = decisions.loc[decisions["target_date"].eq(target) & decisions["sku_id"].ne(LATE_SKU)].set_index("sku_id")
    assert list(recorded.index) == list(observed.index)
    np.testing.assert_allclose(recorded["forecast_sales_qty"], observed["forecast_sales_qty"], atol=1e-12, rtol=1e-12)


def main(output):
    daily, features, main_skus, tables, model, catalog = pristine_inputs()
    scope = sorted([*main_skus, LATE_SKU])
    truth = tables["simulation_truth.csv"]
    demand = {(date.fromisoformat(r.date), r.sku_id): (r.demand_before_arrival_qty, r.demand_after_arrival_qty)
              for r in truth.itertuples(index=False) if r.sku_id in scope}
    checks = control_cases()
    baseline, baseline_orders, initial = simulate("baseline", CalendarPolicy(), tables, scope, catalog, demand)
    parity = validate_baseline(baseline, baseline_orders, daily, tables["orders.csv"], scope)
    print(f"Baseline reproduced: {parity['matching_day_sku_rows']} daily rows, "
          f"{parity['matching_positive_orders']} placed orders.", flush=True)
    forecast_policy = ForecastPolicy(daily, features, main_skus, model)
    recommendation, proposed_orders, proposed_initial = simulate(
        "recommendation", forecast_policy, tables, scope, catalog, demand)
    assert initial == proposed_initial
    validate_comparability(baseline, recommendation)
    verify_first_forecast(proposed_orders)
    movements = pd.concat([baseline, recommendation], ignore_index=True)
    decisions = pd.concat([baseline_orders, proposed_orders], ignore_index=True)
    totals, finance = aggregate(movements)
    comparison = totals.loc[totals["group"].eq("all")].set_index("policy")
    delta_unmet = float(comparison.loc["recommendation", "unmet_share"] - comparison.loc["baseline", "unmet_share"])
    delta_waste = int(comparison.loc["recommendation", "wasted_qty"] - comparison.loc["baseline", "wasted_qty"])
    proof = {"passed": True, "selected_method": model["validation_selected_procurement_method"],
             "source_code_sha256": sha256(Path(__file__)), "recommendation_code_sha256": sha256(HERE / "recommend_order.py"),
             "forecast_manifest_sha256": sha256(MODEL_DIR / "run_manifest.json"),
             "early_sales_share_2024": forecast_policy.shares, "common_initial_state": initial,
             "baseline_reproduction": parity, "identical_demand_and_comparison_keys": True,
             "movement_balance": True, "first_forecast_matches_2025_evaluation": True,
             "realized_sales_from_own_policy": True, "daily_refits": len(forecast_policy.refit_log),
             "control_cases": checks, "unmet_share_delta": delta_unmet, "waste_delta": delta_waste,
             "h3_supported": delta_unmet < 0 and delta_waste <= 0}
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in (("movements", movements), ("decisions", decisions), ("comparison", totals),
                        ("finance_volumes", finance), ("daily_refits", pd.DataFrame(forecast_policy.refit_log))):
        frame.to_csv(output / f"{name}.csv", index=False)
    (output / "verification.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n")
    print(comparison.to_string(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    main(parser.parse_args().output)
