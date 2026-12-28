"""Optional structured XML metadata, with no OCR or AI. Never infer payment from XML terms."""
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

LIMIT=8*1024*1024

def allowed(url):
    p=urlsplit(url);host=(p.hostname or '').lower()
    return p.scheme=='https' and not p.username and not p.password and any(host==d or host.endswith('.'+d) for d in ('fattureincloud.it','amazonaws.com'))

class RestrictedRedirects(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not allowed(newurl):raise ValueError('Dominio allegato non supportato')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def parse(data):
    if len(data)>LIMIT or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():return None
    try:root=ET.fromstring(data)
    except (ET.ParseError,ValueError):return None
    for el in root.iter():el.tag=el.tag.rsplit('}',1)[-1]
    bodies=root.findall('FatturaElettronicaBody')
    if root.tag!='FatturaElettronica' or len(bodies)!=1:return None
    def value(node,path):return (node.findtext(path) or '').strip()
    supplier=root.find('FatturaElettronicaHeader/CedentePrestatore/DatiAnagrafici')
    body=bodies[0];general=body.find('DatiGenerali/DatiGeneraliDocumento')
    if general is None:return None
    result=dict(invoice_number=value(general,'Numero'),emission_date=value(general,'Data'),
        amount_gross=value(general,'ImportoTotaleDocumento') or None,currency={'id':value(general,'Divisa')})
    if supplier is not None:
        name=value(supplier,'Anagrafica/Denominazione') or ' '.join(filter(None,[value(supplier,'Anagrafica/Nome'),value(supplier,'Anagrafica/Cognome')]))
        vat=value(supplier,'IdFiscaleIVA/IdPaese')+value(supplier,'IdFiscaleIVA/IdCodice')
        result['entity']=dict(name=name,vat_number=vat)
    result['payments_list']=[dict(amount=value(item,'ImportoPagamento') or None,due_date=value(item,'DataScadenzaPagamento')) for item in body.findall('DatiPagamento/DettaglioPagamento')]
    result['payment_details']=[dict(amount=value(item,'ImportoPagamento'),due=value(item,'DataScadenzaPagamento'),iban=value(item,'IBAN'),beneficiary=value(item,'Beneficiario'),method=value(item,'ModalitaPagamento'),bank=value(item,'IstitutoFinanziario')) for item in body.findall('DatiPagamento/DettaglioPagamento')]
    result['items_list']=[dict(name=value(item,'Descrizione'),qty=value(item,'Quantita') or None,net_price=value(item,'PrezzoUnitario') or None) for item in body.findall('DatiBeniServizi/DettaglioLinee')[:300]]
    return result

def download(url):
    if not allowed(url):raise ValueError('Dominio allegato non supportato.')
    opener=build_opener(RestrictedRedirects())
    with opener.open(Request(url,headers={'User-Agent':'Reburger-gestionale/1.0'}),timeout=15) as response:data=response.read(LIMIT+1)
    if len(data)>LIMIT:raise ValueError('Allegato troppo grande per la copia PDF.')
    return data


def retrieve(url):
    try:return parse(download(url))
    except Exception:return None  # The API metadata stays available; no URLs or signed tokens in logs.
