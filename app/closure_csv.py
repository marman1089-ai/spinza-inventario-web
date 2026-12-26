"""Admin-only, read-only export of saved closure reports."""
import calendar,csv,io,json,re
from datetime import date
from fastapi import Request,HTTPException
from fastapi.responses import Response
from .db import connect,using_postgres
from .closure_glovo_cash import metadata,is_glovo

def period(mode,start,end,first_month,last_month):
    try:
        if mode=='months':
            if not all(re.fullmatch(r'\d{4}-\d{2}',v or '') for v in [first_month,last_month]):raise ValueError()
            first=date.fromisoformat(first_month+'-01');last=date.fromisoformat(last_month+'-01')
            last=last.replace(day=calendar.monthrange(last.year,last.month)[1])
        elif mode=='days':first=date.fromisoformat(start);last=date.fromisoformat(end)
        else:raise ValueError()
        if first>last:raise ValueError()
    except (ValueError,TypeError):raise HTTPException(422,'Scegli un intervallo valido, dalla data iniziale a quella finale.')
    return first.isoformat(),last.isoformat()
def safe(value):
    text=str(value or '')
    return "'"+text if text.lstrip().startswith(('=','+','-','@','\t','\r','\n')) else text

def install(app,api):
    @app.get('/report-chiusura/esporta.csv')
    def export(request:Request,store:str='',mode:str='days',start:str='',end:str='',first_month:str='',last_month:str=''):
        user=api['require_login'](request)
        if not user or user.get('role')!='admin':raise HTTPException(403,'Esportazione riservata agli admin.')
        scope=api['_effective_store'](request,user);store=store or scope
        if store!='ALL' and store not in api['STORES']:raise HTTPException(422,'Negozio non valido.')
        if scope!='ALL' and scope!=store:raise HTTPException(403,'Seleziona prima il negozio dal menu del sito.')
        first,last=period(mode,start,end,first_month,last_month);ph='%s' if using_postgres() else '?'
        where=f'r.closure_date>={ph} AND r.closure_date<={ph}';args=[first,last]
        from .store_selection import where as store_where
        condition,keys=store_where(store,ph,'r.store')
        where+=' AND '+condition;args.extend(keys)
        with connect() as conn:
            rows=conn.cursor().execute(f'''SELECT r.*,s.start_time,s.end_time,e.lines_json AS expenses_json,f.initial_cents,
                v.report_id AS review_id,v.reviewed_at,c.counted_cents,c.notes AS cash_notes
                FROM closure_reports r LEFT JOIN closure_report_shifts s ON s.report_id=r.id
                LEFT JOIN closure_report_expenses e ON e.report_id=r.id
                LEFT JOIN closure_report_cash_funds f ON f.report_id=r.id
                LEFT JOIN closure_report_reviews v ON v.report_id=r.id
                LEFT JOIN closure_report_cash_checks c ON c.report_id=r.id
                WHERE {where} ORDER BY r.closure_date,r.store,COALESCE(s.start_time,''),r.id''',tuple(args)).fetchall()
        channels=['POS','Cash']
        for row in rows:
            row['lines']=json.loads(row['lines_json'])
            for line in row['lines']:
                if line['name'] not in channels:channels.append(line['name'])
        money=lambda value:'' if value is None else format(int(value)/100,'.2f').replace('.',',')
        out=io.StringIO(newline='');writer=csv.writer(out,delimiter=';',lineterminator='\r\n')
        writer.writerow(['ID report','Data chiusura','Negozio','Inizio turno','Fine turno','Compilato da','Salvato il','Stato controllo']+
                        [('Contanti' if name=='Cash' else 'Canale: '+name)+' (EUR)' for name in channels]+
                        ['Totale incassi (EUR)','Totale spese (EUR)','Spese dal fondo (EUR)','Fondo iniziale (EUR)','Fondo residuo (EUR)',
                         'Incassi netti (EUR)','Contanti attesi (EUR)','Contanti verificati (EUR)','Differenza contanti (EUR)','Dettaglio spese','Note','Note controllo contanti','Totale Glovo prima dello scorporo (EUR)','Glovo in contanti (EUR)'])
        for row in rows:
            amounts={line['name']:line['cents'] for line in row['lines']};expenses=json.loads(row['expenses_json'] or '[]')
            spent=sum(e['cents'] for e in expenses);fund_spent=sum(e['cents'] for e in expenses if e.get('mode')=='cash_fund')
            fund=row['initial_cents'];expected=amounts.get('Cash',0)+(fund or 0)-spent;counted=row['counted_cents']
            status='Da controllare' if row['review_id'] and not row['reviewed_at'] else 'Controllato' if row['reviewed_at'] else 'Pubblicato'
            detail=' | '.join(str(e['name'])+': '+money(e['cents'])+' EUR ('+{'cash_fund':'dal fondo','included':'compresa nell’incasso','add_to_cash':'sommata al Cash'}.get(e.get('mode'),'spesa')+')' for e in expenses)
            quota,_=metadata(row['lines']);glovo=next((line['cents'] for line in row['lines'] if is_glovo(line['name'])),None)
            writer.writerow([row['id'],str(row['closure_date']),safe(api['STORES'].get(row['store'],row['store'])),row['start_time'] or '',row['end_time'] or '',safe(row['created_by']),str(row['created_at']),status]+
                            [money(amounts.get(name,0)) for name in channels]+[money(row['total_cents']),money(spent),money(fund_spent),money(fund),money(fund-fund_spent) if fund is not None else '',
                            money(row['total_cents']-(spent-fund_spent)),money(expected),money(counted),money(counted-expected) if counted is not None else '',safe(detail),safe(row['notes']),safe(row['cash_notes']),money(glovo+quota) if glovo is not None else '',money(quota)])
        filename=f'report-chiusure-{store}-{first}-{last}.csv'
        return Response(('\ufeff'+out.getvalue()).encode('utf-8'),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':f'attachment; filename="{filename}"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
