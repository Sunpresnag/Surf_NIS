# Защитный минимум и стартовый заказ D+2

Защитный минимум — доля заказа по календарному правилу в тех же условиях наличия. Доли подбираются по каждому SKU осенью 2024 г. при сохранении числа списанных единиц и снижении дефицита. Затем замороженный выбор проверяется на 2025 г. В одном из двух прогонов добавляется стартовый заказ 1 шт. позднего SKU. [Протокол](../38_%D0%9F%D1%80%D0%BE%D1%82%D0%BE%D0%BA%D0%BE%D0%BB_%D0%B7%D0%B0%D1%89%D0%B8%D1%82%D0%BD%D0%BE%D0%B3%D0%BE_%D0%BC%D0%B8%D0%BD%D0%B8%D0%BC%D1%83%D0%BC%D0%B0_%D0%B7%D0%B0%D0%BA%D1%83%D0%BF%D0%BE%D0%BA.md).

Команды из корня проекта в Python 3.12 с [зависимостями симуляции](../surf_seasons_d2_models/requirements.txt)

```sh
python3 outputs/surf_seasons_d2_procurement/compare_median.py
python3 outputs/surf_seasons_d2_procurement/compare_guard.py
python3 outputs/surf_seasons_finance/evaluate_simulation.py \
  --volumes outputs/surf_seasons_d2_procurement_guard/finance_volumes.csv \
  --comparison-policy guard_with_starter \
  --output outputs/surf_seasons_d2_procurement_guard/sensitivity_with_starter.csv
```

| Файл | Содержание |
|---|---|
| `calibration_by_sku.csv` | 20 SKU и четыре кандидата по каждой позиции, исходные показатели и выбранная доля. |
| `comparison.csv` | Показатели календарной базы, двух предыдущих политик и двух вариантов с минимумом. |
| `decisions.csv` | Количество заказа, медианная рекомендация, календарный ориентир, защитный порог и признак стартовой поставки. |
| `movements.csv` | Дневной спрос, движение по двум защитным политикам и фактические в симуляции продажи. |
| `finance_volumes.csv`, `sensitivity_with_starter.csv` | Объёмы по SKU и расчёт по условным ценам. |
| `verification.json` | Параметры, общие ключи, хеши и сравнение по условиям H3. |
