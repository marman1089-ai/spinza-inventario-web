import csv,io,json
import test_control as fixture
class ClosureCSVTests(fixture.unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    def seed(self,day,store='spinza',author='teststaff'):
        rid=self.sql('INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)',
                     (store,day,json.dumps([{'name':'POS','cents':12345},{'name':'Cash','cents':10000},{'name':'Glovo','cents':2345}]),24690,'=HYPERLINK("bad")\nNota;con separatore',author,day,'nonce'+day+store))
        self.sql("INSERT INTO closure_report_shifts VALUES(?,?,?)",(rid,'18:00','02:00'))
        self.sql('INSERT INTO closure_report_expenses VALUES(?,?)',(rid,json.dumps([{'name':'Ghiaccio','cents':1000,'mode':'cash_fund'}])))
        self.sql('INSERT INTO closure_report_cash_funds VALUES(?,?)',(rid,10600))
        self.sql("INSERT INTO closure_report_cash_checks VALUES(?,?,?,?,?)",(rid,19500,'Privata','testadmin',day))
        return rid
    def rows(self,response):return list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig')),delimiter=';'))
    def test_inclusive_dates_amounts_custom_channels_fund_notes_and_safe_csv(self):
        self.seed('2026-10-31');rid=self.seed('2026-11-01');self.seed('2026-11-30');self.seed('2026-12-01')
        r=self.client.get('/report-chiusura/esporta.csv?mode=days&start=2026-11-01&end=2026-11-30')
        self.assertEqual(r.status_code,200);self.assertTrue(r.content.startswith(b'\xef\xbb\xbf'))
        rows=self.rows(r);self.assertEqual(len(rows),2);row=rows[0]
        self.assertEqual(row['ID report'],str(rid));self.assertEqual(row['Canale: POS (EUR)'],'123,45')
        self.assertEqual(row['Canale: Glovo (EUR)'],'23,45');self.assertEqual(row['Totale incassi (EUR)'],'246,90')
        self.assertEqual(row['Fondo residuo (EUR)'],'96,00');self.assertEqual(row['Contanti attesi (EUR)'],'196,00')
        self.assertEqual(row['Differenza contanti (EUR)'],'-1,00');self.assertTrue(row['Note'].startswith("'="))
        self.assertIn('\nNota;con separatore',row['Note']);self.assertEqual(row['Note controllo contanti'],'Privata')
        self.assertEqual(row['Fine turno'],'02:00');self.assertIn('attachment',r.headers['content-disposition'])
    def test_month_ranges_stores_validation_and_staff_has_no_export(self):
        self.seed('2026-10-01');self.seed('2026-11-30');self.seed('2026-11-30','reburger_maggio')
        self.login(store='ALL')
        r=self.client.get('/report-chiusura/esporta.csv?store=ALL&mode=months&first_month=2026-10&last_month=2026-11')
        self.assertEqual(len(self.rows(r)),3)
        r=self.client.get('/report-chiusura/esporta.csv?store=reburger_maggio&mode=months&first_month=2026-11&last_month=2026-11')
        self.assertEqual(len(self.rows(r)),1)
        page=self.client.get('/report-chiusura?store=ALL');self.assertIn('data-closure-csv',page.text)
        for query in ['mode=months&first_month=2026-13&last_month=2026-11','start=2026-12-01&end=2026-11-01','start=bad&end=2026-11-01','mode=all']:
            self.assertEqual(self.client.get('/report-chiusura/esporta.csv?'+query).status_code,422)
        self.login(2)
        self.assertNotIn('data-closure-csv',self.client.get('/report-chiusura').text)
        self.assertEqual(self.client.get('/report-chiusura/esporta.csv?store=ALL&start=2026-10-01&end=2026-11-30').status_code,403)
    def test_empty_export_retains_headers_and_single_shop_scope(self):
        self.seed('2026-11-01','reburger_maggio')
        r=self.client.get('/report-chiusura/esporta.csv?start=2026-10-01&end=2026-10-31')
        self.assertEqual(r.status_code,200);self.assertEqual(self.rows(r),[])
        r=self.client.get('/report-chiusura/esporta.csv?store=reburger_maggio&start=2026-11-01&end=2026-11-30')
        self.assertEqual(r.status_code,403)
