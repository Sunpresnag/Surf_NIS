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
 const timingDate = new Intl.DateTimeFormat('ru-RU',{timeZone:planning.timezone,day:'numeric',month:'long'});
 const timingTime = new Intl.DateTimeFormat('ru-RU',{timeZone:planning.timezone,hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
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
 let expanded = products.has(pars.get('sku')) && pars.get('open') === '1';
 const drafts=new Map(), lines=id('lines'), pane=id('product-pane'), feed=id('feedback'), pick=id('pick');
 const calendarRail=id('weekdays'), dateButtons=new Map(), prevDay=id('prev'), nextDay=id('next');
 const reducedMotion=matchMedia('(prefers-reduced-motion: reduce)');
 const timingHelp=id('timing-help'), timingNote=id('timing-note');
 let timingPinned=false,timingHovered=false,timingFocused=false,timingDismissed=false,timingHoverTimer;
 pick.min=dateKeys[0];pick.max=dateKeys.at(-1);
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
  if(expanded)state.set('open','1');
  if(section==='results'){
   if(id('external-study').hidden)state.set('method',id('srf-method').value);
   else state.set('study','external');
  }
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
  id('order-coverage').textContent='В заказе '+n+' '+unit(n,'позиция','позиций','позиции')+(qtyOK&&sumModel!==total?' · по расчёту '+sumModel+' шт.':' · в пути '+allowed.reduce((s,r)=>s+(r.known_receipt_d1_qty||0),0)+' шт. на '+dayMonth(shift(day.date,1)));
  const predicted=allowed.filter(r=>r.forecast_sales_qty!=null);
  id('sales-count').textContent=format(predicted.reduce((s,r)=>s+r.forecast_sales_qty,0));
  id('sales-coverage').textContent=dayMonth(day.target_date)+' · по '+predicted.length+' товарам';
  const nr=allowed.filter(risk).length, excluded=day.rows.length-allowed.length;
  id('active-count').textContent=allowed.length;
  id('risk-count').textContent=nr;
  id('out-count').textContent=excluded;
 }
 function drawCal(){
  const current=day.target_date, orderAt=new Date(day.as_of_at), receiptAt=new Date(day.receipt_at);
  const orderDate=timingDate.format(orderAt), orderTime=timingTime.format(orderAt);
  const receiptDate=timingDate.format(receiptAt), receiptTime=timingTime.format(receiptAt);
  id('plan-title').textContent='Поставка '+receiptDate+' в '+receiptTime;
  id('cutoff').textContent='Оформить заказ '+orderDate+' в '+orderTime+' МСК';
  timingNote.textContent='По учебному графику заказ оформляют после закрытия '+orderDate+' в '+orderTime+
   ', когда известны продажи и остатки. Поставка через два календарных дня, '+receiptDate+' в '+receiptTime+' МСК.';
  id('cal-month').textContent=showDate(current,{month:'long',year:'numeric'});pick.value=current;
  const context=id('day-context');
  if(context){
   const events=day.events||[],holiday=day.calendar?.holiday_name||'';
   context.hidden=!holiday&&!events.length;context.open=false;
   id('day-context-title').textContent=dayMonth(current)+' · '+[holiday,events.length?events.length+' '+unit(events.length,'событие','событий','события'):''].filter(Boolean).join(' · ');
   id('day-context-body').textContent=events.length?events.map(e=>e.event_name+' (известно с '+dayMonth(e.announced_date)+')').join('. ')+'. Влияние конкретного события отдельно не измерялось.':'Тип дня взят из календаря учебного набора.';
  }
  prevDay.disabled=current===dateKeys[0];nextDay.disabled=current===dateKeys.at(-1);
  for(const [date,button] of dateButtons){
   const chosen=date===current;
   button.setAttribute('aria-pressed',String(chosen));button.tabIndex=chosen?0:-1;
  }
 }
 function revealCalendarDate(animate=false){
  const button=dateButtons.get(day.target_date);
  if(!button||!calendarRail.clientWidth)return;
  const rail=calendarRail.getBoundingClientRect(), item=button.getBoundingClientRect();
  const inset=calendarRail.clientLeft+2,left=rail.left+inset,right=rail.left+calendarRail.clientWidth+inset-4;
  const delta=item.left<left?item.left-left:item.right>right?item.right-right:0;
  if(delta)calendarRail.scrollTo({left:calendarRail.scrollLeft+delta,behavior:animate&&!reducedMotion.matches?'smooth':'instant'});
 }
 function syncTiming(){
  const visible=!timingDismissed&&(timingPinned||timingHovered||timingFocused);
  timingHelp.setAttribute('aria-expanded',String(visible));timingNote.hidden=!visible;
 }
 function dismissTiming(){
  clearTimeout(timingHoverTimer);timingPinned=false;timingHovered=false;timingDismissed=true;syncTiming();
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
   const calc=make('div',null,'item-calc');
   if(risk(row)){
    const warning=make('p',null,'calc-warning');
    const shortage=row.shortage_before_delivery<0.005?'< 0,01':'≈ '+format(row.shortage_before_delivery,2);
    warning.append(icon('warning'),make('span','До 11:00 возможна нехватка'),make('strong',shortage+' шт.','calc-amount'));
    calc.append(warning);
   }
   const metrics=make('dl',null,'calc-metrics');
   const quantities=[['Остаток к поставке',row.stock_before_receipt],['Потребность после поставки',row.need_after_receipt]];
   if(product.shelf_life_days>1)quantities.push(['Потребность утром '+dayMonth(shift(day.target_date,1)),row.need_next_morning]);
   quantities.push(['Рекомендация',row.recommended_order_qty]);
   for(const [label,quantity] of quantities){
    const metric=make('div');
    metric.append(make('dt',label),make('dd',quantity==null?'—':format(quantity,2)+' шт.'));
    metrics.append(metric);
   }
   calc.append(metrics);panel.append(calc);
  }else{
   panel.append(make('p',planning.statuses[row.status]||'Для этого товара заказ не формируется.','empty'));
  }
  const meta=make('div',null,'details-meta'), historyButton=make('button','Партии и история продаж','textbtn');
  historyButton.type='button';historyButton.addEventListener('click',()=>showHistory(row,product));
  meta.append(historyButton);panel.append(meta);
  return panel;
 }
 function orderCard(row){
  const sku=row.sku_id, product=products.get(sku), item=make('article',null,'item'), header=make('div',null,'item-heading');
  item.dataset.sku=sku;
  const toggle=make('button',null,'sku-button'), title=make('span',null,'sku-title');
  toggle.type='button';toggle.setAttribute('aria-controls','details-'+sku);toggle.setAttribute('aria-label','Расчёт заказа — '+product.product_name);
  toggle.title=risk(row)?'Риск нехватки до поставки в 11:00. Расчёт заказа':'Расчёт заказа';
  toggle.addEventListener('click',()=>{expanded=selected!==sku||!expanded;selected=sku;highlight();setAddress()});
  title.append(make('span',product.product_name));
  if(risk(row)){
   const indicator=make('span',null,'item-risk');
   indicator.setAttribute('role','img');indicator.setAttribute('aria-label','До 11:00 возможна нехватка');
   indicator.title='До 11:00 возможна нехватка';indicator.append(icon('warning'));title.append(indicator);
  }
  const forecast=make('output',format(row.forecast_sales_qty),'item-forecast'), chevron=make('span',null,'item-chevron');
  forecast.setAttribute('aria-label','Прогноз продаж за день, шт.');
  forecast.setAttribute('aria-live','off');
  if(row.forecast_sales_qty==null)forecast.title='Прогноз недоступен';
  const qcell=make('div',null,'qty-cell');
  chevron.append(icon('chevron-down'));toggle.append(chevron);header.append(title,forecast,qcell,toggle);item.append(header);
  if(valid(row)){
   const draft=draftOf(row), q=make('input',null,'qty');
   q.type='text';q.inputMode='numeric';q.maxLength=4;q.autocomplete='off';q.value=draft.qty;q.dataset.qty=sku;q.setAttribute('aria-label','К заказу — '+product.product_name);
   qcell.append(q);
   const ex=make('label',null,'ex-row'), why=make('input',null,'why');
   why.type='text';why.maxLength=240;why.value=draft.reason;why.dataset.why=sku;why.setAttribute('aria-label','Причина изменения — '+product.product_name);
   ex.append(make('span','Причина изменения'),why);item.append(ex);
   const sync=()=>{
    const ok=isQty(q.value), changed=ok&&Number(q.value)!==row.recommended_order_qty;
    ex.hidden=!changed;q.classList.toggle('changed',changed);q.setAttribute('aria-invalid',String(!ok));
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
  });
  id('order-list-title').textContent={active:'Обзор всех товаров',risk:'Товары с риском нехватки',out:'Товары без расчёта'}[filter];
  const rows=filtered();
  if(!rows.some(r=>r.sku_id===selected)){selected=rows[0]?.sku_id||'';expanded=false}
  lines.replaceChildren(...rows.map(orderCard));
  if(!rows.length)lines.append(make('p',filter==='risk'&&!id('search').value?'Модель не ожидает нехватки до приёмки.':'Подходящих товаров нет.','empty'));
  highlight();
 }
 function refresh(){drawCal();updatedSummary();drawList();setAddress()}
 function chooseDay(k,focus=false){
  if(!days.has(k))return;
  if(day.target_date!==k)expanded=false;
  day=days.get(k);feedback();refresh();
  if(focus)dateButtons.get(k).focus({preventScroll:true});
  revealCalendarDate(true);
 }
 function switchSection(s){
  section=s;
  for(const view of views){
   id(sections[view]).hidden=view!==s;
   const tab=id(view+'-tab');tab.setAttribute('aria-selected',String(view===s));tab.tabIndex=view===s?0:-1;
  }
  if(s==='plan')requestAnimationFrame(()=>{if(section==='plan')revealCalendarDate()});
  else dismissTiming();
  setAddress();
 }
 document.querySelectorAll('[data-filter]').forEach(button=>button.onclick=()=>{
  filter=button.dataset.filter;id('search').value='';drawList();setAddress();
 });
 id('search').oninput=()=>{drawList();setAddress()};
 for(const date of dateKeys){
  const d=asDate(date),button=make('button',null,'day'+([0,6].includes(d.getUTCDay())?' weekend':''));
  button.type='button';button.dataset.day=date;
  button.setAttribute('aria-label',dayMonth(date)+', '+showDate(date,{weekday:'long'}));
  button.append(make('span',showDate(date,{weekday:'short'})),make('b',d.getUTCDate()));
  button.addEventListener('click',()=>chooseDay(date));dateButtons.set(date,button);
 }
 calendarRail.replaceChildren(...dateButtons.values());
 calendarRail.addEventListener('keydown',event=>{
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)||event.altKey||event.ctrlKey||event.metaKey)return;
  const current=event.target.closest('button[data-day]');if(!current)return;
  const index=dateKeys.indexOf(current.dataset.day),last=dateKeys.length-1;
  const next=event.key==='Home'?0:event.key==='End'?last:Math.max(0,Math.min(last,index+(event.key==='ArrowRight'?1:-1)));
  event.preventDefault();chooseDay(dateKeys[next],true);
 });
 prevDay.onclick=()=>chooseDay(dateKeys[dateKeys.indexOf(day.target_date)-1]);
 nextDay.onclick=()=>chooseDay(dateKeys[dateKeys.indexOf(day.target_date)+1]);
 pick.onchange=()=>{
  if(days.has(pick.value))chooseDay(pick.value);
  else{
   pick.value=day.target_date;
   feedback('На выбранную дату нет расчёта. Период поставок — с '+dayMonth(dateKeys[0])+' по '+dayMonth(dateKeys.at(-1))+'.',true);
  }
 };
 window.addEventListener('resize',()=>{if(section==='plan')revealCalendarDate()});
 for(const target of [timingHelp,timingNote]){
  target.addEventListener('pointerenter',event=>{
   if(event.pointerType!=='mouse')return;
   clearTimeout(timingHoverTimer);timingHovered=true;timingDismissed=false;syncTiming();
  });
  target.addEventListener('pointerleave',event=>{
   if(event.pointerType!=='mouse')return;
   timingHoverTimer=setTimeout(()=>{timingHovered=false;syncTiming()},120);
  });
 }
 timingHelp.setAttribute('aria-controls','timing-note');
 timingHelp.setAttribute('aria-describedby','timing-note');
 timingHelp.addEventListener('focus',()=>{timingFocused=true;timingDismissed=false;syncTiming()});
 timingHelp.addEventListener('blur',()=>{timingFocused=false;syncTiming()});
 timingHelp.addEventListener('click',()=>{
  if(timingPinned)dismissTiming();
  else{timingPinned=true;timingDismissed=false;syncTiming()}
 });
 document.addEventListener('pointerdown',event=>{
  if(!timingNote.hidden&&!timingHelp.contains(event.target)&&!timingNote.contains(event.target))dismissTiming();
 });
 document.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&!timingNote.hidden){event.preventDefault();dismissTiming()}
 });
 for(const view of views)id(view+'-tab').onclick=()=>switchSection(view);
 function selectStudy(external){
  id('external-study').hidden=!external;
  id('surf-study').hidden=external;
  id('study-surf').setAttribute('aria-pressed',String(!external));
  id('study-external').setAttribute('aria-pressed',String(external));
  setAddress();
 }
 id('study-surf').onclick=()=>selectStudy(false);
 id('study-external').onclick=()=>selectStudy(true);
 selectStudy(pars.get('study')==='external');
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
    id('search').value='';filter='active';expanded=expanded&&selected===r.sku_id;selected=r.sku_id;drawList();setAddress();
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
