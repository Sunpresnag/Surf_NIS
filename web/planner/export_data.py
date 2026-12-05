"""Export the point-in-time planning archive for the offline presentation."""
from collections import Counter
import json
from datetime import timedelta
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent

def write_json(target, document):
    target = HERE / 'data' / target
    target.parent.mkdir(exist_ok=True)
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(document,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n',encoding='utf-8')
    temporary.replace(target)

def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo-root', type=Path, default=HERE.parents[1], help='Root of Surf_NIS containing outputs/ (default: two levels above web/planner/)')
    repo = parser.parse_args().repo_root.resolve()
    outputs = repo / 'outputs'
    module_dir = outputs / 'surf_seasons_ias'
    if not (module_dir / 'manager.py').is_file():
        parser.error('Could not find outputs/surf_seasons_ias/manager.py. Supply --repo-root PATH.')
    sys.path.insert(0,str(module_dir))
    from manager import Manager, CONTROL_DAY, STATUS, METHODS
    import manager as manager_module
    from storage import snapshot
    from recommend_order import recommend, ProjectedLot, consume, close
    from unittest.mock import patch
    from import_data import import_release

    first = CONTROL_DAY
    day = timedelta(days=1)
    last = first + 27 * day
    fields = ('sku_id', 'forecast_sales_qty','closing_stock_qty','known_receipt_d1_qty','recommended_order_qty','status','explanation','conditional_waste_qty')
    counts = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp)/'demo.sqlite3'
        import_release(db)
        manager = Manager(db)
        document = {
            'location': 'Surf Coffee Seasons, Москва',
            'timezone': 'Europe/Moscow',
            'source':'Синтетический выпуск D+2 2024–2025. Для каждой даты вызван Manager.calculate(day, "boosting_events"). История отражает закрытые учебные продажи и списания.',
            'release_id': manager.release,
            'method':'boosting_events',
            'method_name':METHODS['boosting_events'],
            'statuses':STATUS,
            'products':list(manager.products.values()),
            'days':[],
            'history':[],
        }
        # The normal data access path cuts off facts, open orders, and stock at D.
        # The model archive is selected by the exact issue timestamp and target.
        for day_index in range(28):
            cutoff = first + day * day_index
            # Observe exactly what the original rule returned before Manager renders
            # those three values at two decimal places. All dates remain point-in-time.
            captured = []
            def capture(d,life,stock,scheduled,expected):
                decision = recommend(d,life,stock,scheduled,expected)
                before = None
                if decision.quantity is not None:
                    lots = [ProjectedLot(lot.remaining,lot.expires_on) for lot in stock]
                    tomorrow = d + day
                    consume(lots,expected[0])
                    if scheduled.get(tomorrow):
                        lots.append(ProjectedLot(scheduled[tomorrow],tomorrow+(life-1)*day))
                    consume(lots,expected[1])
                    lots = close(lots,tomorrow)
                    shortage = consume(lots,expected[2])
                    assert abs(shortage-decision.unmet_target_morning) < 1e-10
                    before = sum(l.remaining for l in lots)
                captured.append((decision,before))
                return decision
            with patch.object(manager_module,'recommend',side_effect=capture):
                plan = manager.calculate(cutoff,'boosting_events')
            decisions=iter(captured)
            context=snapshot(cutoff.isoformat(),path=db,release_id=manager.release)
            events=[{k:event[k] for k in ('event_name','announced_date','start_date','end_date','major_event_flag','road_closure_flag','metro_exit_restriction_flag')} for event in context['events']]
            assert all(event['announced_date'] < cutoff.isoformat() for event in events)
            calendar={k:v for k,v in context['calendar'].items() if k not in ('release_id','source_row')}

            assert plan['as_of_at'][:10] == cutoff.isoformat()
            assert plan['target'] == cutoff + 2 * day and not plan['warning']
            rows = []
            for sku, item in plan['items'].items():
                row = {field:item[field] for field in fields}
                window = {k:None for k in ('shortage_before_delivery','need_after_receipt','need_next_morning','stock_before_receipt')}
                if row['status'] not in ('outside_scope','not_admitted'):
                    result, before = next(decisions)
                    assert (result.status,result.quantity) == (row['status'],row['recommended_order_qty'])
                    if result.quantity is not None:
                        window = dict(shortage_before_delivery=result.unmet_target_morning,need_after_receipt=result.unmet_target_afternoon,need_next_morning=result.unmet_following_morning,stock_before_receipt=before)
                row.update(window)
                row['projected_sales'] = {d.isoformat():v for d,v in item['projected_sales'].items()}
                row['stock_lots'] = [{'batch_id':lot['batch_id'],'expires_at':lot['expires_at'],'usable_qty':lot['usable_qty']} for lot in (item['stock'] or [])] if item['stock'] is not None else None
                row['incoming'] = [{'order_id':order['order_id'],'scheduled_receipt_at':order['scheduled_receipt_at'],'ordered_qty':order['ordered_qty']} for order in item['incoming']]
                assert all(lot['received_at'] <= plan['as_of_at'] for lot in item['stock'] or [])
                assert all(order['ordered_at'] <= plan['as_of_at'] for order in item['incoming'])
                rows.append(row)
                counts[row['status']] += 1
            assert next(decisions,None) is None
            assert len({r['sku_id'] for r in rows})==25
            document['days'].append({
                'date':cutoff.isoformat(), 'as_of_at':plan['as_of_at'],
                'target_date':plan['target'].isoformat(), 'receipt_at':item['receipt_if_ordered_at'],
                'run_id':plan['run_id'],'calendar':calendar,'events':events,'rows':rows,
            })
        observations, predictions, warning = manager.historical(first-27*day, last, method='boosting_events',simulation=False)
        assert not warning
        obs_fields = ('date','sku_id','sold_qty','wasted_qty','closing_stock_qty')
        document['history'] = [{k:row[k] for k in obs_fields} for row in observations]
    assert len(document['history']) == 55*25
    assert len(set((x['date'],x['sku_id']) for x in document['history']))==len(document['history'])
    control = next(row for row in document['days'][0]['rows'] if row['sku_id']=='SURF_004')
    assert control['recommended_order_qty'] == 4 and abs(control['forecast_sales_qty'] - 2.8251939397244787)<1e-10
    assert counts['zero_order'] == 37 and counts['recommended'] == 523
    past = [dict(date=r['target_date'],sku_id=r['sku_id'],forecast=r['forecast_sales_qty'],sold=r['sold_qty'],as_of=r['as_of_at']) for r in predictions]
    # The calibration file also contains individual operations. Export only
    # the aggregate counts and three product totals used in the public view.
    calibration = json.loads((outputs/'surf_merged_2024_2025_v3/baseline_v1/calibration_config.json').read_text(encoding='utf-8'))
    included = [r for r in calibration['source_rows'] if r[1]=='Списание' and r[5]=='Да']
    top = sorted((dict(name=p['product_name'],qty=p['source_waste_total']) for p in calibration['products'] if p['source_waste_total'] is not None),key=lambda p:(-p['qty'],p['name']))[:3]
    aggregate = dict(version=calibration['version'],rows=len(included),total=sum(r[3] for r in included),top=top)
    assert sum(p['source_waste_total'] or 0 for p in calibration['products'])==aggregate['total']
    write_json('planning.json',document)
    write_json('past.json',past)
    write_json('journal-summary.json',aggregate)
    print(f"Exported {len(document['days'])} planning days, {len(past)} closed predictions and an aggregate journal.")
if __name__ == '__main__': main()
