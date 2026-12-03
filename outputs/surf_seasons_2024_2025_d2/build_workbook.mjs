import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const [root, previewDir, python] = process.argv.slice(2);
assert(root && previewDir && python, "Usage: node build_workbook.mjs DATA_DIR PREVIEW_DIR PYTHON");

const sheets = [
  ["daily.csv", "Данные", "Продажи и запасы по дням", "DailyD2", 3],
  ["orders.csv", "Заказы", "Размещённые заказы", "OrdersD2", 3],
  ["receipts.csv", "Приёмки", "Приёмки по размещённым заказам", "ReceiptsD2", 3],
  ["batches.csv", "Партии", "Движение и годность партий", "BatchesD2", 3],
  ["features_d2.csv", "Признаки D+2", "Признаки на момент заказа", "FeaturesD2", 5],
  ["simulation_truth.csv", "Спрос симуляции", "Потенциальный и неудовлетворённый спрос", "TruthD2", 3],
  ["Product_Dictionary.csv", "Товары", "Справочник 25 SKU", "ProductsD2", 2],
  ["External_Factors.csv", "Внешние факторы", "Исторические внешние факторы v3", "ExternalFactorsD2", 2],
];

const input = JSON.parse(execFileSync(python, ["-c", `
import csv, json, sys
from pathlib import Path
rows = {}
for name in sys.argv[2:]:
    with (Path(sys.argv[1]) / name).open(encoding="utf-8-sig", newline="") as handle:
        rows[name] = list(csv.reader(handle))
print(json.dumps(rows, ensure_ascii=False))
`, root, ...sheets.map(([filename]) => filename)], { encoding: "utf8", maxBuffer: 32 * 1024 * 1024 }));

const workbook = Workbook.create();
const summary = workbook.worksheets.add("Сводка");
const tables = new Map();
const dateFields = new Set(["date", "as_of_date", "target_date"]);
const ink = "#233B50";
const headers = "#F2F2F2";
const family = "Helvetica Neue";

function dateSerial(local) {
  // Excel displays Moscow wall time. The CSV retains the UTC offset.
  const iso = local.slice(0, 10) + (local.length === 10 ? "T00:00:00" : local.slice(10, 19));
  return Date.parse(`${iso}Z`) / 86_400_000 + 25_569;
}

function typed(field, value) {
  if (value === "") return null;
  if (dateFields.has(field) || field.endsWith("_at")) return dateSerial(value);
  if (/^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value)) return Number(value);
  return value;
}

function setup(sheet, title, columns) {
  sheet.showGridLines = false;
  sheet.getRange("A1:A2").format.columnWidth = 2.83203125;
  const heading = sheet.getRangeByIndexes(1, 1, 1, columns);
  heading.format.borders = { bottom: { color: "#B3C9D8", style: "thin" } };
  heading.format.rowHeight = 24;
  sheet.getRange("B2").values = [[title]];
  sheet.getRange("B2").format.font = { name: family, size: 14, color: ink, bold: true };
  sheet.getRange("B3").values = [[sheet.name]];
  sheet.getRange("B3").format.font = { name: family, size: 10, color: "#536879" };
  sheet.getRange("A5").values = [["x"]];
  sheet.getRange("A5").format.font = { name: family, size: 10, color: "#9FAFBB" };
}

function headerFormat(range) {
  range.format = { fill: headers, font: { name: family, size: 10, color: ink, bold: true },
    horizontalAlignment: "center", verticalAlignment: "center", rowHeight: 14 };
}

for (const [filename, sheetName, title, tableName, freezeColumns] of sheets) {
  const [fields, ...rows] = input[filename];
  const values = rows.map(row => row.map((value, i) => typed(fields[i], value)));
  const sheet = workbook.worksheets.add(sheetName);
  setup(sheet, title, fields.length);
  const table = sheet.getRangeByIndexes(4, 1, rows.length + 1, fields.length);
  table.values = [fields, ...values];
  table.format.font = { name: family, size: 10 };
  table.format.rowHeight = 14;
  const nativeTable = sheet.tables.add(table.address.split("!").at(-1), true, tableName);
  nativeTable.style = "TableStyleLight9";
  headerFormat(table.getRow(0));
  fields.forEach((field, i) => {
    const body = sheet.getRangeByIndexes(5, i + 1, rows.length, 1);
    const isDate = dateFields.has(field);
    const isTime = field.endsWith("_at");
    if (isDate || isTime) body.setNumberFormat(isTime ? "dd.mm.yyyy hh:mm" : "dd.mm.yyyy");
    const textWidth = {
      product_name: 295, category: 155, source_aliases: 400, shelf_life_basis: 460,
      old_sku_ids: 220, holiday_name: 205, active_event_ids: 240,
    }[field];
    table.getColumn(i).format.columnWidthPx = Math.max(100, field.length * 7 + 34,
      textWidth ?? (isTime ? 175 : 0), field.endsWith("_id") && field !== "sku_id" ? 217 : 0);
  });
  sheet.freezePanes.freezeRows(5);
  sheet.freezePanes.freezeColumns(freezeColumns);
  tables.set(sheetName, { fields, rowCount: rows.length });
}

setup(summary, "Синтетический датасет Surf Coffee Seasons D+2", 5);
summary.getRange("B2:B16").format.columnWidthPx = 276;
summary.getRange("C2:C16").format.columnWidthPx = 105;
summary.getRange("D2:D16").format.columnWidthPx = 24;
summary.getRange("E2:E16").format.columnWidthPx = 187;
summary.getRange("F2:F16").format.columnWidthPx = 265;
summary.getRange("B5:F16").format.font = { name: family, size: 10, color: ink };
summary.getRange("B5:F16").format.rowHeight = 14;
summary.getRange("B5:C5").values = [["Движение за период", "Значение"]];
summary.getRange("E5:F5").values = [["Параметр", "Значение"]];
headerFormat(summary.getRange("B5:C5"));
headerFormat(summary.getRange("E5:F5"));
summary.getRange("B6:B16").values = [
  ["Размещено, шт."], ["Принято, шт."], ["Продано, шт."], ["Списано, шт."],
  ["Запас на конец периода, шт."], ["В пути на конец периода, шт."],
  ["Потенциальный спрос, шт."], ["Неудовлетворённый спрос, шт."],
  ["Доля неудовлетворённого спроса"], ["Расхождение баланса запасов, шт."],
  ["Расхождение баланса поставок, шт."],
];
const first = input["daily.csv"][1][0];
const last = input["daily.csv"].at(-1)[0];
summary.getRange("E6:F14").values = [
  ["Начало периода", dateSerial(first)], ["Конец периода", dateSerial(last)],
  ["Кофейня", "Surf Coffee Seasons"], ["Адрес", "Москва, ул. Охотный Ряд, 2"],
  ["Товарные позиции, SKU", input["Product_Dictionary.csv"].length - 1],
  ["Заказ по сценарию", "Ежедневно после закрытия, 23:00"],
  ["Приёмка по сценарию", "Через 2 календарных дня, 11:00"],
  ["Часы в книге", "Московское время"], ["Тип данных", "Синтетические"],
];
summary.getRange("F6:F7").setNumberFormat("dd.mm.yyyy");
const lastDailyRow = 5 + tables.get("Данные").rowCount;
const lastTruthRow = 5 + tables.get("Спрос симуляции").rowCount;
const dailyRange = col => `'Данные'!${col}6:${col}${lastDailyRow}`;
const truthRange = col => `'Спрос симуляции'!${col}6:${col}${lastTruthRow}`;
summary.getRange("C6:C16").formulas = [
  ...["G", "H", "K", "L"].map(col => [`=SUM(${dailyRange(col)})`]),
  ...["M", "N"].map(col => [`=SUMIFS(${dailyRange(col)},${dailyRange("B")},F7)`]),
  [`=SUM(${truthRange("D")})`], [`=SUM(${truthRange("G")})`],
  ['=IFERROR(C13/C12,"n.a.")'], ["=C7-C8-C9-C10"], ["=C6-C7-C11"],
];
summary.getRange("C6:C16").setNumberFormat("#,##0");
summary.getRange("C14").setNumberFormat("0.0%");
summary.getRange("C6:C16").format.horizontalAlignment = "right";

workbook.recalculate();
assert.equal(summary.getRange("C15").values[0][0], 0);
assert.equal(summary.getRange("C16").values[0][0], 0);
await fs.mkdir(previewDir, { recursive: true });
for (const [index, sheet] of ["Сводка", ...tables.keys()].entries()) {
  const range = sheet === "Сводка" ? "A1:F17" : "A1:G11";
  const image = await workbook.render({ sheetName: sheet, range, scale: 1, format: "png" });
  await fs.writeFile(path.join(previewDir, `${index}.png`), new Uint8Array(await image.arrayBuffer()));
}
const result = await SpreadsheetFile.exportXlsx(workbook);
const filename = "Surf_Seasons_SYNTHETIC_2024_2025_D2.xlsx";
await result.save(path.join(previewDir, filename));
await fs.copyFile(path.join(previewDir, filename), path.join(root, filename));
