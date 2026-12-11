"""Outgoing Form Map: parse a Ragic WO check-list export, compare it with
public.outgoing_records, and insert outgoing numbers that are not in the database yet.

Cleaning rules follow File_Rename_Map/build_map.py: whitespace and escaped Excel
line breaks are collapsed, placeholder outgoing numbers (blank, N/A, ...) are never
grouped, and ambiguous dates are flagged instead of guessed.
"""
from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy import text

TABLE = 'public.outgoing_records'
# key -> database column, in the table's column order.
COLUMNS = {'so': 'WO/SO #', 'customer': 'Customer', 'invoice': 'Invoice#',
           'outgoing': 'Outgoing Form#', 'date': 'Invoice Date'}
KEYS = tuple(COLUMNS)
# Header aliases after normalize_header() (lowercase, letters/digits only).
HEADER_ALIASES = {
    'outgoing': ('outgoingform', 'outgoingformno', 'outgoingformnumber', 'outgoing', 'outgoingno'),
    'so': ('woso', 'sono', 'so', 'sopi', 'wosono'),
    'customer': ('customer', 'customername'),
    'invoice': ('invoice', 'invoiceno', 'invoicenumber'),
    'date': ('invoicedate',),
}
REQUIRED = ('outgoing', 'so', 'customer', 'invoice')
PLACEHOLDERS = {'', 'N/A', 'NA', 'NO OUTGOING#', 'NO OUTGOING', 'NONE', '-', '--'}
OUTGOING_PATTERN = re.compile(r'O\d{2}(?:0[1-9]|1[0-2])-\d{3}')
# Loose form used only for ordering: O2603-059, O2603059, O-2603-059, O2609-0032, O2509-001-1.
ORDER_PATTERN = re.compile(r'O-?(\d{2})(0[1-9]|1[0-2])-?(\d{3,4})(?:-(\d+))?')
MAX_FIELD = 255
MAX_ROWS = 20000


class UploadError(ValueError):
    """The uploaded file cannot be used; the message is safe to show."""


def clean_text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NaT:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel stores invoice numbers like 20260895 as 20260895.0
    elif isinstance(value, (datetime, pd.Timestamp)):
        value = value.strftime('%Y-%m-%d')
    return re.sub(r'\s+', ' ', re.sub(r'_x000[dDaA]_', ' ', str(value))).strip()


def clean_date(value) -> tuple[str, str, str]:
    """Return (value, error, warning). Errors block inserting; warnings need review."""
    if value is None or value is pd.NaT or (isinstance(value, float) and pd.isna(value)):
        return '', '', ''
    try:
        if isinstance(value, (datetime, date, pd.Timestamp)):
            parsed = date(value.year, value.month, value.day)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if not 20000 <= value <= 80000:
                return clean_text(value), 'Invoice Date is not a date', ''
            parsed = date(1899, 12, 30) + timedelta(days=int(value))
        else:
            raw = clean_text(value)
            if not raw:
                return '', '', ''
            # Year-first only: 01/02/2026 could be January or February.
            match = re.fullmatch(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?', raw)
            if not match:
                return raw, 'Invoice Date must be YYYY-MM-DD', ''
            parsed = date(*map(int, match.groups()))
    except (ValueError, TypeError, OverflowError):
        return clean_text(value), 'Invoice Date is not a valid date', ''
    warning = '' if 2000 <= parsed.year < 2050 else 'Invoice Date year looks wrong'
    return parsed.isoformat(), '', warning


def outgoing_key(value: str) -> str:
    return clean_text(value).upper()


def compact_key(value: str) -> str:
    return re.sub(r'[^A-Z0-9]', '', outgoing_key(value))


def is_placeholder(outgoing: str) -> bool:
    return outgoing_key(outgoing) in PLACEHOLDERS


def outgoing_order(value: str):
    """Sort key (YYMM, sequence, suffix) or None when the position cannot be determined."""
    match = ORDER_PATTERN.fullmatch(outgoing_key(value))
    if not match:
        return None
    yy, mm, seq, suffix = match.groups()
    return int(yy + mm), int(seq), int(suffix or 0)


def parse_range(start: str, end: str) -> tuple:
    """Validate the optional From/To outgoing numbers chosen on the upload form."""
    bounds = []
    for label, value in (('From', start), ('To', end)):
        value = clean_text(value)
        if value and outgoing_order(value) is None:
            raise UploadError(f'{label} Outgoing Form# "{value}" is not like O2603-032.')
        bounds.append(outgoing_order(value) if value else None)
    if bounds[0] and bounds[1] and bounds[0] > bounds[1]:
        raise UploadError('From Outgoing Form# must not be after To Outgoing Form#.')
    return tuple(bounds)


def range_position(value: str, bounds: tuple) -> str:
    """'' when inside the range, otherwise the reason the outgoing number is skipped."""
    start, end = bounds
    if not start and not end:
        return ''
    order = outgoing_order(value)
    if order is None:
        return 'format not recognized, position unknown'
    if start and order < start:
        return 'before From'
    if end and order > end:
        return 'after To'
    return ''


def normalize_header(value) -> str:
    return re.sub(r'[^a-z0-9]', '', clean_text(value).lower())


# ---------------------------------------------------------------- reading files

def read_upload(filename: str, data: bytes) -> pd.DataFrame:
    """Read CSV/XLSX into a header-less DataFrame of raw cell values."""
    name = (filename or '').lower()
    if not data:
        raise UploadError('The uploaded file is empty.')
    try:
        if name.endswith('.csv'):
            for encoding in ('utf-8-sig', 'cp1252'):
                try:
                    return pd.read_csv(io.BytesIO(data), header=None, dtype=str, keep_default_na=False,
                                       encoding=encoding)
                except UnicodeDecodeError:
                    continue
            raise UploadError('Could not read the CSV text encoding. Save it as UTF-8 CSV.')
        if name.endswith(('.xlsx', '.xlsm')):
            return pd.read_excel(io.BytesIO(data), header=None, dtype=object, engine='openpyxl')
    except UploadError:
        raise
    except Exception as error:  # pandas/openpyxl raise many types for damaged files
        raise UploadError(f'Could not read the file: {error}') from error
    raise UploadError('Upload a .xlsx or .csv file. (For .xls, open it in Excel and save as .xlsx.)')


def find_columns(raw: pd.DataFrame) -> tuple[int, dict, list]:
    """Locate the header row (first 20 rows) and map keys to column positions."""
    for row_index in range(min(20, len(raw))):
        headers = [normalize_header(v) for v in raw.iloc[row_index]]
        if not any(h in HEADER_ALIASES['outgoing'] for h in headers):
            continue
        found, so_columns = {}, []
        for key, aliases in HEADER_ALIASES.items():
            for alias in aliases:  # alias order = preference
                if alias in headers:
                    found.setdefault(key, headers.index(alias))
                    if key == 'so':
                        so_columns.append(headers.index(alias))
        duplicates = {h for h in headers if h and headers.count(h) > 1}
        duplicates &= {alias for key in found for alias in HEADER_ALIASES[key]}
        if duplicates:
            raise UploadError('Duplicate column headers: ' + ', '.join(sorted(duplicates)))
        missing = [COLUMNS[k] for k in REQUIRED if k not in found]
        if missing:
            raise UploadError('Missing columns: ' + ', '.join(missing))
        return row_index, found, so_columns
    raise UploadError('No "Outgoing Form#" header found in the first 20 rows.')


def parse_rows(raw: pd.DataFrame) -> list[dict]:
    """Clean every data row. Each row keeps its spreadsheet row number."""
    header_index, columns, so_columns = find_columns(raw)
    if len(raw) - header_index - 1 > MAX_ROWS:
        raise UploadError(f'The file has more than {MAX_ROWS} rows.')
    rows = []
    for offset, values in enumerate(raw.iloc[header_index + 1:].itertuples(index=False)):
        values = list(values)
        if not any(clean_text(v) for v in values):
            continue  # blank spreadsheet row
        row = {'source_row': header_index + offset + 2, 'warnings': []}
        for key in ('outgoing', 'so', 'customer', 'invoice'):
            row[key] = clean_text(values[columns[key]])
        row['date'], date_error, date_warning = clean_date(values[columns['date']]) if 'date' in columns else ('', '', '')
        row['errors'] = [date_error] if date_error else []
        if date_warning:
            row['warnings'].append(date_warning)
        alternatives = {clean_text(values[i]) for i in so_columns} - {''}
        if len(alternatives) > 1:
            row['warnings'].append('SO columns disagree: ' + ' / '.join(sorted(alternatives)))
        rows.append(row)
    return rows


# ---------------------------------------------------------------- database

def load_database(connection) -> dict:
    """Index outgoing_records by outgoing number (cleaned, case-insensitive)."""
    result = connection.execute(text(
        'SELECT "WO/SO #", "Customer", "Invoice#", "Outgoing Form#", "Invoice Date" FROM ' + TABLE))
    by_outgoing, compact, invoices, total = defaultdict(set), defaultdict(set), defaultdict(set), 0
    for so, customer, invoice, outgoing, invoice_date in result:
        total += 1
        record = (clean_text(outgoing), clean_text(so), clean_text(customer), clean_text(invoice), clean_text(invoice_date))
        if is_placeholder(record[0]):
            continue
        by_outgoing[outgoing_key(record[0])].add(record)
        compact[compact_key(record[0])].add(record[0])
        if record[3]:
            invoices[record[3].upper()].add(record[0])
    return {'by_outgoing': by_outgoing, 'compact': compact, 'invoices': invoices, 'total_rows': total}


def latest_outgoing(database: dict) -> str:
    """Highest standard outgoing number in the database (shown as a hint for From)."""
    ordered = [(outgoing_order(k), k) for k in database['by_outgoing'] if outgoing_order(k)]
    if not ordered:
        return ''
    key = max(ordered)[1]
    return sorted(database['by_outgoing'][key])[0][0]


def record_tuple(row: dict) -> tuple:
    return tuple(row[k] for k in ('outgoing', 'so', 'customer', 'invoice', 'date'))


def tuple_dict(record: tuple) -> dict:
    return dict(zip(('outgoing', 'so', 'customer', 'invoice', 'date'), record))


# ---------------------------------------------------------------- compare & validate

def compare(rows: list[dict], database: dict, bounds: tuple = (None, None)) -> dict:
    """Split the file into new / changed / unchanged outgoing numbers.
    bounds (from parse_range) limits the comparison to an outgoing-number range."""
    excluded, out_of_range, in_range_rows = [], [], []
    for row in rows:
        if is_placeholder(row['outgoing']):
            excluded.append(row)
        elif reason := range_position(row['outgoing'], bounds):
            out_of_range.append(dict(row, reason=reason))
        else:
            in_range_rows.append(row)
    groups = defaultdict(dict)  # outgoing key -> {tuple: row (first occurrence, with all source rows)}
    for row in in_range_rows:
        entry = groups[outgoing_key(row['outgoing'])].setdefault(record_tuple(row), dict(row, source_rows=[]))
        entry['source_rows'].append(row['source_row'])
        for field in ('warnings', 'errors'):  # a later duplicate may carry its own issue
            entry[field] = list(dict.fromkeys(entry[field] + row[field]))

    new_rows, changed, unchanged = [], [], []
    for key in sorted(groups):
        file_records = groups[key]
        db_records = database['by_outgoing'].get(key)
        if not db_records:
            new_rows.extend(file_records.values())
            continue
        # Outgoing number case is ignored for matching but other fields are compared exactly.
        normalize = lambda record: (outgoing_key(record[0]),) + record[1:]
        file_set = {normalize(t): t for t in file_records}
        db_set = {normalize(t): t for t in db_records}
        if file_set.keys() == db_set.keys():
            unchanged.append(next(iter(file_records))[0])
            continue
        changed.append({
            'outgoing': next(iter(file_records))[0],
            'file_only': [dict(tuple_dict(file_set[k]), source_rows=file_records[file_set[k]]['source_rows'])
                          for k in sorted(file_set.keys() - db_set.keys())],
            'db_only': [tuple_dict(db_set[k]) for k in sorted(db_set.keys() - file_set.keys())],
            'same': len(file_set.keys() & db_set.keys()),
        })
    # With a range, database-only numbers are limited to the same range.
    db_only = sorted(k for k in database['by_outgoing'].keys() - groups.keys() if not range_position(k, bounds))
    new_rows = [dict(r, id=i) for i, r in enumerate(new_rows)]
    return {
        'new_rows': validate(new_rows, database),
        'changed': changed,
        'unchanged': unchanged,
        'excluded': excluded,
        # Unrecognized formats first: they are the ones a person may still want.
        'out_of_range': sorted(out_of_range, key=lambda r: (r['reason'] != 'format not recognized, position unknown', r['source_row'])),
        'db_only': [sorted(database['by_outgoing'][k])[0][0] for k in db_only],
        'stats': {
            'file_rows': len(rows), 'excluded_rows': len(excluded), 'file_outgoing': len(groups),
            'out_of_range_rows': len(out_of_range),
            'out_of_range_outgoing': len({outgoing_key(r['outgoing']) for r in out_of_range}),
            'new_outgoing': len({outgoing_key(r['outgoing']) for r in new_rows}), 'new_rows': len(new_rows),
            'changed_outgoing': len(changed), 'unchanged_outgoing': len(unchanged),
            'db_only_outgoing': len(db_only), 'db_rows': database['total_rows'],
            'db_outgoing': len(database['by_outgoing']),
        },
    }


def clean_submitted(row: dict) -> dict:
    """Re-clean a row edited in the browser. Never trust client-side cleaning."""
    if not isinstance(row, dict):
        raise UploadError('Invalid row data.')
    cleaned = {'id': row.get('id'), 'source_row': row.get('source_row'),
               'selected': bool(row.get('selected')), 'errors': [], 'warnings': []}
    for key in ('outgoing', 'so', 'customer', 'invoice'):
        value = row.get(key, '')
        cleaned[key] = clean_text(value if isinstance(value, (str, int, float)) else '')
    value = row.get('date', '')
    cleaned['date'], error, warning = clean_date(value if isinstance(value, str) else '')
    cleaned['errors'] += [error] if error else []
    cleaned['warnings'] += [warning] if warning else []
    return cleaned


def validate(rows: list[dict], database: dict) -> list[dict]:
    """Attach errors (block insert) and warnings (need review) and a status to each row."""
    groups = defaultdict(list)
    for row in rows:
        groups[outgoing_key(row['outgoing'])].append(row)
    seen = {}
    for row in rows:
        errors, warnings = list(row.get('errors', [])), list(row.get('warnings', []))
        outgoing, key = row['outgoing'], outgoing_key(row['outgoing'])
        if is_placeholder(outgoing):
            errors.append('Outgoing Form# is blank or a placeholder')
        elif key in database['by_outgoing']:
            errors.append('Outgoing Form# already exists in the database')
        else:
            if not OUTGOING_PATTERN.fullmatch(outgoing):
                warnings.append('Nonstandard Outgoing Form#; expected OYYMM-NNN')
            similar = database['compact'].get(compact_key(outgoing), set()) - {outgoing}
            if similar:
                warnings.append('Similar Outgoing Form# in database: ' + ', '.join(sorted(similar)))
        for key_name in ('outgoing', 'so', 'customer', 'invoice', 'date'):
            if len(row[key_name]) > MAX_FIELD:
                errors.append(f'{COLUMNS[key_name]} is longer than {MAX_FIELD} characters')
        for key_name in ('so', 'customer', 'invoice'):
            if not row[key_name]:
                warnings.append('Missing ' + COLUMNS[key_name])
        if not row['date']:
            warnings.append('Missing Invoice Date')
        mapped = database['invoices'].get(row['invoice'].upper(), set()) if row['invoice'] else set()
        if mapped:
            warnings.append('Invoice# already mapped to ' + ', '.join(sorted(mapped)))
        group = groups[key]
        if len({r['customer'] for r in group}) > 1:
            warnings.append('Several customer names for this Outgoing Form#')
        if len({r['date'] for r in group}) > 1:
            warnings.append('Several invoice dates for this Outgoing Form#')
        identity = (key,) + record_tuple(row)[1:]
        if identity in seen:
            warnings.append(f'Duplicate of row {seen[identity]}; inserted once')
        else:
            seen[identity] = row.get('source_row') or row.get('id')
        row['errors'] = list(dict.fromkeys(errors))
        row['warnings'] = list(dict.fromkeys(warnings))
        row['status'] = 'error' if row['errors'] else 'review' if row['warnings'] else 'ready'
    return rows


def check_selection(rows: list[dict]) -> None:
    """All rows of one outgoing number must be inserted together: once an outgoing number
    exists in the database, the remaining rows can no longer be added with this tool."""
    groups = defaultdict(set)
    for row in rows:
        groups[outgoing_key(row['outgoing'])].add(row['selected'])
    for row in rows:
        if len(groups[outgoing_key(row['outgoing'])]) > 1:
            row['errors'].append('Select all rows of this Outgoing Form# or none (delete rows you do not want)')
            row['status'] = 'error'


def insert_rows(connection, rows: list[dict]) -> list[tuple]:
    """Insert selected, de-duplicated rows. Caller owns the transaction."""
    records = list(dict.fromkeys(record_tuple(r) for r in rows if r['selected']))
    if records:
        connection.execute(text(
            'INSERT INTO ' + TABLE + ' ("WO/SO #", "Customer", "Invoice#", "Outgoing Form#", "Invoice Date") '
            'VALUES (:so, :customer, :invoice, :outgoing, :date)'), [tuple_dict(r) for r in records])
    return records
