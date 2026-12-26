"""Move the declared cash share out of Glovo without booking it twice."""
from fastapi import HTTPException


def is_glovo(name):return str(name or '').strip().casefold()=='glovo'


def metadata(lines):
    row=next((line for line in lines if is_glovo(line['name'])),{})
    return int(row.get('glovo_cash_cents') or 0),bool(row.get('glovo_cash_in_cash'))


def split(lines,quota,already_in_cash=False):
    if not quota:return lines
    candidates=[line for line in lines if is_glovo(line['name'])]
    if len(candidates)>1:raise HTTPException(422,'Sono presenti più canali Glovo: usa un unico canale per indicare la quota in contanti.')
    glovo=candidates[0] if candidates else None
    cash=next((line for line in lines if line['name']=='Cash'),None)
    if glovo is None:raise HTTPException(422,'Aggiungi il canale Glovo prima di indicare la quota in contanti.')
    if quota<0 or quota>glovo['cents']:raise HTTPException(422,'La quota Glovo in contanti non può superare il totale Glovo inserito.')
    if already_in_cash and cash['cents']<quota:raise HTTPException(422,'La quota Glovo dichiarata già nel Cash supera il Cash al netto del fondo.')
    glovo['cents']-=quota
    glovo['glovo_cash_cents']=quota
    glovo['glovo_cash_in_cash']=bool(already_in_cash)
    if not already_in_cash:cash['cents']+=quota
    return lines
