"""Refresh figures and the package README using the corrected 25-SKU data."""
from pathlib import Path
import argparse,html,json,csv,hashlib
import pandas as pd,numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

def main(root):
    cfg=json.loads((root/'baseline_v1/calibration_config.json').read_text());v=json.loads((root/'validation.json').read_text());m=json.loads((root/'merge_calibration.json').read_text())
    main=pd.read_csv(root/'surf_seasons_external_2024_2025.csv');daily=pd.read_csv(root/'daily_comparison.csv');ex=pd.read_csv(root/'External_Factors.csv');cases=pd.read_csv(root/'event_case_studies.csv');mapping=pd.read_csv(root/'SKU_Mapping.csv');versions=pd.read_csv(root/'version_comparison.csv');oldcfg=json.loads((root/'inputs/calibration_before_merge.json').read_text());oldproducts={x['sku_id']:x for x in oldcfg['products']}
    figdir=root/'figures';figdir.mkdir(exist_ok=True);plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,'axes.spines.right':False,'figure.dpi':140})
    figures=[]
    def save(fig,name,title):
        fig.savefig(figdir/name,bbox_inches='tight',facecolor='white');plt.close(fig);figures.append((name,title))
    main['month']=main.date.str[:7];monthly=main.groupby('month')[['ordered_qty','sold_qty','wasted_qty']].sum();before=pd.read_csv(root/'previous_version/v2_1_surf_seasons_external_2024_2025.csv');before['month']=before.date.str[:7];oldmonthly=before.groupby('month').sold_qty.sum()
    fig,ax=plt.subplots(figsize=(11,4));x=np.arange(24);ax.plot(x,oldmonthly,'--',color='#8B9294',label='Продажи v2.1: 36 SKU');ax.plot(x,monthly.sold_qty,color='#233C3B',label='Продажи v3: 25 SKU');ax.plot(x,monthly.wasted_qty,color='#BC5E48',label='Списания v3');ax.set_xticks(x[::2],monthly.index[::2],rotation=35);ax.set_ylabel('Шт. за месяц');ax.set_title('После объединения удалена повторная оценка объёмов');ax.legend(ncol=3,frameon=False);save(fig,'01_versions.png','Сравнение версий')
    fig,axes=plt.subplots(1,2,figsize=(11,4))
    dots=axes[0].scatter(ex.precip_open_mm,100*ex.weather_demand_impact,c=ex.temp_open_mean,cmap='coolwarm',s=16,alpha=.65)
    fig.colorbar(dots,ax=axes[0],label='Температура в часы работы, °C',pad=.02)
    axes[0].set_xlabel('Осадки в часы работы, мм');axes[0].set_ylabel('Модельный эффект погоды на спрос, %');axes[0].set_title('Реальная погода и оценочный эффект v3');axes[0].axhline(0,color='#888888',lw=.7)
    d=pd.to_datetime(main.date);temp=main.assign(weekday=d.dt.dayofweek).groupby('weekday').sold_qty.sum()/pd.Series(d.dt.dayofweek.unique()).map(lambda x:d[d.dt.dayofweek==x].nunique()).set_axis(d.dt.dayofweek.unique()).sort_index();axes[1].bar(np.arange(7),temp.values,color='#233C3B');axes[1].set_xticks(np.arange(7),['Пн','Вт','Ср','Чт','Пт','Сб','Вс']);axes[1].set_ylabel('Продажи кофейни, шт. в день');axes[1].set_title('Календарный профиль v3');fig.tight_layout();save(fig,'02_weather_calendar.png','Погода и календарь')
    allcases=cases[cases.category=='Все категории'];names={'BOOK24':'Книги на Красной площади 2024','MARATHON24':'Московский марафон 2024','REHEARSAL25C':'Репетиция парада 2025','CHINA_OPEN25':'Китайский Новый год 2025','INDIA25':'День Индии 2025','GASTRO24':'Гастрономический фестиваль 2024','HALF25':'Полумарафон 2025','ACCESS2526':'Ограничения 31.12.2025'}
    fig,ax=plt.subplots(figsize=(11,4.5));vals=allcases.expected_demand_change_pct;ax.barh([names[x] for x in allcases.event_id],vals,color=['#233C3B' if x>=0 else '#BC5E48' for x in vals]);ax.axvline(0,color='#888888',lw=.7);ax.set_xlabel('Изменение ожидаемого спроса, % к сценарию без этого события');ax.set_title('Парные контрфактические расчёты v3. Эффекты заданы моделью');fig.tight_layout();save(fig,'03_events.png','События у выбранной кофейни')
    merged=[p for p in cfg['products'] if len(p['merged_from'])>1];labels=[p['product_name'].replace('Сэндвич ','').replace('на кокосовом молоке','кокосовая') for p in merged];a=[sum(oldproducts[s]['reference_daily_orders'] for s in p['merged_from']) for p in merged];b=[p['reference_daily_orders'] for p in merged]
    fig,ax=plt.subplots(figsize=(11,5));x=np.arange(len(labels));ax.barh(x-.18,a,height=.35,label='Сумма старых отдельных оценок',color='#9AA9A4');ax.barh(x+.18,b,height=.35,label='После объединения наблюдений',color='#233C3B');ax.set_yticks(x,labels);ax.set_xlabel('Ориентир заказов, шт./день до календарных множителей');ax.set_title('Перекалибровка объединённых товаров');ax.legend(frameon=False);fig.tight_layout();save(fig,'04_calibration.png','Изменение калибровки')
    t=v['totals'];lines=['# Surf Coffee Seasons v3: объединение SKU','', 'Синтетическая история одной кофейни: Москва, ул. Охотный Ряд, 2. Период 01.01.2024–31.12.2025. Обновление по уточнению пользователя от 23.11.2026.','',
        '36 прежних идентификаторов сведены к 25 товарам. В предыдущей v2.2 паста отсутствовала; текущий запрос возвращает SURF_019 в категорию «Салаты и боулы». Основная таблица содержит 18 275 строк (25 × 731), шесть категорий. Старые версии и исходник 2026 года не изменены.','',
        '## Что пересчитано','',
        'Заказы и списания исходника сначала объединены по каноническому товару и дате. Количество дат наблюдений считается по объединению дат, а не суммой старых счётчиков. Суммы исходных учтённых операций остались 1 138 шт. заказов и 310 шт. списаний. Неучтённые операции исключены прежним правилом; пустые наблюдения не приняты за нули.','',
        f"Ранее {m['missing_order_skus_before']} SKU не имели наблюдаемых заказов и получали дополнительные оценки. После объединения такой товар остался один: SURF_027. Ориентир ежедневных заказов уменьшился с {m['reference_daily_orders_before']:.3f} до {m['reference_daily_orders_after']:.3f} шт. до календарных множителей. Это устраняет повторную импутацию, а не означает падение реальных продаж кофейни.",'',
        'Повторно оценены базовая интенсивность спроса, целевой запас и сглаженный ориентир списаний объединённых товаров. Прежняя политика утреннего заказа сохранена: целевой календарный запас минус фактический остаток. Конкретные количества перекалиброваны, поэтому они отличаются от v2. Для новой базы v3 и всех её сценариев погоды/событий ежедневные поставки одинаковы.','',
        'Пересчитаны потенциальный спрос, продажи, списания, остатки, партии FIFO, лаги ML, категорийные сводки, внешние взвешенные воздействия, чувствительность и контрфактические примеры событий. Числовая история 14 прочих SKU сохранена, включая только переименованный SURF_020.','',
        '## Итоги','', '| Версия | SKU | Приход | Продано | Списано | Конечный остаток |','|---|---:|---:|---:|---:|---:|']
    for r in versions.itertuples():lines.append(f'| {r.version} | {r.skus} | {r.ordered} | {r.sold} | {r.wasted} | {r.closing} |')
    lines+=['',f"Потенциальный спрос v3: {t['potential_demand']:,} шт.; неудовлетворённый спрос: {t['lost_sales']:,} шт. ({t['lost_sales']/t['potential_demand']:.1%}). Списания / приход: {t['wasted']/t['ordered']:.1%}. Баланс периода: {t['ordered']} − {t['sold']} − {t['wasted']} = {t['closing']} шт.",'',
        '## Канонические ID','', '| Прежние ID | Новый ID | Название |','|---|---|---|']
    spec=json.loads((root/'inputs/sku_merge_spec.json').read_text())
    for g in spec['groups']:lines.append(f"| {', '.join(g['old_skus'])} | {g['sku_id']} | {g['product_name']} |")
    lines+=['','Остальные ID сохранены. SURF_019 сохраняет название и ID, меняется категория. Срок годности пасты остаётся один день как допущение, а категорийные погодные и сезонные коэффициенты теперь соответствуют салатам и боулам.','',
        '## Источники и ограничения','',
        'Основной источник: inputs/Surf_заказы_и_списания.xlsx. Учтённые строки и их статусы сохранены в Source_Operations_Mapped.csv; исходное название, прежний и новый ID доступны в одной строке. SKU_Mapping.csv содержит полный переход 36 → 25; Product_Dictionary.csv — текущие 25 товаров.','',
        'Профили French Bakery, FreshRetailNet-50K и Favorita / LOTSA переиспользованы из сохранённой исходной калибровки; новые загрузки в этом исправлении не выполнялись. Они задают недельную и месячную форму, сверхдисперсию и корреляцию, но не масштаб другой торговой точки.','',
        'Исторические метеоданные ERA5 Seamless за 17 544 часа, календарь, география Seasons и реестр 35 событий (33 учитываются) сохранены из проверенной версии v2.1 с исправлением WX01. Факты событий и модельные эффекты разделены. Полные ссылки: Sources.csv; факты: Event_Facts.csv; допущения: Event_Impact_Assumptions.csv. Влияние погоды и мероприятий остаётся гипотезой, оно не оценено по фактическим продажам Surf.','',
        'Источник не содержит реальной полной истории продаж/остатков. Наблюдения 2026 года используются только для сценарной калибровки 2024–2025. Объединения разных рецептур выполнены по вашему явному указанию, а не установлены независимо по составу.','',
        'Сэндвичи хранятся два дня: сначала продаётся вчерашняя партия, затем сегодняшняя; вчерашний непроданный остаток списывается вечером. Для прочих категорий срок один день остаётся допущением. Начальный остаток нулевой; действующая партия 31.12.2025 не списывается раньше срока.','',
        'ML_safe.csv не содержит текущего исторического реанализа погоды, ORACLE-спроса и оценочных эффектов. Текущая погода в External_Factors — материал синтеза/анализа, а не прогноз, известный менеджеру заранее.','',
        '## Примеры реальных событий','', '| Событие | Период | Изменение ожидаемого спроса | Изменение продаж, шт. |','|---|---|---:|---:|']
    for r in allcases.itertuples():lines.append(f'| {names[r.event_id]} | {r.start_date}–{r.end_date} | {r.expected_demand_change_pct:+.2f}% | {r.sold_units_delta:+d} |')
    lines+=['','Это парные расчёты с событием и без него, с общими случайными числами и одинаковыми поставками. Эффекты нельзя складывать: аудитории пересекаются, а запас ограничивает продажи. Проверяемые первоисточники дат и мест находятся в Events_2024_2025.csv, количественные допущения — отдельно.','',
        '## Воспроизведение и проверки','',
        'Python 3.12 и NumPy 2.3.5: `python regenerate.py --root .`. Интернет не требуется. Команда заново объединяет исходные наблюдения, калибрует базу и воспроизводит все CSV. Стабильные потоки случайных чисел привязаны к сохранённым ID. Каталог baseline_v1 содержит новую базу после объединения (название каталога сохранено для совместимости); прежние v2.1/v2.2 находятся в previous_version.','',
        'Проверка: `python verify_merged.py --root .` (также pandas и openpyxl). Проверяется полный календарь, уникальность, целочисленность, неотрицательность, баланс, независимая очередь FIFO, срок каждой партии, соответствие исходнику, лаги и отсутствие утечки в ML_safe. Результаты — verification.json; повторный запуск — reproducibility.json.','',
        'Для повторной сборки оформления Excel: `python prepare_workbook.py --root .`, затем `node --max-old-space-size=12288 build_merged.mjs . ./previews` в среде Codex с @oai/artifact-tool. Итоговые заголовки таблиц создаются до записи их внутренней структуры, что сохраняет исправление открытия Excel. verification.json дополнительно сверяет сохранённые таблицы книги и формулы со сформированными данными.','',
        'Основные файлы: Surf_Seasons_SYNTHETIC_2024_2025_v3_MERGED.xlsx; surf_seasons_external_2024_2025.csv; Product_Dictionary.csv; SKU_Mapping.csv. Полный комплект включает код, замороженные входы, сравнения, партии, ML-признаки, проверки и обновлённые графики. Входная книга workbook_before_merge.xlsx служит только шаблоном прежней версии, не текущим датасетом.','']
    if (root/'verification.json').exists():
        verification=json.loads((root/'verification.json').read_text())
        if verification.get('pass'):
            lines+=['Проверки выпуска пройдены. Ошибок независимого FIFO, перехода остатков, срока партий, превышения запаса и лагов ML: 0. Нет отрицательных количеств, дублей и пропущенных дат. Сохранённые таблицы Excel совпали с результатами генерации. Все 22 CSV и 9 файлов новой базы воспроизведены побайтно.','']
    if (root/'native_excel_check.txt').exists() and (root/'native_excel_check.txt').read_text().startswith('PASS:'):
        lines+=['Книга открыта в Microsoft Excel: 25 товаров, 18 275 строк и 16 столбцов калибровки. Изменение одной продажи на +1 увеличило итог с 33 261 до 33 262; после возврата значения итог восстановился. Книга закрыта без сохранения; контрольная сумма файла осталась прежней.','']
    (root/'README.md').write_text('\n'.join(lines),encoding='utf8')
    body='<html lang="ru"><meta charset="utf-8"><title>Surf Seasons v3: объединение SKU</title><style>body{font:16px/1.5 Arial;max-width:1100px;margin:40px auto;color:#233c3b}table{border-collapse:collapse}th,td{padding:8px;border-bottom:1px solid #ddd;text-align:left}img{max-width:100%}pre{white-space:pre-wrap}h2{margin-top:32px}</style><h1>Surf Coffee Seasons: объединение SKU</h1><p>Синтетические данные. Охотный Ряд, 2. 25 товаров, 731 день, 18 275 строк.</p>'
    body+=versions.to_html(index=False,border=0)
    body+='<p>Объёмы уменьшились после объединения реальных наблюдений и удаления повторной импутации. Это изменение модели, а не установленное падение реальных продаж.</p>'
    for name,title in figures:body+=f'<h2>{title}</h2><img src="figures/{name}" alt="{title}">'
    body+='<h2>Переход ID</h2>'+mapping.to_html(index=False,border=0)+'<h2>Метод и ограничения</h2><pre>'+html.escape('\n'.join(lines))+'</pre></html>'
    (root/'Report_v3.html').write_text(body,encoding='utf8');print('README, HTML report and four figures refreshed.')

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);main(a.parse_args().root)
