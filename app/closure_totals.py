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
    card_net=cents(result.get('card_net'),signed=True)
    if card_net is not None:result['card']=card_net/100
    # No subtraction from Cash/POS/Ticket without evidence of the affected payment method.
    return result
