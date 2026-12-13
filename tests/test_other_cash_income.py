import re,unittest
from datetime import date
from unittest.mock import patch
import test_control as fixture
from app import main,db,cash_treasury as ct

class OtherCashIncomeTests(unittest.TestCase):
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def setUp(self):
        fixture.ControlTests.setUp(self)
        self.clock=patch.object(main,'_rome_today',return_value=date(2026,12,13));self.clock.start();self.addCleanup(self.clock.stop)
        self.login(store='ALL')
        page=self.client.get('/contanti-nei-negozi/incassi?day=2026-12-13')
        self.assertEqual(page.status_code,200,page.text[:100])
        form=next(f for f in re.findall(r'<form.*?</form>',page.text,re.S) if 'action="/contanti-nei-negozi/altre-entrate"' in f)
        self.fields=dict(re.findall(r'name="([^"]+)" value="([^"]*)"',form))
    def add(self,**changes):
        fields={**self.fields,'day':'2026-12-13','company':'reburger','channel':'Extra Cash','amount':'75',**changes}
        return self.client.post('/contanti-nei-negozi/altre-entrate',data=fields,follow_redirects=False)
    def test_income_posts_once_without_sales_or_counted_receipts_and_is_visible(self):
        self.assertEqual(self.add().status_code,303)
        self.assertEqual(self.add().status_code,303)
        rows=self.sql('SELECT * FROM cash_other_income');self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['store'],rows[0]['channel'],rows[0]['amount_cents']),('','Extra Cash',7500))
        self.assertEqual(self.sql('SELECT * FROM cash_store_receipts'),[])
        self.assertEqual(self.sql('SELECT * FROM cash_entries'),[])
        self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
        balances,income,_=ct.company_cash_balances([],[],[],other_income=rows)
        self.assertEqual(balances[1]['balance'],7500);self.assertEqual(balances[1]['income'],0)
        self.assertEqual(balances[1]['other_income'],7500);self.assertEqual(sum(income.values()),0)
        page=self.client.get('/contanti-nei-negozi/incassi?day=2026-12-13')
        self.assertIn('Extra Cash',page.text);self.assertIn('75,00',page.text)
        page=self.client.get('/contanti-nei-negozi/bilanci')
        self.assertEqual(page.status_code,200);self.assertIn('Altre entrate in contanti',page.text)
    def test_extra_cash_repays_debt_without_becoming_sales(self):
        extra=[dict(day='2026-12-13',store='',company='sc',amount_cents=7500,channel='Extra Cash')]
        receipts=[dict(day='2026-12-12',store='reburger_camaldoli',amount_cents=10000)]
        expenses=[dict(day='2026-12-12',description='Spesa',reburger_cents=0,sc_cents=5000)]
        rows,sales,moves=ct.company_cash_balances(receipts,expenses,[],other_income=extra)
        self.assertEqual((rows[0]['balance'],rows[0]['debt']),(2500,0))
        self.assertEqual(sales.get('spinza',0),0)
        self.assertTrue(any(x['kind']=='Rimborso automatico' and x['amount_cents']==5000 for x in moves))
    def test_validation_permissions_and_deletion(self):
        for bad in [{'company':'invalid'},{'channel':''},{'amount':'0'},{'amount':'-1'},{'day':'2026-12-14'},{'submission':'wrong'}]:
            self.assertEqual(self.add(**bad).status_code,422)
        self.assertEqual(self.sql('SELECT * FROM cash_other_income'),[])
        self.assertEqual(self.add().status_code,303)
        form=dict(csrf=self.fields['csrf'],day='2026-12-13',token=self.fields['submission'])
        self.assertEqual(self.client.post('/contanti-nei-negozi/altre-entrate/elimina',data=form,follow_redirects=False).status_code,303)
        self.assertEqual(self.sql('SELECT * FROM cash_other_income'),[])
        self.assertEqual(self.client.post('/contanti-nei-negozi/altre-entrate',data={}).status_code,403)
        self.login(2)
        self.assertEqual(self.add().status_code,403)
    def test_company_income_does_not_change_cash_expected_in_shops(self):
        self.sql("INSERT INTO cash_treasury_openings VALUES('reburger_camaldoli','2026-12-01',0,'testadmin','2026-12-01')")
        self.assertEqual(self.add().status_code,303)
        with db.connect() as conn:
            _,stream,_,_,_=ct.events(conn.cursor())
        additions=[e for e in stream if e['kind']=='other_income']
        self.assertEqual(len(additions),0)
        self.assertEqual(sum(e['delta'] for e in stream if e['day']<='2026-12-12'),0)
        self.assertEqual(sum(e['delta'] for e in stream if e['day']<='2026-12-13'),0)

    def test_existing_shop_entry_is_migrated_without_duplicate_or_amount_change(self):
        self.sql("INSERT INTO cash_other_income(token,day,store,channel,amount_cents,recorded_by,recorded_at) VALUES('legacy','2026-12-13','reburger_camaldoli','Extra Cash',7500,'test','2026-12-13')")
        with db.connect() as conn:
            ct.ensure_schema(conn.cursor())
            ct.ensure_schema(conn.cursor())
        rows=self.sql('SELECT * FROM cash_other_income')
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['company'],rows[0]['store'],rows[0]['amount_cents']),('reburger','',7500))
        balances,_,_=ct.company_cash_balances([],[],[],other_income=rows)
        self.assertEqual(balances[1]['balance'],7500)
