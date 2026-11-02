import argparse
import json
import os
import sys
from pathlib import Path
from ledger.store import Store
from ledger.service import Service

ROOT=Path(__file__).resolve().parent


def load_env():
    path=ROOT/'.env'
    if path.exists():
        for line in path.read_text('utf-8-sig').splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key,value=line.split('=',1)
                os.environ.setdefault(key.strip(),value.strip())


def main():
    load_env()
    parser=argparse.ArgumentParser(description='Поток — локальная первая версия')
    parser.add_argument('--db',default=str(ROOT/'data'/'ledger.sqlite3'))
    sub=parser.add_subparsers(dest='command',required=True)
    serve=sub.add_parser('serve');serve.add_argument('--port',type=int,default=8765);serve.add_argument('--demo',action='store_true')
    sub.add_parser('demo')
    create=sub.add_parser('create-client');create.add_argument('name')
    backup=sub.add_parser('backup');backup.add_argument('path')
    export=sub.add_parser('export');export.add_argument('tenant');export.add_argument('path');export.add_argument('--previews')
    sub.add_parser('check-bot')
    sub.add_parser('bot')
    link=sub.add_parser('link-telegram');link.add_argument('--user-id',type=int,required=True);link.add_argument('--tenant',required=True)
    args=parser.parse_args()
    service=Service(Store(args.db))
    if args.command=='serve':
        token=None
        if args.demo:
            from ledger.demo import seed
            token=seed(service,Path(args.db).parent)['demo']['token']
        from ledger.web import create_server
        server=create_server(service,port=args.port,demo_token=token)
        print(f'Поток открыт: http://127.0.0.1:{args.port}',flush=True)
        try:server.serve_forever()
        except KeyboardInterrupt:pass
        finally:server.server_close()
    elif args.command=='demo':
        from ledger.demo import seed
        seed(service,Path(args.db).parent)
        print('Демо создано. Ключи доступа: data/local-access.json (не публикуйте файл).')
    elif args.command=='create-client':
        client=service.store.create_tenant(args.name)
        target=Path(args.db).parent/('access-'+client['id']+'.json')
        target.write_text(json.dumps(client,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Ключ доступа сохранён: '+str(target))
    elif args.command=='backup':
        service.store.backup(args.path);print('Резервная копия создана и проверена.')
    elif args.command=='export':
        from ledger.export import export_xlsx
        target=Path(args.path);target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(export_xlsx(service.snapshot(args.tenant),args.previews));print('Excel сохранён: '+str(target))
    elif args.command=='link-telegram':
        with service.store.connect() as db:
            if args.user_id<=0:raise ValueError('Нужен положительный ID пользователя.')
            if not db.execute('SELECT 1 FROM tenants WHERE id=?',(args.tenant,)).fetchone():raise ValueError('Клиент не найден.')
            db.execute('INSERT INTO telegram_links VALUES (?,?)',(args.user_id,args.tenant))
        print('Telegram-пользователь привязан к клиенту.')
    else:
        from ledger.telegram import TelegramAPI,check_bot,poll
        token=os.environ.get('TELEGRAM_BOT_TOKEN')
        if not token:raise ValueError('Укажите TELEGRAM_BOT_TOKEN в локальном .env.')
        api=TelegramAPI(token)
        if args.command=='check-bot':print(json.dumps(check_bot(api),ensure_ascii=False))
        else:
            # Process lock prevents two local pollers. OS releases the lock after a crash.
            lock_path=Path(args.db).parent/'telegram.lock'
            with lock_path.open('a+b') as lock:
                lock.seek(0);lock.write(b'0');lock.flush();lock.seek(0)
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                poll(service,api)


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(str(exc) if isinstance(exc,(ValueError,RuntimeError)) else 'Ошибка: '+type(exc).__name__,file=sys.stderr)
        sys.exit(1)
