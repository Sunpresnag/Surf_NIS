"""Reproduce the synthetic Surf Coffee Seasons dataset. Python 3.12 + numpy 2.3.5.

Run: python generate_surf.py --config calibration_config.json --out regenerated
No network access or original confidential workbook is required to reproduce CSVs.
All parameters and source-derived summaries are frozen in calibration_config.json.
"""
from pathlib import Path
from datetime import date,timedelta
from collections import deque,defaultdict
import argparse,csv,json,hashlib,math
import numpy as np

def write_csv(path,headers,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(headers);w.writerows(rows)

def calendar(d):
    holidays={(1,i):'Новогодние каникулы' for i in range(1,9)}
    holidays.update({(1,7):'Рождество',(2,23):'День защитника Отечества',(3,8):'Международный женский день',(5,1):'Праздник Весны и Труда',(5,9):'День Победы',(6,12):'День России',(11,4):'День народного единства'})
    transfers={2024:{'04-29','04-30','05-10','12-30','12-31'},2025:{'05-02','05-08','06-13','11-03','12-31'}}
    work_sats={2024:{'04-27','11-02','12-28'},2025:{'11-01'}}
    md=d.strftime('%m-%d'); holiday=holidays.get((d.month,d.day),'')
    sat_work=md in work_sats.get(d.year,set())
    off=(d.weekday()>=5 or bool(holiday) or md in transfers.get(d.year,set())) and not sat_work
    label=holiday or ('Перенесённый выходной' if md in transfers.get(d.year,set()) else '')
    # Scenario effects; statutory date flags are real, these cafe demand effects are assumptions.
    factor=1.
    if d.month==1 and d.day==1:factor=.55
    elif d.month==1 and d.day<=8:factor=.80
    elif (d.month,d.day)==(3,8):factor=1.12
    elif (d.month,d.day)==(2,23):factor=1.05
    elif d.month==5 and (holiday or md in transfers[d.year]):factor=.90
    elif (d.month,d.day)==(6,12):factor=.95
    elif (d.month,d.day)==(11,4):factor=.95
    elif d.month==12 and d.day==31:factor=.70
    elif d.month==12 and 20<=d.day<=30:factor=1.10
    return dict(is_holiday=int(bool(holiday)),is_day_off=int(off),is_working_saturday=int(sat_work),holiday_name=label,holiday_factor=factor)

def poisson_quantile(mu,u):
    """Coupled Poisson draws; fixed uniforms make calibration monotone in mu."""
    p=np.exp(-mu);c=p.copy();result=np.zeros(len(mu),dtype=np.int64);active=u>c;k=0
    while np.any(active):
        k+=1
        if k>2048:raise RuntimeError('Poisson tail failed to converge')
        p=p*mu/k;c+=p;result[active]=k;active=u>c
    return result

def flow(q,demand,life):
    n=len(q);s=np.zeros(n,dtype=np.int64);w=s.copy();close=s.copy();old=s.copy();new=s.copy();opening=0
    for t in range(n):
        old[t]=min(opening,int(demand[t]));new[t]=min(int(q[t]),max(0,int(demand[t])-opening))
        s[t]=old[t]+new[t]
        if life==2:w[t]=opening-old[t];close[t]=int(q[t])-new[t]
        else:w[t]=int(q[t])-new[t];close[t]=0
        opening=int(close[t])
    return s,w,close,old,new

def adaptive_flow(target,demand,life,plan_pattern,round_u):
    """Morning inventory decision: calendar plan minus observed opening stock.
    The current day's demand is used only AFTER the order has been determined.
    """
    n=len(demand);q=np.zeros(n,dtype=np.int64);s=q.copy();w=q.copy();close=q.copy();old=q.copy();new=q.copy();opening=0
    for t in range(n):
        desired=max(0,int(math.floor(target*plan_pattern[t]+round_u[t])))
        q[t]=max(0,desired-opening)
        old[t]=min(opening,int(demand[t]));new[t]=min(int(q[t]),max(0,int(demand[t])-opening));s[t]=old[t]+new[t]
        if life==2:w[t]=opening-old[t];close[t]=int(q[t])-new[t]
        else:w[t]=int(q[t])-new[t];close[t]=0
        opening=int(close[t])
    return q,s,w,close,old,new

def generate(cfg,out):
    out.mkdir(parents=True,exist_ok=True)
    start=date.fromisoformat(cfg['start']);end=date.fromisoformat(cfg['end']);dates=[start+timedelta(days=i) for i in range((end-start).days+1)]
    n=len(dates);cal=[calendar(d) for d in dates];rng=np.random.default_rng(cfg['seed'])
    rho=cfg['common_ar1'];sd=cfg['common_log_sd'];z=np.zeros(n)
    z[0]=rng.normal(0,sd)
    for t in range(1,n):z[t]=rho*z[t-1]+rng.normal(0,sd*math.sqrt(1-rho*rho))
    common=np.clip(np.exp(z-sd*sd/2),.55,1.8)
    main=[];features=[];truth=[];batches=[];calibration=[];calibrated=[]
    ref_known=np.array([cfg['weekday_factors'][d.weekday()]*cfg['month_factors'][d.month-1]*c['holiday_factor']*(1+cfg['annual_growth_2025']*(d.year==2025)) for d,c in zip(dates,cal)])
    all_flow={}
    for index,p in enumerate(cfg['products']):
        # Stable original SKU stream: removing aliases must not reseed other goods.
        rr=np.random.default_rng(np.random.SeedSequence([cfg['seed'],p.get('rng_stream',index+1)]))
        known=ref_known.copy()
        # Extra category-specific seasonality is explicit, modest and mean-normalized.
        catseason=np.array([1+(.06 if p['category']=='Салаты и боулы' else -.035 if p['category'] in ['Омлеты','Каши'] else .015)*math.cos(2*math.pi*(d.timetuple().tm_yday-195)/365.25) for d in dates])
        known*=catseason
        samples=np.array(p['order_samples'],dtype=float)
        round_u=rr.random(n)
        cv=float(np.std(samples)/max(np.mean(samples),.01))
        plan_sd=float(np.clip(cv*.25,.04,.16))
        plan_pattern=known*np.exp(rr.normal(-plan_sd**2/2,plan_sd,n))
        target=int(round(p['reference_daily_orders']*known.sum()))
        alpha=float(np.clip(.7*cfg['demand_alpha']+.3*cv*cv,.08,.45))
        individual=rr.gamma(1/alpha,alpha,n);u=np.clip(rr.random(n),1e-12,1-1e-12)
        pattern=known*common*individual
        life=p['shelf_life_days'];want=p['target_waste_rate']
        def trial(lam):
            d=poisson_quantile(lam*pattern,u)
            tl=0.;th=max(6,p['reference_daily_orders']*12)
            for _ in range(22):
                tm=(tl+th)/2;fl=adaptive_flow(tm,d,life,plan_pattern,round_u)
                if fl[0].sum()<target:tl=tm
                else:th=tm
            stock_target=min([tl,th],key=lambda x:abs(int(adaptive_flow(x,d,life,plan_pattern,round_u)[0].sum())-target))
            fl=adaptive_flow(stock_target,d,life,plan_pattern,round_u)
            return d,fl,float(fl[2].sum()/fl[0].sum()),stock_target
        lo=.001;hi=max(5,p['reference_daily_orders']*6)
        for _ in range(22):
            mid=(lo+hi)/2
            if trial(mid)[2]>want:lo=mid
            else:hi=mid
        lam=min([lo,hi],key=lambda x:abs(trial(x)[2]-want))
        demand,(q,sold,waste,closing,oldsold,newsold),rate,stock_target=trial(lam)
        opening=np.r_[0,closing[:-1]];lost=np.maximum(0,demand-sold)
        all_flow[p['sku_id']]=(q,demand,sold,waste,closing,oldsold,newsold)
        for t,(day,c) in enumerate(zip(dates,cal)):
            ds=str(day)
            main.append([ds,p['sku_id'],p['product_name'],p['category'],int(q[t]),int(sold[t]),int(waste[t]),int(closing[t])])
            features.append([ds,p['sku_id'],day.weekday(),day.month,c['is_holiday'],c['is_day_off'],c['is_working_saturday'],c['holiday_name'],int(opening[t]),int(sold[t-1]) if t>=1 else None,int(sold[t-7]) if t>=7 else None,int(demand[t]),int(lost[t])])
            truth.append([ds,p['sku_id'],int(opening[t]),int(oldsold[t]),int(newsold[t]),int(waste[t]),int(demand[t]),int(lost[t]),round(float(known[t]),8),round(float(common[t]),8)])
            if q[t]>0:
                sold1=int(oldsold[t+1]) if life==2 and t+1<n else 0
                expired=int(waste[t+1]) if life==2 and t+1<n else int(waste[t]) if life==1 else 0
                final=int(closing[t]) if life==2 and t==n-1 else 0
                batches.append([f'{p["sku_id"]}_{day:%Y%m%d}',p['sku_id'],ds,str(day+timedelta(days=life-1)),int(q[t]),int(newsold[t]),sold1,expired,final])
        synpositive=q[q>0]
        calibration.append([p['sku_id'],p['product_name'],p['source_order_total'],p['source_waste_total'],p['source_order_days'],p['source_waste_days'],p['source_order_event_mean'],p['reference_daily_orders'],float(q.mean()),float(synpositive.mean()),want,rate,float(sold.mean()),lam,p['order_calibration_basis'],p['waste_calibration_basis']])
        calibrated.append(dict(sku_id=p['sku_id'],demand_lambda=lam,inventory_target=stock_target,demand_alpha=alpha,ordered=int(q.sum()),sold=int(sold.sum()),wasted=int(waste.sum()),closing=int(closing[-1]),potential_demand=int(demand.sum()),lost_sales=int(lost.sum()),waste_rate=rate,mean_daily_orders=float(q.mean()),reference_daily_orders=p['reference_daily_orders'],calendar_adjusted_reference_orders=p['reference_daily_orders']*float(known.mean()),target_waste_rate=want))
    main.sort(key=lambda r:(r[0],r[1]));features.sort(key=lambda r:(r[0],r[1]));truth.sort(key=lambda r:(r[0],r[1]));batches.sort(key=lambda r:(r[2],r[1]))
    headers=['date','sku_id','product_name','category','ordered_qty','sold_qty','wasted_qty','closing_stock_qty']
    feature_headers=['date','sku_id','day_of_week','month','is_ru_holiday','is_ru_day_off','is_working_saturday','holiday_name','opening_stock_qty','sold_lag_1','sold_lag_7','ORACLE_potential_demand_qty','ORACLE_lost_sales_qty']
    batch_headers=['batch_id','sku_id','received_date','expires_end_of_date','received_qty','sold_day_0','sold_day_1','wasted_qty','stock_at_2025_12_31']
    write_csv(out/'surf_seasons_synthetic_2024_2025.csv',headers,main)
    write_csv(out/'ml_features.csv',feature_headers,features)
    write_csv(out/'batch_ledger.csv',batch_headers,batches)
    write_csv(out/'simulation_audit_detail.csv',['date','sku_id','opening','sold_from_old_batch','sold_from_today_batch','wasted_expiring','potential_demand','unmet_demand','known_factor','hidden_traffic_factor'],truth)
    report=validate(main,features,batches,cfg,dates,all_flow)
    report['calibration_max_abs_waste_rate_error']=max(abs(c['waste_rate']-c['target_waste_rate']) for c in calibrated)
    report['calibration_max_abs_receipts_mean_error']=max(abs(c['mean_daily_orders']-c['calendar_adjusted_reference_orders']) for c in calibrated)
    report['potential_demand']=sum(c['potential_demand'] for c in calibrated)
    report['unmet_demand']=sum(c['lost_sales'] for c in calibrated)
    report['unmet_demand_rate']=report['unmet_demand']/report['potential_demand']
    report['numpy_version']=np.__version__
    report['csv_sha256']=hashlib.sha256((out/'surf_seasons_synthetic_2024_2025.csv').read_bytes()).hexdigest()
    (out/'validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    (out/'calibrated_parameters.json').write_text(json.dumps(calibrated,ensure_ascii=False,indent=2))
    payload=dict(headers=headers,rows=main,feature_headers=feature_headers,features=features,batch_headers=batch_headers,batches=batches,
        calibration_headers=['sku_id','Товар','Реальные заказы, шт','Реальные списания, шт','Дат заказа','Дат списания','Заказ на дату со строкой','Ориентир заказа/день','Синт. заказ/день','Синт. положит. заказ','Целевая доля списаний','Синт. доля списаний','Синт. продажи/день','Параметр спроса','Основание объёма','Основание списаний'],
        calibration=calibration,cfg=cfg,validation=report)
    (out/'workbook_data.json').write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False))
    print(json.dumps({k:v for k,v in report.items() if k not in ['tests']},ensure_ascii=False,indent=2))
    return report

def validate(rows,features,batches,cfg,dates,all_flow):
    """Independent replay with queues, per-batch conservation and cohort expiry checks."""
    checks={};keys={(r[0],r[1]) for r in rows};N=len(dates)*len(cfg['products'])
    checks['unique_keys']=len(keys)==len(rows)==N
    checks['complete_calendar']=keys=={(str(d),p['sku_id']) for d in dates for p in cfg['products']}
    checks['integer_nonnegative']=all(isinstance(x,int) and x>=0 for r in rows for x in r[4:])
    checks['all_categories_present']=all(any(r[3]==cat for r in rows) for cat in ['Sando','Плоские сэндвичи','Сэндвич-роллы','Салаты и боулы','Омлеты'])
    queue_issues=0;fifo_issues=0;balance_issues=0;expiry_issues=0;lag_issues=0
    for p in cfg['products']:
        q,demand,sold,waste,closing,oldsold,newsold=all_flow[p['sku_id']];queue=deque();previous=0
        for t,day in enumerate(dates):
            if q[t]:queue.append([t,int(q[t])])
            need=int(demand[t]);rsold=0;old_actual=0;new_actual=0
            for a in queue:
                take=min(a[1],need);a[1]-=take;need-=take;rsold+=take
                if a[0]<t:old_actual+=take
                else:new_actual+=take
            rwaste=0
            while queue and queue[0][0]+p['shelf_life_days']-1<=t:
                rwaste+=queue.popleft()[1]
            remaining=sum(a[1] for a in queue)
            queue_issues+=int((rsold,rwaste,remaining)!=(int(sold[t]),int(waste[t]),int(closing[t])))
            fifo_issues+=int((old_actual,new_actual)!=(int(oldsold[t]),int(newsold[t])))
            balance_issues+=int(previous+int(q[t])-int(sold[t])-int(waste[t])!=int(closing[t]))
            expiry_issues+=sum(a[1]>0 and a[0]+p['shelf_life_days']-1<=t for a in queue)
            assert sold[t]<=previous+q[t]
            previous=int(closing[t])
    by_key={(r[0],r[1]):r for r in rows}
    for f in features:
        day=date.fromisoformat(f[0]);sku=f[1]
        for k,pos in [(1,9),(7,10)]:
            prior=by_key.get((str(day-timedelta(days=k)),sku));expected=prior[5] if prior else None
            lag_issues+=int(f[pos]!=expected)
    checks.update(independent_fifo_replay_errors=queue_issues,fifo_priority_errors=fifo_issues,daily_balance_errors=balance_issues,expired_stock_remaining=expiry_issues,feature_lag_errors=lag_issues,
       batch_balance_errors=sum(b[4]!=sum(b[5:9]) for b in batches),
       sandwich_closing_equals_today_survivors=all(np.array_equal(v[4],v[0]-v[6]) for p in cfg['products'] if p['shelf_life_days']==2 for v in [all_flow[p['sku_id']]]),
       one_day_products_zero_closing=all(not np.any(all_flow[p['sku_id']][4]) for p in cfg['products'] if p['shelf_life_days']==1))
    workcounts={str(y):sum(1-c['is_day_off'] for d in dates if d.year==y for c in [calendar(d)]) for y in [2024,2025]}
    checks['russian_working_days_match']=workcounts=={'2024':248,'2025':247}
    for k,v in checks.items():
        if isinstance(v,bool):assert v,k
        else:assert v==0,(k,v)
    total=np.array([r[4:8] for r in rows]).sum(axis=0)
    closing_last=sum(r[7] for r in rows if r[0]==str(dates[-1]))
    assert int(total[0])-int(total[1])-int(total[2])==closing_last
    return dict(is_synthetic=True,start=str(dates[0]),end=str(dates[-1]),days=len(dates),sku_count=len(cfg['products']),rows=len(rows),batches=len(batches),ordered=int(total[0]),sold=int(total[1]),wasted=int(total[2]),closing_end=closing_last,
      mean_daily_sold=int(total[1])/len(dates),waste_rate=int(total[2])/int(total[0]),source=cfg['source'],working_days=workcounts,tests=checks)

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--config',default=str(Path(__file__).with_name('calibration_config.json')));a.add_argument('--out',default=str(Path(__file__).parent));args=a.parse_args()
    generate(json.loads(Path(args.config).read_text()),Path(args.out))
