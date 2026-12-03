"""Reproduce the exploratory analysis of the verified Surf Coffee Seasons D+2 release."""

import argparse
import hashlib
import json
import runpy
from datetime import timedelta
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.dates import DateFormatter, MonthLocator
from matplotlib.ticker import PercentFormatter


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT.parent / "surf_seasons_2024_2025_d2"
KEY = ["date", "sku_id"]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
DEMAND_COLOR = "#385A7C"
SALES_COLOR = "#138476"
MORNING_COLOR = "#C37F36"
AFTERNOON_COLOR = "#7663A7"


def load_inputs(root):
    verified = json.loads((root / "verification.json").read_text(encoding="utf-8"))
    assert verified["passed"], "D+2 verification is required."
    columns = {
        "daily.csv": ["date"], "simulation_truth.csv": ["date"], "Product_Dictionary.csv": [],
        "features_d2.csv": ["as_of_date", "target_date"], "orders.csv": [], "receipts.csv": [],
    }
    tables = {}
    for filename, dates in columns.items():
        path = root / filename
        with path.open("rb") as handle:
            assert hashlib.file_digest(handle, "sha256").hexdigest() == verified["csv_hashes"][filename], filename
        tables[filename] = pd.read_csv(path, parse_dates=dates)
    return tables, verified


def audit(tables, verified):
    daily = tables["daily.csv"]
    truth = tables["simulation_truth.csv"]
    catalog = tables["Product_Dictionary.csv"]
    features = tables["features_d2.csv"]
    orders = tables["orders.csv"]
    receipts = tables["receipts.csv"]
    dates = pd.date_range(daily.date.min(), daily.date.max())
    complete_grid = pd.MultiIndex.from_product([dates, catalog.sku_id], names=KEY)
    observed_grid = pd.MultiIndex.from_frame(daily[KEY])
    posted = pd.to_datetime(orders.ordered_at).dt.tz_convert("Europe/Moscow")
    scheduled = pd.to_datetime(orders.scheduled_receipt_at).dt.tz_convert("Europe/Moscow")
    actual = orders.merge(receipts, on="order_id", how="inner", validate="one_to_one")
    feature_time = pd.to_datetime(features.as_of_at).dt.tz_convert("Europe/Moscow")
    as_of = pd.MultiIndex.from_arrays([features.as_of_date, features.sku_id], names=KEY)
    target = pd.MultiIndex.from_arrays([features.target_date, features.sku_id], names=KEY)
    prior = pd.MultiIndex.from_arrays([features.as_of_date - pd.Timedelta(days=7), features.sku_id], names=KEY)
    placed = pd.MultiIndex.from_arrays([features.as_of_date - pd.Timedelta(days=1), features.sku_id], names=KEY)
    daily_index = daily.set_index(KEY)
    lag_missing = features.sold_7_days_before_as_of_qty.isna()
    table = daily.merge(truth, on=KEY, how="inner", validate="one_to_one")
    table = table.merge(catalog[["sku_id", "shelf_life_days"]], on="sku_id", validate="many_to_one")
    table["lost_before_qty"] = table.demand_before_arrival_qty - table.sold_before_arrival_qty
    table["lost_after_qty"] = table.demand_after_arrival_qty - table.sold_after_arrival_qty
    table["zero_demand_row"] = table.potential_demand_qty.eq(0)
    table["zero_sales_positive_demand_row"] = table.sold_qty.eq(0) & table.potential_demand_qty.gt(0)
    table["zero_sales_row"] = table.sold_qty.eq(0)
    table["shortage_row"] = table.unmet_demand_qty.gt(0)

    checks = []

    def check(name, matches, detail):
        assert bool(matches), f"{name}: {detail}"
        checks.append(dict(check=name, result="pass", detail=detail))

    check("release_hashes", True, "Six CSV inputs match the verified release SHA-256 manifest.")
    check("unique_full_daily_grid", observed_grid.is_unique and observed_grid.sort_values().equals(complete_grid.sort_values())
          and len(catalog) == verified["sku_count"] and len(daily) == verified["daily_rows"],
          f"{len(dates)} dates × {len(catalog)} SKUs = {len(daily)} rows.")
    check("daily_no_missing", not daily.isna().any().any(), "No missing values in the daily panel.")
    check("truth_keys", len(table) == len(truth) == len(daily) and not truth.isna().any().any(),
          "Demand diagnostics join every daily row at the exact date–SKU key.")
    daily_flows = daily.select_dtypes(include="number")
    check("nonnegative_integer_flows", daily_flows.ge(0).all().all() and (daily_flows % 1).eq(0).all().all(),
          "Daily quantities are nonnegative integers.")
    check("stock_balance", (daily.opening_stock_qty + daily.received_qty - daily.sold_qty - daily.wasted_qty)
          .eq(daily.closing_stock_qty).all(), "Opening + receipts − sales − waste = closing for all rows.")
    previous_close = daily.sort_values(KEY).groupby("sku_id").closing_stock_qty.shift(fill_value=0)
    check("stock_continuity", previous_close.eq(daily.opening_stock_qty).all(), "Opening equals the previous close.")
    check("daily_and_intraday_demand_balance", (table.lost_before_qty + table.lost_after_qty).eq(table.unmet_demand_qty).all()
          and (table.sold_before_arrival_qty + table.sold_after_arrival_qty).eq(table.sold_qty).all()
          and (table.demand_before_arrival_qty + table.demand_after_arrival_qty).eq(table.potential_demand_qty).all()
          and table[["lost_before_qty", "lost_after_qty"]].ge(0).all().all(),
          "Demand, sales and unsatisfied quantities reconcile within both time windows.")
    check("order_receipt_calendar", (scheduled.dt.normalize() - posted.dt.normalize()).dt.days.eq(2).all()
          and posted.dt.hour.eq(23).all() and scheduled.dt.strftime("%H:%M").eq("11:00").all()
          and len(actual) == len(receipts) == verified["receipts"]
          and actual.received_at.eq(actual.scheduled_receipt_at).all()
          and actual.ordered_qty.eq(actual.received_qty).all(),
          f"{len(receipts)} receipts joined to orders at D+2, 11:00 Moscow time.")
    check("feature_time_and_keys", as_of.is_unique and target.is_unique and target.isin(observed_grid).all()
          and len(features) == verified["feature_rows"]
          and (features.target_date - features.as_of_date).dt.days.eq(2).all()
          and feature_time.dt.tz_localize(None).dt.normalize().eq(features.as_of_date).all()
          and feature_time.dt.strftime("%H:%M").eq("23:00").all(), f"{len(features)} unique forecast pairs.")
    check("feature_stock_and_sales_are_as_of", np.array_equal(features.sold_as_of_qty, daily_index.reindex(as_of).sold_qty)
          and np.array_equal(features.closing_stock_as_of_qty, daily_index.reindex(as_of).closing_stock_qty),
          "Current stock and sales match the known close at D.")
    check("feature_lag_missing_only_at_start", lag_missing.eq(features.as_of_date.lt(dates[0] + pd.Timedelta(days=7))).all()
          and np.array_equal(features.sold_7_days_before_as_of_qty, daily_index.reindex(prior).sold_qty, equal_nan=True)
          and int(features.isna().sum().sum()) == int(lag_missing.sum()),
          f"{int(lag_missing.sum())} blanks are expected from the first seven days × SKU.")
    check("feature_receipt_d1_already_placed", np.array_equal(features.known_receipt_d1_qty,
          daily_index.reindex(placed).placed_qty.fillna(0)), "The D+1 quantity equals the order placed on D−1.")
    check("no_forward_stock_weather_or_oracle_fields", not any(
        fragment in field.lower() for field in features for fragment in (
            "oracle", "potential_demand", "unmet_demand", "ordered_qty", "received_qty",
            "weather", "temp_", "precip", "event_demand_impact",
        )), "Raw current-day target quantities, historical weather and labels are stored outside features.")
    return table, pd.DataFrame(checks)


def by_product(table, keys):
    result = table.groupby(keys, sort=True).agg(
        sku_days=("sku_id", "size"), skus=("sku_id", "nunique"),
        placed_qty=("placed_qty", "sum"), received_qty=("received_qty", "sum"), sold_qty=("sold_qty", "sum"),
        potential_demand_qty=("potential_demand_qty", "sum"), wasted_qty=("wasted_qty", "sum"),
        unmet_demand_qty=("unmet_demand_qty", "sum"), shortage_rows=("shortage_row", "sum"),
        lost_before_qty=("lost_before_qty", "sum"), lost_after_qty=("lost_after_qty", "sum"),
        zero_demand_rows=("zero_demand_row", "sum"),
        zero_sales_rows=("zero_sales_row", "sum"),
        zero_sales_positive_demand_rows=("zero_sales_positive_demand_row", "sum"),
    )
    result["sold_per_sku_day"] = result.sold_qty / result.sku_days
    result["zero_sales_rate"] = result.zero_sales_rows / result.sku_days
    result["zero_demand_rate"] = result.zero_demand_rows / result.sku_days
    result["zero_sales_positive_demand_rate"] = result.zero_sales_positive_demand_rows / result.sku_days
    result["unmet_demand_rate"] = result.unmet_demand_qty / result.potential_demand_qty
    result["unmet_before_share_of_daily_demand"] = result.lost_before_qty / result.potential_demand_qty
    result["unmet_after_share_of_daily_demand"] = result.lost_after_qty / result.potential_demand_qty
    result["waste_rate_of_receipts"] = result.wasted_qty / result.received_qty
    return result.reset_index()


def calendar_views(table):
    day = (table.groupby("date")[["sold_qty", "potential_demand_qty"]].sum().reset_index()
           .assign(year=lambda df: df.date.dt.year, weekday=lambda df: df.date.dt.weekday,
                   month=lambda df: df.date.dt.to_period("M").dt.to_timestamp()))
    first_receipt = table.loc[table.received_qty.gt(0), "date"].min()
    typical = day.loc[day.date.ge(first_receipt)].copy()
    weekday = typical.groupby(["year", "weekday"]).agg(
        days=("date", "size"), mean_sold_qty=("sold_qty", "mean"),
        mean_demand_qty=("potential_demand_qty", "mean"),
    ).reset_index()
    weekday["weekday_name"] = weekday.weekday.map(dict(enumerate(WEEKDAYS)))
    monthly = typical.groupby("month").agg(
        days=("date", "size"), mean_sold_qty=("sold_qty", "mean"),
        mean_demand_qty=("potential_demand_qty", "mean"),
    ).reset_index()
    return day, typical, first_receipt, weekday, monthly


def anomalies(typical, startup):
    results = []
    for name in ("sold_qty", "potential_demand_qty"):
        groups = typical.groupby(["year", "weekday"])[name]
        q1 = groups.transform("quantile", q=0.25)
        q3 = groups.transform("quantile", q=0.75)
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        # A nonvarying middle half is not a suitable reference for fences.
        outside = q3.gt(q1) & (typical[name].lt(low) | typical[name].gt(high))
        flags = typical.loc[outside, ["date", "year", "weekday", name]].rename(columns={name: "value"})
        flags = flags.assign(series=name, lower_fence=low[outside], upper_fence=high[outside])
        flags["direction"] = np.where(flags.value.lt(flags.lower_fence), "low", "high")
        results.append(flags)
    initial = startup[["date", "year", "weekday", "sold_qty"]].rename(columns={"sold_qty": "value"})
    initial = initial.assign(series="sold_qty", lower_fence=np.nan, upper_fence=np.nan, direction="startup")
    return pd.concat([*results, initial], ignore_index=True).sort_values(["date", "series"])


def lag_correlations(table, first_receipt):
    rows = []
    for sku, part in table.loc[table.date.ge(first_receipt)].groupby("sku_id"):
        part = part.sort_values("date")
        row = dict(sku_id=sku)
        for field in ("sold_qty", "potential_demand_qty"):
            series = part[field]
            for lag in (2, 7):
                pairs = pd.DataFrame({"today": series, "lagged": series.shift(lag)}).dropna()
                r = pairs.today.corr(pairs.lagged) if pairs.nunique().gt(1).all() else np.nan
                row[f"{field}_r_lag_{lag}"] = r
        rows.append(row)
    return pd.DataFrame(rows)


def diagnose_zero_supply(sku, dates, source, v3):
    unavailable = sku.loc[sku.received_qty.eq(0), ["sku_id", "product_name", "category", "shelf_life_days",
                          "placed_qty", "received_qty", "potential_demand_qty", "unmet_demand_qty"]].copy()
    manifest = json.loads((source / "inputs_sha256.json").read_text(encoding="utf-8"))
    paths = ("baseline_v1/calibration_config.json", "inputs/external_model_config.json",
             "baseline_v1/generate_surf.py", "update_surf.py")
    for path in paths:
        assert hashlib.sha256((v3 / path).read_bytes()).hexdigest() == manifest[path], path
    cfg, external = (json.loads((v3 / p).read_text(encoding="utf-8")) for p in paths[:2])
    calendar = runpy.run_path(str(v3 / paths[2]))["calendar"]
    hour_weights = runpy.run_path(str(v3 / paths[3]))["hour_weights"]
    rules = json.loads((source / "assumptions.json").read_text(encoding="utf-8"))
    assert rules["initial_stock_qty"] == rules["initial_in_transit_qty"] == 0
    reference = {p["sku_id"]: p["reference_daily_orders"] for p in cfg["products"]}
    first, second = timedelta(days=rules["lead_days"]), timedelta(days=rules["lead_days"] + 1)

    maximals = []
    for row in unavailable.itertuples(index=False):
        coefficients = external["category_coefficients"][row.category]

        def planned(day):
            return (reference[row.sku_id] * cfg["weekday_factors"][day.weekday()]
                    * cfg["month_factors"][day.month - 1] * calendar(day)["holiday_factor"]
                    * (1 + cfg["annual_growth_2025"] * (day.year >= 2025)))

        def morning(day):
            return sum(hour_weights(coefficients, day)[:rules["receipt_hour"]])

        # With zero stock and transit, the quantity before rounding reduces to these terms.
        raw = []
        for day in dates.dt.date:
            target, following = day + first, day + second
            proposed = planned(target) * (1 - morning(target))
            if row.shelf_life_days == 2:
                proposed += planned(following) * morning(following)
            raw.append(proposed)
        maximals.append(float(max(raw)))
    unavailable["max_quantity_before_rounding"] = maximals
    unavailable["rounds_to_zero_all_days"] = unavailable.placed_qty.eq(0) & unavailable.max_quantity_before_rounding.lt(0.5)
    return unavailable


def plots(monthly, weekday, category, output):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.labelcolor": "#233247", "text.color": "#233247"})

    fig, ax = plt.subplots(figsize=(11, 4), layout="constrained")
    ax.plot(monthly.month, monthly.mean_demand_qty, color=DEMAND_COLOR, marker="o", ms=3, label="Потенциальный спрос")
    ax.plot(monthly.month, monthly.mean_sold_qty, color=SALES_COLOR, marker="o", ms=3, label="Продажи")
    ax.fill_between(monthly.month, monthly.mean_sold_qty, monthly.mean_demand_qty, color=DEMAND_COLOR, alpha=0.11)
    ax.set(title="Среднесуточный объём по месяцам", ylabel="Шт. в день по всем SKU", ylim=(0, None))
    ax.set_xlim(monthly.month.min() - pd.Timedelta(days=12), monthly.month.max() + pd.Timedelta(days=12))
    ax.xaxis.set_major_locator(MonthLocator(bymonth=[1, 4, 7, 10]))
    ax.xaxis.set_major_formatter(DateFormatter("%m.%Y"))
    ax.grid(axis="y", alpha=0.22)
    handles, labels = ax.get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=2, frameon=False)
    fig.savefig(output / "01_monthly.png", dpi=180)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4), sharey=True, layout="constrained")
    ymax = weekday[["mean_demand_qty", "mean_sold_qty"]].max().max() * 1.10
    for ax, (year, part) in zip(axes, weekday.groupby("year"), strict=True):
        ax.plot(part.weekday, part.mean_demand_qty, color=DEMAND_COLOR, marker="o", label="Потенциальный спрос")
        ax.plot(part.weekday, part.mean_sold_qty, color=SALES_COLOR, marker="s", label="Продажи")
        ax.set(title=str(year), ylim=(0, ymax))
        ax.set_xticks(range(7), WEEKDAYS)
        ax.grid(axis="y", alpha=0.22)
    axes[0].set_ylabel("Шт. в день по всем SKU")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.suptitle("Недельный профиль спроса и продаж")
    fig.legend(handles, labels, loc="outside lower center", ncols=2, frameon=False)
    fig.savefig(output / "02_weekday.png", dpi=180)
    plt.close(fig)

    ordered = category.sort_values("unmet_demand_rate")
    fig, (left, right) = plt.subplots(1, 2, figsize=(12, 4.3), sharey=True, layout="constrained")
    left.barh(ordered.category, ordered.zero_demand_rate, color=DEMAND_COLOR, label="Спроса не было")
    left.barh(ordered.category, ordered.zero_sales_positive_demand_rate, left=ordered.zero_demand_rate,
              color=AFTERNOON_COLOR, label="Спрос был")
    right.barh(ordered.category, ordered.unmet_before_share_of_daily_demand, color=MORNING_COLOR, label="До 11:00")
    right.barh(ordered.category, ordered.unmet_after_share_of_daily_demand,
               left=ordered.unmet_before_share_of_daily_demand, color=AFTERNOON_COLOR, label="С 11:00")
    left.set(title="Нулевые продажи", xlabel="Доля строк «дата — SKU»")
    right.set(title="Неудовлетворённый спрос", xlabel="Доля потенциального спроса, шт.")
    for ax in (left, right):
        ax.set_xlim(0, 1)
        ax.xaxis.set_major_formatter(PercentFormatter(1))
        ax.grid(axis="x", alpha=0.22)
        ax.set_axisbelow(True)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), ncols=2, frameon=False)
    fig.savefig(output / "03_categories.png", dpi=180)
    plt.close(fig)


def run(source, output, v3):
    if any(output.resolve().is_relative_to(release.resolve()) for release in (source, v3)):
        raise ValueError("Write analysis outputs outside both dataset releases.")
    tables, verified = load_inputs(source)
    table, checks = audit(tables, verified)
    category = by_product(table, ["category"])
    sku = by_product(table, ["category", "sku_id", "product_name", "shelf_life_days"])
    day, typical, first_receipt, weekday, monthly = calendar_views(table)
    flagged = anomalies(typical, day.loc[day.date.lt(first_receipt)])
    corr = lag_correlations(table, first_receipt)
    availability = diagnose_zero_supply(sku, day.date, source, v3)
    feature_dates = tables["features_d2.csv"].drop_duplicates("as_of_date")
    total_fields = ("sold_qty", "potential_demand_qty", "wasted_qty", "received_qty", "unmet_demand_qty",
                    "lost_before_qty", "lost_after_qty", "demand_before_arrival_qty", "demand_after_arrival_qty",
                    "zero_sales_row", "zero_demand_row", "zero_sales_positive_demand_row", "shortage_row")
    totals = {field: int(table[field].sum()) for field in total_fields}
    assert all(totals[field] == verified["totals"][field] for field in (
        "sold_qty", "potential_demand_qty", "wasted_qty", "received_qty", "unmet_demand_qty"))
    assert totals["zero_sales_row"] == totals["zero_demand_row"] + totals["zero_sales_positive_demand_row"]
    metrics = dict(
        daily_rows=len(table), feature_rows=len(tables["features_d2.csv"]), first_receipt=first_receipt.date().isoformat(),
        startup_days=int(day.date.lt(first_receipt).sum()), calendar_profile_days=len(typical), totals=totals,
        feature_dates=len(feature_dates), missing_lag_rows=int(tables["features_d2.csv"].sold_7_days_before_as_of_qty.isna().sum()),
        announced_nearby_event_dates=int(feature_dates.target_nearby_announced_events.gt(0).sum()),
        announced_road_closure_dates=int(feature_dates.target_announced_road_closure.eq(1).sum()),
        announced_metro_restriction_dates=int(feature_dates.target_announced_metro_restriction.eq(1).sum()),
        median_sku_lag_correlation={c: float(corr[c].median()) for c in corr if c != "sku_id"},
        sku_lag_correlation_defined={c: int(corr[c].notna().sum()) for c in corr if c != "sku_id"},
        zero_supply_skus=list(availability.sku_id), zero_supply_demand_qty=int(availability.potential_demand_qty.sum()),
        anomalies_by_series={k: int(v) for k, v in flagged.loc[flagged.direction.ne("startup"), "series"].value_counts().items()},
        input_csv_hashes={filename: verified["csv_hashes"][filename] for filename in tables},
    )
    output.mkdir(parents=True, exist_ok=True)
    for name, result in [("quality_checks", checks), ("categories", category), ("sku", sku),
                         ("weekday", weekday), ("monthly", monthly), ("anomalies", flagged),
                         ("lag_correlation", corr), ("zero_supply", availability)]:
        result.to_csv(output / f"{name}.csv", encoding="utf-8-sig", index=False, float_format="%.8f")
    (output / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    plots(monthly, weekday, category, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--v3", type=Path, help="v3 input release for the order rounding diagnosis")
    arguments = parser.parse_args()
    run(arguments.source, arguments.output, arguments.v3 or arguments.source.parent / "surf_merged_2024_2025_v3")
