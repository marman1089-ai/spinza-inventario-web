import json
import unittest
from datetime import date
from unittest.mock import patch
import test_control as fixture
from app.closure_verification import daily_comparisons
from app.document_jobs import init_jobs


def report(day='2026-11-20',store='spinza',cash=10000,pos=5000,glovo=2000,deliveroo=3000):
    return dict(id=1,store=store,closure_date=day,lines_json=json.dumps([dict(name=k,cents=v) for k,v in [('Cash',cash),('POS',pos),('Glovo',glovo),('Deliveroo',deliveroo),('Voucher',99900)]]))
def doc(day='2026-11-21',store='spinza',cash=100,card=50,uncollected=50):
    return dict(id=1,store=store,closure_date=day,digital_id=1,details_json=json.dumps(dict(cash=cash,card=card,uncollected=uncollected,tickets=9999)),job_state='done')

class VerificationMathTests(unittest.TestCase):
    def compare(self,reports,documents,stores=None,first='2026-11-20',last='2026-11-20'):
        return daily_comparisons(reports,documents,date.fromisoformat(first),date.fromisoformat(last),stores or {'spinza':'Spinza'})
    def test_daily_shifts_delivery_sum_voucher_exclusion_and_next_day(self):
        sections=self.compare([report(cash=4000,pos=2000,glovo=500,deliveroo=1000),report(cash=6000,pos=3000,glovo=1500,deliveroo=2000)],[doc()])
        row=sections[0]['rows'][0]
        self.assertEqual(row['status'],'Coincide')
        self.assertEqual(row['till_day'],'2026-11-21')
        self.assertEqual([m['reported'] for m in row['metrics']],[10000,5000,5000])
        self.assertEqual([m['key'] for m in row['metrics']],['cash','card','uncollected'])
    def test_shortages_and_excesses_do_not_cancel_and_partial_is_never_conform(self):
        section=self.compare([report()],[doc(cash=110,card=40)])[0]
        self.assertEqual((section['missing'],section['excess']),(1000,1000))
        row=section['rows'][0]
        self.assertEqual(row['status'],'Differenze')
        self.assertEqual([m['difference'] for m in row['metrics']],[-1000,1000,0])
        self.assertEqual(self.compare([report()],[doc(card=None)])[0]['rows'][0]['status'],'Da completare')
        zero=report(cash=0,pos=0,glovo=0,deliveroo=0)
        self.assertEqual(self.compare([zero],[doc(cash=0,card=0,uncollected=0)])[0]['rows'][0]['status'],'Coincide')
    def test_missing_both_sides_duplicates_and_store_separation(self):
        sections=self.compare([report()],[doc(store='reburger_maggio')],{'spinza':'Spinza','reburger_maggio':'San Felice','reburger_camaldoli':'Camaldoli'})
        self.assertIn('Manca la chiusura',sections[0]['rows'][0]['issues'][0])
        self.assertIn('Manca il report',sections[1]['rows'][0]['issues'][0])
        self.assertEqual(sections[2]['rows'][0]['status'],'Nessun dato')
        row=self.compare([report()],[doc(),doc()])[0]['rows'][0]
        self.assertEqual(row['status'],'Da completare')
        self.assertTrue(all(m['actual'] is None for m in row['metrics']))
    def test_month_boundary_invalid_fields_and_conflicting_delivery_values(self):
        row=self.compare([report(day='2026-10-31')],[doc(day='2026-11-01')],first='2026-10-31',last='2026-10-31')[0]['rows'][0]
        self.assertEqual(row['status'],'Coincide')
        broken=doc();broken['details_json']='oops'
        self.assertEqual(self.compare([report()],[broken])[0]['rows'][0]['status'],'Da completare')
        r=report();lines=json.loads(r['lines_json']);lines.append(dict(name='Non riscosso',cents=6000));r['lines_json']=json.dumps(lines)
        row=self.compare([r],[doc()])[0]['rows'][0]
        self.assertEqual(row['status'],'Da completare')
        self.assertIsNone(row['metrics'][2]['reported'])

class VerificationPageTests(unittest.TestCase):
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def setUp(self):
        fixture.ControlTests.setUp(self);init_jobs()
    def test_admin_global_page_readonly_filters_missing_and_access(self):
        data=report()
        self.sql('INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)',('spinza','2026-11-20',data['lines_json'],20000,'','teststaff','2026-11-20','verify-test'))
        cid=self.sql('INSERT INTO closures(store,closure_date,uploaded_by,filename,content_type,data) VALUES(?,?,?,?,?,?)',('spinza','2026-11-21','testadmin','test.pdf','application/pdf',b'%PDF'))
        self.sql('INSERT INTO digital_documents(kind,doc_id,store,doc_date,amount,updated_by,updated_at) VALUES(?,?,?,?,?,?,?)',('chiusure',cid,'spinza','2026-11-21',200,'testadmin','2026-11-21'))
        self.sql('INSERT INTO document_details(kind,doc_id,details_json) VALUES(?,?,?)',('chiusure',cid,doc()['details_json']))
        before=self.sql('SELECT COUNT(*) AS n FROM cash_entries')[0]['n']
        page=self.client.get('/gestionale/verifica-chiusure?start=2026-11-20&end=2026-11-20')
        self.assertEqual(page.status_code,200,page.text[:200])
        for text in ['Verifica chiusure','Piazza San Felice','Via Camaldoli','Spinza','Coincide','Glovo + Deliveroo','voucher sono esclusi']:
            self.assertIn(text,page.text)
        self.assertEqual(self.sql('SELECT COUNT(*) AS n FROM cash_entries')[0]['n'],before)
        self.assertEqual(self.sql('SELECT COUNT(*) AS n FROM document_ai_jobs')[0]['n'],0)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure?start=bad').status_code,422)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure?store=bad').status_code,422)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure?status=bad').status_code,422)
        self.login(2)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure').status_code,403)

class ClosedDayTests(unittest.TestCase):
    compare=VerificationMathTests.compare
    def test_explicit_zero_closure_without_report_is_closed_not_missing(self):
        d=doc(cash=None,card=None,uncollected=None);d['digital_total']=0
        section=self.compare([], [d])[0];row=section['rows'][0]
        self.assertEqual(row['status'],'Chiuso')
        self.assertEqual(section['counts']['Chiuso'],1)
        self.assertEqual(row['issues'],[])
        self.assertTrue(row['closed'])
        self.assertEqual([m['actual'] for m in row['metrics']],[0,0,0])
    def test_zero_total_conflicts_and_unknown_total_are_not_silently_closed(self):
        d=doc(cash=None,card=None,uncollected=None);d['digital_total']=0
        row=self.compare([report()], [d])[0]['rows'][0]
        self.assertEqual(row['status'],'Differenze')
        self.assertEqual(row['excess'],20000)
        d['digital_total']=None
        self.assertEqual(self.compare([], [d])[0]['rows'][0]['status'],'Da completare')
        d=doc();d['digital_total']=0
        self.assertFalse(self.compare([report()], [d])[0]['rows'][0]['closed'])

class ClosedDayPageTests(unittest.TestCase):
    setUp=VerificationPageTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def test_closed_badge_in_verification_and_digital_card_without_creating_reports(self):
        cid=self.sql('INSERT INTO closures(store,closure_date,uploaded_by,filename,content_type,data) VALUES(?,?,?,?,?,?)',('spinza','2026-11-25','testadmin','zero.pdf','application/pdf',b'%PDF'))
        self.sql('INSERT INTO digital_documents(kind,doc_id,store,doc_date,amount,updated_by,updated_at) VALUES(?,?,?,?,?,?,?)',('chiusure',cid,'spinza','2026-11-25',0,'testadmin','2026-11-25'))
        url='/gestionale/verifica-chiusure?start=2026-11-24&end=2026-11-24&status=chiusi'
        page=self.client.get(url)
        self.assertEqual(page.status_code,200)
        self.assertIn('Negozio chiuso',page.text)
        self.assertNotIn('Manca il report della chiusura',page.text)
        self.assertEqual(self.sql('SELECT * FROM closure_reports'),[])
        card=self.client.get('/schede/chiusure/'+str(cid))
        self.assertEqual(card.status_code,200)
        self.assertIn('Negozio chiuso',card.text)
        self.sql('UPDATE digital_documents SET amount=NULL WHERE doc_id=?',(cid,))
        self.assertNotIn('Negozio chiuso',self.client.get('/schede/chiusure/'+str(cid)).text)

class BalanceTests(unittest.TestCase):
    compare=VerificationMathTests.compare
    def test_pdf_direction_complete_pair_only_and_month_boundary(self):
        from app.closure_verification import presentation
        sections=self.compare(
            [report(day='2026-10-31'),report(day='2026-11-01'),report(day='2026-11-02')],
            [doc(day='2026-11-01',cash=110,card=70),doc(day='2026-11-02',cash=500,card=None),
             doc(day='2026-11-03',cash=90,card=40,uncollected=None)],
            first='2026-10-31',last='2026-11-02')
        b,months=presentation(sections)
        self.assertEqual((b['complete'],b['excluded']),(2,1))
        self.assertEqual((b['cash']['difference'],b['card']['difference'],b['net']['difference']),(0,1000,1000))
        self.assertEqual(b['net']['actual'],31000)
        self.assertEqual([m['balance']['net']['difference'] for m in months],[-2000,3000])
        self.assertFalse(sections[0]['rows'][1]['balanced'])
        # Non riscosso is intentionally separate, without blocking a complete POS+cash pair.
        self.assertTrue(sections[0]['rows'][0]['balanced'])
    def test_month_ranges_and_invalid_inputs(self):
        from app.closure_verification import period
        from fastapi import HTTPException
        self.assertEqual(period(date(2026,1,1),mode='months',first_month='2024-02',last_month='2024-03'),(date(2024,2,1),date(2024,3,31)))
        for args in [dict(mode='months',first_month='2026-12',last_month='2026-11'),dict(start='bad'),dict(mode='unknown')]:
            with self.assertRaises(HTTPException):period(date(2026,1,1),**args)

class PdfExportTests(unittest.TestCase):
    setUp=VerificationPageTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def test_pdf_matches_filters_and_is_admin_only_without_ai_or_writes(self):
        import io
        from pypdf import PdfReader
        sections=VerificationMathTests().compare([report()],[doc(cash=110,card=70)])
        from app.closure_verification import presentation
        from app.closure_verification_pdf import make_pdf
        b,months=presentation(sections)
        pdf=make_pdf(sections,b,months,date(2026,11,20),date(2026,11,20),'tutti')
        text='\n'.join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
        for expected in ['30,00','110,00','70,00','20/11 / 21/11','Cassa - report']:
            self.assertIn(expected,text)
        url='/gestionale/verifica-chiusure/esporta.pdf?mode=months&first_month=2026-10&last_month=2026-11&store=spinza&status=incompleti'
        r=self.client.get(url)
        self.assertEqual(r.status_code,200)
        self.assertIn('application/pdf',r.headers['content-type'])
        self.assertIn('2026-10-01-2026-11-30',r.headers['content-disposition'])
        self.assertEqual(self.sql('SELECT COUNT(*) AS n FROM document_ai_jobs')[0]['n'],0)
        self.assertEqual(self.sql('SELECT COUNT(*) AS n FROM cash_entries')[0]['n'],0)
        self.login(2)
        self.assertEqual(self.client.get(url).status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url).status_code,403)


class MultiStoreTests(unittest.TestCase):
    setUp=VerificationPageTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql

    def test_two_stores_filter_data_totals_pdf_and_keep_legacy_links(self):
        from bs4 import BeautifulSoup
        from app.closure_verification_pdf import make_pdf
        for index,store in enumerate(['spinza','reburger_camaldoli','reburger_maggio']):
            lines=report(store=store)['lines_json']
            self.sql('INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)',(store,'2026-11-20',lines,20000,'','testadmin','2026-11-20','multi-'+store))
            cid=self.sql('INSERT INTO closures(store,closure_date,uploaded_by,filename,content_type,data) VALUES(?,?,?,?,?,?)',(store,'2026-11-21','testadmin','test.pdf','application/pdf',b'%PDF'))
            self.sql('INSERT INTO digital_documents(kind,doc_id,store,doc_date,amount,updated_by,updated_at) VALUES(?,?,?,?,?,?,?)',('chiusure',cid,store,'2026-11-21',200,'testadmin','2026-11-21'))
            self.sql('INSERT INTO document_details(kind,doc_id,details_json) VALUES(?,?,?)',('chiusure',cid,doc(cash=100+index)['details_json']))
        query='?start=2026-11-20&end=2026-11-20&store=reburger_camaldoli&store=reburger_maggio&store_selection=1'
        page=self.client.get('/gestionale/verifica-chiusure'+query)
        self.assertEqual(page.status_code,200)
        soup=BeautifulSoup(page.text,'html.parser')
        self.assertEqual({i['value'] for i in soup.select('input[name=store][checked]')},{'reburger_camaldoli','reburger_maggio'})
        self.assertIn('2 giornate / negozio con POS e contanti confrontabili',page.text)
        self.assertIn('+3,00',page.text)
        with patch('app.closure_verification_pdf.make_pdf',wraps=make_pdf) as export:
            pdf=self.client.get('/gestionale/verifica-chiusure/esporta.pdf'+query)
            self.assertEqual(pdf.status_code,200)
            sections,summary=export.call_args.args[:2]
            self.assertEqual({s['store'] for s in sections},{'reburger_camaldoli','reburger_maggio'})
            self.assertEqual(summary['complete'],2)
            self.assertEqual(summary['net']['difference'],300)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure?store=spinza').status_code,200)
        self.assertEqual(self.client.get('/gestionale/verifica-chiusure?store=ALL').status_code,200)
        for query in ['?store_selection=1','?store=spinza&store=invalid','?store=ALL&store=invalid']:
            self.assertEqual(self.client.get('/gestionale/verifica-chiusure'+query).status_code,422)


class UnallocatedAnnulmentTests(unittest.TestCase):
    compare=VerificationMathTests.compare
    def test_raw_comparison_visible_but_excluded_from_final_balance(self):
        from app.closure_verification import presentation
        from app.closure_verification_pdf import make_pdf
        import fitz
        d=doc(cash=30,card=553.5,uncollected=420.6)
        details=json.loads(d['details_json']);details.update(tickets=None,gross_sales=1004.1,fiscal_net=939.1,voided_sales=65,returns=0)
        d['details_json']=json.dumps(details)
        sections=self.compare([report(cash=9400,pos=49350,glovo=39560,deliveroo=0)],[d])
        row=sections[0]['rows'][0]
        self.assertEqual(row['status'],'Da completare')
        self.assertEqual([m['raw_difference'] for m in row['metrics']],[-6400,6000,2500])
        self.assertTrue(all(m['difference'] is None for m in row['metrics']))
        summary,months=presentation(sections)
        self.assertEqual(summary['complete'],0)
        self.assertEqual(summary['net']['difference'],0)
        self.assertFalse(row['balanced'])
        data=make_pdf(sections,summary,months,date(2026,11,20),date(2026,11,20),'tutti')
        with fitz.open(stream=data,filetype='pdf') as pdf:
            text=''.join(page.get_text() for page in pdf)
        self.assertIn('+60,00 EUR',text)
        self.assertIn('provvisorie',text)
