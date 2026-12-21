# Fatture ricevute (solo admin)

Entrata: Spese e pagamenti → Fatture ricevute (`/admin/fatture-in-cloud`).
È un'integrazione con Fatture in Cloud, non un accesso SPID diretto ad Agenzia Entrate.

## Configurazione

- App privata OAuth 2.0 in Fatture in Cloud, con gli account autorizzati nella whitelist.
- Redirect esatto: `https://spinza-inventario-web.onrender.com/admin/fatture-in-cloud/callback`.
- Variabili server: `FIC_CLIENT_ID`, `FIC_CLIENT_SECRET`, `SESSION_SECRET` stabile e riservato.
- Non inserire chiavi nel repository, nei form o nei log. Un secret condiviso va sostituito.
- Premere **Collega Fatture in Cloud**, autorizzare il solo scope `received_documents:r`.
- Scegliere aziende, data iniziale e, se opportuno, negozio predefinito; abilitare l'importazione.
  Per Reburger a due negozi è preferibile assegnare i documenti singolarmente.

Il server conserva i token cifrati con Fernet nel database persistente; la chiave è derivata
con separazione di dominio dal segreto di sessione. Cambiare SESSION_SECRET richiede di
ricollegare l'account. Il consenso OAuth usa state monouso nel database, scadenza e PKCE.
Non vengono inviati token al browser né accettati callback senza sessione admin.
Il nonce OAuth è mantenuto anche in un cookie dedicato Secure/HttpOnly/SameSite=Lax,
con durata di 10 minuti: le risposte ritardate della presenza non possono cancellarlo.
Il nonce resta vincolato all’admin, monouso e verificato nel database; il cookie è
rimosso al ritorno del consenso. Le autorizzazioni già avviate vanno ripetute da Collega.

## Importazione e contabilità

Il worker aggiorna ogni sei ore le aziende esplicitamente abilitate; **Aggiorna ora** accoda
un aggiornamento entro 30 secondi. Nessun OCR, nessuna chiamata AI, nessun invio bancario.
Si leggono fatture e note di credito registrate, oltre ai documenti in ingresso agyo/mail/browser.
La data iniziale riguarda la data del documento. I metadati XML strutturati sono letti senza AI
quando il servizio fornisce un allegato XML accessibile su domini del servizio supportati;
allegati non leggibili o firme/contenitori non supportati restano da verificare. Non si presume
un pagamento dai termini XML. URL firmati e file originali non sono archiviati come asset pubblici:
**Apri originale** richiede un admin e recupera un URL temporaneo dalla fonte.

Identificativo stabile azienda/origine/ID remoto, paginazione e upsert evitano duplicazioni tra
aggiornamenti. Le transizioni da ingresso a registrata sono segnalate come possibili corrispondenze;
non si cancellano documenti automaticamente. Identità forte: azienda, P. IVA/fornitore, numero e data.
Un'identità già confermata non può essere approvata una seconda volta; si collega alla principale.
Le corrispondenze deboli richiedono controllo umano. Anche le spese precedenti sono ricercabili.

- **Da verificare**: metadati visibili nell'archivio unico, senza nuovi importi pagati.
- **Confermata**: negozio, stato e importi verificati; pagamenti e residuo nell'archivio comune.
- **Collegata**: una spesa esistente mantiene il pagamento, con provenienza alla fattura.
- **Esclusa**: documento conservato, escluso dai totali.

Pagamenti in date diverse restano distinti. Lo stato pagato della fonte richiede anche data e
importo leggibili; i pagamenti sconosciuti non diventano automaticamente debiti. L'admin può
dichiarare la spesa ancora da pagare o registrare importi realmente saldati, entro il residuo,
con data effettiva. Le registrazioni manuali sono correggibili, con audit e versionamento.
La classificazione non esegue bonifici, non cambia Fatture in Cloud e non tocca il saldo cash.
Le spese approvate entrano nell'archivio e nella dashboard generale attraverso il servizio
finanziario comune; il programma storico mantiene le sue regole e i suoi movimenti.

Scollegare ferma la sincronizzazione e rimuove i token locali; i documenti già importati restano.
Per revocare anche il consenso remoto usare le applicazioni collegate di Fatture in Cloud.
Errori di licenza, permessi, rate limit o rete sono esposti nella scheda dell'azienda; nessun
messaggio di errore contiene risposte API, credenziali o URL firmati. Nessun importo mancante
viene stimato e nessuna assenza nell'ultima risposta cancella i documenti precedenti.

## Azienda con più negozi

In Aziende e sincronizzazione si selezionano i negozi appartenenti all’azienda.
Le fatture senza attribuzione specifica sono visibili in ognuno di quei negozi,
con un solo ID documento e nessuna duplicazione nella vista complessiva.
L’attribuzione del costo resta distinta: selezionare due negozi non suddivide
né duplica automaticamente il pagamento nei totali dei due locali.

## Lettura dei documenti

Visualizza PDF apre l’allegato PDF, se fornito, oppure il PDF allegato dentro
l’XML. In assenza di PDF del fornitore genera una copia leggibile dei dati XML,
esplicitamente distinta dal documento fiscale elettronico originale.
L’XML rimane scaricabile da Apri originale. Accesso riservato agli admin;
nessun OCR, nessun credito AI e nessuna modifica a pagamenti o scadenze.

La ricerca duplicati della pagina usa indici calcolati sui dati correnti;
i controlli di conferma rimangono invariati. Le copie del programma spese
sono lette in memoria e i byte sono riutilizzati solo dopo aver verificato
la revisione autorevole sul database. Nessuna cache di sessioni o permessi.
