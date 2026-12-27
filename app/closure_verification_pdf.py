"""Small vector PDF; no browser, photo reading or external chart services."""
import fitz
from .closure_verification import balance

INK=(.12,.18,.25);MUTED=(.40,.45,.50);LINE=(.85,.88,.90)
NEG=(.75,.22,.27);POS=(.05,.48,.36);BG=(.95,.96,.97)


def euros(value,signed=False):
    if value is None:return '-'
    text=f'{abs(value)/100:,.2f}'.replace(',','X').replace('.',',').replace('X','.')
    return ('-' if value<0 else '+' if signed and value>0 else '')+text+' EUR'


def make_pdf(sections,summary,months,first,last,status):
    pdf=fitz.open();page=None;y=0
    interval=first.strftime('%d/%m/%Y')+' - '+last.strftime('%d/%m/%Y')
    def text(x,top,value,size=10,bold=False,color=INK):
        page.insert_text((x,top),str(value),fontsize=size,fontname='hebo' if bold else 'helv',color=color)
    def right(x,top,value,size=9,bold=False,color=INK):
        font='hebo' if bold else 'helv';width=fitz.get_text_length(str(value),fontname=font,fontsize=size)
        text(x-width,top,value,size,bold,color)
    def new_page(title):
        nonlocal page,y
        page=pdf.new_page(width=595,height=842)
        text(36,38,'REBURGER · VERIFICA CHIUSURE',16,True)
        text(36,59,interval,10,color=MUTED)
        text(36,82,title,12,True)
        page.draw_line((36,94),(559,94),color=LINE)
        y=114
    def space(height,title):
        if y+height>794:new_page(title+' · continua')
    def note(message):
        nonlocal y
        # All notes are generated from fixed labels, not document narratives.
        for start in range(0,len(message),100):
            space(16,'Note');text(36,y,message[start:start+100],9,color=MUTED);y+=14
    def chart(b,title):
        nonlocal y
        space(180,title)
        text(36,y,title,12,True);y+=20
        text(36,y,f"{b['complete']} giornate / negozio confrontabili · {b['excluded']} escluse",9,color=MUTED);y+=20
        text(150,y,'Cassa in meno',9,color=MUTED);right(559,y,'Cassa in più',9,color=MUTED);y+=13
        for key,label in [('card','POS / carte'),('cash','Contanti'),('net','POS + contanti')]:
            text(36,y+12,label,10,bold=key=='net')
            page.draw_rect(fitz.Rect(150,y,559,y+20),color=None,fill=BG)
            page.draw_line((354.5,y),(354.5,y+20),color=MUTED,width=.6)
            d=b[key]['difference'];w=195*abs(d)/b['scale']
            if b['complete'] and d:
                left=354.5-w if d<0 else 354.5
                page.draw_rect(fitz.Rect(left,y+4,left+w,y+16),color=None,fill=NEG if d<0 else POS)
            right(559,y-3,euros(d,True) if b['complete'] else '-',9,True,NEG if d<0 else POS)
            y+=38
        y+=4
    def totals(b):
        nonlocal y
        space(102,'Bilanciamento')
        for x,label in [(36,'Canale'),(342,'Cassa'),(449,'Report'),(559,'Differenza')]:
            if x==36:text(x,y,label,9,True)
            else:right(x,y,label,9,True)
        y+=19
        for key,label in [('card','POS / carte'),('cash','Contanti'),('net','Bilanciamento')]:
            text(36,y,label,10,key=='net')
            for x,field in [(342,'actual'),(449,'reported'),(559,'difference')]:
                value=b[key][field] if b['complete'] else None
                right(x,y,euros(value,field=='difference'),10,key=='net',NEG if field=='difference' and (value or 0)<0 else INK)
            y+=21
    new_page('Riepilogo del periodo · filtro: '+status)
    note('DIFFERENZA = CASSA - REPORT. Report del giorno D confrontato con la cassa del giorno D+1.')
    note('Bilanciamento sui soli giorni con POS e contanti presenti su entrambi i lati, senza stime.')
    totals(summary)
    for month in months:chart(month['balance'],month['label']+' · differenze del mese')
    note('Non riscosso = Glovo + Deliveroo: separato dal bilanciamento. I voucher sono esclusi.')
    note('Le differenze indicano dati da controllare, non provano da sole ammanchi di denaro.')
    for section in sections:
        for month in sorted({r['day'][:7] for r in section['rows']}):
            rows=[r for r in section['rows'] if r['day'].startswith(month)]
            b=balance(rows);title=section['label']+' · '+month[5:]+'/'+month[:4]
            new_page(title);chart(b,'Differenze del mese selezionato');totals(b);y+=8
            for key,label in [('card','POS / carte'),('cash','Contanti')]:
                space(65,title);text(36,y,label+' · dettaglio giornaliero',11,True);y+=20
                def heading():
                    nonlocal y
                    for x,t in [(36,'Report / cassa'),(314,'Cassa'),(432,'Report'),(559,'Cassa - report')]:
                        if x==36:text(x,y,t,9,True)
                        else:right(x,y,t,9,True)
                    y+=18
                heading()
                for row in rows:
                    if y+22>788:new_page(title+' · '+label);heading()
                    m=next(m for m in row['metrics'] if m['key']==key)
                    d=m.get('raw_difference') if m['difference'] is None else -m['difference']
                    dt=row['day'][8:]+'/'+row['day'][5:7]+' / '+row['till_day'][8:]+'/'+row['till_day'][5:7]
                    text(36,y,dt+(' *' if not row['balanced'] else ''),9)
                    right(314,y,euros(m['actual']));right(432,y,euros(m['reported']))
                    right(559,y,euros(d,True),9,True,NEG if (d or 0)<0 else POS)
                    page.draw_line((36,y+6),(559,y+6),color=LINE,width=.4);y+=22
                y+=17
            note('* Giornata esclusa dal totale: dati incompleti, coppia non univoca o rettifiche da verificare.')
            if any(row.get('payment_issue') for row in rows):
                note('Differenze delle giornate con rettifiche: provvisorie, sui pagamenti lordi prima di attribuire annulli e resi.')
            for row in rows:
                if not row['balanced']:
                    desc='; '.join(row['issues']) or row['status']
                    note(row['day']+': '+desc)
    for number,p in enumerate(pdf):
        p.insert_text((36,818),'Cassa - report · dati salvati nel gestionale',fontsize=8,color=MUTED)
        p.insert_text((510,818),f'{number+1} / {len(pdf)}',fontsize=8,color=MUTED)
    result=pdf.tobytes(garbage=4,deflate=True);pdf.close();return result
