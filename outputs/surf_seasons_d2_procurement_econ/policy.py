"""D+2 order alternatives evaluated with exact per-unit loss and the existing FIFO engine."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from math import floor
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "surf_seasons_d2_procurement"))

from compare_median import MedianPolicy
from run_procurement import DAY, LATE_ORDER, LATE_SKU, Shipment, move_day


@dataclass(frozen=True)
class Cost:
    purchase: int
    sale: int
    disposal: int
    salvage: int = 0

    @property
    def shortage(self):
        return self.sale - self.purchase

    @property
    def writeoff(self):
        return self.purchase + self.disposal - self.salvage

    @property
    def reference_quantile(self):
        return self.shortage / (self.shortage + self.writeoff)


def cents(value):
    n = Decimal(str(value)) * 100
    if not n.is_finite() or n < 0 or n != n.to_integral_value():
        raise ValueError(f"ожидалась неотрицательная сумма с точностью до копейки: {value}")
    return int(n)


def read_costs(settings, product_ids):
    if set(settings["rates"]) != set(product_ids):
        raise ValueError("Цены должны охватывать весь справочник SKU.")
    rates = {}
    for sku, raw in settings["rates"].items():
        unit = Cost(cents(raw["purchase_price"]), cents(raw["sale_price"]),
                    cents(raw["disposal_rate"]), cents(raw.get("salvage_price", 0)))
        if unit.shortage < 0 or unit.writeoff < 0 or unit.shortage + unit.writeoff == 0:
            raise ValueError(f"{sku}: для сравнения нужны неотрицательные стоимости недозаказа и списания.")
        rates[sku] = unit
    return rates


def freeze_shares(daily, core, through):
    source = daily.loc[daily["date"].le(through) & daily["sku_id"].isin(core)]
    volume = source.groupby("category")[["sold_qty", "sold_before_arrival_qty"]].sum()
    shares = {item: row["sold_before_arrival_qty"] / row["sold_qty"]
              for item, row in volume.iterrows() if row["sold_qty"] > 0}
    total = int(source["sold_qty"].sum())
    if not total:
        raise ValueError("Нет проданных единиц для оценки профиля до 11:00.")
    return shares, float(source["sold_before_arrival_qty"].sum() / total)


def project(day, sku, life, lots, known, qty, scenarios):
    """Count simulated unmet and wasted units over the lifetime of the new delivery."""
    unmet = wasted = 0
    if len(known) != life + 1 or known[1] is not None:
        raise ValueError(f"{sku} {day}: план содержит незавершённый заказ на дату нового заказа.")
    arrival = Shipment(sku, day, qty) if qty else None
    schedule = list(known)
    schedule[1] = arrival
    for scenario in scenarios:
        state = [replace(lot) for lot in lots]
        for offset, (delivery, demand) in enumerate(zip(schedule, scenario), start=1):
            movement = move_day(day + offset * DAY, sku, state, delivery, life, demand)
            unmet += movement["unmet_demand_qty"]
            wasted += movement["wasted_qty"]
    return unmet, wasted


def money_choice(day, sku, life, lots, known, baseline, radius, forecast, share, errors, cost):
    scenarios = []
    for error in errors:
        projected = []
        for center, deviation in zip(forecast[:life + 1], error[:life + 1], strict=True):
            units = max(0, floor(center + deviation + 0.5))
            before = floor(share * units + 0.5)
            projected.append((before, units - before))
        scenarios.append(projected)
    options = []
    for amount in range(max(0, baseline - radius), baseline + radius + 1):
        unmet, waste = project(day, sku, life, lots, known, amount, scenarios)
        options.append({"quantity": amount, "unmet_sum": unmet, "waste_sum": waste,
                        "shortage_loss_kopecks_sum": unmet * cost.shortage,
                        "writeoff_loss_kopecks_sum": waste * cost.writeoff,
                        "total_loss_kopecks_sum": unmet * cost.shortage + waste * cost.writeoff})
    base = next(row for row in options if row["quantity"] == baseline)
    for row in options:
        row["admissible"] = row["unmet_sum"] <= base["unmet_sum"]
    selected = min((row for row in options if row["admissible"]),
                   key=lambda row: (row["total_loss_kopecks_sum"], abs(row["quantity"] - baseline), row["quantity"]))
    return selected, options, scenarios


class EvaluatedPolicy(MedianPolicy):
    """Use the same closed sales and FIFO while switching forecast and ordering rule."""

    def __init__(self, *args, forecast_method, calendar, frozen_shares, first_order,
                 radii=None, errors=None, rates=None, log=False):
        super().__init__(*args, first_order=first_order)
        self.method = forecast_method
        self.calendar = calendar
        self.shares, self.default_share = frozen_shares
        self.radii = radii
        self.errors = errors
        self.rates = rates
        self.log = log
        self.candidate_log = []
        self.inputs_log = []

    def forecast(self, day):
        if self.method == "weekday_median":
            return super().forecast(day)
        if self.method != "seasonal_naive" or day != self.closed_day:
            raise ValueError("Прогноз должен использовать продажи на закрытие D.")
        return {sku: self.weekly(sku, day + 2 * DAY) for sku in self.main_skus}

    def orders(self, day, lots, pending, catalog, scope):
        estimates = super().orders(day, lots, pending, catalog, scope)
        baseline = self.calendar.orders(day, lots, pending, catalog, scope)
        output = {}
        for sku in scope:
            base = baseline[sku]
            current = estimates[sku]
            if sku == LATE_SKU:
                if day < LATE_ORDER:
                    output[sku] = {**current, "rule": "not_admitted"}
                else:
                    output[sku] = {**base, "rule": "late_calendar"}
                continue
            quantity_base = base["quantity"]
            radius = self.radii.get(sku) if self.radii is not None else None
            common = dict(forecast_method=self.method, calendar_order_qty=quantity_base,
                          fifo_order_qty=current["quantity"])
            if self.radii is None:
                output[sku] = {**current, **common, "rule": "forecast_fifo"}
                continue
            if radius is None:
                output[sku] = {**base, **common, "forecast_sales_qty": current["forecast_sales_qty"],
                               "rule": "calendar_fallback"}
                continue
            item = catalog.loc[sku]
            life = int(item.shelf_life_days)
            projected = (self.weekly(sku, day + DAY), current["forecast_sales_qty"], self.weekly(sku, day + 3 * DAY))
            share = self.shares.get(item.category, self.default_share)
            known = tuple(pending.get(day + offset * DAY, {}).get(sku) for offset in range(1, life + 2))
            errors = self.errors[sku]
            choice, options, scenarios = money_choice(day, sku, life, lots[sku], known, quantity_base, radius, projected,
                                                       share, errors, self.rates[sku])
            count = len(scenarios)
            output[sku] = {**current, **common, "quantity": choice["quantity"],
                           "rule": "economic_fifo", "status": "recommended" if choice["quantity"] else "zero_order",
                           "radius": radius, "scenario_count": count,
                           "expected_unmet_qty": choice["unmet_sum"] / count,
                           "expected_waste_qty": choice["waste_sum"] / count,
                           "expected_loss_rub": choice["total_loss_kopecks_sum"] / (100 * count)}
            if self.log:
                key = dict(as_of_date=day.isoformat(), target_date=(day + 2 * DAY).isoformat(), sku_id=sku)
                self.candidate_log.extend({**key, **candidate, "selected": candidate is choice} for candidate in options)
                self.inputs_log.append({**key, "life_days": life, "forecast_d1_d2_d3": list(projected), "morning_share": share,
                                        "lots": [{"received_date": lot.received_at.date().isoformat(),
                                                  "expires_date": lot.expiry_date.isoformat(), "quantity": lot.remaining,
                                                  "order_id": lot.order_id} for lot in lots[sku]],
                                        "known": [{"placed_on": incoming.placed_on.isoformat(), "quantity": incoming.quantity}
                                                  if incoming else None for incoming in known],
                                        "scenario_set": f"{self.method}/{sku}", "cost_shortage_kopecks": self.rates[sku].shortage,
                                        "cost_writeoff_kopecks": self.rates[sku].writeoff, "calendar_qty": quantity_base,
                                        "radius": radius, "forecast_method": self.method, "selected_qty": choice["quantity"]})
        return output
