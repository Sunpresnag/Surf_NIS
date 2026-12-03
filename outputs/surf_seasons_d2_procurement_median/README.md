# Повторная симуляция закупок D+2 с медианным прогнозом

В прежней политике заменён прогноз на T = D+2 для 20 SKU. Медиана рассчитывается по закрытым продажам того же дня недели с начала 2024 г. В 2025 г. используются продажи собственной политики. Первый прогноз совпадает с проверкой модели на общей истории. Для `SURF_028` сохранено прежнее правило. Базовый сценарий повторно сверяется с исходным выпуском. [Протокол](../32_%D0%A0%D0%B0%D0%B7%D0%B4%D0%B5%D0%BB_3_3_2_%D0%A0%D0%B5%D1%82%D1%80%D0%BE%D1%81%D0%BF%D0%B5%D0%BA%D1%82%D0%B8%D0%B2%D0%BD%D0%B0%D1%8F_%D0%B0%D0%BF%D1%80%D0%BE%D0%B1%D0%B0%D1%86%D0%B8%D1%8F.md).

Из корня проекта, в Python 3.12 с [зависимостями первой итерации](../surf_seasons_d2_models/requirements.txt)

```sh
python3 outputs/surf_seasons_d2_procurement/compare_median.py
python3 outputs/surf_seasons_finance/evaluate_simulation.py \
  --volumes outputs/surf_seasons_d2_procurement_median/finance_volumes.csv \
  --comparison-policy weekday_median_v2 \
  --output outputs/surf_seasons_d2_procurement_median/sensitivity.csv
```

В рабочем проекте ранее установленные зависимости доступны через `PYTHONPATH=work/surf_audit_20261115/pylibs`. Для доступа к фактическим ценам калькулятор принимает локальный файл по шаблону первой версии через аргумент `--rates`. [Шаблон цен](../surf_seasons_finance/rates_template.json).

| Файл | Содержание |
|---|---|
| `comparison.csv` | Свод по трём политикам, категориям и позднему SKU. |
| `forecast_history.csv` | 365 отсечений по 20 SKU, последняя дата того же дня недели и воспроизводимая медиана. |
| `movements.csv`, `decisions.csv` | Движение запасов и заказы версии с медианой. |
| `verification.json` | Контрольные суммы исходных прогонов, паритет начальных условий и проверка H3. |
| `finance_volumes.csv` | Физические объёмы по SKU для всех трёх политик. |
| `sensitivity.csv` | Условные результаты календарной базы и медианной политики на трёх ценах. |
