"""Recalibrate confirmed aliases, then replay the existing audited external model.

Offline reproduction: python regenerate.py --root .
Python 3.12, NumPy 2.3.5. No Excel-authoring dependency is needed for CSVs.
The original observations and archived v2 files are never changed.
"""
from pathlib import Path
from collections import defaultdict
import argparse,copy,csv,hashlib,importlib.util,json
import numpy as np

def readj(p):return json.loads(p.read_text(encoding='utf8'))
def writej(p,x):p.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
def readcsv(p):
    with p.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def writecsv(p,rows):
    with p.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def module(p,name):
    spec=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def prepare(root):
    before=readj(root/'inputs/calibration_before_merge.json');spec=readj(root/'inputs/sku_merge_spec.json')
    original={p['sku_id']:p for p in before['products']}
    mapping={s:s for s in original};names={s:p['product_name'] for s,p in original.items()}
    for g in spec['groups']:
        for s in g['old_skus']:mapping[s]=g['sku_id'];names[s]=g['product_name']
    groups=defaultdict(list)
    for old,new in mapping.items():groups[new].append(old)
    by_name={name:p['sku_id'] for p in before['products'] for name in p['source_aliases']}
    pooled=defaultdict(lambda:defaultdict(lambda:defaultdict(float)))
    rows_by_sku=defaultdict(list);alias_by_sku=defaultdict(set);mapped_ops=[]
    for r in before['source_rows']:
        old=by_name[r[2]];new=mapping[old];alias_by_sku[new].add(r[2])
        if r[5]=='Да':
            assert r[0] is not None and r[3] is not None
            pooled[new][r[1]][r[0]]+=r[3];rows_by_sku[new].append(r[8])
        mapped_ops.append(dict(date=r[0],operation=r[1],original_product_name=r[2],qty=r[3],included=r[5],status=r[6],document_id=r[7],source_row_id=r[8],old_sku_id=old,sku_id=new,product_name=names[old]))
    source=copy.deepcopy(before['source']);prior=source['prior_waste_rate'];products=[]
    for new,olds in sorted(groups.items()):
        p=copy.deepcopy(original[new]);a=pooled[new]['Заказ'];w=pooled[new]['Списание']
        p.update(product_name=names[new],category=spec['category_changes'].get(new,p['category']),rng_stream=int(new.split('_')[1]),merged_from=sorted(olds),source_aliases=sorted(alias_by_sku[new]),source_rows=rows_by_sku[new],
            source_order_total=sum(a.values()) if a else None,source_waste_total=sum(w.values()) if w else None,
            source_order_days=len(a),source_waste_days=len(w),source_order_event_mean=float(np.mean(list(a.values()))) if a else None,source_waste_event_mean=float(np.mean(list(w.values()))) if w else None,
            order_samples=list(a.values()),waste_samples=list(w.values()))
        products.append(p)
    cat_medians={cat:float(np.median([p['source_order_total']/source['order_observation_dates'] for p in products if p['category']==cat and p['source_order_total'] is not None])) for cat in {p['category'] for p in products}}
    for p in products:
        if p['source_order_total'] is not None:
            p['reference_daily_orders']=p['source_order_total']/source['order_observation_dates']
            p['order_calibration_basis']='Объединённые наблюдаемые заказы / 20 дат заказов готовой еды; полнота истории неизвестна'
        else:
            mult=float(np.clip((p['source_waste_total']/max(1,p['source_waste_days']))/2,.65,1.35))
            p['reference_daily_orders']=max(.3,cat_medians[p['category']]*mult)
            p['order_calibration_basis']='Нет строк заказов после объединения: медиана категории × ограниченный размер списания'
            center=max(2,int(round(p['reference_daily_orders']*1.4)));p['order_samples']=[max(1,center-2),max(1,center-1),center,center+1,center+2]
        if p['source_waste_total'] is not None and p['source_order_total'] is not None:
            p['target_waste_rate']=float(np.clip((p['source_waste_total']+30*prior)/(p['source_order_total']+30),.04,.48))
            p['waste_calibration_basis']='Объединённые W/O со сглаживанием 30 шт.; непарные периоды, не реальная доля потерь'
        else:
            p['target_waste_rate']=float(np.clip(prior*(1.10 if p['source_waste_total'] else .75),.10,.35))
            p['waste_calibration_basis']='Неполные наблюдения: общий ориентир; отсутствие строк не равно нулю'
        p['order_samples']=[int(x) for x in p['order_samples']]
    source.update(modeled_products=len(products))
    assert sum(p['source_order_total'] or 0 for p in products)==source['modeled_orders']==1138
    assert sum(p['source_waste_total'] or 0 for p in products)==source['modeled_waste']==310
    assert len(products)==25
    cfg=copy.deepcopy(before);cfg.update(version='3.0-merged',products=products,source=source)
    for r in cfg['scope_rows']:
        if r[1]:
            old=r[1];r[1]=mapping[old];r[2]=next(p['category'] for p in products if p['sku_id']==r[1])
            if len(groups[r[1]])>1:r[4]='Подтверждённое пользователем объединение названий 23.11.2026'
            elif old=='SURF_019':r[4]='По текущему запросу включено в салаты и боулы; заменяет прежнее исключение'
    cfg['assumptions'][1]='Модель 25 готовых основных блюд: Sando, плоские сэндвичи, роллы, салаты и боулы (включая птитим), омлеты и каши. Прочие товары вне модели.'
    cfg['assumptions'].append('Объединение подтверждено пользователем 23.11.2026. Сначала объединяются реальные операции SKU по датам, затем повторяется калибровка. Дублирующая импутация удалена. SURF_019 возвращён в салаты и боулы согласно текущему запросу.')
    cfg['assumptions'].append('Политика заказа сохранена: утреннее пополнение до календарного целевого запаса минус остаток. Численные объёмы после объединения перекалиброваны; между новым базовым и внешним сценариями ежедневные поставки одинаковы.')
    writej(root/'baseline_v1/calibration_config.json',cfg)
    crosswalk=[]
    for old,p in original.items():
        new=mapping[old];target=next(x for x in products if x['sku_id']==new)
        action='Объединение' if len(groups[new])>1 else 'Категория и восстановление в модели' if old=='SURF_019' else 'Переименование' if names[old]!=p['product_name'] else 'Без изменений'
        crosswalk.append(dict(old_sku_id=old,old_product_name=p['product_name'],old_category=p['category'],sku_id=new,product_name=target['product_name'],category=target['category'],action=action,basis='Уточнение пользователя 23.11.2026' if action!='Без изменений' else 'Исходный ассортимент'))
    writecsv(root/'SKU_Mapping.csv',crosswalk);writecsv(root/'Source_Operations_Mapped.csv',mapped_ops)
    dictionary=[dict(sku_id=p['sku_id'],product_name=p['product_name'],category=p['category'],shelf_life_days=p['shelf_life_days'],unit='шт',source_order_total=p['source_order_total'],source_waste_total=p['source_waste_total'],old_sku_ids=';'.join(p['merged_from']),source_aliases=';'.join(p['source_aliases']),shelf_life_basis=p['shelf_life_basis']) for p in products]
    writecsv(root/'Product_Dictionary.csv',dictionary)
    writej(root/'merge_calibration.json',dict(old_skus=36,new_skus=25,source_orders_before=1138,source_orders_after=sum(p['source_order_total'] or 0 for p in products),source_waste_before=310,source_waste_after=sum(p['source_waste_total'] or 0 for p in products),reference_daily_orders_before=sum(p['reference_daily_orders'] for p in original.values()),reference_daily_orders_after=sum(p['reference_daily_orders'] for p in products),missing_order_skus_before=sum(p['source_order_total'] is None for p in original.values()),missing_order_skus_after=sum(p['source_order_total'] is None for p in products),canonical_products=products))
    return cfg

def compare(root,cfg):
    fields=['ordered_qty','sold_qty','wasted_qty','closing_stock_qty']
    new=readcsv(root/'surf_seasons_external_2024_2025.csv');mapping={r['old_sku_id']:r['sku_id'] for r in readcsv(root/'SKU_Mapping.csv')}
    all_versions={'v2_1_36_SKU':readcsv(root/'previous_version/v2_1_surf_seasons_external_2024_2025.csv'),'v2_2_35_SKU_no_pasta':readcsv(root/'previous_version/v2_2_surf_seasons_external_2024_2025.csv'),'v3_25_SKU':new}
    summary=[];details=[]
    for version,rows in all_versions.items():
        summary.append(dict(version=version,skus=len({r['sku_id'] for r in rows}),rows=len(rows),ordered=sum(int(r['ordered_qty']) for r in rows),sold=sum(int(r['sold_qty']) for r in rows),wasted=sum(int(r['wasted_qty']) for r in rows),closing=sum(int(r['closing_stock_qty']) for r in rows if r['date']=='2025-12-31')))
    previous=all_versions['v2_1_36_SKU'];prev=defaultdict(lambda:defaultdict(int));cur=defaultdict(lambda:defaultdict(int))
    for rows,dest in [(previous,prev),(new,cur)]:
        for r in rows:
            s=mapping[r['sku_id']] if rows is previous else r['sku_id']
            for f in fields[:3]:dest[s][f]+=int(r[f])
            if r['date']=='2025-12-31':dest[s]['closing_stock_qty']+=int(r['closing_stock_qty'])
    for p in cfg['products']:
        s=p['sku_id'];row=dict(sku_id=s,product_name=p['product_name'],old_sku_ids=';'.join(p['merged_from']))
        for f in fields:row.update({f'previous_{f}':prev[s][f],f'updated_{f}':cur[s][f],f'delta_{f}':cur[s][f]-prev[s][f]})
        details.append(row)
    writecsv(root/'version_comparison.csv',summary);writecsv(root/'merge_comparison_by_sku.csv',details)
    payload=readj(root/'workbook_payload.json');payload['version_comparison']=summary;payload['merge_comparison']=details;payload['mapping']=readcsv(root/'SKU_Mapping.csv');writej(root/'workbook_payload.json',payload)

def main(root):
    root=root.resolve()
    manifest=root/'inputs/input_manifest.json'
    if manifest.exists():
        for name,meta in readj(manifest).items():assert sha(root/'inputs'/name)==meta['sha256'],('modified frozen input',name)
    cfg=prepare(root);baseline=root/'baseline_v1'
    module(baseline/'generate_surf.py','baseline_generator').generate(cfg,baseline)
    frozen=['generate_surf.py','calibration_config.json','calibrated_parameters.json','surf_seasons_synthetic_2024_2025.csv','ml_features.csv','batch_ledger.csv','simulation_audit_detail.csv','validation.json']
    writej(baseline/'baseline_sha256.json',{n:sha(baseline/n) for n in frozen})
    module(root/'update_surf.py','external_generator').generate(root)
    compare(root,cfg)
    print('Merged generation complete: 25 SKU, 731 days, 18 275 rows.')

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);args=a.parse_args();main(args.root)
