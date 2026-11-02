import hashlib
import json
import secrets
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = '''
CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), name TEXT NOT NULL, UNIQUE(tenant,name));
CREATE TABLE IF NOT EXISTS imports(id TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), name TEXT NOT NULL, hash TEXT NOT NULL, content BLOB NOT NULL, created TEXT NOT NULL, report TEXT NOT NULL, UNIQUE(tenant,hash));
CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), import_id TEXT NOT NULL REFERENCES imports(id), line INTEGER NOT NULL, date TEXT NOT NULL, account TEXT NOT NULL, currency TEXT NOT NULL, amount_minor INTEGER NOT NULL, description TEXT NOT NULL, counterparty TEXT NOT NULL, external_id TEXT, fingerprint TEXT NOT NULL, category_id INTEGER NOT NULL REFERENCES categories(id), is_transfer INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS external_identity ON transactions(tenant,account,currency,external_id) WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS fingerprint_idx ON transactions(tenant,fingerprint);
CREATE INDEX IF NOT EXISTS period_idx ON transactions(tenant,date);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), import_id TEXT NOT NULL REFERENCES imports(id), line INTEGER, raw TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), event TEXT NOT NULL, detail TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_links(user_id INTEGER PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id));
CREATE TABLE IF NOT EXISTS pairing_codes(hash TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(id), expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_updates(update_id INTEGER PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
'''


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute('PRAGMA user_version=1')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA journal_mode=WAL')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def create_tenant(self, name):
        tenant, token = secrets.token_hex(12), secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute('INSERT INTO tenants VALUES (?,?,?)', (tenant, name, token_hash(token)))
            db.executemany('INSERT INTO categories(tenant,name) VALUES (?,?)', [(tenant, c) for c in ('Без категории', 'Продажи', 'Команда', 'Аренда', 'Сервисы', 'Налоги', 'Банковские комиссии')])
        return {'id': tenant, 'name': name, 'token': token}

    def authenticate(self, token):
        with self.connect() as db:
            row = db.execute('SELECT id,name FROM tenants WHERE token_hash=?', (token_hash(token),)).fetchone()
            return dict(row) if row else None

    def backup(self, destination):
        dest = Path(destination)
        if dest.exists():
            raise ValueError('Резервная копия уже существует; выберите новый путь.')
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, closing(sqlite3.connect(dest)) as target:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Повреждена резервная копия.')


def audit(db, tenant, event, detail):
    db.execute('INSERT INTO audit(tenant,event,detail,created) VALUES (?,?,?,?)', (tenant, event, json.dumps(detail, ensure_ascii=False), now()))
