import json,unittest
from datetime import date
from unittest.mock import patch
from bs4 import BeautifulSoup
from app import fatture_cloud as fic, db, expense_archive as archive
from app.fatture_cloud_matching import resolve,reconcile,invoice_reference,same_supplier
import test_fatture_cloud as cloud_fixture
remote=cloud_fixture.remote


def expense(key='uscita:1',status='paid',store='reburger_maggio',description='Fornitore Uno · fattura INV-10',amount=10000,day='2026-11-05'):
    return dict(key=key,status=status,store=store,description=description,amount=amount,day=day,url='/gestionale/spese-pagamenti',method='Bonifico')


class MatchingTests(unittest.TestCase):
    setUp=cloud_fixture.CloudTests.setUp
    login=cloud_fixture.CloudTests.login
    sql=cloud_fixture.CloudTests.sql
    insert=cloud_fixture.CloudTests.insert
    row=cloud_fixture.CloudTests.row
    csrf=cloud_fixture.CloudTests.csrf
    action=cloud_fixture.CloudTests.action
    def configure(self):
        self.sql("INSERT INTO fic_companies(id,name,vat,start_date) VALUES(1,'Reburger','07547570486','2026-09-01')")
        self.sql("INSERT INTO fic_company_stores VALUES(1,'reburger_maggio')")
        self.sql("INSERT INTO fic_company_stores VALUES(1,'reburger_camaldoli')")
    def test_exact_match_paid_and_idempotent_without_new_money(self):
        self.configure();key=self.insert();entry=expense()
        with db.connect() as conn:
            first=reconcile(conn.cursor(),[entry],'admin')
        self.assertEqual(len(first),1)
        self.assertEqual(self.row(key)['review'],'linked')
        with db.connect() as conn:self.assertEqual(reconcile(conn.cursor(),[entry]),[])
        rows=resolve([self.row(key)],[entry]);self.assertEqual(rows[0]['state'],'paid')
        self.assertEqual(rows[0]['remaining'],0)
        self.assertEqual(rows[0]['paid'][0]['paid'],'2026-11-05')
        with db.connect() as conn:self.assertEqual(fic.archive_rows(conn.cursor()),[])
        self.assertEqual(len(self.sql('SELECT * FROM fic_audit')),1)
    def test_ambiguity_company_amount_reference_and_date_never_auto_settle(self):
        self.configure();key=self.insert()
        for entries in [[expense(description='Fornitore Uno')],[expense(description='Fornitore Uno INV-100')],[expense(store='spinza')],[expense(amount=9900)],[expense(day='2099-01-01')],[expense(day='2026-10-01')],[expense(),expense(key='uscita:2')]]:
            with db.connect() as conn:self.assertEqual(reconcile(conn.cursor(),entries),[],entries)
        self.assertEqual(self.row(key)['review'],'review')
        # Two distinct invoices cannot claim the same existing payment.
        self.insert(key='fic:1:registered:11',data=remote(id=11,date='2026-11-03'))
        with db.connect() as conn:self.assertEqual(reconcile(conn.cursor(),[expense()]),[])
    def test_short_reference_needs_explicit_invoice_label_and_supplier_brand(self):
        self.assertFalse(invoice_reference('12','Saldo 12/11/2026'))
        self.assertFalse(invoice_reference('12','Fornitore Uno fattura 12/11/2026'))
        self.assertFalse(invoice_reference('INV-10','INV-100'))
        self.assertTrue(invoice_reference('12','MARR fattura n. 12'))
        self.assertTrue(same_supplier('MARR SPA','MARR fattura BD12345'))
        self.assertFalse(same_supplier('Fornitore Uno','Fornitore Due INV-10'))
    def test_linked_payment_live_open_paid_removed_and_cycles(self):
        key=self.insert();self.sql("UPDATE fic_documents SET review='linked',target_key='payment:1' WHERE key=?",(key,))
        entry=expense(key='payment:1',status='open',day='2026-11-30')
        self.assertEqual(resolve([self.row(key)],[entry])[0]['state'],'open')
        entry.update(status='paid',day='2026-12-01')
        self.assertEqual(resolve([self.row(key)],[entry])[0]['state'],'paid')
        self.assertTrue(resolve([self.row(key)],[])[0]['broken_link'])
        entry.update(amount=9000)
        self.assertTrue(resolve([self.row(key)],[entry])[0]['broken_link'])
        self.sql('UPDATE fic_documents SET target_key=key WHERE key=?',(key,))
        self.assertTrue(resolve([self.row(key)],[])[0]['broken_link'])
    def test_same_invoice_sources_collapsed_and_counted_once(self):
        self.configure();a=self.insert();b=self.insert(key='fic:1:pending:11',source='pending',data=remote(id=11))
        with db.connect() as conn:self.assertEqual(len(reconcile(conn.cursor(),[expense()])),2)
        rows=resolve([self.row(a),self.row(b)],[expense()])
        self.assertEqual(sum(not r['duplicate_of'] for r in rows),1)
        self.assertTrue(all(r['source_count']==2 and r['state']=='paid' for r in rows))
    def test_paid_tab_includes_linked_paid_and_open_tab_excludes_it(self):
        key=self.insert()
        eid=self.sql('INSERT INTO cash_expenses(store,flow_date,category,supplier,payment_method,amount,notes,created_by) VALUES(?,?,?,?,?,?,?,?)',('reburger_maggio','2026-11-05','Forniture','','Bonifico',100,'Fornitore Uno fattura INV-10','testadmin'))
        self.assertEqual(self.action(key,'link',target='uscita:'+str(eid)).status_code,303)
        self.login(store='ALL')
        page=self.client.get(fic.ROOT+'?tab=paid');s=BeautifulSoup(page.text,'html.parser')
        self.assertEqual(len(s.select('.fc-row')),1)
        self.assertIn('05/11/2026',s.select_one('.fc-row').get_text())
        self.assertEqual(len(BeautifulSoup(self.client.get(fic.ROOT+'?tab=open').text,'html.parser').select('.fc-row')),0)
    def test_settle_registers_actual_once_and_updates_financial_archive(self):
        key=self.insert(data=remote(payments_list=[dict(amount=100)]));version=self.row(key)['version']
        response=self.action(key,'settle',store='reburger_maggio',amount='100',paid_date='2026-11-05',method='Bonifico')
        self.assertEqual(response.status_code,303,response.text)
        self.assertEqual(self.row(key)['review'],'confirmed')
        self.assertEqual(fic.effective(self.row(key))['state'],'paid')
        with db.connect() as conn:
            rows=archive.financial_expenses(conn.cursor(),'reburger_maggio')
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['amount'],100)
        # Repeated submit from the old form is rejected, not a second payment.
        response=self.client.post(fic.ROOT+'/documento',data=dict(csrf=self.csrf(),key=key,version=version,action='settle',store='reburger_maggio',amount='100',paid_date='2026-11-05',method='Bonifico'))
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.action(key,'settle',amount='1',paid_date='2026-11-05',method='Bonifico').status_code,422)
    def test_partial_settlement_and_duplicate_guard(self):
        key=self.insert(data=remote(payments_list=[dict(amount=100)]))
        self.assertEqual(self.action(key,'settle',store='reburger_maggio',amount='40',paid_date='2026-11-05',method='Bonifico').status_code,303)
        self.assertEqual(fic.effective(self.row(key))['state'],'partial')
        self.assertEqual(fic.effective(self.row(key))['remaining'],6000)
        self.assertEqual(self.action(key,'settle',amount='61',paid_date='2026-11-05',method='Bonifico').status_code,422)
        self.assertEqual(self.action(key,'settle',amount='60',paid_date='2099-01-01',method='Bonifico').status_code,422)
    def test_reconcile_endpoint_admin_csrf_and_bank_details_no_ai(self):
        self.configure();key=self.insert()
        self.assertEqual(self.client.post(fic.ROOT+'/riconcilia',data=dict(csrf='bad')).status_code,403)
        self.assertEqual(self.client.post(fic.ROOT+'/riconcilia',data=dict(csrf=self.csrf()),follow_redirects=False).status_code,303)
        with patch.object(fic,'api',return_value={'data':{'attachment_url':'https://secure.fattureincloud.it/a.xml'}}),patch('app.fatture_cloud_xml.retrieve',return_value={'payment_details':[dict(iban='IT60X0542811101000000123456',method='MP05',amount='100.00',due='2026-11-30')]}) as xml:
            r=self.client.get(fic.ROOT+'/dati-pagamento',params=dict(key=key))
            self.assertEqual(r.status_code,200);self.assertEqual(r.json()['details'][0]['iban'],'IT60X0542811101000000123456')
        self.login(2)
        self.assertEqual(self.client.post(fic.ROOT+'/riconcilia',data={}).status_code,403)
        self.assertEqual(self.client.get(fic.ROOT+'/dati-pagamento?key='+key).status_code,403)

    def test_native_payment_keeps_invoice_link_when_archive_uses_posted_expense(self):
        import test_expense_program as program_fixture
        from app import expense_program as program
        program_case=program_fixture.ExpenseProgramTests()
        program_case.setUp();program_case.import_data()
        with db.connect() as conn:fic.schema(conn.cursor())
        # The fixture import creates a 123.45 EUR open native payment for Spinza.
        self.client=program_case.client
        key=self.insert(data=remote(amount=123.45))
        self.assertEqual(self.action(key,'link',target='payment:1').status_code,303)
        before=self.client.get(fic.ROOT+'?document='+key)
        self.assertIn('Da saldare 123,45',before.text)
        response=program.execute('POST','/api/payments/1/pay',dict(actual_amount='123.45',paid_date='2026-11-25',payment_method='Bonifico',__native_action_token='fic-native-test'),dict(username='testadmin',id=1))
        self.assertEqual(response.status_code,200)
        self.login(store='ALL')
        page=self.client.get(fic.ROOT+'?tab=paid&document='+key)
        self.assertEqual(page.status_code,200)
        row=BeautifulSoup(page.text,'html.parser').select_one('.fc-row')
        self.assertIsNotNone(row)
        self.assertIn('Pagata',row.get_text())
        self.assertNotIn('Spesa collegata non trovata',page.text)
        with db.connect() as conn:
            entries=archive.collect(conn.cursor())
        self.assertEqual(len([r for r in entries if r['status']=='paid' and r['amount']==12345]),1)

    def test_unknown_payment_terms_do_not_become_a_paid_invoice(self):
        key=self.insert(data=remote(payments_list=[dict(amount=100,paid_date='2026-11-05',payment_account={'name':'Carta'})]))
        rows=resolve([self.row(key)],[])
        self.assertEqual(rows[0]['state'],'unknown')
        self.assertEqual(rows[0]['paid_cents'],0)
        self.assertEqual(rows[0]['remaining'],10000)

    def test_native_direct_debit_is_paid_without_cash_movement(self):
        import test_expense_program as program_fixture
        from app import expense_program as program
        case=program_fixture.ExpenseProgramTests();case.setUp();case.import_data()
        response=program.execute('POST','/api/payments/1/pay',dict(actual_amount='123.45',paid_date='2026-11-25',payment_method='Addebito bancario',__native_action_token='fic-direct-debit'),dict(username='testadmin',id=1))
        self.assertEqual(response.status_code,200)
        postings=case.sql('SELECT * FROM expense_program_postings')
        self.assertEqual(len(postings),1)
        self.assertEqual(postings[0]['method'],'Addebito bancario')
        self.assertEqual(postings[0]['cash_token'],'')
        self.assertEqual(len(case.sql('SELECT * FROM cash_company_spending')),0)

    def test_cheque_settlement_keeps_reference_and_moves_to_paid(self):
        key=self.insert()
        response=self.action(key,'settle',store='reburger_maggio',amount='100',paid_date='2026-11-05',method='Assegno',payment_reference='1119304457')
        self.assertEqual(response.status_code,303,response.text)
        row=self.row(key);payment=fic.load(row['local_payments'],[])[0]
        self.assertEqual(payment['method'],'Assegno');self.assertEqual(payment['reference'],'1119304457')
        self.assertEqual(fic.effective(row)['state'],'paid')
        self.login(store='ALL')
        page=self.client.get(fic.ROOT+'?document='+key+'&tab=paid')
        self.assertIn('1119304457',page.text)
        self.assertIn('Pagata',page.text)
        with db.connect() as conn:
            entries=archive.financial_expenses(conn.cursor(),'reburger_maggio')
        self.assertEqual(len(entries),1);self.assertEqual(entries[0]['payment_method'],'Assegno')

    def test_native_cheque_payment_does_not_use_cash(self):
        import test_expense_program as program_fixture
        from app import expense_program as program
        case=program_fixture.ExpenseProgramTests();case.setUp();case.import_data()
        response=program.execute('POST','/api/payments/1/pay',dict(actual_amount='123.45',paid_date='2026-11-25',payment_method='Assegno',payment_reference='1119304457',__native_action_token='fic-cheque-test'),dict(username='testadmin',id=1))
        self.assertEqual(response.status_code,200)
        postings=case.sql('SELECT * FROM expense_program_postings')
        self.assertEqual(postings[0]['method'],'Assegno');self.assertEqual(postings[0]['cash_token'],'')
        self.assertEqual(case.sql('SELECT * FROM cash_company_spending'),[])

        data=case.sql('SELECT data FROM expense_program_state WHERE id=1')[0]['data']
        with program.local_copy(data):
            with program.legacy_connect() as legacy:
                self.assertIn('1119304457',legacy.execute('SELECT notes FROM payments WHERE id=1').fetchone()['notes'])
