const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const data = require('../src/history-data.js');

const root = path.join(__dirname, '../../..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const parse = value => data.parseCSV(value).records;

test('joins the original order CSV to closed facts by target date and SKU', () => {
  const file = 'docs/planner/data-contracts/examples/Surf-Seasons-2025-01-01.csv';
  const parsed = data.parseCSV(read(file));
  const withFacts = data.merge([], [...parsed.records, ...parse('date;sku;quantity\n2025-01-01;SURF_004;4')]);
  const report = data.summarize(withFacts.records, {sku: 'SURF_004'});
  assert.equal(parsed.format, 'order');
  assert.equal(report.rows[0].ordered, 3);
  assert.equal(report.rows[0].recommended, 4);
  assert.equal(report.rows[0].issued, '2024-12-30T20:00:00.000Z');
  assert.equal(report.rows[0].forecast, 2.83);
  assert.equal(report.rows[0].actual, 4);
  assert.equal(report.totals.received, null);
  assert.equal(report.totals.counts.received, 0);
  assert.equal(report.methods[0].pairs, 1);
  assert.ok(Math.abs(report.methods[0].mae - 1.17) < 1e-12);
  assert.ok(Math.abs(report.methods[0].wape - 0.2925) < 1e-12);
});

test('recognizes legacy and new CSV exports with separate median, HGB and Min–Max', () => {
  const legacy = data.parseCSV(read('docs/planner/data-contracts/examples/sales-forecast-2025-04-02.csv'));
  assert.equal(legacy.format, 'forecast');
  assert.deepEqual(legacy.records.map(row => [row.method, row.forecast]), [
    ['median_4_weekdays', 8], ['median_4_weekdays', null]
  ]);
  const current = parse([
    'Дата прогноза;Момент закрытия;Артикул;Медиана продаж, шт.;Статус медианы;Прогноз бустинга, шт.;Метод бустинга;Статус бустинга;Заказ Min–Max, шт.',
    '2025-04-02;2025-03-31T23:00:00+03:00;001;8;Рассчитан;9,5;boosting_calendar;ok;7'
  ].join('\n'));
  assert.deepEqual(current.map(row => [row.kind, row.sku, row.method, row.forecast, row.recommended]), [
    ['forecast', '001', 'median_4_weekdays', 8, null],
    ['forecast', '001', 'boosting_calendar', 9.5, null],
    ['order', '001', 'min_max', null, 7]
  ]);
});

test('validates Moscow target dates and supports quoted multiline order reasons', () => {
  const rows = parse([
    'Артикул\tТовар\tРасчёт на\tПриёмка\tПрогноз продаж, шт.\tРекомендация, шт.\tК заказу, шт.\tПричина изменения',
    '0001\t"Кофе"\t2024-12-30T23:00:00+03:00\t2024-12-31T23:15:00Z\t2,5\t2\t0\t"Закрыто;\n""ремонт"""'
  ].join('\r\n'));
  assert.equal(rows[0].date, '2025-01-01');
  assert.equal(rows[0].reason, 'Закрыто;\n"ремонт"');
  assert.equal(rows[0].ordered, 0);
  assert.throws(() => parse('date,sku,quantity\n2025-02-29,S1,2'), /Строка 2.*календарную дату/u);
  assert.throws(() => parse('date,sku,quantity\n2025-02-28,S1,1 2'), /Строка 2.*целое неотрицательное/u);
  assert.throws(() => parse('date,sku,quantity\n2025-02-28,S1,'), /известного нуля/u);
});

test('keeps new revisions, ignores renamed reimports, and retains separately observed facts', () => {
  const original = parse('target_date,sku_id,as_of_at,forecast_sales_qty,model\n2025-01-01,S1,2024-12-30T20:00:00Z,2,weekday_median');
  const changed = original.map(row => ({...row, forecast: 5, source: 'changed.csv'}));
  const facts = parse('date,sku_id,sold_qty,received_qty,closing_stock_qty\n2025-01-01,S1,3,7,8')
    .map(row => ({...row, source: 'daily.csv'}));
  const correction = parse('date,sku,quantity\n2025-01-01,S1,4').map(row => ({...row, source: 'fact.csv'}));
  const initial = data.merge([], [...original, ...facts]);
  const revised = data.merge(initial.records, [...changed, ...correction]);
  const reimport = data.merge(revised.records, original.map(row => ({...row, source: 'renamed.csv'})));
  assert.deepEqual([revised.added, revised.revised, reimport.added, reimport.duplicates], [2, 2, 0, 1]);
  assert.equal(reimport.records.filter(row => row.kind === 'forecast').length, 2);
  const report = data.summarize(reimport.records);
  const [row] = report.rows;
  assert.deepEqual([row.forecast, row.actual, row.received, row.forecastSource, row.actualSource], [5, 4, 7, 'changed.csv', 'fact.csv']);
  assert.equal(report.methods[0].mae, 1);
  assert.equal(report.totals.closingStock, 8);
  assert.equal(report.totals.closingStockDate, '2025-01-01');
});

test('pairs each method on actuals once without adding forecasts from different methods', () => {
  const research = [
    'target_date,sku_id,as_of_at,forecast_sales_qty,sold_qty,model',
    '2025-01-01,S1,2024-12-30T23:00:00+03:00,2,0,seasonal_naive',
    '2025-01-01,S1,2024-12-30T23:00:00+03:00,1,0,weekday_median',
    '2025-01-02,S1,2024-12-31T23:00:00+03:00,3,4,weekday_median'
  ].join('\n');
  const work = data.merge([], parse(research));
  assert.equal(work.duplicates, 1);
  const report = data.summarize(work.records);
  assert.deepEqual(report.methods, [
    {method: 'seasonal_naive', forecastCount: 1, pairs: 1, mae: 2, wape: null},
    {method: 'weekday_median', forecastCount: 2, pairs: 2, mae: 1, wape: 0.5}
  ]);
  assert.equal(report.selectedMethod, null);
  assert.equal(report.totals.actual, 4);
  assert.equal(report.totals.forecast, null);
  assert.equal(report.rows[0].forecasts.length, 2);
  const weekly = data.summarize(work.records, {method: 'seasonal_naive'});
  assert.equal(weekly.rows.length, 1);
  assert.equal(weekly.totals.actual, 0);
  assert.equal(weekly.totals.counts.actual, 1);
  assert.equal(weekly.totals.pairedForecast, 2);
  assert.equal(weekly.totals.pairedActual, 0);
});

test('imports the fixed wide study with eight methods and 7,300 distinct actuals', () => {
  const file = 'outputs/surf_seasons_sprint/results/frozen_comparison/sales_2025.csv';
  const work = data.merge([], parse(read(file)));
  const report = data.summarize(work.records);
  assert.equal(report.totals.counts.actual, 7300);
  assert.equal(report.methods.length, 8);
  const median = report.methods.find(row => row.method === 'weekday_median');
  assert.equal(median.pairs, 7300);
  assert.ok(Math.abs(median.mae - 0.9779452054794521) < 1e-12);
});

test('reimports dashboard CSV with all exported methods, source evidence and the order', () => {
  const headers = [
    'date', 'sku', 'name', 'method', 'forecast', 'sold_qty', 'recommended_qty', 'ordered_qty', 'received_qty',
    'wasted_qty', 'unmet_demand_qty', 'opening_stock_qty', 'closing_stock_qty', 'in_transit_qty', 'forecast_issued_at',
    'order_issued_at', 'absolute_error', 'reason', 'forecast_source', 'order_source', 'actual_source', 'forecasts_json', 'order_method'
  ];
  const issue = '2024-12-30T20:00:00.000Z';
  const forecasts = [
    {method: 'order_export', forecast: 2.83, issued: issue, source: 'old-order.csv'},
    {method: 'weekday_median', forecast: 4, issued: issue, source: 'study.csv'}
  ];
  const values = ['2025-01-01', 'S1', 'Сэндвич', '', '', '4', '4', '3', '2', '', '', '', '1', '', '', issue,
    '', 'Правка', '', 'old-order.csv', 'actual.csv', JSON.stringify(forecasts), 'order_export'];
  const quote = value => '"' + value.replace(/"/g, '""') + '"';
  const csv = rows => rows.map(row => row.map(quote).join(';')).join('\n');
  const parsed = data.parseCSV(csv([headers, values]));
  assert.equal(parsed.format, 'history_export');
  const restored = data.merge([], parsed.records);
  const report = data.summarize(restored.records);
  assert.equal(report.rows.length, 1);
  const [row] = report.rows;
  assert.deepEqual(row.forecasts.map(record => [record.method, record.forecast, record.source]), [
    ['order_export', 2.83, 'old-order.csv'], ['weekday_median', 4, 'study.csv']
  ]);
  assert.deepEqual([row.ordered, row.actual, row.closingStock, row.orderSource, row.actualSource],
    [3, 4, 1, 'old-order.csv', 'actual.csv']);
  const subset = [...values];
  subset[3] = 'weekday_median';
  subset[4] = '4';
  subset[14] = issue;
  subset[21] = '';
  const merged = data.merge(restored.records, parse(csv([headers, subset])));
  assert.equal(merged.added, 0);
  assert.deepEqual(data.summarize(merged.records).methods, report.methods);
});
