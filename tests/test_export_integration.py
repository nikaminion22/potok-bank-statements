"""Real exporter integration; no Telegram network or credentials used."""
import base64
import io
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
import openpyxl
from ledger.store import Store
from ledger.service import Service
from ledger.web import create_server
from ledger.telegram import TelegramAdapter
from ledger.demo import csv_bytes


class ExportIntegration(unittest.TestCase):
    def test_http_import_dashboard_excel_and_telegram(self):
        with tempfile.TemporaryDirectory() as directory:
            service=Service(Store(Path(directory)/'test.sqlite3'))
            client=service.store.create_tenant('Synthetic integration')
            server=create_server(service,port=0)
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            base=f'http://127.0.0.1:{server.server_port}'
            cookie=''
            def request(path,body=None):
                return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json','Cookie':cookie}),timeout=180)
            try:
                with request('/api/login',{'token':client['token']}) as response:cookie=response.headers['Set-Cookie'].split(';')[0]
                content=csv_bytes([['2026-09-01','000001','RUB','100.01','Example','=1+1','id-1','external'],['2026-09-02','000001','RUB','-20.20','Vendor','Service','id-2','external']])
                with request('/api/upload',{'name':'sample.csv','content':base64.b64encode(content).decode()}) as response:self.assertEqual(json.load(response)['added'],2)
                with request('/api/state') as response:snapshot=json.load(response)
                self.assertEqual(snapshot['totals']['RUB']['net'],7981)
                with request('/api/export') as response:workbook=openpyxl.load_workbook(io.BytesIO(response.read()),data_only=False)
                self.assertEqual(workbook['Обзор']['D6'].value,79.81)
                self.assertEqual(workbook['Операции'].max_row,7)
                self.assertEqual(workbook['Операции']['C6'].value,'000001')
                self.assertNotEqual(workbook['Операции']['G7'].data_type,'f')
                category=snapshot['categories'][1]
                tx=snapshot['transactions'][0]
                with request('/api/transaction',{'id':tx['id'],'category_id':category['id'],'is_transfer':False}):pass
                with service.store.connect() as db:db.execute('INSERT INTO telegram_links VALUES (?,?)',(55,client['id']))
                class FakeTransport:
                    result=None
                    def download(self,file_id):return content
                    def call(self,method,payload,file=None):
                        if method=='sendDocument':self.result=file
                transport=FakeTransport()
                TelegramAdapter(service,transport).handle({'update_id':100,'message':{'from':{'id':55},'chat':{'id':55,'type':'private'},'document':{'file_id':'file','file_name':'sample.csv'}}})
                telegram_excel=openpyxl.load_workbook(io.BytesIO(transport.result),data_only=True)
                self.assertEqual(telegram_excel['Обзор']['D6'].value,79.81)
                self.assertEqual(telegram_excel['Операции']['H6'].value,category['name'])
                self.assertEqual(len(service.snapshot(client['id'])['transactions']),2)
            finally:
                server.shutdown();server.server_close();worker.join()


if __name__=='__main__':unittest.main(verbosity=2)
