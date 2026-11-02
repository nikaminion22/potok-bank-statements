import fs from 'node:fs/promises';
import {Workbook, SpreadsheetFile} from '@oai/artifact-tool';

const [source, destination, previews] = process.argv.slice(2);
const data = JSON.parse(await fs.readFile(source, 'utf8'));
const workbook = Workbook.create();
let tableIndex = 0;
const safe = value => typeof value === 'string' && /^[=+@-]/.test(value) ? "'" + value : value;
function sheet(name, title, headers, rows, widths) {
  const s = workbook.worksheets.add(name);
  s.showGridLines = false;
  s.getRange('A2').values = [[safe(title)]];
  s.getRange('A2').format.font = {name:'Arial',size:15,bold:true,color:'#18332F'};
  s.getRangeByIndexes(4,0,1,headers.length).values=[headers];
  if(rows.length) s.getRangeByIndexes(5,0,rows.length,headers.length).values=rows.map(r=>r.map(safe));
  const all=s.getRangeByIndexes(4,0,Math.max(rows.length+1,2),headers.length);
  all.format.font={name:'Arial',size:10,color:'#243B36'};
  all.format.rowHeight=26;
  all.format.verticalAlignment='center';
  const h=s.getRangeByIndexes(4,0,1,headers.length);
  h.format.fill='#224D45';h.format.font={name:'Arial',size:10,bold:true,color:'#FFFFFF'};
  h.format.horizontalAlignment='center';h.format.rowHeight=34;h.format.wrapText=true;
  widths.forEach((w,i)=>s.getRangeByIndexes(0,i,Math.max(rows.length+5,8),1).format.columnWidth=w);
  if(rows.length) { const table=s.tables.add(`A5:${String.fromCharCode(64+headers.length)}${rows.length+5}`, true, 'Table'+(++tableIndex)); table.style='TableStyleLight9'; }
  s.freezePanes.freezeRows(5);
  return s;
}
// Values originate in the same database snapshot as the dashboard, no independent accounting model.
const summary = sheet('Обзор', 'Поток · '+data.client,
 ['Валюта','Поступления','Списания','Чистое движение','Переводы вход.','Переводы исход.','Изменение по счетам'],
 Object.entries(data.totals).map(([c,t])=>[c,t.inflow/100,t.outflow/100,t.net/100,t.transfer_in/100,t.transfer_out/100,t.account_net/100]), [13,21,21,24,22,22,25]);
summary.getRange('A3').values=[['Снимок базы: '+data.generated+' · Внешнее движение отдельно от собственных переводов']];
summary.getRange('A3:G3').format.font={name:'Arial',size:10,italic:true,color:'#687A75'};
summary.tabColor='#224D45';
if(Object.keys(data.totals).length) summary.getRange(`B6:G${5+Object.keys(data.totals).length}`).setNumberFormat('#,##0.00;(#,##0.00);"–"');
const tx=sheet('Операции','Накопленная история операций',
 ['ID','Дата','Счёт','Валюта','Сумма','Контрагент','Назначение','Категория','Тип','Банковский ID','Файл ID','Строка'],
 data.transactions.map(t=>[t.id,new Date(t.date+'T00:00:00Z'),t.account,t.currency,t.amount_minor/100,t.counterparty,t.description,t.category,t.is_transfer?'Свой перевод':'Внешняя',t.external_id||'',t.import_id,t.line]),
 [10,15,24,12,20,28,64,24,21,24,30,10]);
tx.getRange('A3').values=[['Источник — база операций. Категории редактируются в системе; обратный импорт этого отчёта не поддержан.']];
if(data.transactions.length){tx.getRange(`B6:B${data.transactions.length+5}`).setNumberFormat('yyyy-mm-dd');tx.getRange(`E6:E${data.transactions.length+5}`).setNumberFormat('#,##0.00;(#,##0.00);"–"');tx.getRange(`G6:G${data.transactions.length+5}`).format.wrapText=true;tx.getRange(`A6:L${data.transactions.length+5}`).format.rowHeight=32;}
const review=sheet('Проверка','Строки и документы на проверке', ['ID','Файл','Строка','Причина','Исходные данные'], data.reviews.map(r=>[r.id,r.filename,r.line||'Документ',r.reason,r.raw]),[10,32,14,78,80]);
review.getRange('A3').values=[['Эти записи исключены из итогов до подтверждения. Очередь показана для всей истории клиента.']];
if(data.reviews.length){review.getRange(`D6:E${data.reviews.length+5}`).format.wrapText=true;review.getRange(`D6:E${data.reviews.length+5}`).format.autofitRows();}
workbook.recalculate();
await workbook.inspect({kind:'table',range:'Обзор!A5:G12',include:'values',maxChars:1000});
if(previews){await fs.mkdir(previews,{recursive:true});for(const [name,range] of [['Обзор','A1:G10'],['Операции','A1:I12'],['Проверка','A1:E10']]){const image=await workbook.render({sheetName:name,range,scale:1,format:'png'});await fs.writeFile(`${previews}/${name}.png`,new Uint8Array(await image.arrayBuffer()));}}
await (await SpreadsheetFile.exportXlsx(workbook)).save(destination);
