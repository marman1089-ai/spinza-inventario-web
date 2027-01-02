import re,unittest
from datetime import date
from unittest.mock import patch
import test_control as fixture
from app import main,db,cash_treasury as ct

class CompanyCountAdjustmentTests(unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def prepare(self):
        self.clock=patch.object(main,'_rome_today',return_value=date(2027,1,2));self.clock.start();self.addCleanup(self.clock.stop)
        with db.connect() as c:ct.ensure_schema(c.cursor())
        self.login(store='ALL')
        self.sql("INSERT INTO cash_store_receipts(store,day,amount_cents,counted_by) VALUES('reburger_camaldoli','2027-01-02',248030,'testadmin')")
        page=self.client.get('/contanti-nei-negozi/bilanci');self.assertEqual(page.status_code,200)
        form=next(f for f in re.findall(r'<form.*?</form>',page.text,re.S) if 'action="/contanti-nei-negozi/bilanci/rettifica-conteggio"' in f)
        self.fields=dict(re.findall(r'name="([^"]+)" value="([^"]*)"',form))
        self.fields.update(company='reburger',counted='2420',notes='Conteggio reale confermato, differenza non identificata.')
    def test_exact_balance_audit_idempotency_undo_and_unchanged_income_expenses(self):
        self.prepare();url='/contanti-nei-negozi/bilanci/rettifica-conteggio'
        self.assertEqual(self.client.post(url,data=self.fields,follow_redirects=False).status_code,303)
        self.assertEqual(self.client.post(url,data=self.fields,follow_redirects=False).status_code,303)
        rows=self.sql('SELECT * FROM cash_company_count_adjustments');self.assertEqual(len(rows),1);r=rows[0]
        self.assertEqual((r['previous_cents'],r['counted_cents'],r['delta_cents']),(248030,242000,-6030))
        receipts=self.sql('SELECT * FROM cash_store_receipts');balances,_,_=ct.company_cash_balances(receipts,[],[],adjustments=rows)
        self.assertEqual((balances[1]['balance'],balances[1]['income'],balances[1]['spent'],balances[1]['other_income']),(242000,248030,0,0))
        self.assertEqual(self.sql('SELECT * FROM cash_company_spending'),[]);self.assertEqual(self.sql('SELECT * FROM cash_entries'),[])
        page=self.client.get('/contanti-nei-negozi/bilanci');self.assertIn('2420,00 €',page.text);self.assertIn('-60,30 €',page.text)
        self.assertEqual(self.client.post(url+'/elimina',data={'csrf':self.fields['csrf'],'token':r['token']},follow_redirects=False).status_code,303)
        self.assertEqual(self.sql('SELECT * FROM cash_company_count_adjustments'),[])
        self.assertTrue(self.sql('SELECT * FROM recycle_bin'))
    def test_stale_balance_csrf_and_employee_cannot_force_a_total(self):
        self.prepare();url='/contanti-nei-negozi/bilanci/rettifica-conteggio'
        self.assertEqual(self.client.post(url,data={**self.fields,'expected_reburger':'248000'}).status_code,409)
        self.assertEqual(self.client.post(url,data={**self.fields,'csrf':'wrong'}).status_code,403)
        self.assertEqual(self.client.post(url,data={**self.fields,'counted':'-1'}).status_code,422)
        self.login(2);self.assertEqual(self.client.post(url,data=self.fields).status_code,403)
        self.assertEqual(self.sql('SELECT * FROM cash_company_count_adjustments'),[])
    def test_later_receipts_accumulate_after_count_without_changing_other_company(self):
        receipts=[{'day':'2027-01-02','store':'reburger_camaldoli','amount_cents':248030},{'day':'2027-01-03','store':'reburger_camaldoli','amount_cents':10000}]
        adj=[{'day':'2027-01-02','company':'reburger','delta_cents':-6030,'notes':'Conteggio fisico'}]
        rows,_,_,timeline=ct.company_cash_balances(receipts,[],[],include_days=True,adjustments=adj)
        self.assertEqual(rows[1]['balance'],252000);self.assertEqual(rows[0]['balance'],0);self.assertEqual(rows[1]['spent'],0)
        self.assertTrue(any(e['kind']=='Rettifica conteggio' for d in timeline for e in d['events']))
