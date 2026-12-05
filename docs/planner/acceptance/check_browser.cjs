/* node docs/planner/acceptance/check_browser.cjs HTML [API_URL] или URL — требуется playwright. */
const forecastPath='/api/forecast';

async function checkBrowser(page, address, {checkBoost=false}={}) {
  const result = {}, errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const el = selector => page.locator(selector);
  const text = selector => el(selector).innerText();
  const assert = (ok, message) => {if (!ok) throw new Error(message);};
  const expectText = async (selector, expected) => {
    await page.waitForFunction(([selector,expected]) => document.querySelector(selector)?.textContent.includes(expected), [selector,expected]);
  };
  const upload = (raw,name='demo.csv') => el('#ss-file').setInputFiles({name,mimeType:'text/csv',buffer:Buffer.from(raw)});
  const downloadFrom = async selector => {
    const [download]=await Promise.all([page.waitForEvent('download'),el(selector).click()]);
    const chunks=[];
    for await (const chunk of await download.createReadStream()) chunks.push(chunk);
    return {file:download.suggestedFilename(),contents:Buffer.concat(chunks).toString('utf8').replace(/^\uFEFF/,'')};
  };
  const orderCards=el('#lines .item');
  const expandedCards=()=>el('#lines .sku-button[aria-expanded=true]').count();
  const visibleDetails=()=>el('#lines .item-details:visible').count();
  const inspectOrderLayout=()=>orderCards.evaluateAll(cards=>({
    width:document.documentElement.scrollWidth,
    cards:cards.length,
    inViewport:cards.filter(card=>{
      const box=card.getBoundingClientRect();
      return box.top>=0 && box.bottom<=innerHeight+1;
    }).length,
    overflow:cards.filter(card=>card.scrollWidth>card.clientWidth+1).map(card=>card.dataset.sku)
  }));
  await page.setViewportSize({width:1320,height:940});
  await page.goto(address+'#date=2025-01-01&sku=SURF_004&view=plan');
  await el('#order-count').waitFor();
  const initial = [await text('#order-count'),await text('#risk-count'),await text('#sales-count')];
  assert(initial.join('|')==='42|9|35,1','H01: неверные контрольные показатели');
  const disclosure=el('#lines .item[data-sku=SURF_004] .sku-button');
  const productDetails=el('#'+await disclosure.getAttribute('aria-controls'));
  const qty=el('[data-qty=SURF_004]'), why=el('[data-why=SURF_004]');
  assert(await disclosure.getAttribute('aria-expanded')==='false' && await expandedCards()===0 && await visibleDetails()===0,
    'H01: карточки раскрылись при входе по старой ссылке');
  assert(await qty.isVisible() && !await why.isVisible(),'H01: в свёрнутой строке видны лишние поля или скрыто количество');
  assert(/^2,8(?:\s*шт\.)?$/.test(await text('#lines .item[data-sku=SURF_004] .item-forecast')),
    'H01: в ячейке прогноза появились повторные подписи или неверное число');
  assert(await el('#lines .item-risk[aria-label]:visible').count()===9,'H01: компактный список потерял отметки риска');
  const desktop=await inspectOrderLayout();
  assert(desktop.width===1320 && desktop.overflow.length===0 && desktop.inViewport>=4,
    'H01: компактный список переполняется или в первом экране помещается меньше четырёх строк');
  await disclosure.click();
  assert(await disclosure.getAttribute('aria-expanded')==='true' && await expandedCards()===1 && await visibleDetails()===1 &&
    await productDetails.isVisible(),'H01: открытие карточки не показало единственный расчёт');
  const calculationFields=await productDetails.locator('.calc-metrics dt').allTextContents();
  assert(calculationFields.join('|')==='Остаток к поставке|Потребность после поставки|Потребность утром 2 января|Рекомендация' &&
    await productDetails.locator('.calc-metrics dd').last().innerText()==='4 шт.','H01: в раскрытии потеряны составляющие расчёта');
  const otherDisclosure=el('#lines .item[data-sku=SURF_025] .sku-button');
  await otherDisclosure.click();
  assert(await otherDisclosure.getAttribute('aria-expanded')==='true' && !await productDetails.isVisible() && await visibleDetails()===1,
    'H01: открытие второй карточки оставило предыдущую раскрытой');
  await otherDisclosure.click();
  assert(await expandedCards()===0 && await visibleDetails()===0,'H01: повторный клик не свернул карточку');
  await disclosure.click();
  await productDetails.getByRole('button',{name:'Партии и история продаж'}).click();
  assert(await el('#product-history').isVisible(),'H01: история товара недоступна из карточки');
  await page.keyboard.press('Escape');
  assert(!await el('#product-history').isVisible(),'H01: история товара не закрывается');
  await disclosure.click();
  await page.goto(address+'#date=2025-01-01&sku=SURF_004&view=plan&open=1');
  await page.reload();
  assert(await productDetails.isVisible() && await expandedCards()===1,'H01: явная ссылка на расчёт не открыла карточку');
  await disclosure.click();
  result.H01={initial,closedByDefault:true,explicitOpen:true,desktop,historyAvailable:true};
  await el('#risk-shortcut').click(); const risk=await el('#lines .item').count();
  await el('[data-filter=out]').click(); const out=await el('#lines .item').count();
  assert(risk===9 && out===5 && await el('#lines .qty').count()===0 && await expandedCards()===0,
    'H02: состав исключений, редактируемость или неявное раскрытие');
  result.H02={risk,excluded:out,editable:0};
  await el('[data-filter=active]').click();await el('#search').fill('SURF_004');
  assert(await qty.inputValue()==='4','H03: стартовое количество');
  await qty.fill('3');
  assert(await why.isVisible() && await expandedCards()===0,'H03: редактирование не показало причину или раскрыло расчёт');
  await el('#export').click();await expectText('#feedback','причин');
  assert(await expandedCards()===0 && await why.evaluate(input=>input===document.activeElement && input.getAttribute('aria-invalid')==='true'),
    'H03: после отказа фокус не перешёл на обязательную причину');
  result.H03={order:await text('#order-count'),blocked:await text('#feedback')};
  assert(result.H03.order==='41','H03: сумма после изменения');
  await why.fill('Контрольная корректировка');
  const orderFile=await downloadFrom('#export');
  const line=orderFile.contents.split(/\r?\n/).find(s=>s.startsWith('"SURF_004";'));
  assert(line?.includes('"2025-01-01T11:00:00+03:00"')&&line.endsWith(';"4";"3";"Контрольная корректировка"'),'H04: строка CSV');
  result.H04={file:orderFile.file,verifiedFields:['SURF_004','01.01.2025 11:00 МСК',4,3,'Контрольная корректировка']};
  await page.reload();
  assert(await qty.inputValue()==='3' && await why.inputValue()==='Контрольная корректировка','H05: черновик после перезагрузки');
  const {days:deliveryPlans}=require('../../../web/planner/data/planning.json');
  const deliveryDates=deliveryPlans.map(day=>day.target_date);
  const firstDelivery=deliveryDates[0], secondDelivery=deliveryDates[1], lastDelivery=deliveryDates.at(-1);
  const calendar=el('#delivery-calendar'), dateStrip=el('#weekdays'), pick=el('#pick');
  const prevDelivery=el('#prev'), nextDelivery=el('#next');
  const dateButton=date=>dateStrip.locator(`button[data-day="${date}"]`);
  const checkSelectedDelivery=async date=>{
    const hash=new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert(await pick.inputValue()===date && await dateButton(date).getAttribute('aria-pressed')==='true' && hash.get('date')===date,
      'Календарь: поле, выбранная дата и URL расходятся для '+date);
  };
  assert(await calendar.isVisible() && await el('#cutoff').isVisible(),'H05: календарь или срок оформления скрыты');
  const buttons=await dateStrip.locator('button[data-day]:enabled').evaluateAll(nodes=>nodes.map(node=>node.dataset.day));
  assert(buttons.length===28 && buttons.join('|')===deliveryDates.join('|') && await pick.getAttribute('type')==='date' &&
    await pick.getAttribute('min')===firstDelivery && await pick.getAttribute('max')===lastDelivery && await prevDelivery.isDisabled(),
    'H05: календарь не показывает весь диапазон доступных поставок');
  await checkSelectedDelivery(firstDelivery);
  const initialDeliveryTitle=await text('#plan-title'), initialCutoff=await text('#cutoff');
  assert(initialDeliveryTitle.startsWith('Поставка') && initialDeliveryTitle.includes('1 января') && initialDeliveryTitle.includes('11:00') &&
    initialCutoff.startsWith('Оформить заказ') && initialCutoff.includes('30 декабря') && initialCutoff.includes('23:00'),
    'H05: даты и время поставки и оформления в заголовке');

  const timingHelp=el('#timing-help'), timingNote=el('#timing-note');
  const expectTimingOpen=async message=>{
    await timingNote.waitFor({state:'visible'});
    assert(await timingHelp.getAttribute('aria-expanded')==='true' && !!(await timingNote.innerText()).trim(),message);
  };
  await timingHelp.hover();
  await expectTimingOpen('H05: наведение на подсказку о сроках');
  await el('#plan-title').hover();
  await timingNote.waitFor({state:'hidden'});
  assert(await timingHelp.getAttribute('aria-expanded')==='false','H05: подсказка о сроках осталась раскрытой после наведения');
  await timingHelp.focus();
  await expectTimingOpen('H05: клавиатурный фокус на подсказке о сроках');
  await nextDelivery.focus();
  await timingNote.waitFor({state:'hidden'});
  await timingHelp.click();
  await expectTimingOpen('H05: нажатие на подсказку о сроках');

  if (!await productDetails.isVisible()) await disclosure.click();
  const adjacentPlan=deliveryPlans[1];
  const adjacentTotal=adjacentPlan.rows.reduce((sum,row)=>sum+(row.recommended_order_qty??0),0);
  const adjacentOrder=adjacentPlan.rows.find(row=>row.sku_id==='SURF_001').recommended_order_qty;
  await nextDelivery.click();
  await checkSelectedDelivery(secondDelivery);
  assert(await expandedCards()===0 && await text('#order-count')===String(adjacentTotal) &&
    await el('[data-qty=SURF_001]').inputValue()===String(adjacentOrder) && !await why.isVisible(),
    'H05: переход на соседнюю дату не обновил заказ или смешал черновики');
  assert((await text('#plan-title')).includes('2 января') && (await text('#cutoff')).includes('31 декабря'),
    'H05: при смене поставки не обновилось расписание');
  const adjacentFile=await downloadFrom('#export');
  assert(adjacentFile.file===`Surf-Seasons-${secondDelivery}.csv` &&
    adjacentFile.contents.includes(`"${adjacentPlan.as_of_at}";"${adjacentPlan.receipt_at}"`),
    'H05: выгрузка не соответствует выбранной поставке');
  await prevDelivery.click();
  await checkSelectedDelivery(firstDelivery);
  assert(await qty.inputValue()==='3' && await why.inputValue()==='Контрольная корректировка' && await text('#order-count')==='41',
    'H05: возврат к первой поставке потерял черновик');
  await pick.fill('2025-01-22');
  await pick.dispatchEvent('change');
  await checkSelectedDelivery('2025-01-22');
  await expectText('#cutoff','20 января');
  const calendarAfterPick=await text('#cutoff');
  await dateButton(lastDelivery).click();
  await checkSelectedDelivery(lastDelivery);
  assert(await nextDelivery.isDisabled() && await calendar.isVisible(),'H05: последнее доступное окно календаря');
  result.H05={dates:buttons.length,firstDelivery,lastDelivery,receiptAfterNext:secondDelivery,adjacentTotal,adjacentFile:adjacentFile.file,
    initialDeliveryTitle,initialCutoff,calendarAfterPick,help:['hover','focus','click'],draftAfterReload:'3',restored:'3'};
  await el('#sales-open').click();await el('#ss-example').click();await expectText('#ss-title','02.04.2025');
  const sample=await text('#ss-rows');assert(sample.includes('Мало истории')&&sample.includes('3 / 4')&&sample.includes('4 / 4'),'H06: недостаточно истории');
  result.H06={period:'02.04.2025',rows:sample};
  const csv=['date;sku;quantity','2025-03-05;A;0','2025-03-12;A;2','2025-03-19;A;3','2025-03-26;A;90','2025-03-31;A;5',
    '2025-04-02;A;999','2025-04-02;B;99'].join('\n');
  await upload(csv);await expectText('#ss-summary','demo.csv');await el('#ss-date').fill('2025-03-31');
  await el('#ss-date').dispatchEvent('change');await expectText('#ss-rows','2,5');
  assert(await el('#ss-rows tr').count()===1,'H07: утечка артикула из будущего');
  await el('#ss-rows summary').first().click();const details=await text('#ss-rows details');
  assert(details.includes('05.03.2025')&&details.includes('0 шт.'),'H07: нулевое наблюдение');
  result.H07={forecast:'2,5',includedSku:'A',hiddenFutureSku:'B'};
  await upload(csv+'\n2025-03-31;A;');await expectText('#ss-status','неотрицательное количество');
  assert((await text('#ss-rows')).includes('2,5'),'H08: ошибочный файл изменил расчёт');
  await upload(csv+'\n2025-03-31;A;0');await expectText('#ss-status','повтор товара');
  result.H08={emptyRejected:true,duplicateRejected:true,previousForecast:'2,5'};
  await el('#plan-tab').click();
  await page.goto(address+'#date=2025-01-01&sku=SURF_004&view=plan');
  await page.reload();
  await el('#order-count').waitFor();
  await page.setViewportSize({width:320,height:844});
  const narrowOrder=await inspectOrderLayout();
  assert(narrowOrder.width===320 && narrowOrder.overflow.length===0 && await expandedCards()===0,
    'H09: узкий список заказов переполняется или сам раскрывает карточку');
  assert(await calendar.isVisible() && await dateStrip.evaluate(strip=>strip.scrollWidth>strip.clientWidth),
    'H09: узкий календарь не прокручивается по горизонтали');
  await dateStrip.hover();
  const initialScroll=await dateStrip.evaluate(strip=>strip.scrollLeft);
  await page.mouse.wheel(420,0);
  await page.waitForFunction(left=>document.getElementById('weekdays').scrollLeft>left,initialScroll);
  const wheelScroll=await dateStrip.evaluate(strip=>strip.scrollLeft)-initialScroll;
  await checkSelectedDelivery(firstDelivery);
  const moveOnCalendar=async (from,key,to)=>{
    await dateButton(from).press(key);
    await checkSelectedDelivery(to);
    assert(await dateButton(to).evaluate(day=>day===document.activeElement),'H09: потерян клавиатурный фокус календаря');
  };
  await moveOnCalendar(firstDelivery,'ArrowRight',secondDelivery);
  await moveOnCalendar(secondDelivery,'ArrowLeft',firstDelivery);
  await moveOnCalendar(firstDelivery,'End',lastDelivery);
  assert(await nextDelivery.isDisabled(),'H09: календарь вышел за конечную поставку');
  await moveOnCalendar(lastDelivery,'Home',firstDelivery);
  assert(await prevDelivery.isDisabled(),'H09: календарь вышел за начальную поставку');
  await page.setViewportSize({width:390,height:844});
  const mobileOrder=await inspectOrderLayout();
  assert(mobileOrder.overflow.length===0 && await qty.isVisible(),'H09: количество закрыто или строки заказа выходят за границы');
  await disclosure.click();
  const expandedMobileOrder=await inspectOrderLayout();
  assert(await productDetails.isVisible() && await expandedCards()===1 && expandedMobileOrder.width===390 && expandedMobileOrder.overflow.length===0,
    'H09: расчёт на мобильном не раскрывается или расширяет страницу');
  await disclosure.click();
  assert(await visibleDetails()===0,'H09: расчёт на мобильном не сворачивается');
  const widths=[mobileOrder.width];
  await el('#results-tab').click();widths.push(await page.evaluate(()=>document.documentElement.scrollWidth));
  assert(widths.every(n=>n===390)&&errors.length===0,'H09: ошибки браузера или ширина страницы');
  result.H09={widths,narrowOrder,mobileOrder,calendar:{wheelScroll,keyboard:['ArrowRight','ArrowLeft','End','Home']},errors};

  const methods=['base','guard','boost','minmax'];
  const compact=value=>value.replace(/\s/g,'');
  const chart=kind=>`[data-role="${kind}-chart"]`;
  const chartRow=(kind,method)=>`${chart(kind)} [data-method="${method}"]`;
  const rule=el('select[data-role=rule]');
  const radio=method=>el(`input[name=srf-rule][value="${method}"]`);
  const {comparison,economy,limits}=require('../../../outputs/surf_seasons_d2_procurement_minmax/summary.json');
  const percent=new Intl.NumberFormat('ru-RU',{style:'percent',minimumFractionDigits:2,maximumFractionDigits:2});
  const expectedShare=compact(percent.format(comparison.unmet_demand_qty/comparison.potential_demand_qty));
  for (const [kind,expected] of [['share',['34,26%','34,18%','59,90%',expectedShare]],['waste',['3285','3291','1287',String(comparison.wasted_qty)]]]) {
    assert(await el(`${chart(kind)} [data-method]:visible`).count()===methods.length,`H10: состав диаграммы ${kind}`);
    for (const [index,method] of methods.entries()) {
      assert(compact(await text(`${chartRow(kind,method)} .srf-r-value`))===expected[index],`H10: значение на диаграмме ${kind}, ${method}`);
    }
  }
  assert(await rule.inputValue()==='base' && await radio('base').isChecked(),'H10: календарная база по умолчанию');
  await radio('guard').check();
  assert(await rule.inputValue()==='guard','H10: список обновился после выбора защитного минимума');
  assert(compact(await text('[data-role=gain]'))==='+2780₽','H10: экономика защитного минимума');
  await rule.selectOption('boost');
  assert(await radio('boost').isChecked(),'H10: выбор бустинга синхронизирован');
  for (const kind of ['share','waste']) {
    assert(await el(chartRow(kind,'boost')).getAttribute('aria-current')==='true',`H10: выбранная методика не выделена на диаграмме ${kind}`);
  }
  assert(await radio('minmax').isEnabled(),'H10: рассчитанный Min–Max недоступен');
  await radio('minmax').check();
  assert(await rule.inputValue()==='minmax','H10: выбор Min–Max не отражён в списке');
  for (const kind of ['share','waste']) {
    assert(await el(chartRow(kind,'minmax')).getAttribute('aria-current')==='true',`H10: Min–Max не выделен на диаграмме ${kind}`);
  }
  const wasteBarFits=await el(`${chartRow('waste','minmax')} .srf-r-track`).evaluate(track=>
    track.firstElementChild.getBoundingClientRect().right<=track.getBoundingClientRect().right+1
  );
  assert(wasteBarFits,'H10: столбик Min–Max выходит за пределы шкалы списаний');
  const gain=Number(compact(await text('[data-role=gain]')).replace('−','-').replace('₽','').replace(',','.'));
  assert(gain===economy.gross_product_gain_rub,'H10: товарный результат Min–Max отличается от эксперимента');
  const minmax=el('details[data-role=minmax]');
  assert(await minmax.isVisible() && await minmax.evaluate(node=>node.open),'H10: параметры Min–Max скрыты');
  await minmax.locator('summary').click();
  await el('[data-role=minmax-jump]').click();
  assert(await minmax.evaluate(node=>node.open && document.activeElement===node.querySelector('summary')),'H10: переход к границам Min–Max');
  const limitRows=el('[data-role=minmax-limits] tr[data-sku]');
  const expectedLimits=limits.map(r=>[r.sku_id,String(r.min_stock),String(r.max_stock)]);
  const visibleLimits=await limitRows.evaluateAll(rows=>rows.map(row=>[
    row.dataset.sku, ...Array.from(row.cells).slice(-2).map(cell=>cell.textContent.trim())
  ]));
  assert(limits.length>0 && JSON.stringify(visibleLimits)===JSON.stringify(expectedLimits),'H10: пороги Min–Max в таблице отличаются от эксперимента');
  const minmaxFile=await downloadFrom('[data-role=minmax-download]');
  const [header,...exportedLimits]=minmaxFile.contents.trim().split(/\r?\n/).map(row=>row.replaceAll('"','').split(';'));
  assert(header.join(';')==='sku_id;min_stock;max_stock' && JSON.stringify(exportedLimits)===JSON.stringify(expectedLimits),'H10: CSV Min–Max отличается от порогов эксперимента');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth)===390,'H10: таблица порогов расширяет мобильную страницу');
  assert(errors.length===0,'H10: ошибки браузера при смене методики');
  result.H10={methods,selected:'minmax',expectedShare,waste:comparison.wasted_qty,gain,limits:limits.length,file:minmaxFile.file};

  await el('#forecast-tab').click();
  const rawSales=[
    'date;sku;quantity;available_at;projected_usable_qty;min_qty;max_qty',
    '2025-03-05;A;0;;;;',
    '2025-03-12;A;2;;;;',
    '2025-03-19;A;3;;;;',
    '2025-03-26;A;6;2025-03-31T23:00:00+03:00;;;',
    '2025-03-31;A;4;;2,5;4;9',
    '2025-04-02;A;4;;;;',
    '2025-04-07;A;4;;4;4;9',
    '2025-04-09;A;5;;;;',
    '2025-04-09;B;99;;;;',
    '2025-03-05;C;0;;;;',
    '2025-03-12;C;2;;;;',
    '2025-03-19;C;3;;;;',
    '2025-03-26;C;6;2025-03-31T23:01:00+03:00;;;'
  ].join('\n');
  await upload(rawSales);
  await expectText('#ss-title','11.04.2025');
  const forecastOn=async(cutoff,target)=>{
    await el('#ss-date').fill(cutoff);
    await el('#ss-date').dispatchEvent('change');
    await expectText('#ss-title',target);
  };
  const skuRow=sku=>el('#ss-rows tr').filter({has:page.getByText(sku,{exact:true})});
  await forecastOn('2025-03-31','02.04.2025');
  const orderForA=skuRow('A').locator('[data-role=order]');
  assert(await skuRow('A').locator('[data-role=median]').innerText()==='2,5','H11: прогноз использовал данные после 23:00 или потерял своевременную строку');
  assert(compact(await orderForA.innerText()).replace('шт.','')==='7','H11: Min–Max не округлил заказ 9 − 2,5 вверх');
  assert(await skuRow('C').locator('[data-role=median]').innerText()==='Мало истории','H11: в прогноз попала строка, доступная в 23:01');
  await skuRow('C').locator('summary').click();
  assert((await skuRow('C').innerText()).includes('опубликовано позже'),'H11: причина пропуска поздней строки не видна');
  assert(await skuRow('B').count()===0,'H11: в прогноз попал будущий товар');
  const forecastFile=await downloadFrom('#ss-export');
  const quotedRow=cells=>cells.map(cell=>`"${cell}"`).join(';');
  const forecastRow=quotedRow(['2025-03-31','2025-04-02','A','2,5','4','Рассчитан','0','2','3','6',
    '2,5','4','9','7','Рассчитан','2025-03-31T23:00:00+03:00','','not_calculated','','']);
  assert(forecastFile.file==='sales-forecast-2025-04-02.csv' && forecastFile.contents.split(/\r?\n/).includes(forecastRow),
    'H11: дата D+2, история и заказ в CSV прогноза');

  await forecastOn('2025-04-07','09.04.2025');
  assert(await skuRow('A').locator('[data-role=median]').innerText()==='3,5','H11: неверный прогноз после изменения даты закрытия');
  assert(compact(await orderForA.innerText()).replace('шт.','')==='0','H11: при запасе, равном минимуму, появился заказ');
  const pairCount=await text('#ss-backtest-count');
  const medianMae=await text('#ss-backtest-median');
  const baselineMae=await text('#ss-backtest-naive');
  assert([pairCount,medianMae,baselineMae].join('|')==='1|1,5|2','H11: MAE по общим парам расчёта');
  const backtestFile=await downloadFrom('#ss-backtest-export');
  const backtestRows=backtestFile.contents.trim().split(/\r?\n/);
  const backtestRow=quotedRow(['2025-03-31','2025-04-02','A','4','2,5','6','1,5','2','2025-03-31T23:00:00+03:00']);
  assert(backtestFile.file==='sales-backtest-through-2025-04-07.csv' && backtestRows.length===2 && backtestRows[1]===backtestRow,
    'H11: дата отсечения и единственная общая пара в CSV аудита');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth)===390,'H11: CSV-прогноз расширяет мобильную страницу');
  assert(errors.length===0,'H11: ошибки браузера при проверке CSV-прогноза');
  result.H11={forecast:'2,5',order:7,orderAtMin:0,pairCount,medianMae,baselineMae,forecastFile:forecastFile.file,backtestFile:backtestFile.file};

  if (checkBoost) {
    const cutoff='2025-03-31',target='2025-04-02';
    const fixture=(quantity,extra=[])=>{
      const entries=['date;sku;quantity'];
      for (const date=new Date('2024-10-01'); date.toISOString().slice(0,10)<=cutoff; date.setUTCDate(date.getUTCDate()+1)) {
        entries.push(`${date.toISOString().slice(0,10)};A;${quantity}`);
      }
      for (const date of ['2025-03-05','2025-03-12','2025-03-19','2025-03-26']) entries.push(`${date};C;5`);
      return [...entries,...extra].join('\n');
    };
    const loadAndTrain=async(raw,name,referenceQty)=>{
      await upload(raw,name);
      await expectText('#ss-summary',name);
      await forecastOn(cutoff,'02.04.2025');
      await el('#ss-boost-status[data-state=idle]').waitFor();
      const [response]=await Promise.all([
        page.waitForResponse(item=>new URL(item.url()).pathname===forecastPath && item.request().method()==='POST'),
        el('#ss-boost-run').click()
      ]);
      assert(response.ok(),`H12: HTTP ${response.status()} от API бустинга`);
      const request=response.request().postDataJSON();
      assert(request.cutoff===cutoff && request.rows.some(row=>row.sku==='A' && row.date===cutoff && row.quantity===referenceQty),
        'H12: API не получил выбранную дату и содержимое загруженного CSV');
      const payload=await response.json();
      assert(payload.cutoff===cutoff && payload.target===target && payload.model==='HistGradientBoostingRegressor' &&
        payload.method==='boosting_calendar' && payload.training_rows>=80,'H12: API вернул другой метод, период или пустое обучение');
      await el('#ss-boost-status[data-state=success]').waitFor();
      const rich=payload.predictions.find(row=>row.sku==='A'), sparse=payload.predictions.find(row=>row.sku==='C');
      assert(rich?.status==='ok' && rich.forecast===referenceQty,'H12: контрольная постоянная история дала неверный прогноз');
      assert(sparse?.status==='insufficient_history' && sparse.forecast===null,'H12: модель вернула прогноз по неполной истории');
      const richCell=skuRow('A').locator('[data-role=boost][data-status=ok]');
      const displayed=Number(compact(await richCell.innerText()).replace('шт.','').replace(',','.'));
      assert(displayed===rich.forecast,'H12: основная колонка отличается от ответа API');
      const sparseCell=skuRow('C').locator('[data-role=boost][data-status=insufficient_history]');
      assert(await sparseCell.isVisible() && (await sparseCell.innerText()).includes('Мало истории') &&
        await skuRow('C').locator('[data-role=median]').innerText()==='5','H12: бустинг для редких данных подменился медианой');
      return {forecast:rich.forecast,trainingRows:payload.training_rows};
    };

    const before=await loadAndTrain(fixture(3),'hgb-before.csv',3);
    const futureRows=['2025-04-02;A;900','2025-04-02;FUTURE;999'];
    const withFuture=await loadAndTrain(fixture(3,futureRows),'hgb-with-future.csv',3);
    assert(before.forecast===withFuture.forecast && before.trainingRows===withFuture.trainingRows && await skuRow('FUTURE').count()===0,
      'H12: будущие продажи повлияли на прогноз, обучение или состав товаров');
    const changed=await loadAndTrain(fixture(11,futureRows),'hgb-changed.csv',11);
    assert(changed.forecast!==before.forecast,'H12: прогноз не изменился после замены истории');

    const boostFile=await downloadFrom('#ss-export');
    const [columns,...rows]=boostFile.contents.trim().split(/\r?\n/).map(line=>line.replaceAll('"','').split(';'));
    const boostColumn=columns.indexOf('Прогноз бустинга, шт.');
    assert(boostColumn>=0 && columns.slice(boostColumn).join(';')==='Прогноз бустинга, шт.;Статус бустинга;Метод бустинга;Строк обучения',
      'H12: CSV не содержит реквизиты прогноза бустинга');
    const richCsv=rows.find(row=>row[2]==='A'), sparseCsv=rows.find(row=>row[2]==='C');
    assert(boostFile.file==='sales-forecast-2025-04-02.csv' && richCsv?.slice(boostColumn).join(';')===
      `${changed.forecast};ok;boosting_calendar;${changed.trainingRows}`,'H12: CSV бустинга отличается от ответа API');
    assert(sparseCsv?.[3]==='5' && sparseCsv?.[boostColumn]==='' && sparseCsv?.[boostColumn+1]==='insufficient_history',
      'H12: CSV выдал медиану за прогноз бустинга для редких данных');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth)===390,'H12: колонка бустинга расширяет мобильную страницу');
    assert(errors.length===0,'H12: ошибки браузера при обучении бустинга');
    result.H12={before:before.forecast,withFuture:withFuture.forecast,changed:changed.forecast,trainingRows:changed.trainingRows,
      sparseBoost:null,sparseMedian:5,file:boostFile.file};
  }

  await el('#history-tab').click();
  const fileInput=el('#history-files');
  const historyUpload=files=>fileInput.setInputFiles(files.map(([name,contents])=>({
    name,mimeType:'text/csv',buffer:Buffer.from(contents)
  })));
  const oldForecast=[
    'Дата закрытия;Дата прогноза;Артикул;Прогноз продаж, шт.;Наблюдений;Статус',
    '2025-03-31;2025-04-02;A;2,5;4;Рассчитан'
  ].join('\n');
  const historySources=[[orderFile.file,'\uFEFF'+orderFile.contents],['old-sales-forecast.csv',oldForecast]];
  const actuals=[
    'date;sku;quantity;received_qty;wasted_qty;closing_stock_qty',
    '2025-01-01;SURF_004;4;3;0;1',
    '2025-04-02;A;0;;;'
  ].join('\n');
  const metric=name=>text(`#history-metrics [data-metric="${name}"] [data-role=value]`);
  const methodMetric=(method,name)=>text(`#history-method-rows tr[data-method="${method}"] [data-role="${name}"]`);
  const historyPairCounts=()=>Promise.all(['order_export','median_4_weekdays'].map(method=>methodMetric(method,'pairs')));
  const historySku=el('#history-sku');
  const historyRow=(date,sku)=>`#history-rows tr[data-date="${date}"][data-sku="${sku}"]`;
  const orderEvidence=historyRow('2025-01-01','SURF_004');
  const medianEvidence=historyRow('2025-04-02','A');
  await historyUpload(historySources);
  await el('#history-status[data-state=success]').waitFor();
  await el(orderEvidence).waitFor();
  const rowsWithoutFacts=await el('#history-rows tr').count();
  assert(rowsWithoutFacts>1 && (await historyPairCounts()).join('|')==='0|0' && await text(`${orderEvidence} [data-role=actual]`)==='—',
    'H13: импортированные расчёты ошибочно получили факт');
  await historyUpload([['newly-arrived-sales.csv',actuals]]);
  await el('#history-status[data-state=success]').waitFor();
  assert((await historyPairCounts()).join('|')==='1|1' && await el('#history-rows tr').count()===rowsWithoutFacts,
    'H13: факт задублировал строки расчётов или создал неверные пары');
  assert(await text(`${orderEvidence} [data-role=actual]`)==='4' && await text(`${orderEvidence} [data-role=received]`)==='3' &&
    await text(`${orderEvidence} [data-role=wasted]`)==='0' && await text(`${medianEvidence} [data-role=actual]`)==='0',
    'H13: расчёты сопоставились с неверным фактом');
  assert(await methodMetric('median_4_weekdays','wape')==='—',
    'H13: WAPE получил значение при нулевом знаменателе');
  assert(await el('#history-sales-chart svg').count()===1 && await el('#history-order-chart svg').count()===1,
    'H13: архив с фактами остался без графиков');
  const historyMethod=el('#history-method');
  await historyMethod.selectOption('median_4_weekdays');
  assert(await el('#history-method-rows tr').count()===1 && await metric('mae')==='2,5','H13: фильтр метода не обновил показатели');
  await historyMethod.selectOption('');

  await historySku.selectOption('SURF_004');
  assert(await metric('pairs')==='1' && await metric('mae')==='1,17','H13: прогноз 2,83 и факт 4 не сопоставились');
  assert(await metric('recommended')==='4' && await metric('approved')==='3','H13: импорт потерял рекомендацию или решение управляющего');
  assert(compact(await methodMetric('order_export','wape'))==='29,25%',
    'H13: неверное WAPE для импортированного заказа');
  await historySku.selectOption('SURF_018');
  assert(await metric('pairs')==='0' && await text(`${historyRow('2025-01-01','SURF_018')} [data-role=actual]`)==='—',
    'H13: отсутствующий факт выдан за нулевую продажу');
  await historySku.selectOption('');
  for (const selector of ['#history-from','#history-through']) {
    await el(selector).fill('2025-04-02');
    await el(selector).dispatchEvent('change');
  }
  assert(await metric('pairs')==='1' && await metric('sold')==='0' && await metric('mae')==='2,5','H13: нулевой факт не учтён в сравнении');
  for (const selector of ['#history-from','#history-through']) {
    await el(selector).fill('');
    await el(selector).dispatchEvent('change');
  }
  await historyUpload([...historySources,['newly-arrived-sales.csv',actuals]]);
  await el('#history-status[data-state=success]').waitFor();
  assert((await text('#history-status')).includes('Новых строк: 0') && (await historyPairCounts()).join('|')==='1|1' &&
    await el('#history-rows tr').count()===rowsWithoutFacts,
    'H13: повторный импорт увеличил архив');
  await historyUpload([['invalid-sales.csv','date;sku;quantity\n2025-01-01;SURF_004;-1']]);
  await el('#history-status[data-state=error]').waitFor();
  assert((await historyPairCounts()).join('|')==='1|1' && await el('#history-rows tr').count()===rowsWithoutFacts,
    'H13: ошибка файла изменила сохранённые расчёты');

  await page.reload();
  await el('#history-tab[aria-selected=true]').waitFor();
  assert((await historyPairCounts()).join('|')==='1|1','H13: перезагрузка потеряла архивные пары');
  await historySku.selectOption('SURF_004');
  assert(await metric('mae')==='1,17','H13: архив не восстановился после перезагрузки');
  const historyFile=await downloadFrom('#history-export');
  const [historyColumns,...archiveRows]=historyFile.contents.trim().split(/\r?\n/).map(line=>line.replaceAll('"','').split(';'));
  const filteredRow=Object.fromEntries(historyColumns.map((column,index)=>[column,archiveRows[0]?.[index]]));
  const expectedArchive={date:'2025-01-01',sku:'SURF_004',method:'order_export',forecast:'2.83',sold_qty:'4',recommended_qty:'4',
    ordered_qty:'3',received_qty:'3',wasted_qty:'0',unmet_demand_qty:'',absolute_error:'1.17',reason:'Контрольная корректировка'};
  assert(historyFile.file==='surf-history.csv' && archiveRows.length===1 &&
    Object.entries(expectedArchive).every(([key,value])=>filteredRow[key]===value),'H13: выгрузка не соответствует отфильтрованной строке архива');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth)===390,'H13: архив расширяет мобильную страницу');
  assert(errors.length===0,'H13: ошибки браузера при импорте архива');
  result.H13={rows:rowsWithoutFacts,paired:2,sku:'SURF_004',mae:1.17,zeroFact:0,reloaded:true,file:historyFile.file};

  if (checkBoost) {
    await el('#forecast-tab').click();
    const examplePath=require.resolve('../../../web/planner/data/sales-forecast-example.csv');
    const [chooser]=await Promise.all([page.waitForEvent('filechooser'),el('#ss-open').click()]);
    await chooser.setFiles(examplePath);
    await expectText('#ss-summary','sales-forecast-example.csv');
    const cutoff='2025-03-31', target='2025-04-02', sandwich='Демо-сэндвич', bowl='Демо-боул';
    await forecastOn(cutoff,'02.04.2025');
    const [response]=await Promise.all([
      page.waitForResponse(item=>new URL(item.url()).pathname===forecastPath && item.request().method()==='POST'),
      el('#ss-boost-run').click()
    ]);
    assert(response.ok(),`H14: HTTP ${response.status()} от API бустинга и FIFO`);
    const request=response.request().postDataJSON();
    const snapshot=request.inventory?.find(row=>row.sku===sandwich);
    assert(request.cutoff===cutoff && request.rows.some(row=>row.sku===sandwich && row.date===cutoff && row.quantity===5) &&
      snapshot?.shelf_life_days===2 && snapshot.stock_lots?.some(lot=>lot.quantity===2 && lot.expires_on==='2025-04-01') &&
      snapshot.incoming_d1_qty===10 && snapshot.incoming_d2_qty===1,'H14: продажи и партии из файла не дошли до сервера');
    const payload=await response.json();
    const sandwichPrediction=payload.predictions.find(row=>row.sku===sandwich);
    const bowlPrediction=payload.predictions.find(row=>row.sku===bowl);
    const order=sandwichPrediction?.order;
    assert(payload.cutoff===cutoff && payload.target===target && payload.model==='HistGradientBoostingRegressor' &&
      sandwichPrediction?.status==='ok' && Number.isFinite(sandwichPrediction.forecast) && order?.quantity===5 &&
      Math.abs(order.need_after_receipt-(sandwichPrediction.forecast-5))<1e-8 && order.need_next_morning===1.75 &&
      bowlPrediction?.status==='insufficient_history' && bowlPrediction.forecast===null && bowlPrediction.order?.quantity===null &&
      bowlPrediction.order.status==='missing_inventory',
      'H14: бустинг, ожидаемый заказ FIFO или недостаточная история мартовского примера');
    await el('#ss-boost-status[data-state=success]').waitFor();
    await el('#ss-review-order').click();
    await el('#ss-order-review').waitFor();
    const fifoRow=sku=>el(`#ss-order-rows tr[data-sku="${sku}"]`);
    const forecastCell=fifoRow(sandwich).locator('[data-role=fifo-forecast]');
    const forecastDisplayed=Number(compact(await forecastCell.innerText()).replace('шт.','').replace(',','.'));
    const fifoRecommended=await fifoRow(sandwich).locator('[data-role=fifo-recommended]').innerText();
    const finalQty=fifoRow(sandwich).locator('[data-role=fifo-final]');
    const reasonInput=fifoRow(sandwich).locator('[data-role=fifo-reason]');
    const bowlFinal=fifoRow(bowl).locator('[data-role=fifo-final]');
    assert(Math.abs(forecastDisplayed-sandwichPrediction.forecast)<0.0001 && forecastDisplayed!==order.quantity &&
      compact(fifoRecommended).replace('шт.','')==='5' && await finalQty.inputValue()==='5' &&
      await fifoRow(bowl).isVisible() && (await bowlFinal.count()===0 || !await bowlFinal.isEditable()),
      'H14: прогноз, рекомендуемое количество или редактор строки без данных отображены неверно');

    const reason='Учебная правка заявки FIFO';
    await finalQty.fill('6');
    await el('#ss-order-export').click();
    await expectText('#ss-order-status','причин');
    assert(await reasonInput.evaluate(input=>input===document.activeElement && input.getAttribute('aria-invalid')==='true'),
      'H14: незаполненная причина правки не получила фокус и отметку об ошибке');
    await reasonInput.fill(reason);
    const fifoFile=await downloadFrom('#ss-order-export');
    const [fifoColumns,...fifoEntries]=fifoFile.contents.trim().split(/\r?\n/).map(line=>line.replaceAll('"','').split(';'));
    const commonHeaders=['Артикул','Товар','Расчёт на','Приёмка','Прогноз продаж, шт.','Рекомендация, шт.','К заказу, шт.','Причина изменения'];
    const exportedSandwich=fifoEntries.find(row=>row[0]===sandwich);
    const exportedForecast=Number(exportedSandwich?.[4]?.replace(',','.'));
    assert(fifoFile.file===`Surf-Seasons-${target}.csv` && fifoColumns.slice(0,8).join('|')===commonHeaders.join('|') &&
      fifoEntries.length===1 && exportedSandwich?.slice(2,4).join('|')===`${cutoff}T23:00:00+03:00|${target}T11:00:00+03:00` &&
      Math.abs(exportedForecast-sandwichPrediction.forecast)<0.0001 && exportedSandwich.slice(5,8).join('|')===`5|6|${reason}`,
      'H14: заголовки, даты или числа подтверждённой заявки в CSV');

    await el('#ss-order-archive').click();
    await el('#history-tab[aria-selected=true]').waitFor();
    await el('#history-status[data-state=success]').waitFor();
    const importedOrder=historyRow(target,sandwich);
    await el(importedOrder).waitFor();
    assert(await el('#history-from').inputValue()===target && await el('#history-through').inputValue()===target &&
      await text(`${importedOrder} [data-role=ordered]`)==='6','H14: прямое сохранение не открыло дату подтверждённой заявки в Истории');
    await historyUpload([[fifoFile.file,'\uFEFF'+fifoFile.contents]]);
    await el('#history-status[data-state=success]').waitFor();
    assert((await text('#history-status')).includes('Новых строк: 0') && await el(importedOrder).count()===1,
      'H14: импорт точно той же скачанной заявки создал дополнительную запись');

    const actualsPath=require.resolve('../../../web/planner/data/forecast-actuals-example.csv');
    await fileInput.setInputFiles(actualsPath);
    await el('#history-status[data-state=success]').waitFor();
    await historySku.selectOption(sandwich);
    const mae=Math.abs(exportedForecast-6);
    const maeLabel=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2}).format(mae);
    assert(await metric('pairs')==='1' && await metric('mae')===maeLabel && await metric('sold')==='6' &&
      await metric('recommended')==='5' && await metric('approved')==='6' && await metric('received')==='5' &&
      await metric('writeoffs')==='1' && await text(`${importedOrder} [data-role=actual]`)==='6',
      'H14: История не сопоставила скачанную заявку и факт по товару и дате');
    await el(importedOrder).locator('summary').click();
    assert((await el(importedOrder).innerText()).includes(reason),'H14: История потеряла причину ручной правки');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth)===390 && errors.length===0,
      'H14: ошибки браузера или ширина страницы полного маршрута');
    result.H14={cutoff,target,sku:sandwich,forecast:exportedForecast,recommended:5,approved:6,reason,file:fifoFile.file,
      received:5,sold:6,wasted:1,mae:maeLabel,duplicateRowsAdded:0};
  }
  await page.goto(address+'#view=results&study=external');
  await page.reload();
  const study = await el('#external-study-json').textContent().then(JSON.parse);
  assert(await el('#external-study').isVisible() && !await el('#surf-study').isVisible(),
    'H15: прямая ссылка должна открыть внешний эксперимент');
  for(const group of ['all','no_stockout_06_21','other']){
    await el('#external-group').selectOption(group);
    const expected = study.forecast.filter(row => row.group===group && row.n>0);
    assert(expected.length===4 && await el('#external-bars li').count()===expected.length,
      'H15: выбор группы не показал четыре рассчитанных метода');
  }
  await el('#external-study details summary').click();
  for(const variant of ['imputed','observed_lower']){
   await el('#external-demand').selectOption(variant);
   for(const scenario of ['on_time_full','disruptions']){
    await el('#external-delivery').selectOption(scenario);
    const expected = study.procurement.filter(row => row.delivery_scenario===scenario && row.demand_variant===variant);
    const waste = await el('#external-policies tr td:last-child').allTextContents();
    assert(expected.length>=3 && expected.length===waste.length &&
      expected.every((row,i)=>row.waste_qty===Number(waste[i].replace(/\s/g,''))),
      'H15: значения списаний расходятся со сводкой сценария');
   }
  }
  const externalSales = await downloadFrom('#external-sales');
  const externalActuals = await downloadFrom('#external-actuals');
  assert(externalSales.contents===study.sales && externalActuals.contents===study.actuals,
    'H15: выгрузка примера не совпала с исходными файлами');
  await el('#external-run').click();
  assert(await el('#ss-results').isVisible() && await el('#forecast-tab').getAttribute('aria-selected')==='true' &&
    await el('#ss-use-availability').isChecked(),
    'H15: переход из сравнения не загрузил пример в планировщик');
  if(checkBoost){
    const [externalResponse] = await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===forecastPath && r.request().method()==='POST'),
      el('#ss-boost-run').click()
    ]);
    const body = await externalResponse.json();
    const raw = externalResponse.request().postDataJSON();
    const controlled = body.predictions.find(row => row.sku==='S0-P296');
    assert(externalResponse.ok() && body.method==='boosting_calendar_availability' &&
      raw.use_availability===true && raw.rows.some(row=>row.stockout_hours===0) &&
      controlled?.order?.quantity===7 && Math.abs(controlled.forecast-10.73511202)<0.0001,
      'H15: сервер не рассчитал прогноз и заказ по истории наличия');
    await el('#ss-review-order').click();
    await el('#ss-order-archive').click();
    await el('#history-tab[aria-selected=true]').waitFor();
    const exampleSku = body.predictions.find(row => Number.isInteger(row.order?.quantity)).sku;
    await el(historyRow(body.target, exampleSku)).waitFor();
    await el('#history-status[data-state=success]').waitFor();
    await historyUpload([[externalActuals.file,externalActuals.contents]]);
    await el('#history-status[data-state=success]').waitFor();
    await historySku.selectOption(exampleSku);
    assert(await metric('pairs')==='1' && await metric('received')==='—' && !await el('[data-metric="writeoffs"]').count(),
      'H15: фактические продажи не сопоставлены или незаполненные складские показатели стали нулями');
    await el('#forecast-tab').click();
    await el('#ss-use-availability').uncheck();
    const [regular] = await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===forecastPath && r.request().method()==='POST'),
      el('#ss-boost-run').click()
    ]);
    const regularBody = await regular.json();
    assert(regularBody.method==='boosting_calendar' && regularBody.predictions.find(row=>row.sku==='S0-P296')?.order?.quantity===6,
      'H15: обычный режим не дал контрольную заявку в 6 шт.');
  }
  assert(errors.length===0 && await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),
    'H15: ошибка страницы или горизонтальная прокрутка');
  result.H15={series:study.series,start:study.start,end:study.end,groups:3,scenarios:2,files:2,checkedApi:checkBoost};
  return result;
}
module.exports=checkBrowser;

if (require.main===module) {
  const fs=require('node:fs/promises'), path=require('node:path');
  async function main() {
    const [target,apiAddress]=process.argv.slice(2);
    if(!target)throw new Error('Укажите путь к HTML-файлу или URL кабинета.');
    const live=/^https?:\/\//i.test(target);
    if(live && apiAddress)throw new Error('Для URL кабинета используется API на том же домене.');
    const api=apiAddress?new URL(apiAddress):null;
    const origin='http://surf-demo.test';
    const address=live?new URL(target):new URL('/',origin);
    address.hash='';
    const {chromium}=require('playwright');
    const browser=await chromium.launch();
    try{
      const ctx=await browser.newContext({acceptDownloads:true});
      const page=await ctx.newPage();
      if(!live){
        const filename=path.resolve(target),root=path.dirname(filename);
        await page.route('**/*',async route=>{
          const request=route.request(),url=new URL(request.url());
          if(url.origin!==origin) return route.abort();
          if(api && url.pathname===forecastPath && request.method()==='POST'){
            const response=await route.fetch({url:api.href});
            return route.fulfill({response});
          }
          const rel=decodeURIComponent(url.pathname).replace(/^\/+/, '');
          const file=rel?path.resolve(root,rel):filename;
          if(!file.startsWith(root+path.sep))return route.abort();
          try{await route.fulfill({path:file});}catch{await route.fulfill({status:404,body:''});}
        });
      }
      console.log(JSON.stringify(await checkBrowser(page,address.href,{checkBoost:live||Boolean(api)}),null,2));
    }finally{await browser.close();}
  }
  main().catch(e=>{console.error(e.message);process.exitCode=1;});
}
