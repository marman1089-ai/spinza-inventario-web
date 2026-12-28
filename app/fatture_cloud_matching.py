"""Conservative invoice/payment reconciliation; never infer a transfer from terms."""
import re
from collections import defaultdict
from urllib.parse import urlencode


def same_supplier(supplier, description, vat=''):
    from .fatture_cloud import norm, vat_id
    ignored={'srl','srls','spa','sas','snc','soc','societa','agricola','italia','soccoop','della','delle','dello','sede','secondaria'}
    def words(value):
        return {norm(w) for w in re.findall(r'[^\W_]+',str(value),re.UNICODE) if len(norm(w))>=3 and norm(w) not in ignored}
    supplier_words=words(supplier);common=supplier_words&words(description)
    return bool(supplier_words and supplier_words<=common and (len(common)>=2 or any(len(w)>=4 for w in common))) or bool(vat_id(vat) and len(vat_id(vat))>=8 and vat_id(vat) in norm(description))


def invoice_reference(number, description):
    # Match the entire reference, not "12" inside an amount, date or another invoice.
    parts=re.findall(r'[A-Za-z0-9]+',str(number))
    if not parts:return False
    pattern=r'(?<![A-Za-z0-9])'+r'[\W_]*'.join(re.escape(p) for p in parts)+r'(?![A-Za-z0-9])'
    if sum(map(len,parts))<4:
        pattern=r'\b(?:fattura|fatt\.?|invoice)\s*(?:n[.°º]?|numero|nr\.?)\s*'+pattern
    return bool(re.search(pattern,str(description),re.I))


def scopes(cur):
    result=defaultdict(set)
    for r in cur.execute('SELECT company_id,store FROM fic_company_stores').fetchall():result[r['company_id']].add(r['store'])
    for r in cur.execute('SELECT id,default_store FROM fic_companies').fetchall():
        if r['default_store']:result[r['id']].add(r['default_store'])
    return result


def allowed_stores(row, company_stores):
    return set(company_stores.get(row['company_id'],())) or ({row['store']} if row.get('store') else set())


def payment_aliases(cur):
    return {r['source_key']:'uscita:'+str(r['expense_id']) for r in cur.execute('SELECT source_key,expense_id FROM expense_program_postings WHERE expense_id IS NOT NULL').fetchall()}


def reconcile(cur, expenses, username='Sincronizzazione automatica'):
    """Link only an unambiguous exact invoice reference, supplier, amount and company."""
    from . import fatture_cloud as fic
    if fic.using_postgres():cur.execute('SELECT pg_advisory_xact_lock(hashtext(%s))',('fic-document-actions',))
    docs=[dict(r) for r in cur.execute('SELECT * FROM fic_documents ORDER BY key').fetchall()]
    company_stores=scopes(cur);aliases=payment_aliases(cur);targets={r['key']:r for r in expenses if r['status'] in ('paid','open')}
    claimed=defaultdict(set)
    for row in docs:
        if row['review']=='linked' and aliases.get(row['target_key'],row['target_key']) in targets:claimed[aliases.get(row['target_key'],row['target_key'])].add(fic.strong_id(row))
    linked=[]
    # Gather all proposals first: iteration order must never choose between invoices.
    proposals=defaultdict(list)
    for row in docs:
        if row['review'] in ('ignored','linked') or fic.load(row['local_payments'],[]):continue
        identity=fic.strong_id(row)
        if not identity or row['currency']!='EUR' or row['amount_cents'] is None or row['amount_cents']<=0:continue
        stores=allowed_stores(row,company_stores)
        matches=[e for e in targets.values() if e['store'] in stores and e['amount']==row['amount_cents']
                 and (fic.effective(row)['state']!='paid' or e['status']=='paid')
                 and invoice_reference(row['number'],e['description']) and same_supplier(row['supplier'],e['description'],row['vat'])
                 and (e['status']!='paid' or fic.day(e['day']) and row['doc_date']<=e['day']<=fic.today().isoformat())]
        if len(matches)==1:proposals[matches[0]['key']].append(row)
    def link(row,key,store,reason):
        before=dict(row)
        row.update(review='linked',target_key=key,store=store)
        cur.execute(f'UPDATE fic_documents SET review={fic.p()},target_key={fic.p()},store={fic.p()},version=version+1 WHERE key={fic.p()} AND version={fic.p()}',('linked',key,store,row['key'],before['version']))
        if cur.rowcount!=1:return
        cur.execute(f'INSERT INTO fic_audit VALUES({",".join(fic.p() for _ in range(7))})',(fic.secrets.token_urlsafe(24),row['key'],username,'auto_link',fic.dump(before),fic.dump(dict(row,match_reason=reason)),fic.now()))
        linked.append(dict(key=row['key'],target=key,status=targets[key]['status'] if key in targets else 'invoice'))
    for key,rows in proposals.items():
        identities={fic.strong_id(r) for r in rows}|claimed[key]
        if len(identities)!=1 or None in identities:continue
        for row in rows:link(row,key,targets[key]['store'],'Azienda, fornitore, numero fattura e importo corrispondenti; unica spesa compatibile')
    # Registered and incoming copies may share one confirmed accounting owner.
    groups=defaultdict(list)
    for row in docs:
        identity=fic.strong_id(row)
        if identity and row['currency']=='EUR' and row['amount_cents'] is not None:groups[(identity,row['amount_cents'])].append(row)
    for group in groups.values():
        owners=[r for r in group if r['review']=='confirmed' and not r['target_key'] or r['review']=='linked' and r['target_key'] in targets]
        if not owners:continue
        owner=min(owners,key=lambda r:(r['review']!='linked',r['source']!='registered',r['key']))
        key=owner['target_key'] or owner['key']
        for row in group:
            if row['key']==owner['key'] or row['review'] in ('ignored','linked','confirmed') or fic.load(row['local_payments'],[]):continue
            owner_paid=targets[key]['status']=='paid' if key in targets else fic.effective(owner)['state']=='paid'
            if fic.effective(row)['state']=='paid' and not owner_paid:continue
            link(row,key,owner['store'],'Copia della stessa fattura con azienda, fornitore, numero, data e importo identici')
    return linked


def resolve(documents, expenses, aliases=None):
    """Read live payment status from the single accounting owner, including reversals."""
    from . import fatture_cloud as fic
    bykey={r['key']:dict(r) for r in documents};ledger={r['key']:r for r in expenses};memo={}
    for key,target in (aliases or {}).items():
        if target in ledger:ledger[key]=ledger[target]
    def one(key,trail=()):
        if key in memo:return memo[key]
        row=dict(bykey[key]);row.update(fic.effective(row));row.update(linked_entry=None,broken_link=False,payment_owner=key)
        if row['review']=='linked':
            target=row['target_key'];entry=ledger.get(target)
            if target in bykey and target not in trail+(key,) and bykey[target]['company_id']==row['company_id'] and bykey[target]['review'] in ('confirmed','linked'):
                main=one(target,trail+(key,))
                if not main['broken_link'] and main['amount_cents']==row['amount_cents'] and main['currency']==row['currency']:
                    for field in ('state','state_label','paid','paid_cents','remaining','due','payment_owner'):row[field]=main[field]
                    row['linked_entry']=dict(key=target,description=main['supplier']+' · fattura '+main['number'],url=fic.ROOT+'?document='+target,status=main['state'],day=main['doc_date'])
                else:row['broken_link']=True
            elif entry and entry['status'] in ('paid','open') and row['currency']=='EUR' and entry['amount']==row['amount_cents'] and (entry['status']!='paid' or fic.day(entry['day']) and entry['day']<=fic.today().isoformat()):
                paid=entry['status']=='paid';row.update(state=entry['status'],state_label=fic.STATES[entry['status']],paid_cents=row['amount_cents'] if paid else 0,remaining=0 if paid else row['amount_cents'],payment_owner=entry['key'])
                row['paid']=[dict(amount=entry['amount'],paid=entry['day'],method=entry.get('method') or 'Registrato nel gestionale')] if paid else []
                if not paid:row['due']=entry['day'] or row['due']
                row['linked_entry']=dict(entry)
                row['local_entries']=[]
            else:row['broken_link']=True
            if row['broken_link']:row.update(state='unknown',state_label='Collegamento da verificare')
        entry=row['linked_entry']
        row['payment_url']=(entry['url']+('&' if '?' in entry['url'] else '?')+urlencode(dict(tab='payments',q=entry['description']))) if entry and not entry['key'].startswith('fic:') else fic.ROOT+'?document='+(entry['key'] if entry else row['key'])+'#fc-payment'
        memo[key]=row;return row
    result=[one(k) for k in bykey]
    groups=defaultdict(list)
    for row in result:
        identity=fic.strong_id(row)
        if identity and row['review']!='ignored':groups[(identity,row['amount_cents'],row['currency'])].append(row)
    for group in groups.values():
        primary=min(group,key=lambda r:(r['broken_link'],r['state']!='paid',r['review'] not in ('confirmed','linked'),r['source']!='registered',r['key']))
        for row in group:row.update(duplicate_of=primary['key'] if row['key']!=primary['key'] else '',source_count=len(group))
    for row in result:row.setdefault('duplicate_of','');row.setdefault('source_count',1)
    return result
