import hashlib
import json
import secrets
import time
from collections import defaultdict
from pathlib import Path
from .parsers import parse, normalize, ParseError, MAX_BYTES
from .store import now, audit
from .store import token_hash


def fingerprint(row):
    keys = ('date', 'account', 'currency', 'amount_minor', 'description', 'counterparty')
    return hashlib.sha256(json.dumps([str(row[k]).strip() for k in keys], ensure_ascii=False).encode()).hexdigest()


class Service:
    def __init__(self, store):
        self.store = store

    def pair_code(self,tenant):
        code=secrets.token_urlsafe(24)
        with self.store.connect() as db:
            db.execute('DELETE FROM pairing_codes WHERE tenant=? OR expires<?',(tenant,int(time.time())))
            db.execute('INSERT INTO pairing_codes VALUES (?,?,?)',(token_hash(code),tenant,int(time.time())+900))
        return {'code':code,'bot':'purchasesone_bot','expires_in':900}

    def consume_pair_code(self,code,user_id):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            record=db.execute('SELECT tenant FROM pairing_codes WHERE hash=? AND expires>=?',(token_hash(code),int(time.time()))).fetchone()
            if not record:raise ValueError('Код недействителен или истёк. Создайте новый код в дашборде.')
            current=db.execute('SELECT tenant FROM telegram_links WHERE user_id=?',(user_id,)).fetchone()
            if current and current['tenant']!=record['tenant']:
                raise ValueError('Telegram уже привязан к другому клиенту. Для изменения обратитесь к оператору.')
            db.execute('INSERT OR IGNORE INTO telegram_links VALUES (?,?)',(user_id,record['tenant']))
            db.execute('DELETE FROM pairing_codes WHERE hash=?',(token_hash(code),))
            audit(db,record['tenant'],'telegram_link',{'user_id':user_id})
        return record['tenant']

    def _insert(self, db, tenant, import_id, line, row):
        category = db.execute('SELECT id FROM categories WHERE tenant=? ORDER BY id LIMIT 1', (tenant,)).fetchone()[0]
        db.execute('''INSERT INTO transactions(tenant,import_id,line,date,account,currency,amount_minor,description,counterparty,external_id,fingerprint,category_id,is_transfer,created)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (tenant, import_id, line, row['date'], row['account'], row['currency'], row['amount_minor'], row['description'], row['counterparty'], row['external_id'] or None, fingerprint(row), category, row['is_transfer'], now()))

    def upload(self, tenant, name, content):
        if not content or len(content) > MAX_BYTES:
            raise ValueError('Нужен непустой файл до 10 МБ.')
        name = str(name).replace('\\', '/').split('/')[-1][:200] or 'statement'
        digest = hashlib.sha256(content).hexdigest()
        try:
            rows = parse(name, content)
        except ParseError as exc:
            rows = [(0, {}, str(exc))]
        report = {'added': 0, 'duplicates': 0, 'review': 0, 'rows': len(rows)}
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT id,report FROM imports WHERE tenant=? AND hash=?', (tenant, digest)).fetchone()
            if previous:
                return {**json.loads(previous['report']), 'id': previous['id'], 'repeated_file': True}
            import_id = secrets.token_hex(12)
            db.execute('INSERT INTO imports VALUES (?,?,?,?,?,?,?)', (import_id, tenant, name, digest, content, now(), '{}'))
            for line, raw, error in rows:
                try:
                    if error:
                        raise ParseError(error)
                    row = normalize(raw)
                    if row['external_id']:
                        existing = db.execute('SELECT fingerprint,is_transfer FROM transactions WHERE tenant=? AND account=? AND currency=? AND external_id=?', (tenant, row['account'], row['currency'], row['external_id'])).fetchone()
                        if existing:
                            if existing['fingerprint'] == fingerprint(row) and existing['is_transfer'] == row['is_transfer']:
                                report['duplicates'] += 1
                                continue
                            raise ParseError('Банковский ID уже существует, но данные отличаются. Проверьте исходник.')
                        if db.execute('SELECT 1 FROM transactions WHERE tenant=? AND fingerprint=? AND external_id IS NULL AND import_id<>?',(tenant,fingerprint(row),import_id)).fetchone():
                            raise ParseError('Совпадение с ранее загруженной операцией без банковского ID. Проверьте, новая ли это операция.')
                    elif db.execute('SELECT 1 FROM transactions WHERE tenant=? AND fingerprint=? AND import_id<>?', (tenant, fingerprint(row), import_id)).fetchone():
                        raise ParseError('Возможный дубль без банковского ID. Подтвердите новую операцию или исключите повтор.')
                    self._insert(db, tenant, import_id, line, row)
                    report['added'] += 1
                except ParseError as exc:
                    db.execute('INSERT INTO reviews(tenant,import_id,line,raw,reason) VALUES (?,?,?,?,?)', (tenant, import_id, line, json.dumps(raw, ensure_ascii=False, default=str), str(exc)))
                    report['review'] += 1
            db.execute('UPDATE imports SET report=? WHERE id=?', (json.dumps(report), import_id))
            audit(db, tenant, 'import', {'id': import_id, **report})
            return {**report, 'id': import_id, 'repeated_file': False}

    def snapshot(self, tenant, filters=None):
        filters = filters or {}
        where, args = ['t.tenant=?'], [tenant]
        for key, sql in [('account', 't.account=?'), ('currency', 't.currency=?'), ('start', 't.date>=?'), ('end', 't.date<=?')]:
            if filters.get(key):
                where.append(sql)
                args.append(filters[key])
        with self.store.connect() as db:
            db.execute('BEGIN')  # all sheets and dashboard components see one consistent database snapshot
            tenant_row = db.execute('SELECT name FROM tenants WHERE id=?', (tenant,)).fetchone()
            if not tenant_row:
                raise ValueError('Клиент не найден.')
            transactions = [dict(r) for r in db.execute('SELECT t.*,c.name category FROM transactions t JOIN categories c ON c.id=t.category_id WHERE ' + ' AND '.join(where) + ' ORDER BY t.date DESC,t.id DESC', args)]
            reviews = [dict(r) for r in db.execute("SELECT r.*,i.name filename FROM reviews r JOIN imports i ON i.id=r.import_id WHERE r.tenant=? AND r.status='pending' ORDER BY r.id DESC", (tenant,))]
            imports = [dict(r) for r in db.execute('SELECT id,name,created,report FROM imports WHERE tenant=? ORDER BY created DESC,rowid DESC', (tenant,))]
            categories = [dict(r) for r in db.execute('SELECT id,name FROM categories WHERE tenant=? ORDER BY id', (tenant,))]
            accounts = [r[0] for r in db.execute('SELECT DISTINCT account FROM transactions WHERE tenant=? ORDER BY account', (tenant,))]
            currencies = [r[0] for r in db.execute('SELECT DISTINCT currency FROM transactions WHERE tenant=? ORDER BY currency', (tenant,))]
        totals = defaultdict(lambda: {'inflow': 0, 'outflow': 0, 'net': 0, 'transfer_in': 0, 'transfer_out': 0, 'account_net': 0})
        months = defaultdict(lambda: {'inflow': 0, 'outflow': 0})
        spending = defaultdict(int)
        for t in transactions:
            total, value = totals[t['currency']], t['amount_minor']
            total['account_net'] += value
            if t['is_transfer']:
                total['transfer_in' if value > 0 else 'transfer_out'] += abs(value)
            else:
                total['inflow' if value > 0 else 'outflow'] += abs(value)
                total['net'] += value
                months[(t['date'][:7], t['currency'])]['inflow' if value > 0 else 'outflow'] += abs(value)
                if value < 0:
                    spending[(t['category'], t['currency'])] += abs(value)
        return dict(client=tenant_row['name'], transactions=transactions, totals=dict(totals),
                    months=[dict(month=k[0], currency=k[1], **v) for k, v in sorted(months.items())],
                    spending=[dict(category=k[0], currency=k[1], amount=v) for k, v in sorted(spending.items(), key=lambda x: -x[1])],
                    reviews=reviews, imports=imports, categories=categories, accounts=accounts, currencies=currencies, generated=now(), filters=filters)

    def update_transaction(self, tenant, tx_id, category_id, is_transfer):
        if type(is_transfer) is not bool:
            raise ValueError('is_transfer должен быть логическим значением.')
        with self.store.connect() as db:
            if not db.execute('SELECT 1 FROM categories WHERE tenant=? AND id=?', (tenant, category_id)).fetchone():
                raise ValueError('Категория не найдена.')
            before = db.execute('SELECT category_id,is_transfer FROM transactions WHERE id=? AND tenant=?', (tx_id, tenant)).fetchone()
            if not before:
                raise ValueError('Операция не найдена.')
            db.execute('UPDATE transactions SET category_id=?,is_transfer=? WHERE id=? AND tenant=?', (category_id, int(is_transfer), tx_id, tenant))
            audit(db, tenant, 'edit_transaction', {'id': tx_id, 'before': dict(before), 'category_id': category_id, 'is_transfer': is_transfer})

    def category(self, tenant, name, category_id=None):
        name = str(name).strip()
        if not name or len(name) > 60:
            raise ValueError('Название категории: 1–60 символов.')
        with self.store.connect() as db:
            if category_id is None:
                db.execute('INSERT INTO categories(tenant,name) VALUES (?,?)', (tenant, name))
            else:
                if not db.execute('UPDATE categories SET name=? WHERE tenant=? AND id=?', (name, tenant, category_id)).rowcount:
                    raise ValueError('Категория не найдена.')
            audit(db, tenant, 'category', {'id': category_id, 'name': name})

    def resolve(self, tenant, review_id, action, raw=None):
        if action not in ('accept', 'exclude'):
            raise ValueError('Неизвестное решение.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            review = db.execute("SELECT * FROM reviews WHERE id=? AND tenant=? AND status='pending'", (review_id, tenant)).fetchone()
            if not review:
                raise ValueError('Запись не найдена или уже проверена.')
            if action == 'accept':
                if review['line'] == 0:
                    raise ValueError('Для документа без разбора загрузите исправленную таблицу; затем исключите этот документ.')
                row = normalize(raw if raw is not None else json.loads(review['raw']))
                if row['external_id'] and db.execute('SELECT 1 FROM transactions WHERE tenant=? AND account=? AND currency=? AND external_id=?', (tenant, row['account'], row['currency'], row['external_id'])).fetchone():
                    raise ValueError('Банковский ID занят. Уточните ID; для отдельной реальной операции можно очистить его вручную.')
                self._insert(db, tenant, review['import_id'], review['line'], row)
            db.execute('UPDATE reviews SET status=? WHERE id=?', ('accepted' if action == 'accept' else 'excluded', review_id))
            audit(db, tenant, 'resolve_review', {'id': review_id, 'action': action, 'corrected': raw})

    def original(self, tenant, import_id):
        with self.store.connect() as db:
            row = db.execute('SELECT name,content FROM imports WHERE tenant=? AND id=?', (tenant, import_id)).fetchone()
            if not row:
                raise ValueError('Файл не найден.')
            return row['name'], row['content']
