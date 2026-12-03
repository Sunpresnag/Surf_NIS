"""Plot the monthly test MAE on common D+2 forecast keys."""

import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator, FuncFormatter


HERE = Path(__file__).resolve().parent
LABELS = {
    "seasonal_naive": "Недельный ориентир",
    "sarima": "SARIMA",
    "weekday_median": "Медиана по дню недели",
    "boost_history_calendar": "Бустинг с календарём",
    "boost_events": "Бустинг с событиями",
    "boost_weather": "Бустинг с погодным прокси",
}


def main():
    proof = json.loads((HERE / "verification.json").read_text())
    styles = {
        "seasonal_naive": ("#777A80", "--", 1.4),
        "sarima": ("#2E5C87", "-", 1.6),
        "weekday_median": ("#A55C2B", "-.", 1.6),
        proof["selected_2024_advanced"]: ("#157668", "-", 2.5),
    }
    series = {model: {} for model in styles}
    with (HERE / "metrics.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            if row["split"] == "test" and row["group"].startswith("month:") and row["model"] in series:
                series[row["model"]][int(row["group"].split(":")[1])] = float(row["mae"])
    month_numbers = list(range(1, 13))
    fig, ax = plt.subplots(figsize=(9.2, 5.0), layout="constrained")
    for model, values in series.items():
        assert sorted(values) == month_numbers
        color, linestyle, width = styles[model]
        ax.plot(month_numbers, [values[m] for m in month_numbers], label=LABELS[model], color=color,
                linestyle=linestyle, linewidth=width, marker="o", markersize=3.7)
    ax.set_title("Ошибка прогноза продаж на D+2 по месяцам 2025 года", loc="left",
                 fontsize=14, fontweight="bold", pad=15)
    ax.set_ylabel("MAE, шт. на SKU в день")
    ax.set_xticks(month_numbers, ["Янв", "Фев", "Мар", "Апр", "Май", "Июн",
                                 "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек"])
    ax.yaxis.set_major_locator(MultipleLocator(0.2))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:.1f}".replace(".", ",")))
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.20)
    ax.legend(loc="upper left", bbox_to_anchor=(0, -0.1), ncol=2, frameon=False)
    fig.savefig(HERE / "monthly_mae.png", dpi=180, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
