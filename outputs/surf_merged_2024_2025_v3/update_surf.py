"""Apply the audited WX01 external model to the recalibrated merged assortment.

Python 3.12, numpy 2.3.5. Offline: python update_surf.py --root .
Inputs are frozen in inputs/ and baseline_v1/. Historical weather is label-generation
information, NOT an issued forecast. All effect coefficients are explicit assumptions.
"""
from pathlib import Path
from datetime import date,datetime,timedelta
from collections import defaultdict,deque
import argparse,csv,json,hashlib,math,sys,importlib.util
import numpy as np

HEAD=['date','sku_id','product_name','category','ordered_qty','sold_qty','wasted_qty','closing_stock_qty']
def jread(p):return json.loads(Path(p).read_text(encoding='utf8'))
def jwrite(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
def readcsv(p):
    with Path(p).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def writecsv(p,rows,headers=None):
    headers=headers or list(rows[0])
    with Path(p).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=headers);w.writeheader();w.writerows(rows)
def hsh(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load_v1(root):
    spec=importlib.util.spec_from_file_location('surf_v1',root/'baseline_v1/generate_surf.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
def distance_to_geometry(point,geom):
    """Local equidistant projection + point/segment distance. Not walking distance."""
    lat,lon=point;xy=np.array([[(b-lon)*111195*math.cos(math.radians(lat)),(a-lat)*111195] for a,b in geom])
    if len(xy)==1:return float(np.linalg.norm(xy[0]))
    a=xy[:-1];v=xy[1:]-a;u=np.clip(-np.sum(a*v,axis=1)/np.maximum(np.sum(v*v,axis=1),1e-12),0,1)
    return float(np.min(np.linalg.norm(a+v*u[:,None],axis=1)))
def enrich_geo(facts,params):
    point=(params['location']['latitude'],params['location']['longitude'])
    for e in facts:
        loc=params['locations'][e['geometry_id']];dist=distance_to_geometry(point,loc['geometry'])
        e.update(distance_m=round(dist),distance_band='до 500 м' if dist<=500 else '500 м – 1,5 км' if dist<=1500 else '1,5–3 км' if dist<=3000 else 'более 3 км',geometry_wgs84=json.dumps(loc['geometry'],ensure_ascii=False),geometry_accuracy_m=loc['accuracy_m'],distance_basis='плановое расстояние до схематичной площадки/линии; не длина пешего маршрута',distance_band_boundary_uncertain=int(any(abs(dist-x)<=loc['accuracy_m'] for x in [500,1500,3000])))
    return facts
def weather_data(root,dates,params,v1):
    all_daily={};hourly={};rawmeta=[]
    for y in [2024,2025]:
        raw=jread(root/f'inputs/weather_{y}.json');h=raw['hourly'];d=raw['daily'];rawmeta.append({k:raw.get(k) for k in ['latitude','longitude','elevation','timezone','utc_offset_seconds']})
        assert len(h['time'])==(8784 if y==2024 else 8760)
        for k,values in h.items():
            assert not any(x is None for x in values),(y,k,'missing weather')
        for i,ds in enumerate(d['time']):
            all_daily[ds]={k:values[i] for k,values in d.items() if k!='time'}
            hourly[ds]={k:np.array(values[i*24:(i+1)*24],dtype=float) for k,values in h.items() if k!='time'}
    climate=jread(root/'inputs/weather_climatology_1991_2020.json')['daily'];clim=[]
    for ds,t in zip(climate['time'],climate['temperature_2m_mean']):
        assert t is not None
        dd=date.fromisoformat(ds);cyclic=date(2000,dd.month,dd.day).timetuple().tm_yday
        clim.append((cyclic,t))
    norms={}
    for dd in dates:
        k=date(2000,dd.month,dd.day).timetuple().tm_yday
        if k not in norms:
            ar=np.array([t for a,t in clim if min(abs(a-k),366-abs(a-k))<=15]);norms[k]=(float(ar.mean()),float(ar.std(ddof=1)))
    outside_days=[dates[0]-timedelta(days=i) for i in range(1,12)]+[dates[-1]+timedelta(days=i) for i in range(1,12)]
    off={d:v1.calendar(d)['is_day_off'] for d in dates+outside_days}
    rows=[]
    for dd in dates:
        ds=str(dd);r=all_daily[ds];h=hourly[ds];start=10 if dd.weekday()>=5 else 8;hours=slice(start,23);normal,std=norms[date(2000,dd.month,dd.day).timetuple().tm_yday];cal=v1.calendar(dd)
        length=0
        if off[dd]:
            a=dd;b=dd
            while off.get(a-timedelta(days=1),0):a-=timedelta(days=1)
            while off.get(b+timedelta(days=1),0):b+=timedelta(days=1)
            length=(b-a).days+1
        school_unknown=any(a<=ds<=b for a,b in params['school_unknown_intervals']);school=any(a<=ds<=b for a,b,_ in params['school_intervals'])
        # Missing school regimes are unknown, never silently actual zero.
        school_value=int(school) if school or not school_unknown else None
        row=dict(date=ds,temp_mean=r['temperature_2m_mean'],temp_max=r['temperature_2m_max'],temp_min=r['temperature_2m_min'],precipitation_mm=r['precipitation_sum'],snowfall=r['snowfall_sum'],rain_hours=int(np.count_nonzero(h['rain']>=.1)),wind_mean_ms=round(float(h['wind_speed_10m'].mean()),3),wind_max_ms=r['wind_speed_10m_max'],
            temp_open_mean=round(float(h['temperature_2m'][hours].mean()),3),precip_open_mm=round(float(h['precipitation'][start+1:24].sum()),3),rain_open_hours=int(np.count_nonzero(h['rain'][start+1:24]>=.1)),snow_open_cm=round(float(h['snowfall'][start+1:24].sum()),3),wind_open_mean_ms=round(float(h['wind_speed_10m'][hours].mean()),3),
            temp_climate_normal=round(normal,3),temp_anomaly=round(r['temperature_2m_mean']-normal,3),temp_anomaly_z=round((r['temperature_2m_mean']-normal)/max(std,.1),3),hot_day_flag=int(r['temperature_2m_max']>=30),cold_day_flag=int(r['temperature_2m_min']<=-20),
            is_weekend=int(dd.weekday()>=5),is_public_holiday=cal['is_holiday'],is_day_off=cal['is_day_off'],is_working_saturday=cal['is_working_saturday'],is_long_weekend=int(length>=3),is_school_holiday=school_value,school_holiday_status='recommended_calendar_proxy' if school_value is not None else 'unknown_local_school_schedule',
            tourist_activity_index=params['tourist_month_index'][dd.month-1],tourist_index_status='model_proxy_not_measured',holiday_name=cal['holiday_name'])
        rows.append(row)
    return rows,hourly,rawmeta
def hour_weights(catcoef,dd):
    start=10 if dd.weekday()>=5 else 8
    w=np.array([catcoef['morning_share']/4 if 8<=h<12 else catcoef['lunch_share']/5 if 12<=h<17 else catcoef['evening_share']/6 if 17<=h<23 else 0 for h in range(24)])
    w[:start]=0;return w/w.sum()
def effects_by_category(dates,external,hourly,facts,impacts,params,scale=1.,omit=None,release=None):
    out={};n=len(dates);im={e['event_id']:e for e in impacts}
    for cat,c in params['category_coefficients'].items():
        ew=np.ones(n);ww=np.ones(n);tw=np.ones(n);access=np.zeros(n)
        for t,(dd,x) in enumerate(zip(dates,external)):
            h=hourly[str(dd)].copy();weights=hour_weights(c,dd)
            # Accumulation stamped at hh+1 belongs to the interval [hh,hh+1).
            for field in ['rain','snowfall','precipitation']:h[field]=np.r_[h[field][1:],0.]
            temp=float(weights@h['temperature_2m']);rain_fraction=float(weights@(h['rain']>=.1));rain_mm=float(h['rain'][weights>0].sum());snow=float(h['snowfall'][weights>0].sum());wind=float(weights@h['wind_speed_10m'])
            lweather=(c['rain_beta']*(math.log1p(rain_mm/5)+rain_fraction)+c['snow_beta']*math.log1p(snow)+c['wind_beta']*max(0,wind-5)/3+c['heat_beta']*max(0,temp-24)/6+c['cold_beta']*max(0,-5-temp)/10+c['temp_anomaly_beta']*np.clip(x['temp_anomaly']/10,-1.5,1.5))
            ww[t]=math.exp(float(np.clip(scale*lweather,math.log(params['weather_factor_limits'][0]),math.log(params['weather_factor_limits'][1]))))
            # Calendar/weekday/annual trend from v1 are NOT multiplied a second time.
            # This small local residual controls visitor composition only.
            student=int(x['is_school_holiday']==1)
            tw[t]=math.exp(scale*(c['tourist_beta']*math.log(x['tourist_activity_index'])+c['student_beta']*student))
            groups={};crowdweather=float(np.clip(math.exp(-.3*rain_fraction-.015*max(0,-5-temp)),.65,1))
            for e in facts:
                if e['event_id']==omit or not e['included_in_model'] or not(e['start_date']<=str(dd)<=e['end_date']):continue
                a=im[e['event_id']];start=a['model_start_hour'];end=a['model_end_hour']
                if e['event_id']=='BOOK24':end=22 if dd.day in [6,9] else 22.5
                if e['event_id']=='BOOK25':end=22 if dd.day in [4,5] else 22.5
                if release is not None and e['event_type'] in ['parade_rehearsal','victory_parade'] and start<7:end=release
                if e['event_type']=='access_restriction':
                    start=18 if str(dd)==e['start_date'] else 0;end=24 if str(dd)==e['start_date'] else (8 if e['event_id']=='ACCESS2425' else 10)
                mask=np.array([max(0,min(hh+1,end)-max(hh,start)) for hh in range(24)])
                dist=1 if e['event_type']=='citywide_cancellation' else math.exp(-max(0,e['distance_m']-250)/params['distance_decay_m'])
                conn=a['route_connection_share']*dist
                gain=scale*a['attraction_log_strength']*conn*(.7+c['tourist_share']+.15*c['shopping_share'])*crowdweather*mask
                pen=scale*a['access_log_penalty']*conn*(.8+.2*c['tourist_share']+.2*c['office_share'])*mask
                comp=scale*a['food_competition_log_penalty']*conn*c['competition_beta']*mask
                g=groups.setdefault(a['audience_group'],[np.zeros(24),np.zeros(24),np.zeros(24)])
                for i,v in enumerate([gain,pen,comp]):g[i]=np.maximum(g[i],v)
            if groups:
                combined=[]
                for i,overlap in [(0,params['audience_overlap_other_groups']),(1,.35),(2,.25)]:
                    a=np.stack([g[i] for g in groups.values()]);mx=a.max(axis=0);combined.append(mx+overlap*(a.sum(axis=0)-mx))
                gain=np.minimum(combined[0],params['attraction_cap_log']);pen=np.minimum(combined[1],params['access_cap_log']);comp=np.minimum(combined[2],.35)
                ew[t]=math.exp(float(np.clip(weights@(gain-pen-comp),math.log(params['event_factor_limits'][0]),math.log(params['event_factor_limits'][1]))));access[t]=-float(weights@pen)
        out[cat]=dict(weather=ww,events=ew,tourism=tw,access=access)
    return out
def reconstruct_v1(root,cfg,dates,v1):
    n=len(dates);rng=np.random.default_rng(cfg['seed']);rho=cfg['common_ar1'];sd=cfg['common_log_sd'];z=np.zeros(n);z[0]=rng.normal(0,sd)
    for t in range(1,n):z[t]=rho*z[t-1]+rng.normal(0,sd*math.sqrt(1-rho*rho))
    common=np.clip(np.exp(z-sd*sd/2),.55,1.8);cal=[v1.calendar(d) for d in dates]
    ref=np.array([cfg['weekday_factors'][d.weekday()]*cfg['month_factors'][d.month-1]*c['holiday_factor']*(1+cfg['annual_growth_2025']*(d.year==2025)) for d,c in zip(dates,cal)])
    fit={x['sku_id']:x for x in jread(root/'baseline_v1/calibrated_parameters.json')};old=readcsv(root/'baseline_v1/ml_features.csv');observed={(r['date'],r['sku_id']):int(r['ORACLE_potential_demand_qty']) for r in old};result={}
    for i,p in enumerate(cfg['products']):
        stream=p.get('rng_stream',i+1)
        rr=np.random.default_rng(np.random.SeedSequence([cfg['seed'],stream]));season=np.array([1+(.06 if p['category']=='Салаты и боулы' else -.035 if p['category'] in ['Омлеты','Каши'] else .015)*math.cos(2*math.pi*(d.timetuple().tm_yday-195)/365.25) for d in dates]);known=ref*season
        cv=float(np.std(p['order_samples'])/max(np.mean(p['order_samples']),.01));rr.random(n);rr.normal(-float(np.clip(cv*.25,.04,.16))**2/2,float(np.clip(cv*.25,.04,.16)),n)
        alpha=float(np.clip(.7*cfg['demand_alpha']+.3*cv*cv,.08,.45));gamma=rr.gamma(1/alpha,alpha,n);u=np.clip(rr.random(n),1e-12,1-1e-12);mu=fit[p['sku_id']]['demand_lambda']*known*common*gamma;demand=v1.poisson_quantile(mu,u)
        expected=np.array([observed[(str(d),p['sku_id'])] for d in dates]);assert np.array_equal(demand,expected),('v1 reconstruction',p['sku_id'])
        result[p['sku_id']]=dict(mu=mu,u=u,old_demand=demand,sku_effect_multiplier=.88+.24*np.random.default_rng(np.random.SeedSequence([cfg['seed'],stream-1,20261120])).random())
    return result
def replay(q,demand,life):
    """Age-based simulator; queue-based verifier is separate."""
    n=len(q);sold=np.zeros(n,dtype=np.int64);waste=sold.copy();close=sold.copy();old=sold.copy();new=sold.copy();opening=0
    for t in range(n):
        old[t]=min(opening,int(demand[t]));new[t]=min(int(q[t]),max(0,int(demand[t])-opening));sold[t]=old[t]+new[t]
        waste[t]=(opening-old[t]) if life==2 else int(q[t])-new[t];close[t]=int(q[t])-new[t] if life==2 else 0;opening=int(close[t])
    return sold,waste,close,old,new
def scenario(cfg,dates,state,receipts,fx,v1,component='all'):
    flows={}
    for p in cfg['products']:
        sk=p['sku_id'];s=state[sk];a=fx[p['category']];mult=s['sku_effect_multiplier'];factor=np.ones(len(dates))
        components=['weather','events','tourism'] if component=='all' else [] if component=='none' else [component]
        for key in components:factor*=a[key]**mult
        demand=v1.poisson_quantile(s['mu']*factor,s['u']);q=receipts[sk];flows[sk]=dict(q=q,demand=demand,factor=factor,mu=s['mu']*factor,sold=None)
        flows[sk].update(zip(['sold','waste','close','old','new'],replay(q,demand,p['shelf_life_days'])))
    return flows
def totals(flows):
    return dict(ordered=sum(int(f['q'].sum()) for f in flows.values()),sold=sum(int(f['sold'].sum()) for f in flows.values()),wasted=sum(int(f['waste'].sum()) for f in flows.values()),closing=sum(int(f['close'][-1]) for f in flows.values()),potential_demand=sum(int(f['demand'].sum()) for f in flows.values()),lost_sales=sum(int((f['demand']-f['sold']).sum()) for f in flows.values()))
def daily_totals(flows,key):return np.array([f[key] for f in flows.values()]).sum(axis=0)
def validate(flows,cfg,dates,main,batches,baseline):
    checks=dict(duplicate_keys=0,missing_dates=0,negative_quantities=0,overselling=0,daily_balance=0,fifo=0,expiry=0,batch_balance=0,receipts_changed=0,latent_balance=0)
    keys={(r['date'],r['sku_id']) for r in main};checks['duplicate_keys']=len(main)-len(keys);checks['missing_dates']=len(dates)*len(cfg['products'])-len(keys)
    for p in cfg['products']:
        f=flows[p['sku_id']];q=f['q'];queue=deque();prev=0
        for t,dd in enumerate(dates):
            checks['negative_quantities']+=int(min(int(f[k][t]) for k in ['q','sold','waste','close','demand'])<0);checks['overselling']+=int(f['sold'][t]>prev+q[t]);checks['daily_balance']+=int(prev+q[t]-f['sold'][t]-f['waste'][t]!=f['close'][t]);checks['latent_balance']+=int(f['demand'][t]<f['sold'][t]);checks['receipts_changed']+=int(q[t]!=baseline[(str(dd),p['sku_id'])]['ordered_qty'])
            if q[t]:queue.append([t,int(q[t])])
            need=int(f['demand'][t]);s=0;old=0;new=0
            for batch in queue:
                take=min(need,batch[1]);batch[1]-=take;need-=take;s+=take
                if batch[0]<t:old+=take
                else:new+=take
            w=0
            while queue and queue[0][0]+p['shelf_life_days']-1<=t:w+=queue.popleft()[1]
            checks['fifo']+=int((s,w,sum(b[1] for b in queue),old,new)!=(int(f['sold'][t]),int(f['waste'][t]),int(f['close'][t]),int(f['old'][t]),int(f['new'][t])))
            checks['expiry']+=sum(b[1]>0 and b[0]+p['shelf_life_days']-1<=t for b in queue);prev=int(f['close'][t])
    checks['batch_balance']=sum(b['received_qty']!=sum(b[k] for k in ['sold_day_0','sold_day_1','wasted_qty','stock_at_2025_12_31']) for b in batches)
    assert not any(checks.values()),checks
    z=totals(flows);assert z['ordered']-z['sold']-z['wasted']==z['closing']
    return checks
def generate(root):
    root=Path(root).resolve();cfg=jread(root/'baseline_v1/calibration_config.json');params=jread(root/'inputs/external_model_config.json');facts=enrich_geo(jread(root/'inputs/event_facts.json'),params);assumptions=jread(root/'inputs/event_impact_assumptions.json');v1=load_v1(root)
    for name,m in jread(root/'baseline_v1/baseline_sha256.json').items():assert hsh(root/'baseline_v1'/name)==m,('modified baseline',name)
    assert hsh(root/'inputs/Surf_заказы_и_списания.xlsx')==cfg['source_sha256']
    dates=[date(2024,1,1)+timedelta(days=t) for t in range(731)];base=readcsv(root/'baseline_v1/surf_seasons_synthetic_2024_2025.csv')
    baseline={(r['date'],r['sku_id']):{**r,**{k:int(r[k]) for k in HEAD[4:]}} for r in base}
    receipts={p['sku_id']:np.array([baseline[(str(d),p['sku_id'])]['ordered_qty'] for d in dates],dtype=np.int64) for p in cfg['products']}
    external,hourly,weather_meta=weather_data(root,dates,params,v1);state=reconstruct_v1(root,cfg,dates,v1);fx=effects_by_category(dates,external,hourly,facts,assumptions,params)
    original=scenario(cfg,dates,state,receipts,fx,v1,'none');flows=scenario(cfg,dates,state,receipts,fx,v1)
    for p in cfg['products']:
        for t,d in enumerate(dates):
            b=baseline[(str(d),p['sku_id'])];f=original[p['sku_id']]
            assert [int(f[k][t]) for k in ['q','sold','waste','close']]==[b[k] for k in HEAD[4:]],'zero effects must reproduce original'
    cases={k:scenario(cfg,dates,state,receipts,fx,v1,k) for k in ['weather','events','tourism']}
    main=[];features=[];safe=[];trace=[];batches=[];sku_params=[]
    for p in cfg['products']:
        sk=p['sku_id'];f=flows[sk];catfx=fx[p['category']];m=state[sk]['sku_effect_multiplier'];opening=np.r_[0,f['close'][:-1]]
        sku_params.append(dict(sku_id=sk,category=p['category'],sku_effect_multiplier=m,**params['category_coefficients'][p['category']],coefficient_basis='assumed_not_fitted_to_Surf_sales'))
        for t,(dd,x) in enumerate(zip(dates,external)):
            ds=str(dd);cal=v1.calendar(dd)
            main.append(dict(zip(HEAD,[ds,sk,p['product_name'],p['category'],int(f['q'][t]),int(f['sold'][t]),int(f['waste'][t]),int(f['close'][t])])))
            feature=dict(date=ds,sku_id=sk,day_of_week=dd.weekday(),month=dd.month,is_ru_holiday=cal['is_holiday'],is_ru_day_off=cal['is_day_off'],is_working_saturday=cal['is_working_saturday'],holiday_name=cal['holiday_name'],opening_stock_qty=int(opening[t]),sold_lag_1=int(f['sold'][t-1]) if t else None,sold_lag_7=int(f['sold'][t-7]) if t>=7 else None,ORACLE_potential_demand_qty=int(f['demand'][t]),ORACLE_lost_sales_qty=int(f['demand'][t]-f['sold'][t]));features.append(feature)
            known_events=[e for e in facts if e['included_in_model'] and e['start_date']<=ds<=e['end_date'] and e['announced_date'] and e['announced_date']<ds]
            sr={k:value for k,value in feature.items() if not k.startswith('ORACLE_')};sr.update(is_long_weekend=x['is_long_weekend'],tourism_season_prior=x['tourist_activity_index'],announced_nearby_event_count=sum(e['distance_m']<=1500 for e in known_events),announced_local_road_closure=int(any(e['road_closure_flag'] and e['distance_m']<=1500 for e in known_events)),announced_metro_exit_restriction=int(any(e['metro_exit_restriction_flag'] for e in known_events)),ordered_qty_known_morning=int(f['q'][t]));safe.append(sr)
            trace.append(dict(date=ds,sku_id=sk,baseline_potential_demand=int(state[sk]['old_demand'][t]),updated_potential_demand=int(f['demand'][t]),lost_sales=int(f['demand'][t]-f['sold'][t]),baseline_conditional_poisson_mean=round(float(state[sk]['mu'][t]),8),updated_conditional_poisson_mean=round(float(f['mu'][t]),8),weather_multiplier=round(float(catfx['weather'][t]**m),8),event_multiplier=round(float(catfx['events'][t]**m),8),local_visitor_multiplier=round(float(catfx['tourism'][t]**m),8),sold_from_old_batch=int(f['old'][t]),sold_from_today_batch=int(f['new'][t])))
            if f['q'][t]:
                life=p['shelf_life_days'];batches.append(dict(batch_id=f'{sk}_{dd:%Y%m%d}',sku_id=sk,received_date=ds,expires_end_of_date=str(dd+timedelta(days=life-1)),received_qty=int(f['q'][t]),sold_day_0=int(f['new'][t]),sold_day_1=int(f['old'][t+1]) if life==2 and t<730 else 0,wasted_qty=int(f['waste'][t+1]) if life==2 and t<730 else int(f['waste'][t]) if life==1 else 0,stock_at_2025_12_31=int(f['close'][t]) if life==2 and t==730 else 0))
    for rows in [main,features,safe,trace]:rows.sort(key=lambda r:(r['date'],r['sku_id']))
    batches.sort(key=lambda r:(r['received_date'],r['sku_id']))
    mu_total=daily_totals(original,'mu')
    for t,(dd,x) in enumerate(zip(dates,external)):
        active=[e for e in facts if e['included_in_model'] and e['start_date']<=str(dd)<=e['end_date']]
        x.update(nearby_event_count=sum(e['distance_m']<=1500 for e in active),major_event_flag=int(any(e['major_event_flag'] and (e['distance_m']<=1500 or e['event_type']=='citywide_cancellation') for e in active)),road_closure_flag=int(any(e['road_closure_flag'] and e['distance_m']<=1500 for e in active)),metro_exit_restriction_flag=int(any(e['metro_exit_restriction_flag'] for e in active)),accessibility_impact_score=round(sum(state[p['sku_id']]['mu'][t]*fx[p['category']]['access'][t] for p in cfg['products'])/mu_total[t],6),event_demand_impact=round(sum(state[p['sku_id']]['mu'][t]*(fx[p['category']]['events'][t]**state[p['sku_id']]['sku_effect_multiplier']-1) for p in cfg['products'])/mu_total[t],6),weather_demand_impact=round(sum(state[p['sku_id']]['mu'][t]*(fx[p['category']]['weather'][t]**state[p['sku_id']]['sku_effect_multiplier']-1) for p in cfg['products'])/mu_total[t],6),active_event_ids=';'.join(e['event_id'] for e in active))
    comparison=[]
    for name,fl in [('baseline_v1',original),('updated_fixed_receipts',flows),('weather_only',cases['weather']),('events_only',cases['events']),('local_visitor_only',cases['tourism'])]:
        total=totals(fl);comparison.append(dict(scenario=name,**total,waste_rate=total['wasted']/total['ordered'],lost_demand_rate=total['lost_sales']/total['potential_demand']))
    sensitivity=[]
    for name,scale,release in [('weak_effects',.5,None),('base_effects',1.,None),('strong_effects',1.5,None),('restrictions_end_12h',1.,12),('restrictions_end_18h',1.,18)]:
        alt=flows if name=='base_effects' else scenario(cfg,dates,state,receipts,effects_by_category(dates,external,hourly,facts,assumptions,params,scale=scale,release=release),v1)
        z=totals(alt);sensitivity.append(dict(scenario=name,coefficient_scale=scale,unknown_restriction_end_hour=release,**z,waste_rate=z['wasted']/z['ordered'],lost_demand_rate=z['lost_sales']/z['potential_demand']))
    daily=[]
    for t,d in enumerate(dates):
        row=dict(date=str(d))
        for sn,fl in [('baseline',original),('updated',flows),('weather_only',cases['weather']),('events_only',cases['events']),('tourism_only',cases['tourism'])]:
            for field in ['sold','waste','demand','mu']:row[f'{sn}_{field}']=round(float(sum(f[field][t] for f in fl.values())),8)
        daily.append(row)
    case_studies=[];case_daily=[]
    for eid in ['BOOK24','MARATHON24','REHEARSAL25C','CHINA_OPEN25','INDIA25','GASTRO24','HALF25','ACCESS2526']:
        e=next(e for e in facts if e['event_id']==eid);without=scenario(cfg,dates,state,receipts,effects_by_category(dates,external,hourly,facts,assumptions,params,omit=eid),v1);mask=np.array([e['start_date']<=str(d)<=e['end_date'] for d in dates])
        for ti,dd in enumerate(dates):
            if date.fromisoformat(e['start_date'])-timedelta(days=3)<=dd<=date.fromisoformat(e['end_date'])+timedelta(days=3):
                row=dict(event_id=eid,date=str(dd),event_active=int(mask[ti]))
                for sn,fl in [('with_event',flows),('without_event',without)]:
                    for key in ['mu','demand','sold','waste']:row[f'{sn}_{key}']=round(float(sum(f[key][ti] for f in fl.values())),8)
                case_daily.append(row)
        for cat in ['Все категории']+list(params['category_coefficients']):
            sks=[p['sku_id'] for p in cfg['products'] if cat=='Все категории' or p['category']==cat]
            vals={}
            for name,fl in [('with_event',flows),('without_event',without)]:
                for field in ['mu','demand','sold','waste']:vals[name+'_'+field]=round(float(sum(fl[s][field][mask].sum() for s in sks)),6)
            case_studies.append(dict(event_id=eid,event_name=e['event_name'],category=cat,start_date=e['start_date'],end_date=min(e['end_date'],'2025-12-31'),**vals,expected_demand_change_pct=100*(vals['with_event_mu']/vals['without_event_mu']-1),demand_units_delta=int(vals['with_event_demand']-vals['without_event_demand']),sold_units_delta=int(vals['with_event_sold']-vals['without_event_sold']),waste_units_delta=int(vals['with_event_waste']-vals['without_event_waste']),interpretation='парный контрфактический расчёт, не реальный эффект Surf'))
    am={a['event_id']:a for a in assumptions};events_view=[]
    for e in facts:
        a=am[e['event_id']];net=a['attraction_log_strength']-a['access_log_penalty']-a['food_competition_log_penalty'];events_view.append({**e,'assumed_direction':'не применяется' if not e['included_in_model'] else 'смешанное' if a['attraction_log_strength']>0 and a['access_log_penalty']+a['food_competition_log_penalty']>0 else 'снижение' if net<0 else 'рост','assumed_strength_log':net,'impact_confidence':a['impact_confidence']})
    checks=validate(flows,cfg,dates,main,batches,baseline)
    assert set(external[0])>=set('date temp_mean temp_max temp_min precipitation_mm snowfall is_weekend is_public_holiday is_long_weekend is_school_holiday tourist_activity_index nearby_event_count major_event_flag road_closure_flag accessibility_impact_score event_demand_impact weather_demand_impact'.split())
    assert all(not any(k.startswith('ORACLE_') or k in ['temp_mean','temp_max','precipitation_mm','event_demand_impact','weather_demand_impact'] for k in r) for r in safe)
    outputs={'surf_seasons_external_2024_2025.csv':main,'External_Factors.csv':external,'Events_2024_2025.csv':events_view,'Event_Facts.csv':facts,'Event_Impact_Assumptions.csv':assumptions,'ml_features.csv':features,'ML_safe.csv':safe,'latent_trace.csv':trace,'batch_ledger.csv':batches,'comparison.csv':comparison,'daily_comparison.csv':daily,'sensitivity.csv':sensitivity,'event_case_studies.csv':case_studies,'event_counterfactual_daily.csv':case_daily,'sku_effect_parameters.csv':sku_params,'Sources.csv':jread(root/'inputs/sources.json')}
    for name,rows in outputs.items():writecsv(root/name,rows)
    validation=dict(is_synthetic=True,version=params['version'],rows=len(main),days=731,skus=len(cfg['products']),batches=len(batches),baseline_reconstructed_exactly=True,fixed_daily_receipts_identical=True,checks=checks,totals=totals(flows),baseline_totals=totals(original),weather_hours=17544,weather_missing_values=0,events=len(facts),modeled_events=sum(e['included_in_model'] for e in facts),weather_metadata=weather_meta,source_excel_unchanged=True,source_sha256=cfg['source_sha256'],safe_ml_no_contemporaneous_weather_or_oracle=True,school_calendar_is_proxy=True,event_effects_are_assumptions=True,numpy_version=np.__version__)
    validation['csv_sha256']=hsh(root/'surf_seasons_external_2024_2025.csv');jwrite(root/'validation.json',validation)
    stats=[]
    for cat in params['category_coefficients']:
        pset=[p for p in cfg['products'] if p['category']==cat];sk=[p['sku_id'] for p in pset];a=np.stack([flows[s]['demand'] for s in sk]).sum(axis=0);b=np.stack([original[s]['demand'] for s in sk]).sum(axis=0)
        stats.append(dict(category=cat,sku_count=len(sk),baseline_demand=int(b.sum()),updated_demand=int(a.sum()),daily_mean=float(a.mean()),daily_sd=float(a.std(ddof=1)),zero_daily_fraction=float(np.mean(a==0)),day_1_autocorrelation=float(np.corrcoef(a[:-1],a[1:])[0,1]),mean_weather_multiplier=float(fx[cat]['weather'].mean()),mean_event_multiplier=float(fx[cat]['events'].mean())))
    writecsv(root/'statistical_checks.csv',stats)
    # One JSON hand-off to the authoring script; original workbook is imported,
    # and unrelated source/dictionary/calibration sheets are preserved.
    payload=dict(cfg=cfg,params=params,validation=validation,main=main,features=features,safe=safe,batches=batches,external=external,events=events_view,assumptions=assumptions,comparison=comparison,sensitivity=sensitivity,daily=daily,cases=case_studies,sources=jread(root/'inputs/sources.json'),sku_params=sku_params,stats=stats)
    jwrite(root/'workbook_payload.json',payload)
    print(json.dumps(dict(rows=len(main),events=len(facts),totals=validation['totals'],baseline=validation['baseline_totals'],checks=checks),ensure_ascii=False,indent=2))
    return validation

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',default=str(Path(__file__).parent));args=a.parse_args();generate(Path(args.root))
