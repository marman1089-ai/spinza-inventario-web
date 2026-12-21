"""Readable XML invoice copy. Never replace the electronic fiscal original."""
import xml.etree.ElementTree as ET
import base64
import fitz
from .fatture_cloud_xml import LIMIT


def make_pdf(data):
    if len(data)>LIMIT or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise ValueError('XML non supportato.')
    root=ET.fromstring(data)
    for node in root.iter():node.tag=node.tag.rsplit('}',1)[-1]
    bodies=root.findall('FatturaElettronicaBody')
    if root.tag!='FatturaElettronica' or len(bodies)!=1:raise ValueError('Formato XML non supportato per la copia PDF.')
    body=bodies[0]
    for attachment in body.findall('Allegati'):
        if (attachment.findtext('FormatoAttachment') or '').strip().upper()=='PDF':
            try:original=base64.b64decode(''.join((attachment.findtext('Attachment') or '').split()),validate=True)
            except ValueError:continue
            if original.startswith(b'%PDF') and len(original)<=LIMIT:return original
    def text(node,path):return (node.findtext(path) or '').strip() if node is not None else ''
    general=body.find('DatiGenerali/DatiGeneraliDocumento')
    if general is None:raise ValueError('Dati generali della fattura assenti.')
    doc=fitz.open();page=None;y=0
    def clean(value):return str(value or '').replace('\u20ac',' EUR').replace('\u2019',"'").replace('\u2013','-').replace('\u2014','-')
    def new_page():
        nonlocal page,y
        page=doc.new_page(width=595,height=842);y=44
        page.insert_text((40,24),'REBURGER / GESTIONALE - Copia leggibile XML',fontsize=8,color=(.35,.4,.45))
    def write(value,size=10,bold=False):
        nonlocal y
        value=clean(value);font='hebo' if bold else 'helv';lines=[]
        for paragraph in value.split('\n'):
            line=''
            for word in paragraph.split():
                # Bound long unbroken references without dropping characters.
                parts=[word[i:i+70] for i in range(0,len(word),70)] or ['']
                for part in parts:
                    candidate=(line+' '+part).strip()
                    if fitz.get_text_length(candidate,fontname=font,fontsize=size)>510 and line:
                        lines.append(line);line=part
                    else:line=candidate
            lines.append(line)
        for line in lines:
            if page is None or y+size+7>795:new_page()
            page.insert_text((40,y),line,fontname=font,fontsize=size,color=(.1,.15,.22));y+=size+5
        y+=3
    write('FATTURA '+text(general,'Numero'),20,True)
    write('Data: '+(text(general,'Data') or 'non indicata')+' | Tipo: '+text(general,'TipoDocumento'))
    write('Totale documento: '+(text(general,'ImportoTotaleDocumento') or 'non indicato')+' '+text(general,'Divisa'),15,True)
    write('Copia leggibile generata dai dati XML originali. Il documento fiscale originale rimane il file elettronico XML.',8)
    for heading,path in [('FORNITORE','CedentePrestatore'),('CLIENTE','CessionarioCommittente')]:
        node=root.find('FatturaElettronicaHeader/'+path);an=node.find('DatiAnagrafici') if node is not None else None
        write(heading,12,True)
        name=text(an,'Anagrafica/Denominazione') or ' '.join(filter(None,[text(an,'Anagrafica/Nome'),text(an,'Anagrafica/Cognome')]))
        write(name or 'Non indicato')
        vat=text(an,'IdFiscaleIVA/IdPaese')+text(an,'IdFiscaleIVA/IdCodice');cf=text(an,'CodiceFiscale')
        write(' | '.join(filter(None,['P. IVA '+vat if vat else '', 'C.F. '+cf if cf else ''])))
        address=node.find('Sede') if node is not None else None
        write(' '.join(filter(None,[text(address,k) for k in ['Indirizzo','NumeroCivico','CAP','Comune','Provincia','Nazione']])))
    for reason in general.findall('Causale'):
        if reason.text:write('Causale: '+reason.text)
    for node_name,fields in [('DatiRitenuta',['TipoRitenuta','ImportoRitenuta','AliquotaRitenuta','CausalePagamento']),('DatiBollo',['BolloVirtuale','ImportoBollo']),('DatiCassaPrevidenziale',['TipoCassa','AlCassa','ImportoContributoCassa','ImponibileCassa','AliquotaIVA','Ritenuta','Natura']),('ScontoMaggiorazione',['Tipo','Percentuale','Importo'])]:
        for extra in general.findall(node_name):
            write(node_name+': '+' | '.join(key+': '+text(extra,key) for key in fields if text(extra,key)),9)
    if text(general,'Arrotondamento'):write('Arrotondamento: '+text(general,'Arrotondamento'),9)
    write('DETTAGLIO FORNITURE',12,True)
    lines=body.findall('DatiBeniServizi/DettaglioLinee')
    for i,line in enumerate(lines,1):
        write((text(line,'NumeroLinea') or str(i))+'. '+text(line,'Descrizione'),10,True)
        fields=[('Quantita','Qta'),('UnitaMisura','Unita'),('PrezzoUnitario','Prezzo unitario'),('PrezzoTotale','Totale riga'),('AliquotaIVA','IVA %'),('Natura','Natura')]
        write(' | '.join(label+': '+text(line,key) for key,label in fields if text(line,key)),9)
        for discount in line.findall('ScontoMaggiorazione'):
            write('Sconto/maggiorazione: '+' '.join(text(discount,k) for k in ['Tipo','Percentuale','Importo']),9)
    if not lines:write('Nessuna riga di dettaglio presente nel file XML.')
    write('RIEPILOGO IVA',12,True)
    for tax in body.findall('DatiBeniServizi/DatiRiepilogo'):
        write(' | '.join(label+': '+text(tax,key) for key,label in [('AliquotaIVA','IVA %'),('Natura','Natura'),('ImponibileImporto','Imponibile'),('Imposta','Imposta'),('EsigibilitaIVA','Esigibilita')] if text(tax,key)),9)
        if text(tax,'RiferimentoNormativo'):write(text(tax,'RiferimentoNormativo'),9)
    write('CONDIZIONI DI PAGAMENTO',12,True)
    payments=body.findall('DatiPagamento/DettaglioPagamento')
    for pay in payments:
        write(' | '.join(label+': '+text(pay,key) for key,label in [('ModalitaPagamento','Modalita'),('DataScadenzaPagamento','Scadenza'),('ImportoPagamento','Importo'),('Beneficiario','Beneficiario'),('IBAN','IBAN'),('IstitutoFinanziario','Banca')] if text(pay,key)),9)
    if not payments:write('Non indicate nel file XML.')
    write('Le condizioni di pagamento non attestano che la fattura sia stata saldata.',8)
    for ddt in body.findall('DatiGenerali/DatiDDT'):
        write('DDT: '+text(ddt,'NumeroDDT')+' | Data: '+text(ddt,'DataDDT'),9)
    for page_number,pdf_page in enumerate(doc,1):
        pdf_page.insert_text((40,822),f'Copia leggibile XML - pagina {page_number}/{len(doc)}',fontsize=8,color=(.35,.4,.45))
    result=doc.tobytes(garbage=4,deflate=True);doc.close();return result
