"""Calibrate an economic D+2 rule on 2024, then run a frozen 2025 comparison."""

import argparse
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import sklearn
from sklearn.metrics import mean_pinball_loss

from policy import Cost, EvaluatedPolicy, cents, freeze_shares, money_choice, read_costs
from compare_median import FORECAST_DIR, match_orders, verify_median
from run_procurement import (Batch, CalendarPolicy, DAY, FIRST_ORDER, FIRST_TARGET, HERE as ENGINE,
                             LATE_SKU, PLACEMENT, RECEIPT, Shipment, aggregate,
                             move_day, pristine_inputs, sha256, simulate, validate_baseline,
                             validate_comparability)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
FINANCE = HERE.parent / "surf_seasons_finance"
GUARD = HERE.parent / "surf_seasons_d2_procurement_guard"
PROTOCOL = HERE / "protocol.json"
RATES = FINANCE / "rates_sku_constant.json"
REFERENCE = FINANCE / "priced_policies_2025.json"
COUNT_FIELDS = ["potential_demand_qty", "sold_qty", "wasted_qty", "unmet_demand_qty", "received_qty",
                "unmet_before_arrival_qty", "unmet_after_arrival_qty"]
CASH_FIELDS = ["revenue_kopecks", "inventory_depletion_kopecks", "cost_of_writeoffs_kopecks",
               "unmet_margin_kopecks", "total_loss_kopecks", "product_result_kopecks"]


def parse(path):
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def make_scenarios(predictions, methods, start, end, count):
    source = predictions.loc[predictions["target_date"].between(start, end)]
    error_sets = {}
    for method in methods:
        error_sets[method] = {}
        for sku, group in source.groupby("sku_id"):
            group = group.sort_values("target_date")
            actual_days = pd.DatetimeIndex(group["target_date"])
            if not actual_days.equals(pd.date_range(start, end)):
                raise ValueError(f"Неполный период расчёта ошибок для {sku}.")
            if not group["as_of_at"].str[:10].eq((actual_days - pd.Timedelta(days=2)).strftime("%Y-%m-%d")).all():
                raise ValueError(f"Неверная отсечка прогноза для {sku}.")
            weekly = group["sold_qty"] - group["seasonal_naive"]
            center = group["sold_qty"] - group[method]
            blocks = [(float(left), float(mid), float(right)) for left, mid, right in
                      zip(weekly.iloc[:-2], center.iloc[1:-1], weekly.iloc[2:], strict=True)]
            ranked = sorted(blocks, key=lambda block: (sum(block), block))
            if len(ranked) < count:
                raise ValueError("Недостаточно наблюдений для сценариев.")
            chosen = [ranked[int((i + 0.5) * len(ranked) / count)] for i in range(count)]
            error_sets[method][sku] = chosen
    return error_sets


def quantile_checks(predictions, methods, window, errors, costs):
    cal = predictions.loc[predictions["target_date"].between(*window)]
    records = []
    for method in methods:
        for sku, group in cal.groupby("sku_id"):
            q = costs[sku].reference_quantile
            buffer = np.quantile([block[1] for block in errors[method][sku]], q, method="inverted_cdf")
            q_forecast = np.maximum(group[method].to_numpy() + buffer, 0)
            point = group[method].to_numpy()
            y = group["sold_qty"]
            records.append({"sku_id": sku, "forecast_method": method, "q": q, "residual_adjustment": float(buffer),
                            "observations": len(y), "pinball_at_q": mean_pinball_loss(y, q_forecast, alpha=q),
                            "pinball_point_at_q": mean_pinball_loss(y, point, alpha=q),
                            "observed_sale_le_quantile": float(np.mean(y <= q_forecast))})
    return pd.DataFrame(records)


def state_at(tables, scope, cutoff):
    """Read only batches available on closing, following the same 1–2 day rule as initial_state()."""
    lots, pending = defaultdict(list), defaultdict(dict)
    closing = datetime.combine(cutoff, PLACEMENT)
    for row in tables["batches.csv"].itertuples(index=False):
        if row.sku_id not in scope:
            continue
        received, expires = datetime.fromisoformat(row.received_at), datetime.fromisoformat(row.expires_at)
        if received <= closing < expires:
            assert received.date() == cutoff
            remaining = int(row.received_qty - row.sold_day_0_qty)
            if remaining > 0:
                lots[row.sku_id].append(Batch(row.order_id, row.sku_id, received, expires.date(),
                                              int(row.received_qty), remaining, int(row.sold_day_0_qty)))
    for row in tables["orders.csv"].itertuples(index=False):
        placing = datetime.fromisoformat(row.ordered_at)
        arriving = datetime.fromisoformat(row.scheduled_receipt_at)
        if row.sku_id in scope and placing < closing < arriving:
            pending[arriving.date()][row.sku_id] = Shipment(row.sku_id, placing.date(), int(row.ordered_qty))
    return lots, pending


def calibration_replay(policy, tables, core, catalog, demand, start, end):
    first_order = start - 2 * DAY
    lots, pending = state_at(tables, core, first_order)
    output = []
    for day in pd.date_range(first_order, end).date:
        if day > first_order:
            arrivals = pending.pop(day, {})
            today = {sku: move_day(day, sku, lots[sku], arrivals.get(sku),
                                   int(catalog.loc[sku, "shelf_life_days"]), demand[day, sku]) for sku in core}
            if isinstance(policy, EvaluatedPolicy):
                policy.observe(day, {sku: row["sold_qty"] for sku, row in today.items()})
            if day >= start:
                output.extend({"date": day.isoformat(), "sku_id": sku, **row} for sku, row in today.items())
        target = day + 2 * DAY
        if target <= end:
            choices = policy.orders(day, lots, pending, catalog, core)
            for sku, order in choices.items():
                qty = order["quantity"]
                if qty:
                    assert sku not in pending[target]
                    pending[target][sku] = Shipment(sku, day, qty)
    assert not any(pending.values())
    return pd.DataFrame(output)


def calibration_scores(baseline, options, rates):
    summarized = []
    keys = ["date", "sku_id"]
    comparison_fields = ["potential_demand_qty", "demand_before_arrival_qty", "demand_after_arrival_qty"]
    expected = baseline.set_index(keys)[comparison_fields]
    fields = ["unmet_demand_qty", "wasted_qty", "sold_qty"]
    for radius, frame in [(0, baseline), *options.items()]:
        pd.testing.assert_frame_equal(expected, frame.set_index(keys)[comparison_fields])
        pd.testing.assert_series_equal(
            baseline.loc[baseline["date"].eq(baseline["date"].min())].set_index("sku_id")["opening_stock_qty"],
            frame.loc[frame["date"].eq(frame["date"].min())].set_index("sku_id")["opening_stock_qty"])
        metrics = frame.groupby("sku_id")[fields].sum()
        for sku, row in metrics.iterrows():
            cost = rates[sku]
            loss = int(row["unmet_demand_qty"]) * cost.shortage + int(row["wasted_qty"]) * cost.writeoff
            summarized.append({"sku_id": sku, "radius": radius, **row.to_dict(), "loss_kopecks": loss})
    scores = pd.DataFrame(summarized)
    base = scores[scores["radius"].eq(0)].set_index("sku_id")
    for name in ("loss_kopecks", "unmet_demand_qty", "wasted_qty"):
        scores[f"delta_{name}"] = scores[name] - scores["sku_id"].map(base[name])
    scores["eligible"] = (scores["radius"].gt(0) & scores["delta_loss_kopecks"].lt(0) &
                          scores["delta_unmet_demand_qty"].le(0) & scores["delta_wasted_qty"].le(0))
    selected = scores.loc[scores["eligible"]].sort_values(["loss_kopecks", "radius"]).drop_duplicates("sku_id")
    radii = {sku: int(value) for sku, value in zip(selected["sku_id"], selected["radius"], strict=True)}
    scores["selected"] = [radius == radii.get(sku, 0) for sku, radius in zip(scores["sku_id"], scores["radius"], strict=True)]
    return scores, radii


def financial_table(volumes, rates):
    output = []
    for row in volumes.to_dict("records"):
        cost = rates[row["sku_id"]]
        sold, waste, unmet = (int(row[k]) for k in ("sold_qty", "wasted_qty", "unmet_demand_qty"))
        revenue, depletion = sold * cost.sale, (sold + waste) * cost.purchase
        writeoff, shortage = waste * cost.writeoff, unmet * cost.shortage
        product_result = revenue - depletion - waste * (cost.disposal - cost.salvage)
        assert product_result + writeoff + shortage == (sold + unmet) * cost.shortage
        output.append(row | dict(revenue_kopecks=revenue, inventory_depletion_kopecks=depletion,
                                cost_of_writeoffs_kopecks=writeoff, unmet_margin_kopecks=shortage,
                                total_loss_kopecks=writeoff + shortage, product_result_kopecks=product_result))
    out = pd.DataFrame(output)
    out["service_share"] = out["sold_qty"] / out["potential_demand_qty"].replace(0, np.nan)
    base = out.loc[out["policy"].eq("baseline")].set_index("sku_id")
    out["result_delta_kopecks"] = out["product_result_kopecks"] - out["sku_id"].map(base["product_result_kopecks"])
    for field in [*CASH_FIELDS, "result_delta_kopecks"]:
        out[field.replace("_kopecks", "_rub")] = out[field].map(lambda value: f"{Decimal(int(value)) / 100:.2f}")
    return out


def policy_summary(sku):
    totals = sku.groupby("policy", sort=False)[[*COUNT_FIELDS, *CASH_FIELDS]].sum()
    base = totals.loc["baseline"]
    totals["unmet_share"] = totals["unmet_demand_qty"] / totals["potential_demand_qty"]
    totals["service_share"] = totals["sold_qty"] / totals["potential_demand_qty"]
    totals["result_delta_kopecks"] = totals["product_result_kopecks"] - base["product_result_kopecks"]
    totals["additional_cost_limit_kopecks"] = totals["result_delta_kopecks"].clip(lower=0)
    totals["unmet_delta_qty"] = totals["unmet_demand_qty"] - base["unmet_demand_qty"]
    totals["writeoff_delta_qty"] = totals["wasted_qty"] - base["wasted_qty"]
    totals["h3_supported"] = totals["unmet_delta_qty"].lt(0) & totals["writeoff_delta_qty"].le(0)
    totals["meets_money_and_h3"] = totals["h3_supported"] & totals["result_delta_kopecks"].gt(0)
    for field in [*CASH_FIELDS, "result_delta_kopecks", "additional_cost_limit_kopecks"]:
        totals[field.replace("_kopecks", "_rub")] = totals[field].map(lambda value: f"{Decimal(int(value)) / 100:.2f}")
    return totals.reset_index()


def verify_forecasts(policy, daily, movements, decisions):
    if policy.method == "weekday_median":
        return verify_median(daily, pd.DataFrame(policy.history_log), movements)
    history = daily[daily["date"].lt(FIRST_TARGET.isoformat())][["date", "sku_id", "sold_qty"]]
    known = pd.concat((history, movements[["date", "sku_id", "sold_qty"]])).set_index(["date", "sku_id"])["sold_qty"]
    rows = decisions[decisions["sku_id"].isin(policy.main_skus)]
    for row in rows.itertuples(index=False):
        target = date.fromisoformat(row.target_date)
        assert row.forecast_sales_qty == known.loc[((target - 7 * DAY).isoformat(), row.sku_id)]
    return len(rows)


def verify_candidate_journal(ledger, detail, errors, costs, decisions):
    moves = ledger.groupby(["as_of_date", "sku_id"])
    assert len(moves) == len(detail)
    taken = ledger.loc[ledger["selected"], ["as_of_date", "sku_id", "quantity"]].set_index(["as_of_date", "sku_id"])
    ordered = decisions.assign(as_of_date=decisions["as_of_at"].str[:10]).set_index(["as_of_date", "sku_id"])
    pd.testing.assert_series_equal(taken["quantity"], ordered.loc[taken.index, "quantity"])
    # Replay a changed decision for each SKU where possible, otherwise the first decision.
    detail = detail.assign(changed=detail["selected_qty"].ne(detail["calendar_qty"]))
    detail = detail.sort_values(["changed", "as_of_date"], ascending=[False, True], kind="stable")
    for _, selected_input in detail.groupby("sku_id", sort=True):
        record = selected_input.iloc[0].to_dict()
        d = date.fromisoformat(record["as_of_date"])
        sku = record["sku_id"]
        lots = [Batch(row["order_id"], sku, datetime.combine(date.fromisoformat(row["received_date"]), RECEIPT),
                      date.fromisoformat(row["expires_date"]), row["quantity"], row["quantity"])
                for row in record["lots"]]
        known = tuple(Shipment(sku, date.fromisoformat(row["placed_on"]), row["quantity"]) if row else None
                      for row in record["known"])
        selected, options, _ = money_choice(d, sku, record["life_days"], lots, known, record["calendar_qty"],
                                             record["radius"], record["forecast_d1_d2_d3"], record["morning_share"],
                                             errors[sku], costs[sku])
        assert selected["quantity"] == record["selected_qty"]
        saved = moves.get_group((record["as_of_date"], sku))
        assert list(saved["total_loss_kopecks_sum"]) == [option["total_loss_kopecks_sum"] for option in options]
    assert moves["selected"].sum().eq(1).all()
    assert ledger.loc[ledger["selected"], "admissible"].all()
    return int(detail["sku_id"].nunique())


def minimum_cases(rates):
    positive = next(((sku, rate) for sku, rate in rates.items() if rate.shortage > rate.writeoff),
                    ("CONTROL_MORE_CU", Cost(100, 250, 0)))
    negative = next(((sku, rate) for sku, rate in rates.items() if 0 < rate.shortage < rate.writeoff),
                    ("CONTROL_MORE_CO", Cost(100, 150, 0)))
    cases = []
    # In an equally likely one-period 0/1 example, stock one unit iff Cu > Co.
    for sku, unit in (positive, negative):
        loss0, loss1 = unit.shortage / 2, unit.writeoff / 2
        chosen = int(loss1 < loss0)
        assert chosen == int(unit.reference_quantile > 0.5)
        cases.append({"sku_id": sku, "Cu_kopecks": unit.shortage, "Co_kopecks": unit.writeoff,
                      "q": unit.reference_quantile, "minimum_order_in_equal_0_1_demand": chosen})
    # A real FIFO comparison rejects a cheaper shortage-increasing alternative.
    day = date(2024, 11, 2)
    unit = Cost(purchase=200, sale=300, disposal=0)
    best, tests, _ = money_choice(day, "CONTROL", 1, [], (None, None), 1, 1, (0, 0, 0),
                                  0, [(0, 0, 0), (0, 1, 0)], unit)
    assert tests[0]["total_loss_kopecks_sum"] < best["total_loss_kopecks_sum"] and not tests[0]["admissible"]
    assert best["quantity"] == 1
    return cases


def run(output, rate_path):
    params = parse(PROTOCOL)
    primary, other = params["primary_forecast"], params["comparison_forecast"]
    methods = (primary, other)
    residual_window = params["residual_target_window"]
    cal_window = params["calibration_target_window"]
    cal_first, cal_last = map(date.fromisoformat, cal_window)
    profile_through = params["profile_last_closed_day"]
    assert date.fromisoformat(residual_window[-1]) <= date.fromisoformat(profile_through) < cal_first - 2 * DAY
    assert cal_last < FIRST_TARGET and FIRST_ORDER >= cal_last

    daily, features, core, tables, manifest, catalog = pristine_inputs()
    scope = sorted([*core, LATE_SKU])
    rates = read_costs(parse(rate_path), catalog.index)
    model_check = parse(FORECAST_DIR / "verification.json")
    assert model_check["selected_2024_overall"] == primary
    forecast_path = FORECAST_DIR / "predictions.csv"
    forecast_archive = pd.read_csv(forecast_path, usecols=["target_date", "as_of_at", "sku_id", "sold_qty", primary, other])
    train_actual = forecast_archive[forecast_archive["target_date"].between(*residual_window)]
    linked = train_actual.merge(daily[["date", "sku_id", "sold_qty"]], left_on=["target_date", "sku_id"],
                                right_on=["date", "sku_id"], validate="one_to_one")
    assert len(linked) == len(train_actual) and linked["sold_qty_x"].eq(linked["sold_qty_y"]).all()
    errors = make_scenarios(forecast_archive, methods, *residual_window, params["scenario_count"])
    quantiles = quantile_checks(forecast_archive, methods, cal_window, errors, rates)
    demand = {(date.fromisoformat(r.date), r.sku_id): (r.demand_before_arrival_qty, r.demand_after_arrival_qty)
              for r in tables["simulation_truth.csv"].itertuples(index=False) if r.sku_id in scope}
    shares = freeze_shares(daily, core, profile_through)
    calendar = CalendarPolicy()

    def policy(method, start, **kwargs):
        return EvaluatedPolicy(daily, features, core, manifest, forecast_method=method, calendar=calendar,
                               frozen_shares=shares, first_order=start, **kwargs)

    print("Калибровка на закрытых продажах и симуляции 2024 г.", flush=True)
    cal_base = calibration_replay(calendar, tables, core, catalog, demand, cal_first, cal_last)
    ref_2024 = daily.loc[daily["date"].between(*cal_window) & daily["sku_id"].isin(core)]
    cal_fields = ["sold_qty", "wasted_qty", "received_qty", "closing_stock_qty"]
    pd.testing.assert_frame_equal(cal_base.set_index(["date", "sku_id"])[cal_fields],
                                  ref_2024.set_index(["date", "sku_id"])[cal_fields].sort_index())
    candidates = {radius: calibration_replay(policy(primary, cal_first - 2 * DAY, radii=dict.fromkeys(core, radius),
                                                     errors=errors[primary], rates=rates),
                                             tables, core, catalog, demand, cal_first, cal_last)
                  for radius in params["candidate_calendar_radius_units"]}
    scores, radii = calibration_scores(cal_base, candidates, rates)
    output.mkdir(parents=True, exist_ok=True)
    unrestricted = scores.loc[scores["radius"].gt(0)].groupby("radius")["loss_kopecks"].sum()
    diagnostic_radius = min(unrestricted.index, key=lambda radius: (int(unrestricted.loc[radius]), int(radius)))
    frozen = {"parameters": params, "selected_radius": radii, "fallback_calendar": sorted(set(core) - set(radii)),
              "diagnostic_radius": int(diagnostic_radius),
              "diagnostic_loss_by_radius_2024_kopecks": {str(k): int(v) for k, v in unrestricted.items()},
              "shares_2024": shares[0], "default_share_2024": shares[1], "scenarios": errors,
              "forecast_archive_sha256": sha256(forecast_path), "price_sha256": sha256(rate_path)}
    frozen_path = output / "frozen_2024.json"
    write_json(frozen_path, frozen)
    print(f"Правило зафиксировано до расчёта новых траекторий 2025 г. SKU с допустимым радиусом: {len(radii)}.", flush=True)

    baseline, base_decisions, opening = simulate("baseline", calendar, tables, scope, catalog, demand)
    baseline_check = validate_baseline(baseline, base_decisions, daily, tables["orders.csv"], scope)
    new_frames, decision_frames = [baseline], [base_decisions]
    ledger_frames, input_frames, trace_checks, forecast_checks = [], [], {}, {}
    for method in methods:
        variants = {"fifo": None, "economic": radii, "economic_diagnostic": dict.fromkeys(core, int(diagnostic_radius))}
        for rule, selection in variants.items():
            name = method + "_" + rule
            extra = {"radii": selection, "errors": errors[method], "rates": rates, "log": True} if selection is not None else {}
            selected_policy = policy(method, FIRST_ORDER, **extra)
            moves, decisions, initial = simulate("recommendation", selected_policy, tables, scope, catalog, demand)
            assert initial == opening
            validate_comparability(baseline, moves)
            match_orders(moves, decisions)
            forecast_checks[name] = verify_forecasts(selected_policy, daily, moves, decisions)
            moves["policy"] = decisions["policy"] = name
            new_frames.append(moves)
            decision_frames.append(decisions)
            if selected_policy.inputs_log:
                log = pd.DataFrame(selected_policy.candidate_log)
                inputs = pd.DataFrame(selected_policy.inputs_log)
                trace_checks[name] = verify_candidate_journal(log, inputs, errors[method], rates, decisions)
                ledger_frames.append(log.assign(policy=name))
                input_frames.append(inputs.assign(policy=name))

    # Published alternatives are brought in as diagnostics after calibration.
    published = pd.read_csv(GUARD / "movements.csv")
    publish_frames = [published.loc[published["policy"].eq(name)].reset_index(drop=True)
                      for name in ("guard_only", "guard_with_starter")]
    published_forecast = pd.read_csv(ENGINE / "movements.csv")
    publish_frames.append(published_forecast.loc[published_forecast["policy"].eq("recommendation")]
                          .assign(policy="boosting_v1").reset_index(drop=True))
    for old in publish_frames:
        validate_comparability(baseline, old)
    reruns = pd.concat(new_frames, ignore_index=True)
    physical, volumes = aggregate(pd.concat([reruns, *publish_frames], ignore_index=True))
    by_sku = financial_table(volumes, rates)
    totals = policy_summary(by_sku)
    indexed = totals.set_index("policy")
    assert indexed["potential_demand_qty"].eq(indexed.loc["baseline", "potential_demand_qty"]).all()
    published_reference = parse(REFERENCE)
    if sha256(rate_path) == sha256(RATES):
        for name in ("baseline", "guard_only", "guard_with_starter", "boosting_v1"):
            assert indexed.loc[name, "product_result_kopecks"] == cents(published_reference["policies"][name]["net_result"])
        assert int(indexed.loc["guard_with_starter", "result_delta_kopecks"]) == 278000

    unit_cost = pd.DataFrame([{"sku_id": sku, "product_name": catalog.loc[sku, "product_name"],
                               "sale_rub": f"{Decimal(cost.sale) / 100:.2f}",
                               "purchase_rub": f"{Decimal(cost.purchase) / 100:.2f}",
                               "disposal_rub": f"{Decimal(cost.disposal) / 100:.2f}",
                               "salvage_rub": f"{Decimal(cost.salvage) / 100:.2f}",
                               "Cu_rub": f"{Decimal(cost.shortage) / 100:.2f}",
                               "Co_rub": f"{Decimal(cost.writeoff) / 100:.2f}",
                               "reference_q": cost.reference_quantile,
                               "scope": "core" if sku in core else "late_calendar" if sku == LATE_SKU else "not_admitted"}
                              for sku, cost in rates.items()])
    all_inputs = pd.concat(input_frames, ignore_index=True)
    all_options = pd.concat(ledger_frames, ignore_index=True)
    is_primary_diag = all_inputs["policy"].eq(primary + "_economic_diagnostic")
    example = all_inputs.loc[is_primary_diag & all_inputs["selected_qty"].ne(all_inputs["calendar_qty"])].head(1)
    if example.empty:
        example = all_inputs.loc[is_primary_diag].head(1)
    if not example.empty:
        control = example.iloc[0].to_dict()
        control["candidates"] = all_options.loc[
            all_options["policy"].eq(control["policy"]) & all_options["as_of_date"].eq(control["as_of_date"]) &
            all_options["sku_id"].eq(control["sku_id"])
        ].to_dict("records")
        post = reruns.loc[reruns["policy"].eq(control["policy"]) & reruns["date"].eq(control["target_date"]) &
                          reruns["sku_id"].eq(control["sku_id"]), COUNT_FIELDS]
        control["realized_target_day_evaluation"] = post.iloc[0].to_dict()
        control["expected_averaging_count"] = params["scenario_count"]
        write_json(output / "trace_example.json", control)
    for col in ("forecast_d1_d2_d3", "lots", "known"):
        all_inputs[col] = all_inputs[col].map(lambda value: json.dumps(value, ensure_ascii=False))

    files = {"unit_costs": unit_cost, "calibration": scores, "quantile_diagnostic_2024": quantiles,
             "policies_2025": totals, "by_sku_2025": by_sku, "service_2025": physical,
             "decisions": pd.concat(decision_frames, ignore_index=True), "movements": reruns,
             "candidate_expectations": all_options, "decision_inputs": all_inputs}
    for name, frame in files.items():
        if name in ("decisions", "movements", "candidate_expectations", "decision_inputs"):
            frame.to_csv(output / f"{name}.csv.gz", index=False,
                         compression={"method": "gzip", "compresslevel": 6, "mtime": 0})
        else:
            frame.to_csv(output / f"{name}.csv", index=False)
    candidate = indexed.loc[primary + "_economic"]
    selected = primary + "_economic" if candidate["meets_money_and_h3"] else "baseline"
    verify = {"passed": True, "initial_conditions": opening, "calibration_pairs": len(cal_base),
              "evaluation_pairs": int(physical.loc[physical["group"].eq("all"), "pairs"].iloc[0]),
              "forecast_checks": forecast_checks, "baseline_reproduction": baseline_check,
              "candidate_journal_replay_skus": trace_checks, "unit_cost_checks": minimum_cases(rates),
              "selected_2024": primary + "_economic", "decision_after_2025": selected,
              "primary_active_skus": sorted(radii), "diagnostic_radius": int(diagnostic_radius),
              "primary_unmet_delta": int(candidate["unmet_delta_qty"]),
              "primary_writeoff_delta": int(candidate["writeoff_delta_qty"]),
              "primary_result_delta_rub": candidate["result_delta_rub"],
              "guard_with_starter_result_delta_rub": indexed.loc["guard_with_starter", "result_delta_rub"],
              "version": {"python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__,
                          "sklearn": sklearn.__version__},
              "inputs_sha256": {p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p): sha256(p)
                                for p in (PROTOCOL, rate_path, forecast_path, FORECAST_DIR / "verification.json",
                                          ENGINE / "run_procurement.py", ENGINE / "recommend_order.py",
                                          ENGINE / "compare_median.py", ENGINE / "movements.csv",
                                          GUARD / "movements.csv", REFERENCE, HERE / "policy.py", Path(__file__).resolve())},
              "forecast_release_hashes": manifest["input_hashes"],
              "frozen_sha256": sha256(frozen_path),
              "outputs_sha256": {file.name: sha256(file) for file in sorted(output.iterdir()) if file.is_file()}}
    write_json(output / "verification.json", verify)
    print(totals[["policy", "sold_qty", "wasted_qty", "unmet_demand_qty", "result_delta_rub",
                  "meets_money_and_h3"]].to_string(index=False))
    print(f"Решение по применению: {selected}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--rates", type=Path, default=RATES)
    options = parser.parse_args()
    final = options.output.resolve()
    final.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".econ-run-", dir=final) as temporary:
        staging = Path(temporary)
        run(staging, options.rates.resolve())
        # Publish the evidence manifest last, after every included output is available.
        for artifact in sorted(staging.iterdir(), key=lambda file: file.name == "verification.json"):
            artifact.replace(final / artifact.name)
