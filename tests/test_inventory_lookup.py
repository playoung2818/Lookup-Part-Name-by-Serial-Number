import unittest
from unittest.mock import patch, Mock
import requests
from app import create_app


def payload():
    return dict(ok=True, schema_version=1, loaded_at='2026-10-08T15:00:00', item='RAM', canonical_item='RAM',
        on_hand=20, on_hand_wip=13,
        so_columns=['QB Num','Item','Qty(-)','Picked'], so_rows=[{'QB Num':'SO-20261234','Item':'RAM','Qty(-)':'10','Picked':'Partial'}],
        receiving_columns=['Date','Inv#','Qty'], receiving_rows=[{'Date':'2026-10-08','Inv#':'123','Qty':'2'}],
        inv_status_columns=['Part_Number','On Hand','On Hand - WIP'], inv_status_rows=[{'Part_Number':'RAM','On Hand':'20','On Hand - WIP':'13'}])


class InventoryLookupTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({'TESTING':True, 'SECRET_KEY':'test', 'SQLALCHEMY_DATABASE_URI':'sqlite:///:memory:', 'MRP_BASE_URL':'http://mrp.test:5002'})
        self.client = self.app.test_client()

    def response(self, value=None):
        response = Mock()
        response.json.return_value = value or payload()
        return response

    def test_item_lookup_is_read_only_and_item_only(self):
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response()) as get:
            response = self.client.get('/inventory_count?item=RAM&so=SO-OTHER')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'13', response.data)
        self.assertIn(b'SO-20261234', response.data)
        self.assertIn(b'Receiving records', response.data)
        self.assertNotIn(b'name="so"', response.data)
        self.assertNotIn(b'physical_qty', response.data)
        self.assertNotIn(b'Save count', response.data)
        self.assertEqual(get.call_args.args[0], 'http://mrp.test:5002/api/inventory-lookup')
        self.assertEqual(get.call_args.kwargs['params'], {'item':'RAM'})
        self.assertEqual(self.client.post('/inventory_count', data={}).status_code, 405)

    def test_home_is_search_only_with_link_to_all_inventory(self):
        with patch('routes.Inventory_Count_Routes.requests.get') as get:
            response = self.client.get('/')
        get.assert_not_called()  # the homepage is just the search box
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'global-search-home', response.data)
        self.assertEqual(response.data.count(b'id="global-search-input"'), 1)
        self.assertIn(b'data-autofocus', response.data)
        self.assertIn(b'href="/inventory-count">Browse all inventory', response.data)
        self.assertNotIn(b'Inventory status', response.data)

    def test_initial_page_lists_items(self):
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response()):
            response = self.client.get('/inventory_count')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Inventory status', response.data)
        self.assertIn(b'item=RAM', response.data)

    def test_operational_quantity_columns_are_hidden(self):
        hidden = ['Awaiting Pick Qty', 'Physically Shipped Qty', 'Source Outstanding Qty']
        data = payload()
        data['so_columns'].extend(['Picked (WIP)', 'On Hand - WIP'])
        data['so_rows'][0].update({'Picked (WIP)': 'WIP_VISIBLE', 'On Hand - WIP': 'SO_STOCK_HIDDEN'})
        for prefix in ['so', 'inv_status']:
            data[prefix + '_columns'].extend(hidden)
            data[prefix + '_rows'][0].update({column: 'HIDDEN_VALUE' for column in hidden})
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response(data)):
            for url in ['/inventory_count', '/inventory_count?item=RAM']:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                for column in hidden:
                    self.assertNotIn(column.encode(), response.data)
                self.assertNotIn(b'HIDDEN_VALUE', response.data)
                self.assertIn(b'RAM', response.data)
                if 'item=' in url:
                    self.assertIn(b'<th scope="col" class="col-picked-wip">Picked (WIP)</th>', response.data)
                    self.assertIn(b'WIP_VISIBLE', response.data)
                    self.assertNotIn(b'<th scope="col">On Hand - WIP</th>', response.data)
                    self.assertNotIn(b'SO_STOCK_HIDDEN', response.data)
                else:
                    self.assertIn(b'<th scope="col">On Hand - WIP</th>', response.data)

    def test_picked_status_partial_highlight_and_collapsed_ordered_qty(self):
        data = payload()
        data['so_columns'] = ['QB Num', 'Ordered Qty', 'Picked (WIP)', 'Picked']
        data['so_rows'] = [
            {'QB Num': 'SO-PARTIAL', 'Ordered Qty': '3.0', 'Picked (WIP)': '1', 'Picked': 'Partial'},
            {'QB Num': 'SO-FULL', 'Ordered Qty': '3.0', 'Picked (WIP)': '3', 'Picked': 'Partial'},
            {'QB Num': 'SO-NONE', 'Ordered Qty': '3.0', 'Picked (WIP)': '0', 'Picked': 'Picked'},
        ]
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response(data)):
            html = self.client.get('/inventory_count?item=RAM').get_data(as_text=True)
        self.assertIn('ordered-collapsed', html)
        self.assertIn('<td class="qb-partial" title="Partially picked: 1 of 3.0">SO-PARTIAL</td>', html)
        self.assertIn('<td>SO-FULL</td>', html)
        self.assertIn('<td>SO-NONE</td>', html)
        self.assertNotIn('<td>Partial</td>', html)
        self.assertEqual(html.count('<td>Picked</td>'), 2)
        self.assertEqual(html.count('<td>No</td>'), 1)

    def test_reload_preserves_item_and_requests_mrp_refresh(self):
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response()) as get:
            self.client.get('/inventory_count?item=RAM&reload=1')
        self.assertEqual(get.call_args.kwargs['params'], {'item':'RAM','reload':'1'})

    def test_upstream_failure_never_shows_zero_stock(self):
        with patch('routes.Inventory_Count_Routes.requests.get', side_effect=requests.ConnectionError('offline')):
            response = self.client.get('/inventory_count?item=RAM')
        self.assertEqual(response.status_code, 503)
        self.assertIn(b'MRP inventory data is unavailable', response.data)
        self.assertNotIn(b'metric-value', response.data)

    def test_null_quantities_are_not_recalculated(self):
        data = payload()
        data['on_hand_wip'] = None
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response(data)):
            response = self.client.get('/inventory_count?item=RAM')
        self.assertEqual(response.status_code, 200)
        self.assertIn('—'.encode(), response.data)
        self.assertIn(b'Missing values are not treated as zero', response.data)

    def test_item_suggestions_are_mrp_only(self):
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response({'ok':True,'items':['RAM','RAM-2']})) as get:
            response = self.client.get('/inventory_count/item-suggest?q=RA')
        self.assertEqual(response.json, {'ok':True,'items':['RAM','RAM-2']})
        self.assertEqual(get.call_args.args[0], 'http://mrp.test:5002/api/item_suggest')

    def test_html_is_escaped(self):
        data = payload()
        data['so_rows'][0]['Item'] = '<script>alert(1)</script>'
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response(data)):
            response = self.client.get('/inventory_count?item=RAM')
        self.assertIn(b'&lt;script&gt;', response.data)
        self.assertNotIn(b'<script>alert(1)</script>', response.data)

    def test_invalid_contract_is_rejected(self):
        data = payload()
        data['schema_version'] = 99
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response(data)):
            self.assertEqual(self.client.get('/inventory_count?item=RAM').status_code, 503)

    def test_items_use_the_global_search_and_reload_stays_on_page(self):
        with patch('routes.Inventory_Count_Routes.requests.get', return_value=self.response()):
            response = self.client.get('/inventory_count?item=RAM')
        sidebar = response.data.split(b'<aside class="app-sidebar"', 1)[1].split(b'</aside>', 1)[0]
        self.assertNotIn(b'Reload MRP data', sidebar)
        self.assertIn(b'Reload MRP data', response.data)
        self.assertNotIn(b'name="item"', response.data)  # no separate item search box
        self.assertEqual(response.data.count(b'role="search"'), 1)
        self.assertIn(b'id="global-search-input" name="q"', response.data)
        self.assertIn(b'value="RAM"', response.data)  # current item prefilled
        self.assertIn(b'Inventory for <span class="results-query">RAM</span>', response.data)

    def test_suggest_items_and_exact_item(self):
        from routes.Inventory_Count_Routes import suggest_items, exact_item
        response = self.response({'ok': True, 'items': ['7443P', '7443P-1', 5, '']})
        with self.app.app_context(), patch('routes.Inventory_Count_Routes.requests.get', return_value=response) as get:
            self.assertEqual(suggest_items('7443'), ['7443P', '7443P-1'])
            self.assertEqual(exact_item(' 7443p '), '7443P')
            self.assertIsNone(exact_item('7443'))
            self.assertEqual(get.call_args.args[0], 'http://mrp.test:5002/api/item_suggest')
        with self.app.app_context(), patch('routes.Inventory_Count_Routes.requests.get',
                                           side_effect=requests.ConnectionError('down')):
            self.assertEqual(suggest_items('7443'), [])
            self.assertIsNone(exact_item('7443P'))

if __name__ == '__main__':
    unittest.main()
