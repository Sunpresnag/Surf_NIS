(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.SurfHistoryData = api;
})(globalThis, function () {
  'use strict';

  const ACTUAL_FIELDS = ['actual', 'received', 'wasted', 'unmet', 'openingStock', 'closingStock', 'inTransit'];
  const SNAPSHOTS = ['openingStock', 'closingStock', 'inTransit'];
  const MEASURES = [...ACTUAL_FIELDS, 'forecast', 'pairedActual', 'pairedForecast', 'ordered', 'recommended'];
  const CONTENT = ['name', 'forecast', 'recommended', 'ordered', 'reason', ...ACTUAL_FIELDS, 'status', 'run'];
  const MOSCOW_DAY = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit'
  });
  const WIDE_METHODS = [
    'seasonal_naive', 'last_closed_sales', 'weekday_median', 'sarima', 'poisson_glm', 'boosting',
    'boosting_events', 'boost_history', 'boost_history_calendar', 'boost_events', 'boost_weather', 'hybrid'
  ];
  const HEADERS = {
    sku: ['sku', 'sku_id', 'артикул', 'код товара'],
    name: ['product_name', 'name', 'товар', 'наименование'],
    date: ['date', 'дата', 'дата продажи'],
    target: ['target_date', 'target', 'дата прогноза', 'дата поставки'],
    receipt: ['receipt_at', 'receipt_if_ordered_at', 'приёмка'],
    issued: ['as_of_at', 'issued_at', 'issued', 'расчёт на', 'момент закрытия', 'as_of_date', 'cutoff', 'дата закрытия'],
    legacyForecast: ['прогноз продаж, шт.', 'прогноз продаж'],
    forecast: ['forecast_sales_qty', 'forecast', 'prediction'],
    recommended: ['recommended_order_qty', 'recommended_qty', 'рекомендация, шт.', 'рекомендация'],
    ordered: ['manager_order_qty', 'ordered_qty', 'к заказу, шт.', 'к заказу'],
    reason: ['manager_reason', 'reason', 'причина изменения'],
    median: ['медиана продаж, шт.', 'медиана, шт.'],
    medianStatus: ['статус медианы', 'статус'],
    boost: ['прогноз бустинга, шт.'],
    boostStatus: ['статус бустинга'],
    boostMethod: ['метод бустинга'],
    minMax: ['заказ min–max, шт.'],
    minMaxStatus: ['статус заказа'],
    weekly: ['недельный перенос, шт.'],
    method: ['model', 'method', 'model_version', 'модель', 'метод'],
    run: ['split', 'run', 'model_run'],
    historyForecastIssued: ['forecast_issued_at'],
    historyOrderIssued: ['order_issued_at'],
    historyForecastSource: ['forecast_source'],
    historyOrderSource: ['order_source'],
    historyActualSource: ['actual_source'],
    historyOrderMethod: ['order_method'],
    historyForecasts: ['forecasts_json'],
    actual: ['sold_qty', 'actual', 'quantity', 'продано', 'продажи, шт.', 'факт продаж, шт.'],
    received: ['received_qty', 'received', 'поступило, шт.', 'принято, шт.'],
    wasted: ['wasted_qty', 'wasted', 'списано, шт.'],
    unmet: ['unmet_demand_qty', 'unmet', 'дефицит, шт.'],
    openingStock: ['opening_stock_qty', 'opening_stock', 'остаток на открытии, шт.'],
    closingStock: ['closing_stock_qty', 'closing_stock', 'остаток на закрытии, шт.'],
    inTransit: ['closing_in_transit_qty', 'in_transit_qty', 'в пути на закрытии, шт.']
  };

  function headerKey(value) {
    return value.normalize('NFKC').toLowerCase().replace(/ё/g, 'е').replace(/[^\p{L}\p{N}]+/gu, '');
  }

  function lineError(line, message) {
    return new Error('Строка ' + line + '. ' + message);
  }

  function separatorFromHeader(text) {
    const separators = [';', '\t', ','];
    const counts = [0, 0, 0];
    let quoted = false, started = false;
    for (let index = 0; index < text.length; index++) {
      const character = text[index];
      if (character === '"') {
        started = true;
        if (quoted && text[index + 1] === '"') index++;
        else quoted = !quoted;
      } else if (!quoted) {
        if (character === '\n') {
          if (started || counts.some(Boolean)) break;
        } else {
          const separatorIndex = separators.indexOf(character);
          if (separatorIndex !== -1) counts[separatorIndex]++;
          else if (character.trim()) started = true;
        }
      }
    }
    const maximum = Math.max(...counts);
    if (!maximum) throw new Error('Не удалось прочитать заголовки. Используйте CSV с точкой с запятой, запятой или табуляцией.');
    return separators[counts.indexOf(maximum)];
  }

  function csvRows(raw) {
    const text = raw.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
    const separator = separatorFromHeader(text);
    let line = 1, start = 1, cells = [], cell = '', quoted = false, closed = false;
    const records = [];
    function finishCell() {
      cells.push(cell.trim());
      cell = '';
      closed = false;
    }
    function finishRow() {
      finishCell();
      if (cells.some(Boolean)) records.push({line: start, cells});
      cells = [];
      start = line + 1;
    }
    for (let index = 0; index < text.length; index++) {
      const character = text[index];
      if (quoted) {
        if (character === '"') {
          if (text[index + 1] === '"') {
            cell += '"';
            index++;
          } else {
            quoted = false;
            closed = true;
          }
        } else {
          cell += character;
          if (character === '\n') line++;
        }
      } else if (character === separator) finishCell();
      else if (character === '\n') {
        finishRow();
        line++;
      } else if (closed) {
        if (character.trim()) throw lineError(line, 'Проверьте символы после закрывающей кавычки.');
      } else if (character === '"') {
        if (cell.trim()) throw lineError(line, 'Проверьте кавычки в ячейке.');
        cell = '';
        quoted = true;
      } else cell += character;
    }
    if (quoted) throw lineError(start, 'Не закрыта кавычка.');
    finishRow();
    if (records.length < 2) throw new Error('В файле нужны заголовки и хотя бы одна строка данных.');
    return records;
  }

  function day(value) {
    const iso = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(value);
    const local = /^(\d{1,2})[./](\d{1,2})[./](\d{4})$/.exec(value);
    if (!iso && !local) return null;
    const [year, month, date] = (iso ? iso.slice(1) : [local[3], local[2], local[1]]).map(Number);
    const parsed = new Date(Date.UTC(year, month - 1, date));
    return year >= 1900 && parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1 && parsed.getUTCDate() === date
      ? parsed.toISOString().slice(0, 10) : null;
  }

  function timestamp(value) {
    if (!value) return null;
    const onlyDay = day(value);
    if (onlyDay) return new Date(onlyDay + 'T23:00:00+03:00').toISOString();
    const parts = /^(\d{4}-\d{2}-\d{2})[T ]([0-2]\d:[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?)(Z|[+-]\d{2}:?\d{2})?$/.exec(value);
    if (!parts || !day(parts[1]) || Number(parts[2].slice(0, 2)) >= 24) return null;
    const clock = parts[2].length === 5 ? parts[2] + ':00' : parts[2];
    const instant = new Date(parts[1] + 'T' + clock + (parts[3] || '+03:00'));
    return Number.isFinite(instant.getTime()) ? instant.toISOString() : null;
  }

  function targetDay(value) {
    const literal = day(value);
    if (literal) return literal;
    const instant = timestamp(value);
    if (!instant) return null;
    const parts = Object.fromEntries(MOSCOW_DAY.formatToParts(new Date(instant)).map(part => [part.type, part.value]));
    return [parts.year, parts.month, parts.day].join('-');
  }

  function amount(value, line, field, whole = false) {
    if (value === '') return null;
    const grouped = !/[ \u00a0\u202f]/.test(value) || /^\+?\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?$/.test(value);
    const compact = value.replace(/[ \u00a0\u202f]/g, '').replace(',', '.');
    const number = Number(compact);
    if (!grouped || !/^\+?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(compact)
      || !Number.isFinite(number) || number < 0 || number > Number.MAX_SAFE_INTEGER || (whole && !Number.isSafeInteger(number))) {
      const type = whole ? 'целое неотрицательное' : 'неотрицательное';
      throw lineError(line, 'В поле «' + field + '» укажите ' + type + ' число или оставьте его пустым.');
    }
    return number;
  }

  function normalized(row) {
    const clean = Object.fromEntries([...CONTENT, 'issued', 'method'].map(field => [field, row[field] ?? null]));
    return {...row, ...clean, key: JSON.stringify([row.kind, row.date, row.sku, clean.issued, clean.method])};
  }

  function parseCSV(raw) {
    const [header, ...lines] = csvRows(raw);
    const headers = header.cells.map(headerKey);
    const lookup = new Map(headers.map((key, index) => [key, index]));
    if (lookup.size !== headers.length) throw lineError(header.line, 'Есть повторяющиеся заголовки.');
    const indexOf = choices => choices.map(headerKey).find(key => lookup.has(key));
    const indexes = Object.fromEntries(Object.entries(HEADERS).map(([field, names]) => [field, lookup.get(indexOf(names))]));
    const has = field => indexes[field] !== undefined;
    const wide = WIDE_METHODS.filter(method => lookup.has(headerKey(method)));
    let format;
    if (has('sku') && has('date') && has('historyForecastIssued') && has('historyOrderIssued')) format = 'history_export';
    else if (has('sku') && (has('target') || has('receipt')) && has('issued') && (has('recommended') || has('ordered'))) format = 'order';
    else if (has('sku') && has('target') && has('issued') && (has('median') || has('legacyForecast') || has('boost') || has('weekly'))) format = 'forecast';
    else if (has('sku') && has('target') && has('issued') && (has('forecast') || wide.length)) format = 'research';
    else if (has('sku') && has('date') && ACTUAL_FIELDS.some(has)) format = 'actual';
    else throw new Error('Формат CSV не распознан. Загрузите выгрузку заказа, прогноза или факта с колонками date, sku и quantity.');

    const records = [];
    for (const {line, cells} of lines) {
      if (cells.length !== headers.length) throw lineError(line, 'Количество ячеек отличается от заголовка. Проверьте разделители и кавычки.');
      const field = name => cells[indexes[name]] ?? '';
      const qty = (name, whole = false) => amount(field(name), line, header.cells[indexes[name]] ?? name, whole);
      const sku = field('sku');
      if (!sku) throw lineError(line, 'Укажите артикул товара.');
      const needsIssue = format !== 'actual' && format !== 'history_export';
      const rawDate = needsIssue ? field('target') || field('receipt') : field('date');
      const date = targetDay(rawDate);
      if (!date) throw lineError(line, 'Укажите календарную дату в формате YYYY-MM-DD или ДД.ММ.ГГГГ.');
      const readIssue = value => {
        const instant = typeof value === 'string' ? timestamp(value) : null;
        if (!instant) throw lineError(line, 'Укажите корректные дату и время выпуска расчёта.');
        if (instant > timestamp(date)) throw lineError(line, 'Момент выпуска позже конца целевой даты.');
        return instant;
      };
      const issued = needsIssue ? readIssue(field('issued')) : null;
      const base = {date, sku, name: field('name') || null};
      const addForecast = (method, forecast, status = null, run = null) => records.push(
        normalized({...base, kind: 'forecast', issued, method, forecast, status, run})
      );
      const addActual = (source = null, partial = false) => {
        const values = Object.fromEntries(ACTUAL_FIELDS.map(name => [name, qty(name, name !== 'wasted')]));
        if (!Object.values(values).some(value => value !== null)) return false;
        records.push(normalized({...base, kind: 'actual', ...values, source, partial}));
        return true;
      };
      if (format === 'history_export') {
        const estimates = [];
        const alternatives = field('historyForecasts');
        if (alternatives) {
          let decoded;
          try { decoded = JSON.parse(alternatives); } catch { throw lineError(line, 'Не удалось прочитать forecasts_json.'); }
          if (!Array.isArray(decoded) || !decoded.length || decoded.some(entry =>
            !entry || typeof entry.method !== 'string' || !entry.method.trim() || typeof entry.issued !== 'string'
            || (entry.forecast !== null && (typeof entry.forecast !== 'number' || !Number.isFinite(entry.forecast)
              || entry.forecast < 0 || entry.forecast > Number.MAX_SAFE_INTEGER))
          )) throw lineError(line, 'В forecasts_json укажите метод, выпуск и неотрицательный прогноз или null.');
          for (const entry of decoded) estimates.push({method: entry.method, forecast: entry.forecast,
            issued: readIssue(entry.issued), source: typeof entry.source === 'string' ? entry.source : null,
            status: typeof entry.status === 'string' ? entry.status : null});
        } else if (field('method') || qty('forecast') !== null) {
          if (!field('method')) throw lineError(line, 'Для прогноза укажите метод.');
          estimates.push({method: field('method'), forecast: qty('forecast'), issued: readIssue(field('historyForecastIssued')),
            source: field('historyForecastSource') || null});
        }
        const recommended = qty('recommended', true), ordered = qty('ordered', true);
        if (recommended !== null || ordered !== null) {
          const orderIssued = readIssue(field('historyOrderIssued'));
          const orderMethod = field('historyOrderMethod') || (ordered === null ? 'min_max' : 'order_export');
          const related = estimates.findIndex(entry => entry.method === orderMethod && entry.issued === orderIssued);
          const estimate = related >= 0 ? estimates.splice(related, 1)[0] : null;
          records.push(normalized({...base, ...estimate, kind: 'order', method: orderMethod, issued: orderIssued,
            recommended, ordered, reason: field('reason') || null, source: field('historyOrderSource') || estimate?.source || null,
            partial: true}));
        }
        for (const estimate of estimates) records.push(normalized({...base, ...estimate, kind: 'forecast', partial: true}));
        addActual(field('historyActualSource') || null, true);
      } else if (format === 'order') {
        const forecast = qty(has('forecast') ? 'forecast' : 'legacyForecast');
        const recommended = qty('recommended', true), ordered = qty('ordered', true);
        if (forecast === null && recommended === null && ordered === null) throw lineError(line, 'Укажите прогноз, рекомендацию или количество к заказу.');
        records.push(normalized({...base, kind: 'order', method: 'order_export', issued, forecast, recommended, ordered,
          reason: field('reason') || null}));
      } else if (format === 'forecast') {
        if (has('median') || has('legacyForecast')) addForecast('median_4_weekdays', qty(has('median') ? 'median' : 'legacyForecast'), field('medianStatus') || null);
        if (has('weekly')) addForecast('seasonal_naive', qty('weekly'));
        const boost = qty('boost'), boostStatus = field('boostStatus'), boostMethod = field('boostMethod');
        if (boost !== null || boostMethod) addForecast(boostMethod || 'boosting_calendar', boost, boostStatus || null);
        const minimumOrder = qty('minMax', true);
        if (minimumOrder !== null) records.push(normalized({...base, kind: 'order', method: 'min_max', issued,
          recommended: minimumOrder, status: field('minMaxStatus') || null}));
        addActual();
      } else if (format === 'research') {
        const run = field('run') || null;
        if (has('forecast')) addForecast(field('method') || 'research', qty('forecast'), null, run);
        for (const method of wide) addForecast(method, amount(cells[lookup.get(headerKey(method))], line, method), null, run);
        addActual();
      } else if (!addActual()) {
        throw lineError(line, 'Укажите хотя бы один показатель факта. Для известного нуля введите 0.');
      }
    }
    if (!records.length) throw new Error('В файле нет заказов, прогнозов или показателей факта.');
    return {format, records};
  }

  function merge(existing, incoming) {
    const groups = new Map();
    const records = [];
    let added = 0, duplicates = 0, revised = 0;
    function insert(raw, importing) {
      let row = normalized(raw);
      const fingerprint = JSON.stringify(CONTENT.map(field => row[field]));
      let group = groups.get(row.key);
      if (!group) {
        group = {revision: 0, signatures: new Set(), versions: []};
        groups.set(row.key, group);
      }
      if (importing && (group.signatures.has(fingerprint) || (row.partial && group.versions.some(previous =>
        CONTENT.every(field => row[field] === null || row[field] === previous[field])
      )))) {
        duplicates++;
        return;
      }
      if (importing && row.partial && group.versions.length) {
        const latestVersion = group.versions.at(-1);
        row = {...row, ...Object.fromEntries(CONTENT.map(field => [field, row[field] ?? latestVersion[field]]))};
      }
      if (importing && group.revision) revised++;
      group.revision = importing ? group.revision + 1 : Math.max(group.revision + 1, row.revision || 0);
      row = {...row, revision: group.revision};
      group.signatures.add(JSON.stringify(CONTENT.map(field => row[field])));
      group.versions.push(row);
      records.push(row);
      if (importing) added++;
    }
    existing.forEach(row => insert(row, false));
    incoming.forEach(row => insert(row, true));
    return {records, added, duplicates, revised};
  }

  function latest(records) {
    const groups = new Map();
    for (const raw of records) {
      const row = normalized(raw);
      if (!groups.has(row.key)) groups.set(row.key, []);
      groups.get(row.key).push(row);
    }
    return Array.from(groups.values(), versions => {
      versions.sort((left, right) => (left.revision || 0) - (right.revision || 0));
      const row = versions.at(-1);
      if (row.kind !== 'actual' || versions.length === 1) return row;
      const combined = {...row, fieldSources: {}};
      for (const field of [...ACTUAL_FIELDS, 'name']) {
        const source = versions.findLast(version => version[field] !== null);
        combined[field] = source?.[field] ?? null;
        combined.fieldSources[field] = source?.source ?? null;
      }
      return combined;
    });
  }

  function pickLatest(previous, row) {
    if (!previous || (row.issued || '') > (previous.issued || '')) return row;
    if (row.issued !== previous.issued) return previous;
    return (row.revision || 0) >= (previous.revision || 0) ? row : previous;
  }

  function total(rows) {
    const sums = Object.fromEntries(MEASURES.map(field => [field, null]));
    const counts = Object.fromEntries(MEASURES.map(field => [field, 0]));
    for (const row of rows) {
      for (const field of MEASURES) {
        if (row[field] === null) continue;
        sums[field] = (sums[field] ?? 0) + row[field];
        counts[field]++;
      }
    }
    return {...sums, counts};
  }

  function summarize(records, {from = '', to = '', sku = '', method = ''} = {}) {
    const pairs = new Map();
    const availableMethods = new Set();
    for (const row of latest(records)) {
      if ((from && row.date < from) || (to && row.date > to) || (sku && row.sku !== sku)) continue;
      const key = JSON.stringify([row.date, row.sku]);
      if (!pairs.has(key)) pairs.set(key, {date: row.date, sku: row.sku, name: null, orders: new Map(), forecasts: new Map(), actual: null});
      const pair = pairs.get(key);
      pair.name = row.name ?? pair.name;
      if (row.kind === 'actual') pair.actual = pickLatest(pair.actual, row);
      if (row.kind === 'order') {
        pair.orders.set(row.method, pickLatest(pair.orders.get(row.method), row));
      }
      if (row.kind === 'forecast' || (row.kind === 'order' && (row.method === 'order_export' || row.forecast !== null))) {
        availableMethods.add(row.method);
        pair.forecasts.set(row.method, pickLatest(pair.forecasts.get(row.method), row));
      }
    }
    const methodIds = [...availableMethods].sort();
    const selectedMethod = method || (methodIds.length === 1 ? methodIds[0] : null);
    const methodTotals = new Map(methodIds.map(id => [id, {forecastCount: 0, pairs: 0, error: 0, actual: 0}]));
    const rows = [];
    const byDate = new Map();
    for (const pair of pairs.values()) {
      const fact = pair.actual;
      const actual = fact?.actual ?? null;
      const chosen = pair.forecasts.get(selectedMethod);
      const order = pair.orders.get('order_export') ?? pair.orders.get('min_max') ?? null;
      for (const [id, estimate] of pair.forecasts) {
        if (estimate.forecast === null) continue;
        const counts = methodTotals.get(id);
        counts.forecastCount++;
        if (actual === null) continue;
        counts.pairs++;
        counts.error += Math.abs(estimate.forecast - actual);
        counts.actual += actual;
      }
      if (method && !chosen) continue;
      const forecast = chosen?.forecast ?? null;
      const paired = forecast !== null && actual !== null;
      const row = {date: pair.date, sku: pair.sku, name: pair.name, method: chosen?.method ?? null,
        issued: chosen?.issued ?? null, forecast, status: chosen?.status ?? null,
        ...Object.fromEntries(ACTUAL_FIELDS.map(field => [field, fact?.[field] ?? null])),
        recommended: order?.recommended ?? null, ordered: order?.ordered ?? null, reason: order?.reason ?? null,
        orderIssued: order?.issued ?? null, orderMethod: order?.method ?? null, forecastRevision: chosen?.revision ?? null,
        actualRevision: fact?.revision ?? null, forecastSource: chosen?.source ?? null,
        orderSource: order?.source ?? null, actualSource: fact?.fieldSources?.actual ?? fact?.source ?? null,
        forecasts: Array.from(pair.forecasts.values(), estimate => ({
          method: estimate.method, forecast: estimate.forecast, issued: estimate.issued,
          source: estimate.source ?? null, status: estimate.status, revision: estimate.revision ?? null
        })),
        pairedActual: paired ? actual : null,
        pairedForecast: paired ? forecast : null, absoluteError: paired ? Math.abs(forecast - actual) : null};
      rows.push(row);
      if (!byDate.has(row.date)) byDate.set(row.date, []);
      byDate.get(row.date).push(row);
    }
    rows.sort((a, b) => a.date.localeCompare(b.date) || a.sku.localeCompare(b.sku, 'ru'));
    const daily = [...byDate].sort(([left], [right]) => left.localeCompare(right))
      .map(([date, group]) => ({date, ...total(group)}));
    const totals = total(rows);
    for (const field of SNAPSHOTS) {
      const mostRecent = daily.findLast(row => row[field] !== null);
      totals[field] = mostRecent?.[field] ?? null;
      totals.counts[field] = mostRecent?.counts[field] ?? 0;
      totals[field + 'Date'] = mostRecent?.date ?? null;
    }
    const methods = methodIds.map(id => {
      const {forecastCount, pairs, error, actual} = methodTotals.get(id);
      return {method: id, forecastCount, pairs, mae: pairs ? error / pairs : null, wape: actual ? error / actual : null};
    });
    return {selectedMethod, rows, daily, totals, methods};
  }

  return {parseCSV, merge, latest, summarize};
});
