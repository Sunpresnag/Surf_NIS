# Surf_NIS
ML-based sales forecasting and inventory replenishment recommendations for a coffee shop network. HSE Business Informatics academic project.

## План заказа для Surf Coffee Seasons

[Открыть описание и инструкцию](web/planner/README.md). Для работы без сервера скачайте `web/planner/index.html` и откройте его в браузере. В плане видны прогноз исходной модели, доступные партии и решение управляющего. Демонстрационные сценарии построены на синтетических данных.

[Материалы для отчёта и защиты](docs/planner/README.md) включают спецификацию, BPMN текущего и целевого процессов, архитектуру, модель данных, примеры CSV, приёмочные проверки и пять слайдов с заметками. [Инструкция для публикации на сервере RDAN](deploy/surf/README.md).

Вкладка «Прогноз по CSV» обучает бустинг Surf из [истории продаж](web/planner/data/sales-forecast-example.csv), выдаёт прогноз D+2 и показывает медиану для сравнения. Во вкладке сравнения доступен [отдельный прогон Min–Max](outputs/surf_seasons_d2_procurement_minmax/README.md), включая границы по товарам и сравнение с календарной базой.

Во вкладке «История» можно собрать дашборды из прежних заказов и прогнозов и добавить фактические продажи. [Форматы и примеры для импорта](docs/planner/data-contracts/csv.md#5-история-заказов-прогнозов-и-фактов)
