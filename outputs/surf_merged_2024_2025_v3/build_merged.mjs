import fs from 'node:fs/promises';
import path from 'node:path';
import {FileBlob,SpreadsheetFile} from '@oai/artifact-tool';
const out=path.resolve(process.argv[2]||path.dirname(new URL(import.meta.url).pathname));
const preview=path.resolve(process.argv[3]||path.join(out,'previews'));
await fs.mkdir(preview,{recursive:true});
const review=process.argv.includes('--review');
const wb=await SpreadsheetFile.importXlsx(await FileBlob.load(path.join(out,review?'Surf_Seasons_SYNTHETIC_2024_2025_v3_MERGED.xlsx':'inputs/workbook_before_merge.xlsx')));
if(review){
 for(const [sheetName,range] of [['Сравнение','K30:R48'],['Методика','A33:D37']]){
  const pic=await wb.render({sheetName,range,scale:1,format:'png'});
  await fs.writeFile(path.join(preview,`final_${sheetName}.png`),new Uint8Array(await pic.arrayBuffer()));
 }
 console.log('Reviewed final dependent views.');process.exit(0);
}
if(process.argv.includes('--before')){
 for(const [sheetName,range] of [['Сводка','B2:R49'],['Товары','A1:H11'],['Калибровка','A1:H8']]){
  const p=await wb.render({sheetName,range,scale:1,format:'png'});
  await fs.writeFile(path.join(preview,`before_${sheetName}.png`),new Uint8Array(await p.arrayBuffer()));
 }
 console.log((await wb.inspect({kind:'table',range:'Сводка!B5:H10',include:'values,formulas',tableMaxRows:6,tableMaxCols:7,maxChars:2000})).ndjson);
 process.exit(0);
}
const edit=JSON.parse(await fs.readFile(path.join(out,'edit_payload.json'),'utf8')),p=edit.payload;
const serial=s=>(Date.parse(s.slice(0,10)+'T00:00:00Z')-Date.UTC(1899,11,30))/86400000;
const col=n=>{let a='';while(n>0){n--;a=String.fromCharCode(65+n%26)+a;n=Math.floor(n/26);}return a;};
const dateCols={'Данные':[0],'ML_признаки':[0],'Партии':[2,3],'Surf_2026_источник':[0],'External_Factors':[0]};
for(const d of edit.tables){
 const s=wb.worksheets.getItem(d.sheet),t=s.tables.items.find(t=>t.name===d.table_name);t.delete();
 s.getRange(d.old_ref).clear({applyTo:'contents'});
 const rows=d.rows.map(r=>r.map((v,i)=>dateCols[d.sheet]?.includes(i)&&v?serial(v):v));
 const n=rows.length+1,m=d.headers.length,oldLast=Number(d.old_ref.match(/\d+$/)[0]);
 if(n<oldLast)s.getRange(`A${n+1}:${col(m)}${oldLast}`).clear({applyTo:'all'});
 s.getRangeByIndexes(0,0,1,m).values=[d.headers];
 s.getRangeByIndexes(1,0,rows.length,m).values=rows;
 // Finalize visible headers BEFORE creating table metadata (Excel compatibility).
 const nt=s.tables.add(`A1:${col(m)}${n}`,true,d.table_name);nt.style=d.style;nt.showFilterButton=true;
 s.getRangeByIndexes(0,0,1,m).format={fill:'#233C3B',font:{name:'Arial',size:10,bold:true,color:'#FFFFFF'},wrapText:true,horizontalAlignment:'center',verticalAlignment:'center',rowHeight:d.sheet==='Калибровка'?48:38};
 for(const c of dateCols[d.sheet]||[])s.getRangeByIndexes(1,c,rows.length,1).setNumberFormat('yyyy-mm-dd');
 if(d.sheet==='Товары'){
  s.getRange(`I1:I${n}`).format.columnWidth=35;
  s.getRange(`I2:I${n}`).format={font:{name:'Arial',size:10},verticalAlignment:'center',wrapText:true};
 }
 if(d.sheet==='Методика'){s.getRange(`A2:D${n}`).format.wrapText=true;s.getRange(`A2:D${n}`).format.rowHeight=68;}
}
const last=p.main.length+1,oldLast=25586,summary=wb.worksheets.getItem('Сводка');
for(const name of ['Сводка','Сравнение']){
 const s=wb.worksheets.getItem(name),range=s.getRange(name==='Сводка'?'B5:H48':'B5:J38'),a=range.formulas;
 for(let r=0;r<a.length;r++)for(let c=0;c<a[r].length;c++)if(a[r][c])s.getCell(r+4,c+1).formulas=[[a[r][c].replaceAll(`$${oldLast}`,`$${last}`).replaceAll(`L2:L${oldLast}`,`L2:L${last}`).replaceAll(`M2:M${oldLast}`,`M2:M${last}`)]];
}
summary.getRange('B3').values=[['СИНТЕТИЧЕСКИЙ ДАТАСЕТ v3. 01.01.2024–31.12.2025']];
summary.getRange('B4').values=[['Москва, ул. Охотный Ряд, 2. Внешние факторы сохранены; ассортимент и калибровка обновлены.']];
summary.getRange('B10').values=[['731 день, 25 SKU, 18 275 строк. Названия объединены; калибровка пересчитана.']];
summary.getRange('B42:F48').clear({applyTo:'contents'});
const cats=[...new Set(p.cfg.products.map(x=>x.category))],amount=c=>`'Данные'!$${c}$2:$${c}$${last}`;
for(let i=0;i<cats.length;i++){
 const r=42+i;summary.getRange(`B${r}`).values=[[cats[i]]];summary.getRange(`C${r}:F${r}`).formulas=[[`=SUMIFS(${amount('E')},${amount('D')},B${r})`,`=SUMIFS(${amount('F')},${amount('D')},B${r})`,`=SUMIFS(${amount('G')},${amount('D')},B${r})`,`=E${r}/C${r}`]];
}
summary.charts.deleteAll();
const trend=summary.charts.add('line',[summary.getRange('B12:B36'),summary.getRange('D12:D36'),summary.getRange('E12:E36')]);trend.title='Синтетические продажи и списания, шт./месяц';trend.setPosition('J12','R29');trend.titleTextStyle.typeface='Arial';trend.titleTextStyle.fontSize=13;trend.legend={position:'bottom',textStyle:{typeface:'Arial',fontSize:10}};trend.xAxis={axisType:'textAxis',textStyle:{typeface:'Arial',fontSize:9}};trend.yAxis={numberFormatCode:'#,##0',numberFormatSourceLinked:false,textStyle:{typeface:'Arial',fontSize:10}};trend.series.items[0].line={fill:'#233C3B',width:2,style:'solid'};trend.series.items[1].line={fill:'#BC5E48',width:2,style:'solid'};
const bar=summary.charts.add('bar',[summary.getRange('B41:B47'),summary.getRange('D41:D47')]);bar.title='Продажи по категориям, шт.';bar.setPosition('J32','R48');bar.hasLegend=false;bar.series.items[0].fill='#233C3B';bar.titleTextStyle.typeface='Arial';bar.titleTextStyle.fontSize=13;bar.xAxis={axisType:'textAxis',textStyle:{typeface:'Arial',fontSize:9}};bar.yAxis={numberFormatCode:'#,##0',numberFormatSourceLinked:false,textStyle:{typeface:'Arial',fontSize:10}};
const compare=wb.worksheets.getItem('Сравнение');compare.getRange('B2').values=[['Объединённый ассортимент: базовый сценарий и внешние факторы']];
compare.getRange('C14:D14').values=[['Продажи базы v3','Продажи с факторами']];
compare.getRange('F14:G14').values=[['Списания базы v3','Списания с факторами']];
const labels={baseline_v1:'v3: база без внешних факторов',updated_fixed_receipts:'v3: погода и события',weather_only:'Только погода',events_only:'Только события',local_visitor_only:'Только состав посетителей'};
p.comparison.forEach((s,i)=>compare.getRange(`B${i+6}:J${i+6}`).values=[[labels[s.scenario],s.ordered,s.sold,s.wasted,s.closing,s.potential_demand,s.lost_sales,s.waste_rate,s.lost_demand_rate]]);
compare.getRange('C7:J7').formulas=[[`=SUM(${amount('E')})`,`=SUM(${amount('F')})`,`=SUM(${amount('G')})`,`=SUMIFS(${amount('H')},${amount('A')},DATE(2025,12,31))`,`=SUM('ML_признаки'!L2:L${last})`,`=SUM('ML_признаки'!M2:M${last})`,'=E7/C7','=H7/G7']];
for(let i=0;i<24;i++){
 const ds=`${2024+Math.floor(i/12)}-${String(i%12+1).padStart(2,'0')}`,rows=p.daily.filter(x=>x.date.startsWith(ds)),r=15+i;
 compare.getRange(`C${r}`).values=[[rows.reduce((s,x)=>s+x.baseline_sold,0)]];compare.getRange(`F${r}`).values=[[rows.reduce((s,x)=>s+x.baseline_waste,0)]];
}
compare.getRange('B41').values=[['База v3 откалибрована после объединения. Поставки одинаковы во всех сценариях v3.']];
compare.charts.deleteAll();
const pairChart=(title,r1,r2,start,end)=>{
 const c=compare.charts.add('line',[compare.getRange('B14:B38'),compare.getRange(r1),compare.getRange(r2)]);
 c.title=title;c.setPosition(start,end);c.titleTextStyle.typeface='Arial';c.titleTextStyle.fontSize=13;
 c.legend={position:'bottom',textStyle:{typeface:'Arial',fontSize:10}};c.xAxis={axisType:'textAxis',textStyle:{typeface:'Arial',fontSize:9}};
 c.yAxis={numberFormatCode:'#,##0',numberFormatSourceLinked:false,textStyle:{typeface:'Arial',fontSize:10}};
 c.series.items[0].line={fill:'#8B9294',style:'dashed',width:2};c.series.items[1].line={fill:'#233C3B',style:'solid',width:2};
};
pairChart('Продажи: база v3 и внешние факторы','C14:C38','D14:D38','K14','R29');
pairChart('Списания: база v3 и внешние факторы','F14:F38','G14:G38','K31','R47');
compare.getRange('B44:H49').clear({applyTo:'contents'});
compare.getRange('B43:H43').values=[['Версия до / после объединения','SKU','Строк','Приход, шт.','Продано, шт.','Списано, шт.','Остаток, шт.']];
compare.getRange('B43:H43').format={fill:'#233C3B',font:{name:'Arial',size:10,bold:true,color:'#FFFFFF'},wrapText:true,rowHeight:36,horizontalAlignment:'center',verticalAlignment:'center'};
const versionLabels={'v2_1_36_SKU':'v2.1: до объединения','v2_2_35_SKU_no_pasta':'v2.2: без пасты','v3_25_SKU':'v3: после объединения'};
compare.getRange('B44:H46').values=p.version_comparison.map(x=>[versionLabels[x.version],x.skus,x.rows,x.ordered,x.sold,x.wasted,x.closing]);
compare.getRange('C44:H46').setNumberFormat('#,##0');
wb.recalculate();
const scan=await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:30},maxChars:2000});await fs.writeFile(path.join(preview,'formula_errors.ndjson'),scan.ndjson);
const top=await wb.inspect({kind:'table',range:'Сводка!B5:H8',include:'values,formulas',tableMaxRows:4,tableMaxCols:7,maxChars:2500});await fs.writeFile(path.join(preview,'summary.ndjson'),top.ndjson);console.log(top.ndjson);
const views={'Сводка':['B2:R49'],'Данные':['A1:H8'],'Товары':['A1:I8','A13:I20'],'ML_признаки':['A1:M6'],'Партии':['A1:I6'],'Калибровка':['A1:H8','I1:P5'],'Surf_2026_источник':['A1:I6'],'Отбор_источника':['A133:G141'],'Методика':['A2:D7','A12:D16','A33:D36'],'External_Factors':['AG1:AK6'],'Чувствительность':['A1:K6'],'Сравнение':['B2:R46']};
for(const [sheetName,ranges] of Object.entries(views))for(let i=0;i<ranges.length;i++){
 const pic=await wb.render({sheetName,range:ranges[i],scale:1,format:'png'});await fs.writeFile(path.join(preview,`${sheetName}_${i}.png`),new Uint8Array(await pic.arrayBuffer()));
}
const result=await SpreadsheetFile.exportXlsx(wb);await result.save(path.join(out,'Surf_Seasons_SYNTHETIC_2024_2025_v3_MERGED.xlsx'));
console.log('Exported merged SKU v3.');
