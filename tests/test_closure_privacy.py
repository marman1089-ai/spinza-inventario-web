"""Staff can see that colleagues published a closure, never its financial data."""
import json
import re
import test_control as fixture

class ClosurePrivacyTests(fixture.unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    login=fixture.ControlTests.login
    sql=fixture.ControlTests.sql
    doc=fixture.ControlTests.doc
    pdf=fixture.ControlTests.pdf

    def seed_report(self,author,value,secret):
        return self.sql('INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES(?,?,?,?,?,?,?,?)',
                        ('spinza','2026-11-02',json.dumps([{'name':'Cash','cents':value}]),value,secret,author,'2026-11-02',secret))

    def seed_document(self,author,submission=None):
        did=self.doc('chiusure')
        self.sql("UPDATE closures SET uploaded_by=?,filename='secret-9876-euro.pdf' WHERE id=?",(author,did))
        self.sql("INSERT INTO digital_documents(kind,doc_id,store,doc_date,amount,description,raw_text,updated_by,updated_at) VALUES('chiusure',?,'spinza',?,9876.54,'PRIVATE-CLOSURE','PRIVATE-RAW','testadmin',?)",(did,self.dt,self.dt))
        if submission:
            self.sql("INSERT INTO document_submissions(kind,doc_id,username,state,updated_at) VALUES('chiusure',?,?,?,?)",(did,author,submission,self.dt))
        return did

    def test_staff_report_presence_without_values_notes_or_aggregates(self):
        self.seed_report('teststaff',12345,'OWN-NOTE')
        self.seed_report('colleague',987654,'PRIVATE-NOTE')
        self.login(2)
        page=self.client.get('/report-chiusura?day=2026-11-02&month=2026-11')
        self.assertEqual(page.status_code,200)
        self.assertIn('123,45',page.text);self.assertIn('OWN-NOTE',page.text)
        self.assertIn('Chiusura pubblicata',page.text);self.assertIn('colleague',page.text)
        self.assertIn('data-date="2026-11-02" data-count="2"',page.text)
        self.assertNotIn('PRIVATE-NOTE',page.text);self.assertNotIn('9876,54',page.text)
        self.assertNotIn('9999,99',page.text);self.assertNotIn('Totale incassi del giorno',page.text)
        self.login()
        page=self.client.get('/report-chiusura?day=2026-11-02')
        self.assertIn('9876,54',page.text);self.assertIn('PRIVATE-NOTE',page.text);self.assertIn('9999,99',page.text)

    def test_other_authors_blocked_for_legacy_confirmed_and_automatic_documents(self):
        for state in [None,'confirmed','automatic','pending']:
            did=self.seed_document('colleague',state)
            if state=='pending':
                self.sql("INSERT INTO admin_document_reviews(kind,doc_id) VALUES('chiusure',?)",(did,))
            self.login(2)
            listing=self.client.get('/chiusure')
            self.assertEqual(listing.status_code,200)
            self.assertIn('Chiusura pubblicata',listing.text)
            self.assertNotIn('secret-9876-euro.pdf',listing.text)
            self.assertNotIn(f'href="/schede/chiusure/{did}"',listing.text)
            for path in [f'/schede/chiusure/{did}',f'/schede/chiusure/{did}/stato',f'/schede/chiusure/{did}/anteprima',f'/documenti/chiusure/{did}/stato',f'/chiusure/{did}']:
                self.assertEqual(self.client.get(path).status_code,403,path)
            redirected=self.client.get(f'/documenti/chiusure/{did}')
            self.assertEqual(redirected.status_code,403)
            self.login()
            self.assertEqual(self.client.get(f'/schede/chiusure/{did}').status_code,200)

    def test_own_digital_closure_and_other_document_types_unchanged(self):
        did=self.seed_document('teststaff','confirmed');self.login(2)
        self.assertEqual(self.client.get(f'/schede/chiusure/{did}').status_code,200)
        self.assertEqual(self.client.get(f'/schede/chiusure/{did}/stato').status_code,200)
        self.assertEqual(self.client.get(f'/chiusure/{did}').status_code,403)
        invoice=self.doc('fatture')
        self.assertEqual(self.client.get(f'/schede/fatture/{invoice}').status_code,200)
