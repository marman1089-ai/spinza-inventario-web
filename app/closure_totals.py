"""Normalize only explicitly identified closure totals; never guess the annulment channel."""
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP

def cents(value,signed=False):
    if value is None or isinstance(value,bool):return None
    try:
        value=Decimal(str(value))
        if not value.is_finite() or (value<0 and not signed):return None
        return int((value*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
    except (InvalidOperation,ValueError,TypeError):return None

def normalize(result):
    result=dict(result)
    net=cents(result.get('fiscal_net'),signed=True);gross=cents(result.get('gross_sales'))
    voids=cents(result.get('voided_sales'),signed=True);returns=cents(result.get('returns'),signed=True)
    if voids is not None:voids=abs(voids);result['voided_sales']=voids/100
    if returns is not None:returns=abs(returns);result['returns']=returns/100
    if net is not None:
        result['amount']=net/100
    elif result.get('totals_basis')=='gross' and gross is not None and (voids is not None or returns is not None):
        computed=gross-(voids or 0)-(returns or 0)
        if computed>=0:result['amount']=computed/100;result['fiscal_net']=computed/100
        else:
            warnings=list(result.get('warnings') or [])
            warnings.append('Annulli o resi superiori alle vendite: verificare il totale.')
            result['warnings']=warnings;result['amount']=None
    fiscal_card=cents(result.get('card_fiscal'),signed=True)
    if fiscal_card is not None and result.get('card_basis')!='manual':result['card']=fiscal_card/100
    card=cents(result.get('card'),signed=True);card_net=cents(result.get('card_net'),signed=True)
    if card_net is not None and result.get('card_basis')!='manual':
        cash=cents(result.get('cash'),signed=True)
        other=sum(cents(result.get(k),signed=True) or 0 for k in ('tickets','uncollected'))
        net=cents(result.get('fiscal_net'),signed=True)
        # POS is a separate source. Use it as the net card value only when it
        # reconciles the complete fiscal net, not merely because it says CHIUSURA.
        if card is None or card==card_net or (net is not None and cash is not None and cash+other+card_net==net):
            result['card']=card_net/100;result['card_basis']='pos_reconciled' if net is not None and cash is not None and cash+other+card_net==net else 'pos_only'
        else:
            result['card_basis']='fiscal'
            warnings=list(result.get('warnings') or [])
            note='Totale terminale POS diverso dalla cassa: conservati separatamente, senza spostare importi sui contanti.'
            if note not in warnings:warnings.append(note)
            result['warnings']=warnings
    issue=payment_check(result)
    result['payments_comparable']=None if issue is None else not bool(issue)
    if issue:
        warnings=list(result.get('warnings') or [])
        if issue not in warnings:warnings.append(issue)
        result['warnings']=warnings
    # No subtraction from Cash/POS/Ticket without evidence of the affected payment method.
    return result


def payment_check(result):
    """Reconcile only an explicit fiscal net; missing channels are not invented."""
    net=cents(result.get('fiscal_net'),signed=True)
    cash=cents(result.get('cash'),signed=True);card=cents(result.get('card'),signed=True)
    if net is None or cash is None or card is None:return None
    payments=cash+card+sum(cents(result.get(k),signed=True) or 0 for k in ('tickets','uncollected'))
    if payments==net:return ''
    gross=cents(result.get('gross_sales'),signed=True)
    adjustments=(cents(result.get('voided_sales'),signed=True) or 0)+(cents(result.get('returns'),signed=True) or 0)
    if gross is not None and payments==gross and adjustments and gross!=net:
        return 'Pagamenti stampati lordi: annulli/resi non attribuiti ai singoli canali. Confronto sospeso fino alla verifica.'
    return 'Pagamenti e corrispettivo netto non coincidono: verificare i canali prima del confronto.'
