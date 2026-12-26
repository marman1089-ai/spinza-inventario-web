from .recycle_bin import delete as recycle_delete
"""Manual closing reports: integer cents and store-scoped persistent channels."""
import json
import calendar
from urllib.parse import urlencode
import re
import secrets
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import Request, HTTPException
from fastapi.responses import RedirectResponse
from .closure_privacy import can_view_closure
from .closure_glovo_cash import split as split_glovo_cash,metadata as glovo_cash_metadata,is_glovo
from .db import connect, using_postgres


def cents(value):
    value = str(value).strip().replace(',', '.')
    if not re.fullmatch(r'\d{1,9}(?:\.\d{1,2})?', value):
        raise HTTPException(422, 'Inserisci importi positivi con massimo due decimali, senza separatori delle migliaia.')
    whole, _, fraction = value.partition('.')
    return int(whole)*100 + int((fraction+'00')[:2])


def init_reports():
    ident = 'SERIAL PRIMARY KEY' if using_postgres() else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    with connect() as conn:
        cur=conn.cursor()
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_channels (store TEXT NOT NULL, name TEXT NOT NULL, channel_key TEXT NOT NULL, PRIMARY KEY(store,channel_key))')
        cur.execute('''CREATE TABLE IF NOT EXISTS closure_report_reviews (
            report_id INTEGER PRIMARY KEY, reviewed_at TEXT, reviewed_by TEXT)''')
        from .closure_locations import schema as location_schema
        location_schema(cur)
        from .recycle_bin import schema as recycle_schema
        recycle_schema(cur)
        cur.execute(f"CREATE TABLE IF NOT EXISTS closure_reports (id {ident}, store TEXT NOT NULL, closure_date TEXT NOT NULL, lines_json TEXT NOT NULL, total_cents BIGINT NOT NULL, notes TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL, submission_token TEXT NOT NULL UNIQUE)")
        cur.execute('CREATE INDEX IF NOT EXISTS ix_closure_reports_scope ON closure_reports(store,closure_date)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_cumulative (report_id INTEGER PRIMARY KEY, lines_json TEXT NOT NULL)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_shifts (report_id INTEGER PRIMARY KEY, start_time TEXT NOT NULL, end_time TEXT NOT NULL)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_exports (report_id INTEGER PRIMARY KEY)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_expenses (report_id INTEGER PRIMARY KEY, lines_json TEXT NOT NULL)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_cash_checks (report_id INTEGER PRIMARY KEY, counted_cents BIGINT, notes TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_cash_funds (report_id INTEGER PRIMARY KEY, initial_cents BIGINT NOT NULL)')
        cur.execute('CREATE TABLE IF NOT EXISTS closure_report_deleted_tokens (submission_token TEXT PRIMARY KEY)')


def report_shift(form):
    start = str(form.get('shift_start','')).strip()
    end = str(form.get('shift_end','')).strip()
    if not start and not end and form.get('shift_required') != '1':
        return None
    pattern = r'(?:[01]\d|2[0-3]):[0-5]\d'
    if not re.fullmatch(pattern,start) or not re.fullmatch(pattern,end):
        raise HTTPException(422, 'Inserisci inizio e fine turno nel formato ore e minuti.')
    if start == end:
        raise HTTPException(422, 'Inizio e fine turno devono essere diversi.')
    return start,end


def install(app, api):
    ph=api['_ph']; stores=api['STORES']
    def auth(request):
        user=api['require_login'](request)
        if not user: raise HTTPException(401, 'Accedi al gestionale.')
        return user, api['_effective_store'](request,user)
    def allowed(scope,store):
        if store not in stores or store=='ALL' or (scope!='ALL' and scope!=store):
            raise HTTPException(403, 'Negozio non consentito.')
    def channels(cur,store):
        rows=cur.execute(f'SELECT name FROM closure_report_channels WHERE store={ph()} ORDER BY name',(store,)).fetchall()
        return ['POS','Cash']+[r['name'] for r in rows]
    def token(request):
        return request.session.setdefault('closure_reports_csrf',secrets.token_urlsafe(32))
    def check(request,form):
        if not secrets.compare_digest(str(form.get('csrf','')),token(request)):
            raise HTTPException(403, 'Sessione scaduta: ricarica la pagina.')
    def can_delete(user,row):
        return user.get('role')=='admin' or (
            bool(user.get('username')) and row['created_by']==user['username']
            and str(row['closure_date'])==datetime.now(ZoneInfo('Europe/Rome')).date().isoformat()
        )
    def export_report(cur, row):
        # Claim and accounting rows commit together; retries cannot duplicate income.
        claimed=cur.execute(f'INSERT INTO closure_report_exports(report_id) VALUES({ph()}) ON CONFLICT(report_id) DO NOTHING RETURNING report_id',(row['id'],)).fetchone()
        if not claimed: return
        for line in json.loads(row['lines_json']):
            if not line['cents']: continue
            method='Contanti' if line['name']=='Cash' else line['name']
            api['_ensure_payment_method'](cur,method,row['created_by'])
            notes=f"Report chiusura #{row['id']}" + (' Â· '+row['notes'] if row['notes'] else '')
            api['_insert_cash_entry_compat'](cur,row['store'],row['closure_date'],method,line['cents']/100,notes,row['created_by'])
            api['_log'](cur,store=row['store'],username=row['created_by'],action='CREATE',category='CASSA',name=f"Report chiusura #{row['id']} - {method}",delta=line['cents']/100)
        expenses=cur.execute(f'SELECT lines_json FROM closure_report_expenses WHERE report_id={ph()}',(row['id'],)).fetchone()
        for expense in json.loads(expenses['lines_json']) if expenses else []:
            notes=f"Report chiusura #{row['id']} - {expense['name']}"
            if expense.get('mode')=='cash_fund': notes+=' (fondo cassa)'
            elif expense.get('mode')=='included': notes+=' (già compresa nell’incasso)'
            api['_insert_cash_expense_compat'](cur,row['store'],row['closure_date'],'Spese chiusura','','Contanti',expense['cents']/100,notes,row['created_by'])
            api['_log'](cur,store=row['store'],username=row['created_by'],action='CREATE',category='CASSA',name=notes,delta=-expense['cents']/100)
    def clear_export(cur,row):
        prefix=f"Report chiusura #{row['id']}"
        income_prefixes=(prefix+' · ',prefix+' Â· ')
        cur.execute(f'DELETE FROM cash_entries WHERE store={ph()} AND flow_date={ph()} AND (notes={ph()} OR substr(notes,1,{ph()})={ph()} OR substr(notes,1,{ph()})={ph()})',
                    (row['store'],row['closure_date'],prefix,len(income_prefixes[0]),income_prefixes[0],len(income_prefixes[1]),income_prefixes[1]))
        expense_prefix=prefix+' - '
        cur.execute(f'DELETE FROM cash_expenses WHERE store={ph()} AND flow_date={ph()} AND substr(notes,1,{ph()})={ph()}',
                    (row['store'],row['closure_date'],len(expense_prefix),expense_prefix))
        cur.execute(f'DELETE FROM closure_report_exports WHERE report_id={ph()}',(row['id'],))

    def store_cumulative(cur,report_id,lines,expenses):
        base=[dict(line) for line in lines]
        added=sum(e['cents'] for e in expenses if e.get('mode')=='add_to_cash')
        for line in base:
            if line['name']=='Cash':
                line['cents']-=added
        cur.execute(f'INSERT INTO closure_report_cumulative(report_id,lines_json) VALUES({ph()},{ph()}) ON CONFLICT(report_id) DO UPDATE SET lines_json=excluded.lines_json',
                    (report_id,json.dumps(base,ensure_ascii=False)))

    def rebuild_day(cur,store,day):
        reports=cur.execute(f"""
            SELECT r.*,s.start_time,c.lines_json AS cumulative_json,e.lines_json AS expense_json
            FROM closure_reports r LEFT JOIN closure_report_shifts s ON s.report_id=r.id
            LEFT JOIN closure_report_cumulative c ON c.report_id=r.id
            LEFT JOIN closure_report_expenses e ON e.report_id=r.id
            WHERE r.store={ph()} AND r.closure_date={ph()}
            ORDER BY COALESCE(s.start_time,''),r.id
        """,(store,day)).fetchall()
        previous={}
        previous_glovo_cash=0
        for row in reports:
            expenses=json.loads(row['expense_json'] or '[]')
            added=sum(e['cents'] for e in expenses if e.get('mode')=='add_to_cash')
            current=json.loads(row['lines_json'])
            if not row['cumulative_json']:
                previous_glovo_cash+=glovo_cash_metadata(current)[0]
                for line in current:
                    value=line['cents']-(added if line['name']=='Cash' else 0)
                    previous[line['name']]=previous.get(line['name'],0)+value
                continue
            cumulative=json.loads(row['cumulative_json'])
            cumulative_glovo_cash=glovo_cash_metadata(cumulative)[0]
            if cumulative_glovo_cash<previous_glovo_cash:
                raise HTTPException(422,'La quota cumulativa Glovo in contanti è inferiore ai turni precedenti. Inserisci il totale dall’inizio della giornata anche nei turni successivi.')
            by_name={line['name']:line for line in cumulative}
            lines=[]
            for name in dict.fromkeys([line['name'] for line in cumulative]+list(previous)):
                base=by_name.get(name,dict(name=name,cents=0))
                difference=base['cents']-previous.get(name,0)
                if difference<0:
                    raise HTTPException(422,f"Il totale cumulativo di {name} è inferiore ai turni precedenti. Controlla gli importi e l’ordine dei turni.")
                line=dict(base,cents=difference+(added if name=='Cash' else 0))
                if is_glovo(name) and ('glovo_cash_cents' in base or previous_glovo_cash):
                    line['glovo_cash_cents']=cumulative_glovo_cash-previous_glovo_cash
                lines.append(line)
            previous={line['name']:line['cents'] for line in cumulative}
            previous_glovo_cash=cumulative_glovo_cash
            if lines!=current:
                exported=cur.execute(f'SELECT 1 FROM closure_report_exports WHERE report_id={ph()}',(row['id'],)).fetchone()
                if exported:
                    clear_export(cur,row)
                total=sum(line['cents'] for line in lines)
                payload=json.dumps(lines,ensure_ascii=False)
                cur.execute(f'UPDATE closure_reports SET lines_json={ph()},total_cents={ph()} WHERE id={ph()}',(payload,total,row['id']))
                if exported:
                    export_report(cur,dict(row,lines_json=payload,total_cents=total))

    api['_recycle_rebuild_closure']=rebuild_day
    @app.on_event('startup')
    def startup_reports():
        init_reports()
        with connect() as conn:
            cur=conn.cursor()
            if using_postgres():
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ('closure-reports-write',))
            pending=cur.execute('SELECT r.* FROM closure_reports r LEFT JOIN closure_report_exports e ON e.report_id=r.id WHERE e.report_id IS NULL ORDER BY r.id').fetchall()
            for row in pending: export_report(cur,row)
    @app.get('/report-chiusura')
    def index(request:Request, store:str='', start:str='', end:str='', saved:bool=False, month:str='', day:str='', deleted:bool=False):
        user,scope=auth(request)
        selected=store or scope
        if selected != 'ALL': allowed(scope,selected)
        elif scope != 'ALL': raise HTTPException(403, 'Negozio non consentito.')
        today=datetime.now(ZoneInfo('Europe/Rome')).date()
        try:
            selected_day=date.fromisoformat(day) if day else None
            if month and not re.fullmatch(r'\d{4}-\d{2}',month): raise ValueError()
            anchor=date.fromisoformat(month+'-01') if month else (selected_day or today).replace(day=1)
            if not 2<=anchor.year<=9998: raise ValueError()
        except ValueError: raise HTTPException(422,'Mese o giorno non valido.')
        for d in (start,end):
            if d:
                try: date.fromisoformat(d)
                except ValueError: raise HTTPException(422,'Data non valida.')
        if start and end and start>end: raise HTTPException(422,'Periodo non valido.')
        if selected == 'ALL':
            if user.get('role')!='admin': raise HTTPException(403,'Riepilogo riservato agli admin.')
            first=anchor.isoformat(); last=anchor.replace(day=calendar.monthrange(anchor.year,anchor.month)[1]).isoformat()
            lo=day or start or first; hi=day or end or last
            with connect() as conn:
                reports=conn.cursor().execute(f"SELECT r.*,v.reviewed_at, v.report_id AS review_id FROM closure_reports r LEFT JOIN closure_report_reviews v ON v.report_id=r.id WHERE closure_date>={ph()} AND closure_date<={ph()} ORDER BY closure_date DESC,id DESC",(lo,hi)).fetchall()
            sections=[]
            for key,label in stores.items():
                from .store_selection import includes
                if key=='ALL' or not includes(key,selected): continue
                items=[dict(r) for r in reports if r['store']==key]
                for item in items: item['lines']=json.loads(item['lines_json'])
                sections.append(dict(key=key,label=label,rows=items,total=sum(r['total_cents'] for r in items)))
            days=[]
            cursor=date.fromisoformat(lo)
            while cursor<=date.fromisoformat(hi):
                value=cursor.isoformat()
                days.append(dict(day=value,states=[dict(store=s['key'],rows=[r for r in s['rows'] if r['closure_date']==value]) for s in sections]))
                cursor+=timedelta(days=1)
            return api['render']('closure_reports_all.html',user=user,brand=scope,stores=stores,sections=sections,days=list(reversed(days)),start=lo,end=hi,month=anchor.strftime('%Y-%m'))
        with connect() as conn:
            cur=conn.cursor(); names=channels(cur,selected)
            from .closure_locations import locations
            location_points=locations(cur,stores)
            for point in location_points:
                point['can_select']=user.get('role')=='admin' or point['store'] in user.get('allowed_stores',{scope:True})
            sql=f'SELECT * FROM closure_reports WHERE store={ph()}'; params=[selected]
            if selected_day: sql+=f' AND closure_date={ph()}'; params.append(selected_day.isoformat())
            if start: sql+=f' AND closure_date>={ph()}'; params.append(start)
            if end: sql+=f' AND closure_date<={ph()}'; params.append(end)
            rows=cur.execute(sql+' ORDER BY closure_date DESC,id DESC',tuple(params)).fetchall()
            expense_rows=cur.execute(f'SELECT e.report_id,e.lines_json FROM closure_report_expenses e JOIN closure_reports r ON r.id=e.report_id WHERE r.store={ph()}',(selected,)).fetchall()
            fund_rows=cur.execute(f'SELECT f.report_id,f.initial_cents FROM closure_report_cash_funds f JOIN closure_reports r ON r.id=f.report_id WHERE r.store={ph()}',(selected,)).fetchall()
            cash_checks={}
            if user.get('role')=='admin':
                cash_checks={r['report_id']:r for r in cur.execute(f'SELECT c.* FROM closure_report_cash_checks c JOIN closure_reports r ON r.id=c.report_id WHERE r.store={ph()}',(selected,)).fetchall()}
            counts=cur.execute(f'SELECT closure_date,COUNT(*) AS n FROM closure_reports WHERE store={ph()} AND closure_date>={ph()} AND closure_date<={ph()} GROUP BY closure_date',(selected,anchor.isoformat(),anchor.replace(day=calendar.monthrange(anchor.year,anchor.month)[1]).isoformat())).fetchall()
            cumulative_rows=cur.execute(f'SELECT c.* FROM closure_report_cumulative c JOIN closure_reports r ON r.id=c.report_id WHERE r.store={ph()}',(selected,)).fetchall()
            shift_rows=cur.execute(f'SELECT s.* FROM closure_report_shifts s JOIN closure_reports r ON r.id=s.report_id WHERE r.store={ph()}',(selected,)).fetchall()
            review_status={r['report_id']:r['reviewed_at'] for r in cur.execute('SELECT report_id,reviewed_at FROM closure_report_reviews').fetchall()}
        by_day={str(r['closure_date']):r['n'] for r in counts}
        def link(**kw): return '/report-chiusura?'+urlencode(dict(store=selected,**kw))
        weeks=[]
        for week in calendar.Calendar(firstweekday=0).monthdayscalendar(anchor.year,anchor.month):
            cells=[]
            for number in week:
                if not number: cells.append(None); continue
                value=anchor.replace(day=number).isoformat()
                cells.append(dict(number=number,date=value,count=by_day.get(value,0),today=value==today.isoformat(),selected=selected_day is not None and value==selected_day.isoformat(),url=link(month=anchor.strftime('%Y-%m'),day=value)+'#closing-history'))
            weeks.append(cells)
        prev=(anchor.replace(year=anchor.year-1,month=12) if anchor.month==1 else anchor.replace(month=anchor.month-1))
        next_month=(anchor.replace(year=anchor.year+1,month=1) if anchor.month==12 else anchor.replace(month=anchor.month+1))
        month_names=['Gennaio','Febbraio','Marzo','Aprile','Maggio','Giugno','Luglio','Agosto','Settembre','Ottobre','Novembre','Dicembre']
        calendar_ctx=dict(weeks=weeks,month_label=month_names[anchor.month-1]+' '+str(anchor.year),month_value=anchor.strftime('%Y-%m'),prev_month=link(month=prev.strftime('%Y-%m'))+'#closing-calendar',next_month=link(month=next_month.strftime('%Y-%m'))+'#closing-calendar',current_month=link(month=today.strftime('%Y-%m'))+'#closing-calendar',selected_day=selected_day.isoformat() if selected_day else '',form_date=selected_day.isoformat() if selected_day else today.isoformat(),days_saved=len(by_day))
        expenses_by_id={r['report_id']:json.loads(r['lines_json']) for r in expense_rows}
        funds_by_id={r['report_id']:r['initial_cents'] for r in fund_rows}
        cumulative_by_id={r['report_id']:json.loads(r['lines_json']) for r in cumulative_rows}
        shifts_by_id={r['report_id']:r for r in shift_rows}
        for r in rows:
            r['can_view_values']=can_view_closure(user,r['created_by'])
            if not r['can_view_values']:
                # Drop values from the render context as well as hiding the controls.
                r['total_cents']=0;r['lines_json']='[]';r['notes']=''
                r['lines']=[];r['expenses']=[];r['shift']=shifts_by_id.get(r['id'])
                r['can_delete']=False
                continue
            r['cumulative']=cumulative_by_id.get(r['id'])
            r['shift']=shifts_by_id.get(r['id'])
            r['lines']=json.loads(r['lines_json'])
            r['expenses']=expenses_by_id.get(r['id'],[])
            r['expense_total']=sum(e['cents'] for e in r['expenses'])
            r['fund_expenses']=sum(e['cents'] for e in r['expenses'] if e.get('mode')=='cash_fund')
            r['fund_initial']=funds_by_id.get(r['id'])
            r['fund_remaining']=r['fund_initial']-r['fund_expenses'] if r['fund_initial'] is not None else None
            r['net_cents']=r['total_cents']-(r['expense_total']-r['fund_expenses'])
            r['can_delete']=can_delete(user,r) and (user.get('role')=='admin' or not review_status.get(r['id']))
            r['pending_review']=r['id'] in review_status and review_status[r['id']] is None
            if user.get('role')=='admin':
                cash=sum(line['cents'] for line in r['lines'] if line['name']=='Cash')
                r['expected_cash']=cash+(r['fund_initial'] or 0)-r['expense_total']
                r['cash_check']=cash_checks.get(r['id'])
                counted=r['cash_check']['counted_cents'] if r['cash_check'] else None
                r['cash_difference']=counted-r['expected_cash'] if counted is not None else None
        daily_reports={}
        for row in rows:
            group=daily_reports.setdefault(str(row['closure_date']),dict(day=str(row['closure_date']),reports=[],total=0,channels={}))
            group['reports'].append(row)
            if not row['can_view_values']: continue
            group['total']+=row['total_cents']
            for line in row['lines']:
                group['channels'][line['name']]=group['channels'].get(line['name'],0)+line['cents']
        for group in daily_reports.values():
            group['can_view_values']=all(row['can_view_values'] for row in group['reports'])
            group['reports'].sort(key=lambda row: (row['shift']['start_time'] if row['shift'] else '',row['id']))
        return api['render']('closure_reports.html',can_view_period=all(r['can_view_values'] for r in rows),location_points=location_points,daily_reports=list(daily_reports.values()),**calendar_ctx,request=request,user=user,brand=scope,stores=stores,selected=selected,channels=names,rows=rows,start=start,end=end,saved=saved,deleted=deleted,today=datetime.now(ZoneInfo('Europe/Rome')).date().isoformat(),csrf=token(request),submission=secrets.token_urlsafe(32),period_total=sum(r['total_cents'] for r in rows))
    @app.post('/report-chiusura/canali')
    async def add_channel(request:Request):
        user,scope=auth(request); form=await request.form(); check(request,form)
        store=str(form.get('store','')); allowed(scope,store)
        name=' '.join(str(form.get('name','')).split())
        if not name or len(name)>60: raise HTTPException(422,'Il nome del canale deve contenere da 1 a 60 caratteri.')
        key=name.casefold()
        if key in ('pos','cash','contanti'): raise HTTPException(422,'POS e Cash sono giÃ  presenti.')
        with connect() as conn:
            conn.cursor().execute(f'INSERT INTO closure_report_channels(store,name,channel_key) VALUES({ph()},{ph()},{ph()}) ON CONFLICT(store,channel_key) DO NOTHING',(store,name,key))
        return RedirectResponse('/report-chiusura?store='+store,303)
    @app.post('/report-chiusura/canali/elimina')
    async def delete_channel(request:Request):
        user,scope=auth(request); form=await request.form(); check(request,form)
        store=str(form.get('store','')); allowed(scope,store)
        if user.get('role')!='admin':
            raise HTTPException(403,'Solo un admin può eliminare i canali condivisi.')
        key=' '.join(str(form.get('name','')).split()).casefold()
        if not key or key in ('pos','cash','contanti'):
            raise HTTPException(422,'POS e Cash sono canali di base e non possono essere eliminati.')
        with connect() as conn:
            # Historical report snapshots and accounting entries remain intact.
            recycle_delete(conn.cursor(), request, f'DELETE FROM closure_report_channels WHERE store={ph()} AND channel_key={ph()}', (store,key))
        return RedirectResponse('/report-chiusura?store='+store,303)
    @app.post('/report-chiusura/elimina')
    async def delete_report(request:Request):
        user,scope=auth(request); form=await request.form(); check(request,form)
        store=str(form.get('store','')); allowed(scope,store)
        try: report_id=int(str(form.get('report_id','')))
        except ValueError: raise HTTPException(422,'Report non valido.')
        with connect() as conn:
            cur=conn.cursor()
            if not using_postgres(): cur.execute('BEGIN IMMEDIATE')
            if using_postgres():
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ('closure-reports-write',))
            lock=' FOR UPDATE' if using_postgres() else ''
            row=cur.execute(f'SELECT * FROM closure_reports WHERE id={ph()} AND store={ph()}'+lock,(report_id,store)).fetchone()
            if not row: raise HTTPException(404,'Report non trovato.')
            if user.get('role')!='admin' and cur.execute(f'SELECT 1 FROM closure_report_reviews WHERE report_id={ph()} AND reviewed_at IS NOT NULL',(report_id,)).fetchone():
                raise HTTPException(403,'La chiusura confermata può essere eliminata solo da un admin.')
            if not can_delete(user,row):
                raise HTTPException(403,'Puoi eliminare solo i tuoi report nel giorno della chiusura.')
            # Match the complete report reference, never #1 against #10.
            prefix=f"Report chiusura #{report_id}"
            income_prefixes=(prefix+' · ',prefix+' Â· ')
            recycle_delete(cur, request, f'DELETE FROM cash_entries WHERE store={ph()} AND flow_date={ph()} AND (notes={ph()} OR substr(notes,1,{ph()})={ph()} OR substr(notes,1,{ph()})={ph()})', (store,row['closure_date'],prefix,len(income_prefixes[0]),income_prefixes[0],len(income_prefixes[1]),income_prefixes[1]))
            expense_prefix=prefix+' - '
            recycle_delete(cur, request, f'DELETE FROM cash_expenses WHERE store={ph()} AND flow_date={ph()} AND substr(notes,1,{ph()})={ph()}', (store,row['closure_date'],len(expense_prefix),expense_prefix))
            cur.execute(f'INSERT INTO closure_report_deleted_tokens(submission_token) VALUES({ph()}) ON CONFLICT(submission_token) DO NOTHING',(row['submission_token'],))
            recycle_delete(cur, request, f'DELETE FROM closure_report_cash_checks WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_cash_funds WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_expenses WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_exports WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_reviews WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_cumulative WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_report_shifts WHERE report_id={ph()}', (report_id,))
            recycle_delete(cur, request, f'DELETE FROM closure_reports WHERE id={ph()} AND store={ph()}', (report_id,store))
            rebuild_day(cur,store,str(row['closure_date']))
            api['_log'](cur,store=store,username=user['username'],action='DELETE',category='CASSA',name=prefix+' - eliminato con entrate e uscite collegate',delta=0)
        return RedirectResponse('/report-chiusura?'+urlencode(dict(store=store,deleted='true'))+'#closing-history',303)
    @app.post('/report-chiusura/verifica-cash')
    async def check_cash(request:Request):
        user,scope=auth(request)
        if user.get('role')!='admin': raise HTTPException(403,'Verifica contanti riservata all’admin.')
        form=await request.form(); check(request,form)
        store=str(form.get('store','')); allowed(scope,store)
        try: report_id=int(str(form.get('report_id','')))
        except ValueError: raise HTTPException(422,'Report non valido.')
        raw_counted=str(form.get('counted_cash','')).strip()
        counted=cents(raw_counted) if raw_counted else None
        notes=str(form.get('cash_notes','')).strip()
        if len(notes)>2000: raise HTTPException(422,'Note troppo lunghe (massimo 2000 caratteri).')
        if counted is None and not notes: raise HTTPException(422,'Inserisci i contanti contati oppure una nota.')
        with connect() as conn:
            cur=conn.cursor()
            if not using_postgres(): cur.execute('BEGIN IMMEDIATE')
            lock=' FOR UPDATE' if using_postgres() else ''
            row=cur.execute(f'SELECT id,closure_date FROM closure_reports WHERE id={ph()} AND store={ph()}'+lock,(report_id,store)).fetchone()
            if not row: raise HTTPException(404,'Report non trovato.')
            cur.execute(f'INSERT INTO closure_report_cash_checks(report_id,counted_cents,notes,updated_by,updated_at) VALUES({",".join([ph()]*5)}) ON CONFLICT(report_id) DO UPDATE SET counted_cents=excluded.counted_cents,notes=excluded.notes,updated_by=excluded.updated_by,updated_at=excluded.updated_at',
                        (report_id,counted,notes,user['username'],datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds')))
            api['_log'](cur,store=store,username=user['username'],action='UPDATE',category='CASSA',name=f'Verifica contanti report #{report_id}',delta=0)
        return RedirectResponse('/report-chiusura?'+urlencode(dict(store=store,day=str(row['closure_date'])))+f'#cash-check-{report_id}',303)
    def parse_report(form,known):
        try: day=date.fromisoformat(str(form.get('closure_date',''))).isoformat()
        except ValueError: raise HTTPException(422,'Data della chiusura non valida.')
        notes=str(form.get('notes','')).strip()
        if len(notes)>2000: raise HTTPException(422,'Note troppo lunghe (massimo 2000 caratteri).')
        raw_names=form.getlist('channel'); raw_amounts=form.getlist('amount')
        if len(raw_names)!=len(raw_amounts) or not 2<=len(raw_names)<=100: raise HTTPException(422,'Canali non validi.')
        expense_names=form.getlist('expense_name'); expense_amounts=form.getlist('expense_amount')
        if len(expense_names)!=len(expense_amounts) or len(expense_names)>100:
            raise HTTPException(422,'Elenco spese non valido (massimo 100 voci).')
        expense_modes=form.getlist('expense_mode')
        # Older open forms keep the previous add-to-Cash behaviour.
        if not expense_modes: expense_modes=['add_to_cash']*len(expense_names)
        if len(expense_modes)!=len(expense_names): raise HTTPException(422,'Modalità spese non valide.')
        expenses=[]
        for name,amount,mode in zip(expense_names,expense_amounts,expense_modes):
            if mode not in ('add_to_cash','included','cash_fund'): raise HTTPException(422,'Modalità spesa non valida.')
            name=' '.join(str(name).split()); amount=str(amount).strip()
            if not name and not amount: continue
            if not name or len(name)>120: raise HTTPException(422,'Inserisci il nome della spesa (massimo 120 caratteri).')
            value=cents(amount)
            if value<=0: raise HTTPException(422,'Inserisci un importo maggiore di zero per la spesa.')
            expenses.append(dict(name=name,cents=value,mode=mode))
        fund_expenses=sum(e['cents'] for e in expenses if e['mode']=='cash_fund')
        fund_mode=form.get('cash_fund_mode')
        if fund_mode is None and form.get('cumulative_mode')!='1': fund_mode='excluded'
        if fund_mode not in ('included','excluded'):
            raise HTTPException(422,'Indica se il contante include il fondo cassa.')
        raw_fund=str(form.get('cash_fund_initial','')).strip()
        if raw_fund:
            fund_initial=cents(raw_fund)
        elif 'cash_fund_mode' in form:
            fund_initial=10600
        elif fund_expenses:
            raise HTTPException(422,'Inserisci il fondo cassa iniziale.')
        else:
            fund_initial=None
        if fund_initial is not None and fund_expenses>fund_initial:
            raise HTTPException(422,'Le spese dal fondo cassa superano il fondo iniziale.')
        if len(set(raw_names))!=len(raw_names) or not {'POS','Cash'}.issubset(raw_names) or any(n not in known for n in raw_names):
            raise HTTPException(422,'Canali non validi: ricarica il modulo.')
        lines=[dict(name=n,cents=cents(v)) for n,v in zip(raw_names,raw_amounts)]
        # Only expenses not yet included in the entered revenue increase Cash.
        expense_total=sum(e['cents'] for e in expenses if e['mode']=='add_to_cash')
        for line in lines:
            if line['name']=='Cash':
                if fund_mode=='included':
                    if line['cents']<fund_initial:
                        raise HTTPException(422,'Il contante inserito è inferiore al fondo cassa.')
                    line['cents']-=fund_initial
                if 'cash_fund_mode' in form:
                    line['fund_mode']=fund_mode
                line['cents']+=expense_total
        glovo_cash=cents(str(form.get('glovo_cash','')).strip() or '0')
        lines=split_glovo_cash(lines,glovo_cash,form.get('glovo_cash_in_cash')=='1')
        total=sum(r['cents'] for r in lines)
        return day,notes,lines,total,expenses,fund_initial

    @app.get('/admin/file-da-verificare')
    def review_page(request:Request, report_id:int=0, day:str='', all_pending:bool=False):
        user,scope=auth(request)
        if user.get('role')!='admin':
            raise HTTPException(403,'Verifica riservata agli admin.')
        with connect() as conn:
            cur=conn.cursor()
            clause='' if scope=='ALL' else f' AND r.store={ph()}'
            args=() if scope=='ALL' else (scope,)
            queue=cur.execute('SELECT r.id,r.store,r.closure_date,r.created_by,r.total_cents,s.start_time,s.end_time FROM closure_reports r JOIN closure_report_reviews v ON v.report_id=r.id LEFT JOIN closure_report_shifts s ON s.report_id=r.id WHERE v.reviewed_at IS NULL'+clause+' ORDER BY r.closure_date DESC,r.id DESC',args).fetchall()
            draft=None
            if report_id:
                draft=next((row for row in queue if row['id']==report_id),None)
                if not draft:
                    raise HTTPException(404,'Chiusura in attesa non trovata.')
                row=cur.execute(f'SELECT * FROM closure_reports WHERE id={ph()}',(report_id,)).fetchone()
                if not row:
                    raise HTTPException(404,'Chiusura non trovata.')
                expenses=cur.execute(f'SELECT lines_json FROM closure_report_expenses WHERE report_id={ph()}',(report_id,)).fetchone()
                fund=cur.execute(f'SELECT initial_cents FROM closure_report_cash_funds WHERE report_id={ph()}',(report_id,)).fetchone()
                draft=dict(row)
                draft['shift']=cur.execute(f'SELECT start_time,end_time FROM closure_report_shifts WHERE report_id={ph()}',(report_id,)).fetchone()
                draft['expenses']=json.loads(expenses['lines_json']) if expenses else []
                draft['amounts']={line['name']:line['cents'] for line in json.loads(row['lines_json'])}
                cumulative=cur.execute(f'SELECT lines_json FROM closure_report_cumulative WHERE report_id={ph()}',(report_id,)).fetchone()
                draft['cumulative']=bool(cumulative)
                if cumulative:
                    draft['amounts']={line['name']:line['cents'] for line in json.loads(cumulative['lines_json'])}
                else:
                    draft['amounts']['Cash']-=sum(e['cents'] for e in draft['expenses'] if e.get('mode')=='add_to_cash')
                original_lines=json.loads(cumulative['lines_json']) if cumulative else json.loads(row['lines_json'])
                draft['glovo_cash'],draft['glovo_cash_in_cash']=glovo_cash_metadata(original_lines)
                if draft['glovo_cash']:
                    glovo_name=next(name for name in draft['amounts'] if is_glovo(name))
                    draft['amounts'][glovo_name]+=draft['glovo_cash']
                    if not draft['glovo_cash_in_cash']:draft['amounts']['Cash']-=draft['glovo_cash']
                draft['channels']=list(dict.fromkeys(channels(cur,row['store'])+list(draft['amounts'])))
                cash_line=next(line for line in json.loads(row['lines_json']) if line['name']=='Cash')
                draft['fund_mode']=cash_line.get('fund_mode','excluded')
                draft['fund']=fund['initial_cents'] if fund else 10600
                if draft['fund_mode']=='included':
                    draft['amounts']['Cash']+=draft['fund']
            from .document_review import pending_documents
            documents=pending_documents(cur,scope) if not draft else []
        pending_count=len(queue)+len(documents)
        if not draft and not all_pending:
            today=datetime.now(ZoneInfo('Europe/Rome')).date()
            try:
                dates={date.fromisoformat(day).isoformat()} if day else {today.isoformat(),(today-timedelta(days=1)).isoformat()}
            except ValueError:
                raise HTTPException(422,'Data non valida.')
            queue=[row for row in queue if str(row['closure_date']) in dates]
            documents=[row for row in documents if row['doc_date'] in dates]
        return api['render']('closure_review.html',request=request,user=user,brand=scope,stores=stores,queue=queue,documents=documents,draft=draft,csrf=token(request),pending_count=pending_count,day=day,all_pending=all_pending)

    @app.post('/admin/file-da-verificare/conferma')
    async def approve_report(request:Request):
        user,scope=auth(request)
        if user.get('role')!='admin':
            raise HTTPException(403,'Verifica riservata agli admin.')
        form=await request.form()
        check(request,form)
        try:
            report_id=int(str(form.get('report_id','')))
        except ValueError:
            raise HTTPException(422,'Report non valido.')
        with connect() as conn:
            cur=conn.cursor()
            if not using_postgres():
                cur.execute('BEGIN IMMEDIATE')
            if using_postgres():
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ('closure-reports-write',))
            lock=' FOR UPDATE' if using_postgres() else ''
            row=cur.execute(f'SELECT * FROM closure_reports WHERE id={ph()}'+lock,(report_id,)).fetchone()
            if not row:
                raise HTTPException(404,'Report non trovato.')
            allowed(scope,row['store'])
            review=cur.execute(f'SELECT reviewed_at FROM closure_report_reviews WHERE report_id={ph()}',(report_id,)).fetchone()
            if not review or review['reviewed_at'] is not None:
                raise HTTPException(409,'Report già confermato.')
            known=channels(cur,row['store'])+[line['name'] for line in json.loads(row['lines_json'])]
            day,notes,lines,total,expenses,fund_initial=parse_report(form,known)
            shift=report_shift(form)
            if shift:
                cur.execute(f'INSERT INTO closure_report_shifts(report_id,start_time,end_time) VALUES({ph()},{ph()},{ph()}) ON CONFLICT(report_id) DO UPDATE SET start_time=excluded.start_time,end_time=excluded.end_time',(report_id,*shift))
            clear_export(cur,row)
            cur.execute(f'UPDATE closure_reports SET closure_date={ph()},notes={ph()},lines_json={ph()},total_cents={ph()} WHERE id={ph()}',(day,notes,json.dumps(lines,ensure_ascii=False),total,report_id))
            cur.execute(f'INSERT INTO closure_report_expenses(report_id,lines_json) VALUES({ph()},{ph()}) ON CONFLICT(report_id) DO UPDATE SET lines_json=excluded.lines_json',(report_id,json.dumps(expenses,ensure_ascii=False)))
            cur.execute(f'DELETE FROM closure_report_cash_funds WHERE report_id={ph()}',(report_id,))
            if fund_initial is not None:
                cur.execute(f'INSERT INTO closure_report_cash_funds(report_id,initial_cents) VALUES({ph()},{ph()})',(report_id,fund_initial))
            cur.execute(f'UPDATE closure_report_reviews SET reviewed_at={ph()},reviewed_by={ph()} WHERE report_id={ph()}',(datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds'),user['username'],report_id))
            if form.get('cumulative_mode')=='1':
                store_cumulative(cur,report_id,lines,expenses)
            rebuild_day(cur,row['store'],str(row['closure_date']))
            if day!=str(row['closure_date']):
                rebuild_day(cur,row['store'],day)
            updated=cur.execute(f'SELECT * FROM closure_reports WHERE id={ph()}',(report_id,)).fetchone()
            export_report(cur,updated)
        return RedirectResponse('/admin/file-da-verificare',303)

    @app.post('/report-chiusura/salva')
    async def save(request:Request):
        user,scope=auth(request); form=await request.form(); check(request,form)
        store=str(form.get('store',''))
        switched_from=str(form.get('location_switch_from',''))
        if switched_from:
            if switched_from not in stores or switched_from=='ALL' or store not in stores or store=='ALL' or (user.get('role')!='admin' and (store not in user.get('allowed_stores',{}) or switched_from not in user.get('allowed_stores',{}))):
                raise HTTPException(403,'Non sei abilitato a pubblicare in questo negozio.')
        else:allowed(scope,store)
        submission=str(form.get('submission',''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{40,60}',submission): raise HTTPException(422,'Ricarica il modulo prima di salvare.')
        with connect() as conn:
            cur=conn.cursor()
            if not using_postgres(): cur.execute('BEGIN IMMEDIATE')
            if cur.execute(f'SELECT submission_token FROM closure_report_deleted_tokens WHERE submission_token={ph()}',(submission,)).fetchone():
                raise HTTPException(409,'Questo report è stato eliminato. Ricarica la pagina per inserire una nuova chiusura.')
            if using_postgres():
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ('closure-reports-write',))
            valid_channels=channels(cur,store)
            if switched_from:valid_channels=list(dict.fromkeys(valid_channels+channels(cur,switched_from)))
            day,notes,lines,total,expenses,fund_initial=parse_report(form,valid_channels)
            shift=report_shift(form)
            cur.execute(f"INSERT INTO closure_reports(store,closure_date,lines_json,total_cents,notes,created_by,created_at,submission_token) VALUES({','.join([ph()]*8)}) ON CONFLICT(submission_token) DO NOTHING RETURNING id",(store,day,json.dumps(lines,ensure_ascii=False),total,notes,user['username'],datetime.now(ZoneInfo('Europe/Rome')).isoformat(timespec='seconds'),submission))
            inserted=cur.fetchone()
            if inserted:
                if form.get('cumulative_mode')=='1':
                    store_cumulative(cur,inserted['id'],lines,expenses)
                if shift:
                    cur.execute(f'INSERT INTO closure_report_shifts(report_id,start_time,end_time) VALUES({ph()},{ph()},{ph()})',(inserted['id'],*shift))
                if user.get('role')!='admin':
                    cur.execute(f'INSERT INTO closure_report_reviews(report_id) VALUES({ph()})',(inserted['id'],))
                if fund_initial is not None:
                    cur.execute(f'INSERT INTO closure_report_cash_funds(report_id,initial_cents) VALUES({ph()},{ph()})',(inserted['id'],fund_initial))
                cur.execute(f'INSERT INTO closure_report_expenses(report_id,lines_json) VALUES({ph()},{ph()})',(inserted['id'],json.dumps(expenses,ensure_ascii=False)))
            lock=' FOR UPDATE' if using_postgres() else ''
            row=cur.execute(f'SELECT * FROM closure_reports WHERE submission_token={ph()}'+lock,(submission,)).fetchone()
            if not row or row['store']!=store:
                raise HTTPException(409,'Invio non disponibile.')
            rebuild_day(cur,store,str(row['closure_date']))
            row=cur.execute(f'SELECT * FROM closure_reports WHERE id={ph()}',(row['id'],)).fetchone()
            export_report(cur,row)
        if switched_from:
            if user.get('role')=='admin':request.session['active_store']=store
            else:
                request.session['employee_store']=store
                request.session['user']=dict(user,store=store,store_label=stores[store])
        return RedirectResponse('/report-chiusura?store='+store+'&saved=true',303)
