"""Strict, extensible import boundary. Unknown layouts never become guessed money."""
import csv
import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 10000
CURRENCIES = {'RUB', 'USD', 'EUR', 'GBP', 'CNY', 'CHF', 'KZT'}
ALIASES = {
    'дата': 'date', 'дата операции': 'date', 'сумма': 'amount',
    'счет': 'account', 'счёт': 'account', 'валюта': 'currency',
    'описание': 'description', 'назначение платежа': 'description',
    'контрагент': 'counterparty', 'id': 'external_id', 'ид операции': 'external_id',
    'тип': 'kind', 'поступление': 'credit', 'списание': 'debit',
}


class ParseError(ValueError):
    pass


def money(value):
    text = str(value).strip().replace('\u00a0', '').replace(' ', '').replace(',', '.')
    try:
        d = Decimal(text)
        if not d.is_finite() or d != d.quantize(Decimal('.01')) or abs(d) > Decimal('1000000000'):
            raise ValueError()
        return int(d * 100)
    except (InvalidOperation, ValueError):
        raise ParseError('Сумма должна быть числом с точностью до 2 знаков и модулем до 1 млрд.')


def normalize(raw):
    row = {ALIASES.get(str(k).strip().lower(), str(k).strip().lower()): v for k, v in raw.items()}
    value = row.get('date', '')
    if isinstance(value, (datetime, date)):
        day = value.date() if isinstance(value, datetime) else value
    else:
        day = None
        for fmt in ('%Y-%m-%d', '%d.%m.%Y'):
            try:
                day = datetime.strptime(str(value).strip(), fmt).date()
                break
            except ValueError:
                pass
    if day is None:
        raise ParseError('Не распознана дата: нужны ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.')
    if row.get('amount') not in ('', None):
        if any(row.get(k) not in ('', None) for k in ('credit', 'debit')):
            raise ParseError('Нельзя одновременно задать сумму и поступление/списание.')
        amount = money(row['amount'])
    else:
        credit, debit = (money(row.get(k) or 0) for k in ('credit', 'debit'))
        if min(credit, debit) < 0 or (credit and debit):
            raise ParseError('Нужна одна положительная колонка: поступление или списание.')
        amount = credit - debit
    if not amount:
        raise ParseError('Нулевая или отсутствующая сумма требует проверки.')
    currency = str(row.get('currency', '')).strip().upper()
    if currency not in CURRENCIES:
        raise ParseError('Укажите поддержанную валюту: ' + ', '.join(sorted(CURRENCIES)))
    if not isinstance(row.get('account',''),str):
        raise ParseError('Счёт должен быть текстом: числовые ячейки Excel могут потерять ведущие нули и точность.')
    account = str(row.get('account', '')).strip()
    if not account or len(account) > 80:
        raise ParseError('Нужен счёт длиной от 1 до 80 символов.')
    kind = str(row.get('kind') or 'external').strip().lower()
    if kind not in ('external', 'transfer', 'внешняя', 'перевод'):
        raise ParseError('Тип операции: external или transfer.')
    result = dict(date=day.isoformat(), amount_minor=amount, currency=currency, account=account,
                  is_transfer=int(kind in ('transfer', 'перевод')))
    for key in ('description', 'counterparty', 'external_id'):
        result[key] = str(row.get(key) or '').strip()
        if len(result[key]) > (1000 if key == 'description' else 200):
            raise ParseError('Слишком длинное поле: ' + key)
    return result


def decode(data):
    for encoding in ('utf-8-sig', 'utf-16' if data[:2] in (b'\xff\xfe', b'\xfe\xff') else 'cp1251'):
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    raise ParseError('Не распознана кодировка текста.')


def table_rows(rows):
    iterator = iter(rows)
    try:
        header = [ALIASES.get(str(x or '').strip().lower(), str(x or '').strip().lower()) for x in next(iterator)]
    except StopIteration:
        raise ParseError('Файл пуст.')
    if len(header) != len(set(header)) or '' in header:
        raise ParseError('Заголовки должны быть непустыми и уникальными.')
    if not {'date', 'account', 'currency'}.issubset(header) or not ('amount' in header or {'credit', 'debit'}.issubset(header)):
        raise ParseError('Неизвестный шаблон. Нужны date, account, currency, amount или credit + debit.')
    result = []
    for line, row in enumerate(iterator, 2):
        if not any(x not in (None, '') for x in row):
            continue
        if len(result) >= MAX_ROWS:
            raise ParseError('Лимит первой версии: 10 000 строк в одном файле.')
        if len(row) != len(header):
            result.append((line, {'source': str(row)}, 'Количество полей отличается от заголовка.'))
        else:
            result.append((line, dict(zip(header, row)), None))
    if not result:
        raise ParseError('Нет строк с операциями.')
    return result


def delimited(data):
    text = decode(data)
    first = text.splitlines()[0] if text.splitlines() else ''
    separator = max(('\t', ';', ','), key=first.count)
    return table_rows(csv.reader(io.StringIO(text), delimiter=separator, strict=True))


def xlsx(data):
    import openpyxl
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 50 * 1024 * 1024 or len(archive.infolist()) > 2000:
            raise ParseError('Слишком большой распакованный XLSX.')
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        if len(book.worksheets) != 1:
            raise ParseError('Для импорта нужна одна таблица на одном листе. Экспорт системы обратно не импортируется.')
        sheet = book.worksheets[0]
        if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > 30:
            raise ParseError('XLSX превышает лимит: 10 000 строк, 30 колонок.')
        def bounded_rows():
            for index, row in enumerate(sheet.values):
                if index > MAX_ROWS or len(row) > 30:
                    raise ParseError('XLSX превышает лимит: 10 000 строк, 30 колонок.')
                yield row
        parsed = table_rows(bounded_rows())
        return [(n, r, e or ('Формулы во входном файле требуют замены значениями.' if any(isinstance(v, str) and v.startswith('=') for v in r.values()) else None)) for n, r, e in parsed]
    finally:
        book.close()


def pdf(data):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted or len(reader.pages) > 100:
        raise ParseError('Зашифрованный PDF или более 100 страниц: нужен другой экспорт.')
    texts = [p.extract_text() or '' for p in reader.pages]
    if any(not t.strip() for t in texts):
        raise ParseError('В PDF есть страницы без текста. OCR сканов пока не подключён.')
    # Repeated headers on every page are allowed; arbitrary bank page layouts are not.
    lines = [line for text in texts for line in text.splitlines() if line.strip()]
    if not lines:
        raise ParseError('Текст в PDF не найден.')
    lines = [line for i, line in enumerate(lines) if i == 0 or line != lines[0]]
    return delimited('\n'.join(lines).encode())


PARSERS = {'.csv': delimited, '.tsv': delimited, '.txt': delimited, '.xlsx': xlsx, '.pdf': pdf}


def parse(name, data):
    if not data or len(data) > MAX_BYTES:
        raise ParseError('Допустим непустой файл размером до 10 МБ.')
    suffix = Path(name).suffix.lower()
    if suffix not in PARSERS:
        reason = 'OCR изображений пока не подключён.' if suffix in ('.png', '.jpg', '.jpeg') else 'Формат пока не поддержан. Сохраните таблицу как XLSX или CSV.'
        raise ParseError(reason)
    try:
        return PARSERS[suffix](data)
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError('Файл повреждён или не соответствует шаблону (' + type(exc).__name__ + ').') from exc
