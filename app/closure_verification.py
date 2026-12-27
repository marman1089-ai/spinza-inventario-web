"""Admin-only, read-only verification of daily reports against digital till closures."""
import json
import calendar
import unicodedata
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlencode
from fastapi import HTTPException, Request
from fastapi.responses import Response
from .db import connect
from .cash_treasury import ORDER, LABELS as STORE_LABELS, p

ROOT='/gestionale/verifica-chiusure'
LABELS={'cash':'Contanti','card':'POS / carte','uncollected':'Non riscosso · Glovo + Deliveroo'}
ALIASES={'cash':'cash','contanti':'cash','contante':'cash','pos':'card','carta':'card','carte':'card',
         'pos carte':'card','ticket':'tickets','tickets':'tickets','buoni':'tickets','buoni pasto':'tickets',
         'non riscosso':'uncollected','non riscossi':'uncollected','glovo':'glovo','deliveroo':'deliveroo'}


def channel(name):
    value=''.join(c for c in unicodedata.normalize('NFKD',str(name or '').lower()) if not unicodedata.combining(c))
    value=' '.join(''.join(c if c.isalnum() else ' ' for c in value).split())
    return ALIASES.get(value)


def unpack(value, fallback):
    try:
        result=json.loads(value or '')
        return result if isinstance(result,type(fallback)) else fallback
    except (ValueError,TypeError):return fallback


def cents(value):
    if value is None or isinstance(value,bool):return None
    try:
        number=Decimal(str(value))
        return int((number*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP)) if number.is_finite() else None
    except (InvalidOperation,ValueError,TypeError):return None


def is_closed_closure(total, details):
    return cents(total)==0 and all(cents(details.get(key)) in (None,0) for key in LABELS)


def daily_comparisons(reports, documents, first, last, stores):
    by_report=defaultdict(list);by_document=defaultdict(list)
    for row in reports:by_report[row['store'],str(row['closure_date'])[:10]].append(dict(row))
    for row in documents:
        day=date.fromisoformat(str(row['closure_date'])[:10])-timedelta(days=1)
        by_document[row['store'],day.isoformat()].append(dict(row))
    sections=[]
    for store,label in stores.items():
        rows=[];day=last
        while day>=first:
            ds=day.isoformat();rs=by_report[store,ds];docs=by_document[store,ds]
            reported=defaultdict(int)
            for r in rs:
                for line in unpack(r.get('lines_json'),[]):
                    key=channel(line.get('name'))
                    if key is not None and isinstance(line.get('cents'),int):reported[key]+=line['cents']
            delivery_keys=[key for key in ('glovo','deliveroo') if key in reported]
            conflicting_delivery=False
            if delivery_keys:
                delivery_total=sum(reported[key] for key in delivery_keys)
                conflicting_delivery='uncollected' in reported and reported['uncollected']!=delivery_total
                reported['uncollected']=None if conflicting_delivery else delivery_total
            details=unpack(docs[0].get('details_json'),{}) if len(docs)==1 and docs[0].get('digital_id') is not None else {}
            closed=len(docs)==1 and docs[0].get('digital_id') is not None and is_closed_closure(docs[0].get('digital_total'),details)
            reported_activity=any((reported.get(key) or 0)>0 for key in LABELS)
            metrics=[];issues=[]
            from .closure_totals import payment_check
            payment_issue=payment_check(details)
            if payment_issue:issues.append(payment_issue)
            if closed and reported_activity:issues.append('Negozio chiuso nella cassa digitale, ma il report indica incassi: controllare')
            if len(docs)==1 and cents(docs[0].get('digital_total'))==0 and not closed:
                issues.append('Totale digitale a zero ma canali con importi: controllare la scheda')
            if conflicting_delivery:issues.append('Non riscosso esplicito diverso da Glovo + Deliveroo: controllare il report')
            if not rs and docs and not closed:issues.append('Manca il report della chiusura')
            if rs and not docs:issues.append('Manca la chiusura della cassa')
            if len(docs)>1:issues.append(f'{len(docs)} documenti: distinguere copie e turni prima del confronto')
            if len(docs)==1 and docs[0].get('digital_id') is None:
                state=docs[0].get('job_state')
                issues.append('Lettura digitale in corso' if state in ('pending','working') else 'Chiusura presente solo come foto o lettura non disponibile')
            for key in LABELS:
                actual=0 if closed else cents(details.get(key));value=reported.get(key)
                required=True
                difference=value-actual if value is not None and actual is not None and not payment_issue else None
                raw_difference=actual-value if payment_issue and value is not None and actual is not None else None
                metric=dict(key=key,label=LABELS[key],reported=value,actual=actual,difference=difference,raw_difference=raw_difference,required=required)
                metrics.append(metric)
                if rs and value is None and not closed:issues.append(f'{LABELS[key]} non indicati nel report')
                if len(docs)==1 and docs[0].get('digital_id') is not None and required and actual is None:issues.append(f'{LABELS[key]} non leggibili nella scheda digitale')
            missing=sum(-m['difference'] for m in metrics if m['difference'] is not None and m['difference']<0)
            excess=sum(m['difference'] for m in metrics if m['difference'] is not None and m['difference']>0)
            if not rs and not docs:status='Nessun dato'
            elif missing or excess:status='Differenze'
            elif closed and not reported_activity and not issues:status='Chiuso'
            elif issues:status='Da completare'
            else:status='Coincide'
            rows.append(dict(day=ds,till_day=(day+timedelta(days=1)).isoformat(),store=store,reports=rs,documents=docs,
                             metrics=metrics,issues=issues,status=status,closed=closed,payment_issue=payment_issue,
                             adjustments=dict(gross=cents(details.get('gross_sales')),net=cents(details.get('fiscal_net')),voids=cents(details.get('voided_sales')),returns=cents(details.get('returns'))),missing=missing,excess=excess,
                             report_url='/report-chiusura?'+urlencode(dict(store=store,day=ds))))
            day-=timedelta(days=1)
        counts={s:sum(r['status']==s for r in rows) for s in ('Coincide','Chiuso','Differenze','Da completare','Nessun dato')}
        sections.append(dict(store=store,label=label,rows=rows,counts=counts,
                             missing=sum(r['missing'] for r in rows),excess=sum(r['excess'] for r in rows)))
    return sections


def balance(rows):
    """Use exactly the same complete POS+cash days on both sides of the balance."""
    complete=[]
    for row in rows:
        pair={m['key']:m for m in row['metrics'] if m['key'] in ('cash','card')}
        row['balanced']=not bool(row.get('payment_issue')) and bool(row['reports']) and len(row['documents'])==1 and all(
            pair[k]['reported'] is not None and pair[k]['actual'] is not None for k in ('cash','card'))
        row['net_difference']=sum(pair[k]['actual']-pair[k]['reported'] for k in pair) if row['balanced'] else None
        if row['balanced']:complete.append(row)
    result={'complete':len(complete),'excluded':len(rows)-len(complete),'closed':sum(r['closed'] for r in rows)}
    for key in ('card','cash'):
        metrics=[next(m for m in row['metrics'] if m['key']==key) for row in complete]
        actual=sum(m['actual'] for m in metrics);reported=sum(m['reported'] for m in metrics)
        result[key]={'actual':actual,'reported':reported,'difference':actual-reported}
    result['net']={field:sum(result[k][field] for k in ('cash','card')) for field in ('actual','reported','difference')}
    result['scale']=max(1,*(abs(result[k]['difference']) for k in ('cash','card','net')))
    return result


def period(today,start='',end='',mode='days',first_month='',last_month=''):
    try:
        if mode=='months':
            first=date.fromisoformat(first_month+'-01')
            month=date.fromisoformat(last_month+'-01')
            last=month.replace(day=calendar.monthrange(month.year,month.month)[1])
        elif mode=='days':
            first=date.fromisoformat(start) if start else today.replace(day=1)
            last=date.fromisoformat(end) if end else today
        else:raise ValueError()
        if first>last or first.year<2 or last.year>9998 or (last-first).days>3660:raise ValueError()
        return first,last
    except ValueError:raise HTTPException(422,'Seleziona un intervallo valido di giorni o mesi (massimo 10 anni).')


def presentation(sections):
    rows=[row for section in sections for row in section['rows']]
    summary=balance(rows)
    months=[]
    for month in sorted({r['day'][:7] for r in rows},reverse=True):
        monthly=[r for r in rows if r['day'].startswith(month)]
        months.append(dict(month=month,label=month[5:7]+'/'+month[:4],balance=balance(monthly)))
    for section in sections:section['balance']=balance(section['rows'])
    return summary,months


def install(app, api):
    @app.get(ROOT)
    @app.get(ROOT+'/esporta.pdf')
    def index(request:Request,store:str='ALL',start:str='',end:str='',status:str='tutti',mode:str='days',first_month:str='',last_month:str=''):
        user=api['require_login'](request)
        if not user or not api['is_admin'](request):raise HTTPException(403,'Sezione riservata agli admin.')
        stores={key:STORE_LABELS[key] for key in ORDER if key in api['STORES']}
        selected=request.query_params.getlist('store')
        from .store_selection import selected as global_selection
        global_stores=global_selection(request)
        if global_stores and (not selected or selected==['ALL']):selected=list(global_stores)
        if not selected and request.query_params.get('store_selection'):
            raise HTTPException(422,'Seleziona almeno un negozio.')
        if any(key!='ALL' and key not in stores for key in selected):
            raise HTTPException(422,'Negozio non valido.')
        selected_stores=[key for key in stores if not selected or 'ALL' in selected or key in selected]
        if status not in ('tutti','differenze','incompleti','coincidenti','chiusi','senza-dati'):raise HTTPException(422,'Filtro non valido.')
        today=api['_rome_today']()
        first,last=period(today,start,end,mode,first_month,last_month)
        stores={key:stores[key] for key in selected_stores}
        marks=','.join(p() for _ in stores);keys=tuple(stores)
        with connect() as conn:
            cur=conn.cursor()
            reports=cur.execute(f'SELECT id,store,closure_date,lines_json FROM closure_reports WHERE store IN ({marks}) AND closure_date BETWEEN {p()} AND {p()} ORDER BY id',(*keys,first.isoformat(),last.isoformat())).fetchall()
            documents=cur.execute(f'''SELECT c.id,c.store,c.closure_date,d.doc_id AS digital_id,d.amount AS digital_total,t.details_json,j.state AS job_state
                FROM closures c LEFT JOIN digital_documents d ON d.kind='chiusure' AND d.doc_id=c.id AND d.store=c.store
                LEFT JOIN document_details t ON t.kind='chiusure' AND t.doc_id=c.id
                LEFT JOIN document_ai_jobs j ON j.kind='chiusure' AND j.doc_id=c.id AND j.store=c.store
                WHERE c.store IN ({marks}) AND c.closure_date BETWEEN {p()} AND {p()} ORDER BY c.id''',
                (*keys,(first+timedelta(days=1)).isoformat(),(last+timedelta(days=1)).isoformat())).fetchall()
        sections=daily_comparisons(reports,documents,first,last,stores)
        counts={s:sum(section['counts'][s] for section in sections) for s in ('Coincide','Chiuso','Differenze','Da completare','Nessun dato')}
        chosen={'differenze':'Differenze','incompleti':'Da completare','coincidenti':'Coincide','chiusi':'Chiuso','senza-dati':'Nessun dato'}.get(status)
        for section in sections:
            if chosen:section['rows']=[row for row in section['rows'] if row['status']==chosen]
        summary,months=presentation(sections)
        if request.url.path.endswith('/esporta.pdf'):
            from .closure_verification_pdf import make_pdf
            data=make_pdf(sections,summary,months,first,last,status)
            return Response(data,media_type='application/pdf',headers={
                'Content-Disposition':f'attachment; filename="verifica-chiusure-{first}-{last}.pdf"',
                'Cache-Control':'private, no-store'})
        return api['render']('closure_verification.html',request=request,user=user,brand=api['_effective_store'](request,user),
                             sections=sections,counts=counts,start=first.isoformat(),end=last.isoformat(),status=status,store=store,selected_stores=selected_stores,root=ROOT,
                             summary=summary,months=months,mode=mode,first_month=first.isoformat()[:7],last_month=last.isoformat()[:7])
