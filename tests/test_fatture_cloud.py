import json,re,os,unittest,time
from urllib.parse import urlsplit,parse_qs
from unittest.mock import patch
from datetime import date
import test_expense_program as fixtures
from app import fatture_cloud as fic, db, expense_archive as archive


def remote(id=10,paid=False,amount=100,number='INV-10',**changes):
    row=dict(id=id,type='expense',invoice_number=number,date='2026-11-02',entity=dict(name='Fornitore Uno',vat_number='01234567890'),amount_gross=amount,currency={'id':'EUR'},payments_list=[dict(amount=amount,due_date='2026-11-30',status='paid' if paid else 'not_paid',paid_date='2026-11-05' if paid else None)])
    row.update(changes);return row

class CloudTests(unittest.TestCase):
    login=fixtures.ExpenseProgramTests.login
    sql=fixtures.ExpenseProgramTests.sql
    def setUp(self):
        fixtures.ExpenseProgramTests.setUp(self)
        import httpx
        self.client.base_url=httpx.URL('https://testserver')
        with db.connect() as conn:fic.schema(conn.cursor())
    def insert(self,key='fic:1:registered:10',data=None,source='registered'):
        data=data or remote();fields=fic.normalize(data,source)
        row=dict(key=key,company_id=1,remote_id=data['id'],source=source,stream='expense',**fields,updated_at=fic.now())
        self.sql('INSERT INTO fic_documents('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
        return key
    def row(self,key):return self.sql('SELECT * FROM fic_documents WHERE key=?',(key,))[0]
    def csrf(self):
        r=self.client.get(fic.ROOT);self.assertEqual(r.status_code,200,r.text[:300]);return re.search('name="csrf" value="([^"]+)"',r.text)[1]
    def action(self,key,action,**kw):
        payload=dict(csrf=self.csrf(),key=key,version=self.row(key)['version'],action=action,**kw)
        return self.client.post(fic.ROOT+'/documento',data=payload,follow_redirects=False)
    def approve(self,key):
        self.assertEqual(self.action(key,'assign',store='reburger_maggio',due='2026-11-30').status_code,303)
        r=self.action(key,'approve',duplicates_checked='1');self.assertEqual(r.status_code,303,r.text)
    def test_oauth_csrf_state_expiry_pkce_tokens_private_and_replay(self):
        with patch.dict(os.environ,{'FIC_CLIENT_ID':'test-client','FIC_CLIENT_SECRET':'secret-never-on-page'}):
            csrf=self.csrf()
            self.assertEqual(self.client.post(fic.ROOT+'/collega',data={'csrf':'wrong'}).status_code,403)
            r=self.client.post(fic.ROOT+'/collega',data={'csrf':csrf},follow_redirects=False)
            self.assertEqual(r.status_code,303);args=parse_qs(urlsplit(r.headers['location']).query)
            self.assertEqual(args['scope'],['received_documents:r']);self.assertEqual(args['redirect_uri'],[fic.CALLBACK])
            self.assertEqual(args['code_challenge_method'],['S256']);state=args['state'][0]
            self.assertNotIn('secret-never-on-page',r.text+r.headers['location'])
            answer={'access_token':'private-access','refresh_token':'private-refresh','expires_in':86400}
            with patch.object(fic,'http',side_effect=[answer,{'data':{'companies':[{'id':1,'name':'Reburger','type':'company','vat_number':'123'}]}}]) as calls:
                callback=self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'private-code'},follow_redirects=False)
                self.assertEqual(callback.status_code,303,callback.text)
                self.assertEqual(calls.call_count,2)
            stored=self.sql('SELECT * FROM fic_connection')[0]
            self.assertNotIn('private-access',stored['secret']);self.assertEqual(fic.unseal(stored['secret'])['access_token'],'private-access')
            self.assertEqual(self.sql('SELECT enabled FROM fic_companies')[0]['enabled'],0)
            page=self.client.get(fic.ROOT)
            for private in ['private-access','private-refresh','secret-never-on-page','private-code']:self.assertNotIn(private,page.text)
            with patch.object(fic,'http') as network:
                self.assertEqual(self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'again'}).status_code,400);network.assert_not_called()
    def test_expired_state_wrong_session_and_staff_denied(self):
        with patch.dict(os.environ,{'FIC_CLIENT_ID':'id','FIC_CLIENT_SECRET':'secret'}):
            r=self.client.post(fic.ROOT+'/collega',data={'csrf':self.csrf()},follow_redirects=False)
            state=parse_qs(urlsplit(r.headers['location']).query)['state'][0]
            self.sql('UPDATE fic_oauth_states SET expires_at=0')
            with patch.object(fic,'http') as network:
                self.assertEqual(self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'test'}).status_code,400);network.assert_not_called()
        self.login(2)
        for path in [fic.ROOT,fic.ROOT+'/originale?key=none',fic.ROOT+'/callback?code=x']:
            self.assertEqual(self.client.get(path).status_code,403)
        self.assertEqual(self.client.post(fic.ROOT+'/documento',data={}).status_code,403)
    def test_oauth_survives_late_session_cookie_without_losing_browser_binding(self):
        with patch.dict(os.environ,{'FIC_CLIENT_ID':'id','FIC_CLIENT_SECRET':'secret'}):
            csrf=self.csrf()
            stale_session=self.client.cookies.get('session',domain='testserver.local')
            response=self.client.post(fic.ROOT+'/collega',data={'csrf':csrf},follow_redirects=False)
            state=parse_qs(urlsplit(response.headers['location']).query)['state'][0]
            cookie=response.headers['set-cookie']
            for flag in ['__Host-fic_oauth=', 'HttpOnly', 'Secure', 'SameSite=lax', 'Max-Age=600', 'Path=/']:
                self.assertIn(flag,cookie)
            # Reproduce a late presence response restoring the pre-OAuth session.
            for item in list(self.client.cookies.jar):
                if item.name=='session':self.client.cookies.delete(item.name,domain=item.domain,path=item.path)
            self.client.cookies.set('session',stale_session)
            with patch.object(fic,'http',side_effect=[{'access_token':'access','refresh_token':'refresh'},{'data':{'companies':[]}}]) as network:
                result=self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'test'},follow_redirects=False)
                self.assertEqual(result.status_code,303,result.text)
                self.assertEqual(network.call_count,2)
                self.assertIn('Max-Age=0',result.headers['set-cookie'])
            self.assertIsNone(self.client.cookies.get(fic.OAUTH_COOKIE))
            with patch.object(fic,'http') as network:
                self.assertEqual(self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'again'}).status_code,400)
                network.assert_not_called()
            # Starting elsewhere in the same admin account cannot complete this flow.
            response=self.client.post(fic.ROOT+'/collega',data={'csrf':self.csrf()},follow_redirects=False)
            state=parse_qs(urlsplit(response.headers['location']).query)['state'][0]
            self.login()  # fresh browser session: no OAuth nonce
            with patch.object(fic,'http') as network:
                self.assertEqual(self.client.get(fic.ROOT+'/callback',params={'state':state,'code':'test'}).status_code,400)
                network.assert_not_called()

    def test_company_two_store_membership_without_invoice_or_ledger_duplication(self):
        from bs4 import BeautifulSoup
        self.sql("INSERT INTO fic_companies(id,name,vat,start_date) VALUES(1,'Reburger','07547570486','2026-10-01')")
        key=self.insert()
        payload=dict(csrf=self.csrf(),company_id='1',start_date='2026-10-01',default_store='',stores_configured='1',company_stores=['reburger_camaldoli','reburger_maggio'])
        result=self.client.post(fic.ROOT+'/azienda',data=payload,follow_redirects=False)
        self.assertEqual(result.status_code,303,result.text)
        for store,count in [('reburger_camaldoli',1),('reburger_maggio',1),('spinza',0),('ALL',1)]:
            page=self.client.get(fic.ROOT,params={'store':store})
            self.assertEqual(page.status_code,200)
            self.assertEqual(len(BeautifulSoup(page.text,'html.parser').select('.fc-row')),count)
        self.client.post('/set-active-store',data={'multi_store':'1','stores':['reburger_camaldoli','reburger_maggio'],'next_url':fic.ROOT})
        page=self.client.get(fic.ROOT,params={'store':'ALL'})
        self.assertEqual(len(BeautifulSoup(page.text,'html.parser').select('.fc-row')),1)
        self.assertEqual(len(self.sql('SELECT * FROM fic_documents')),1)
        self.assertEqual(self.row(key)['store'],'')
        with db.connect() as conn:
            self.assertFalse(any(row['status']=='paid' for row in fic.archive_rows(conn.cursor())))
        payload['company_stores']=['invalid']
        self.assertEqual(self.client.post(fic.ROOT+'/azienda',data=payload).status_code,422)
        self.assertEqual(len(self.sql('SELECT * FROM fic_company_stores')),2)

    def test_duplicate_index_matches_original_rules(self):
        docs=[]
        for i in range(45):
            record=fic.normalize(remote(id=i,number='' if i%7==0 else 'INV-'+str(i%9),amount=None if i%11==0 else (i%5)*10,entity={'name':'Fornitore '+str(i%4),'vat_number':'IT0123456789'+str(i%4)}),'registered')
            record.update(key='fic:1:registered:'+str(i),company_id=1+i%2,remote_id=i,review='ignored' if i%13==0 else 'review',store=['','spinza','reburger_maggio'][i%3],local_payments='[]',local_due='',declared_open=0)
            docs.append(record)
        expenses=[dict(key='payment:'+str(i),store=['spinza','reburger_maggio','reburger_camaldoli'][i%3],description='Fornitore '+str(i%4)+' INV-'+str(i%9),amount=(i%5)*1000,day='2026-11-02' if i%2 else '2026-10-15',status='paid' if i%2 else 'open',url='/gestionale/spese-pagamenti') for i in range(60)]
        index=fic.CandidateIndex(expenses,docs)
        for row in docs:self.assertEqual(index.matches(row),fic.candidates(row,expenses,docs))

    def test_paid_and_pending_documents_not_confused_missing_fields_and_currency(self):
        k=self.insert(source='pending',data=remote(payments_list=[dict(amount=100,paid_date='2026-11-05')]))
        self.assertEqual(fic.effective(self.row(k))['state'],'unknown')
        self.assertEqual(self.action(k,'approve').status_code,422)
        page=self.client.get(fic.ROOT+'?document='+k)
        self.assertEqual(page.status_code,200);self.assertIn('La fonte non conferma',page.text)
        k2=self.insert(key='fic:1:registered:11',data=remote(id=11,paid=True,number='INV-11'))
        self.assertEqual(fic.effective(self.row(k2))['state'],'paid')
        for invalid in [remote(amount_gross=None),remote(currency={'id':'USD'}),remote(amount=-10),remote(payments_list=[dict(amount=100,status='paid')])]:
            normalized=fic.normalize(invalid,'pending');normalized.update(local_payments='[]',local_due='')
            self.assertEqual(fic.effective(normalized)['state'],'unknown')
    def test_split_payments_actual_dates_manual_payments_retry_and_ledger(self):
        k=self.insert();self.approve(k)
        self.assertEqual(self.action(k,'paid',amount='40',paid_date='2026-11-05',method='Bonifico').status_code,303)
        self.assertEqual(self.action(k,'paid',amount='40',paid_date='2026-11-05',method='Bonifico').status_code,303)
        e=fic.effective(self.row(k));self.assertEqual(e['paid_cents'],8000);self.assertEqual(e['remaining'],2000)
        self.assertEqual(self.action(k,'paid',amount='21',paid_date='2026-11-05').status_code,422)
        self.assertEqual(self.action(k,'paid',amount='20',paid_date='2026-12-05').status_code,303)
        self.assertEqual(fic.effective(self.row(k))['state'],'paid')
        with db.connect() as conn:rows=fic.archive_rows(conn.cursor())
        self.assertEqual(sum(r['amount'] for r in rows),10000)
        self.assertEqual([r['day'] for r in rows],['2026-11-05','2026-11-05','2026-12-05'])
        self.assertEqual(self.sql('SELECT * FROM cash_company_spending'),[])
        self.assertEqual(len(self.sql('SELECT * FROM fic_audit')),5)
        stale=self.row(k)['version']-1
        self.assertEqual(self.client.post(fic.ROOT+'/documento',data=dict(csrf=self.csrf(),key=k,version=stale,action='paid',amount='20',paid_date='2026-12-05')).status_code,409)
    def test_duplicate_existing_payment_link_preserves_one_expense_and_provenance(self):
        eid=self.sql('INSERT INTO cash_expenses(store,flow_date,payment_method,supplier,category,amount,notes,created_by,ts) VALUES(?,?,?,?,?,?,?,?,?)',('reburger_maggio','2026-11-05','Bonifico','Fornitore Uno','Merce',100,'Fornitore Uno · INV-10','test','2026-11-05'))
        k=self.insert(data=remote(paid=True));self.action(k,'assign',store='reburger_maggio',due='')
        self.assertEqual(self.action(k,'approve').status_code,422)
        self.assertEqual(self.action(k,'link',target='uscita:'+str(eid)).status_code,303)
        with db.connect() as conn:rows=archive.financial_expenses(conn.cursor(),'reburger_maggio');allrows=archive.collect(conn.cursor())
        self.assertEqual(sum(r['amount'] for r in rows),100)
        self.assertEqual(len(rows),1);self.assertTrue(allrows[0]['provenance'])
        self.assertEqual(self.client.get(fic.ROOT+'?tab=paid').status_code,200)
    def test_same_invoice_cannot_be_approved_twice_but_same_amount_not_enough(self):
        first=self.insert();self.approve(first)
        second=self.insert(key='fic:1:pending:12',source='pending',data=remote(id=12))
        self.action(second,'assign',store='reburger_maggio',due='')
        self.assertEqual(self.action(second,'approve',duplicates_checked='1').status_code,422)
        self.assertEqual(self.action(second,'link',target=first).status_code,303)
        third=self.insert(key='fic:1:registered:13',data=remote(id=13,number='INV-13',date='2026-11-03'))
        self.assertEqual(fic.candidates(self.row(third),[],[self.row(first)]),[])
    def test_pagination_all_incoming_streams_idempotent_and_preserves_review(self):
        self.sql('INSERT INTO fic_companies(id,name,vat,start_date,enabled,default_store) VALUES(1,?,?,?,?,?)',('Reburger','123','2026-10-01',1,'reburger_maggio'))
        def cloud(path):
            args=parse_qs(urlsplit(path).query)
            if '/pending' in path:
                return {'data':[remote(id=100,number='IN-100',supplier_name='Uno',entity={})] if args['type']==['agyo'] else [],'last_page':1}
            if args['type']==['passive_credit_note']:return {'data':[],'last_page':1}
            return {'data':[remote(id=10 if args['page']==['1'] else 11,number='INV-'+args['page'][0])],'last_page':2}
        with patch.object(fic,'api',side_effect=cloud):
            self.assertTrue(fic.sync_company(1));self.assertTrue(fic.sync_company(1))
        self.assertEqual(len(self.sql('SELECT * FROM fic_documents')),3)
        k='fic:1:registered:10';self.approve(k)
        with patch.object(fic,'api',side_effect=cloud):fic.sync_company(1)
        self.assertEqual(self.row(k)['review'],'confirmed')
        self.assertEqual(self.row(k)['store'],'reburger_maggio')
        with patch.object(fic,'api',side_effect=fic.CloudError('Limite API raggiunto')):self.assertFalse(fic.sync_company(1))
        self.assertEqual(len(self.sql('SELECT * FROM fic_documents')),3)
        self.assertIn('Limite API',self.sql('SELECT error FROM fic_companies')[0]['error'])
    def test_no_network_on_page_open_and_safe_original_url(self):
        k=self.insert();self.csrf()
        with patch.object(fic,'http') as network:
            self.assertEqual(self.client.get(fic.ROOT+'?document='+k).status_code,200);network.assert_not_called()
        for url in ['javascript:alert(1)','http://unsafe.test/file','https://user:pass@example.org/file']:
            with patch.object(fic,'api',return_value={'data':{'attachment_url':url}}):self.assertEqual(self.client.get(fic.ROOT+'/originale?key='+k,follow_redirects=False).status_code,404)
        with patch.object(fic,'api',return_value={'data':{'attachment_url':'https://secure.fattureincloud.it/file.pdf?signature=temporary'}}):
            r=self.client.get(fic.ROOT+'/originale?key='+k,follow_redirects=False);self.assertEqual(r.status_code,303);self.assertEqual(r.headers['referrer-policy'],'no-referrer')
    def test_rotating_refresh_durable_disconnect_preserves_documents(self):
        k=self.insert();csrf=self.csrf()
        self.sql('INSERT INTO fic_connection VALUES(1,?,?,?,?)',(fic.seal({'access_token':'old','refresh_token':'rotate'}),0,1,fic.now()))
        with patch.dict(os.environ,{'FIC_CLIENT_ID':'id','FIC_CLIENT_SECRET':'secret'}),patch.object(fic,'http',return_value={'access_token':'new','refresh_token':'new-refresh','expires_in':86400}) as network:
            self.assertEqual(fic.token(),'new');self.assertEqual(fic.token(),'new');self.assertEqual(network.call_count,1)
        self.assertNotIn('new-refresh',self.sql('SELECT secret FROM fic_connection')[0]['secret'])
        self.assertEqual(self.client.post(fic.ROOT+'/scollega',data={'csrf':csrf},follow_redirects=False).status_code,303)
        self.assertTrue(self.row(k));self.assertEqual(self.sql('SELECT * FROM fic_connection'),[])
    def test_unreviewed_invoice_visible_in_archive_without_affecting_paid_totals(self):
        k=self.insert(data=remote(paid=True))
        with db.connect() as conn:
            evidence=archive.collect(conn.cursor());paid=archive.financial_expenses(conn.cursor())
        self.assertEqual(len(evidence),1);self.assertEqual(evidence[0]['status'],'document');self.assertEqual(paid,[])
        self.assertEqual(self.client.get('/gestionale/tutte-le-spese').status_code,200)
        self.approve(k)
        with db.connect() as conn:paid=archive.financial_expenses(conn.cursor())
        self.assertEqual(len(paid),1);self.assertEqual(paid[0]['amount'],100)
    def test_manual_payment_correction_only_local_evidence_and_cash_unchanged(self):
        k=self.insert();self.approve(k)
        self.assertEqual(self.action(k,'paid',amount='100',paid_date='2026-11-05',method='Bonifico').status_code,303)
        self.assertEqual(fic.effective(self.row(k))['state'],'paid')
        self.assertEqual(self.action(k,'undo_payment',payment_index='0').status_code,303)
        self.assertEqual(fic.effective(self.row(k))['state'],'open')
        self.assertEqual(self.sql('SELECT * FROM cash_company_spending'),[])
    def test_structured_xml_invoice_dates_and_due_are_not_payment_evidence(self):
        from app.fatture_cloud_xml import parse,allowed
        xml=b'''<p:FatturaElettronica xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2"><FatturaElettronicaHeader><CedentePrestatore><DatiAnagrafici><IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>12345678901</IdCodice></IdFiscaleIVA><Anagrafica><Denominazione>Fornitore Uno</Denominazione></Anagrafica></DatiAnagrafici></CedentePrestatore></FatturaElettronicaHeader><FatturaElettronicaBody><DatiGenerali><DatiGeneraliDocumento><Numero>42/2026</Numero><Data>2026-10-31</Data><Divisa>EUR</Divisa><ImportoTotaleDocumento>122.00</ImportoTotaleDocumento></DatiGeneraliDocumento></DatiGenerali><DatiPagamento><DettaglioPagamento><ImportoPagamento>122.00</ImportoPagamento><DataScadenzaPagamento>2026-11-30</DataScadenzaPagamento></DettaglioPagamento></DatiPagamento></FatturaElettronicaBody></p:FatturaElettronica>'''
        decoded=parse(xml);self.assertEqual(decoded['invoice_number'],'42/2026')
        row=fic.normalize(decoded,'pending');row.update(local_payments='[]',local_due='')
        e=fic.effective(row);self.assertEqual(row['doc_date'],'2026-10-31');self.assertEqual(e['due'],'2026-11-30');self.assertEqual(e['state'],'unknown')
        self.assertIsNone(parse(b'<!DOCTYPE invoice [<!ENTITY x "unsafe">]><invoice/>'))
        self.assertFalse(allowed('https://localhost/file'));self.assertFalse(allowed('https://fattureincloud.it.attacker.example/file'))
        self.assertTrue(allowed('https://secure.fattureincloud.it/file'))
    def test_manual_installment_payment_advances_due_without_changing_explicit_override(self):
        data=remote(payments_list=[dict(amount=50,due_date='2026-11-30',status='not_paid'),dict(amount=50,due_date='2026-12-30',status='not_paid')])
        k=self.insert(data=data);self.approve(k)
        self.action(k,'paid',amount='50',paid_date='2026-11-29',method='Bonifico')
        self.assertEqual(fic.effective(self.row(k))['due'],'2026-12-30')
        self.action(k,'assign',store='reburger_maggio',due='2027-01-02')
        self.assertEqual(fic.effective(self.row(k))['due'],'2027-01-02')
