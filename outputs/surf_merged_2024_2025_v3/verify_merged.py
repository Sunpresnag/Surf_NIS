"""Independent source, FIFO, ML alignment and saved-workbook verification."""
from pathlib import Path
from datetime import date,datetime,timedelta
from collections import deque,defaultdict
import argparse,csv,hashlib,json,math,zipfile,copy
import pandas as pd,numpy as np,openpyxl

def readj(p):return json.loads(p.read_text())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main(root,project=None):
    cfg=readj(root/'baseline_v1/calibration_config.json');products={p['sku_id']:p for p in cfg['products']}
    data=pd.read_csv(root/'surf_seasons_external_2024_2025.csv');ml=pd.read_csv(root/'ml_features.csv');safe=pd.read_csv(root/'ML_safe.csv');trace=pd.read_csv(root/'latent_trace.csv');batches=pd.read_csv(root/'batch_ledger.csv')
    results={};cols=['ordered_qty','sold_qty','wasted_qty','closing_stock_qty']
    def test(k,v):
        results[k]=bool(v)
        assert v,k
    dates=pd.date_range('2024-01-01','2025-12-31').strftime('%Y-%m-%d')
    keys=list(zip(data.date,data.sku_id));test('25_SKU_731_days_18275_rows',len(products)==25 and len(data)==18275 and len(dates)==731)
    test('complete_unique_calendar',len(keys)==len(set(keys)) and set(keys)=={(d,s) for d in dates for s in products})
    test('integer_nonnegative_quantities',all(pd.api.types.is_integer_dtype(data[c]) and data[c].ge(0).all() for c in cols))
    test('no_null_main_values',not data.isna().any().any())
    for frame in [ml,safe,trace]:test('aligned_'+('safe' if frame is safe else 'trace' if frame is trace else 'ml'),list(zip(frame.date,frame.sku_id))==keys)
    test('canonical_names_and_categories',all(r.product_name==products[r.sku_id]['product_name'] and r.category==products[r.sku_id]['category'] for r in data.itertuples()))
    mapping=pd.read_csv(root/'SKU_Mapping.csv');oldnew=dict(zip(mapping.old_sku_id,mapping.sku_id))
    test('crosswalk_36_to_25',len(mapping)==36 and mapping.old_sku_id.nunique()==36 and mapping.sku_id.nunique()==25)
    spec=readj(root/'inputs/sku_merge_spec.json')
    test('all_requested_merges',all(oldnew[s]==g['sku_id'] and products[g['sku_id']]['product_name']==g['product_name'] for g in spec['groups'] for s in g['old_skus']))
    test('pasta_in_salads_bowls',products['SURF_019']['category']=='Салаты и боулы' and products['SURF_019']['product_name']=='Паста птитим с курицей и вешенками')
    test('sandwich_lifetimes',all(p['shelf_life_days']==2 for p in products.values() if p['category'] in ['Sando','Плоские сэндвичи','Сэндвич-роллы']))
    errs=defaultdict(int);expected_batches={};mlkey=ml.set_index(['date','sku_id']);trkey=trace.set_index(['date','sku_id']);safekey=safe.set_index(['date','sku_id'])
    for s,p in products.items():
        rows=data[data.sku_id==s].sort_values('date');queue=deque();previous=0;sold_history={}
        for r in rows.itertuples():
            day=date.fromisoformat(r.date);key=(r.date,s);f=mlkey.loc[key];tr=trkey.loc[key]
            if r.ordered_qty:
                bid=f'{s}_{day:%Y%m%d}';queue.append([day,r.ordered_qty,bid]);expected_batches[bid]=dict(sku_id=s,received_date=r.date,expires_end_of_date=str(day+timedelta(days=p['shelf_life_days']-1)),received_qty=r.ordered_qty,sold_day_0=0,sold_day_1=0,wasted_qty=0,stock_at_2025_12_31=0)
            demand=int(f.ORACLE_potential_demand_qty);need=demand;rsold=0;rold=0;rnew=0
            for batch in queue:
                take=min(batch[1],need);batch[1]-=take;need-=take;rsold+=take
                age=(day-batch[0]).days;expected_batches[batch[2]][f'sold_day_{age}']+=take
                if age:rold+=take
                else:rnew+=take
            waste=0
            while queue and (day-queue[0][0]).days>=p['shelf_life_days']-1:
                batch=queue.popleft();waste+=batch[1];expected_batches[batch[2]]['wasted_qty']+=batch[1]
            close=sum(b[1] for b in queue)
            errs['fifo_replay']+=int((rsold,waste,close)!=(r.sold_qty,r.wasted_qty,r.closing_stock_qty))
            errs['batch_sale_priority']+=int((rold,rnew)!=(tr.sold_from_old_batch,tr.sold_from_today_batch))
            errs['stock_balance']+=int(previous+r.ordered_qty-r.sold_qty-r.wasted_qty!=r.closing_stock_qty)
            errs['sales_over_available']+=int(r.sold_qty>previous+r.ordered_qty)
            errs['expired_stock']+=sum(b[1]>0 and (day-b[0]).days>=p['shelf_life_days']-1 for b in queue)
            errs['oracle_lost_balance']+=int(demand-r.sold_qty!=int(f.ORACLE_lost_sales_qty) or int(tr.updated_potential_demand)!=demand)
            errs['opening_stock']+=int(int(f.opening_stock_qty)!=previous or int(safekey.loc[key].opening_stock_qty)!=previous)
            for lag in [1,7]:
                expected=sold_history.get(str(day-timedelta(days=lag)));actual=f[f'sold_lag_{lag}'];actual_safe=safekey.loc[key][f'sold_lag_{lag}']
                errs['ML_lags']+=int((not pd.isna(actual) if expected is None else actual!=expected) or (not pd.isna(actual_safe) if expected is None else actual_safe!=expected))
            previous=r.closing_stock_qty;sold_history[r.date]=r.sold_qty
        for b in queue:expected_batches[b[2]]['stock_at_2025_12_31']=b[1]
    batch_errors=0
    for r in batches.to_dict('records'):
        e=expected_batches[r['batch_id']]
        batch_errors+=sum(r[k]!=v for k,v in e.items())
        batch_errors+=int(r['received_qty']!=sum(r[k] for k in ['sold_day_0','sold_day_1','wasted_qty','stock_at_2025_12_31']))
    test('all_inventory_and_ML_checks',not any(errs.values()))
    test('batch_ledger_exactly_rebuilt',batch_errors==0 and len(batches)==len(expected_batches) and not batches.batch_id.duplicated().any())
    baseline=pd.read_csv(root/'baseline_v1/surf_seasons_synthetic_2024_2025.csv');test('fixed_receipts_between_v3_scenarios',data.ordered_qty.equals(baseline.ordered_qty))
    test('safe_ml_has_no_oracle_or_historical_weather',not any(c.startswith('ORACLE_') or c in ['temp_mean','temp_max','precipitation_mm','event_demand_impact','weather_demand_impact'] for c in safe))
    original=readj(root/'inputs/calibration_before_merge.json');source=openpyxl.load_workbook(root/'inputs/Surf_заказы_и_списания.xlsx',data_only=True)
    raw={r[17]:r for r in source['Операции'].iter_rows(min_row=7,values_only=True) if r[17]}
    op_rows=cfg['source_rows'];source_differences=0;pooled=defaultdict(lambda:defaultdict(lambda:defaultdict(float)))
    aliases={n:p['sku_id'] for p in original['products'] for n in p['source_aliases']}
    for r in op_rows:
        q=raw[r[8]];ds=str(q[0].date()) if q[0] else None
        source_differences+=int([ds,q[1],q[2],q[8],q[9],q[16],q[7],q[6],q[17]]!=r)
        if r[5]=='Да':pooled[oldnew[aliases[r[2]]]][r[1]][r[0]]+=r[3]
    test('source_rows_not_changed_or_duplicated',source_differences==0 and len(op_rows)==len({r[8] for r in op_rows}) and op_rows==original['source_rows'])
    test('source_document_checksum_unchanged',sha(root/'inputs/Surf_заказы_и_списания.xlsx')==cfg['source_sha256'])
    test('frozen_inputs_hashes_match',all(sha(root/'inputs'/n)==meta['sha256'] for n,meta in readj(root/'inputs/input_manifest.json').items()))
    for s,p in products.items():
        for op,field,dayfield in [('Заказ','source_order_total','source_order_days'),('Списание','source_waste_total','source_waste_days')]:
            pool=pooled[s][op];test(f'pooled_{s}_{op}',p[field]==(sum(pool.values()) if pool else None) and p[dayfield]==len(pool))
    test('source_totals_1138_and_310',sum(p['source_order_total'] or 0 for p in products.values())==1138 and sum(p['source_waste_total'] or 0 for p in products.values())==310)
    before=pd.read_csv(root/'previous_version/v2_1_surf_seasons_external_2024_2025.csv')
    unaffected=[s for s,p in products.items() if len(p['merged_from'])==1 and s!='SURF_019']
    test('14_other_SKU_numeric_histories_preserved',len(unaffected)==14 and all(data[data.sku_id==s][cols].reset_index(drop=True).equals(before[before.sku_id==s][cols].reset_index(drop=True)) for s in unaffected))
    ex=pd.read_csv(root/'External_Factors.csv');exold=pd.read_csv(root/'previous_version/v2_2_External_Factors.csv') if (root/'previous_version/v2_2_External_Factors.csv').exists() else None
    if exold is not None:
        omit=['accessibility_impact_score','event_demand_impact','weather_demand_impact'];test('historical_weather_and_calendar_unchanged',ex.drop(columns=omit).equals(exold.drop(columns=omit)))
    results['inventory_error_counts']=dict(errs);results['batch_errors']=batch_errors
    results['totals']={c:int(data[c].sum()) for c in cols[:3]};results['closing_end']=int(data[data.date=='2025-12-31'].closing_stock_qty.sum());results['potential_demand']=int(ml.ORACLE_potential_demand_qty.sum());results['lost_sales']=int(ml.ORACLE_lost_sales_qty.sum())
    book=root/'Surf_Seasons_SYNTHETIC_2024_2025_v3_MERGED.xlsx'
    if book.exists():
        wv=openpyxl.load_workbook(book,data_only=True);wf=openpyxl.load_workbook(book,data_only=False);differences={}
        if (root/'edit_payload.json').exists():edit=readj(root/'edit_payload.json')
        else:
            # The release omits authoring hand-offs. Rebuild expectations from
            # its CSVs and calibrated parameters, without overwriting data.
            tables=[]
            def expected(name,rows):tables.append(dict(sheet=name,rows=rows))
            for name,frame in [('Данные',data),('ML_признаки',ml),('Партии',batches),('External_Factors',ex)]:
                expected(name,frame.astype(object).where(frame.notna(),None).values.tolist())
            expected('Товары',[[p['sku_id'],p['product_name'],p['category'],p['shelf_life_days'],'шт','Да' if p['source_order_total'] is not None else 'Нет — параметр дополнен','Да' if p['source_waste_total'] is not None else 'Нет — не считать нулём',p['shelf_life_basis'],'; '.join(p['merged_from'])] for p in cfg['products']])
            fit={x['sku_id']:x for x in readj(root/'baseline_v1/calibrated_parameters.json')};cal=[]
            for p in cfg['products']:
                b=baseline[baseline.sku_id==p['sku_id']];r=data[data.sku_id==p['sku_id']]
                cal.append([p['sku_id'],p['product_name'],p['source_order_total'],p['source_waste_total'],p['source_order_days'],p['source_waste_days'],p['source_order_event_mean'],p['reference_daily_orders'],b.ordered_qty.mean(),b[b.ordered_qty>0].ordered_qty.mean(),p['target_waste_rate'],r.wasted_qty.sum()/r.ordered_qty.sum(),r.sold_qty.mean(),fit[p['sku_id']]['demand_lambda'],p['order_calibration_basis'],p['waste_calibration_basis']])
            expected('Калибровка',cal);expected('Surf_2026_источник',cfg['source_rows']);expected('Отбор_источника',cfg['scope_rows'])
            sensitivity=pd.read_csv(root/'sensitivity.csv');fields=['scenario','coefficient_scale','unknown_restriction_end_hour','ordered','sold','wasted','closing','potential_demand','lost_sales','waste_rate','lost_demand_rate']
            a=sensitivity[fields];expected('Чувствительность',a.astype(object).where(a.notna(),None).values.tolist());edit={'tables':tables}
        datecols={'Данные':[0],'ML_признаки':[0],'Партии':[2,3],'Surf_2026_источник':[0],'External_Factors':[0]}
        for d in edit['tables']:
            s=wv[d['sheet']];t=next(iter(s.tables.values()));rr=list(s[t.ref]);n=0
            for a,b in zip([[c.value for c in row] for row in rr[1:]],d['rows']):
                for i,(x,y) in enumerate(zip(a,b)):
                    if i in datecols.get(d['sheet'],[]) and x is not None:x=x.strftime('%Y-%m-%d') if isinstance(x,datetime) else x
                    if x is None and y=='':continue
                    n+=int(not math.isclose(x,y,rel_tol=1e-12,abs_tol=1e-10)) if isinstance(x,(float,int)) and isinstance(y,(float,int)) else int(x!=y)
            n+=abs(len(rr)-1-len(d['rows']));differences[d['sheet']]=n
        test('all_saved_data_tables_match_generated_values',not any(differences.values()))
        headers_bad=0
        for s in wf:
            for t in s.tables.values():
                h=[c.value for c in s[t.ref][0]];meta=[c.name for c in t.tableColumns];headers_bad+=int(h!=meta or len(set(h))!=len(h))
        test('Excel_table_headers_synchronized',headers_bad==0)
        test('Excel_summary_matches_CSV',[wv['Сводка'][f'{c}8'].value for c in ['C','D','E','H']]==[results['totals'][k] for k in cols[:3]]+[results['closing_end']])
        errors=[f'{s.title}!{c.coordinate}' for s in wv for row in s for c in row if c.data_type=='e']
        test('no_cached_Excel_formula_errors',not errors)
        oldbook=openpyxl.load_workbook(root/'inputs/workbook_before_merge.xlsx',data_only=False)
        unchanged=['Event_Assumptions','Events_2024_2025','Локация','Источники_v2'];preservation={}
        for name in unchanged:
            a=oldbook[name];b=wf[name];same=True
            for row in a:
                for c in row:
                    d=b[c.coordinate];same&=c.value==d.value and c.number_format==d.number_format and copy.copy(c.font)==copy.copy(d.font) and copy.copy(c.fill)==copy.copy(d.fill) and copy.copy(c.alignment)==copy.copy(d.alignment)
            preservation[name]=bool(same and set(a.tables)==set(b.tables))
        test('unrelated_event_location_source_sheets_preserved',all(preservation.values()))
        test('four_native_charts_present',sum(len(s._charts) for s in wf)==4)
        results.update(workbook_table_differences=differences,unchanged_sheets=preservation,formula_error_cells=errors,workbook_sha256=sha(book))
        with zipfile.ZipFile(book) as z:test('Excel_zip_integrity',z.testzip() is None)
    if project:
        test('previous_versions_files_unchanged',all(sha(project/x['path'])==x['sha256'] for x in readj(root/'original_files_sha256.json')))
    results['pass']=True
    (root/'verification.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in results.items() if not k.startswith('pooled_')},ensure_ascii=False,indent=2))

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);a.add_argument('--project',type=Path);x=a.parse_args();main(x.root,x.project)
