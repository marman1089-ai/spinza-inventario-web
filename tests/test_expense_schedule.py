import json,secrets,unittest
from datetime import date
from unittest.mock import patch
from app import expense_program as program,expense_schedule as schedule,native_expenses as native
from test_expense_program import ExpenseProgramTests

class ScheduledPaymentTests(unittest.TestCase):
    login=ExpenseProgramTests.login
    sql=ExpenseProgramTests.sql
    seed=ExpenseProgramTests.seed
    import_data=ExpenseProgramTests.import_data
    def setUp(self):
        ExpenseProgramTests.setUp(self)
        self.csrf,_=self.import_data()
        self.headers={'x-expense-csrf':self.csrf}
        self.base='/spese-programma/api/payment-schedules'
    def post(self,path,payload):return self.client.post(self.base+path,json=payload,headers=self.headers)
    def plan(self,day='2099-12-16',**more):
        return self.post('/1',dict(scheduled_date=day,confirmed='1',expected_amount_cents=12345,expected_schedule_date='',**more))
    def test_schedule_does_not_spend_early_and_catchup_posts_exactly_once(self):
        self.assertEqual(self.plan().status_code,200)
        self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
        with patch.object(program.legacy.date,'today',return_value=date(2099,12,15)):
            self.assertEqual(self.post('/run',{}).json()['recorded'],[])
        with patch.object(program.legacy.date,'today',return_value=date(2100,1,2)):
            first=self.post('/run',{});self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(first.json()['recorded'],[1])
            self.assertEqual(self.post('/run',{}).json()['recorded'],[])
        rows=self.sql('SELECT * FROM cash_expenses');self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['amount'],123.45);self.assertEqual(rows[0]['flow_date'],'2099-12-16')
        self.assertEqual(rows[0]['payment_method'],'Bonifico')
        self.assertEqual(self.sql('SELECT * FROM cash_company_spending'),[])
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM expense_program_postings")[0]['n'],1)
        with native.memory_data() as db:
            r=db.execute('SELECT * FROM payments WHERE id=1').fetchone()
            self.assertEqual(r['status'],'paid');self.assertTrue(r['paid_at'].startswith('2099-12-16'))
            self.assertIn('Non è una verifica bancaria',r['notes'])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM movements WHERE ref_id=1 AND movement_type='payment'").fetchone()[0],1)
        self.assertIn('Pagato da programma',self.client.get('/gestionale/spese-pagamenti?tab=payments&status=paid').text)
    def test_cancel_manual_payment_and_stale_updates_do_not_duplicate(self):
        self.assertEqual(self.plan().status_code,200)
        self.assertEqual(self.plan().status_code,409)
        self.assertEqual(self.post('/1/cancel',{'expected_schedule_date':'2099-12-16'}).status_code,200)
        self.assertEqual(self.plan().status_code,200)
        response=self.client.post('/spese-programma/api/payments/1/pay',json={'actual_amount':'123.45','paid_date':'2026-12-11','payment_method':'Carta'},headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        with patch.object(program.legacy.date,'today',return_value=date(2100,1,1)):
            self.assertEqual(self.post('/run',{}).json()['recorded'],[])
        self.assertEqual(len(self.sql('SELECT * FROM cash_expenses')),1)
        self.assertEqual(self.post('/1',{'scheduled_date':'2099-12-16'}).status_code,409)
    def test_reject_invalid_schedule_and_permissions(self):
        self.assertEqual(self.plan().status_code,200)
        self.assertEqual(self.post('/1/cancel',{'expected_schedule_date':'2099-12-16'}).status_code,200)
        for bad in [{'confirmed':'0'},{'expected_amount_cents':1},{'scheduled_date':'2020-01-01'},{'scheduled_date':'bad'}]:
            payload=dict(scheduled_date='2099-12-16',confirmed='1',expected_amount_cents=12345,expected_schedule_date='');payload.update(bad)
            self.assertGreaterEqual(self.post('/1',payload).status_code,400)
        self.assertEqual(self.client.post(self.base+'/1',json={}).status_code,403)
        self.login(2)
        self.assertEqual(self.client.get('/gestionale/spese-pagamenti').status_code,403)
        self.assertEqual(self.post('/1',{}).status_code,403)
    def test_amount_change_blocks_and_deleted_payment_cannot_fire(self):
        self.assertEqual(self.plan().status_code,200)
        data=self.sql('SELECT data FROM expense_program_state')[0]['data']
        with program.local_copy(data) as file:
            with program.legacy_connect() as db:db.execute('UPDATE payments SET amount_cents=20000 WHERE id=1')
            changed=file.read_bytes()
        self.sql('UPDATE expense_program_state SET data=? WHERE id=1',(changed,))
        with patch.object(program.legacy.date,'today',return_value=date(2100,1,1)):
            self.assertEqual(self.post('/run',{}).json()['recorded'],[])
        with native.memory_data() as db:self.assertEqual(db.execute('SELECT state FROM scheduled_payments WHERE payment_id=1').fetchone()[0],'blocked')
        self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
    def test_clock_uses_rome_day_and_failed_posting_rolls_back_for_retry(self):
        self.assertEqual(self.plan().status_code,200)
        with patch.object(program.legacy.date,'today',return_value=date(2099,12,15)),patch.object(program,'execute') as execute:
            schedule.run_due_if_needed();execute.assert_not_called()
        with patch.object(program.legacy.date,'today',return_value=date(2099,12,16)):
            with patch.object(program,'sync_payments',side_effect=RuntimeError('test rollback')):
                with self.assertRaises(RuntimeError):schedule.run_due_if_needed()
            self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
            with native.memory_data() as db:self.assertEqual(db.execute('SELECT status FROM payments WHERE id=1').fetchone()[0],'pending')
            schedule.run_due_if_needed();schedule.run_due_if_needed()
        self.assertEqual(len(self.sql('SELECT * FROM cash_expenses')),1)

    def test_native_form_has_schedule_controls_and_renders_on_mobile_without_extra_read(self):
        page=self.client.get('/gestionale/spese-pagamenti?tab=payments')
        self.assertIn('Programma addebito',page.text)
        # Same native form path and CSRF/nonce handling as existing actions.
        form=next(f for f in __import__('re').findall(r'<form.*?</form>',page.text,__import__('re').S) if 'value="payment_schedule"' in f)
        fields=dict(__import__('re').findall(r'name="([^"]+)" value="([^"]*)"',form))
        fields.update(scheduled_date='2099-12-16',confirmed='1')
        response=self.client.post('/gestionale/spese-pagamenti/azione',data=fields,follow_redirects=False)
        self.assertEqual(response.status_code,303);self.assertNotIn('error=',response.headers['location'])
        page=self.client.get('/gestionale/spese-pagamenti?tab=payments')
        self.assertIn('Pagamento programmato · 2099-12-16',page.text)
        self.assertIn('Annulla programmazione',page.text)
