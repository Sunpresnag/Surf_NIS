"""Build the complete static app from the bundled public snapshots."""
import argparse
import base64
from collections import Counter
import csv
from html.parser import HTMLParser
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
SOURCE_LINKS = {
    'https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K',
    'https://creativecommons.org/licenses/by/4.0/',
}

class MarkupCheck(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = Counter()
        self.remote = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if 'id' in attrs:
            self.ids[attrs['id']] += 1
        for key in ('href','src','action'):
            value = attrs.get(key,'')
            if tag == 'a' and key == 'href' and value in SOURCE_LINKS:
                continue
            if value.startswith(('https://','http://','//','file:')):
                self.remote.append(value)

def resource(name):
    return (HERE/'src'/name).read_text(encoding='utf-8')

def json_script(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('<','\\u003c')

def load_minmax(planning):
    report = HERE.parents[1] / 'outputs' / 'surf_seasons_d2_procurement_minmax' / 'summary.json'
    result = json.loads(report.read_text(encoding='utf-8'))
    comparison = result['comparison']
    if comparison['potential_demand_qty'] != result['baseline']['potential_demand_qty']:
        raise ValueError('Min–Max and calendar demand differ')
    if comparison['sold_qty'] + comparison['unmet_demand_qty'] != comparison['potential_demand_qty']:
        raise ValueError('Min–Max sales and unmet demand do not balance')
    catalog = {row['sku_id'] for row in planning['products']}
    limits = result['limits']
    if len(limits) != 20 or len({row['sku_id'] for row in limits}) != 20:
        raise ValueError('Expected one Min–Max threshold pair for each of the 20 core products')
    for row in limits:
        if row['sku_id'] not in catalog or not 1 <= row['min_stock'] < row['max_stock']:
            raise ValueError('Invalid Min–Max threshold pair')
    return result

def load_external_study():
    dataset = HERE.parents[1] / 'outputs' / 'surf_seasons_enriched'
    with (dataset/'forecast_metrics.csv').open(encoding='utf-8-sig', newline='') as stream:
        forecast = [
            {'group': r['group'], 'method': r['method'], 'n': int(r['n']),
             'mae': float(r['mae']) if int(r['n']) else None}
            for r in csv.DictReader(stream)
        ]
    with (dataset/'procurement_summary.csv').open(encoding='utf-8-sig', newline='') as stream:
        policies = [
            {'delivery_scenario': r['delivery_scenario'], 'demand_variant': r['demand_variant'], 'policy': r['policy'],
             'unmet_share': float(r['unmet_share']), 'waste_qty': int(r['waste_qty'])}
            for r in csv.DictReader(stream)
        ]
    meta = json.loads((dataset/'forecast_metrics.json').read_text(encoding='utf-8'))
    return {
        'series': meta['coverage']['series'],
        'start': meta['protocol']['test_start'], 'end': meta['protocol']['test_end'],
        'forecast': forecast, 'procurement': policies,
        'sales': (dataset/'demo-sales.csv').read_text(encoding='utf-8-sig'),
        'actuals': (dataset/'demo-actuals.csv').read_text(encoding='utf-8-sig'),
    }

def assemble():
    data = HERE/'data'
    planning = json.loads((data/'planning.json').read_text(encoding='utf-8'))
    past = json.loads((data/'past.json').read_text(encoding='utf-8'))
    summary = json.loads((data/'journal-summary.json').read_text(encoding='utf-8'))
    assert set(summary)=={'version','total','rows','top'}
    assert len(summary['top'])<=3 and all(set(row)=={'name','qty'} for row in summary['top'])
    assert len(planning['days'])==28 and len(planning['products'])==25
    assert {r['sku_id'] for r in planning['products']}=={r['sku_id'] for r in planning['history']}
    assert all(r['date']>=r['as_of'][:10] for r in past)
    values = {
        'JOURNAL':json_script(summary),'PLANNING':json_script(planning),'PAST':json_script(past),
        'MINMAX':json_script(load_minmax(planning)),
        'EXTERNALDATA':json_script(load_external_study()), 'EXTERNAL':resource('external-study.html'),
        'SALESEXAMPLE':json_script((data/'sales-forecast-example.csv').read_text(encoding='utf-8-sig')),
        'HISTORYEXAMPLES':json_script([
            {'name': name, 'raw': (data/name).read_text(encoding='utf-8-sig'), 'archive_demo': name.startswith('history-')}
            for name in ('history-orders-example.csv','history-actuals-example.csv','forecast-actuals-example.csv')
        ]),
        'FONT':base64.b64encode((HERE/'assets/golos-text.woff2').read_bytes()).decode('ascii'),
        'OFL':(HERE/'assets/OFL.txt').read_text(encoding='utf-8'),
        'SCREENCSS':resource('screen.css'),'ICONS':resource('icons.html'),
        'DETAILCSS':resource('product-detail.css'),'DETAILJS':resource('product-detail.js'),
        'RESULTS':resource('results.html'),'OWN':resource('sales-import.html'),
        'SOURCE':resource('sources.html'),'MAINJS':resource('main.js'),
        'HISTORYDATA':resource('history-data.js'),'HISTORY':resource('history.html'),
    }
    template = resource('screen.html')
    rendered = re.sub(r'\[\[([A-Z]+)\]\]',lambda match:values[match[1]],template)
    if '[[' in rendered and re.search(r'\[\[[A-Z]+\]\]',rendered):
        raise ValueError('Unresolved template token')
    doc = MarkupCheck()
    doc.feed(rendered)
    duplicate = [name for name,n in doc.ids.items() if n>1]
    if duplicate or doc.remote:
        raise ValueError(f'Unexpected duplicate element IDs or external links: {duplicate} {doc.remote}')
    return rendered.encode('utf-8')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=HERE/'index.html')
    parser.add_argument('--check',action='store_true',help='Check the committed HTML without modifying it')
    args=parser.parse_args()
    rendered=assemble()
    if args.check:
        if not args.output.is_file() or args.output.read_bytes()!=rendered:
            parser.exit(1,'index.html is stale. Run build.py.\n')
        print('Current static build matches source data and templates.')
    else:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_bytes(rendered)
        print(f'Built {args.output.name}, {len(rendered):,} bytes')

if __name__=='__main__':
    main()
