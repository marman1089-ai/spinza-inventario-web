import unittest
from unittest.mock import patch
import fitz
import test_fatture_cloud as fixture
from app import fatture_cloud as fic
from app.fatture_cloud_pdf import make_pdf


def xml_invoice(count=1):
    lines=''.join(f'<DettaglioLinee><NumeroLinea>{i}</NumeroLinea><Descrizione>Prodotto numero {i}</Descrizione><Quantita>2</Quantita><UnitaMisura>PZ</UnitaMisura><PrezzoUnitario>5.00</PrezzoUnitario><PrezzoTotale>10.00</PrezzoTotale><AliquotaIVA>22.00</AliquotaIVA></DettaglioLinee>' for i in range(1,count+1))
    return f'''<FatturaElettronica><FatturaElettronicaHeader><CedentePrestatore><DatiAnagrafici><Anagrafica><Denominazione>Fornitore Test</Denominazione></Anagrafica></DatiAnagrafici></CedentePrestatore><CessionarioCommittente><DatiAnagrafici><Anagrafica><Denominazione>Reburger Test</Denominazione></Anagrafica></DatiAnagrafici></CessionarioCommittente></FatturaElettronicaHeader><FatturaElettronicaBody><DatiGenerali><DatiGeneraliDocumento><Numero>42/2026</Numero><Data>2026-09-10</Data><Divisa>EUR</Divisa><ImportoTotaleDocumento>122.00</ImportoTotaleDocumento></DatiGeneraliDocumento></DatiGenerali><DatiBeniServizi>{lines}<DatiRiepilogo><AliquotaIVA>22.00</AliquotaIVA><ImponibileImporto>100.00</ImponibileImporto><Imposta>22.00</Imposta></DatiRiepilogo></DatiBeniServizi><DatiPagamento><DettaglioPagamento><ModalitaPagamento>MP05</ModalitaPagamento><DataScadenzaPagamento>2026-10-10</DataScadenzaPagamento><ImportoPagamento>122.00</ImportoPagamento></DettaglioPagamento></DatiPagamento></FatturaElettronicaBody></FatturaElettronica>'''.encode()


class PdfTests(unittest.TestCase):
    def test_paginated_readable_copy_preserves_lines_tax_dates_and_original_distinction(self):
        data=make_pdf(xml_invoice(200));doc=fitz.open(stream=data,filetype='pdf')
        self.assertGreater(len(doc),1)
        text='\n'.join(page.get_text() for page in doc)
        for value in ['42/2026','Fornitore Test','Reburger Test','2026-09-10','2026-10-10','122.00','Prodotto numero 200','Imponibile: 100.00','Imposta: 22.00','documento fiscale originale','non attestano']:
            self.assertIn(value,text)
        for bad in [b'<!DOCTYPE test><FatturaElettronica/>',b'<wrong/>',b'<FatturaElettronica><FatturaElettronicaBody/><FatturaElettronicaBody/></FatturaElettronica>']:
            with self.assertRaises(ValueError):make_pdf(bad)
    def test_supplier_pdf_embedded_in_xml_is_preserved(self):
        import base64
        original=make_pdf(xml_invoice())
        embedded=xml_invoice().replace(b'</FatturaElettronicaBody>',b'<Allegati><FormatoAttachment>PDF</FormatoAttachment><Attachment>'+base64.b64encode(original)+b'</Attachment></Allegati></FatturaElettronicaBody>')
        self.assertEqual(make_pdf(embedded),original)



class RouteTests(unittest.TestCase):
    setUp=fixture.CloudTests.setUp
    login=fixture.CloudTests.login
    sql=fixture.CloudTests.sql
    insert=fixture.CloudTests.insert
    def test_readonly_admin_pdf_and_existing_pdf_passthrough(self):
        key=self.insert()
        for raw in [xml_invoice(),make_pdf(xml_invoice())]:
            with patch.object(fic,'api',return_value={'data':{'attachment_url':'https://example.amazonaws.com/invoice.xml'}}),patch('app.fatture_cloud_xml.download',return_value=raw):
                result=self.client.get(fic.ROOT+'/pdf',params={'key':key})
                self.assertEqual(result.status_code,200,result.text if result.status_code!=200 else '')
                self.assertTrue(result.content.startswith(b'%PDF'))
                self.assertIn('application/pdf',result.headers['content-type'])
                self.assertIn('no-store',result.headers['cache-control'])
        self.assertEqual(self.sql('SELECT * FROM fic_audit'),[])
        self.assertEqual(self.sql('SELECT review FROM fic_documents')[0]['review'],'review')
        self.login(2)
        self.assertEqual(self.client.get(fic.ROOT+'/pdf',params={'key':key}).status_code,403)
