(() => {
 'use strict';
 const id = key => document.getElementById(key);
 const planning = JSON.parse(id('planning-json').textContent);
 const past = JSON.parse(id('past-json').textContent);
 const products = new Map(planning.products.map(p => [p.sku_id,p]));
 const days = new Map(planning.days.map(d => [d.target_date,d]));
 const dateKeys = [...days.keys()].sort();
 const valid = row => row.recommended_order_qty !== null;
 const risk = row => valid(row) && row.shortage_before_delivery > 1e-9;
 const format = (v, digits=1) => v == null ? '—' : new Intl.NumberFormat('ru-RU',{maximumFractionDigits:digits}).format(v);
 const unit=(n,one,many,few)=>n%10===1 && n%100!==11?one: n%10>=2 && n%10<=4 && !(n%100>=12&&n%100<=14)?few:many;
 const asDate = iso => new Date(iso+'T12:00:00Z');
 const showDate=(iso,options)=>asDate(iso).toLocaleDateString('ru-RU',{...options,timeZone:'UTC'}).replace(/ г\.$/,'');
 const dayMonth = iso=>showDate(iso,{day:'numeric',month:'long'});
 const shift=(iso,count)=>{const d=asDate(iso);d.setUTCDate(d.getUTCDate()+count);return d.toISOString().slice(0,10)};
 const make=(tag,txt,cls)=>{const node=document.createElement(tag);if(txt!=null)node.textContent=txt;if(cls)node.className=cls;return node};
 const pars=new URLSearchParams(location.hash.slice(1));
 let day=days.get(pars.get('date'))||planning.days[0], selected=products.has(pars.get('sku'))?pars.get('sku'):'SURF_004', filter=['active','risk','out'].includes(pars.get('filter'))?pars.get('filter'):'active', section='plan';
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
 function setAddress(){const state=new URLSearchParams({date:day.target_date,sku:selected,view:section,filter});try{history.replaceState(null,'','#'+state.toString())}catch{}}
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
  const nr=allowed.filter(risk).length;id('risk-count').textContent=nr;id('risk-unit').textContent=unit(nr,'товар','товаров','товара');
 }
 function drawCal(){
  const current=day.target_date,d=asDate(current),monday=shift(current,-((d.getUTCDay()+6)%7));
  id('cutoff').textContent='Расчёт на '+dayMonth(day.date)+', 23:00 · поставка '+dayMonth(current)+', 11:00';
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
   .sort((a,b)=>filter==='risk'?b.shortage_before_delivery-a.shortage_before_delivery: (b.recommended_order_qty??0)-(a.recommended_order_qty??0)||products.get(a.sku_id).product_name.localeCompare(products.get(b.sku_id).product_name,'ru'));
 }
 function showDetail(){
  const row=day.rows.find(r=>r.sku_id===selected);if(!row){pane.replaceChildren(make('p','Выбери товар из списка.'));return}
  const hist=planning.history.filter(r=>r.sku_id===selected&&r.date<=day.date);
  const prev=past.filter(r=>r.sku_id===selected&&r.date<=day.date);
  window.renderProduct(pane,{day,row,product:products.get(selected),history:hist,previousForecasts:prev});
 }
 function chooseSKU(sku,scroll){selected=sku;highlight();showDetail();setAddress();if(scroll&&matchMedia('(max-width:730px)').matches){pane.scrollIntoView({block:'start'});pane.focus({preventScroll:true})}}
 function highlight(){for(const tr of lines.querySelectorAll('tr.item')){const on=tr.dataset.sku===selected;tr.classList.toggle('active',on);tr.querySelector('.sku-button').setAttribute('aria-pressed',String(on))}}
 function drawList(){
  const counts={active:day.rows.filter(valid).length,risk:day.rows.filter(risk).length,out:day.rows.filter(r=>!valid(r)).length};
  document.querySelectorAll('[data-filter]').forEach(b=>{b.setAttribute('aria-pressed',String(b.dataset.filter===filter));b.querySelector('.count').textContent=counts[b.dataset.filter]});
  const rows=filtered();if(!rows.some(r=>r.sku_id===selected))selected=rows[0]?.sku_id||'';
  lines.replaceChildren();
  if(!rows.length){const tr=make('tr'),td=make('td',filter==='risk'&&!id('search').value?'На эту дату модель не ожидает нехватки до приёмки.':'Подходящих товаров нет.','empty');td.colSpan=4;tr.append(td);lines.append(tr)}
  for(const row of rows){
   const sku=row.sku_id,p=products.get(sku),tr=make('tr',null,'item'),name=make('td'),b=make('button',p.product_name,'sku-button');
   tr.dataset.sku=sku;b.type='button';b.addEventListener('click',()=>chooseSKU(sku,true));name.append(b);
   if(filter==='risk')name.append(make('small','Ожидаемая нехватка ≈ '+format(row.shortage_before_delivery,2)+' шт.','tagrisk'));
   if(!valid(row))name.append(make('small',planning.statuses[row.status]||'Нет расчёта','reason-origin'));
   tr.append(name,make('td',format(row.closing_stock_qty)),make('td',format(row.forecast_sales_qty)));const qcell=make('td');tr.append(qcell);lines.append(tr);
   if(!valid(row)){qcell.textContent='—';continue}
   const draft=draftOf(row),q=make('input',null,'qty');q.type='text';q.inputMode='numeric';q.maxLength=4;q.autocomplete='off';q.value=draft.qty;q.dataset.qty=sku;q.setAttribute('aria-label','К заказу — '+p.product_name);qcell.append(q);
   const ex=make('tr',null,'ex-row'),td=make('td'),lab=make('label'),why=make('input',null,'why');why.type='text';why.maxLength=240;why.value=draft.reason;why.placeholder='Причина изменения';why.dataset.why=sku;why.setAttribute('aria-label','Причина изменения — '+p.product_name);td.colSpan=4;lab.append(make('span','Расчёт: '+row.recommended_order_qty+' шт.'),why);td.append(lab);ex.append(td);lines.append(ex);
   const sync=()=>{const ok=isQty(q.value);const isChanged=ok&&Number(q.value)!==row.recommended_order_qty;ex.hidden=!isChanged;q.classList.toggle('changed',isChanged);q.setAttribute('aria-invalid',String(!ok))};sync();
   q.addEventListener('focus',()=>{if(selected!==sku)chooseSKU(sku,false)});
   q.addEventListener('input',()=>{draft.qty=q.value;persist(row);sync();feedback();updatedSummary()});
   why.addEventListener('input',()=>{draft.reason=why.value;persist(row);why.removeAttribute('aria-invalid');feedback()});
  }
  highlight();id('list-hint').textContent=filter==='out'?'Для этих товаров заказ не формируется.':filter==='risk'?'Модель ожидает нехватку до 11:00. Новая поставка поступит позже.':'Количество в штуках. Нажми на товар, чтобы посмотреть расчёт.';
 }
 function refresh(){drawCal();updatedSummary();drawList();showDetail();setAddress()}
 function chooseDay(k){if(!days.has(k))return;day=days.get(k);feedback();refresh()}
 function switchSection(s){
  section=s;id('plan').hidden=s!=='plan';id('results').hidden=s!=='results';id('plan-tab').setAttribute('aria-selected',String(s==='plan'));id('results-tab').setAttribute('aria-selected',String(s==='results'));setAddress();
 }
 document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{filter=b.dataset.filter;drawList();showDetail();setAddress()});
 id('search').oninput=()=>{drawList();showDetail();setAddress()};
 id('risk-shortcut').onclick=()=>{filter='risk';id('search').value='';drawList();showDetail();setAddress();id('order-list').scrollIntoView({block:'nearest'})};
 pick.onchange=()=>{if(days.has(pick.value))chooseDay(pick.value);else{pick.value=day.target_date;feedback('Доступны поставки с 1 по 28 января 2025 года.',true)}};
 id('plan-tab').onclick=()=>switchSection('plan');id('results-tab').onclick=()=>switchSection('results');
 id('back-table').onclick=()=>{id('order-list').scrollIntoView();lines.querySelector('.active .sku-button')?.focus({preventScroll:true})};
 for(const [button,dialog] of [['sales-open','own-sales'],['sources-open','source']]){
  const el=id(dialog);el.setAttribute('aria-label',el.querySelector('h2').textContent);id(button).onclick=()=>el.showModal();
  el.querySelector('[data-close]').onclick=()=>el.close();el.addEventListener('click',e=>{if(e.target===el){const box=el.getBoundingClientRect();if(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)el.close()}})
 }
 function csvCell(x){const s=String(x??'');return '"'+(/^[=+@\-\t\r]/.test(s)?"'":'')+s.replace(/"/g,'""')+'"'}
 id('export').onclick=()=>{
  const ready=day.rows.filter(valid);const records=[['Артикул','Товар','Расчёт на','Приёмка','Прогноз продаж, шт.','Рекомендация, шт.','К заказу, шт.','Причина изменения']];
  for(const r of ready){const draft=draftOf(r),ok=isQty(draft.qty),reasonRequired=ok&&Number(draft.qty)!==r.recommended_order_qty;
   if(!ok||reasonRequired&&!draft.reason.trim()){
    id('search').value='';filter='active';selected=r.sku_id;drawList();showDetail();setAddress();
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
 const requestedView=pars.get('view');refresh();switchSection(requestedView==='results'?'results':'plan');
})();
