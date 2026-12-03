"""Local Streamlit interface for Surf Coffee Seasons."""

import os
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_data import import_release
from manager import CONTROL_DAY, METHODS, STATUS, Manager
from storage import DEFAULT_DB, DataError, ZONE

DB = Path(os.environ.get("SURF_IAS_DB", DEFAULT_DB))
HISTORY_FIELDS = {
    "sold_qty": "Продано", "received_qty": "Приёмки", "wasted_qty": "Списано",
    "closing_stock_qty": "Остаток на закрытие",
}
SIMULATION_FIELDS = {"potential_demand_qty": "Потенциальный спрос", "unmet_demand_qty": "Неудовлетворённый спрос"}


def units(value, decimals=0):
    if value is None:
        return "—"
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",") + " шт."


def short_day(value):
    return date.fromisoformat(str(value)).strftime("%d.%m.%Y")


def moment(value):
    return datetime.fromisoformat(value).astimezone(ZONE).strftime("%d.%m.%Y, %H:%M МСК")


def product_picker(manager, *, key, include_all=False, category=None):
    products = manager.products
    available = [sku for sku, item in products.items() if category is None or item["category"] == category]
    options = ([None] if include_all else []) + available
    default = options.index("SURF_004") if not include_all and "SURF_004" in options else 0
    return st.selectbox("Товар", options, index=default, key=key,
                        format_func=lambda sku: f"{products[sku]['product_name']} · {sku}" if sku else "Все товары")


def history_page(manager, method):
    st.header("Движение товаров")
    filters = st.columns([1.25, 1, 1.35])
    with filters[0]:
        period = st.date_input("Период закрытых дней", value=(manager.last_date - timedelta(days=29), manager.last_date),
                               min_value=manager.first_date, max_value=manager.last_date, format="DD.MM.YYYY", key="history_range")
    with filters[1]:
        categories = sorted({product["category"] for product in manager.products.values()})
        category = st.selectbox("Категория", [None, *categories], format_func=lambda value: value or "Все категории",
                                key="history_category")
    with filters[2]:
        sku = product_picker(manager, key="history_sku", include_all=True, category=category)
    simulation = st.toggle("Режим симуляции · показать скрытый спрос", key="history_truth")
    if len(period) != 2:
        st.info("Выберите начало и конец периода.")
        return
    start, end = period
    observations, deviations, mismatch = manager.historical(start, end, sku=sku, category=category,
                                                              simulation=simulation, method=method)
    if not observations:
        st.info("В выбранном периоде нет закрытых наблюдений для этих фильтров.")
        return

    frame = pd.DataFrame(observations)
    labels = HISTORY_FIELDS | (SIMULATION_FIELDS if simulation else {})
    sums = frame.groupby("date", sort=True)[list(labels)].sum()
    st.caption(f"{short_day(start)}–{short_day(end)} · закрытие в 23:00 МСК · {len(observations):,} строк".replace(",", " "))
    metrics = st.columns(4)
    for cell, (key, label) in zip(metrics, HISTORY_FIELDS.items()):
        value = int(sums[key].iloc[-1] if key == "closing_stock_qty" else sums[key].sum())
        cell.metric(label + (" · последний день" if key == "closing_stock_qty" else ""), units(value))
    choices = st.multiselect("Показатели дневного графика", list(labels), default=list(HISTORY_FIELDS),
                             format_func=labels.get, key=f"history_series_{simulation}")
    if choices:
        graph = sums[choices].rename(columns=labels)
        graph.index = pd.to_datetime(graph.index)
        st.line_chart(graph, x_label="Дата закрытия", y_label="шт.")
    if simulation:
        st.caption("Потенциальный спрос и дефицит — значения синтетической симуляции.")
    with st.expander("Дневные строки"):
        columns = {"date": "Дата", "sku_id": "SKU", "product_name": "Товар", "category": "Категория"} | {
            key: value + ", шт." for key, value in labels.items()}
        st.dataframe(frame[list(columns)].rename(columns=columns), hide_index=True, width="stretch")

    st.subheader("Прогноз и закрытые продажи")
    if mismatch:
        st.warning(mismatch)
    if not deviations:
        st.info("Для закрытых дней этого периода прогнозов выбранной модели и записей в журнале нет.")
        return
    details = pd.DataFrame(deviations)
    archive = details[details["source"] == METHODS[method]]
    comparison = archive if len(archive) else details
    a, b = st.columns(2)
    a.metric("MAE по показанному архиву" if len(archive) else "MAE по записям журнала",
             units(comparison["error"].abs().mean(), 2))
    b.metric("Прогнозов в расчёте MAE", len(comparison))
    st.caption("Отклонение = прогноз минус закрытые продажи. Сохранённые расчёты отображаются отдельными строками.")
    columns = {"target_date": "Целевая дата", "as_of_at": "Выпуск прогноза", "sku_id": "SKU",
               "source": "Модель", "forecast_sales_qty": "Прогноз, шт.", "sold_qty": "Продано, шт.",
               "error": "Отклонение, шт."}
    details["as_of_at"] = details["as_of_at"].map(moment)
    st.dataframe(details[list(columns)].rename(columns=columns), hide_index=True, width="stretch")


def forecast_page(manager, plan):
    st.header("Прогноз продаж")
    sku = product_picker(manager, key="forecast_sku")
    item = plan["items"][sku]
    st.caption(f"Выпуск на {moment(plan['as_of_at'])} · {item['forecast_source']}")
    a, b, c = st.columns(3)
    a.metric("Продажи D+2", units(item["forecast_sales_qty"], 2))
    b.metric("Списания новой партии · оценка", units(item["conditional_waste_qty"], 2))
    c.metric("Целевая дата", short_day(plan["target"]))
    st.caption("Списание оценено по FIFO при рекомендованном заказе и точечном прогнозе. Интервал прогноза в архиве отсутствует.")
    horizon = []
    for index, (day, value) in enumerate(item["projected_sales"].items(), start=1):
        method = item["forecast_source"] if index == 2 else "Продажи того же дня неделей ранее"
        horizon.append({"Горизонт": f"D+{index}", "Дата": short_day(day), "Продажи, шт.": value,
                        "Метод": method, "Статус": "Доступен" if value is not None else "Прогноз недоступен"})
    st.dataframe(pd.DataFrame(horizon), hide_index=True, width="stretch",
                 column_config={"Продажи, шт.": st.column_config.NumberColumn(format="%.2f")})


def order_page(manager, day, method):
    st.header("Заказ на поставку")
    left, right = st.columns([1.5, 1])
    with left:
        sku = product_picker(manager, key="order_sku")
    with right:
        missing = st.toggle("Учебный пример · нет снимка остатка", key="missing_stock")
    plan = manager.calculate(day, method, missing_sku=sku if missing else None)
    item = plan["items"][sku]
    if plan["warning"]:
        st.warning(plan["warning"])
    latest = manager.decisions(plan["run_id"])
    prior = latest.get(sku)
    qty = item["recommended_order_qty"]
    a, b, c, d = st.columns(4)
    a.metric("Рекомендуется", units(qty))
    saved_metric = b.empty()
    saved_metric.metric("Решение управляющего", units(prior["manager_order_qty"]) if prior else "—")
    c.metric("Пригодный запас на D", units(item["closing_stock_qty"]))
    d.metric("В пути на D+1", units(item["known_receipt_d1_qty"]))
    st.caption(f"Расчёт на {moment(plan['as_of_at'])} · приёмка при заказе {moment(item['receipt_if_ordered_at'])}")
    st.markdown(f"**{STATUS[item['status']]}**")
    if item["explanation"]:
        st.write(item["explanation"])

    with st.expander("Пригодные партии и заказы в пути"):
        stock = item["stock"]
        if stock:
            detail = [{"Партия": row["batch_id"], "Пригодно, шт.": row["usable_qty"],
                       "Приёмка": moment(row["received_at"]), "Годен до": moment(row["expires_at"])} for row in stock]
            st.dataframe(pd.DataFrame(detail), hide_index=True, width="stretch")
        else:
            st.write("Нет снимка пригодного остатка." if stock is None else "Пригодных остатков нет.")
        incoming = [{"Заказ": row["order_id"], "Количество, шт.": row["ordered_qty"],
                     "Ожидается": moment(row["scheduled_receipt_at"])} for row in item["incoming"]]
        if incoming:
            st.dataframe(pd.DataFrame(incoming), hide_index=True, width="stretch")
        else:
            st.write("Открытых заказов на момент расчёта нет.")

    if qty is not None and not missing:
        st.subheader("Решение управляющего")
        form_id = f"decision_{plan['run_id']}_{sku}"
        with st.form(form_id):
            default = prior["manager_order_qty"] if prior else qty
            amount = st.number_input("Итоговый заказ, шт.", min_value=0, value=default, step=1, key=f"{form_id}_amount")
            reason = st.text_input("Причина корректировки", value=(prior["reason"] or "") if prior else "",
                                   max_chars=500, key=f"{form_id}_reason")
            save = st.form_submit_button("Сохранить решение", type="primary")
        if save:
            try:
                manager.decide(plan, sku, int(amount), reason)
            except DataError as exc:
                st.error(str(exc))
            else:
                st.success(f"Решение сохранено · {units(amount)}.")
                saved_metric.metric("Решение управляющего", units(amount))
                latest = manager.decisions(plan["run_id"])

    st.subheader("Рекомендации по ассортименту")
    table = [{"SKU": row["sku_id"], "Товар": row["product_name"], "Прогноз D+2, шт.": row["forecast_sales_qty"],
              "Рекомендация, шт.": row["recommended_order_qty"],
              "Решение, шт.": latest.get(row["sku_id"], {}).get("manager_order_qty"),
              "Статус": STATUS[row["status"]]} for row in plan["items"].values()]
    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch",
                 column_config={"Прогноз D+2, шт.": st.column_config.NumberColumn(format="%.2f")})
    if not missing:
        export_count = sum(row["manager_order_qty"] > 0 for row in latest.values())
        st.caption(f"Заказов к переносу в портал: {export_count}. Выгрузка включает сохранённые положительные количества.")
        st.download_button("Скачать заказ CSV", manager.export(plan),
                           file_name=f"surf-order-{plan['target'].isoformat()}.csv", mime="text/csv",
                           disabled=not export_count, key="order_download")


def app():
    st.set_page_config(page_title="Surf Coffee Seasons · закупки", layout="wide")
    st.title("Surf Coffee Seasons")
    st.markdown("Закупки готовой еды · Охотный Ряд, 2")
    try:
        manager = Manager(DB)
    except DataError as exc:
        st.warning(str(exc))
        if st.button("Загрузить проверенный выпуск D+2", type="primary", key="bootstrap"):
            try:
                import_release(DB)
            except DataError as error:
                st.error(str(error))
            else:
                st.rerun()
        return
    except sqlite3.Error as exc:
        st.error(f"Не удалось прочитать хранилище SQLite: {exc}")
        return
    side = st.sidebar
    side.header("Данные и расчёт")
    side.caption("Синтетический выпуск 2024–2025")
    side.write(f"{short_day(manager.first_date)}–{short_day(manager.last_date)} · {len(manager.products)} SKU")
    side.caption(f"Загружено {moment(manager.info['imported_at'])}")
    with side.expander("Версия выпуска"):
        st.code(manager.release, language=None)
    sections = ("История", "Прогноз", "Заказ")
    section = st.radio("Раздел", sections, horizontal=True, key="section", label_visibility="collapsed")
    initial = min(max(CONTROL_DAY, manager.first_date), manager.last_cutoff)
    day = side.date_input("Дата заказа D", value=initial, min_value=manager.first_date, max_value=manager.last_cutoff,
                          format="DD.MM.YYYY", key="order_day", disabled=section == "История")
    method = side.selectbox("Модель D+2", list(METHODS), index=3, format_func=METHODS.get, key="forecast_model")
    side.caption("Отсечение D · 23:00 МСК. Приёмка D+2 · 11:00 МСК.")
    try:
        if section == "История":
            history_page(manager, method)
        elif section == "Прогноз":
            plan = manager.calculate(day, method)
            if plan["warning"]:
                st.warning(plan["warning"])
            forecast_page(manager, plan)
        else:
            order_page(manager, day, method)
    except (DataError, OSError) as exc:
        st.error(str(exc))


if __name__ == "__main__":
    app()
