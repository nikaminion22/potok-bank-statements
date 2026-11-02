import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ledger.store import Store
from ledger.service import Service
from ledger.parsers import normalize, ParseError, money
from ledger.demo import csv_bytes
from ledger.telegram import TelegramAdapter
from ledger.web import create_server

ROOT=Path(__file__).resolve().parent.parent
ROW=['2026-09-01','account-1','RUB','100.01','Client','Payment','id-1','external']


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.temp.name)/'test.db')
        self.service=Service(self.store)
        self.a=self.store.create_tenant('A')
        self.b=self.store.create_tenant('B')
    def tearDown(self):self.temp.cleanup()
    def upload(self, rows, name='test.csv',tenant=None):
        return self.service.upload(tenant or self.a['id'],name,csv_bytes(rows))
    def state(self,tenant=None,filters=None):return self.service.snapshot(tenant or self.a['id'],filters)

    def test_decimal_validation(self):
        self.assertEqual(money('1 234,56'),123456)
        for value in ('NaN','Infinity','12.345','1,000.10','1e100'):
            with self.assertRaises(ParseError):money(value)

    def test_numeric_account_rejected(self):
        with self.assertRaises(ParseError):normalize({'date':'2026-09-01','account':1234567890,'currency':'RUB','amount':'1'})

    def test_new_bank_id_over_existing_idless_row_is_reviewed(self):
        row=[*ROW];row[6]=''
        self.upload([row])
        result=self.upload([ROW])
        self.assertEqual((result['added'],result['review']),(0,1))

    def test_invalid_size_and_ambiguous_amount(self):
        from ledger.parsers import MAX_BYTES
        with self.assertRaises(ValueError):self.service.upload(self.a['id'],'empty.csv',b'')
        with self.assertRaises(ValueError):self.service.upload(self.a['id'],'huge.csv',b'0'*(MAX_BYTES+1))
        with self.assertRaises(ParseError):normalize({'date':'2026-09-01','account':'a','currency':'RUB','amount':'1','credit':'1'})

    def test_exact_repeat_and_overlap(self):
        self.assertEqual(self.upload([ROW])['added'],1)
        self.assertTrue(self.upload([ROW])['repeated_file'])
        new=[*ROW];new[3]='50';new[6]='id-2'
        result=self.upload([ROW,new],'overlap.csv')
        self.assertEqual((result['added'],result['duplicates']),(1,1))
        self.assertEqual(self.state()['totals']['RUB']['inflow'],15001)

    def test_duplicate_id_conflict_review(self):
        self.upload([ROW]);conflict=[*ROW];conflict[3]='99'
        self.assertEqual(self.upload([conflict])['review'],1)
        self.assertEqual(len(self.state()['transactions']),1)

    def test_real_identical_without_id_preserved_overlap_reviewed(self):
        row=[*ROW];row[6]=''
        self.assertEqual(self.upload([row,row])['added'],2)
        result=self.service.upload(self.a['id'],'overlap.tsv',csv_bytes([row,row],delimiter='\t'))
        self.assertEqual(result['review'],2)
        self.assertEqual(len(self.state()['transactions']),2)
        review=self.state()['reviews'][0]
        self.service.resolve(self.a['id'],review['id'],'accept')
        self.assertEqual(len(self.state()['transactions']),3)

    def test_transfer_and_currency_separation(self):
        rows=[ROW,['2026-09-01','account-1','RUB','-20','','Transfer','t-out','transfer'],['2026-09-01','account-2','RUB','20','','Transfer','t-in','transfer'],['2026-09-01','eur','EUR','7','','EUR','eur','external']]
        self.upload(rows)
        totals=self.state()['totals']
        self.assertEqual(totals['RUB']['net'],10001)
        self.assertEqual(totals['RUB']['transfer_in'],2000)
        self.assertEqual(totals['EUR']['net'],700)
        filtered=self.state(filters={'account':'account-1','start':'2026-09-01','end':'2026-09-01'})
        self.assertEqual(filtered['totals']['RUB']['account_net'],8001)
        self.assertEqual(self.state(filters={'start':'2026-10-01'})['transactions'],[])

    def test_tenant_isolation_all_mutations(self):
        upload=self.upload([ROW]);tx=self.state()['transactions'][0]
        category=self.state(self.b['id'])['categories'][0]['id']
        self.assertEqual(self.state(self.b['id'])['transactions'],[])
        with self.assertRaises(ValueError):self.service.original(self.b['id'],upload['id'])
        with self.assertRaises(ValueError):self.service.update_transaction(self.b['id'],tx['id'],category,False)
        with self.assertRaises(ValueError):self.service.update_transaction(self.a['id'],tx['id'],category,False)
        with self.assertRaises(ValueError):self.service.category(self.b['id'],'Hijack',tx['category_id'])
        self.assertEqual(self.upload([ROW],tenant=self.b['id'])['added'],1)
        self.assertEqual(len(self.state()['transactions']),1)

    def test_review_correction_and_access(self):
        bad=[*ROW];bad[0]='31.09.2026'
        self.assertEqual(self.upload([bad])['review'],1)
        review=self.state()['reviews'][0]
        with self.assertRaises(ValueError):self.service.resolve(self.b['id'],review['id'],'exclude')
        raw=json.loads(review['raw']);raw['date']='2026-09-30'
        self.service.resolve(self.a['id'],review['id'],'accept',raw)
        self.assertEqual(self.state()['transactions'][0]['date'],'2026-09-30')
        with self.assertRaises(ValueError):self.service.resolve(self.a['id'],review['id'],'accept',raw)

    def test_category_rename_and_transfer_edit(self):
        self.upload([ROW]);tx=self.state()['transactions'][0]
        self.service.category(self.a['id'],'Новая',tx['category_id'])
        self.service.update_transaction(self.a['id'],tx['id'],tx['category_id'],True)
        self.assertEqual(self.state()['transactions'][0]['category'],'Новая')
        self.assertEqual(self.state()['totals']['RUB']['net'],0)

    def test_rollback_after_failure(self):
        original=self.service._insert
        def fail(db,*args):
            original(db,*args)
            raise RuntimeError('simulated process failure')
        with patch.object(self.service,'_insert',fail):
            with self.assertRaises(RuntimeError):self.upload([ROW])
        self.assertEqual(self.state()['imports'],[])
        self.assertEqual(self.state()['transactions'],[])
        self.assertEqual(self.upload([ROW])['added'],1)

    def test_concurrent_repeated_imports(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results=list(pool.map(lambda _:self.upload([ROW]),range(12)))
        self.assertEqual(sum(not x['repeated_file'] for x in results),1)
        self.assertEqual(len(self.state()['transactions']),1)

    def test_backup_restore(self):
        self.upload([ROW]);backup=Path(self.temp.name)/'backup.db'
        self.store.backup(backup)
        restored=Service(Store(backup))
        self.assertEqual(restored.snapshot(self.a['id'])['totals'],self.state()['totals'])
        with self.assertRaises(ValueError):self.store.backup(backup)

    def test_supported_text_variants(self):
        for name,encoding,delimiter in [('test.csv','cp1251',';'),('test.tsv','utf-8-sig','\t'),('test.txt','utf-16',';')]:
            with self.subTest(name=name):
                content=('дата'+delimiter+'счёт'+delimiter+'валюта'+delimiter+'поступление'+delimiter+'списание\n01.09.2026'+delimiter+name+delimiter+'RUB'+delimiter+'150,20'+delimiter+'\n').encode(encoding)
                self.assertEqual(self.service.upload(self.a['id'],name,content)['added'],1)

    def test_unrecognized_documents_are_reviewable(self):
        for name,content in [('a.jpg',b'image placeholder'),('a.xls',b'xls placeholder'),('a.csv',b'bad;headers\n1;2')]:
            result=self.service.upload(self.a['id'],name,content)
            self.assertEqual(result['review'],1)
        self.assertFalse(self.state()['totals'])
        r=self.state()['reviews'][0]
        with self.assertRaises(ValueError):self.service.resolve(self.a['id'],r['id'],'accept',{})

    def test_xlsx_fixture(self):
        result=self.service.upload(self.a['id'],'template.xlsx',(ROOT/'examples/template.xlsx').read_bytes())
        self.assertEqual(result['added'],2)
        self.assertEqual(self.state()['totals']['RUB']['net'],1361000)

    def test_text_and_scan_pdf(self):
        for name,added in [('text-statement.pdf',2),('scan-statement.pdf',0)]:
            result=self.service.upload(self.a['id'],name,(ROOT/'examples'/name).read_bytes())
            self.assertEqual(result['added'],added)
            if not added:self.assertEqual(result['review'],1)

    def test_load_10000_rows(self):
        rows=[]
        for i in range(10000):
            r=[*ROW];r[3]='0.01';r[6]=str(i);rows.append(r)
        start=time.perf_counter();result=self.upload(rows)
        self.assertEqual(result['added'],10000)
        self.assertEqual(self.state()['totals']['RUB']['net'],10000)
        print(f'\nLOAD: 10000 rows and snapshot {time.perf_counter()-start:.3f}s')

    def test_http_auth_origin_and_tenant(self):
        self.upload([ROW]);server=create_server(self.service,port=0)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=f'http://127.0.0.1:{server.server_port}'
        def request(path,body=None,headers=None):
            return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json',**(headers or {})}),timeout=5)
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:request('/api/state')
            self.assertEqual(error.exception.code,401)
            with request('/api/login',{'token':self.b['token']}) as login:
                cookie=login.headers['Set-Cookie'].split(';')[0]
            with request('/api/state',headers={'Cookie':cookie}) as response:self.assertEqual(json.load(response)['transactions'],[])
            with self.assertRaises(urllib.error.HTTPError) as error:request('/api/category',{'name':'X'},{'Cookie':cookie,'Origin':'https://evil.example'})
            self.assertEqual(error.exception.code,403)
            with self.assertRaises(urllib.error.HTTPError) as error:request('/api/health',headers={'Host':'evil.example'})
            self.assertEqual(error.exception.code,403)
            with request('/api/logout',{},headers={'Cookie':cookie}):pass
            with self.assertRaises(urllib.error.HTTPError) as error:request('/api/state',headers={'Cookie':cookie})
            self.assertEqual(error.exception.code,401)
        finally:server.shutdown();server.server_close();thread.join()

    def test_telegram_private_binding_and_retry(self):
        class Fake:
            def __init__(self):self.calls=[];self.downloads=0;self.fail=True
            def call(self,method,payload,file=None):
                if method=='sendDocument' and self.fail:
                    self.fail=False;raise RuntimeError('temporary network failure')
                self.calls.append((method,payload,file))
            def download(self,file_id):self.downloads+=1;return csv_bytes([ROW])
        fake=Fake();adapter=TelegramAdapter(self.service,fake,lambda s:json.dumps(s['totals']).encode())
        update={'update_id':1,'message':{'from':{'id':10},'chat':{'id':10,'type':'private'},'document':{'file_id':'abc','file_name':'test.csv'}}}
        adapter.handle(update)
        self.assertEqual(fake.downloads,0)
        with self.store.connect() as db:db.execute('INSERT INTO telegram_links VALUES (?,?)',(10,self.a['id']))
        update['update_id']=2
        with self.assertRaises(RuntimeError):adapter.handle(update)
        self.assertEqual(len(self.state()['transactions']),1)
        adapter.handle(update)
        self.assertEqual(len(self.state()['transactions']),1)
        self.assertEqual(adapter.handle(update),'duplicate_update')
        self.assertEqual(fake.calls[-1][0],'sendDocument')
        update['update_id']=3;update['message']['chat']={'id':-5,'type':'group'}
        self.assertEqual(adapter.handle(update),'ignored')
        self.assertEqual(self.state(self.b['id'])['transactions'],[])

    def test_pairing_is_single_use_and_cannot_rebind(self):
        code=self.service.pair_code(self.a['id'])['code']
        self.assertEqual(self.service.consume_pair_code(code,10),self.a['id'])
        with self.assertRaises(ValueError):self.service.consume_pair_code(code,20)
        other=self.service.pair_code(self.b['id'])['code']
        with self.assertRaises(ValueError):self.service.consume_pair_code(other,10)
        stale=self.service.pair_code(self.b['id'])['code']
        self.service.pair_code(self.b['id'])
        with self.assertRaises(ValueError):self.service.consume_pair_code(stale,20)


if __name__=='__main__':unittest.main(verbosity=2)
