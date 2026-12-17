import re
import test_expense_program as fixture
from app import expense_program as program
class RecycleProgramTests(fixture.unittest.TestCase):
    setUp=fixture.ExpenseProgramTests.setUp
    login=fixture.ExpenseProgramTests.login
    sql=fixture.ExpenseProgramTests.sql
    seed=fixture.ExpenseProgramTests.seed
    import_data=fixture.ExpenseProgramTests.import_data
    def test_paid_expense_restore_keeps_later_records_and_cash_once(self):
        csrf,_=self.import_data()
        headers={'x-expense-csrf':csrf}
        r=self.client.post('/spese-programma/api/payments/1/pay',json={'actual_amount':'120','paid_date':'2026-11-23','payment_method':'Contanti'},headers=headers)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.client.delete('/spese-programma/api/payments/1',headers=headers).status_code,200)
        self.assertEqual(self.sql('SELECT * FROM cash_expenses'),[])
        self.assertEqual(len(self.sql('SELECT * FROM recycle_bin')),1)
        r=self.client.post('/spese-programma/api/payments',headers=headers,json={'store_id':1,'description':'Nuova spesa dopo cancellazione','amount':'25'})
        self.assertEqual(r.status_code,201,r.text)
        row=self.sql('SELECT * FROM recycle_bin')[0]
        page=self.client.get('/admin/cestino');token=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        r=self.client.post('/admin/cestino/'+row['token']+'/ripristina',data={'csrf':token},follow_redirects=False)
        self.assertEqual(r.status_code,303,r.text)
        with program.local_copy(self.sql('SELECT data FROM expense_program_state')[0]['data']):
            with program.legacy_connect() as conn:
                rows=conn.execute('SELECT * FROM payments').fetchall()
                self.assertTrue(any(r['description']=='Nuova spesa dopo cancellazione' for r in rows))
                self.assertEqual(conn.execute('SELECT amount_cents FROM payments WHERE id=1').fetchone()[0],12000)
        self.assertEqual(len(self.sql('SELECT * FROM cash_expenses')),1)
        self.assertEqual(len(self.sql('SELECT * FROM cash_company_spending')),1)

    def test_fixed_expense_archive_can_restore_active_status(self):
        csrf,_=self.import_data();headers={'x-expense-csrf':csrf}
        self.assertEqual(self.client.delete('/spese-programma/api/fixed-expenses/2',headers=headers).status_code,200)
        row=self.sql('SELECT * FROM recycle_bin')[0]
        page=self.client.get('/admin/cestino');token=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        self.assertEqual(self.client.post('/admin/cestino/'+row['token']+'/ripristina',data={'csrf':token},follow_redirects=False).status_code,303)
        with program.local_copy(self.sql('SELECT data FROM expense_program_state')[0]['data']):
            with program.legacy_connect() as conn:self.assertEqual(conn.execute('SELECT active FROM fixed_expenses WHERE id=2').fetchone()[0],1)
