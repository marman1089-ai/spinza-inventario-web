import json,re
import test_control as fixture
from app import recycle_bin as rb
class RecycleTests(fixture.unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    doc=fixture.ControlTests.doc
    pdf=fixture.ControlTests.pdf
    def restore(self,token=None):
        token=token or self.sql("SELECT token FROM recycle_bin WHERE restored_at='' ORDER BY deleted_at DESC")[0]['token']
        page=self.client.get('/admin/cestino');csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        return self.client.post(f'/admin/cestino/{token}/ripristina',data={'csrf':csrf},follow_redirects=False)
    def test_inventory_all_positions_restore_conflict_no_overwrite_and_permissions(self):
        self.assertEqual(self.client.post(f'/items/{self.pid}/delete',data={'store':'spinza'},follow_redirects=False).status_code,303)
        self.assertEqual(self.sql('SELECT * FROM products WHERE name=?',('Cola',)),[])
        rows=self.sql('SELECT * FROM recycle_bin');self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['deleted_by'],'testadmin')
        # Same name recreated meanwhile: restore must roll back rather than merge or overwrite quantities.
        self.sql("INSERT INTO products(store,category,name,area,location,unit,qty,min_qty) VALUES('spinza','Bibite','Cola','bibite','MAGAZZINO','pz',99,5)")
        self.assertEqual(self.restore().status_code,409)
        self.assertEqual(self.sql('SELECT qty FROM products WHERE name=?',('Cola',))[0]['qty'],99)
        self.sql("DELETE FROM products WHERE name='Cola'")
        self.assertEqual(self.restore().status_code,303)
        self.assertEqual(len(self.sql("SELECT * FROM products WHERE name='Cola'")),2)
        self.assertEqual(self.restore(rows[0]['token']).status_code,303)
        self.assertEqual(len(self.sql("SELECT * FROM products WHERE name='Cola'")),2)
        self.login(2)
        self.assertEqual(self.client.get('/admin/cestino').status_code,403)
        self.assertEqual(self.client.post('/admin/cestino/'+rows[0]['token']+'/ripristina',data={}).status_code,403)
    def test_original_pdf_retained_and_restored_without_ai_or_duplicates(self):
        did=self.doc('chiusure');original=self.sql('SELECT * FROM closures WHERE id=?',(did,))[0]
        self.assertEqual(self.client.post(f'/chiusure/{did}/delete',follow_redirects=False).status_code,303)
        self.assertEqual(self.sql('SELECT * FROM closures WHERE id=?',(did,)),[])
        self.assertEqual(self.restore().status_code,303)
        restored=self.sql('SELECT * FROM closures WHERE id=?',(did,))[0]
        self.assertEqual(bytes(restored['data']),bytes(original['data']))
        self.assertEqual(restored['uploaded_by'],original['uploaded_by'])
        self.assertEqual(self.sql('SELECT * FROM document_ai_jobs'),[])
    def test_closure_restore_finance_once_and_rebuilds_other_shifts(self):
        page=self.client.get('/report-chiusura');csrf=re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
        for nonce,start,end,pos,cash in [('a','10:00','16:00','100','50'),('b','18:00','23:00','200','100')]:
            data=dict(csrf=csrf,store='spinza',closure_date=self.dt,submission=nonce*43,shift_start=start,shift_end=end,cumulative_mode='1',cash_fund_mode='excluded',cash_fund_initial='0',channel=['POS','Cash'],amount=[pos,cash])
            self.assertEqual(self.client.post('/report-chiusura/salva',data=data,follow_redirects=False).status_code,303)
        before=sum(x['amount'] for x in self.sql('SELECT amount FROM cash_entries'))
        rid=self.sql('SELECT id FROM closure_reports ORDER BY id')[0]['id']
        self.assertEqual(self.client.post('/report-chiusura/elimina',data={'csrf':csrf,'store':'spinza','report_id':rid},follow_redirects=False).status_code,303)
        self.assertEqual(self.restore().status_code,303)
        self.assertEqual(len(self.sql('SELECT * FROM closure_reports')),2)
        self.assertAlmostEqual(sum(x['amount'] for x in self.sql('SELECT amount FROM cash_entries')),before)
        self.assertEqual(self.sql('SELECT * FROM closure_report_deleted_tokens'),[])
    def test_bad_csrf_rejected_and_empty_bin_no_payload_display(self):
        page=self.client.get('/admin/cestino');self.assertEqual(page.status_code,200)
        self.assertEqual(self.client.post('/admin/cestino/notreal/ripristina',data={'csrf':'bad'}).status_code,403)

    def test_inventory_count_restore_recovers_following_comparison(self):
        from app import main
        main._ensure_inventory_report_tables()
        for number,observed,previous,received,outgoing in [(1,100,None,None,None),(8,80,100,20,40),(15,60,80,30,50)]:
            head=self.sql("INSERT INTO inventory_period_count_headers(store,area,counted_at,username,created_at) VALUES('spinza','bibite',?,'testadmin',?)",(f'2026-11-{number:02} 12:00:00',self.dt))
            self.sql("INSERT INTO inventory_period_count_lines(count_id,product_id,category,name,unit,observed,previous,received,outgoing) VALUES(?,?,'Bibite','Cola','pz',?,?,?,?)",(head,self.pid,observed,previous,received,outgoing))
        headers=self.sql('SELECT id FROM inventory_period_count_headers ORDER BY id');middle=headers[1]['id'];last=headers[2]['id']
        page=self.client.get(f'/inventario/report?area=bibite&store=spinza&id={middle}')
        token=re.search(r'name="delete_token" value="([^"]+)"',page.text)[1]
        r=self.client.post(f'/inventario/report/{middle}/elimina',data={'store':'spinza','area':'bibite','delete_token':token},follow_redirects=False)
        self.assertEqual(r.status_code,303,r.text)
        self.assertEqual(self.sql('SELECT previous FROM inventory_period_count_lines WHERE count_id=?',(last,))[0]['previous'],100)
        self.assertEqual(self.restore().status_code,303)
        line=self.sql('SELECT * FROM inventory_period_count_lines WHERE count_id=?',(last,))[0]
        self.assertEqual((line['previous'],line['received'],line['outgoing']),(80,30,50))
        self.assertEqual(len(self.sql('SELECT * FROM inventory_period_count_headers')),3)

    def test_archive_failure_rolls_back_the_deletion(self):
        from unittest.mock import patch
        with patch.object(rb,'pack',side_effect=ValueError('storage failure')):
            with self.assertRaises(ValueError):
                self.client.post(f'/items/{self.pid}/delete',data={'store':'spinza'},follow_redirects=False)
        self.assertEqual(len(self.sql("SELECT * FROM products WHERE name='Cola'")),2)
        self.assertEqual(self.sql('SELECT * FROM recycle_bin'),[])
