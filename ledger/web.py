import base64
import json
import logging
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, quote
from .export import export_xlsx
from .parsers import MAX_BYTES

STATIC = Path(__file__).resolve().parent.parent / 'static'


def create_server(service, host='127.0.0.1', port=8765, demo_token=None):
    sessions = {}
    lock = threading.Lock()
    heavy = threading.BoundedSemaphore(2)
    failures = {}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def log_message(self, fmt, *args):
            pass  # no URLs, file names or authorization values in access logs

        def reply(self, data, status=200, mime='application/json; charset=utf-8', headers=None):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            for k,v in (headers or {}).items():
                self.send_header(k,v)
            self.end_headers()
            self.wfile.write(data)

        def body(self):
            if hasattr(self,'_payload'):
                return self._payload
            size = int(self.headers.get('Content-Length', 0))
            if size <= 0 or size > MAX_BYTES * 4 // 3 + 2048:
                raise ValueError('Недопустимый размер запроса.')
            self._payload=json.loads(self.rfile.read(size))
            if not isinstance(self._payload,dict):raise ValueError('Нужен JSON-объект.')
            return self._payload

        def tenant(self):
            cookie=SimpleCookie()
            cookie.load(self.headers.get('Cookie',''))
            sid=cookie['session'].value if 'session' in cookie else ''
            with lock:
                session=sessions.get(sid)
                if session and session[1] > time.time():
                    return session[0]
                sessions.pop(sid,None)
            return None

        def handle_request(self):
            if self.command=='POST':self.body()
            expected = f'{host}:{self.server.server_port}'
            if self.headers.get('Host') not in (expected, f'localhost:{self.server.server_port}'):
                return self.reply({'error':'Недопустимый Host.'},403)
            if self.command == 'POST':
                origin=self.headers.get('Origin')
                if origin and origin not in (f'http://{expected}', f'http://localhost:{self.server.server_port}'):
                    return self.reply({'error':'Недопустимый Origin.'},403)
                if not self.headers.get('Content-Type','').startswith('application/json'):
                    return self.reply({'error':'Нужен application/json.'},415)
            path=urlsplit(self.path).path
            if self.command=='GET' and path in ('/','/app.js','/style.css'):
                filename={'/':'index.html','/app.js':'app.js','/style.css':'style.css'}[path]
                mime={'/':'text/html; charset=utf-8','/app.js':'text/javascript; charset=utf-8','/style.css':'text/css; charset=utf-8'}[path]
                return self.reply((STATIC/filename).read_bytes(),mime=mime)
            if path == '/api/health' and self.command=='GET':
                return self.reply({'status':'ok','demo': bool(demo_token)})
            if path == '/api/login' and self.command=='POST':
                body=self.body()
                ip=self.client_address[0]
                recent=[x for x in failures.get(ip,[]) if time.time()-x<60]
                if len(recent)>=10:
                    return self.reply({'error':'Слишком много попыток. Подождите минуту.'},429)
                token=demo_token if body.get('demo') and demo_token else str(body.get('token',''))
                user=service.store.authenticate(token)
                if not user:
                    failures[ip]=recent+[time.time()]
                    return self.reply({'error':'Неверный ключ доступа.'},401)
                sid=secrets.token_urlsafe(32)
                with lock:
                    expired=[k for k,v in sessions.items() if v[1]<=time.time()]
                    for k in expired:sessions.pop(k,None)
                    sessions[sid]=(user['id'],time.time()+8*3600)
                return self.reply({'ok':True},headers={'Set-Cookie':f'session={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800'})
            tenant=self.tenant()
            if not tenant:
                return self.reply({'error':'Нужен вход.'},401)
            if path=='/api/logout' and self.command=='POST':
                cookie=SimpleCookie(self.headers.get('Cookie',''))
                with lock:sessions.pop(cookie['session'].value,None)
                return self.reply({'ok':True},headers={'Set-Cookie':'session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
            filters={k:v[0] for k,v in parse_qs(urlsplit(self.path).query).items() if k in ('account','currency','start','end')}
            if path=='/api/state' and self.command=='GET':
                return self.reply(service.snapshot(tenant,filters))
            if path=='/api/export' and self.command=='GET':
                if not heavy.acquire(blocking=False):return self.reply({'error':'Экспорт занят. Повторите позже.'},429)
                try:content=export_xlsx(service.snapshot(tenant))
                finally:heavy.release()
                return self.reply(content,mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="potok-history.xlsx"'})
            if path.startswith('/api/original/') and self.command=='GET':
                name,content=service.original(tenant,path.rsplit('/',1)[-1])
                return self.reply(content,mime='application/octet-stream',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name)})
            if self.command=='POST':
                body=self.body()
                if path=='/api/upload':
                    if not heavy.acquire(blocking=False):return self.reply({'error':'Импорт занят. Повторите позже.'},429)
                    try:result=service.upload(tenant,body['name'],base64.b64decode(body['content'],validate=True))
                    finally:heavy.release()
                    return self.reply(result)
                if path=='/api/transaction':service.update_transaction(tenant,int(body['id']),int(body['category_id']),body['is_transfer'])
                elif path=='/api/category':service.category(tenant,body['name'],body.get('id'))
                elif path=='/api/review':service.resolve(tenant,int(body['id']),body['action'],body.get('raw'))
                elif path=='/api/telegram-pair':return self.reply(service.pair_code(tenant))
                else:return self.reply({'error':'Не найдено.'},404)
                return self.reply({'ok':True})
            return self.reply({'error':'Не найдено.'},404)

        def dispatch(self):
            try:self.handle_request()
            except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:self.reply({'error':str(exc) if not isinstance(exc,sqlite3.IntegrityError) else 'Конфликт данных: проверьте уникальность.'},400)
            except (BrokenPipeError,ConnectionResetError):pass
            except Exception as exc:
                logging.error('Request failed: %s',type(exc).__name__)
                self.reply({'error':'Операция не завершена. Повторите запрос; импорт защищён от повторов.'},500)
        do_GET=dispatch
        do_POST=dispatch

    return ThreadingHTTPServer((host,port),Handler)
