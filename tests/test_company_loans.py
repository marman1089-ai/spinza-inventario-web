import re
import secrets
import unittest
import test_control as fixture
from app.cash_treasury import ensure_schema

class CompanyLoanPageTests(unittest.TestCase):
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def setUp(self):
        fixture.ControlTests.setUp(self)
        from app import db
        with db.connect() as c:
            ensure_schema(c.cursor())
            ensure_schema(c.cursor())

    def test_external_loan_saves_once_without_changing_cash_sources(self):
        self.sql("INSERT INTO cash_store_receipts VALUES('reburger_maggio','2026-11-01',20000,'admin')")
        page=self.client.get('/contanti-nei-negozi/bilanci')
        self.assertEqual(page.status_code,200)
        self.assertIn('Pagato con altri fondi',page.text)
        payload=dict(csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1],submission=secrets.token_urlsafe(32),day='2026-11-02',lender='reburger',borrower='sc',amount='1.000,50',notes='Test',funding='external')
        for _ in range(2):
            r=self.client.post('/contanti-nei-negozi/bilanci/prestiti',data=payload,follow_redirects=False)
            self.assertEqual(r.status_code,303,r.text)
        rows=self.sql('SELECT * FROM cash_company_loans')
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['amount_cents'],rows[0]['funding']),(100050,'external'))
        self.assertEqual(len(self.sql('SELECT * FROM cash_store_receipts')),1)
        self.assertEqual(len(self.sql('SELECT * FROM cash_company_spending')),0)
        self.assertEqual(self.client.get('/contanti-nei-negozi/bilanci').status_code,200)
        payload.update(submission=secrets.token_urlsafe(32),funding='invalid')
        self.assertEqual(self.client.post('/contanti-nei-negozi/bilanci/prestiti',data=payload).status_code,422)
        self.assertEqual(len(self.sql('SELECT * FROM cash_company_loans')),1)

    def test_daily_history_month_filter_and_readonly_balances(self):
        self.sql("INSERT INTO cash_store_receipts VALUES('reburger_maggio','2026-11-01',100000,'admin')")
        self.sql("INSERT INTO cash_company_spending VALUES('history-one','2026-11-01','Acquisto forno',0,20000,'admin')")
        self.sql("INSERT INTO cash_company_spending VALUES('history-two','2026-11-02','Pagamento tecnico',0,30000,'admin')")
        page=self.client.get('/contanti-nei-negozi/bilanci?month=2026-11')
        self.assertEqual(page.status_code,200)
        for text in ['02/11/2026','Pagamento tecnico','Copertura spese:','Debito residuo','Posizione netta','-500,00','-200,00']:
            self.assertIn(text,page.text)
        self.assertEqual(len(self.sql('SELECT * FROM cash_company_spending')),2)
        self.assertEqual(self.sql('SELECT * FROM cash_company_loans'),[])
        other=self.client.get('/contanti-nei-negozi/bilanci?month=2026-12')
        self.assertEqual(other.status_code,200)
        self.assertNotIn('Pagamento tecnico',other.text)
        self.assertIn('-500,00',other.text)
        self.assertEqual(self.client.get('/contanti-nei-negozi/bilanci?month=bad').status_code,422)
        self.login(2)
        self.assertEqual(self.client.get('/contanti-nei-negozi/bilanci').status_code,403)

    def test_history_contains_only_loan_operations_but_keeps_payment_causes(self):
        self.sql("INSERT INTO cash_store_receipts VALUES('reburger_maggio','2026-11-01',100000,'admin')")
        self.sql("INSERT INTO cash_company_spending VALUES('loan-trigger','2026-11-02','Tecnico del forno',0,30000,'admin')")
        self.sql("INSERT INTO cash_company_spending VALUES('ordinary-only','2026-11-03','Normale acquisto senza prestito',1000,0,'admin')")
        self.sql("INSERT INTO cash_store_receipts VALUES('reburger_maggio','2026-11-03',5000,'admin')")
        self.sql("INSERT INTO cash_store_receipts VALUES('spinza','2026-11-04',5000,'admin')")
        page=self.client.get('/contanti-nei-negozi/bilanci?month=2026-11')
        self.assertEqual(page.status_code,200)
        self.assertIn('02/11/2026',page.text)
        self.assertIn('04/11/2026',page.text)
        self.assertNotIn('01/11/2026',page.text)
        self.assertNotIn('03/11/2026',page.text)
        self.assertNotIn('Normale acquisto senza prestito',page.text)
        self.assertNotIn('Pagamento spesa',page.text)
        self.assertNotIn('Incassi contati',page.text)
        self.assertIn('Copertura spese: Tecnico del forno',page.text)
        self.assertIn('Rimborso automatico',page.text)
        self.assertIn('posizione prestiti',page.text)
        self.assertEqual(len(self.sql('SELECT * FROM cash_company_spending')),2)
        self.assertEqual(len(self.sql('SELECT * FROM cash_store_receipts')),3)
