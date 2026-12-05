"""Draw the external D+2 forecast comparison from the saved evaluation."""
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator

HERE = Path(__file__).resolve().parent
METHODS = [
    ("t_minus_7", "Как неделю назад"),
    ("median4", "Медиана четырёх недель"),
    ("site_hgb", "Бустинг сайта"),
    ("hgb_availability", "Бустинг с историей наличия"),
]
GROUPS = [
    ("all", "Все дни", "#36276e"),
    ("no_stockout_06_21", "В наличии весь интервал", "#448976"),
    ("other", "Были часы без товара", "#c06a39"),
]


def main():
    report = json.loads((HERE / "forecast_metrics.json").read_text())
    with (HERE / "forecast_metrics.csv").open(newline="") as stream:
        metrics = {(r["group"], r["method"]): float(r["mae"]) for r in csv.DictReader(stream)}
    figure, axes = plt.subplots(1, 3, figsize=(12.6, 4.55), sharey=True)
    figure.subplots_adjust(left=.245, right=.95, top=.73, bottom=.22, wspace=.23)
    figure.text(.025, .91, "Как точно удалось предсказать продажи за два дня?", fontsize=21, weight="bold", color="#201b31")
    start = ".".join(reversed(report["protocol"]["test_start"].split("-")))
    end = ".".join(reversed(report["protocol"]["test_end"].split("-")))
    figure.text(.025, .826, f"FreshRetailNet-50K, магазин 0  ·  20 товаров  ·  {start} — {end}",
                fontsize=12, color="#534c60")
    limit = max(metrics.values()) * 1.28
    for axis, (group, title, color) in zip(axes, GROUPS, strict=True):
        values = [metrics[group, method] for method, _ in METHODS]
        axis.set_axisbelow(True)
        axis.grid(axis="x", color="#ece9ef")
        axis.barh(range(len(values)), values, height=.42, color=color)
        for index, value in enumerate(values):
            axis.text(value + limit * .015, index, f"{value:.3f}".replace(".", ","), va="center", fontsize=9)
        axis.set_xlim(0, limit)
        axis.xaxis.set_major_locator(MaxNLocator(3))
        axis.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}".replace(".", ",")))
        axis.set_title(f"{title}\n{report['coverage']['groups'][group]} пар «товар × день»", fontsize=11, loc="left")
        axis.spines[:].set_visible(False)
        axis.tick_params(axis="both", length=0, labelcolor="#524c5d")
    axes[0].set_yticks(range(len(METHODS)), [name for _, name in METHODS])
    axes[0].invert_yaxis()
    figure.text(.025, .07, "Средняя абсолютная ошибка в нормированных единицах продаж. Меньше — лучше. Наличие проверено с 06:00 до 22:00.",
                fontsize=10, color="#534c60")
    figure.savefig(HERE / "forecast-comparison.png", dpi=165, facecolor="white")
    plt.close(figure)


if __name__ == "__main__":
    main()
