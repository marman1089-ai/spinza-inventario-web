from .recycle_bin import delete as recycle_delete
"""Physical cash by store, expense funding and inter-company advances (integer cents)."""
import json
import re
import secrets
from calendar import monthrange
from collections import defaultdict
from datetime import date,datetime,timedelta
from decimal import Decimal,ROUND_HALF_UP
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from fastapi import Request,HTTPException
from fastapi.responses import RedirectResponse
from .db import connect,using_postgres
from .closure_reports import cents

ORDER=('reburger_maggio','reburger_camaldoli','spinza')
LABELS={'reburger_maggio':'Piazza San Felice','reburger_camaldoli':'Via Camaldoli','spinza':'Spinza'}
COMPANIES={'sc':'S&C SRLS','reburger':'Reburger Slow Fast Food SRL'}
CASH_METHODS={'contanti','cash','contante'}

def company(store):return 'sc' if store=='spinza' else 'reburger'
def p():return '%s' if using_postgres() else '?'
def now():return datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds')
def amount(value):return int((Decimal(str(value or 0))*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))

def ensure_schema(cur):
    ident='SERIAL PRIMARY KEY' if using_postgres() else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_store_receipts (
        store TEXT NOT NULL, day TEXT NOT NULL, amount_cents BIGINT NOT NULL,
        counted_by TEXT NOT NULL, PRIMARY KEY(store,day))''')
    for column,definition in [('collection_time',"TEXT NOT NULL DEFAULT ''"),('retained_fund_cents','BIGINT')]:
        if using_postgres():cur.execute('ALTER TABLE cash_store_receipts ADD COLUMN IF NOT EXISTS '+column+' '+definition)
        elif column not in {r['name'] for r in cur.execute('PRAGMA table_info(cash_store_receipts)').fetchall()}:
            cur.execute('ALTER TABLE cash_store_receipts ADD COLUMN '+column+' '+definition)
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_company_count_adjustments (
        token TEXT PRIMARY KEY,day TEXT NOT NULL,company TEXT NOT NULL,delta_cents BIGINT NOT NULL,
        previous_cents BIGINT NOT NULL,counted_cents BIGINT NOT NULL,notes TEXT NOT NULL,
        recorded_by TEXT NOT NULL,recorded_at TEXT NOT NULL)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_collection_boundaries (
        store TEXT NOT NULL,effective_day TEXT NOT NULL,start_day TEXT NOT NULL,
        notes TEXT NOT NULL,created_by TEXT NOT NULL,created_at TEXT NOT NULL,
        PRIMARY KEY(store,effective_day))''')
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_other_income (
        token TEXT PRIMARY KEY, day TEXT NOT NULL, store TEXT NOT NULL, channel TEXT NOT NULL,
        amount_cents BIGINT NOT NULL CHECK(amount_cents>0), recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL)''')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_cash_other_income_day ON cash_other_income(day,store)')
    if using_postgres():
        cur.execute("ALTER TABLE cash_other_income ADD COLUMN IF NOT EXISTS company TEXT NOT NULL DEFAULT ''")
    elif 'company' not in {r['name'] for r in cur.execute('PRAGMA table_info(cash_other_income)').fetchall()}:
        cur.execute("ALTER TABLE cash_other_income ADD COLUMN company TEXT NOT NULL DEFAULT ''")
    # Preserve the amount and company when detaching older entries from shops.
    cur.execute("UPDATE cash_other_income SET company=CASE WHEN store='spinza' THEN 'sc' ELSE 'reburger' END, store='' WHERE company=''")

    cur.execute('''CREATE TABLE IF NOT EXISTS cash_company_spending (
        token TEXT PRIMARY KEY, day TEXT NOT NULL, description TEXT NOT NULL,
        reburger_cents BIGINT NOT NULL, sc_cents BIGINT NOT NULL, recorded_by TEXT NOT NULL)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_company_loans (
        token TEXT PRIMARY KEY, day TEXT NOT NULL, lender TEXT NOT NULL,
        borrower TEXT NOT NULL, amount_cents BIGINT NOT NULL,
        notes TEXT NOT NULL, recorded_by TEXT NOT NULL)''')
    if using_postgres():
        cur.execute("ALTER TABLE cash_company_loans ADD COLUMN IF NOT EXISTS funding TEXT NOT NULL DEFAULT 'cash'")
    elif 'funding' not in {r['name'] for r in cur.execute('PRAGMA table_info(cash_company_loans)').fetchall()}:
        cur.execute("ALTER TABLE cash_company_loans ADD COLUMN funding TEXT NOT NULL DEFAULT 'cash'")
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_treasury_openings (
        store TEXT PRIMARY KEY,start_date TEXT NOT NULL,amount_cents BIGINT NOT NULL,
        created_by TEXT NOT NULL,created_at TEXT NOT NULL)''')
    cur.execute(f'''CREATE TABLE IF NOT EXISTS cash_treasury_reconciliations (
        id {ident}, store TEXT NOT NULL, day TEXT NOT NULL, expected_cents BIGINT NOT NULL,
        counted_cents BIGINT NOT NULL, cash_cents BIGINT NOT NULL, previous_cents BIGINT,
        notes TEXT NOT NULL, counted_by TEXT NOT NULL, counted_at TEXT NOT NULL, token TEXT NOT NULL UNIQUE)''')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_treasury_reconciliation ON cash_treasury_reconciliations(store,day,id)')
    cur.execute(f'''CREATE TABLE IF NOT EXISTS cash_treasury_payments (
        id {ident},payment_date TEXT NOT NULL,name TEXT NOT NULL,company TEXT NOT NULL,
        beneficiary_store TEXT NOT NULL,total_cents BIGINT NOT NULL,expense_id INTEGER,
        token TEXT NOT NULL UNIQUE,created_by TEXT NOT NULL,created_at TEXT NOT NULL,
        cancelled_at TEXT NOT NULL DEFAULT '',cancel_reason TEXT NOT NULL DEFAULT '',
        expense_created INTEGER NOT NULL DEFAULT 1,original_method TEXT NOT NULL DEFAULT '',original_notes TEXT NOT NULL DEFAULT '',
        active_expense_id INTEGER REFERENCES cash_expenses(id) ON DELETE RESTRICT)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS cash_treasury_sources (
        payment_id INTEGER NOT NULL,store TEXT NOT NULL,amount_cents BIGINT NOT NULL,
        PRIMARY KEY(payment_id,store))''')
    cur.execute(f'''CREATE TABLE IF NOT EXISTS cash_treasury_adjustments (
        id {ident},day TEXT NOT NULL,store TEXT NOT NULL,delta_cents BIGINT NOT NULL,
        notes TEXT NOT NULL,token TEXT NOT NULL UNIQUE,created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,cancelled_at TEXT NOT NULL DEFAULT '',cancel_reason TEXT NOT NULL DEFAULT '')''')
    cur.execute(f'''CREATE TABLE IF NOT EXISTS cash_treasury_repayments (
        id {ident},day TEXT NOT NULL,source_store TEXT NOT NULL,target_store TEXT NOT NULL,
        amount_cents BIGINT NOT NULL,token TEXT NOT NULL UNIQUE,created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,cancelled_at TEXT NOT NULL DEFAULT '',cancel_reason TEXT NOT NULL DEFAULT '')''')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_treasury_payment_date ON cash_treasury_payments(payment_date)')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_treasury_active_expense ON cash_treasury_payments(active_expense_id)')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_treasury_cash_entries_period ON cash_entries(store,flow_date)')
    cur.execute('CREATE INDEX IF NOT EXISTS ix_treasury_cash_expenses_period ON cash_expenses(store,flow_date)')

def events(cur):
    openings={r['store']:dict(r) for r in cur.execute('SELECT * FROM cash_treasury_openings').fetchall()}
    stream=[]
    def add(store,day,delta,kind,name,actor='',ident=None,stamp=''):
        day=str(day)[:10]
        if store not in openings or day<openings[store]['start_date']:return
        stream.append(dict(store=store,day=day,delta=delta,kind=kind,name=name,actor=actor,id=ident,stamp=str(stamp or '')))
    for store,row in openings.items():add(store,row['start_date'],row['amount_cents'],'opening','Saldo iniziale contato',row['created_by'],stamp=row['created_at'])
    for row in cur.execute('SELECT e.id,e.store,e.flow_date,e.payment_method,e.amount,e.notes,e.created_by,e.ts FROM cash_entries e JOIN cash_treasury_openings b ON b.store=e.store AND CAST(e.flow_date AS TEXT)>=b.start_date').fetchall():
        if str(row['payment_method'] or '').strip().casefold() in CASH_METHODS:
            add(row['store'],row['flow_date'],amount(row['amount']),'report_income' if str(row['notes'] or '').startswith('Report chiusura #') else 'income',row['notes'] or 'Incasso contanti',row['created_by'],row['id'],row['ts'])
    linked={r['expense_id'] for r in cur.execute("SELECT expense_id FROM cash_treasury_payments WHERE cancelled_at='' AND expense_id IS NOT NULL").fetchall()}
    unknown=[]
    for row in cur.execute('SELECT e.id,e.store,e.flow_date,e.payment_method,e.category,e.amount,e.notes,e.created_by,e.ts FROM cash_expenses e JOIN cash_treasury_openings b ON b.store=e.store AND CAST(e.flow_date AS TEXT)>=b.start_date').fetchall():
        if row['id'] in linked:continue
        method=str(row['payment_method'] or '').strip().casefold()
        closure=(row['category']=='Spese chiusura' and str(row['notes'] or '').startswith('Report chiusura #'))
        if method in CASH_METHODS or closure:
            add(row['store'],row['flow_date'],-amount(row['amount']),'report_expense' if closure else 'expense',row['notes'] or row['category'],row['created_by'],row['id'],row['ts'])
        elif not method:
            unknown.append(dict(row))
    payments=[dict(r) for r in cur.execute('SELECT * FROM cash_treasury_payments ORDER BY payment_date DESC,id DESC').fetchall()]
    sources=defaultdict(list)
    for raw in cur.execute('SELECT * FROM cash_treasury_sources').fetchall():sources[raw['payment_id']].append(dict(raw))
    for row in payments:
        row['sources']=sources[row['id']]
        if row['cancelled_at']:continue
        for source in row['sources']:
            add(source['store'],row['payment_date'],-source['amount_cents'],'payment',row['name']+' â†’ '+COMPANIES[row['company']],row['created_by'],row['id'],row['created_at'])
    repayments=[dict(r) for r in cur.execute('SELECT * FROM cash_treasury_repayments ORDER BY day DESC,id DESC').fetchall()]
    for row in repayments:
        if row['cancelled_at']:continue
        add(row['source_store'],row['day'],-row['amount_cents'],'repayment','Rimborso prestito â†’ '+LABELS[row['target_store']],row['created_by'],row['id'],row['created_at'])
        add(row['target_store'],row['day'],row['amount_cents'],'repayment','Rimborso ricevuto da '+LABELS[row['source_store']],row['created_by'],row['id'],row['created_at'])
    for row in cur.execute("SELECT * FROM cash_treasury_adjustments WHERE cancelled_at=''").fetchall():
        add(row['store'],row['day'],row['delta_cents'],'adjustment',row['notes'],row['created_by'],row['id'],row['created_at'])
    stream.sort(key=lambda r:(r['day'],0 if r['kind']=='opening' else 1,r['stamp'],r['kind'],r['id'] or 0))
    return openings,stream,payments,repayments,unknown

def reconciliation_rows(cur, day):
    return [dict(row) for row in cur.execute(
        f'SELECT * FROM cash_treasury_reconciliations WHERE day<={p()} ORDER BY day DESC,id DESC',(day,)
    ).fetchall()]


def reconciliation_balance(opening, stream, rows, store, day):
    if not opening or opening['start_date']>day:
        return None, 0
    previous=next((row for row in rows if row['store']==store and row['day']<day),None)
    base=previous['counted_cents'] if previous else opening['amount_cents']
    relevant=[row for row in stream if row['store']==store and row['day']<=day
              and row['day']>=opening['start_date'] and (not previous or row['day']>previous['day'])]
    cash=sum(row['delta'] for row in relevant if row['kind'] in ('report_income','report_expense'))
    admin_delta=sum(row['delta'] for row in relevant if row['kind'] in ('payment','repayment','adjustment'))
    return base+cash+admin_delta,cash


def confirmed_cash(cur, day, scope):
    rows=reconciliation_rows(cur,day)
    stores=ORDER if scope=='ALL' else (scope,)
    latest=[next((row for row in rows if row['store']==store),None) for store in stores]
    return [dict(label=LABELS[store],row=row) for store,row in zip(stores,latest)]


def balances(openings,stream,asof):
    totals={store:0 for store in openings}
    for row in stream:
        if row['day']<=asof:totals[row['store']]+=row['delta']
    return {store:totals[store] if openings[store]['start_date']<=asof else None for store in openings}

def validate_cash(cur,today):
    openings,stream,_,_,_=events(cur)
    grouped=defaultdict(int)
    for row in stream:
        if row['day']<=today:grouped[(row['store'],row['day'])]+=row['delta']
    totals=defaultdict(int)
    for (store,day),delta in sorted(grouped.items(),key=lambda item:(item[0][1],item[0][0])):
        totals[store]+=delta
        if totals[store]<0:raise HTTPException(422,f'Contanti insufficienti a {LABELS[store]} al {day}: mancherebbero {-totals[store]/100:.2f} â‚¬. Controlla saldo iniziale e movimenti.')

def loan_stream(payments,repayments):
    result=[]
    for payment in payments:
        if payment['cancelled_at']:continue
        for source in payment['sources']:
            lender=company(source['store']);borrower=payment['company']
            if lender!=borrower:
                result.append(dict(day=payment['payment_date'],lender=lender,borrower=borrower,delta=source['amount_cents'],name=payment['name'],source=source['store'],id=payment['id'],kind='advance'))
    for row in repayments:
        if row['cancelled_at']:continue
        result.append(dict(day=row['day'],lender=company(row['target_store']),borrower=company(row['source_store']),delta=-row['amount_cents'],name='Rimborso prestito',source=row['source_store'],id=row['id'],kind='repayment'))
    return sorted(result,key=lambda r:(r['day'],r['kind'],r['id']))

def validate_loans(cur,today):
    _,_,payments,repayments,_=events(cur);running=defaultdict(int)
    days=defaultdict(int)
    for row in loan_stream(payments,repayments):
        if row['day']<=today:days[(row['day'],row['lender'],row['borrower'])]+=row['delta']
    for (day,lender,borrower),delta in sorted(days.items()):
        running[(lender,borrower)]+=delta
        if running[(lender,borrower)]<0:raise HTTPException(422,'Il rimborso supera il prestito disponibile alla data scelta, oppure un pagamento giÃ  rimborsato non puÃ² essere annullato.')

def expense_is_linked(cur,expense_id):
    return cur.execute(f"SELECT id FROM cash_treasury_payments WHERE expense_id={p()} AND cancelled_at=''",(expense_id,)).fetchone()


def company_cash_balances(receipts, expenses, loans, include_days=False, other_income=(), adjustments=()):
    income_by_store=defaultdict(int);income=defaultdict(int);spent=defaultdict(int)
    other_totals=defaultdict(int);adjustment_totals=defaultdict(int)
    cash=defaultdict(int);outstanding=defaultdict(int);movements=[];timeline=[]
    partner={'sc':'reburger','reburger':'sc'}
    days=defaultdict(lambda: {'receipts':defaultdict(int),'sources':defaultdict(list),'expenses':[],'loans':[],'other_income':[],'adjustments':[]})
    causes=defaultdict(list)

    def snapshot():
        return {key:dict(cash=cash[key],debt=outstanding[key],credit=outstanding[partner[key]],
                         net=cash[key]-outstanding[key]+outstanding[partner[key]]) for key in COMPANIES}

    def event(day,kind,value,notes,before,affected):
        item=dict(day=day,kind=kind,amount_cents=value,notes=notes,before=before,after=snapshot(),affected=affected)
        if include_days:timeline[-1]['events'].append(item)
        return item

    def transfer(day,source,target,value,kind,notes,before,origins=None):
        cash[source]-=value;cash[target]+=value
        item=event(day,kind,value,notes,before,[source,target])
        item.update(lender=source,borrower=target,origins=list(origins or []))
        movements.append(item)

    for row in receipts:
        income_by_store[row['store']]+=row['amount_cents']
        key=company(row['store']);daily=days[row['day']]
        daily['receipts'][key]+=row['amount_cents'];daily['sources'][key].append(LABELS.get(row['store'],row['store']))
    for row in other_income:days[row['day']]['other_income'].append(row)
    for row in expenses:days[row['day']]['expenses'].append(row)
    for row in loans:days[row['day']]['loans'].append(row)
    for row in adjustments:days[row['day']]['adjustments'].append(row)
    for day,daily in sorted(days.items()):
        if include_days:timeline.append(dict(day=day,before=snapshot(),events=[]))
        for key,value in daily['receipts'].items():
            before=snapshot();income[key]+=value;cash[key]+=value
            event(day,'Incassi contati',value,', '.join(daily['sources'][key]),before,[key])
            # Receipts repay existing debt before any spending on this day.
            repayment=min(max(cash[key],0),outstanding[key])
            if repayment:
                before=snapshot();outstanding[key]-=repayment
                transfer(day,key,partner[key],repayment,'Rimborso automatico','Incasso destinato subito al rimborso del debito verso '+COMPANIES[partner[key]],before)
        for extra in daily['other_income']:
            key=dict(extra).get('company') or company(extra['store']);value=extra['amount_cents']
            before=snapshot();other_totals[key]+=value;cash[key]+=value
            event(day,'Altra entrata contanti',value,extra['channel']+' · '+COMPANIES[key],before,[key])
            repayment=min(max(cash[key],0),outstanding[key])
            if repayment:
                before=snapshot();outstanding[key]-=repayment
                transfer(day,key,partner[key],repayment,'Rimborso automatico','Altra entrata contanti destinata al rimborso: '+extra['channel'],before)
        for loan in daily['loans']:
            lender,borrower,value=loan['lender'],loan['borrower'],loan['amount_cents']
            before=snapshot();outstanding[borrower]+=value
            if dict(loan).get('funding','cash')=='external':
                item=event(day,'Prestito con altri fondi',value,loan['notes'],before,[lender,borrower])
                item.update(lender=lender,borrower=borrower)
                movements.append(item)
            else:transfer(day,lender,borrower,value,'Prestito registrato',loan['notes'],before)
        for key in COMPANIES:
            if cash[key]>=0:causes[key].clear()
        for expense in daily['expenses']:
            for key in COMPANIES:
                value=expense[key+'_cents']
                if not value:continue
                before=snapshot();cash[key]-=value;spent[key]+=value
                description=dict(expense).get('description') or 'Spesa cash senza descrizione'
                event(day,'Pagamento spesa',value,description,before,[key])
                if cash[key]<0:causes[key].append(dict(day=day,description=description,amount_cents=value,before_cash=before[key]['cash']))
        for key in COMPANIES:
            lender=partner[key];advance=min(max(-cash[key],0),max(cash[lender],0))
            if advance:
                before=snapshot();outstanding[key]+=advance
                notes='Copertura spese: '+'; '.join(dict.fromkeys(x['description']+' ('+x['day']+')' for x in causes[key])) if causes[key] else 'Copertura dello scoperto accumulato'
                transfer(day,lender,key,advance,'Prestito automatico',notes,before,origins=causes[key])
        offset=min(outstanding['sc'],outstanding['reburger'])
        if offset:
            before=snapshot();outstanding['sc']-=offset;outstanding['reburger']-=offset
            item=event(day,'Compensazione prestiti',offset,'Riduzione reciproca dei debiti; nessuno spostamento di contanti',before,['sc','reburger'])
            item.update(lender='sc',borrower='reburger')
            movements.append(item)
        for key in COMPANIES:
            repayment=min(max(cash[key],0),outstanding[key])
            if repayment:
                before=snapshot();outstanding[key]-=repayment
                transfer(day,key,partner[key],repayment,'Rimborso automatico','Disponibilità residua dopo le spese destinata al debito verso '+COMPANIES[partner[key]],before)
            if cash[key]>=0:causes[key].clear()
        for adjustment in daily['adjustments']:
            key=adjustment['company'];value=adjustment['delta_cents'];before=snapshot()
            cash[key]+=value;adjustment_totals[key]+=value
            event(day,'Rettifica conteggio',value,adjustment['notes'],before,[key])
        if include_days:timeline[-1]['after']=snapshot()
    rows=[dict(label=label,income=income[key],other_income=other_totals[key],adjustments=adjustment_totals[key],spent=spent[key],expected=income[key]+other_totals[key]-spent[key]+adjustment_totals[key],
               balance=cash[key],debt=outstanding[key],credit=outstanding[partner[key]],
               net_position=cash[key]-outstanding[key]+outstanding[partner[key]],uncovered=max(-cash[key],0)) for key,label in COMPANIES.items()]
    totals={key:sum(row[key] for row in rows) for key in rows[0] if key!='label'}
    rows.append(dict(label='Totale generale',**totals))
    result=(rows,income_by_store,list(reversed(movements)))
    return (*result,list(reversed(timeline))) if include_days else result

def active_debt_starts(timeline):
    """Start of each still-open debt/shortfall cycle, including intra-day settlements."""
    starts={key:None for key in COMPANIES}
    for day in reversed(timeline):
        for index,event in enumerate(day['events']):
            for key in COMPANIES:
                state=event['after'][key]
                negative=state['debt']>0 or state['cash']<0
                if negative and starts[key] is None:starts[key]=dict(day=day['day'],event_index=index)
                elif not negative:starts[key]=None
    return starts


def debt_explanation(timeline, debtor):
    """Group the current loan cycle without inventing normal receipts or payments."""
    if not debtor:return None
    events=[event for day in timeline for event in day['events']]
    if not events:return None
    received=[event for event in events if event['kind'] in ('Prestito automatico','Prestito registrato','Prestito con altri fondi') and event.get('borrower')==debtor]
    repayments=sum(event['before'][debtor]['debt']-event['after'][debtor]['debt'] for event in events if event['kind']=='Rimborso automatico')
    offsets=sum(event['before'][debtor]['debt']-event['after'][debtor]['debt'] for event in events if event['kind']=='Compensazione prestiti')
    opening_debt=events[0]['before'][debtor]['debt']
    remaining=events[-1]['after'][debtor]['debt']
    first=received[0] if received else None
    origin=None
    if first and first['kind']=='Prestito automatico' and len(first.get('origins',[]))==1:
        cause=first['origins'][0];own=max(cause['before_cash'],0)
        if cause['amount_cents']-own==first['amount_cents'] and first['before'][debtor]['cash']==-first['amount_cents']:
            origin=dict(cause,own=own,borrowed=first['amount_cents'])
    return dict(debtor=debtor,creditor='reburger' if debtor=='sc' else 'sc',received=received,
                total_received=sum(event['amount_cents'] for event in received),repayments=repayments,
                offsets=offsets,opening_debt=opening_debt,remaining=remaining,first=first,origin=origin)


def install(app, api):
    root = '/contanti-nei-negozi'

    def admin(request):
        user = api['require_login'](request)
        if not user or not api['is_admin'](request):
            raise HTTPException(403, 'Sezione riservata agli admin.')
        return user

    def csrf(request):
        return request.session.setdefault('treasury_csrf', secrets.token_urlsafe(32))

    async def read_form(request):
        user = admin(request)
        form = await request.form()
        if not secrets.compare_digest(str(form.get('csrf', '')), csrf(request)):
            raise HTTPException(403, 'Sessione scaduta: ricarica la pagina.')
        return user, form

    def selected_day(value):
        try:
            day = date.fromisoformat(value) if value else api['_rome_today']()
        except (TypeError, ValueError):
            raise HTTPException(422, 'Data non valida.')
        if day == date.min or day > api['_rome_today']():
            raise HTTPException(422, 'Seleziona una data valida fino a oggi.')
        return day

    def show(request, user, view, **context):
        from .store_selection import selected
        chosen=selected(request)
        order=tuple(key for key in ORDER if not chosen or key in chosen)
        if chosen and 'history' in context and isinstance(context['history'],list):
            context['history']=[row for row in context['history'] if row.get('store') in chosen]
        return api['render']('cash_daily_counts.html', request=request, user=user, view=view,
                             root=root, csrf=csrf(request), labels=LABELS, stores_order=order,
                             companies=COMPANIES, today=api['_rome_today']().isoformat(), **context)

    @app.on_event('startup')
    def startup():
        with connect() as conn:
            ensure_schema(conn.cursor())

    @app.get(root)
    def index(request: Request):
        return show(request, admin(request), 'home')

    def validate_time(value,chosen):
        if value and not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',value):raise HTTPException(422,'Orario del ritiro non valido.')
        if value and chosen==api['_rome_today']() and value>datetime.now(ZoneInfo('Europe/Rome')).strftime('%H:%M'):
            raise HTTPException(422,'Il ritiro non può essere registrato nel futuro.')

    @app.get(root+'/incassi')
    def receipts(request: Request, day: str = '', at: str = ''):
        user = admin(request)
        chosen = selected_day(day)
        first = chosen.replace(day=1)
        last = chosen.replace(day=monthrange(chosen.year, chosen.month)[1])
        previous = (chosen - timedelta(days=1)).isoformat()
        from .cash_collection import collection_windows,read_collection_reports
        with connect() as conn:
            cur=conn.cursor()
            # Preceding counts and uncollected reports may be in a previous month.
            records=cur.execute(f'SELECT * FROM cash_store_receipts WHERE day<={p()} ORDER BY day DESC,store',(last.isoformat(),)).fetchall()
            reports=read_collection_reports(cur,f'r.closure_date<={p()}',(last.isoformat(),))
            boundaries=cur.execute('SELECT * FROM cash_collection_boundaries').fetchall()
            extras=cur.execute(f'SELECT * FROM cash_other_income WHERE day>={p()} AND day<={p()} ORDER BY day DESC,recorded_at DESC,token',(first.isoformat(),last.isoformat())).fetchall()
        windows=collection_windows(reports,records,boundaries)
        history=sorted((row for row in windows.values() if first.isoformat()<=row['day']<=last.isoformat()),key=lambda row:(row['day'],row['store']),reverse=True)
        current={row['store']:row for row in history if row['day']==chosen.isoformat()}
        if not at:
            saved_times={row.get('collection_time') or '' for row in current.values()}-{''}
            if len(saved_times)==1:at=next(iter(saved_times))
        validate_time(at,chosen)
        earlier=[row for row in records if str(row['day'])[:10]<chosen.isoformat()]
        previews=collection_windows(reports,earlier+[dict(store=store,day=chosen.isoformat(),amount_cents=None,counted_by='',collection_time=at,retained_fund_cents=current.get(store,{}).get('retained_fund_cents') if current.get(store,{}).get('retained_fund_cents') is not None else 10600) for store in ORDER],boundaries)
        periods={store:previews[(store,chosen.isoformat())] for store in ORDER}
        return show(request,user,'receipts',day=chosen.isoformat(),collection_time=at,previous=previous,current=current,
                    declared={store:periods[store]['declared'] for store in ORDER},periods=periods,history=history,other_income=extras,other_submission=secrets.token_urlsafe(32))

    @app.post(root+'/incassi/periodo')
    async def save_collection_period(request: Request):
        user,form=await read_form(request)
        store=str(form.get('store',''))
        day=selected_day(form.get('day')).isoformat()
        start=selected_day(form.get('start_day')).isoformat()
        notes=' '.join(str(form.get('notes','')).split())
        if store not in ORDER or start>=day or not notes or len(notes)>500:
            raise HTTPException(422,'Indica negozio, primo giorno ancora da ritirare precedente al conteggio e motivo.')
        from .store_selection import selected
        allowed=selected(request)
        if allowed and store not in allowed:raise HTTPException(403,'Negozio non selezionato.')
        with connect() as conn:
            cur=conn.cursor()
            if cur.execute(f'SELECT 1 FROM cash_store_receipts WHERE store={p()} AND day>={p()}',(store,day)).fetchone():
                raise HTTPException(409,'Esiste già un conteggio da questa data: correggi prima il conteggio registrato.')
            cur.execute(f'''INSERT INTO cash_collection_boundaries(store,effective_day,start_day,notes,created_by,created_at)
                VALUES({','.join([p()]*6)}) ON CONFLICT(store,effective_day) DO UPDATE SET
                start_day=excluded.start_day,notes=excluded.notes,created_by=excluded.created_by,created_at=excluded.created_at''',
                (store,day,start,notes,user['username'],now()))
        return RedirectResponse(root+'/incassi?'+urlencode(dict(day=day)),303)

    @app.post(root+'/incassi')
    async def save_receipts(request: Request):
        user, form = await read_form(request)
        chosen=selected_day(form.get('day'));day=chosen.isoformat()
        at=str(form.get('at') or '').strip();validate_time(at,chosen)
        amounts = [(store,cents(form[store])) for store in ORDER if str(form.get(store,'')).strip()]
        if not amounts:
            raise HTTPException(422, 'Inserisci almeno un importo.')
        with connect() as conn:
            cur = conn.cursor()
            for store, value in amounts:
                retained=cents(form.get('fund_'+store,'106')) if at else None
                cur.execute(f"""
                    INSERT INTO cash_store_receipts(store,day,amount_cents,counted_by,collection_time,retained_fund_cents)
                    VALUES({p()},{p()},{p()},{p()},{p()},{p()}) ON CONFLICT(store,day) DO UPDATE
                    SET amount_cents=excluded.amount_cents,counted_by=excluded.counted_by,
                        collection_time=excluded.collection_time,retained_fund_cents=excluded.retained_fund_cents
                """, (store,day,value,user['username'],at,retained))
        return RedirectResponse(root+'/incassi?'+urlencode(dict(day=day,at=at)),303)

    @app.post(root+'/altre-entrate')
    async def save_other_income(request: Request):
        user,form=await read_form(request)
        day=selected_day(form.get('day')).isoformat()
        owner=str(form.get('company',''));channel=' '.join(str(form.get('channel','')).split())
        token=str(form.get('submission',''));value=cents(form.get('amount',''))
        if owner not in COMPANIES or not channel or len(channel)>100 or not value or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):
            raise HTTPException(422,'Indica azienda, nome del canale e un importo positivo.')
        with connect() as conn:
            cur=conn.cursor()
            cur.execute(f'''INSERT INTO cash_other_income(token,day,store,channel,amount_cents,recorded_by,recorded_at,company)
                VALUES({','.join([p()]*8)}) ON CONFLICT(token) DO NOTHING''',(token,day,'',channel,value,user['username'],now(),owner))
        return RedirectResponse(root+'/incassi?'+urlencode(dict(day=day))+'#altre-entrate',303)

    @app.post(root+'/altre-entrate/elimina')
    async def delete_other_income(request: Request):
        _,form=await read_form(request)
        day=selected_day(form.get('day')).isoformat();token=str(form.get('token',''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):raise HTTPException(422,'Entrata non valida.')
        with connect() as conn:
            cur=conn.cursor()
            recycle_delete(cur, request, f'DELETE FROM cash_other_income WHERE token={p()} AND day={p()}', (token,day))
            validate_cash(cur,api['_rome_today']().isoformat())
        return RedirectResponse(root+'/incassi?'+urlencode(dict(day=day))+'#altre-entrate',303)

    @app.post(root+'/incassi/elimina')
    async def delete_receipt(request: Request):
        _, form = await read_form(request)
        store = form.get('store')
        if store not in ORDER or not form.get('day'):
            raise HTTPException(422, 'Indica il negozio e la data del conteggio.')
        day = selected_day(form['day']).isoformat()
        with connect() as conn:
            recycle_delete(conn.cursor(), request, f"DELETE FROM cash_store_receipts WHERE store={p()} AND day={p()}", (store, day))
        return RedirectResponse(root+'/incassi?'+urlencode(dict(day=day)),303)

    @app.get(root+'/spese')
    def spending(request: Request, day: str = ''):
        user = admin(request)
        chosen = selected_day(day)
        last = chosen.replace(day=monthrange(chosen.year,chosen.month)[1])
        with connect() as conn:
            rows = conn.cursor().execute(f"""
                SELECT * FROM cash_company_spending WHERE day BETWEEN {p()} AND {p()}
                ORDER BY day DESC,description,token
            """, (chosen.replace(day=1).isoformat(),last.isoformat())).fetchall()
        return show(request,user,'spending',day=chosen.isoformat(),expenses=rows,submission=secrets.token_urlsafe(32))

    @app.post(root+'/spese')
    async def save_spending(request: Request):
        user, form = await read_form(request)
        day = selected_day(form.get('day')).isoformat()
        value = cents(form.get('amount',''))
        share = cents(form.get('reburger_percent',''))
        description = str(form.get('description','')).strip()
        token = str(form.get('submission',''))
        if not value or share > 10000 or not description or len(description)>250:
            raise HTTPException(422, 'Controlla descrizione, importo e percentuale (da 0 a 100).')
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):
            raise HTTPException(422, 'Ricarica il modulo della spesa.')
        files=[f for f in form.getlist('files') if getattr(f,'filename','')]
        document=await api['_prepare_document_upload'](files,'ricevuta') if files else None
        reburger = (value*share+5000)//10000
        with connect() as conn:
            inserted=conn.cursor().execute(f"""
                INSERT INTO cash_company_spending(token,day,description,reburger_cents,sc_cents,recorded_by)
                VALUES({p()},{p()},{p()},{p()},{p()},{p()}) ON CONFLICT(token) DO NOTHING RETURNING token
            """, (token,day,description,reburger,value-reburger,user['username'])).fetchone()
            if inserted and document:
                from .cash_documents import save
                save(conn.cursor(),day,'aziende',description,token,document,user)
        return RedirectResponse(root+'/spese?'+urlencode(dict(day=day)),303)

    @app.post(root+'/spese/elimina')
    async def delete_spending(request: Request):
        _, form = await read_form(request)
        token = str(form.get('token',''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token) or not form.get('day'):
            raise HTTPException(422, 'Ricarica lâ€™archivio delle spese.')
        day = selected_day(form['day']).isoformat()
        with connect() as conn:
            recycle_delete(conn.cursor(), request, f"DELETE FROM cash_company_spending WHERE token={p()} AND day={p()}", (token, day))
        return RedirectResponse(root+'/spese?'+urlencode(dict(day=day)),303)

    @app.post(root+'/bilanci/prestiti')
    async def save_company_loan(request: Request):
        user, form = await read_form(request)
        day = selected_day(form.get('day')).isoformat()
        lender, borrower = form.get('lender'), form.get('borrower')
        raw_amount = str(form.get('amount','')).strip().replace(' ', '').replace('€', '')
        if re.fullmatch(r'\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?', raw_amount):
            raw_amount = raw_amount.replace('.', '')
        value = cents(raw_amount)
        funding = str(form.get('funding', 'cash'))
        if funding not in ('cash', 'external'):
            raise HTTPException(422, 'Scegli come è stato finanziato il prestito.')
        notes = str(form.get('notes','')).strip()
        token = str(form.get('submission',''))
        if lender not in COMPANIES or borrower not in COMPANIES or lender == borrower:
            raise HTTPException(422, 'Scegli due aziende diverse.')
        if not value or len(notes) > 250 or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):
            raise HTTPException(422, 'Controlla importo e note e riprova.')
        with connect() as conn:
            conn.cursor().execute(f'''
                INSERT INTO cash_company_loans(token,day,lender,borrower,amount_cents,notes,recorded_by,funding)
                VALUES({p()},{p()},{p()},{p()},{p()},{p()},{p()},{p()}) ON CONFLICT(token) DO NOTHING
            ''', (token,day,lender,borrower,value,notes,user['username'],funding))
        return RedirectResponse(root+'/bilanci',303)

    def company_state(cur,day,include_days=False):
        receipts=cur.execute(f'SELECT store,day,amount_cents FROM cash_store_receipts WHERE day<={p()}',(day,)).fetchall()
        expenses=cur.execute(f'SELECT day,description,reburger_cents,sc_cents FROM cash_company_spending WHERE day<={p()} ORDER BY day,token',(day,)).fetchall()
        loans=cur.execute(f'SELECT * FROM cash_company_loans WHERE day<={p()} ORDER BY day,token',(day,)).fetchall()
        extras=cur.execute(f'SELECT * FROM cash_other_income WHERE day<={p()} ORDER BY day,recorded_at,token',(day,)).fetchall()
        adjustments=cur.execute(f'SELECT * FROM cash_company_count_adjustments WHERE day<={p()} ORDER BY day,recorded_at,token',(day,)).fetchall()
        return (*company_cash_balances(receipts,expenses,loans,include_days=include_days,other_income=extras,adjustments=adjustments),adjustments)

    @app.post(root+'/bilanci/rettifica-conteggio')
    async def record_company_count(request:Request):
        user,form=await read_form(request)
        owner=str(form.get('company',''));token=str(form.get('submission',''));notes=str(form.get('notes','')).strip()
        if owner not in COMPANIES or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token) or not 5<=len(notes)<=500:
            raise HTTPException(422,'Indica azienda, conteggio e motivo della rettifica.')
        target=cents(form.get('counted',''))
        try:expected=int(form.get('expected_'+owner,''))
        except (ValueError,TypeError):raise HTTPException(422,'Ricarica il saldo prima di rettificarlo.')
        day=api['_rome_today']().isoformat()
        with connect() as conn:
            cur=conn.cursor()
            if using_postgres():cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('cash-company-counts',))
            else:cur.execute('BEGIN IMMEDIATE')
            if cur.execute(f'SELECT token FROM cash_company_count_adjustments WHERE token={p()}',(token,)).fetchone():return RedirectResponse(root+'/bilanci',303)
            rows=company_state(cur,day)[0];row=rows[list(COMPANIES).index(owner)]
            if row['balance']!=expected:raise HTTPException(409,'Il saldo è cambiato: ricarica e ricontrolla il conteggio.')
            if target and row['debt']:raise HTTPException(422,'La disponibilità deve prima essere riconciliata con il debito residuo.')
            delta=target-expected
            if delta:
                cur.execute(f'INSERT INTO cash_company_count_adjustments VALUES({",".join([p()]*9)})',(token,day,owner,delta,expected,target,notes,user['username'],now()))
                api['_log'](cur,store='ALL',username=user['username'],action='CASH_COUNT_ADJUST',category='CASSA',name=COMPANIES[owner]+': '+notes,delta=delta/100)
        return RedirectResponse(root+'/bilanci',303)

    @app.post(root+'/bilanci/rettifica-conteggio/elimina')
    async def delete_company_count(request:Request):
        user,form=await read_form(request);token=str(form.get('token',''))
        with connect() as conn:
            recycle_delete(conn.cursor(),request,f'DELETE FROM cash_company_count_adjustments WHERE token={p()}',(token,))
        return RedirectResponse(root+'/bilanci',303)

    @app.get(root+'/bilanci')
    def cash_balances(request: Request, month: str = "", history: str = "month", debtor: str = ""):
        user = admin(request)
        today = api['_rome_today']().isoformat()
        selected_month=month or today[:7]
        if history not in ('month','debt') or (debtor and debtor not in COMPANIES):
            raise HTTPException(422,'Filtro prestiti non valido.')
        try:
            if not re.fullmatch(r'\d{4}-\d{2}',selected_month):raise ValueError()
            date.fromisoformat(selected_month+'-01')
        except ValueError:raise HTTPException(422,'Mese non valido.')
        with connect() as conn:
            rows,income_by_store,movements,timeline,adjustments=company_state(conn.cursor(),today,include_days=True)
        debt_starts=active_debt_starts(timeline)
        selected_debtor=debtor or next((key for key in COMPANIES if debt_starts[key] is not None),'')
        debt_start=debt_starts.get(selected_debtor) if selected_debtor else None
        loan_kinds={'Prestito automatico','Prestito registrato','Prestito con altri fondi','Rimborso automatico','Compensazione prestiti'}
        filtered=[]
        for day in timeline:
            if history=='month' and not str(day['day']).startswith(selected_month):continue
            if history=='debt' and (not debt_start or day['day']<debt_start['day']):continue
            events=[event for index,event in enumerate(day['events']) if event['kind'] in loan_kinds
                    and not (history=='debt' and day['day']==debt_start['day'] and index<debt_start['event_index'])]
            if events:filtered.append(dict(day,events=events,before=events[0]['before'] if history=='debt' else day['before']))
        timeline=list(reversed(filtered)) if history=='debt' else filtered
        explanation=debt_explanation(timeline,selected_debtor) if history=='debt' else None
        return show(request,user,'balances',balances=rows,income_by_store=income_by_store,
                    movements=movements,timeline=timeline,selected_month=selected_month,history=history,debt_starts=debt_starts,selected_debtor=selected_debtor,debt_start=debt_start,explanation=explanation,adjustments=adjustments,submission=secrets.token_urlsafe(32))
