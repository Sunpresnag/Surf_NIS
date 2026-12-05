/* node docs/planner/acceptance/check_browser.cjs web/planner/index.html — требуется установленный playwright. */
async function checkBrowser(page, address) {
  const result = {}, errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const el = selector => page.locator(selector);
  const text = selector => el(selector).innerText();
  const assert = (ok, message) => {if (!ok) throw new Error(message);};
  const expectText = async (selector, expected) => {
    await page.waitForFunction(([selector,expected]) => document.querySelector(selector)?.textContent.includes(expected), [selector,expected]);
  };
  const upload = raw => el('#ss-file').setInputFiles({name:'demo.csv',mimeType:'text/csv',buffer:Buffer.from(raw)});
  await page.setViewportSize({width:1320,height:940});
  await page.goto(address+'#date=2025-01-01&sku=SURF_004&view=plan');
  await el('#order-count').waitFor();
  const initial = [await text('#order-count'),await text('#risk-count'),await text('#sales-count')];
  assert(initial.join('|')==='42|9|35,1','H01: неверные контрольные показатели');
  result.H01=initial;
  const disclosure=el('#lines .item[data-sku=SURF_004] .sku-button');
  assert(await disclosure.getAttribute('aria-expanded')==='true','H01: расчёт выбранного товара закрыт');
  await disclosure.click();
  assert(await disclosure.getAttribute('aria-expanded')==='false','H01: расчёт не сворачивается');
  await disclosure.click();
  assert(await disclosure.getAttribute('aria-expanded')==='true','H01: расчёт не раскрывается');
  await el('#risk-shortcut').click(); const risk=await el('#lines .item').count();
  await el('[data-filter=out]').click(); const out=await el('#lines .item').count();
  assert(risk===9 && out===5 && await el('#lines .qty').count()===0,'H02: состав исключений или редактируемость');
  result.H02={risk,excluded:out,editable:0};
  await el('[data-filter=active]').click();await el('#search').fill('SURF_004');
  const qty=el('[data-qty=SURF_004]'), why=el('[data-why=SURF_004]');
  assert(await qty.inputValue()==='4','H03: стартовое количество');
  await qty.fill('3');await el('#export').click();await expectText('#feedback','причин');
  result.H03={order:await text('#order-count'),blocked:await text('#feedback')};
  assert(result.H03.order==='41','H03: сумма после изменения');
  await why.fill('Контрольная корректировка');
  const waiting=page.waitForEvent('download');await el('#export').click();
  const download=await waiting, stream=await download.createReadStream(), chunks=[];
  for await (const chunk of stream) chunks.push(chunk);
  const line=Buffer.concat(chunks).toString('utf8').split(/\r?\n/).find(s=>s.startsWith('"SURF_004";'));
  assert(line?.includes('"2025-01-01T11:00:00+03:00"')&&line.endsWith(';"4";"3";"Контрольная корректировка"'),'H04: строка CSV');
  result.H04={file:download.suggestedFilename(),verifiedFields:['SURF_004','01.01.2025 11:00 МСК',4,3,'Контрольная корректировка']};
  await page.reload();assert(await qty.inputValue()==='3' && await why.inputValue()==='Контрольная корректировка','H05: черновик после перезагрузки');
  const openCalendar=async()=>{
    if (!await el('#delivery-calendar').isVisible()) await el('#date-toggle').click();
  };
  await openCalendar();
  await el('#next').click();assert(await el('#pick').inputValue()==='2025-01-08','H05: календарь');
  await openCalendar();
  await el('#prev').click();assert(await el('#pick').inputValue()==='2025-01-01' && await qty.inputValue()==='3','H05: возврат к черновику');
  await openCalendar();
  await el('#pick').fill('2025-01-22');await el('#pick').dispatchEvent('change');
  await expectText('#cutoff','20 января');
  result.H05={draftAfterReload:'3',receiptAfterWeek:'2025-01-08',restored:'3',calendar:await text('#cutoff')};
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
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:390,height:844});
  const widths=[await page.evaluate(()=>document.documentElement.scrollWidth)];
  await el('#results-tab').click();widths.push(await page.evaluate(()=>document.documentElement.scrollWidth));
  assert(widths.every(n=>n===390)&&errors.length===0,'H09: ошибки браузера или ширина страницы');
  result.H09={widths,errors};

  const methods=['base','guard','boost'];
  const compact=value=>value.replace(/\s/g,'');
  const chart=kind=>`[data-role="${kind}-chart"]`;
  const chartRow=(kind,method)=>`${chart(kind)} [data-method="${method}"]`;
  const rule=el('select[data-role=rule]');
  const radio=method=>el(`input[name=srf-rule][value="${method}"]`);
  for (const [kind,expected] of [['share',['34,26%','34,18%','59,90%']],['waste',['3285','3291','1287']]]) {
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
  assert(await radio('minmax').isDisabled(),'H10: Min–Max доступен без расчёта');
  const minmax=el('details[data-role=minmax]');
  await minmax.locator('summary').click();
  assert(await minmax.evaluate(node=>node.open) && await rule.inputValue()==='boost','H10: пояснение Min–Max изменило методику');
  assert(errors.length===0,'H10: ошибки браузера при смене методики');
  result.H10={methods, selected:'boost',minmaxAvailable:false};
  return result;
}
module.exports=checkBrowser;

if (require.main===module) {
  const fs=require('node:fs/promises'), path=require('node:path');
  async function main() {
    if(!process.argv[2])throw new Error('Укажите путь к HTML-файлу кабинета.');
    const filename=path.resolve(process.argv[2]),root=path.dirname(filename);
    const origin='http://surf-demo.test';
    const {chromium}=require('playwright');
    const browser=await chromium.launch();
    try{
      const ctx=await browser.newContext({acceptDownloads:true});
      const page=await ctx.newPage();
      await page.route('**/*',async route=>{
        const url=new URL(route.request().url());
        if(url.origin!==origin) return route.abort();
        const rel=decodeURIComponent(url.pathname).replace(/^\/+/, '');
        const file=rel?path.resolve(root,rel):filename;
        if(!file.startsWith(root+path.sep))return route.abort();
        try{await route.fulfill({path:file});}catch{await route.fulfill({status:404,body:''});}
      });
      console.log(JSON.stringify(await checkBrowser(page,origin+'/'),null,2));
    }finally{await browser.close();}
  }
  main().catch(e=>{console.error(e.message);process.exitCode=1;});
}
