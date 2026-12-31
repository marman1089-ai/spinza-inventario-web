"""Company-wide non-cash expenses stay outside store and cash balances."""
import unittest
from bs4 import BeautifulSoup
import test_fatture_cloud as fixture
from app import db, main, expense_archive


class CompanyCardExpenseTests(unittest.TestCase):
    setUp = fixture.CloudTests.setUp
    login = fixture.CloudTests.login
    sql = fixture.CloudTests.sql

    def form(self):
        page = self.client.get('/gestionale/uscite?month_key=2026-12')
        self.assertEqual(page.status_code, 200)
        return BeautifulSoup(page.text, 'html.parser')

    def post(self, method='Carta'):
        return self.client.post('/gestionale/uscite', data={
            'flow_date':'2026-12-30', 'store':'aziende', 'category':'Viaggi e trasferte',
            'supplier':'Italo', 'payment_method':method, 'amount':'299.40',
            'notes':'Italo – biglietto viaggio aziendale, ricevuta TEST-001',
        }, follow_redirects=False)

    def test_company_card_entry_is_paid_once_and_separate(self):
        self.login(store='ALL')
        self.assertIsNotNone(self.form().select_one('form[action="/gestionale/uscite"] option[value=aziende]'))
        r=self.post(); self.assertEqual(r.status_code,303,r.text)
        rows=self.sql('SELECT * FROM cash_expenses')
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['store'],rows[0]['payment_method'],rows[0]['amount']),('aziende','Carta',299.4))
        self.assertEqual(rows[0]['supplier'],'Italo')
        self.assertEqual(rows[0]['category'],'Viaggi e trasferte')
        self.assertEqual(self.sql('SELECT * FROM cash_company_spending'),[])
        self.assertEqual(self.sql('SELECT * FROM cash_treasury_payments'),[])
        self.assertEqual(self.sql('SELECT * FROM cash_entries'),[])
        with db.connect() as conn:
            cur=conn.cursor()
            self.assertEqual(sum(r['amount'] for r in expense_archive.financial_expenses(cur,'ALL')),299.4)
            for store in main.STORES:
                self.assertEqual(expense_archive.financial_expenses(cur,store),[])
        page=self.form()
        self.assertIn('TEST-001',page.get_text())
        self.assertTrue(any([cell.get_text(strip=True)=='Italo' for cell in page.select('td')]))
        self.assertIn('Reburger – spese aziendali',page.get_text())
        archive=self.client.get('/gestionale/tutte-le-spese?store=aziende&status=paid&start=2026-12-29&end=2026-12-31')
        self.assertEqual(archive.status_code,200)
        self.assertIn('299,40',archive.text)
        self.assertIn('TEST-001',archive.text)
        self.assertIn('Uscite gestionale',archive.text)
        for store in main.STORES:
            self.login(store=store)
            self.assertNotIn('TEST-001',self.form().get_text())

    def test_company_payment_rejects_cash_unknown_scope_and_staff(self):
        self.login(store='ALL')
        for method in ('Contanti','', 'sconosciuto'):
            self.assertEqual(self.post(method).status_code,422)
        self.login(store='reburger_camaldoli')
        self.assertIsNone(self.form().select_one('form[action="/gestionale/uscite"] option[value=aziende]'))
        self.assertEqual(self.post().status_code,403)
        self.login(store='ALL')
        r=self.client.post('/set-active-store',data={'multi_store':'1','stores':['reburger_camaldoli','reburger_maggio'],'next_url':'/gestionale/uscite'},follow_redirects=False)
        self.assertEqual(r.status_code,303)
        self.assertIsNone(self.form().select_one('form[action="/gestionale/uscite"] option[value=aziende]'))
        self.assertEqual(self.post().status_code,403)
        self.login(uid=2)
        self.post()
        self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
