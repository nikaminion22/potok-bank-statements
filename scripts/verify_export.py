import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from ledger.store import Store
from ledger.service import Service
from ledger.export import export_xlsx
import openpyxl
import io

root=Path(__file__).resolve().parent.parent
access=json.loads((root/'data/local-access.json').read_text('utf-8'))
service=Service(Store(root/'data/ledger.sqlite3'))
snapshot=service.snapshot(access['demo']['id'])
content=export_xlsx(snapshot,root/'tmp/excel-previews')
target=root/'outputs/demo-history.xlsx'
target.parent.mkdir(exist_ok=True)
target.write_bytes(content)
book=openpyxl.load_workbook(io.BytesIO(content),data_only=True)
assert book.sheetnames==['Обзор','Операции','Проверка']
assert book['Операции'].max_row==len(snapshot['transactions'])+5
for row in book['Обзор'].iter_rows(min_row=6,values_only=True):
    t=snapshot['totals'][row[0]]
    assert [round(v*100) for v in row[1:]]==[t[k] for k in ('inflow','outflow','net','transfer_in','transfer_out','account_net')]
assert sum(round(row[4]*100) for row in book['Операции'].iter_rows(min_row=6,values_only=True) if row[3]=='RUB')==snapshot['totals']['RUB']['account_net']
assert book['Операции']['B6'].value.year==2026
assert book['Проверка'].max_row==len(snapshot['reviews'])+5
print(json.dumps({'xlsx':'verified','transactions':len(snapshot['transactions']),'totals':snapshot['totals'],'reviews':len(snapshot['reviews'])},ensure_ascii=False))
