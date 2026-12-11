import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime

import pandas as pd
from sqlalchemy import text

from app import create_app
from functions.outgoing_map import (UploadError, clean_date, clean_text, compare, outgoing_order, parse_range,
                                    parse_rows, read_upload)
from models.models import db

HEADER = ['Outgoing Form#', 'SO No', 'Customer', 'Invoice#', 'Invoice Date']


def xlsx(rows, header=HEADER, preamble=()):
    buffer = io.BytesIO()
    pd.DataFrame(list(preamble) + [header] + rows).to_excel(buffer, header=False, index=False)
    return buffer.getvalue()


class CleaningTests(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(clean_text('  A_x000D_\nB  \t C '), 'A B C')
        self.assertEqual(clean_text(20260895.0), '20260895')
        self.assertEqual(clean_text(None), '')
        self.assertEqual(clean_text(float('nan')), '')

    def test_clean_date(self):
        self.assertEqual(clean_date(datetime(2026, 12, 9, 13, 5)), ('2026-12-09', '', ''))
        self.assertEqual(clean_date('2026/12/9'), ('2026-12-09', '', ''))
        self.assertEqual(clean_date(46000)[0], '2025-12-09')  # Excel serial
        self.assertEqual(clean_date(''), ('', '', ''))
        self.assertTrue(clean_date('01/02/2026')[1])  # ambiguous: error, not a guess
        self.assertTrue(clean_date('2026-02-30')[1])
        self.assertTrue(clean_date('2099-01-01')[2])

    def test_parse_finds_header_aliases_and_skips_blank_rows(self):
        data = xlsx([['O2612-001', 'SO-1', ' Acme\n Inc ', 'DS-1', datetime(2026, 12, 9)], [None] * 5,
                     ['', 'SO-2', 'B', '', '']], preamble=[['Report title', None, None, None, None]])
        rows = parse_rows(read_upload('export.xlsx', data))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['source_row'], 3)
        self.assertEqual(rows[0]['customer'], 'Acme Inc')
        self.assertEqual(rows[0]['date'], '2026-12-09')

    def test_outgoing_order_and_range(self):
        self.assertEqual(outgoing_order('O2603-059'), (2603, 59, 0))
        self.assertEqual(outgoing_order(' o2603059 '), (2603, 59, 0))
        self.assertEqual(outgoing_order('O2609-0032'), (2609, 32, 0))
        self.assertLess(outgoing_order('O2603-200'), outgoing_order('O2604-001'))
        self.assertLess(outgoing_order('O2509-001'), outgoing_order('O2509-001-1'))
        self.assertIsNone(outgoing_order('For RMA'))
        self.assertIsNone(outgoing_order('O2613-001'))  # month 13
        self.assertEqual(parse_range('', ''), (None, None))
        with self.assertRaisesRegex(UploadError, 'not like'):
            parse_range('abc', '')
        with self.assertRaisesRegex(UploadError, 'must not be after'):
            parse_range('O2605-001', 'O2604-001')

    def test_csv_and_bad_files(self):
        csv = ('\ufeff' + ','.join(HEADER) + '\nO2612-001,SO-1,"A, Inc",DS-1,2026-12-09\n').encode('utf-8')
        self.assertEqual(parse_rows(read_upload('x.csv', csv))[0]['customer'], 'A, Inc')
        with self.assertRaisesRegex(UploadError, 'Missing columns: Customer'):
            parse_rows(read_upload('x.csv', b'Outgoing Form#,SO No,Invoice#\nO1,S,I\n'))
        with self.assertRaisesRegex(UploadError, 'No "Outgoing Form#"'):
            parse_rows(read_upload('x.csv', b'a,b\n1,2\n'))
        with self.assertRaises(UploadError):
            read_upload('x.pdf', b'data')


class OutgoingMapRouteTests(unittest.TestCase):
    def setUp(self):
        self.instance = tempfile.mkdtemp()
        self.app = create_app({'TESTING': True, 'SQLALCHEMY_DATABASE_URI': 'sqlite://', 'SECRET_KEY': 'test-only'})
        self.app.instance_path = self.instance
        self.context = self.app.app_context()
        self.context.push()
        with db.engine.begin() as connection:
            connection.execute(text("ATTACH DATABASE ':memory:' AS public"))
            connection.execute(text('CREATE TABLE public.outgoing_records ("WO/SO #" text, "Customer" text, '
                                    '"Invoice#" text, "Outgoing Form#" text, "Invoice Date" text)'))
            connection.execute(text('INSERT INTO public.outgoing_records VALUES (:so, :c, :i, :o, :d)'), [
                dict(so='SO-10', c='Same Co', i='DS-10', o='O2611-010', d='2026-11-01'),
                dict(so='SO-11', c='Old Co', i='DS-11', o=' o2611-011 ', d=''),
                dict(so='SO-12', c='Db Only', i='DS-12', o='O2611-012', d='2026-11-03'),
                dict(so='SO-13', c='Legacy', i='DS-13', o='O2611013', d=''),
            ])
        self.client = self.app.test_client()
        self.client.get('/outgoing-map/')
        with self.client.session_transaction() as session:
            self.token = session['outgoing_map_csrf']

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.context.pop()
        shutil.rmtree(self.instance, ignore_errors=True)

    def records(self):
        with db.engine.connect() as connection:
            return connection.execute(text('SELECT "Outgoing Form#", "WO/SO #", "Invoice Date" FROM public.outgoing_records '
                                           'ORDER BY 1, 2')).all()

    def upload(self, rows):
        return self.client.post('/outgoing-map/', data={'csrf_token': self.token, 'file': (io.BytesIO(xlsx(rows)), 'export.xlsx')},
                                content_type='multipart/form-data')

    def post(self, url, rows, token=None):
        return self.client.post(url, json={'filename': 'export.xlsx', 'rows': rows},
                                headers={'X-CSRF-Token': token or self.token})

    def test_page_and_sidebar(self):
        html = self.client.get('/outgoing-map/').get_data(as_text=True)
        self.assertIn('Outgoing Form Map', html)
        self.assertIn('aria-current="page" href="/outgoing-map/"', html)
        self.assertNotIn('role="search"', html)
        self.assertIn('type="file"', html)

    def test_upload_shows_diff(self):
        response = self.upload([
            ['O2611-010', 'SO-10', 'Same Co', 'DS-10', '2026-11-01'],      # unchanged
            ['O2611-011', 'SO-11', 'New Name', 'DS-11', '2026-11-02'],     # changed (outgoing case/space ignored)
            ['O2612-001', 'SO-20', 'Acme', 'DS-20', '2026-12-01'],         # new, ready
            ['O2612-001', 'SO-20', 'Acme', 'DS-20', '2026-12-01'],         # exact repeat
            ['O2611-013', 'SO-30', 'Legacy', 'DS-13', ''],                 # new, similar + invoice used
            ['N/A', 'SO-40', 'X', '', ''],                                 # excluded
        ])
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        data = json.loads(html.split('id="om-data">', 1)[1].split('</script>', 1)[0])
        new = {row['outgoing']: row for row in data['rows']}
        self.assertEqual(sorted(new), ['O2611-013', 'O2612-001'])
        self.assertEqual(new['O2612-001']['status'], 'ready')
        self.assertEqual(new['O2612-001']['source_rows'], [4, 5])
        self.assertEqual(new['O2611-013']['status'], 'review')
        self.assertIn('Similar Outgoing Form# in database: O2611013', new['O2611-013']['warnings'])
        self.assertIn('Invoice# already mapped to O2611013', new['O2611-013']['warnings'])
        self.assertIn('New Name', html)  # changed row shown
        self.assertIn('O2611-012', html)  # database only
        self.assertEqual(len(self.records()), 4)  # nothing written by upload

    def test_upload_with_range(self):
        response = self.client.post('/outgoing-map/', content_type='multipart/form-data', data={
            'csrf_token': self.token, 'range_from': 'o2612-002', 'range_to': 'O2701-001',
            'file': (io.BytesIO(xlsx([
                ['O2611-010', 'SO-10', 'Same Co', 'DS-10', '2026-11-01'],   # before From
                ['O2612-001', 'SO-20', 'Acme', 'DS-20', '2026-12-01'],      # before From
                ['O2612-002', 'SO-21', 'Acme', 'DS-21', '2026-12-01'],      # From (inclusive)
                ['O2612003', 'SO-22', 'Acme', 'DS-22', '2026-12-02'],       # compact form, in range
                ['O2701-001', 'SO-23', 'Acme', 'DS-23', '2027-01-02'],      # To (inclusive)
                ['O2701-002', 'SO-24', 'Acme', 'DS-24', '2027-01-02'],      # after To
                ['For RMA', 'SO-25', 'Acme', 'DS-25', '2026-12-03'],        # position unknown
                ['N/A', 'SO-26', 'X', '', ''],                              # no outgoing number
            ])), 'export.xlsx')})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        data = json.loads(html.split('id="om-data">', 1)[1].split('</script>', 1)[0])
        self.assertEqual([r['outgoing'] for r in data['rows']], ['O2612-002', 'O2612003', 'O2701-001'])
        self.assertIn('Skipped by range (4 rows)', html)
        self.assertLess(html.index('format not recognized'), html.index('before From'))
        self.assertNotIn('O2611-012', html.split('id="om-db-only"', 1)[1])  # database-only limited to range
        self.assertIn('range_from=o2612-002', html)  # "change range" link keeps the range

    def test_bad_range_is_rejected(self):
        response = self.client.post('/outgoing-map/', content_type='multipart/form-data', data={
            'csrf_token': self.token, 'range_from': 'O2605-001', 'range_to': 'O2604-001',
            'file': (io.BytesIO(xlsx([['O2612-001', 'SO-1', 'A', 'DS-1', '']])), 'export.xlsx')})
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn('must not be after', html)
        self.assertIn('value="O2605-001"', html)  # input kept

    def test_latest_hint(self):
        # O2611013 (no dash) sorts after O2611-012: position is by month and number, not text.
        self.assertIn('>O2611013</button>', self.client.get('/outgoing-map/').get_data(as_text=True))

    def test_compare_counts(self):
        database = {'by_outgoing': {'O1': {('O1', 'S', 'C', 'I', '')}}, 'compact': {}, 'invoices': {}, 'total_rows': 1}
        result = compare([dict(source_row=2, outgoing='o1', so='S', customer='C', invoice='I', date='', errors=[], warnings=[])], database)
        self.assertEqual(result['stats']['unchanged_outgoing'], 1)
        self.assertEqual(result['new_rows'], [])

    def test_upload_errors(self):
        response = self.client.post('/outgoing-map/', data={'csrf_token': self.token, 'file': (io.BytesIO(b'x'), 'a.pdf')},
                                    content_type='multipart/form-data')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Upload a .xlsx or .csv file', response.get_data(as_text=True))
        response = self.client.post('/outgoing-map/', data={'csrf_token': 'wrong'})
        self.assertEqual(response.status_code, 400)

    def row(self, **values):
        base = dict(id=1, source_row=2, selected=True, outgoing='O2612-001', so='SO-20', customer='Acme', invoice='DS-20', date='2026-12-01')
        return dict(base, **values)

    def test_check_revalidates_edits(self):
        response = self.post('/outgoing-map/check', [self.row(outgoing=' O2611-010 ', date='12/01/2026')])
        result = response.get_json()['rows'][0]
        self.assertEqual(result['outgoing'], 'O2611-010')
        self.assertEqual(result['status'], 'error')
        self.assertIn('Outgoing Form# already exists in the database', result['errors'])
        self.assertIn('Invoice Date must be YYYY-MM-DD', result['errors'])

    def test_push_inserts_selected_and_logs(self):
        rows = [self.row(), self.row(id=2, so='SO-21', invoice='DS-21'), self.row(id=3, outgoing='O2612-002', selected=False),
                self.row(id=4)]  # duplicate of id 1: inserted once
        response = self.post('/outgoing-map/push', rows)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()
        self.assertEqual(body['inserted'], 2)
        self.assertEqual(body['pushed_ids'], [1, 2, 4])
        self.assertIn(('O2612-001', 'SO-20', '2026-12-01'), self.records())
        self.assertNotIn('O2612-002', [r[0] for r in self.records()])
        logs = list((__import__('pathlib').Path(self.instance) / 'outgoing_map_pushes').glob('*.json'))
        self.assertEqual(len(json.loads(logs[0].read_text(encoding='utf-8'))['rows']), 2)
        # The same outgoing number can never be pushed twice.
        again = self.post('/outgoing-map/push', [self.row(so='SO-99')])
        self.assertEqual(again.status_code, 409)
        self.assertEqual(len([r for r in self.records() if r[0] == 'O2612-001']), 2)

    def test_push_is_all_or_nothing(self):
        rows = [self.row(), self.row(id=2, outgoing='O2611-010')]
        response = self.post('/outgoing-map/push', rows)
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('O2612-001', [r[0] for r in self.records()])

    def test_partial_group_selection_blocked(self):
        rows = [self.row(), self.row(id=2, so='SO-21', selected=False)]
        response = self.post('/outgoing-map/push', rows)
        self.assertEqual(response.status_code, 409)
        self.assertIn('Select all rows', response.get_json()['rows'][0]['errors'][0])
        self.assertEqual(len(self.records()), 4)

    def test_push_requires_token_and_selection(self):
        self.assertEqual(self.post('/outgoing-map/push', [self.row()], token='bad').status_code, 400)
        self.assertEqual(self.post('/outgoing-map/push', [self.row(selected=False)]).status_code, 400)
        self.assertEqual(len(self.records()), 4)


if __name__ == '__main__':
    unittest.main()
