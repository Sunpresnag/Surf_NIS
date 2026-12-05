(() => {
  'use strict';
  const ns = 'http://www.w3.org/2000/svg';
  const fmt = (n, digits=2) => {
    if (n == null) return '—';
    if (digits===2 && n>1e-9 && n<0.005) return '< 0,01';
    return new Intl.NumberFormat('ru-RU', {maximumFractionDigits:digits}).format(Math.abs(n)<1e-9?0:n);
  };
  const pretty = (date, month='short') => new Date(date+'T12:00:00Z').toLocaleDateString('ru-RU', {day:'numeric', month, timeZone:'UTC'}).replace(/\.$/,'');
  const numericDate = date => date.slice(8,10)+'.'+date.slice(5,7);
  const shift = (date, offset) => {
    const d = new Date(date+'T12:00:00Z'); d.setUTCDate(d.getUTCDate()+offset);
    return d.toISOString().slice(0,10);
  };
  const make = (tag, cls, text) => {
    const el = document.createElement(tag); if (cls) el.className=cls; if (text!=null) el.textContent=text; return el;
  };
  const svgEl = (tag, attrs, text) => {
    const el = document.createElementNS(ns,tag); Object.entries(attrs).forEach(([k,v])=>el.setAttribute(k,v)); if (text != null) el.textContent=text; return el;
  };
  const opts = {range:7, metric:'sold_qty'};
  function selection(group, label, options, current, onChoose) {
    const box = make('div','pd-segment'); box.setAttribute('role','group');box.setAttribute('aria-label',label);
    options.forEach(([value,text])=>{
      const b=make('button','',text);b.type='button'; b.dataset.pdControl=group+'-'+value;
      b.setAttribute('aria-pressed',String(value===current)); b.addEventListener('click',()=>onChoose(value,b.dataset.pdControl)); box.append(b);
    });return box;
  }
  function chart(points, showSales, cutoff) {
    const w=384,h=148,m={l:24,r:15,t:22,b:28}, bottom=h-m.b;
    const values=points.flatMap(d=>[d.fact,d.past,d.future]).filter(n=>Number.isFinite(n));
    const max=Math.max(2,...values); const step=Math.max(1,Math.ceil(max/3));
    const ceiling=step*Math.ceil(max/step);
    const x=i=>m.l+(w-m.r-m.l)*i/(points.length-1);
    const y=n=>bottom-(bottom-m.t)*n/ceiling;
    const iD=points.findIndex(p=>p.date===cutoff), boundary=(x(iD)+x(iD+1))/2;
    const svg=svgEl('svg',{viewBox:'0 0 '+w+' '+h,role:'img','aria-label':showSales?'Продажи по дням, архивный прогноз и расчёт на три следующих дня':'Зарегистрированные списания по дням. После даты расчёта данных нет.'});
    svg.append(svgEl('rect',{x:boundary,y:m.t-4,width:w-m.r-boundary+4,height:bottom-m.t+4,fill:'#f2f2f9',rx:3}));
    for(let n=0;n<=ceiling;n+=step){
      svg.append(svgEl('line',{x1:m.l,x2:w-m.r,y1:y(n),y2:y(n),stroke:'#dfe0e3','stroke-width':0.7}),
        svgEl('text',{x:m.l-6,y:y(n)+3,'text-anchor':'end',class:'pd-axis'},n));
    }
    svg.append(svgEl('line',{x1:boundary,x2:boundary,y1:m.t-4,y2:bottom,stroke:'#77798f','stroke-dasharray':'2 3'}),
      svgEl('text',{x:m.l,y:11,class:'pd-axis'},'шт.'),
      svgEl('text',{x:boundary+5,y:11,class:'pd-axis'},'После расчёта'));
    const drawSegments=(key,color,width,dash)=>{
      let path='';let connect=false;
      points.forEach((v,i)=>{if(v[key]==null){connect=false;return} path+=(connect?' L':' M')+x(i)+' '+y(v[key]);connect=true;});
      if(path)svg.append(svgEl('path',{d:path,stroke:color,fill:'none','stroke-width':width,'stroke-linecap':'round','stroke-linejoin':'round',...(dash?{'stroke-dasharray':dash}:{})}));
    };
    if(showSales)drawSegments('past','#77798d',1.45,'3 4');
    if(showSales)drawSegments('fact','#282b60',2.4);
    points.forEach((p,i)=>{
      if(p.fact!=null) {
        if(showSales)svg.append(svgEl('circle',{cx:x(i),cy:y(p.fact),r:2.5,fill:'#282b60'}));
        else {
          const bw=Math.min(13,(x(1)-x(0))*0.55),height=bottom-y(p.fact);
          svg.append(svgEl('rect',{x:x(i)-bw/2,y:y(p.fact)-(height===0?1:0),width:bw,height:Math.max(height,1),rx:1.6,fill:'#9b5337'}));
        }
      }
      if(p.future!=null) {
        const yy=y(p.future),xx=x(i),target=p.kind==='Прогноз';
        svg.append(svgEl('line',{x1:xx,x2:xx,y1:yy,y2:bottom,stroke:target?'#b8b5e0':'#b8bac5','stroke-dasharray':'2 3'}));
        if(target)svg.append(svgEl('path',{d:'M'+xx+' '+(yy-5)+' l5 5 -5 5 -5 -5 Z',fill:'#58439a',stroke:'#fff','stroke-width':1}));
        else svg.append(svgEl('circle',{cx:xx,cy:yy,r:3.3,fill:'white',stroke:'#64677d','stroke-width':1.65}));
      }
    });
    [0,iD,points.length-1].forEach(i=>svg.append(svgEl('text',{x:x(i),y:h-8,'text-anchor':i===0?'start':i===points.length-1?'end':'middle',class:'pd-axis'},numericDate(points[i].date))));
    return svg;
  }
  function legend(items) {
    const l=make('div','pd-legend');
    items.forEach(([cls,txt])=>{const s=make('span','');s.append(make('i',cls),document.createTextNode(txt));l.append(s);});return l;
  }
  function table(points,sales) {
    const det=make('details','pd-details pd-tabdetails');det.append(make('summary','','Значения по датам'));
    const paired=points.filter(p=>!p.isFuture&&p.fact!=null&&p.past!=null);
    if(sales&&paired.length>=4){
      const mae=paired.reduce((sum,p)=>sum+Math.abs(p.fact-p.past),0)/paired.length;
      det.append(make('p','pd-caption','Средняя абсолютная ошибка прежних прогнозов — '+fmt(mae,2)+' шт. на товар в день. Сравнено закрытых дней: '+paired.length+'.'));
    }
    const t=make('table','pd-tbl'), head=make('thead'), tr=make('tr');
    (sales?['Дата','Факт, шт.','Прогноз / ориентир, шт.']:['Дата','Списано, шт.']).forEach(k=>{const th=make('th','',k);th.scope='col';tr.append(th)});head.append(tr);t.append(head);
    const body=make('tbody');points.forEach(p=>{
      if(!sales&&p.isFuture)return;
      const row=make('tr'),d=make('th','',pretty(p.date));d.scope='row';row.append(d,make('td','',fmt(p.fact)));
      if(sales){const val=p.isFuture?p.future:p.past,cell=make('td','',fmt(val));if(val!=null)cell.append(make('small','',p.isFuture?p.kind:'Выпуск '+pretty(p.issue.slice(0,10))));row.append(cell);}
      body.append(row);
    });t.append(body);det.append(t);return det;
  }
  function plan(day,row,product) {
    const area=make('div','pd-plan');
    if(row.recommended_order_qty==null){
      area.append(make('h3','','Заказ не рассчитан'),make('p','pd-muted',row.status==='not_admitted'?'На выбранную дату товар ещё не допущен к заказу.':row.explanation||'Для выбранной позиции нет расчёта.'));return area;
    }
    const header=make('div','pd-planhead');header.append(make('h3','','Почему такой заказ'),make('b','pd-order',fmt(row.recommended_order_qty,0)+' шт.'));area.append(header);
    const d3=shift(day.date,3),aft=row.need_after_receipt,morn=row.need_next_morning;
    if(aft!=null&&morn!=null){
      const sum=aft+morn;
      const p=make('p','pd-calc');p.append(make('strong','',fmt(aft)+' шт.'),document.createTextNode(' после приёмки '+pretty(day.target_date)));
      if(product.shelf_life_days>1)p.append(document.createTextNode(' и '),make('strong','',fmt(morn)+' шт.'),document.createTextNode(' утром '+pretty(d3)));
      p.append(document.createTextNode('. Пригодный запас уже учтён.'));area.append(p);
      const eq=make('div','pd-eq');
      const approx=Math.abs(aft-Number(aft.toFixed(2)))>1e-8||Math.abs(morn-Number(morn.toFixed(2)))>1e-8;
      eq.textContent=(sum>0?(approx?'Потребность ≈ ':'Потребность ')+fmt(sum)+' шт.':'Дополнительная потребность 0 шт.')+' → к заказу '+fmt(row.recommended_order_qty,0)+' шт.';area.append(eq);
    }
    const stock=make('div','pd-stocks');
    [[row.closing_stock_qty,'На закрытии '+pretty(day.date)],[row.known_receipt_d1_qty,'В пути на '+pretty(shift(day.date,1))],[row.stock_before_receipt,'Останется к 11:00 '+pretty(day.target_date)]].forEach(([n,label])=>{
      const box=make('div','');box.append(make('small','',label),make('strong','',fmt(n)+' шт.')); stock.append(box);
    });area.append(stock);
    if(row.shortage_before_delivery>1e-9)area.append(make('p','pd-risk','Утром '+pretty(day.target_date)+' может не хватить ≈ '+fmt(row.shortage_before_delivery)+' шт. Новая поставка поступит в 11:00 и эту потребность уже не покроет.'));
    const detail=make('details','pd-details');
    detail.append(make('summary','','Партии, срок годности и поставки'));
    detail.append(make('p','pd-muted','Срок годности — '+product.shelf_life_days+' дн. Правило FIFO сначала расходует партии, которые поступили раньше. В конце дня остаток партии с истекающим сроком списывается. К 11:00 '+pretty(day.target_date)+' в расчёте остаются только пригодные единицы.'));
    const lots=row.stock_lots, receipts=row.incoming;
    if(Array.isArray(lots)) {
      const positive=lots.filter(l=>l.usable_qty>0);
      detail.append(make('p','pd-muted',positive.length?'На закрытии '+pretty(day.date)+': '+positive.map(l=>fmt(l.usable_qty)+' шт. годны по '+pretty(l.expires_at.slice(0,10))).join(', ')+'.':'На закрытии пригодных партий нет.'));
    }
    if(Array.isArray(receipts)) {
      detail.append(make('p','pd-muted',receipts.length?'В пути к моменту расчёта: '+receipts.map(r=>fmt(r.ordered_qty)+' шт. на '+pretty(r.scheduled_receipt_at.slice(0,10))+', '+r.scheduled_receipt_at.slice(11,16)+' МСК').join(' · ')+'.':'К моменту расчёта открытых поставок нет.'));
    }
    area.append(detail);
    return area;
  }
  window.renderProduct=(container,{day,row,product,history,previousForecasts})=>{
    const pointData=new Map(history.map(r=>[r.date,r])), past=new Map(previousForecasts.map(r=>[r.date,r]));
    const cut=day.date;
    const redraw=(focusKey)=>{
      const sales=opts.metric==='sold_qty',points=[];
      for(let d=-opts.range+1;d<=3;d++){
        const date=shift(cut,d),hist=pointData.get(date),arch=past.get(date),after=d>0;
        points.push({date,isFuture:after,fact:after?null:hist?.[opts.metric]??null,past:sales&&!after?arch?.forecast??null:null,issue:arch?.as_of,
          future:sales&&after?(row.projected_sales?.[date]??null):null,kind:d===2?'Прогноз':'Недельный ориентир'});
      }
      const root=make('article','pd');root.append(make('div','pd-meta',product.sku_id+' · '+product.category),make('h2','pd-name',product.product_name));
      const ctl=make('div','pd-controls');ctl.append(selection('metric','Показатель',[['sold_qty','Продажи'],['wasted_qty','Списания']],opts.metric,(v,b)=>{opts.metric=v;redraw(b);}),
        selection('range','Длина истории',[[7,'7 дн.'],[14,'14 дн.']],opts.range,(v,b)=>{opts.range=v;redraw(b);}));root.append(ctl);
      const fig=make('figure','pd-figure');fig.append(chart(points,sales,cut),legend(sales?[['pd-key-fact','Продано'],['pd-key-arch','Прежний прогноз'],['pd-key-target','Прогноз D+2'],['pd-key-orient','Ориентир']]:[['pd-key-waste','Списано']]));
      root.append(fig);
      if(sales&&points.some(p=>p.future!=null)){
        const tri=make('div','pd-projections');points.filter(p=>p.isFuture).forEach(p=>{const b=make('div',p.kind==='Прогноз'?'pd-focus':'');b.append(make('small','',pretty(p.date)),make('strong','',fmt(p.future)),make('span','',p.kind==='Прогноз'?'Прогноз, шт.':'Ориентир, шт.'));tri.append(b);});root.append(tri);
        const foot=make('p','pd-caption','На '+pretty(day.target_date)+' модель «Бустинг с событиями» прогнозирует продажи за весь день. Ориентиры на соседние дни взяты из продаж неделей ранее.');root.append(foot);
      }else root.append(make('p','pd-caption',sales?'Для этой позиции нет прогноза на выбранную поставку.':'Списания показаны по закрытым дням по '+pretty(cut)+' включительно.'));
      root.append(table(points,sales),plan(day,row,product));container.replaceChildren(root);
      if(focusKey)root.querySelector('[data-pd-control="'+focusKey+'"]')?.focus({preventScroll:true});
    };redraw();
  };
})();
