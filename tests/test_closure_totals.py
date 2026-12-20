import json
from unittest.mock import patch
import test_control as fixture
from app.closure_totals import normalize
from app import document_jobs as jobs
class ClosureTotalsTests(fixture.unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    doc=fixture.ControlTests.doc
    pdf=fixture.ControlTests.pdf
    def result(self):
        return dict(date='2026-12-16',printed_date='2026-12-16',supplier='Reburger Camaldoli',currency='EUR',
                    text='Chiusura giornaliera',amount=2060.31,gross_sales=2060.31,voided_sales=29.40,returns=0,fiscal_net=2030.91,
                    cash=25.50,card=1189.35,card_net=1159.95,tickets=845.46,uncollected=None,totals_basis='net',warnings=[],lines=[])
    def test_real_receipt_net_and_pos_not_double_subtracted(self):
        result=normalize(self.result());self.assertEqual(result['amount'],2030.91);self.assertEqual(result['card'],1159.95)
        self.assertEqual(normalize(result),result)
        self.assertEqual(result['cash'],25.5);self.assertEqual(result['tickets'],845.46)
    def test_only_explicitly_gross_totals_are_reduced_and_unknown_channel_not_guessed(self):
        result=normalize(dict(amount=100,gross_sales=100,voided_sales=10,returns=5,totals_basis='gross',cash=40,card=60))
        self.assertEqual(result['amount'],85);self.assertEqual(result['cash'],40);self.assertEqual(result['card'],60)
        result=normalize(dict(amount=85,gross_sales=100,voided_sales=10,returns=5,totals_basis='net'))
        self.assertEqual(result['amount'],85)
    def test_extraction_is_stored_with_rectifications_without_changing_original_or_date(self):
        did=self.doc('chiusure');self.sql("INSERT INTO document_submissions(kind,doc_id,username,state,updated_at) VALUES('chiusure',?,'testadmin','automatic',?)",(did,jobs.stamp()));original=self.sql('SELECT data FROM closures WHERE id=?',(did,))[0]['data']
        with patch.object(jobs,'extract_document',return_value=self.result()):jobs.run_document('chiusure',did)
        row=self.sql("SELECT * FROM digital_documents WHERE kind='chiusure' AND doc_id=?",(did,))[0]
        self.assertEqual(row['amount'],2030.91);self.assertEqual(row['doc_date'],'2026-12-16')
        details=json.loads(self.sql("SELECT details_json FROM document_details WHERE kind='chiusure' AND doc_id=?",(did,))[0]['details_json'])
        self.assertEqual(details['voided_sales'],29.4);self.assertEqual(details['card'],1159.95)
        self.assertEqual(bytes(original),bytes(self.sql('SELECT data FROM closures WHERE id=?',(did,))[0]['data']))
        page=self.client.get(f'/schede/chiusure/{did}')
        self.assertIn('Rettifiche della chiusura',page.text);self.assertIn('2030,91',page.text);self.assertIn('1159,95',page.text)
        self.assertIn('29,40',page.text)
    def test_admin_can_correct_payment_and_void_fields_with_version_history(self):
        did=self.doc('chiusure')
        self.sql("INSERT INTO document_submissions(kind,doc_id,username,state,updated_at) VALUES('chiusure',?,'testadmin','automatic',?)",(did,jobs.stamp()))
        with patch.object(jobs,'extract_document',return_value=self.result()):jobs.run_document('chiusure',did)
        revision=self.sql("SELECT revision FROM digital_documents WHERE kind='chiusure' AND doc_id=?",(did,))[0]['revision']
        r=self.client.post(f'/documenti/chiusure/{did}/salva',data={'revision':revision,'doc_date':'2026-12-16','supplier':'Reburger Camaldoli','amount':'2030.91','currency':'EUR','confirm':'1','closing_card':'1159.95','closing_voided_sales':'29.40','closing_fiscal_net':'2030.91'},follow_redirects=False)
        self.assertEqual(r.status_code,303,r.text)
        details=json.loads(self.sql("SELECT details_json FROM document_details WHERE kind='chiusure' AND doc_id=?",(did,))[0]['details_json'])
        self.assertEqual(details['card'],1159.95);self.assertEqual(details['voided_sales'],29.4)
        self.assertGreaterEqual(len(self.sql('SELECT * FROM digital_document_versions WHERE doc_id=?',(did,))),2)

    def test_signed_returns_are_deductions_and_printed_net_can_be_negative(self):
        result=normalize(dict(amount=100,gross_sales=100,voided_sales=-10,returns=-5,totals_basis='gross'))
        self.assertEqual(result['amount'],85)
        result=normalize(dict(amount=5,fiscal_net=-5,card_net=-5))
        self.assertEqual(result['amount'],-5);self.assertEqual(result['card'],-5)

    def test_camaldoli_19_fiscal_electronic_not_overwritten_by_smaller_terminal_total(self):
        data=dict(amount=1415.20,fiscal_net=1415.20,gross_sales=1415.20,voided_sales=0,returns=0,
            cash=67,card=807.50,card_fiscal=807.50,card_net=631.50,tickets=540.70,uncollected=None)
        result=normalize(data)
        self.assertEqual(result['card'],807.50)
        self.assertEqual(result['card_net'],631.50)
        self.assertTrue(result['payments_comparable'])
        self.assertIn('conservati separatamente',' '.join(result['warnings']))
        self.assertEqual(normalize(result),result)

    def test_san_felice_20_matches_printed_payments_without_ai_corrections(self):
        result=normalize(dict(amount=1566.40,fiscal_net=1566.40,gross_sales=1566.40,voided_sales=0,
            cash=47.75,card=750.80,card_fiscal=750.80,card_net=None,tickets=None,uncollected=767.85))
        self.assertTrue(result['payments_comparable'])
        self.assertEqual((result['cash'],result['card']),(47.75,750.80))

    def test_unallocated_voids_do_not_produce_false_net_payment_comparisons(self):
        from app.closure_verification import daily_comparisons,presentation
        from test_closure_verification import report,doc
        from datetime import date
        for details in [dict(amount=1543.55,fiscal_net=1543.55,gross_sales=1593.20,voided_sales=49.65,cash=51.50,card=824.10,uncollected=717.60),
                        dict(amount=1961,fiscal_net=1961,gross_sales=2112,voided_sales=151,cash=361.50,card=1345.50,tickets=405)]:
            result=normalize(details)
            self.assertFalse(result['payments_comparable'])
            d=doc();d['details_json']=json.dumps(result)
            sections=daily_comparisons([report()],[d],date(2026,11,20),date(2026,11,20),{'spinza':'Spinza'})
            self.assertEqual(sections[0]['rows'][0]['status'],'Da completare')
            self.assertTrue(all(m['difference'] is None for m in sections[0]['rows'][0]['metrics']))
            summary,months=presentation(sections);self.assertEqual(summary['complete'],0)

    def test_ai_retry_keeps_manually_verified_channels_and_date(self):
        did=self.doc('chiusure')
        self.sql("INSERT INTO document_submissions(kind,doc_id,username,state,updated_at) VALUES('chiusure',?,'testadmin','automatic',?)",(did,jobs.stamp()))
        with patch.object(jobs,'extract_document',return_value=self.result()):jobs.run_document('chiusure',did)
        revision=self.sql("SELECT revision FROM digital_documents WHERE kind='chiusure' AND doc_id=?",(did,))[0]['revision']
        self.client.post(f'/documenti/chiusure/{did}/salva',data={'revision':revision,'doc_date':'2026-12-15','supplier':'Reburger Camaldoli','amount':'2030.91','currency':'EUR','confirm':'1','closing_cash':'99','closing_card':'777'})
        # Simulate an explicitly requeued new-upload job, without relaxing the historical gate.
        self.sql("UPDATE document_submissions SET state='automatic',updated_at=? WHERE kind='chiusure' AND doc_id=?",(jobs.stamp(),did))
        with patch.object(jobs,'extract_document',return_value=self.result()):jobs.run_document('chiusure',did)
        details=json.loads(self.sql("SELECT details_json FROM document_details WHERE kind='chiusure' AND doc_id=?",(did,))[0]['details_json'])
        self.assertEqual((details['cash'],details['card']),(99,777))
        self.assertEqual(self.sql('SELECT closure_date FROM closures WHERE id=?',(did,))[0]['closure_date'],'2026-12-15')
