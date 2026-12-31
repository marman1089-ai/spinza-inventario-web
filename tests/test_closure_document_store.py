import json
import unittest
import test_control as fixture
from app.document_jobs import init_jobs

class ClosureDocumentStoreTests(unittest.TestCase):
    setUp=fixture.ControlTests.setUp
    sql=fixture.ControlTests.sql
    login=fixture.ControlTests.login
    doc=fixture.ControlTests.doc
    pdf=fixture.ControlTests.pdf
    save=fixture.ControlTests.save
    def test_move_closure_keeps_original_details_and_revision_history(self):
        init_jobs();did=self.doc('chiusure');original=self.sql('SELECT data FROM closures WHERE id=?',(did,))[0]['data']
        self.assertEqual(self.save(did,'chiusure').status_code,303)
        self.sql("INSERT INTO document_details VALUES('chiusure',?,?)",(did,json.dumps({'cash':12.5})))
        self.sql("INSERT INTO document_ai_jobs(kind,doc_id,store,state,requested_by,updated_at) VALUES('chiusure',?,'spinza','done','testadmin','now')",(did,))
        payload={'revision':'1','doc_date':self.dt,'supplier':'Cassa','amount':'12.50','currency':'EUR','document_store':'reburger_maggio','confirm':'1'}
        r=self.client.post(f'/documenti/chiusure/{did}/salva',data=payload,follow_redirects=False)
        self.assertEqual(r.status_code,303,r.text)
        row=self.sql('SELECT store,data FROM closures WHERE id=?',(did,))[0];self.assertEqual(row['store'],'reburger_maggio');self.assertEqual(row['data'],original)
        self.assertEqual(self.sql('SELECT store,revision FROM digital_documents')[0]['store'],'reburger_maggio')
        self.assertEqual(self.sql('SELECT store FROM document_ai_jobs')[0]['store'],'reburger_maggio')
        self.assertEqual(json.loads(self.sql('SELECT details_json FROM document_details')[0]['details_json'])['cash'],12.5)
        history=self.sql('SELECT after_json FROM digital_document_versions ORDER BY id DESC')[0];self.assertEqual(json.loads(history['after_json'])['store'],'reburger_maggio')
        self.assertEqual(self.client.get(r.headers['location']).status_code,200)
        self.assertEqual(self.client.post(f'/documenti/chiusure/{did}/salva',data=payload).status_code,409)
        self.login(2);self.assertEqual(self.client.post(f'/documenti/chiusure/{did}/salva',data=payload).status_code,403)
    def test_invalid_store_and_working_job_do_not_change_source(self):
        init_jobs();did=self.doc('chiusure');self.save(did,'chiusure')
        payload={'revision':'1','doc_date':self.dt,'supplier':'Cassa','amount':'12.50','currency':'EUR','document_store':'ALL','confirm':'1'}
        self.assertEqual(self.client.post(f'/documenti/chiusure/{did}/salva',data=payload).status_code,422)
        self.sql("INSERT INTO document_ai_jobs(kind,doc_id,store,state,requested_by,updated_at) VALUES('chiusure',?,'spinza','working','testadmin','now')",(did,))
        payload['document_store']='reburger_maggio'
        self.assertEqual(self.client.post(f'/documenti/chiusure/{did}/salva',data=payload).status_code,409)
        self.assertEqual(self.sql('SELECT store FROM closures')[0]['store'],'spinza')
