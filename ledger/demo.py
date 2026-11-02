"""Deterministic synthetic fixtures; no real bank/customer information."""
import csv
import io
import json
from pathlib import Path

HEADER=['date','account','currency','amount','counterparty','description','external_id','kind']


def csv_bytes(rows,delimiter=';'):
    output=io.StringIO(newline='')
    writer=csv.writer(output,delimiter=delimiter)
    writer.writerow(HEADER)
    writer.writerows(rows)
    return output.getvalue().encode('utf-8-sig')


def examples(folder):
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    rows=[]
    for month in range(4,10):
        for day,counterparty,description,amount in [(3,'Студия «Контур»','Оплата проекта',210000+month*9700),(8,'Команда','Выплата вознаграждения',-97000),(12,'Пространство «Линия»','Аренда офиса',-42000),(17,'Облако','Облачные сервисы',-7900),(21,'Мастерская «Форма»','Оплата договора',67000+month*2100),(25,'Банк «Пример»','Комиссия',-1100)]:
            rows.append([f'2026-{month:02}-{day:02}','DEMO-RUB-01','RUB',str(amount),counterparty,description,f'demo-{month}-{day}','external'])
        rows.extend([[f'2026-{month:02}-22','DEMO-RUB-01','RUB','-30000','Свой резерв','Перевод на резерв',f'demo-out-{month}','transfer'],[f'2026-{month:02}-22','DEMO-RUB-02','RUB','30000','Основной счёт','Перевод с основного',f'demo-in-{month}','transfer']])
    rows.extend([['2026-09-04','DEMO-EUR-01','EUR','1200','Example Studio','Service payment','eur-1','external'],['2026-09-14','DEMO-EUR-01','EUR','-89','Cloud Example','Subscription','eur-2','external']])
    (folder/'demo-history.csv').write_bytes(csv_bytes(rows))
    (folder/'overlap.csv').write_bytes(csv_bytes(rows[-10:]+[['2026-09-26','DEMO-RUB-01','RUB','13500','Студия «Контур»','Доплата проекта','new-26','external']]))
    (folder/'needs-review.csv').write_bytes(csv_bytes([['31.09.2026','DEMO-RUB-01','RUB','1200','Мастерская','Проверить дату','bad-date','external']]))
    identical=[['2026-09-20','DEMO-RUB-01','RUB','-350','Кафе','Кофе','','external']]*2
    (folder/'two-real-payments.csv').write_bytes(csv_bytes(identical))
    (folder/'possible-overlap.tsv').write_bytes(csv_bytes(identical,delimiter='\t'))
    return rows


def seed(service,folder):
    folder=Path(folder)
    access=folder/'local-access.json'
    if access.exists():return json.loads(access.read_text('utf-8'))
    first=service.store.create_tenant('Мастерская · Демо')
    second=service.store.create_tenant('Второй клиент · Демо')
    real=service.store.create_tenant('Моё пространство')
    samples=Path(__file__).resolve().parent.parent/'examples'
    examples(samples)
    service.upload(first['id'],'demo-history.csv',(samples/'demo-history.csv').read_bytes())
    service.upload(first['id'],'needs-review.csv',(samples/'needs-review.csv').read_bytes())
    snapshot=service.snapshot(first['id'])
    categories={c['name']:c['id'] for c in snapshot['categories']}
    for tx in snapshot['transactions']:
        desc=tx['description'].lower()
        category=next((name for word,name in [('оплата','Продажи'),('payment','Продажи'),('вознаграждения','Команда'),('аренда','Аренда'),('сервис','Сервисы'),('subscription','Сервисы'),('комиссия','Банковские комиссии')] if word in desc),'Без категории')
        service.update_transaction(first['id'],tx['id'],categories[category],bool(tx['is_transfer']))
    info={'demo':first,'second_demo':second,'personal':real}
    access.write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf-8')
    return info
