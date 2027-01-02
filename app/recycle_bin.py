"""Transactional deletion snapshots. Only administrators can list or restore them."""
import base64,gzip,json,re,secrets,sqlite3
from datetime import datetime,date
from decimal import Decimal
from zoneinfo import ZoneInfo
from fastapi import Request,HTTPException
from fastapi.responses import RedirectResponse
from . import db

LABELS={'cash_company_count_adjustments':'Rettifica conteggio cash','products':'Prodotto inventario','closures':'Chiusura originale','invoices_docs':'Fattura originale','secondary_expenses':'Spesa secondaria','closure_reports':'Report chiusura','cash_entries':'Incasso','cash_expenses':'Spesa','archive_files':'File archiviato','archive_folders':'Cartella archiviata','cash_company_spending':'Spesa in contanti','cash_store_receipts':'Contanti registrati','cash_other_income':'Altra entrata contanti','cash_expense_documents':'Ricevuta spesa cash','order_queue':'Richiesta ordine','inventory_period_count_headers':'Report inventario','expense_program':'Programma spese'}
def ph():return '%s' if db.using_postgres() else '?'
def now():return datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds')
def schema(cur):
    blob='BYTEA' if db.using_postgres() else 'BLOB'
    cur.execute(f'''CREATE TABLE IF NOT EXISTS recycle_bin (
        token TEXT PRIMARY KEY,label TEXT NOT NULL,store TEXT NOT NULL,deleted_by TEXT NOT NULL,
        deleted_at TEXT NOT NULL,source TEXT NOT NULL,payload {blob} NOT NULL,
        restored_by TEXT NOT NULL DEFAULT '',restored_at TEXT NOT NULL DEFAULT '')''')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_recycle_bin_status ON recycle_bin(restored_at,deleted_at)')
def encode(value):
    if isinstance(value,(bytes,bytearray,memoryview)):return {'__binary__':base64.b64encode(bytes(value)).decode()}
    if isinstance(value,(date,datetime)):return {'__date__':value.isoformat()}
    if isinstance(value,Decimal):return {'__decimal__':str(value)}
    raise TypeError(type(value).__name__)
def decode(value):
    if set(value)=={'__binary__'}:return base64.b64decode(value['__binary__'])
    if set(value)=={'__date__'}:return value['__date__']
    if set(value)=={'__decimal__'}:return Decimal(value['__decimal__'])
    return value
def pack(value):return gzip.compress(json.dumps(value,default=encode,ensure_ascii=False).encode())
def unpack(value):return json.loads(gzip.decompress(bytes(value)),object_hook=decode)
def ident(value):
    if not re.fullmatch(r'[a-z_][a-z0-9_]*',value):raise ValueError('Identificatore non valido')
    return '"'+value+'"'
def snapshot(cur,table,where='',args=()):
    return {'table':table,'rows':[dict(r) for r in cur.execute('SELECT * FROM '+ident(table)+(' WHERE '+where if where else ''),args).fetchall()]}
def record(cur,request,chunks,label=None,legacy=None,updates=()):
    chunks=[c for c in chunks if c['rows']]
    if not chunks and not legacy and not updates:return
    session=request.session;user=session.get('user') or {}
    scope=getattr(request,'scope',None)
    if scope is None:scope=request.__dict__.setdefault('_recycle_scope',{})
    token=scope.setdefault('recycle_token',secrets.token_urlsafe(32))
    old=cur.execute(f'SELECT payload,label FROM recycle_bin WHERE token={ph()}',(token,)).fetchone()
    payload=unpack(old['payload']) if old else {'version':1,'chunks':[]}
    payload['chunks'].extend(chunks)
    if legacy:payload['legacy']=legacy
    if updates:payload.setdefault('updates',[]).extend(updates)
    stores={str(r.get('store','')) for c in payload['chunks'] for r in c['rows'] if r.get('store')}
    store=next(iter(stores)) if len(stores)==1 else 'ALL'
    if not label:
        primary=next((c for c in reversed(chunks) if c['table'] in LABELS),None)
        if primary:
            r=primary['rows'][0];detail=r.get('name') or r.get('filename') or r.get('closure_date') or r.get('description') or r.get('flow_date') or ''
            label=LABELS[primary['table']]+(' · '+str(detail)[:140] if detail else '')
        else:label=old['label'] if old else 'Dati eliminati'
    cur.execute(f'''INSERT INTO recycle_bin(token,label,store,deleted_by,deleted_at,source,payload) VALUES({','.join([ph()]*7)})
        ON CONFLICT(token) DO UPDATE SET label=excluded.label,store=excluded.store,payload=excluded.payload''',
        (token,label,store,user.get('username','Admin'),now(),getattr(getattr(request,'url',None),'path','/eliminazione'),pack(payload)))
def delete(cur,request,sql,args=()):
    match=re.fullmatch(r'\s*DELETE\s+FROM\s+([a-z_][a-z0-9_]*)(\s+WHERE\s+.+)?\s*',sql,re.I|re.S)
    if not match:raise RuntimeError('Eliminazione non archiviabile')
    table=match[1];tail=match[2] or ''
    # DELETE RETURNING captures exactly the rows removed, even during concurrent edits.
    # The snapshot and the deletion commit together; any archive failure rolls both back.
    rows=cur.execute(sql+' RETURNING *',args).fetchall()
    if rows:record(cur,request,[{'table':table,'rows':[dict(r) for r in rows]}])
    return cur
def primary_key(cur,table,sqlite=False):
    if sqlite or not db.using_postgres():return [r['name'] for r in cur.execute('PRAGMA table_info('+ident(table)+')').fetchall() if r['pk']]
    return [r['column_name'] for r in cur.execute('''SELECT k.column_name FROM information_schema.table_constraints t
        JOIN information_schema.key_column_usage k ON t.constraint_name=k.constraint_name AND t.table_schema=k.table_schema AND t.table_name=k.table_name
        WHERE t.table_schema=current_schema() AND t.table_name=%s AND t.constraint_type='PRIMARY KEY' ORDER BY k.ordinal_position''',(table,)).fetchall()]
def equal(a,b):
    return json.dumps(a,default=encode,sort_keys=True)==json.dumps(b,default=encode,sort_keys=True)
def merge(cur,chunks,sqlite=False):
    placeholder='?' if sqlite else ph()
    # Parents first; explicit children and original IDs are preserved.
    priorities={'closure_reports':0,'products':0,'closures':0,'invoices_docs':0,'secondary_expenses':0,'archive_folders':0,'inventory_period_count_headers':0,'payments':1,'fixed_expenses':0,'variable_budgets':0,'cash_entries':1,'cash_expenses':1,'cash_company_spending':1,'variable_purchases':2,'archive_files':1,'expense_program_postings':5}
    ordered=sorted(enumerate(chunks),key=lambda c:(priorities.get(c[1]['table'],3),-c[0]))
    for _,chunk in ordered:
        table=chunk['table'];keys=primary_key(cur,table,sqlite)
        if not keys:raise HTTPException(409,'Questi dati non hanno una chiave univoca: chiedi una verifica prima del ripristino.')
        for row in sorted(chunk['rows'],key=lambda r:(r.get('id',0) or 0)):
            where=' AND '.join(ident(k)+'='+placeholder for k in keys)
            existing=cur.execute('SELECT * FROM '+ident(table)+' WHERE '+where,tuple(row[k] for k in keys)).fetchone()
            if existing:
                if equal(dict(existing),row):continue
                raise HTTPException(409,'Esiste già una registrazione diversa con lo stesso riferimento. Nessun dato è stato sovrascritto.')
            cols=list(row)
            cur.execute('INSERT INTO '+ident(table)+' ('+','.join(map(ident,cols))+') VALUES ('+','.join([placeholder]*len(cols))+')',tuple(row[k] for k in cols))

def install(app,api):
    @app.on_event('startup')
    def init():
        with db.connect() as conn:schema(conn.cursor())
    def admin(request):
        user=api['require_login'](request)
        if not user or user.get('role')!='admin':raise HTTPException(403,'Cestino riservato agli admin.')
        return user
    def csrf(request):return request.session.setdefault('recycle_csrf',secrets.token_urlsafe(32))
    @app.get('/admin/cestino')
    def index(request:Request,page:int=1,history:bool=False,restored:bool=False):
        user=admin(request);page=max(1,page)
        with db.connect() as conn:
            rows=conn.cursor().execute(f'''SELECT token,label,store,deleted_by,deleted_at,source,restored_by,restored_at
                FROM recycle_bin WHERE restored_at{("<>" if history else "=")}'' ORDER BY deleted_at DESC LIMIT 50 OFFSET {ph()}''',((page-1)*50,)).fetchall()
        return api['render']('recycle_bin.html',request=request,user=user,rows=rows,stores=api['STORES'],csrf=csrf(request),page=page,history=history,restored=restored)
    @app.post('/admin/cestino/{token}/ripristina')
    async def restore(request:Request,token:str):
        user=admin(request);form=await request.form()
        if not secrets.compare_digest(str(form.get('csrf','')),csrf(request)):raise HTTPException(403,'Ricarica il cestino.')
        try:
            with db.connect() as conn:
                cur=conn.cursor()
                if db.using_postgres():
                    for key in ['expense-program','closure-reports-write','recycle-bin-restore']:cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',(key,))
                else:cur.execute('BEGIN IMMEDIATE')
                row=cur.execute(f'SELECT * FROM recycle_bin WHERE token={ph()}'+(' FOR UPDATE' if db.using_postgres() else ''),(token,)).fetchone()
                if not row:raise HTTPException(404,'Elemento non trovato nel cestino.')
                if row['restored_at']:return RedirectResponse('/admin/cestino?restored=true',303)
                data=unpack(row['payload'])
                merge(cur,data['chunks'])
                apply_updates(cur,data.get('updates',[]))
                if data.get('legacy'):restore_program(cur,data['legacy'],user)
                reports=[r for c in data['chunks'] if c['table']=='closure_reports' for r in c['rows']]
                for report in reports:
                    cur.execute(f'DELETE FROM closure_report_deleted_tokens WHERE submission_token={ph()}',(report['submission_token'],))
                    api['_recycle_rebuild_closure'](cur,report['store'],str(report['closure_date']))
                cur.execute(f'UPDATE recycle_bin SET restored_at={ph()},restored_by={ph()} WHERE token={ph()}',(now(),user['username'],token))
                api['_log'](cur,store=row['store'],username=user['username'],action='RIPRISTINO',category='CESTINO',name=row['label'],delta=0)
        except HTTPException as exc:
            if exc.status_code!=409:raise
            response=api['render']('recycle_conflict.html',request=request,user=user,message=exc.detail)
            response.status_code=409
            return response
        except (sqlite3.IntegrityError,ValueError):
            response=api['render']('recycle_conflict.html',request=request,user=user,message='Esiste una registrazione con gli stessi riferimenti. Nessun dato è stato sovrascritto e l’elemento resta nel cestino.')
            response.status_code=409
            return response
        except Exception as exc:
            if db.psycopg and isinstance(exc,db.psycopg.IntegrityError):
                response=api['render']('recycle_conflict.html',request=request,user=user,message='Esiste una registrazione con gli stessi riferimenti. Nessun dato è stato sovrascritto e l’elemento resta nel cestino.')
                response.status_code=409
                return response
            raise
        return RedirectResponse('/admin/cestino?restored=true',303)


def program_rows(conn):
    tables=[r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    return {table:[dict(r) for r in conn.execute('SELECT * FROM '+ident(table)).fetchall()] for table in tables}

def program_diff(conn,before,after):
    chunks=[];updates=[]
    for table,rows in before.items():
        keys=primary_key(conn,table,sqlite=True)
        if not keys:continue
        latest={tuple(r[k] for k in keys):r for r in after.get(table,[])}
        removed=[]
        for row in rows:
            current=latest.get(tuple(row[k] for k in keys))
            if current is None:removed.append(row)
            elif not equal(current,row):updates.append(dict(table=table,keys=keys,before=row,after=current))
        if removed:chunks.append(dict(table=table,rows=removed))
    return dict(chunks=chunks,updates=updates)

def restore_program(cur,data,user):
    from . import expense_program as program,expense_schedule
    state=cur.execute('SELECT * FROM expense_program_state WHERE id=1'+(' FOR UPDATE' if db.using_postgres() else '')).fetchone()
    if not state:raise HTTPException(409,'Programma spese non disponibile.')
    with program.local_copy(state['data']) as file:
        with program.legacy_connect() as conn:
            for change in data['updates']:
                table=change['table'];keys=change['keys'];where=' AND '.join(ident(k)+'=?' for k in keys)
                current=conn.execute('SELECT * FROM '+ident(table)+' WHERE '+where,tuple(change['after'][k] for k in keys)).fetchone()
                if current is None or not equal(dict(current),change['after']):raise HTTPException(409,'La spesa è stata modificata dopo l’eliminazione: nessun dato è stato sovrascritto.')
                values=change['before'];cols=[k for k in values if k not in keys]
                conn.execute('UPDATE '+ident(table)+' SET '+','.join(ident(k)+'=?' for k in cols)+' WHERE '+where,tuple(values[k] for k in cols)+tuple(values[k] for k in keys))
            merge(conn,data['chunks'],sqlite=True)
            next_date=expense_schedule.next_date(conn)
        updated=file.read_bytes()
    cur.execute(f'INSERT INTO expense_program_history(revision,data,username,operation,saved_at) VALUES({",".join([ph()]*5)})',(state['revision'],state['data'],user['username'],'RIPRISTINO CESTINO',now()))
    cur.execute(f'UPDATE expense_program_state SET data={ph()},revision=revision+1,updated_at={ph()} WHERE id=1',(updated,now()))
    cur.execute(f'INSERT INTO expense_schedule_clock(id,next_date) VALUES(1,{ph()}) ON CONFLICT(id) DO UPDATE SET next_date=excluded.next_date',(next_date,))


def apply_updates(cur,changes):
    for change in changes:
        table=change['table'];keys=primary_key(cur,table);before=change['before'];after=change['after']
        where=' AND '.join(ident(k)+'='+ph() for k in keys)
        current=cur.execute('SELECT * FROM '+ident(table)+' WHERE '+where,tuple(after[k] for k in keys)).fetchone()
        if current is None or not equal(dict(current),after):raise HTTPException(409,'Un report collegato è stato modificato: serve verificare i dati prima del ripristino.')
        cols=[k for k in before if k not in keys]
        cur.execute('UPDATE '+ident(table)+' SET '+','.join(ident(k)+'='+ph() for k in cols)+' WHERE '+where,tuple(before[k] for k in cols)+tuple(before[k] for k in keys))
