"""Explicit automatic bookkeeping for authorised bank debits, never bank execution."""
import asyncio
import logging
from datetime import date
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)


def ensure_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS scheduled_payments (
        payment_id INTEGER PRIMARY KEY REFERENCES payments(id) ON DELETE CASCADE,
        scheduled_date TEXT NOT NULL, expected_cents INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'scheduled', programmed_by TEXT NOT NULL,
        recorded_at TEXT)''')


def schedules(db):
    ensure_schema(db)
    return {r['payment_id']:dict(r) for r in db.execute('SELECT * FROM scheduled_payments')}


def dispatch(path, payload, user, today, timestamp, db):
    ensure_schema(db)
    if path == '/api/payment-schedules/run':
        completed=[]
        for r in db.execute("SELECT * FROM scheduled_payments WHERE state='scheduled' AND scheduled_date<=? ORDER BY scheduled_date,payment_id",(today.isoformat(),)).fetchall():
            payment=db.execute('SELECT * FROM payments WHERE id=?',(r['payment_id'],)).fetchone()
            if not payment or payment['status']!='pending':
                db.execute("UPDATE scheduled_payments SET state='cancelled' WHERE payment_id=?",(r['payment_id'],));continue
            if payment['amount_cents']!=r['expected_cents']:
                db.execute("UPDATE scheduled_payments SET state='blocked' WHERE payment_id=?",(r['payment_id'],));continue
            paid_at=r['scheduled_date']+' 12:00:00'
            note=(payment['notes'] or '')+'\nRegistrazione automatica da pagamento programmato (addebito bancario/RID): '+r['scheduled_date']+'. Non è una verifica bancaria. Programmato da '+r['programmed_by']+'.'
            db.execute("UPDATE payments SET status='paid',paid_at=?,notes=? WHERE id=?",(paid_at,note,payment['id']))
            db.execute("INSERT INTO movements(store_id,movement_type,amount_cents,ref_id,note,created_at) VALUES(?,'payment',?,?,?,?)",(payment['store_id'],-payment['amount_cents'],payment['id'],payment['description'],paid_at))
            db.execute("UPDATE variable_purchases SET status='paid',paid_at=?,amount_cents=? WHERE payment_id=?",(paid_at,payment['amount_cents'],payment['id']))
            db.execute('DELETE FROM expense_selections WHERE selection_key=?',('payment:'+str(payment['id']),))
            db.execute("UPDATE scheduled_payments SET state='recorded',recorded_at=? WHERE payment_id=?",(timestamp,payment['id']))
            completed.append(payment['id'])
        db.commit()
        return JSONResponse({'ok':True,'recorded':completed})
    parts=path.strip('/').split('/')
    if len(parts) not in (3,4) or (len(parts)==4 and parts[3]!='cancel'):
        raise HTTPException(404,'Programmazione non disponibile.')
    try:pid=int(parts[2])
    except ValueError:raise HTTPException(422,'Pagamento non valido.')
    payment=db.execute('SELECT * FROM payments WHERE id=?',(pid,)).fetchone()
    if not payment or payment['status']!='pending':raise HTTPException(409,'La spesa non è più da pagare.')
    if payload.get('__scope_store_id') and int(payload['__scope_store_id'])!=payment['store_id']:raise HTTPException(409,'Il negozio è cambiato: ricarica la pagina.')
    existing=db.execute('SELECT * FROM scheduled_payments WHERE payment_id=?',(pid,)).fetchone()
    current=existing['scheduled_date'] if existing and existing['state']=='scheduled' else ''
    if str(payload.get('expected_schedule_date') or '')!=current:raise HTTPException(409,'La programmazione è cambiata: ricarica la pagina.')
    if len(parts)==4:
        db.execute("UPDATE scheduled_payments SET state='cancelled' WHERE payment_id=?",(pid,))
    else:
        try:day=date.fromisoformat(str(payload.get('scheduled_date') or ''))
        except ValueError:raise HTTPException(422,'Inserisci una data di pagamento programmata valida.')
        if day<today:raise HTTPException(422,'La data programmata deve essere oggi o futura.')
        if str(payload.get('confirmed') or '')!='1':raise HTTPException(422,'Conferma la registrazione automatica alla data prevista.')
        try:expected=int(payload.get('expected_amount_cents',-1))
        except (ValueError,TypeError):raise HTTPException(422,'Importo non valido.')
        if expected!=payment['amount_cents']:raise HTTPException(409,'L’importo della spesa è cambiato.')
        db.execute('''INSERT INTO scheduled_payments(payment_id,scheduled_date,expected_cents,state,programmed_by)
            VALUES(?,?,?,'scheduled',?) ON CONFLICT(payment_id) DO UPDATE SET scheduled_date=excluded.scheduled_date,
            expected_cents=excluded.expected_cents,state='scheduled',programmed_by=excluded.programmed_by,recorded_at=NULL''',
            (pid,day.isoformat(),expected,user['username']))
    db.commit()
    return JSONResponse({'ok':True,'id':pid})


def next_date(db):
    ensure_schema(db)
    return db.execute("SELECT MIN(s.scheduled_date) FROM scheduled_payments s JOIN payments p ON p.id=s.payment_id WHERE s.state='scheduled' AND p.status='pending'").fetchone()[0]


def run_due_if_needed():
    from . import expense_program as program
    with program.connect() as conn:
        row=conn.cursor().execute('SELECT next_date FROM expense_schedule_clock WHERE id=1').fetchone()
    today=program.legacy.date.today()
    if row and row['next_date'] and row['next_date']<=today.isoformat():
        program.execute('POST','/api/payment-schedules/run',{}, {'username':'programma automatico'})


def install_worker(app):
    @app.on_event('startup')
    async def start():
        async def loop():
            while True:
                try:await run_in_threadpool(run_due_if_needed)
                except asyncio.CancelledError:raise
                except Exception:log.exception('Controllo pagamenti programmati non riuscito; nuovo tentativo tra un minuto')
                await asyncio.sleep(60)
        app.state.expense_schedule_task=asyncio.create_task(loop())
    @app.on_event('shutdown')
    async def stop():
        task=getattr(app.state,'expense_schedule_task',None)
        if task:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
