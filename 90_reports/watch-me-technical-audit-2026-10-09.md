# watch.me: audit tecnico severo

Data: 2026-10-09. Versione esaminata: working tree locale sul branch
`codex/seed-endpoint-layout`, non soltanto l'ultimo commit.

## Risultato

**La raccolta contiene dati reali, ma l'app non e' ancora affidabile come unico
sistema di network monitoring.** E' utilizzabile per esplorazione e diagnostica
assistita, verificando i risultati importanti sugli apparati. Non considererei
ancora definitive le conferme topologiche, le velocita' attribuite agli endpoint,
le risoluzioni automatiche degli allarmi o gli indicatori di freschezza.

Il problema principale non e' la mancanza di funzioni: alcune elaborazioni
trasformano dati mancanti, indiretti o vecchi in informazioni apparentemente
certe. Aggiungere altre schermate prima di correggerle aumenterebbe il rischio.

P1 = correggere prima di affidarsi all'app per decisioni operative.
P2 = limite significativo da correggere prima di un esercizio continuativo.
Non sono state rilevate prove di un incidente di sicurezza o di una perdita
gia' avvenuta nel database operativo.

## Metodo e limiti

- Esaminati raccolta SNMP/SMC, normalizzazione, topologia, polling/supervisione,
  database, allarmi, storici, backup, API, frontend, script e test.
- Eseguiti test Python e JavaScript gia' presenti, senza installare dipendenze.
- Riprodotti i difetti principali con oggetti in memoria e database temporanei.
- Interrogati direttamente via SNMP, in sola lettura, `.100`, `.155` e `.160`.
- Letti snapshot, stato dei poll e timestamp del database operativo.
- Non effettuati stress test, modifiche agli switch, restore del database reale,
  fault injection sul server attivo, aggiornamenti o modifiche al codice.
- Non e' un penetration test, una certificazione multi-vendor o una prova di
  esercizio continuativo. Non e' stata verificata ogni connessione con un
  inventario fisico indipendente o una cattura completa del traffico.

I test esistenti risultano verdi: **132 test Python e 38 test JavaScript**.
Le riproduzioni aggiuntive dimostrano che questa copertura non e' sufficiente
a garantire la correttezza del dato e della gestione dei guasti.

## Riscontro sulla LAN reale

Alle 09:21 UTC circa, le letture indipendenti hanno restituito:

| Host | Nome SNMP | Porta verificata | Stato | Riscontro |
| --- | --- | --- | --- | --- |
| 192.168.100.100 | S3950_TLST_Sternpunkt | eth-0-1 | up | Nome e stato coerenti; contatori successivi a quelli in cache |
| 192.168.100.155 | S3900_VX2_Case_A | GigaEthernet0/1 | up | Nome e stato coerenti; contatori coerenti con la cache |
| 192.168.100.160 | S3900_VX2_Case_B | GigaEthernet0/2 | up | Nome e stato coerenti; contatori successivi a quelli in cache |

Per esempio, su `.100` il contatore output letto direttamente era
57.629.325.440 byte, contro 57.629.302.107 byte nell'inventario appena letto.
Questo conferma la provenienza reale dei contatori, non l'esattezza di ogni
velocita' derivata o di ogni collegamento rappresentato.

Durante l'audit sono stati osservati cicli recenti conclusi con 14/14 fonti
riuscite. Nello stesso periodo il database continuava a ricevere campioni,
mentre `latest_data` nell'API dichiarava dati vecchi di circa 22 minuti.
Questa discrepanza e' riprodotta e spiegata in A07: non prova che il polling
reale fosse fermo.

## Criticita' principali

### A01 - P1: perdita di aggiornamenti tra API e poller

Riferimenti: `watch_me/storage.py:426`, `watch_me/storage.py:431`,
`watch_me/main.py:241`.

Ogni salvataggio sostituisce lo snapshot e numerose tabelle complete. Due processi
possono quindi scrivere versioni diverse dello stesso stato. La transazione
SQLite protegge la singola scrittura, non gli aggiornamenti persi tra lettura e
scrittura. L'importazione di un seed legge lo stato prima di attendere la rete
e lo salva dopo, senza rileggere gli aggiornamenti intervenuti.

**Riproduzione:** due istanze leggono lo stesso DB; la prima salva un nome
associato a MAC; la seconda aggiunge un evento usando la propria copia vecchia.
Il nome appena salvato scompare. Analogo rischio per layout, configurazioni,
inventario e stato degli allarmi.

Correzione minima: scritture per entita' e proprieta' di scrittura esplicita;
revisioni/CAS dove serve, senza sostituire tutto il database a ogni modifica.
Gate: test concorrente che conservi entrambe le modifiche, anche durante import
e cancellazione di una fonte.

### A02 - P1: prove topologiche inventate nella conferma reciproca

Riferimento: `watch_me/state.py:2720`.

La presenza di due archi inversi tra gli stessi device basta per assegnare
`LLDP both sides`: non viene richiesto che entrambi provengano da LLDP, ne'
che le coppie di porte corrispondano.

**Riproduzione:** due osservazioni `MAC table BRIDGE-MIB`, con porte discordanti,
diventano `confirmed`, `LLDP both sides`, confidenza 100 e collegamento diretto.
Si crea quindi una certezza che le osservazioni originali non contenevano.

Gate: solo evidenze LLDP realmente reciproche e compatibili possono avere
quella classificazione; FDB, management e port-description devono mantenere
la propria natura anche dopo deduplica e matching.

### A03 - P1: un poll senza misure viene considerato riuscito

Riferimenti: `watch_me/snmp_live.py:760`, `watch_me/state.py:1274`,
`watch_me/state.py:1441`, `watch_me/polling.py:294`.

Tabelle metriche vuote non generano necessariamente un errore. Anche con zero
interfacce aggiornate il device viene marcato up, gli errori azzerati e il poll
conteggiato come successo. I valori precedenti possono restare nell'inventario
ed essere registrati con un timestamp nuovo e qualita' `ok`.

**Riproduzione:** raccolta vuota, zero interfacce aggiornate, device up e vecchia
velocita' ancora presente. I campi mancanti vengono inoltre spesso convertiti
in zero dal parser, anziche' restare sconosciuti.

Gate: validazione delle misure obbligatorie, esito partial/no-data separato da
success, timestamp della vera osservazione e campioni mancanti non ristampati.

### A04 - P1: allarmi risolti automaticamente senza prova del recupero

Riferimenti: `watch_me/state.py:1307`, `watch_me/state.py:2754`,
`watch_me/state.py:2811`.

Un timeout SNMP cambia lo stato delle interfacce in unknown. Il generatore non
rigenera l'allarme port-down per unknown e la sincronizzazione interpreta
l'assenza dell'allarme come condizione recuperata.

**Riproduzione:** porta admin up / oper down con allarme attivo; primo timeout;
allarme port-down trasformato in resolved. Il sistema ha perso osservabilita',
non ha osservato una riparazione.

Gate: mantenere il problema precedente come non verificabile/stale; risolvere
soltanto dopo una nuova misura valida che provi il recupero.

### A05 - P1: calcolo delle velocita' incompleto

Riferimenti: `watch_me/snmp_live.py:33`, `watch_me/snmp_live.py:775`,
`watch_me/snmp_live.py:845`, `watch_me/state.py:1324`.

Non vengono acquisiti uptime/discontinuita' per validare i delta. Non vengono
conservati tipo e larghezza del contatore. Il poll rapido usa un fallback
Counter32, mentre l'inventario completo usa HC e puo' sostituire un contatore
assente con zero. Il tempo del delta e' quello dell'importazione del batch,
non quello della lettura di ciascuna misura.

**Riproduzione condizionale, non osservata sui tre switch verificati:** con
contatori a 32 bit, un passaggio dell'inventario attraverso zero produce
133.333.600 bit/s invece dei 267 bit/s corrispondenti al delta reale di prova.
Reboot, reset, wrap e cambio di profilo non hanno una gestione sufficientemente
esplicita. Un contatore diminuito viene scartato, ma questo non copre tutti i
casi di discontinuita'.

[RFC 2863](https://www.rfc-editor.org/rfc/rfc2863.html) richiede controlli
su `ifCounterDiscontinuityTime` e `sysUpTime` quando si calcolano differenze
tra contatori successivi. Gate: test su Counter32/64, reset/reboot, OID assente,
profilo cambiato e tempi di raccolta differenti; nessun picco artificiale.

### A06 - P1: traffico aggregato attribuito ai singoli endpoint

Riferimenti: `watch_me/state.py:1387`, `watch_me/state.py:1420`,
`watch_me/state.py:720`.

La propagazione copia tutto il traffico della porta su ciascun endpoint
associato, anche quando la porta e' condivisa. Vengono copiati anche errori e
discards della porta. La scheda monitor segnala la stima/shared port: questa
avvertenza e' positiva, ma gli storici non mantengono un'informazione equivalente
di provenienza e registrano questi valori come campioni `ok`.

**Riproduzione:** due endpoint su una porta da 200 Mbit/s output ricevono
entrambi 200 Mbit/s input, con storico `ok`. Non sono due misure individuali.

Gate: mostrare l'aggregato a livello di porta/segmento; se manca una misura
per-device, non presentare il valore aggregato come velocita' individuale.
Conservare source, binding, stima e qualita' anche nella serie storica.

### A07 - P1: indicatore di freschezza incoerente con il database

Riferimenti: `watch_me/storage.py:345`, `watch_me/state.py:456`,
`watch_me/state.py:570`, `watch_me/main.py:131`.

Lo snapshot rilegge l'inventario ma non la history. La cache storica gia'
caricata nell'API rimane vecchia e viene usata per calcolare latest data.
Aprire uno storico forza una lettura diversa: la freschezza puo' dipendere
quindi dalle schermate visitate, non soltanto dall'attivita' del poller.

**Riproduzione:** un writer aggiunge un campione nuovo; il reader con reload
normale mantiene il vecchio; reload con include_history=True legge il nuovo.
**Riscontro live:** timestamp piu' recente DB 1791537668.984163, timestamp
latest data API 1791536361.893934; il secondo risultava vecchio di 1335 secondi.

Gate: query di freschezza autorevole per fonte/target, indipendente dalla cache
di presentazione, con visibilita' separata delle interfacce stale.

### A08 - P1: identita' dei device non sufficientemente stabile

Riferimenti: `watch_me/state.py:2373`, `watch_me/state.py:2422`,
`watch_me/snmp_live.py:475`.

Il matching puo' scegliere il nome prima di controllare hardware/chassis.
L'ID di un seed deriva da host, sysName e sysObjectID: modificare questi dati
puo' cambiare identita' e ID delle interfacce, scollegando lo storico.

**Riproduzione:** due apparati con lo stesso nome e chassis diversi vengono
abbinati dal matching esistente. Non e' stato dimostrato che questa collisione
sia presente nell'inventario operativo attuale.

Gate: ID persistente interno, identita' hardware con gestione dei conflitti,
nomi come alias e test su rename, cambio IP, nomi duplicati e sostituzione hardware.

### A09 - P1: supervisione del processo diversa dalla supervisione del lavoro

Riferimenti: `watch_me/poller.py:38`, `watch_me/polling.py:254`,
`watch_me/state.py:539`, `watch_me/snmp_live.py:406`.

Il nuovo avvio automatico e il restart dopo uscita del processo sono utili.
Tuttavia, un heartbeat continua mentre il poll attende la rete, e un run
running viene considerato healthy senza un limite di durata. Le raccolte
obbligatorie non hanno un deadline complessivo paragonabile a quello delle
tabelle opzionali. Tutti i risultati del batch vengono attesi prima di importarli.

**Riproduzione della classificazione:** heartbeat fresco e run running da due
ore danno poll health ok. Non e' stato osservato un blocco di due ore sul live.

Gate: timeout per raccolta/ciclo, aggiornamenti indipendenti per fonte,
watchdog sull'ultimo progresso utile, non soltanto su PID e heartbeat.

### A10 - P1: backup a caldo non affidabile

Riferimenti: `watch_me/backup.py:43`, `watch_me/backup.py:136`.

Il backup copia soltanto il file SQLite principale. Con WAL attivo possono
esistere transazioni gia' committate non ancora trasferite a quel file.

**Riproduzione:** database temporaneo WAL, tabella e riga committate, connessione
ancora aperta, backup e restore in altra directory. La tabella ripristinata
non esiste. Un backup dopo chiusura corretta di tutte le connessioni e' un caso
diverso, non coperto da questa dimostrazione negativa.

La [documentazione WAL di SQLite](https://www.sqlite.org/wal.html) descrive
questo rischio; l'[Online Backup API](https://www.sqlite.org/backup.html)
fornisce una modalita' per copiare un database attivo in modo consistente.
Gate: backup transazionale, controllo integrita', restore offline in ambiente
isolato e verifica di righe/credenziali/storici contro lo stato sorgente.

### A11 - P1: i dati demo possono entrare nell'inventario live

Riferimenti: `watch_me/state.py:70`, `watch_me/state.py:1129`.

Lo stato iniziale contiene cinque device fittizi con contatori/velocita'
preimpostati. Importare il primo seed cambia mode in live ma conserva i device
gia' presenti, senza separare o svuotare automaticamente l'inventario demo.

**Riproduzione:** primo import reale; mode live; core-01, agg-01, edge-01,
edge-02 e pending-01 ancora presenti. Questi ID non erano presenti nello
snapshot operativo controllato durante l'audit: non sto dichiarando che
l'inventario attuale contenga quei fixture.

Gate: demo esplicita e separata; database nuovo vuoto in esercizio; nessun
fixture dopo un'importazione live e nessun fallback silenzioso a dati demo.

## Altri difetti e limiti

### A12 - P2: storico graficamente ambiguo e incompleto

Riferimenti: `web/app.js:1527`, `web/app.js:1544`, `web/app.js:1553`,
`watch_me/state.py:712`.

- null e assenza di campioni vengono rappresentati come zero: guasto/non
  misurato e assenza di traffico appaiono uguali.
- Il grafico collassa RX/TX nel massimo, poi usa il picco di ogni intervallo;
  non e' una serie separata delle due direzioni ne' una media dichiarata.
- La scala e' adattiva senza un asse numerico: la stessa altezza di bolle non
  identifica necessariamente la stessa velocita' tra interfacce diverse.
- Se non esiste history, l'API crea un campione con timestamp corrente dal
  valore in cache, senza renderne esplicita l'origine sostitutiva.
- Lo storico aperto non viene ricaricato dal normale refresh degli snapshot.

Riprodotti unknown -> 0, empty history -> 18 zeri, RX 10 / TX 30 -> singolo 30.
Gate: gap distinti, RX/TX separati, intervallo/aggregazione/scala dichiarati,
timestamp originali e refresh non distruttivo della vista aperta.

### A13 - P2: watermark globale scarta campioni di altre interfacce

Riferimento: `watch_me/storage.py:697`.

L'inserimento confronta il timestamp con il massimo globale di tutta la tabella,
anziche' deduplicare per target. Inoltre prende soltanto l'ultimo campione
presente nel payload.

**Riproduzione:** campione dell'interfaccia A a t+1 gia' salvato; arriva il primo
campione dell'interfaccia B a t; il campione B non viene salvato. Gate: chiave
idempotente target + timestamp, inserimento indipendente da ordine e altre fonti.

### A14 - P2: gestione incidenti insufficiente per monitoraggio continuativo

Riferimenti: `watch_me/state.py:25`, `watch_me/state.py:2734`,
`watch_me/state.py:2811`, `watch_me/storage.py:698`.

Gli allarmi errori/discards usano contatori cumulativi con soglia iniziale uno,
non un incremento nel periodo: un vecchio errore puo' restare un problema
attivo anche senza nuovi errori. Gli allarmi resolved non sono conservati dalla
successiva sincronizzazione come registro permanente degli incidenti.

Sono conservati circa un'ora di campioni, 20 eventi e 100 poll run. Il valore
di retention del catalogo non governa tutti i cutoff hardcoded. Non risultano
implementati invii di notifiche fuori dalla UI, escalation o finestre di
manutenzione. Non e' possibile ricostruire bene un incidente del giorno prima.

Gate: registro append-only degli incidenti, soglie su delta/rate, retention
configurabile realmente applicata e almeno un canale di notifica affidabile.

### A15 - P2: refresh e WebSocket non rappresentano la stessa pipeline

Riferimenti: `watch_me/poller.py:91`, `watch_me/main.py:95`,
`web/app.js:3809`, `web/app.js:3822`.

Il worker normale non passa publish alle funzioni di polling. I subscriber
WebSocket vivono nel processo API, non nel worker: i normali aggiornamenti
arrivano soprattutto tramite GET periodici, non tramite quegli eventi.
Il badge WebSocket connected non prova la freschezza delle misure.

Non c'e' reconnect WebSocket dopo close; se la prima lettura dello snapshot
fallisce, non viene avviato il refresh periodico. Gate: primo load fallito,
riavvio API e perdita connessione devono recuperare senza refresh manuale.

### A16 - P2 locale / P1 se esposta: autenticazione e protezione operativa

Riferimenti: `watch_me/main.py:232`, `watch_me/main.py:241`,
`watch_me/security.py:94`, `scripts/run_watch.me.sh:11`.

La cifratura delle credenziali nel DB e' presente ed e' un miglioramento reale.
Non risultano autenticazione/autorizzazione per letture o comandi distruttivi.
CORS non sostituisce queste protezioni. Il bind corrente a 127.0.0.1 limita
l'esposizione: non ho rilevato una pubblicazione aperta su Internet.

Il backup contiene sia DB sia chiave, quindi va protetto come un archivio di
segreti, non come semplice file cifrato. Nessuna credenziale e' stata inclusa
negli output o in questo rapporto. Prima di aprire accesso LAN/remoto servono
controllo accessi, protezione delle operazioni e un modello di distribuzione.

### A17 - P2: rilascio e aggiornamenti non riproducibili in modo sufficiente

Riferimenti: `scripts/run_watch.me.sh:10`,
`migrations/versions/0001_initial_schema.py:20`, working tree Git.

Lo script avvio esegue pip install a ogni lancio; parte delle dipendenze usa
range di versioni. La migrazione iniziale importa i metadata correnti invece
di congelare una versione dello schema; create_all non e' una procedura di
upgrade di colonne esistenti. Non risultano pipeline CI nel repository letto.

La versione auditata ha modifiche non committate, backend watch_me non ancora
tracciato e rimozioni del vecchio package: l'ultimo commit da solo non
rappresenta cio' che sta girando. Questo non e' un difetto del dato SNMP, ma
impedisce di trattare il runtime attuale come una release verificata.

Gate: release tracciata, dipendenze risolte in modo riproducibile, installazione
separata dall'avvio, migrazioni incrementali e test automatici dei casi sopra.

## Funzioni che non sono ancora misure reali integrate

`watch_me/previews/network-test.html:573` genera valori sintetici quando viene
avviato un nuovo test nella preview. L'interfaccia li etichetta Local simulation,
quindi non sono risultati SNMP o nuovi test iperf eseguiti dal backend. Il
risultato iniziale e' un fixture di una misura precedente. Non e' una falsificazione
silenziosa, ma non va confuso con un tool di test di rete gia' integrato.

SMC fornisce inventario/stato del controller e associazioni degli adapter.
Le velocita' degli adapter riportate tramite switch-port non sono contatori
letti direttamente dal sistema operativo del media server.

## Ordine di intervento consigliato

1. Integrita' e verita' del dato: A01, A02, A03, A05, A08, A11, A13.
2. Allarmi e osservabilita': A04, A07, A09, A12, A14, A15.
3. Recuperabilita': A10, con prova di restore prima di fidarsi dei backup.
4. Chiarezza endpoint e provenienza: A06 e storico con qualita'/source esplicite.
5. Release controllata e accesso sicuro: A16, A17.

Non serve sostituire subito FastAPI o SQLite, ne' imitare tutta la complessita'
di Zabbix. Servono prima contratti chiari per osservazioni valide, mancanti,
stale e inferite; una proprieta' di scrittura coerente; e test di guasto che
verifichino che l'app non produca certezze quando non ha prove.

Prima dell'uso come unico monitor richiederei, oltre ai test di regressione,
una prova concordata su LAN di disconnessione/recovery, riavvio switch e server,
modifica di nomi/IP, import durante polling, backup/restore e confronto delle
serie di velocita' con misure indipendenti. Questi test live non sono stati
eseguiti nell'audit per evitare interruzioni del sistema operativo.
