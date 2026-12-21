import unittest,json
from unittest.mock import patch
from bs4 import BeautifulSoup
import test_control as fixture
import test_fatture_cloud as cloud_fixture
from app import main, native_expenses


class StoreSelectionTests(unittest.TestCase):
    setUp=cloud_fixture.CloudTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql

    def select_pair(self,next_url='/gestionale?period_type=month&anchor_date=2026-11-20'):
        response=self.client.post('/set-active-store',data={'multi_store':'1','stores':['reburger_camaldoli','reburger_maggio'],'next_url':next_url},follow_redirects=False)
        self.assertEqual(response.status_code,303,response.text)
        return response

    def test_header_persists_pair_and_dashboard_totals_exclude_third_store(self):
        with main.connect() as conn:
            for key,amount in [('spinza',9999),('reburger_camaldoli',100),('reburger_maggio',200)]:
                main._insert_cash_entry_compat(conn.cursor(),key,'2026-11-20','Cash',amount,'','testadmin')
        response=self.select_pair()
        page=self.client.get(response.headers['location'])
        self.assertEqual(page.status_code,200,page.text[:200])
        soup=BeautifulSoup(page.text,'html.parser')
        self.assertEqual({i['value'] for i in soup.select('.brand-store-switch input[name=stores][checked]')},{'reburger_camaldoli','reburger_maggio'})
        self.assertIn('300,00',page.text.replace('300.00','300,00'))
        follow=self.client.get('/chiusure')
        self.assertEqual(len(BeautifulSoup(follow.text,'html.parser').select('.brand-store-switch input[name=stores][checked]')),2)
        for query in [{'multi_store':'1'},{'stores':['invalid'],'multi_store':'1'}]:
            self.assertIn(self.client.post('/set-active-store',data=query).status_code,[403,422])
        self.login(2)
        self.assertEqual(self.client.post('/set-active-store',data={'multi_store':'1','stores':['reburger_camaldoli','reburger_maggio']}).status_code,403)
        self.assertNotIn('multi_store',self.client.get('/inventario').text)

    def test_document_lists_and_verification_obey_global_pair(self):
        for key in ['spinza','reburger_camaldoli','reburger_maggio']:
            self.sql('INSERT INTO closures(store,closure_date,uploaded_by,filename,content_type,data) VALUES(?,?,?,?,?,?)',(key,'2026-11-21','testadmin','original-'+key+'.pdf','application/pdf',b'%PDF'))
        self.select_pair('/chiusure?q=2026-11')
        page=self.client.get('/chiusure?q=2026-11')
        self.assertEqual(page.status_code,200)
        self.assertNotIn('original-spinza.pdf',page.text)
        self.assertIn('original-reburger_camaldoli.pdf',page.text)
        page=self.client.get('/gestionale/verifica-chiusure?start=2026-11-20&end=2026-11-20')
        self.assertEqual(page.status_code,200)
        self.assertEqual({x['value'] for x in BeautifulSoup(page.text,'html.parser').select('#cv-filters input[name=store][checked]')},{'reburger_camaldoli','reburger_maggio'})

    def test_native_expense_read_copy_filters_pair_without_changing_saved_data(self):
        import test_expense_program as expense_fixture
        self.seed=lambda:expense_fixture.ExpenseProgramTests.seed(self)
        expense_fixture.ExpenseProgramTests.import_data(self)
        before=self.sql('SELECT data FROM expense_program_state')[0]['data']
        self.select_pair('/gestionale/spese-pagamenti?tab=payments')
        seen=[];original=native_expenses.view_data
        def capture(database,*args,**kwargs):
            seen.append({row['id'] for row in database.execute('SELECT id FROM stores')})
            return original(database,*args,**kwargs)
        from datetime import date
        with patch.object(main,'_rome_today',return_value=date(2026,11,23)), patch.object(native_expenses,'view_data',side_effect=capture):
            for tab in native_expenses.TABS:
                page=self.client.get('/gestionale/spese-pagamenti',params={'tab':tab})
                self.assertEqual(page.status_code,200,(tab,page.text[:200]))
        self.assertTrue(seen)
        self.assertTrue(all(ids=={2,3} for ids in seen),seen)
        self.assertEqual(self.sql('SELECT data FROM expense_program_state')[0]['data'],before)

    def test_batched_dashboard_totals_preserve_current_previous_today_and_scope(self):
        from datetime import date
        class FixedDate(date):
            @classmethod
            def today(cls):return cls(2026,12,21)
        with main.connect() as conn:
            cur=conn.cursor()
            for store,day,amount in [('spinza','2026-11-20',100),('spinza','2026-11-21',200),('spinza','2026-10-20',50),('spinza','2026-12-21',7),('reburger_camaldoli','2026-11-20',999)]:
                main._insert_cash_entry_compat(cur,store,day,'Cash',amount,'','testadmin')
            with patch.object(main,'date',FixedDate):
                result=main._build_cash_dashboard(cur,'spinza','month','2026-11-20',expense_rows=[])
        totals=result[1]
        self.assertEqual(totals['income_period'],300)
        self.assertEqual(totals['income_previous_period'],50)
        self.assertEqual(totals['income_today'],7)
        self.assertEqual(totals['entries_count'],4)
