# watch.me: correzioni e verifica di affidabilita'

Data: 2026-10-09. Branch: `codex/seed-endpoint-layout`.
Base locale di sicurezza: `7161cff`, autorizzata dall'utente, senza push.
Audit di partenza: `90_reports/watch-me-technical-audit-2026-10-09.md`.

## Decisioni e perimetro

- Mantenuti FastAPI, SQLite, credenziali, etichette e identita' dei seed esistenti.
- Allarmi soltanto nell'app, come richiesto. Nessun SMTP/webhook.
- Accesso esclusivamente dal Mac: bind verificato `127.0.0.1:5173`.
- Nessuna installazione, download, modifica agli switch o stress test.
- Backup e restore provato in directory temporanea, mai sul database operativo.

## Interventi rispetto all'audit

| Rilievo | Correzione / limite |
| --- | --- |
| A01 | Transazione SQLite con writer lock prima della lettura, merge a tre vie per entita'/campo, scritture differenziali, conflitti espliciti HTTP 409. Import atomico dopo rilettura; cancellazione dell'inventario invalida operazioni obsolete. |
| A02 | Conferma reciproca soltanto con evidenze LLDP e coppie di porte compatibili. FDB/descrizioni/management non diventano LLDP; vecchie conferme prive di prove richiedono revalidation. |
| A03 | Raccolte vuote/non valide non possono dichiarare successo o ristampare vecchie misure. Campi mancanti restano sconosciuti; raccolte parziali hanno diagnostica esplicita. |
| A04 | Timeout/perdita di osservabilita' non risolvono automaticamente problemi preesistenti. Recupero richiesto da una nuova osservazione valida. |
| A05 | Tipo/larghezza dei contatori, timestamp delle osservazioni, uptime/discontinuita', reset/wrap e cambio profilo controllati. Se manca `ifCounterDiscontinuityTime`, la misura resta `unverified`, non certificata. |
| A06 | Traffico condiviso conservato come aggregato della porta; non replicato come traffico personale. Stima switch-port e direzioni invertite RX/TX etichettate e preservate nello storico. |
| A07 | Freschezza dal DB per interfaccia, indipendente dalla cache UI. API leggera e history caricata soltanto per il device richiesto. |
| A08 | ID di seed e interfacce mantenuti durante rediscovery; hardware discordante non viene unito per il solo nome. Duplicati della stessa osservazione di porta/chassis consolidati conservando l'identita' originale. |
| A09 | Deadline per fonte/ciclo, risultati importati indipendentemente, retry dopo conflitto, heartbeat distinto dal progresso. Watchdog riavvia soltanto il proprio worker bloccato. |
| A10 | SQLite Online Backup API, verifica integrita'/manifest/checksum e rifiuto restore su DB attivo. Archivio privato; contiene anche la chiave e NON e' cifrato come archivio. |
| A11 | DB persistente nuovo vuoto; fixture demo soltanto esplicite/in memoria. Stato corrotto non produce un fallback silenzioso a demo. |
| A12 | RX/TX separati; zero, gap, parzialita' e stale distinti; scala, finestra e picchi per bucket dichiarati. Refresh dello storico senza distruggere selezione, bozze o scroll. |
| A13 | Campioni idempotenti per device/interfaccia/timestamp, inseriti tutti senza watermark globale. NaN/Inf e timestamp invalidi respinti. |
| A14 | Errori/discards su delta al secondo; transizioni/episodi e problemi resolved conservati. Eventi fino a 1000, poll run fino a 3000, resolved fino a 7 giorni; raw history resta circa un'ora. Non e' un archivio illimitato/append-only. Notifiche esterne escluse per decisione utente. |
| A15 | Primo GET fallito e restart API recuperano; GET single-flight e WebSocket con reconnect bounded. Il worker usa il refresh GET: WebSocket connected non prova freschezza. |
| A16 | Nessuna esposizione LAN. Credenziali cifrate nel DB conservate. Autenticazione/accesso remoto rinviati esplicitamente, non implementati. |
| A17 | Avvio separato dall'installazione, lock delle versioni locali, schema iniziale congelato, migrazione additiva `0005_sample_provenance`, regressioni upgrade/downgrade. Nessuna nuova CI o fresh install verificata. |

Sono stati inoltre corretti difetti trovati durante la verifica live: cache history
che rallentava pesantemente l'API, confronto dei nomi di porta LLDP e deduplica
dei candidati rediscovered. Le posizioni salvate non devono essere invalidate
dal normale refresh; clean up resta l'azione esplicita per riorganizzare la mappa.

## Verifiche ripetibili

Eseguite dal root del repository, con strumenti gia' presenti:

```bash
.venv/bin/python -m pytest tests 87_tests -q
.venv/bin/python -m compileall -q watch_me
bash -n scripts/run_watch.me.sh scripts/run_watch.me_poller.sh scripts/backup_watch.me.sh scripts/restore_watch.me.sh
git diff --check
```

JavaScript e fixture browser, usando Node e Chrome gia' installati:

```bash
WATCH_ME_BROWSER_PROOF_DIR=/private/tmp/watch-me-frontend-proof \
  /Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node \
  --test tests/*.mjs 87_tests/*.mjs
```

Risultato Python: **321 passed**. Risultato JavaScript finale:
**72 passed, zero skipped**. Prova browser locale isolata su cinque
viewport: 1440x1000, 1440x800, 1024x900, 390x844 e 320x700.
Report della fixture: `/private/tmp/watch-me-frontend-proof/proof.json`.
Non e' una certificazione di Safari; i test browser automatizzati usano Chrome.

Review indipendente del backend completata: due ulteriori P2 riprodotti e
corretti con regressioni. Un timeout azzera anche i rate errori/discard e non
riconferma allarmi da valori cached; qualita' `ok` richiede metadata di continuita'
sia nella base sia nella nuova misura. Nessun altro P1/P2 emerso nella review
scopata di state/storage/merge/polling/supervisione. Non significa assenza di
qualsiasi altro difetto nell'app.

## Backup / restore isolato

Backup online creato:
`data/backups/watch.me-backup-20261009T102523Z-_5qrdoov.tar.gz`.

Restore isolato:
`/private/tmp/watch-me-restore-check-5_ktmdrg`.

Verified-Via: `PRAGMA integrity_check` -> `ok`; 76 device, 12 seed SNMP,
2 host SMC e 36.667 campioni nella copia ripristinata. DB, chiave e catalogo
presenti. Credenziali decifrate confrontate internamente con il live: identiche;
nessun segreto riportato negli output. Nessun restore sulla sorgente operativa.

## Riscontro live

- API attiva solo su `127.0.0.1:5173`; poller avviato automaticamente dal server.
- Health HTTP 200 circa 0,13 s; snapshot circa 0,15 s dopo l'ottimizzazione.
- History reale di Sternpunkt: 18 interfacce, 1638 campioni, circa 0,57 s.
- I 12 seed SNMP e 2 host SMC hanno mantenuto ID e ID delle interfacce.
- Etichette MAC/device e contenuto decifrato delle credenziali invariati.
- Lettura SNMP indipendente su `.101`, `GigaEthernet0/1`, ifIndex 165:
  TimeTicks/Counter64/Counter64/TimeTicks; uptime crescente, contatori monotoni,
  discontinuity invariata; intervallo 2,005 s, circa 838 bit/s RX e 27,7 Mbit/s TX.
  Conferma provenienza e coerenza di quella misura, non di ogni porta.
- UI live: apertura dello storico dal carosello riuscita; RX/TX, fonte, qualita',
  scala e gap visibili; nessun errore JavaScript osservato nel browser interno.
- Posizioni: corretti anche reflow da limiti negativi e grafi scollegati. Ripristinate
  solo le coordinate alterate dalle verifiche; sul frontend finale 65 device
  posizionati della base erano ancora presenti, zero coordinate cambiate dopo
  i refresh automatici. Un'istanza Firefox ancora aperta sul vecchio frontend
  ha richiesto un ulteriore reload e ripristino delle sole coordinate; alle
  11:46:02 UTC il confronto live successivo era di nuovo 65/65 invariati.
  I browser gia' aperti devono ricaricare il frontend aggiornato: cambiare
  il codice sul server non sostituisce quello gia' in esecuzione nel browser.
  Osservazioni duplicate/prive di riscontro possono essere
  consolidate o scadere; non sono seed persi. I 14 host gestiti restano presenti.
- Cicli metrici recenti circa ogni 30 s, durata 7-11 s, 14 fonti riuscite/0 fallite.
  Due o tre fonti incomplete rimangono segnalate, non dichiarate pienamente sane.
  Prove finali post-riavvio: cicli conclusi alle 11:45:29 e 11:45:59 UTC,
  14 successi / 0 fallimenti / 2 fonti incomplete in entrambi i cicli.
- `.100` e `.120` non espongono discontinuity time per le interfacce controllate.
- Inventario completo riuscito 14/14 alle 10:50 UTC, durata 41,5 s; successive
  prove complete alle 11:04 e 11:08 UTC hanno avuto timeout di `.165` e 13/14.
  Le metriche successive hanno recuperato `.165`; non ne certifico il full poll.
- Alcune letture FDB/private-LLDP sono incomplete/incoerenti fra tabelle dinamiche;
  vengono marcate partial e non usate per inventare conferme topologiche.
- DB operativo: `PRAGMA integrity_check` -> `ok`.

Il problema operativo di `.165` resta aperto in
`00_infos/meta/open-questions.md`; il fatto che i test passino non lo risolve.
Il riferimento nel manifest allo sprint precedente `watch-me-rebrand` e'
stato ripristinato: quel lavoro non e' stato dichiarato concluso senza verificarlo.
Questa fase termina con commit locale, senza push.

## Limiti residui

L'app restituisce osservazioni reali con controlli e provenienza piu' rigorosi,
ma non e' certificata come unico monitor di produzione. Restano necessari test
concordati di disconnessione/recovery/reboot switch e una prova continuativa,
che non ho eseguito sulla LAN per evitare interruzioni. FDB non dimostra una
connessione diretta e una stima switch-port non misura il singolo endpoint.

La preview network-test resta una simulazione dichiarata, non un nuovo test
iperf integrato. La history legacy non viene retroattivamente certificata.
Le porte inutilizzate admin-up/oper-down possono generare numerosi allarmi:
serve una scelta operativa sulle porte da monitorare, non una soppressione
silenziosa. Nessun canale esterno e nessuna manutenzione/escalation aggiunti.

Durante arresti con richieste SNMP in volo sono stati osservati callback tardivi
`pysnmp CarrierError: Unregistered transport`; i processi hanno comunque completato
l'arresto. Gli arresti interrompono correttamente il ciclo, senza successo falso.

Il backup contiene la chiave: proteggerlo come un segreto. I checksum garantiscono
consistenza, non autenticita' contro una modifica malevola; non e' stato provato
un recovery su un altro Mac. Restore offline atomico per file, non per l'intero
insieme DB/chiave/catalogo. Il lock documenta l'ambiente attuale, non prova ancora
una nuova installazione riproducibile. La tabella additiva e' presente nel live;
upgrade/downgrade Alembic sono stati verificati su DB temporanei, non applicati
come stamp della release al database operativo.
