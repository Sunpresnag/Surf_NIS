(() => {
 'use strict';
 const id = key => document.getElementById(key);
 const planning = JSON.parse(id('planning-json').textContent);
 const past = JSON.parse(id('past-json').textContent);
 const products = new Map(planning.products.map(p => [p.sku_id,p]));
 const days = new Map(planning.days.map(d => [d.target_date,d]));
 const dateKeys = [...days.keys()].sort();
 const sections = {plan:'plan',results:'results',forecast:'own-sales',history:'history'};
 const views = Object.keys(sections);
 const valid = row => row.recommended_order_qty !== null;
 const risk = row => valid(row) && row.shortage_before_delivery > 1e-9;
 const format = (v, digits=1) => v == null ? '—' : new Intl.NumberFormat('ru-RU',{maximumFractionDigits:digits}).format(v);
 const unit=(n,one,many,few)=>n%10===1 && n%100!==11?one: n%10>=2 && n%10<=4 && !(n%100>=12&&n%100<=14)?few:many;
 const asDate = iso => new Date(iso+'T12:00:00Z');
 const showDate=(iso,options)=>asDate(iso).toLocaleDateString('ru-RU',{...options,timeZone:'UTC'}).replace(/ г\.$/,'');
 const dayMonth = iso=>showDate(iso,{day:'numeric',month:'long'});
 const weekdaysInOrder = ['воскресенье','понедельник','вторник','среду','четверг','пятницу','субботу'];
 const weekday = iso => weekdaysInOrder[asDate(iso).getUTCDay()];
 const shift=(iso,count)=>{const d=asDate(iso);d.setUTCDate(d.getUTCDate()+count);return d.toISOString().slice(0,10)};
 const make=(tag,txt,cls)=>{const node=document.createElement(tag);if(txt!=null)node.textContent=txt;if(cls)node.className=cls;return node};
 const icon = name => {
  const namespace = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(namespace,'svg'), use = document.createElementNS(namespace,'use');
  svg.setAttribute('class','sf-icon');svg.setAttribute('aria-hidden','true');
  use.setAttribute('href','#sf-icon-'+name);svg.append(use);return svg;
 };
 const pars=new URLSearchParams(location.hash.slice(1));
 const exampleOrder = new Map(['SURF_025','SURF_004','SURF_026','SURF_023'].map((sku,index)=>[sku,index]));
 let day=days.get(pars.get('date'))||planning.days[0], selected=products.has(pars.get('sku'))?pars.get('sku'):'SURF_025', filter=['active','risk','out'].includes(pars.get('filter'))?pars.get('filter'):'active', section='plan';
 let expanded = pars.get('open') !== '0';
 const drafts=new Map(), lines=id('lines'), pane=id('product-pane'), feed=id('feedback'), pick=id('pick');
 pick.min=dateKeys[0];pick.max=dateKeys[dateKeys.length-1];
 function recordKey(row){return 'surf-plan/2/'+day.run_id+'/'+row.sku_id}
 function draftOf(row){
  const k=recordKey(row);if(drafts.has(k))return drafts.get(k);
  let draft={qty:String(row.recommended_order_qty??''),reason:''};
  try {let saved=JSON.parse(localStorage.getItem(k)||'null');
   if(!saved && day.date==='2024-12-30'){
    const legacy=JSON.parse(localStorage.getItem('surf-seasons:order:'+day.run_id+':five:v1')||'null');
    saved=legacy?.[row.sku_id];
   }
   if(saved&&typeof saved.qty==='string'&&saved.qty.length<=4)draft={qty:saved.qty,reason:typeof saved.reason==='string'?saved.reason.slice(0,240):''};
  }catch{}
  drafts.set(k,draft);return draft;
 }
 function persist(row){try{localStorage.setItem(recordKey(row),JSON.stringify(draftOf(row)))}catch{}}
 function setAddress(){
  const state=new URLSearchParams({date:day.target_date,sku:selected,view:section,filter});
  if(!expanded)state.set('open','0');
  if(section==='results')state.set('method',id('srf-method').value);
  try{history.replaceState(null,'','#'+state.toString())}catch{}
 }
 function feedback(text='',bad=false){feed.textContent=text;feed.classList.toggle('error',bad)}
 const isQty=s=>/^\d{1,4}$/.test(s);
 function updatedSummary(){
  const allowed=day.rows.filter(valid);const vals=allowed.map(r=>draftOf(r).qty);
  const qtyOK=vals.every(isQty), total=vals.reduce((s,n)=>s+(isQty(n)?Number(n):0),0);
  const sumModel=allowed.reduce((s,r)=>s+r.recommended_order_qty,0);
  id('order-count').textContent=qtyOK?format(total,0):'—';
  const n=vals.filter(n=>isQty(n)&&Number(n)>0).length;
  id('order-coverage').textContent=n+' '+unit(n,'позиция','позиций','позиции')+(qtyOK&&sumModel!==total?' · по расчёту '+sumModel+' шт.':' · в пути '+allowed.reduce((s,r)=>s+(r.known_receipt_d1_qty||0),0)+' шт. на '+dayMonth(shift(day.date,1)));
  const predicted=allowed.filter(r=>r.forecast_sales_qty!=null);
  id('sales-count').textContent=format(predicted.reduce((s,r)=>s+r.forecast_sales_qty,0));
  id('sales-coverage').textContent=dayMonth(day.target_date)+' · по '+predicted.length+' товарам';
  const nr=allowed.filter(risk).length, excluded=day.rows.length-allowed.length;
  id('risk-count').textContent=nr;
  id('risk-count').hidden=!nr;
  const riskUnit=unit(nr,'товар','товаров','товара');
  id('risk-unit').textContent=nr?riskUnit:'';
  id('risk-message').textContent=nr?(riskUnit==='товар'?'До поставки может закончиться ':'До поставки могут закончиться '):'До поставки ожидается достаточный запас';
  id('risk-banner').classList.toggle('quiet-risk',!nr);
  id('risk-shortcut').hidden=!nr;
  id('out-label').textContent=excluded+' '+unit(excluded,'товар','товаров','товара')+' без расчёта';
 }
 function drawCal(){
  const current=day.target_date,d=asDate(current),monday=shift(current,-((d.getUTCDay()+6)%7));
  id('plan-title').textContent='Заказ на '+weekday(current)+', '+dayMonth(current);
  id('cutoff').textContent='Поставка в 11:00 · расчёт в '+weekday(day.date)+(day===planning.days[0]?'':', '+dayMonth(day.date))+' в 23:00';
  id('cal-month').textContent=showDate(current,{month:'long',year:'numeric'});pick.value=current;
  const events=day.events||[],holiday=day.calendar?.holiday_name||'';
  id('day-context').hidden=!holiday&&!events.length;id('day-context').open=false;
  id('day-context-title').textContent=dayMonth(current)+' · '+[holiday,events.length?events.length+' '+unit(events.length,'событие','событий','события'):''].filter(Boolean).join(' · ');
  id('day-context-body').textContent=events.length?events.map(e=>e.event_name+' (известно с '+dayMonth(e.announced_date)+')').join('. ')+'. Влияние конкретного события отдельно не измерялось.':'Тип дня взят из календаря учебного набора.';
  id('prev').disabled=monday<=dateKeys[0];id('next').disabled=shift(monday,7)>dateKeys.at(-1);
  const list=id('weekdays');list.replaceChildren();for(let i=0;i<7;i++){
   const k=shift(monday,i),dm=asDate(k),week=showDate(k,{weekday:'short'}),b=make('button',null,'day'+(i>=5?' weekend':''));
   b.type='button';b.disabled=!days.has(k);b.setAttribute('aria-pressed',String(k===current));b.setAttribute('aria-label',dayMonth(k)+', '+showDate(k,{weekday:'long'}));b.dataset.day=k;
   b.append(make('span',week),make('b',dm.getUTCDate()));b.addEventListener('click',()=>chooseDay(k));list.append(b);
  }
  id('prev').onclick=()=>chooseDay(shift(current,-7)<dateKeys[0]?dateKeys[0]:shift(current,-7));
  id('next').onclick=()=>chooseDay(shift(current,7)>dateKeys.at(-1)?dateKeys.at(-1):shift(current,7));
 }
 function filtered(){
  const query=id('search').value.toLocaleLowerCase('ru').trim();
  return day.rows.filter(r=>(filter==='out'?!valid(r):filter==='risk'?risk(r):valid(r))&&
   (r.sku_id+' '+products.get(r.sku_id).product_name).toLocaleLowerCase('ru').includes(query))
   .sort((a,b)=>{
    if(filter==='risk')return b.shortage_before_delivery-a.shortage_before_delivery;
    const exampleRank = day===planning.days[0]&&filter==='active'
      ? (exampleOrder.get(a.sku_id)??exampleOrder.size)-(exampleOrder.get(b.sku_id)??exampleOrder.size) : 0;
    return exampleRank||(b.recommended_order_qty??0)-(a.recommended_order_qty??0)||products.get(a.sku_id).product_name.localeCompare(products.get(b.sku_id).product_name,'ru');
   });
 }
 function showHistory(row,product){
  const hist=planning.history.filter(r=>r.sku_id===row.sku_id&&r.date<=day.date);
  const prev=past.filter(r=>r.sku_id===row.sku_id&&r.date<=day.date);
  window.renderProduct(pane,{day,row,product,history:hist,previousForecasts:prev});
  id('product-history').showModal();
 }
 function highlight(){
  for(const item of lines.querySelectorAll('.item')){
   const on=expanded&&item.dataset.sku===selected;
   item.classList.toggle('active',on);
   item.querySelector('.sku-button').setAttribute('aria-expanded',String(on));
   item.querySelector('.item-details').hidden=!on;
  }
 }
 function orderBreakdown(row,product){
  const panel=make('div',null,'item-details');panel.id='details-'+row.sku_id;
  if(valid(row)){
   const calc=make('div',null,'item-calc'+(risk(row)?'':' no-risk'));
   if(risk(row)){
    const warning=make('div',null,'calc-warning'), copy=make('div');
    const heading=make('strong','До 11:00 возможна нехватка');
    heading.append(make('span','≈ '+format(row.shortage_before_delivery,2)+' шт.','calc-amount'));
    copy.append(heading,
     make('p','Новая партия поступит позже.'));
    warning.append(icon('warning'),copy);calc.append(warning);
   }
   const explanation=make('div',null,'calc-explanation'), summary=make('p',null,'calc-copy'), copy=make('span');
   const afternoon=row.need_after_receipt, morning=row.need_next_morning, total=afternoon+morning;
   copy.append('После поставки ',make('strong',format(afternoon,2)));
   if(product.shelf_life_days>1)copy.append(' + утром '+dayMonth(shift(day.target_date,1))+' ',make('strong',format(morning,2)));
   copy.append(' = потребность ≈ ',make('strong',format(total,2)),' → ',make('strong',row.recommended_order_qty+' шт.'));
   summary.append(icon('box'),copy);explanation.append(summary);
   if(total>0){
    const bar=make('div',null,'calc-track');bar.setAttribute('aria-hidden','true');
    for(const quantity of [afternoon,morning]){
     if(!quantity)continue;
     const share=quantity/total;
     const part=make('span',share>=.15?format(quantity,2)+' шт.':'','calc-part');
     part.style.width=share*100+'%';bar.append(part);
    }
    explanation.append(bar);
   }
   calc.append(explanation);panel.append(calc);
  }else{
   panel.append(make('p',planning.statuses[row.status]||'Для этого товара заказ не формируется.','empty'));
  }
  const meta=make('div',null,'details-meta'), historyButton=make('button','Партии и история продаж','textbtn');
  historyButton.type='button';historyButton.addEventListener('click',()=>showHistory(row,product));
  if(valid(row))meta.append(make('span','К 11:00 ожидаемый остаток '+format(row.stock_before_receipt,2)+' шт.'));
  meta.append(historyButton);panel.append(meta);
  return panel;
 }
 function orderCard(row,maxForecast){
  const sku=row.sku_id, product=products.get(sku), item=make('article',null,'item'), header=make('div',null,'item-heading');
  item.dataset.sku=sku;
  const toggle=make('button',null,'sku-button'), title=make('span',null,'sku-title');
  toggle.type='button';toggle.setAttribute('aria-controls','details-'+sku);toggle.setAttribute('aria-label',product.product_name);
  toggle.addEventListener('click',()=>{expanded=selected!==sku||!expanded;selected=sku;highlight();setAddress()});
  title.append(make('span',product.product_name));
  if(!valid(row))title.append(make('small',planning.statuses[row.status]||'Нет расчёта','reason-origin'));
  const forecast=make('span',null,'item-forecast'), chevron=make('span',null,'item-chevron');
  if(row.forecast_sales_qty==null){
   forecast.textContent='Прогноз недоступен';
  }else{
   const caption=make('span'), track=make('span',null,'item-track'), bar=make('i');
   caption.append('Прогноз продаж за весь день: ',make('strong',format(row.forecast_sales_qty)+' шт.'));
   track.setAttribute('aria-hidden','true');bar.style.width=row.forecast_sales_qty/maxForecast*100+'%';
   track.append(bar);forecast.append(caption,track);
  }
  chevron.append(icon('chevron-down'));toggle.append(title,forecast,chevron);header.append(toggle);item.append(header);
  const qcell=make('div',null,'qty-cell');header.append(qcell);
  if(valid(row)){
   const draft=draftOf(row), field=make('label',null,'qty-label'), entry=make('span',null,'qty-entry'), q=make('input',null,'qty');
   q.type='text';q.inputMode='numeric';q.maxLength=4;q.autocomplete='off';q.value=draft.qty;q.dataset.qty=sku;q.setAttribute('aria-label','К заказу — '+product.product_name);
   entry.append(q,make('span','шт.'));field.append('Заказать',entry);qcell.append(field);
   const ex=make('label',null,'ex-row'), why=make('input',null,'why');
   why.type='text';why.maxLength=240;why.value=draft.reason;why.placeholder='Причина изменения';why.dataset.why=sku;why.setAttribute('aria-label','Причина изменения — '+product.product_name);
   ex.append(make('span','Расчёт: '+row.recommended_order_qty+' шт.'),why);item.append(ex);
   const sync=()=>{
    const ok=isQty(q.value), changed=ok&&Number(q.value)!==row.recommended_order_qty;
    ex.hidden=!changed;q.classList.toggle('changed',changed);q.setAttribute('aria-invalid',String(!ok));
    q.style.width=Math.max(2,q.value.length+.2)+'ch';
   };
   sync();
   q.addEventListener('input',()=>{draft.qty=q.value;persist(row);sync();feedback();updatedSummary()});
   why.addEventListener('input',()=>{draft.reason=why.value;persist(row);why.removeAttribute('aria-invalid');feedback()});
  }else{
   qcell.append(make('span','—','qty-unavailable'));
  }
  item.append(orderBreakdown(row,product));
  return item;
 }
 function drawList(){
  document.querySelectorAll('[data-filter]').forEach(button=>{
   const active=button.dataset.filter===filter;
   button.setAttribute('aria-pressed',String(active));
   if(button.dataset.filter==='active')button.hidden=active;
  });
  id('order-list-title').textContent={active:'Обзор всех товаров',risk:'Товары с риском нехватки',out:'Товары без расчёта'}[filter];
  const rows=filtered();
  if(!rows.some(r=>r.sku_id===selected)){selected=rows[0]?.sku_id||'';expanded=true}
  const maxForecast=Math.max(1,...day.rows.map(row=>row.forecast_sales_qty??0));
  lines.replaceChildren(...rows.map(row=>orderCard(row,maxForecast)));
  if(!rows.length)lines.append(make('p',filter==='risk'&&!id('search').value?'Модель не ожидает нехватки до приёмки.':'Подходящих товаров нет.','empty'));
  highlight();
 }
 function refresh(){drawCal();updatedSummary();drawList();setAddress()}
 function chooseDay(k){if(!days.has(k))return;day=days.get(k);feedback();refresh()}
 function switchSection(s){
  section=s;id('order-steps').hidden=s!=='plan';
  for(const view of views){
   id(sections[view]).hidden=view!==s;
   const tab=id(view+'-tab');tab.setAttribute('aria-selected',String(view===s));tab.tabIndex=view===s?0:-1;
  }
  setAddress();
 }
 document.querySelectorAll('[data-filter]').forEach(button=>button.onclick=()=>{
  filter=button.dataset.filter;id('search').value='';drawList();setAddress();
  if(button.hidden)id('search').focus();
 });
 id('search').oninput=()=>{drawList();setAddress()};
 id('date-toggle').onclick=()=>{
  const calendar=id('delivery-calendar');calendar.hidden=!calendar.hidden;
  id('date-toggle').setAttribute('aria-expanded',String(!calendar.hidden));
 };
 pick.onchange=()=>{if(days.has(pick.value))chooseDay(pick.value);else{pick.value=day.target_date;feedback('Доступны поставки с 1 по 28 января 2025 года.',true)}};
 for(const view of views)id(view+'-tab').onclick=()=>switchSection(view);
 id('srf-method').addEventListener('change',setAddress);
 id('plan-tab').parentElement.addEventListener('keydown',event=>{
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
  event.preventDefault();
  const step=event.key==='ArrowRight'?1:-1;
  const next=event.key==='Home'?views[0]:event.key==='End'?views.at(-1):views[(views.indexOf(section)+step+views.length)%views.length];
  switchSection(next);id(next+'-tab').focus();
 });
 id('sales-open').onclick=()=>{switchSection('forecast');id('forecast-title').focus()};
 id('sources-open').onclick=()=>id('source').showModal();
 for(const dialog of ['source','product-history']){
  const el=id(dialog);el.setAttribute('aria-label',el.querySelector('h2').textContent);
  el.querySelector('[data-close]').onclick=()=>el.close();el.addEventListener('click',e=>{if(e.target===el){const box=el.getBoundingClientRect();if(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)el.close()}})
 }
 function csvCell(x){const s=String(x??'');return '"'+(/^[=+@\-\t\r]/.test(s)?"'":'')+s.replace(/"/g,'""')+'"'}
 id('export').onclick=()=>{
  const ready=day.rows.filter(valid);const records=[['Артикул','Товар','Расчёт на','Приёмка','Прогноз продаж, шт.','Рекомендация, шт.','К заказу, шт.','Причина изменения']];
  for(const r of ready){const draft=draftOf(r),ok=isQty(draft.qty),reasonRequired=ok&&Number(draft.qty)!==r.recommended_order_qty;
   if(!ok||reasonRequired&&!draft.reason.trim()){
    id('search').value='';filter='active';selected=r.sku_id;expanded=true;drawList();setAddress();
    const field=lines.querySelector(ok?'[data-why="'+r.sku_id+'"]':'[data-qty="'+r.sku_id+'"]');if(field){field.setAttribute('aria-invalid','true');field.focus()}
    feedback(ok?'Укажи причину изменения для товара «'+products.get(r.sku_id).product_name+'».':'Введи целое количество от 0 до 9 999.',true);return;
   }
   if(Number(draft.qty)>0||reasonRequired)records.push([r.sku_id,products.get(r.sku_id).product_name,day.as_of_at,day.receipt_at,format(r.forecast_sales_qty,2),r.recommended_order_qty,Number(draft.qty),reasonRequired?draft.reason.trim():'']);
  }
  if(records.length===1){feedback('В заказе нет положительных количеств.',true);return}
  const file=new Blob(['\uFEFF',records.map(line=>line.map(csvCell).join(';')).join('\r\n')],{type:'text/csv;charset=utf-8'}),url=URL.createObjectURL(file),a=make('a');
  a.href=url;a.download='Surf-Seasons-'+day.target_date+'.csv';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2000);
  feedback('CSV подготовлен · строк: '+(records.length-1)+' · к заказу '+id('order-count').textContent+' шт.');
 };
 const requestedView=pars.get('view');refresh();switchSection(views.includes(requestedView)?requestedView:'plan');
})();
