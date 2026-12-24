"""Telegram transport is replaceable in tests. Only private, explicitly linked users get data."""
import json
import os
import time
import urllib.request
import urllib.error
import uuid
from .export import export_xlsx
from .parsers import MAX_BYTES


class TelegramAPI:
    def __init__(self, token):
        self.base='https://api.telegram.org/bot'+token+'/'
        self.files='https://api.telegram.org/file/bot'+token+'/'

    def call(self, method, payload=None, file=None):
        if file:
            boundary='Potok'+uuid.uuid4().hex
            parts=[]
            for key,value in (payload or {}).items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="potok-history.xlsx"\r\nContent-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n'.encode()+file+b'\r\n')
            parts.append(f'--{boundary}--\r\n'.encode())
            body=b''.join(parts)
            content_type='multipart/form-data; boundary='+boundary
        else:
            body=json.dumps(payload or {}).encode()
            content_type='application/json'
        try:
            request=urllib.request.Request(self.base+method,data=body,headers={'Content-Type':content_type})
            with urllib.request.urlopen(request,timeout=40) as response:
                result=json.load(response)
            if not result.get('ok'):
                raise RuntimeError('Telegram API отклонил '+method)
            return result['result']
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f'Telegram {method}: HTTP {exc.code}') from None
        except urllib.error.URLError:
            raise RuntimeError('Telegram: сеть недоступна') from None

    def download(self, file_id):
        info=self.call('getFile',{'file_id':file_id})
        if info.get('file_size',0)>MAX_BYTES:
            raise ValueError('Файл больше 10 МБ.')
        path=info['file_path']
        if '..' in path or path.startswith('/') or '://' in path:
            raise ValueError('Недопустимый путь Telegram.')
        try:
            with urllib.request.urlopen(self.files+path,timeout=40) as response:
                content=response.read(MAX_BYTES+1)
        except Exception:
            raise RuntimeError('Не удалось скачать файл из Telegram') from None
        if len(content)>MAX_BYTES:
            raise ValueError('Файл больше 10 МБ.')
        return content


class TelegramAdapter:
    def __init__(self, service, transport, exporter=export_xlsx):
        self.service,self.api,self.exporter=service,transport,exporter

    def handle(self, update):
        message=update.get('message') or {}
        chat=message.get('chat') or {}
        user=message.get('from') or {}
        if chat.get('type')!='private' or chat.get('id')!=user.get('id'):
            return 'ignored'
        update_id=update['update_id']
        with self.service.store.connect() as db:
            done=db.execute('SELECT status FROM telegram_updates WHERE update_id=?',(update_id,)).fetchone()
            if done and done[0]=='done':return 'duplicate_update'
            link=db.execute('SELECT tenant FROM telegram_links WHERE user_id=?',(user['id'],)).fetchone()
        text=message.get('text','')
        if text.startswith('/start ') and len(text.split())==2:
            try:
                self.service.consume_pair_code(text.split()[1],user['id'])
                reply='Готово. Telegram привязан к вашему пространству. Пришлите файл выписки. В ответ вы получите всю историю операций в Excel.'
            except ValueError as exc:
                reply=str(exc)
            self.api.call('sendMessage',{'chat_id':chat['id'],'text':reply})
        elif not link:
            self.api.call('sendMessage',{'chat_id':chat['id'],'text':f"Поток: доступ ещё не привязан. Откройте локальный дашборд → «Подключить Telegram» и отправьте команду с одноразовым кодом. Ваш Telegram ID: {user['id']}. Файлы до привязки не скачиваются."})
        else:
            document=message.get('document')
            if not document and message.get('photo'):
                document={**message['photo'][-1],'file_name':'photo.jpg'}
            if document:
                if document.get('file_size',0)>MAX_BYTES:
                    self.api.call('sendMessage',{'chat_id':chat['id'],'text':'Файл должен быть не больше 10 МБ. Разделите выписку.'})
                else:
                    try:
                        content=self.api.download(document['file_id'])
                        result=self.service.upload(link['tenant'],document.get('file_name','statement.bin'),content)
                    except ValueError:
                        self.api.call('sendMessage',{'chat_id':chat['id'],'text':'Не удалось принять файл: проверьте размер (до 10 МБ) и отправьте документ заново.'})
                        with self.service.store.connect() as db:
                            db.execute("INSERT OR REPLACE INTO telegram_updates VALUES (?,'done')",(update_id,))
                        return 'rejected_file'
                    workbook=self.exporter(self.service.snapshot(link['tenant']))
                    caption=('Файл уже был загружен. ' if result['repeated_file'] else f"Добавлено: {result['added']}; повторов: {result['duplicates']}; на проверку: {result['review']}. ")+ 'Excel содержит всю накопленную историю. Неразобранные записи вынесены на лист «Проверка».'
                    self.api.call('sendDocument',{'chat_id':chat['id'],'caption':caption},file=workbook)
            else:
                self.api.call('sendMessage',{'chat_id':chat['id'],'text':'Присылайте XLSX, CSV, TSV, TXT или текстовый PDF по шаблону (до 10 МБ). Сканы и изображения сохраняются на проверку. Для нового Excel отправьте выписку повторно. Категории и проверки доступны в локальном дашборде.'})
        with self.service.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO telegram_updates VALUES (?,'done')",(update_id,))
        return 'done'


def check_bot(api):
    identity=api.call('getMe')
    if identity.get('username','').lower()!='purchasesone_bot':
        raise RuntimeError('Токен относится к другому боту; подключение остановлено.')
    webhook=api.call('getWebhookInfo')
    return {'username':identity['username'],'id':identity['id'],'webhook_set':bool(webhook.get('url')),'pending_updates':webhook.get('pending_update_count',0)}


def poll(service, api, stop=None):
    info=check_bot(api)
    if info['webhook_set']:
        raise RuntimeError('У бота установлен webhook. Ничего не изменено; сначала согласуйте переключение.')
    started=int(time.time())
    adapter=TelegramAdapter(service,api)
    with service.store.connect() as db:
        row=db.execute("SELECT value FROM settings WHERE key='telegram_offset'").fetchone()
        offset=int(row[0]) if row else 0
    print('Telegram @'+info['username']+': ожидание новых личных сообщений. Старые неизвестные обновления пропускаются.',flush=True)
    while not stop or not stop.is_set():
        try:
            updates=api.call('getUpdates',{'offset':offset,'timeout':25,'allowed_updates':['message']})
            for update in updates:
                with service.store.connect() as db:
                    known=db.execute('SELECT 1 FROM telegram_updates WHERE update_id=?',(update['update_id'],)).fetchone()
                if (update.get('message') or {}).get('date',0)>=started or known:
                    with service.store.connect() as db:
                        db.execute("INSERT OR IGNORE INTO telegram_updates VALUES (?,'pending')",(update['update_id'],))
                    adapter.handle(update)
                offset=update['update_id']+1
                with service.store.connect() as db:
                    db.execute("INSERT OR REPLACE INTO settings VALUES ('telegram_offset',?)",(str(offset),))
        except RuntimeError as exc:
            if 'HTTP 409' in str(exc):
                raise RuntimeError('Конфликт webhook/polling: остановлено. Проверьте другой процесс бота.') from None
            print('Telegram: временная ошибка; повтор через 10 секунд.',flush=True)
            if stop:stop.wait(10)
            else:time.sleep(10)
