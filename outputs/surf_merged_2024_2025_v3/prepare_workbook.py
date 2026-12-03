"""Build an edit payload; read existing Excel structure without modifying it."""
from pathlib import Path
import json,argparse
import openpyxl

def main(out):
    p=json.loads((out/'workbook_payload.json').read_text());base=json.loads((out/'baseline_v1/workbook_data.json').read_text())
    wb=openpyxl.load_workbook(out/'inputs/workbook_before_merge.xlsx',data_only=False)
    tables=[]
    def original_rows(name):
        s=wb[name];t=next(iter(s.tables.values()));return [[c.value for c in row] for row in s[t.ref][1:]]
    def add(name,rows,headers=None):
        s=wb[name];t=next(iter(s.tables.values()));headers=headers or [c.value for c in s[t.ref][0]]
        tables.append(dict(sheet=name,table_name=t.name,old_ref=t.ref,style=t.tableStyleInfo.name,headers=headers,rows=rows))
    for sn,key in [('Данные','main'),('ML_признаки','features'),('Партии','batches'),('External_Factors','external')]:
        rows=p[key];headers=list(rows[0]);add(sn,[[r[k] for k in headers] for r in rows],headers)
    products=[]
    for x in p['cfg']['products']:
        products.append([x['sku_id'],x['product_name'],x['category'],x['shelf_life_days'],'шт','Да' if x['source_order_total'] is not None else 'Нет — параметр дополнен','Да' if x['source_waste_total'] is not None else 'Нет — не считать нулём',x['shelf_life_basis'],'; '.join(x['merged_from'])])
    add('Товары',products,[c.value for c in wb['Товары'][1]][:8]+['Объединённые SKU'])
    calibration=base['calibration']
    for row in calibration:
        rr=[r for r in p['main'] if r['sku_id']==row[0]];row[11]=sum(r['wasted_qty'] for r in rr)/sum(r['ordered_qty'] for r in rr);row[12]=sum(r['sold_qty'] for r in rr)/731
    h=base['calibration_headers'];h[10]='Ориентир списаний базы v3';h[11]='Списания v3 / приход';h[12]='Продажи v3 / день';h[13]='Базовый параметр спроса v3'
    add('Калибровка',calibration,h)
    add('Surf_2026_источник',p['cfg']['source_rows']);add('Отбор_источника',p['cfg']['scope_rows'])
    add('Чувствительность',[[x[k] for k in ['scenario','coefficient_scale','unknown_restriction_end_hour','ordered','sold','wasted','closing','potential_demand','lost_sales','waste_rate','lost_demand_rate']] for x in p['sensitivity']])
    method=original_rows('Методика')
    replacements={
        'История 2024–2025':'Синтетическая версия 3.0: 25 объединённых SKU, 731 день. Погодное исправление WX01 и корректные заголовки таблиц Excel сохранены.',
        'Отбор строк':'Исходник 2026 сохранён без изменений. В модели 25 SKU и 38 исходных названий; учтено 1 138 шт. заказов и 310 шт. списаний.',
        'Два объединения':'Позиции объединены по явному уточнению пользователя 23.11.2026. Перечень прежних ID хранится в «Товары», полный переход — в SKU_Mapping.csv.',
        'Seed и версия':'Версия 3.0; seed=20261115. Для каждого канонического SKU сохранён поток случайных чисел его исходного ID. Прочие SKU не перенумерованы.',
        'Заказы':'Сохранено правило утреннего пополнения до календарного целевого запаса минус остаток. После объединения объёмы перекалиброваны. Внешние факторы применяются при неизменных ежедневных поставках новой базы v3.',
        'Движение партий':f"Независимый FIFO-пересчёт {len(p['batches'])} партий. Проверены сроки годности, переходы остатков, отсутствие дублей и полный календарь.",
        'Прошлая калибровка':'Наблюдения исходника объединены до оценки параметров. Калибруется база v3; после добавления погоды и событий доля списаний повторно не подгоняется.',
        'Ассортимент':'Текущее уточнение заменяет прежнее исключение SURF_019. Паста птитим с курицей и вешенками входит в «Салаты и боулы», срок 1 день как прежнее допущение.'}
    for row in method:
        if row[1] in replacements:row[2]=replacements[row[1]]
        if row[1]=='Два объединения':row[1]='Объединение SKU';row[3]='Текущее уточнение пользователя 23.11.2026'
        if row[1]=='Seed и версия':row[3]='regenerate.py; baseline_v1/generate_surf.py; update_surf.py'
        if row[1]=='Ассортимент':row[0]='v3'
        if row[1]=='Движение партий':row[3]='validation.json; verification.json'
        if row[0]=='Допущение':
            idx=int(row[1])-1
            if idx<len(p['cfg']['assumptions']):row[2]=p['cfg']['assumptions'][idx]
    method.append(['v3','Калибровка объединений','Суммируются только учтённые исходные операции по товару и дате. Дни наблюдений считаются по объединению дат. Повторная импутация алиасов удалена; пропуски не превращаются в нули.','merge_calibration.json; Source_Operations_Mapped.csv'])
    add('Методика',method)
    (out/'edit_payload.json').write_text(json.dumps(dict(tables=tables,payload=p),ensure_ascii=False,allow_nan=False))
    print('Prepared',len(tables),'affected tables.')

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);main(a.parse_args().root)
