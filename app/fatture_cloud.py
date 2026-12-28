"""Read-only Fatture in Cloud bridge. Tokens stay encrypted in the private database.
Incoming/registered are import states, never evidence of payment. Approval and
provenance links gate accounting so a photograph and its invoice are not paid twice.
"""
import base64
from collections import Counter, defaultdict
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as URLRequest, urlopen
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Request, HTTPException
from fastapi.responses import RedirectResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from .db import connect, using_postgres

ROOT='/admin/fatture-in-cloud'
API='https://api-v2.fattureincloud.it'
CALLBACK='https://spinza-inventario-web.onrender.com'+ROOT+'/callback'
SCOPES='received_documents:r'
OAUTH_COOKIE='__Host-fic_oauth'
STREAMS=(('registered','expense'),('registered','passive_credit_note'),('pending','agyo'),('pending','mail'),('pending','browser'))
STATES={'unknown':'Da verificare','open':'Da pagare','partial':'Parzialmente pagata','paid':'Pagata'}
_stop=threading.Event()


def p():return '%s' if using_postgres() else '?'
def now():return datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds')
def today():return datetime.now(ZoneInfo('Europe/Rome')).date()
def dump(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))
def load(value,fallback=None):
    if isinstance(value,(dict,list)):return value
    try:return json.loads(value or '')
    except (ValueError,TypeError):return fallback

def schema(cur):
    cur.execute('''CREATE TABLE IF NOT EXISTS fic_connection (id INTEGER PRIMARY KEY,
        secret TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL, connected_by INTEGER NOT NULL, updated_at TEXT NOT NULL)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS fic_oauth_states (nonce TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL, verifier TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS fic_companies (id INTEGER PRIMARY KEY,name TEXT NOT NULL,vat TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 0,default_store TEXT NOT NULL DEFAULT '',start_date TEXT NOT NULL,
        last_sync TEXT NOT NULL DEFAULT '',error TEXT NOT NULL DEFAULT '',lease TEXT NOT NULL DEFAULT '',
        lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,next_sync DOUBLE PRECISION NOT NULL DEFAULT 0,available INTEGER NOT NULL DEFAULT 1)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS fic_documents (key TEXT PRIMARY KEY,company_id INTEGER NOT NULL,
        remote_id INTEGER NOT NULL,source TEXT NOT NULL,stream TEXT NOT NULL,supplier TEXT NOT NULL,
        vat TEXT NOT NULL,number TEXT NOT NULL,doc_date TEXT NOT NULL,amount_cents INTEGER,currency TEXT NOT NULL,
        due_date TEXT NOT NULL,payload TEXT NOT NULL,store TEXT NOT NULL DEFAULT '',review TEXT NOT NULL DEFAULT 'review',
        target_key TEXT NOT NULL DEFAULT '',declared_open INTEGER NOT NULL DEFAULT 0,local_payments TEXT NOT NULL DEFAULT '[]',local_due TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1)''')
    cur.execute('CREATE TABLE IF NOT EXISTS fic_company_stores (company_id INTEGER NOT NULL, store TEXT NOT NULL, PRIMARY KEY(company_id,store))')
    cur.execute('CREATE INDEX IF NOT EXISTS fic_doc_company ON fic_documents(company_id,doc_date)')
    cur.execute('''CREATE TABLE IF NOT EXISTS fic_audit (id TEXT PRIMARY KEY,document_key TEXT NOT NULL,
        username TEXT NOT NULL,action TEXT NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL,created_at TEXT NOT NULL)''')


def cipher():
    secret=os.getenv('SESSION_SECRET','')
    if not secret or secret=='CHANGE_ME_PLS':raise HTTPException(503,'Configurare SESSION_SECRET stabile su Render prima del collegamento.')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('fic-token-storage-v1:'+secret).encode()).digest()))
def seal(value):return cipher().encrypt(dump(value).encode()).decode()
def unseal(value):
    try:return json.loads(cipher().decrypt(value.encode()))
    except (InvalidToken,ValueError):raise HTTPException(503,'Ricollegare Fatture in Cloud: chiave di protezione cambiata.')
def readiness():return {key:bool(os.getenv(key,'').strip()) and (key!='SESSION_SECRET' or os.getenv(key)!='CHANGE_ME_PLS') for key in ('FIC_CLIENT_ID','FIC_CLIENT_SECRET','SESSION_SECRET')}
def configured():return all(readiness().values())


class CloudError(Exception):pass

def http(path,token='',payload=None):
    """Fixed API host, bounded responses, no response bodies/credentials in errors or logs."""
    if not path.startswith('/') or path.startswith('//'):raise CloudError('Percorso API non valido.')
    headers={'Accept':'application/json','User-Agent':'Reburger-gestionale/1.0'}
    if token:headers['Authorization']='Bearer '+token
    data=None
    if payload is not None:data=dump(payload).encode();headers['Content-Type']='application/json'
    req=URLRequest(API+path,headers=headers,data=data,method='POST' if data is not None else 'GET')
    try:
        with urlopen(req,timeout=25) as response:
            raw=response.read(12*1024*1024+1)
            if len(raw)>12*1024*1024:raise CloudError('Risposta troppo grande: riduci il periodo.')
        return json.loads(raw)
    except HTTPError as exc:
        messages={401:'Autorizzazione scaduta: ricollega Fatture in Cloud.',403:'Permessi o licenza insufficienti per questi documenti.',429:'Limite API raggiunto: aggiornamento rinviato, nessun dato perso.',422:'Filtro non accettato da Fatture in Cloud: aggiornamento non completato.'}
        raise CloudError(messages.get(exc.code,'Fatture in Cloud non disponibile: riprova più tardi.')) from None
    except (URLError,TimeoutError,ValueError):raise CloudError('Connessione a Fatture in Cloud non riuscita: riprova più tardi.') from None


def credentials():
    if not configured():raise CloudError('Configurare FIC_CLIENT_ID, FIC_CLIENT_SECRET e SESSION_SECRET su Render.')
    return dict(client_id=os.environ['FIC_CLIENT_ID'],client_secret=os.environ['FIC_CLIENT_SECRET'])

def token():
    with connect() as db:
        cur=db.cursor()
        if not using_postgres():cur.execute('BEGIN IMMEDIATE')
        row=cur.execute('SELECT * FROM fic_connection WHERE id=1'+(' FOR UPDATE' if using_postgres() else '')).fetchone()
        if not row:raise CloudError('Collega prima Fatture in Cloud.')
        data=unseal(row['secret'])
        if row['expires_at']<=time.time()+120:
            new=http('/oauth/token',payload=dict(grant_type='refresh_token',refresh_token=data['refresh_token'],**credentials()))
            if not new.get('access_token') or not new.get('refresh_token'):raise CloudError('Ricollega Fatture in Cloud.')
            data={'access_token':new['access_token'],'refresh_token':new['refresh_token']}
            cur.execute(f'UPDATE fic_connection SET secret={p()},expires_at={p()},updated_at={p()} WHERE id=1',
                        (seal(data),time.time()+int(new.get('expires_in',86400)),now()))
        return data['access_token']

def api(path):return http(path,token=token())

def day(value):
    try:return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:return ''
def cents(value):
    if value is None or isinstance(value,bool):return None
    try:
        n=Decimal(str(value));return int((n*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP)) if n.is_finite() else None
    except (InvalidOperation,ValueError,TypeError):return None

def normalize(remote,source):
    entity=remote.get('entity') or {}
    result=dict(supplier=str(entity.get('name') or remote.get('supplier_name') or 'Fornitore da verificare')[:500],
        vat=str(entity.get('vat_number') or entity.get('tax_code') or '')[:60],
        number=str(remote.get('invoice_number') or '')[:160],
        doc_date=day(remote.get('emission_date') or remote.get('emssion_date') or remote.get('date')),
        amount_cents=cents(remote.get('amount_gross')),currency=str((remote.get('currency') or {}).get('id') or '?'),
        due_date=day(remote.get('next_due_date')))
    payments=[]
    for item in remote.get('payments_list') or []:
        amount=cents(item.get('amount'));status=str(item.get('status') or '').lower()
        paid=day(item.get('paid_date'))
        # A paid_date without explicit status is evidence requiring review, not a confirmed payment.
        payments.append(dict(amount=amount,due=day(item.get('due_date')),paid=paid,
            status='paid' if status=='paid' and paid else 'open' if status in ('not_paid','unpaid') else 'unknown',
            method=str((item.get('payment_account') or {}).get('name') or 'Non indicato')[:100]))
    dates=[r['due'] for r in payments if r['due'] and r['status']!='paid']
    if dates:result['due_date']=min(dates)
    # Keep only useful document fields, never transient attachment URLs or API tokens.
    result['payload']=dump(dict(payments=payments,type=remote.get('document_type') or remote.get('type') or '',
        description=str(remote.get('description') or remote.get('subject') or '')[:2000],
        category=str(remote.get('category') or 'Fatture fornitori')[:150],
        payment_details=[{k:str(item.get(k) or '')[:200] for k in ('amount','due','iban','beneficiary','method','bank')} for item in (remote.get('payment_details') or [])[:50]],
        items=[dict(name=str(i.get('name') or '')[:300],qty=i.get('qty'),net_price=i.get('net_price')) for i in (remote.get('items_list') or [])[:300]]))
    return result


def sync_company(company_id):
    lease=secrets.token_urlsafe(24)
    with connect() as db:
        cur=db.cursor();company=cur.execute(f'SELECT * FROM fic_companies WHERE id={p()} AND enabled=1 AND available=1',(company_id,)).fetchone()
        if not company:return False
        claimed=cur.execute(f'UPDATE fic_companies SET lease={p()},lease_until={p()} WHERE id={p()} AND lease_until<{p()} RETURNING id',
                            (lease,time.time()+900,company_id,time.time())).fetchone()
        if not claimed:return False
    try:
        for source,kind in STREAMS:
            for page in range(1,51):
                path=f'/c/{company_id}/received_documents'+('/pending' if source=='pending' else '')
                params=dict(type=kind,fieldset='detailed',per_page=100,page=page)
                if source=='registered':params['q']="date >= '"+company['start_date']+"'"
                data=api(path+'?'+urlencode(params));rows=data.get('data') or []
                if not isinstance(rows,list):raise CloudError('Formato documenti inatteso: nessun dato eliminato.')
                previous_by_key={}
                valid_rows=[r for r in rows if isinstance(r,dict) and isinstance(r.get('id'),int)]
                if source=='pending' and valid_rows:
                    keys=[f'fic:{company_id}:{source}:{r["id"]}' for r in valid_rows]
                    with connect() as db:
                        prior=db.cursor().execute(f"SELECT key,payload FROM fic_documents WHERE key IN ({','.join(p() for _ in keys)})",tuple(keys)).fetchall()
                    previous_by_key={r['key']:load(r['payload'],{}) for r in prior}
                prepared=[]
                for remote in valid_rows:
                    key=f'fic:{company_id}:{source}:{remote["id"]}'
                    xml_cache={}
                    if source=='pending':
                        previous_payload=previous_by_key.get(key,{})
                        marker=str(remote.get('updated_at') or remote.get('filename') or '')
                        if previous_payload.get('xml_marker')==marker and 'xml_metadata' in previous_payload:
                            xml_cache=previous_payload.get('xml_metadata') or {}
                        elif remote.get('attachment_url'):
                            from .fatture_cloud_xml import retrieve
                            xml_cache=retrieve(str(remote['attachment_url'])) or {}
                        if xml_cache:
                            enriched=dict(remote)
                            for field,value in xml_cache.items():
                                if field=='payments_list' and any(r.get('status') for r in remote.get('payments_list') or []):continue
                                if field in ('emission_date','entity','payments_list','items_list') or not enriched.get(field):enriched[field]=value
                            remote=enriched
                    values=normalize(remote,source)
                    if source=='pending':
                        payload=load(values['payload'],{});payload.update(xml_metadata=xml_cache,xml_marker=str(remote.get('updated_at') or remote.get('filename') or ''))
                        values['payload']=dump(payload)
                    if values['doc_date'] and values['doc_date']<company['start_date']:continue
                    prepared.append((key,remote['id'],values))
                # Network calls above never hold a database transaction or lock.
                with connect() as db:
                    cur=db.cursor()
                    valid=cur.execute(f'SELECT id FROM fic_companies WHERE id={p()} AND enabled=1 AND available=1 AND lease={p()}',(company_id,lease)).fetchone()
                    if not valid:return False
                    for key,remote_id,values in prepared:
                        cols=list(values);fields=','.join(cols)
                        cur.execute(f'''INSERT INTO fic_documents(key,company_id,remote_id,source,stream,{fields},store,updated_at)
                            VALUES({','.join(p() for _ in range(5+len(cols)+2))}) ON CONFLICT(key) DO UPDATE SET
                            {','.join(k+'=excluded.'+k for k in cols)},review=CASE WHEN fic_documents.amount_cents IS DISTINCT FROM excluded.amount_cents THEN 'review' ELSE fic_documents.review END,updated_at=excluded.updated_at,version=fic_documents.version+1''',
                            (key,company_id,remote_id,source,kind,*values.values(),company['default_store'],now()))
                    cur.execute(f'UPDATE fic_companies SET lease_until={p()} WHERE id={p()} AND lease={p()}',(time.time()+900,company_id,lease))
                if page>=int(data.get('last_page') or 1):break
            else:raise CloudError('Importazione parziale: oltre 5.000 documenti per tipo. Riduci il periodo e aggiorna.')
        with connect() as db:
            db.cursor().execute(f'UPDATE fic_companies SET last_sync={p()},error={p()} WHERE id={p()} AND lease={p()}',(now(),'',company_id,lease))
        reconcile_local('Sincronizzazione automatica')
        return True
    except Exception as exc:
        message=str(exc) if isinstance(exc,CloudError) else str(exc.detail) if isinstance(exc,HTTPException) else 'Aggiornamento non completato: dati già importati conservati. Riprova più tardi.'
        with connect() as db:db.cursor().execute(f'UPDATE fic_companies SET error={p()} WHERE id={p()} AND lease={p()}',(message,company_id,lease))
        return False
    finally:
        with connect() as db:db.cursor().execute(f'UPDATE fic_companies SET lease={p()},lease_until=0,next_sync={p()} WHERE id={p()} AND lease={p()}',('',time.time()+21600,company_id,lease))


def effective(row):
    payload=load(row['payload'],{})
    total=row['amount_cents'];payments=payload.get('payments',[])
    paid=[r for r in payments if r['status']=='paid' and r['amount'] is not None and r['amount']>=0]
    local=load(row['local_payments'],[])
    remote_paid=sum(r['amount'] for r in paid)
    # Once the source confirms full settlement, its installments replace local evidence.
    if total is not None and remote_paid<total:
        matched=Counter((r['amount'],r['paid']) for r in paid)
        for item in local:
            identity=(item['amount'],item['paid'])
            if matched[identity]:matched[identity]-=1
            else:paid.append(item)
    paid_amount=sum(r['amount'] for r in paid)
    open_amount=None if total is None else max(0,total-paid_amount)
    known=bool(payments) and all(r['amount'] is not None and r['status'] in ('paid','open') for r in payments)
    sum_valid=total is not None and sum((r['amount'] or 0) for r in payments)==total
    state='paid' if total is not None and total>=0 and paid_amount==total and (paid or total==0 and known) else 'partial' if paid_amount and (known and sum_valid or row.get('declared_open')) else 'open' if known and sum_valid or row.get('declared_open') else 'unknown'
    if total is None or total<0 or row['currency']!='EUR' or paid_amount>(total or 0):state='unknown'
    due=row['local_due'] or row['due_date']
    if not row['local_due'] and open_amount:
        credit=max(0,paid_amount-remote_paid)
        unpaid=sorted([r for r in payments if r['status']!='paid' and r['amount'] is not None and r['amount']>0],key=lambda r:r['due'] or '9999-12-31')
        for installment in unpaid:
            if credit>=installment['amount']:credit-=installment['amount'];continue
            if installment['due']:due=installment['due']
            break
    return dict(state=state,state_label=STATES[state],paid=paid,paid_cents=paid_amount,remaining=open_amount,
                due=due,payload=payload,total=total,local_entries=local)


def norm(value):return ''.join(c for c in unicodedata.normalize('NFKD',str(value).lower()) if c.isalnum())
def vat_id(value):
    value=norm(value)
    return value[2:] if value.startswith('it') and value[2:].isdigit() else value

def strong_id(row):
    # Never collapse two different supplier invoices just because amounts coincide.
    return (row['company_id'],vat_id(row['vat']) if row['vat'] else norm(row['supplier']),str(row['number']).strip().casefold(),row['doc_date']) if row['number'] and row['doc_date'] else None

def candidates(row,expenses,documents):
    matches=[]
    for other in documents:
        if other['key']==row['key'] or other['review']=='ignored':continue
        exact=strong_id(row) is not None and strong_id(row)==strong_id(other)
        possible=row['amount_cents'] is not None and row['amount_cents']==other['amount_cents'] and row['doc_date']==other['doc_date'] and norm(row['supplier'])==norm(other['supplier']) and row['company_id']==other['company_id']
        if exact or possible:matches.append(dict(key=other['key'],description=other['supplier']+' · '+other['number'],status=effective(other)['state_label'],reason='Stesso numero, fornitore e data' if exact else 'Stessi fornitore, data e importo',url=ROOT+'?document='+other['key']))
    stores={'spinza'} if row.get('store')=='spinza' else {'reburger_camaldoli','reburger_maggio'} if row.get('store') in ('reburger_camaldoli','reburger_maggio') else None
    name=norm(row['supplier'])
    for expense in expenses:
        if stores and expense['store'] not in stores:continue
        desc=norm(expense['description'])
        same_number=bool(row['number']) and norm(row['number']) in desc
        same_amount=row['amount_cents'] is not None and expense['amount']==row['amount_cents']
        same_supplier=bool(name) and (name in desc or desc in name and len(desc)>5)
        if (same_amount and (same_supplier or expense['day']==row['doc_date'])) or (same_supplier and same_number):
            matches.append(dict(key=expense['key'],description=expense['description'],status=expense['status'],reason='Possibile spesa già presente: controlla documento e pagamento',url=expense['url']))
    return matches


class CandidateIndex:
    """Normalize once per page; preserve the exact existing duplicate rules."""
    def __init__(self,expenses,documents):
        self.documents=documents;self.strong=defaultdict(list);self.possible=defaultdict(list)
        for index,row in enumerate(documents):
            if row['review']=='ignored':continue
            identity=strong_id(row)
            if identity:self.strong[identity].append(index)
            self.possible[(row['company_id'],row['doc_date'],row['amount_cents'],norm(row['supplier']))].append(index)
        self.expenses=[(row,norm(row['description'])) for row in expenses]
    def matches(self,row):
        indices=set(self.strong.get(strong_id(row),()))
        if row['amount_cents'] is not None:
            indices.update(self.possible.get((row['company_id'],row['doc_date'],row['amount_cents'],norm(row['supplier'])),()))
        matches=[]
        for index in sorted(indices):
            other=self.documents[index]
            if other['key']==row['key']:continue
            exact=strong_id(row) is not None and strong_id(row)==strong_id(other)
            matches.append(dict(key=other['key'],description=other['supplier']+' · '+other['number'],status=effective(other)['state_label'],reason='Stesso numero, fornitore e data' if exact else 'Stessi fornitore, data e importo',url=ROOT+'?document='+other['key']))
        stores={'spinza'} if row.get('store')=='spinza' else {'reburger_camaldoli','reburger_maggio'} if row.get('store') in ('reburger_camaldoli','reburger_maggio') else None
        name=norm(row['supplier']);number=norm(row['number'])
        for expense,desc in self.expenses:
            if stores and expense['store'] not in stores:continue
            same_amount=row['amount_cents'] is not None and expense['amount']==row['amount_cents']
            same_supplier=bool(name) and (name in desc or desc in name and len(desc)>5)
            if (same_amount and (same_supplier or expense['day']==row['doc_date'])) or (same_supplier and bool(row['number']) and number in desc):
                matches.append(dict(key=expense['key'],description=expense['description'],status=expense['status'],reason='Possibile spesa già presente: controlla documento e pagamento',url=expense['url']))
        return matches


def archive_rows(cur, include_review=True):
    """Only explicitly reviewed, allocated invoices enter the common expense ledger."""
    exists=cur.execute("SELECT to_regclass('public.fic_documents') AS name" if using_postgres() else "SELECT name FROM sqlite_master WHERE type='table' AND name='fic_documents'").fetchone()
    if not exists or not exists['name']:return []
    from .expense_archive import record
    rows=[]
    reviews="review IN ('confirmed','review')" if include_review else "review='confirmed'"
    for source in cur.execute("SELECT * FROM fic_documents WHERE "+reviews+" AND target_key=''").fetchall():
        row=dict(source)
        e=effective(row)
        desc=row['supplier']+' · fattura '+(row['number'] or str(row['remote_id']))
        category=e['payload'].get('category') or 'Fatture fornitori'
        if row['review']=='review' or e['state']=='unknown' or row['store'] not in ('spinza','reburger_camaldoli','reburger_maggio'):
            rows.append(record(row['key'],row['store'] or 'aziende',row['doc_date'],desc,row['amount_cents'] if row['currency']=='EUR' else None,category,'Fatture in Cloud','document',ROOT+'?document='+row['key']))
            continue
        for i,item in enumerate(e['paid']):
            rows.append(record(row['key']+':paid:'+str(i),row['store'],item['paid'],desc,item['amount'],category,'Fatture in Cloud','paid',ROOT+'?document='+row['key'],item.get('method') or 'Non indicato'))
        if e['remaining']:
            rows.append(record(row['key']+':open',row['store'],e['due'] or row['doc_date'],desc,e['remaining'],category,'Fatture in Cloud','open',ROOT+'?document='+row['key']))
    return rows


def reconcile_local(username='Sincronizzazione automatica'):
    from .expense_archive import collect
    from .fatture_cloud_matching import reconcile
    with connect() as db:
        cur=db.cursor()
        if not using_postgres():cur.execute('BEGIN IMMEDIATE')
        return reconcile(cur,collect(cur,include_cloud=False),username)


def sync_due():
    with connect() as db:
        cur=db.cursor()
        if not cur.execute('SELECT id FROM fic_connection WHERE id=1').fetchone():return
        companies=cur.execute(f'SELECT id FROM fic_companies WHERE available=1 AND enabled=1 AND next_sync<={p()} AND lease_until<{p()}',(time.time(),time.time())).fetchall()
    for company in companies:
        if _stop.is_set():break
        sync_company(company['id'])


def install(app,site):
    def admin(request):
        user=site['require_login'](request)
        if not user or not site['is_admin'](request):raise HTTPException(403,'Sezione riservata agli admin.')
        return user
    def csrf(request):return request.session.setdefault('fic_csrf',secrets.token_urlsafe(32))
    def check(request,form):
        if not hmac.compare_digest(str(form.get('csrf','')),csrf(request)):raise HTTPException(403,'Ricarica la pagina e riprova.')
    def redirect(message):return RedirectResponse(ROOT+'?'+urlencode({'message':message}),303,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
    def expenses(cur):
        from .expense_archive import collect
        return [r for r in collect(cur,include_cloud=False) if r['origin']!='Fatture in Cloud']

    @app.on_event('startup')
    def startup():
        with connect() as db:schema(db.cursor())
        _stop.clear()
        def work():
            while not _stop.wait(30):
                try:sync_due()
                except Exception:pass  # No secrets/response bodies in logs; per-company errors are on the page.
        threading.Thread(target=work,daemon=True,name='fatture-cloud-sync').start()
    @app.on_event('shutdown')
    def shutdown():_stop.set()

    @app.get(ROOT)
    def index(request:Request,tab:str='open',company:int=0,store:str='',start:str='',end:str='',q:str='',page:int=1,document:str='',message:str=''):
        user=admin(request)
        store=store or request.session.get('active_store') or 'ALL'
        if tab not in ('all','review','open','paid','overdue','week','duplicates','ignored'):raise HTTPException(422,'Filtro non valido.')
        if store not in ('ALL',*site['STORES']):raise HTTPException(422,'Negozio non valido.')
        request.session['active_store']=store
        if (start and not day(start)) or (end and not day(end)) or start and end and start>end:raise HTTPException(422,'Periodo non valido.')
        with connect() as db:
            cur=db.cursor();connection=bool(cur.execute('SELECT id FROM fic_connection WHERE id=1').fetchone())
            companies=[dict(r) for r in cur.execute('SELECT * FROM fic_companies ORDER BY name').fetchall()]
            company_stores={}
            for mapping in cur.execute('SELECT company_id,store FROM fic_company_stores ORDER BY store').fetchall():
                company_stores.setdefault(mapping['company_id'],[]).append(mapping['store'])
            for company_row in companies:company_row['stores']=company_stores.get(company_row['id'],[])
            # Local metadata only. Opening a page never causes API/photo calls.
            docs=[dict(r) for r in cur.execute('SELECT * FROM fic_documents ORDER BY doc_date DESC,key').fetchall()]
            old=expenses(cur) if docs else []
            from .fatture_cloud_matching import payment_aliases
            aliases=payment_aliases(cur)
        names={r['id']:r['name'] for r in companies};rows=[]
        match_index=CandidateIndex(old,docs)
        from .fatture_cloud_matching import resolve
        resolved=resolve(docs,old,aliases)
        for row in resolved:
            row['company']=names.get(row['company_id'],'Azienda')
            row['company_stores']=company_stores.get(row['company_id'],[])
            row['store_label']=site['STORES'].get(row['store']) or (' · '.join(site['STORES'][key] for key in row['company_stores'] if key in site['STORES']) if row['company_stores'] else 'Negozio da assegnare')
            row['duplicates']=match_index.matches(row) if row['review'] not in ('ignored','linked') else []
            row['overdue']=bool(row['remaining'] and row['due'] and row['due']<today().isoformat() and row['state'] in ('open','partial'))
            row['week']=bool(row['remaining'] and row['due'] and today().isoformat()<=row['due']<=(today()+timedelta(days=7)).isoformat() and row['state'] in ('open','partial'))
            row['needs_review']=row['state']=='unknown' or row['broken_link'] or (row['review']!='linked' and (row['review']=='review' or not row['store']))
            if company and row['company_id']!=company:continue
            from .store_selection import selected as display_stores
            chosen_stores=display_stores(request)
            if chosen_stores and not (row['store'] in chosen_stores if row['store'] else not row['company_stores'] or any(key in chosen_stores for key in row['company_stores'])):continue
            if store!='ALL':
                if row['store'] and row['store']!=store:continue
                if not row['store'] and row['company_stores'] and store not in row['company_stores']:continue
            if start and (not row['doc_date'] or row['doc_date']<start):continue
            if end and (not row['doc_date'] or row['doc_date']>end):continue
            if q.casefold() not in (' '.join([row['supplier'],row['number'],row['company'],row['payload']['description']])).casefold():continue
            rows.append(row)
        active=[r for r in rows if r['review']!='ignored' and not r['duplicate_of']]
        summary=dict(review=sum(r['needs_review'] for r in active),duplicates=sum(bool(r['duplicates']) for r in active),
            paid=sum(r['paid_cents'] for r in active if r['state']=='paid' and not r['broken_link']),
            paid_count=sum(r['state']=='paid' and not r['broken_link'] for r in active),
            pending=sum(r['remaining'] or 0 for r in active if r['state'] in ('open','partial')),
            unknown=sum(r['state']=='unknown' for r in active),
            overdue=sum(r['remaining'] or 0 for r in active if r['overdue']),
            week=sum(r['remaining'] or 0 for r in active if r['week']))
        filters={'all':lambda r:r['review']!='ignored' and not r['duplicate_of'],
            'review':lambda r:r['needs_review'] and r['review']!='ignored' and not r['duplicate_of'],
            'open':lambda r:r['state']!='paid' and r['review']!='ignored' and not r['duplicate_of'],
            'paid':lambda r:r['state']=='paid' and r['review']!='ignored' and not r['broken_link'] and not r['duplicate_of'],
            'overdue':lambda r:r['overdue'] and r['review']!='ignored' and not r['duplicate_of'],
            'week':lambda r:r['week'] and r['review']!='ignored' and not r['duplicate_of'],
            'duplicates':lambda r:(bool(r['duplicates']) or bool(r['duplicate_of'])) and r['review']!='ignored',
            'ignored':lambda r:r['review']=='ignored'}
        rows=[r for r in rows if filters[tab](r)]
        if tab in ('open','overdue','week'):rows.sort(key=lambda r:(r['due'] or '9999-12-31',r['doc_date'],r['key']))
        count=len(rows);page=max(1,page)
        selected=next((r for r in resolved if r['key']==document),None)
        if selected:
            selected['company']=names.get(selected['company_id'],'Azienda')
            selected['duplicates']=match_index.matches(selected) if selected['review'] not in ('linked','ignored') else []
        return site['render']('fatture_cloud.html',request=request,user=user,root=ROOT,connected=connection,configured=configured(),
            readiness=readiness(),companies=companies,rows=rows[(page-1)*25:page*25],count=count,page=page,tab=tab,company=company,store=store,
            start=start,end=end,q=q,summary=summary,selected=selected,syncing=any(c['enabled'] and (c['lease_until']>time.time() or not c['next_sync']) for c in companies),csrf=csrf(request),stores=site['STORES'],message=message,today=today().isoformat(),
            page_url=lambda **kw:ROOT+'?'+urlencode(dict(tab=tab,company=company,store=store,start=start,end=end,q=q)|kw),
            tabs=[('open','Da pagare'),('paid','Già pagate'),('overdue','Scadute'),('week','Entro 7 giorni'),('review','Da verificare'),('all','Tutte'),('duplicates','Corrispondenze'),('ignored','Escluse')])

    @app.post(ROOT+'/riconcilia')
    async def reconcile_invoices(request:Request):
        user=admin(request);form=await request.form();check(request,form)
        changes=await run_in_threadpool(reconcile_local,user['username'])
        return redirect(str(len(changes))+' fatture collegate a voci già presenti ('+str(sum(r['status']=='paid' for r in changes))+' a pagamenti già eseguiti). Nessun nuovo pagamento registrato.')

    @app.get(ROOT+'/cerca-spese')
    def search_expenses(request:Request,q:str='',page:int=1):
        admin(request)
        q=q.strip().casefold()[:200]
        if len(q)<2:return JSONResponse({'items':[],'has_more':False},headers={'Cache-Control':'no-store'})
        with connect() as db:rows=expenses(db.cursor())
        rows=[r for r in rows if r['status'] in ('paid','open') and q in (r['description']+' '+r['day']).casefold()]
        offset=(max(1,page)-1)*20
        return JSONResponse({'items':[dict(key=r['key'],description=r['description'],day=r['day'],amount=r['amount'],status=r['status']) for r in rows[offset:offset+20]],'has_more':offset+20<len(rows)},headers={'Cache-Control':'no-store'})

    @app.post(ROOT+'/collega')
    async def authorize(request:Request):
        user=admin(request);form=await request.form();check(request,form)
        if not configured():raise HTTPException(503,'Configurare FIC_CLIENT_ID, FIC_CLIENT_SECRET e SESSION_SECRET su Render.')
        state=secrets.token_urlsafe(40);verifier=secrets.token_urlsafe(64)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with connect() as db:
            cur=db.cursor();cur.execute(f'DELETE FROM fic_oauth_states WHERE expires_at<{p()}',(time.time(),))
            cur.execute(f'INSERT INTO fic_oauth_states VALUES({p()},{p()},{p()},{p()})',
                (hashlib.sha256(state.encode()).hexdigest(),user['id'],seal(verifier),time.time()+600))
        request.session['fic_state']=state
        url=API+'/oauth/authorize?'+urlencode(dict(response_type='code',client_id=os.environ['FIC_CLIENT_ID'],redirect_uri=CALLBACK,
            scope=SCOPES,state=state,code_challenge=challenge,code_challenge_method='S256'))
        response=RedirectResponse(url,303,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
        # A late presence/static response can overwrite Starlette's whole session
        # cookie. Keep the browser-bound OAuth nonce in its own short-lived cookie.
        response.set_cookie(OAUTH_COOKIE,state,max_age=600,secure=True,httponly=True,samesite='lax',path='/')
        return response

    @app.get(ROOT+'/callback')
    def callback(request:Request,state:str='',code:str='',error:str=''):
        request.scope['query_string']=b''  # Authorization codes must not reach access logs/referrers.
        user=admin(request)
        legacy_state=request.session.pop('fic_state','')
        expected=request.cookies.get(OAUTH_COOKIE) or legacy_state
        if not state or not expected or not hmac.compare_digest(state,expected):raise HTTPException(400,'Autorizzazione non valida o scaduta. Riparti da Collega.')
        with connect() as db:
            row=db.cursor().execute(f'DELETE FROM fic_oauth_states WHERE nonce={p()} AND user_id={p()} AND expires_at>{p()} RETURNING *',
                (hashlib.sha256(state.encode()).hexdigest(),user['id'],time.time())).fetchone()
        if not row:raise HTTPException(400,'Autorizzazione già usata o scaduta. Riparti da Collega.')
        def finish(message):
            response=redirect(message)
            response.delete_cookie(OAUTH_COOKIE,path='/',secure=True,httponly=True,samesite='lax')
            return response
        if error or not code:return finish('Autorizzazione annullata. Nessun documento importato.')
        try:
            received=http('/oauth/token',payload=dict(grant_type='authorization_code',code=code,redirect_uri=CALLBACK,code_verifier=unseal(row['verifier']),**credentials()))
            if not received.get('access_token') or not received.get('refresh_token'):raise CloudError('Autorizzazione incompleta: riprova.')
            response=http('/user/companies',token=received['access_token'])
            companies=(response.get('data') or {}).get('companies') or []
            def flatten(items):
                for item in items:
                    if item.get('type')=='company':yield item
                    yield from flatten(item.get('controlled_companies') or [])
            with connect() as db:
                cur=db.cursor()
                cur.execute(f'''INSERT INTO fic_connection VALUES(1,{p()},{p()},{p()},{p()}) ON CONFLICT(id) DO UPDATE SET
                    secret=excluded.secret,expires_at=excluded.expires_at,connected_by=excluded.connected_by,updated_at=excluded.updated_at''',
                    (seal(dict(access_token=received['access_token'],refresh_token=received['refresh_token'])),time.time()+int(received.get('expires_in',86400)),user['id'],now()))
                cur.execute('UPDATE fic_companies SET available=0,enabled=0')
                for company in flatten(companies):
                    cur.execute(f'''INSERT INTO fic_companies(id,name,vat,start_date) VALUES({p()},{p()},{p()},{p()}) ON CONFLICT(id)
                        DO UPDATE SET name=excluded.name,vat=excluded.vat,available=1''',
                        (company['id'],str(company.get('name') or 'Azienda'),str(company.get('vat_number') or ''),today().replace(day=1).isoformat()))
        except CloudError as exc:return finish(str(exc))
        return finish('Collegamento autorizzato. Scegli le aziende e la data da cui importare, poi attiva la sincronizzazione.')

    @app.post(ROOT+'/azienda')
    async def company_config(request:Request):
        admin(request);form=await request.form();check(request,form)
        try:cid=int(form.get('company_id',''))
        except ValueError:raise HTTPException(422,'Azienda non valida.')
        start=day(form.get('start_date'));store=str(form.get('default_store',''))
        linked_stores=list(dict.fromkeys(str(key) for key in form.getlist('company_stores')))
        if any(key not in site['STORES'] for key in linked_stores):raise HTTPException(422,'Negozio non valido.')
        if 'stores_configured' in form and not linked_stores:raise HTTPException(422,'Seleziona almeno un negozio per l’azienda.')
        if linked_stores and store and store not in linked_stores:raise HTTPException(422,'Il negozio predefinito deve appartenere all’azienda.')
        if not start or start>today().isoformat() or store and store not in site['STORES']:raise HTTPException(422,'Controlla data iniziale e negozio.')
        with connect() as db:
            row=db.cursor().execute(f'''UPDATE fic_companies SET enabled={p()},default_store={p()},start_date={p()},next_sync=0
                WHERE id={p()} AND available=1 RETURNING id''',(1 if form.get('enabled')=='1' else 0,store,start,cid)).fetchone()
            if not row:raise HTTPException(404,'Azienda non autorizzata.')
            if 'stores_configured' in form or linked_stores:
                cur=db.cursor()
                cur.execute(f'DELETE FROM fic_company_stores WHERE company_id={p()}',(cid,))
                for key in linked_stores:cur.execute(f'INSERT INTO fic_company_stores(company_id,store) VALUES({p()},{p()})',(cid,key))
        return redirect('Impostazioni salvate. Le aziende attivate saranno aggiornate in background; nessuna lettura AI.')

    @app.post(ROOT+'/aggiorna')
    async def synchronize(request:Request):
        admin(request);form=await request.form();check(request,form)
        with connect() as db:db.cursor().execute('UPDATE fic_companies SET next_sync=0 WHERE enabled=1 AND available=1')
        return redirect('Aggiornamento richiesto: partirà entro 30 secondi. Puoi continuare a usare il gestionale.')

    @app.post(ROOT+'/scollega')
    async def disconnect(request:Request):
        admin(request);form=await request.form();check(request,form)
        with connect() as db:
            cur=db.cursor();cur.execute('DELETE FROM fic_connection');cur.execute('DELETE FROM fic_oauth_states');cur.execute('UPDATE fic_companies SET enabled=0,available=0')
        request.session.pop('fic_state',None)
        return redirect('Collegamento rimosso. Documenti e storico conservati. Puoi revocare anche il consenso nelle applicazioni collegate di Fatture in Cloud.')

    @app.post(ROOT+'/documento')
    async def document_action(request:Request):
        user=admin(request);form=await request.form();check(request,form)
        def save():
            from .expense_archive import collect
            with connect() as db:
                cur=db.cursor()
                if using_postgres():cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('fic-document-actions',))
                else:cur.execute('BEGIN IMMEDIATE')
                row=cur.execute(f'SELECT * FROM fic_documents WHERE key={p()}'+(' FOR UPDATE' if using_postgres() else ''),(str(form.get('key','')),)).fetchone()
                if not row:raise HTTPException(404,'Documento non trovato.')
                try:version=int(form.get('version',''))
                except ValueError:raise HTTPException(422,'Ricarica la scheda.')
                if version!=row['version']:raise HTTPException(409,'Documento aggiornato: ricarica la scheda prima di salvare.')
                row=dict(row);before=dict(row);action=str(form.get('action',''))
                if action=='assign':
                    store=str(form.get('store',''));due=str(form.get('due',''))
                    if store not in site['STORES'] or due and not day(due):raise HTTPException(422,'Controlla negozio e scadenza.')
                    row['store']=store
                    if day(due)!=effective(row)['due']:row['local_due']=day(due)
                elif action in ('approve','approve_open'):
                    if action=='approve_open':row['declared_open']=1
                    if row['store'] not in site['STORES'] or not row['doc_date'] or effective(row)['state']=='unknown':raise HTTPException(422,'Assegna il negozio e verifica gli importi/pagamenti prima di confermare. Puoi registrare il saldo se conosci il pagamento reale.')
                    all_docs=[dict(r) for r in cur.execute('SELECT * FROM fic_documents').fetchall()]
                    if any(d['key']!=row['key'] and d['review']=='confirmed' and strong_id(row) and strong_id(d)==strong_id(row) for d in all_docs):raise HTTPException(422,'Questa fattura è già confermata: collegala al documento esistente, senza aggiungere una seconda spesa.')
                    if (candidates(row,expenses(cur),all_docs) or not row['number']) and form.get('duplicates_checked')!='1':raise HTTPException(422,'Ci sono possibili duplicati: verifica e spunta la conferma prima di aggiungere la spesa.')
                    row['review']='confirmed';row['target_key']=''
                elif action=='link':
                    key=str(form.get('target',''))
                    # Only an actual accounting entry can stand in for the imported invoice.
                    options=[e for e in expenses(cur) if e['status'] in ('paid','open')]
                    target=next((e for e in options if e['key']==key),None)
                    if target is None:
                        target=cur.execute(f"SELECT * FROM fic_documents WHERE key={p()} AND review='confirmed' AND target_key='' AND company_id={p()}",(key,row['company_id'])).fetchone()
                    if not target or key==row['key']:raise HTTPException(422,'Conferma prima il documento principale o scegli una spesa già presente, aperta o pagata.')
                    target_amount=target.get('amount') if isinstance(target,dict) and 'amount' in target else target['amount_cents']
                    if row['currency']!='EUR' or row['amount_cents'] is None or target_amount!=row['amount_cents']:raise HTTPException(422,'Gli importi non coincidono: verifica prima il pagamento, senza segnare saldata una fattura diversa.')
                    row['target_key']=key;row['review']='linked';row['store']=target['store']
                elif action in ('paid','settle'):
                    if row['review'] in ('linked','ignored'):raise HTTPException(409,'Il pagamento è gestito dalla spesa collegata: apri quella voce, senza duplicarlo.')
                    if action=='settle':
                        store=str(form.get('store') or row['store'])
                        if store not in site['STORES'] or not row['doc_date']:raise HTTPException(422,'Indica il negozio e verifica la data fattura.')
                        row['store']=store
                        all_docs=[dict(r) for r in cur.execute('SELECT * FROM fic_documents').fetchall()]
                        if any(d['key']!=row['key'] and d['review']=='confirmed' and strong_id(row) and strong_id(d)==strong_id(row) for d in all_docs):raise HTTPException(422,'Esiste già la stessa fattura confermata: collegala, senza registrare un altro pagamento.')
                        if (candidates(row,expenses(cur),all_docs) or not row['number']) and form.get('duplicates_checked')!='1':raise HTTPException(422,'Controlla le corrispondenze e conferma che il pagamento non sia già registrato.')
                        if str(form.get('method')) not in ('Bonifico','Addebito bancario','Carta','Assegno','Altro · già registrato'):raise HTTPException(422,'Scegli il metodo effettivo di pagamento.')
                    e=effective(row);paid=day(form.get('paid_date'));amount=cents(str(form.get('amount','')).replace(',','.'))
                    if not paid or paid>today().isoformat() or amount is None or amount<=0 or e['remaining'] is None or amount>e['remaining']:raise HTTPException(422,'Inserisci importo reale positivo entro il residuo e data del pagamento già effettuato.')
                    reference=str(form.get('payment_reference') or '').strip()
                    if len(reference)>120:raise HTTPException(422,'Il riferimento del pagamento può avere al massimo 120 caratteri.')
                    local=load(row['local_payments'],[]);local.append(dict(amount=amount,paid=paid,status='paid',due='',method=str(form.get('method') or 'Non indicato')[:100],reference=reference,username=user['username']))
                    row['local_payments']=dump(local)
                    if action=='settle':row['review']='confirmed';row['declared_open']=1
                elif action=='undo_payment':
                    local=load(row['local_payments'],[])
                    try:index=int(form.get('payment_index',''))
                    except ValueError:raise HTTPException(422,'Registrazione non valida.')
                    if index<0 or index>=len(local):raise HTTPException(409,'La registrazione è già cambiata: ricarica la scheda.')
                    local.pop(index);row['local_payments']=dump(local)
                elif action in ('ignore','review'):
                    row['review']='ignored' if action=='ignore' else 'review';row['target_key']=''
                else:raise HTTPException(422,'Azione non valida.')
                cur.execute(f'''UPDATE fic_documents SET store={p()},local_due={p()},local_payments={p()},review={p()},target_key={p()},declared_open={p()},version=version+1 WHERE key={p()}''',
                    (row['store'],row['local_due'],row['local_payments'],row['review'],row['target_key'],row['declared_open'],row['key']))
                cur.execute(f'INSERT INTO fic_audit VALUES({",".join(p() for _ in range(7))})',
                    (secrets.token_urlsafe(24),row['key'],user['username'],action,dump(before),dump(row),now()))
                return row['key']
        key=await run_in_threadpool(save)
        message='Pagamento registrato: la fattura saldata è in Già pagate; l’eventuale residuo resta Da pagare.' if form.get('action')=='settle' else 'Modifica salvata. Nessun pagamento bancario eseguito.'
        return RedirectResponse(ROOT+'?'+urlencode(dict(document=key,message=message)),303)

    @app.get(ROOT+'/dati-pagamento')
    def payment_details(request:Request,key:str):
        admin(request)
        with connect() as db:row=db.cursor().execute(f'SELECT * FROM fic_documents WHERE key={p()}',(key,)).fetchone()
        if not row:raise HTTPException(404,'Documento non trovato.')
        payload=load(row['payload'],{});details=payload.get('payment_details') or []
        if not details:
            path=f'/c/{row["company_id"]}/received_documents'+('/pending' if row['source']=='pending' else '')+'/'+str(row['remote_id'])
            try:
                remote=api(path+'?fieldset=detailed').get('data') or {}
                from .fatture_cloud_xml import retrieve
                parsed=retrieve(str(remote.get('attachment_url') or '')) or {}
                details=parsed.get('payment_details') or []
            except CloudError as exc:raise HTTPException(502,str(exc))
        return JSONResponse({'supplier':row['supplier'],'reference':'Saldo fattura '+row['number']+' del '+row['doc_date'],
            'details':[{k:str(item.get(k) or '')[:200] for k in ('amount','due','iban','beneficiary','method','bank')} for item in details[:50]]},headers={'Cache-Control':'private, no-store'})

    @app.get(ROOT+'/pdf')
    def readable_pdf(request:Request,key:str):
        admin(request)
        with connect() as db:row=db.cursor().execute(f'SELECT * FROM fic_documents WHERE key={p()}',(key,)).fetchone()
        if not row:raise HTTPException(404,'Documento non trovato.')
        path=f'/c/{row["company_id"]}/received_documents'+('/pending' if row['source']=='pending' else '')+'/'+str(row['remote_id'])
        try:
            remote=api(path+'?fieldset=detailed').get('data') or {}
            from .fatture_cloud_xml import download
            data=download(str(remote.get('attachment_url') or ''))
            if not data.startswith(b'%PDF'):
                from .fatture_cloud_pdf import make_pdf
                data=make_pdf(data)
        except CloudError as exc:raise HTTPException(502,str(exc))
        except Exception:raise HTTPException(422,'Copia PDF non disponibile per questo allegato. Usa Apri originale per scaricare il file fornito da Fatture in Cloud.')
        return Response(data,media_type='application/pdf',headers={'Content-Disposition':'inline; filename="fattura-leggibile.pdf"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    @app.get(ROOT+'/originale')
    def original(request:Request,key:str):
        admin(request)
        with connect() as db:row=db.cursor().execute(f'SELECT * FROM fic_documents WHERE key={p()}',(key,)).fetchone()
        if not row:raise HTTPException(404,'Documento non trovato.')
        path=f'/c/{row["company_id"]}/received_documents'+('/pending' if row['source']=='pending' else '')+'/'+str(row['remote_id'])
        try:data=api(path+'?fieldset=detailed').get('data') or {}
        except CloudError as exc:raise HTTPException(502,str(exc))
        url=data.get('attachment_url') or ''
        parsed=urlsplit(url)
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:raise HTTPException(404,'Originale non disponibile tramite API. Aprilo in Fatture in Cloud.')
        return RedirectResponse(url,303,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


def attach_provenance(cur,rows):
    exists=cur.execute("SELECT to_regclass('public.fic_documents') AS name" if using_postgres() else "SELECT name FROM sqlite_master WHERE type='table' AND name='fic_documents'").fetchone()
    if not exists or not exists['name']:return
    bykey={r['key']:r for r in rows}
    for doc in cur.execute("SELECT key,target_key,supplier,number FROM fic_documents WHERE review='linked'").fetchall():
        target=bykey.get(doc['target_key']) or next((r for r in rows if r['key'].startswith(doc['target_key']+':')),None)
        if target:
            target['provenance'].append(dict(description='Fatture in Cloud · '+doc['supplier']+' · '+doc['number'],url=ROOT+'?document='+doc['key'],key=''))
