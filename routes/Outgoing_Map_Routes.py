"""Outgoing Form Map: upload a Ragic export, review the diff with outgoing_records,
edit new rows, and insert outgoing numbers that are not in the database yet."""
import json
import secrets
from datetime import datetime
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, render_template, request, session
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from functions.outgoing_map import (UploadError, check_selection, clean_submitted, clean_text, compare, insert_rows,
                                    latest_outgoing, load_database, parse_range, parse_rows, read_upload, validate)
from models.models import db

outgoing_map_bp = Blueprint('outgoing_map', __name__, url_prefix='/outgoing-map')
MAX_UPLOAD = 25 * 1024 * 1024
MAX_SUBMITTED_ROWS = 20000


def csrf_token():
    return session.setdefault('outgoing_map_csrf', secrets.token_urlsafe(32))


def require_csrf(value):
    if not secrets.compare_digest(csrf_token(), value or ''):
        abort(400, description='This page has expired. Reload it and upload the file again.')


def upload_page(error=None, code=200, range_from='', range_to=''):
    """Upload form; shows the latest outgoing number in the database as a hint for From."""
    try:
        with db.engine.connect() as connection:
            latest = latest_outgoing(load_database(connection))
    except SQLAlchemyError:
        current_app.logger.exception('Outgoing map: could not read the latest outgoing number')
        latest = ''
    return render_template('outgoing_map.html', result=None, error=error, latest=latest,
                           range_from=range_from, range_to=range_to), code


@outgoing_map_bp.get('/')
def index():
    csrf_token()
    # "Upload another file / change range" keeps the previous range filled in.
    return upload_page(range_from=clean_text(request.args.get('range_from', ''))[:50],
                       range_to=clean_text(request.args.get('range_to', ''))[:50])


@outgoing_map_bp.post('/')
def upload():
    require_csrf(request.form.get('csrf_token'))
    range_from = clean_text(request.form.get('range_from', ''))[:50]
    range_to = clean_text(request.form.get('range_to', ''))[:50]
    if (request.content_length or 0) > MAX_UPLOAD:
        return upload_page('The file is larger than 25 MB.', 413, range_from, range_to)
    upload_file = request.files.get('file')
    if not upload_file or not upload_file.filename:
        return upload_page('Choose a .xlsx or .csv file.', 400, range_from, range_to)
    try:
        bounds = parse_range(range_from, range_to)
        rows = parse_rows(read_upload(upload_file.filename, upload_file.read(MAX_UPLOAD + 1)))
    except UploadError as error:
        return upload_page(str(error), 400, range_from, range_to)
    try:
        with db.engine.connect() as connection:
            database = load_database(connection)
    except SQLAlchemyError:
        current_app.logger.exception('Outgoing map: could not read outgoing_records')
        return upload_page('Could not read outgoing_records from the database. Try again.', 503, range_from, range_to)
    result = compare(rows, database, bounds)
    return render_template('outgoing_map.html', result=result, filename=upload_file.filename, error=None,
                           range_from=range_from, range_to=range_to)


def submitted_rows():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, description='Invalid request.')
    require_csrf(request.headers.get('X-CSRF-Token'))
    rows = payload.get('rows')
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SUBMITTED_ROWS:
        abort(400, description='No rows were submitted.')
    try:
        return [clean_submitted(row) for row in rows], str(payload.get('filename') or '')[:255]
    except UploadError as error:
        abort(400, description=str(error))


def response_rows(rows):
    keys = ('id', 'source_row', 'outgoing', 'so', 'customer', 'invoice', 'date', 'selected', 'errors', 'warnings', 'status')
    return [{key: row.get(key) for key in keys} for row in rows]


@outgoing_map_bp.post('/check')
def check():
    rows, _ = submitted_rows()
    try:
        with db.engine.connect() as connection:
            database = load_database(connection)
    except SQLAlchemyError:
        current_app.logger.exception('Outgoing map: check failed')
        return jsonify(ok=False, message='Could not read the database. Try again.'), 503
    rows = validate(rows, database)
    check_selection(rows)
    return jsonify(ok=True, rows=response_rows(rows))


@outgoing_map_bp.post('/push')
def push():
    rows, filename = submitted_rows()
    if not any(row['selected'] for row in rows):
        return jsonify(ok=False, message='Select at least one row to push.', rows=response_rows(rows)), 400
    try:
        with db.engine.begin() as connection:
            if connection.dialect.name == 'postgresql':
                # Blocks concurrent inserts (including a second push) until commit; reads continue.
                connection.execute(text('LOCK TABLE public.outgoing_records IN SHARE ROW EXCLUSIVE MODE'))
            rows = validate(rows, load_database(connection))
            check_selection(rows)
            blocked = [row for row in rows if row['selected'] and row['errors']]
            if blocked:
                raise Blocked(len(blocked))  # leaving the block rolls back and releases the lock
            inserted = insert_rows(connection, rows)
    except Blocked as error:
        return jsonify(ok=False, rows=response_rows(rows),
                       message=f'Nothing was pushed: {error.args[0]} selected row(s) have errors.'), 409
    except SQLAlchemyError:
        current_app.logger.exception('Outgoing map: push failed')
        return jsonify(ok=False, message='Nothing was pushed: the database rejected the insert. Try again.'), 503
    write_audit(filename, inserted)
    current_app.logger.info('Outgoing map: inserted %d rows into outgoing_records from %s', len(inserted), filename)
    pushed_ids = [row['id'] for row in rows if row['selected']]
    return jsonify(ok=True, inserted=len(inserted), pushed_ids=pushed_ids,
                   outgoing=sorted({record[0] for record in inserted}), rows=response_rows(rows),
                   message=f'Pushed {len(inserted)} row(s) for {len({r[0].upper() for r in inserted})} outgoing number(s).')


class Blocked(Exception):
    pass


def write_audit(filename, inserted):
    """Keep a local record of every push so it can be reviewed or reversed."""
    try:
        folder = Path(current_app.instance_path) / 'outgoing_map_pushes'
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        records = [dict(zip(('Outgoing Form#', 'WO/SO #', 'Customer', 'Invoice#', 'Invoice Date'), r)) for r in inserted]
        (folder / f'{stamp}.json').write_text(json.dumps({
            'pushed_at': datetime.now().isoformat(), 'source_file': filename,
            'client': request.remote_addr, 'table': 'public.outgoing_records', 'rows': records,
        }, indent=2), encoding='utf-8')
    except OSError:
        current_app.logger.exception('Outgoing map: could not write the push audit file')
