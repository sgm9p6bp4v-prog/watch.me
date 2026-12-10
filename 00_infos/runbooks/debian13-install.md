# watch.me - release di prova Debian 13 Intel

## Destinazione e limiti

- Lenovo Intel i5, Debian 13 **64 bit amd64**, Python **3.13**.
- Server `192.168.0.100`, URL **http://watchme.lan**.
- Nginx esistente condiviso con ping.me; virtual host separato, nessun `default_server`.
- Backend privato `127.0.0.1:8787`, servizio `watchme.service`, utente `watchme`.
- Codice `/opt/watchme`; dati persistenti `/var/lib/watchme`, collegati da `/opt/watchme/data`.
- Accesso HTTP **senza login e senza TLS**, solo loopback e `192.168.0.0/24`, come autorizzato per questa prova. Ogni client ammesso puo' modificare dati e seed. Non esporre a Internet; per uso stabile servono autenticazione e HTTPS.
- Il pacchetto contiene applicazione e wheel Python Linux con versioni e hash bloccati, **non** Python, pacchetti Debian o un'immagine del sistema operativo.
- Non contiene dati del Mac: niente inventario, layout, storico, community SNMP o chiavi private. Primo avvio vuoto, modalita' live, nessun device dimostrativo. La migrazione dell'inventario e' una procedura privata separata.
- Questa e' una **prerelease da collaudare sul Lenovo**, non un'installazione Debian gia' verificata su quella macchina.

## 1. Prerequisiti sul Lenovo

Aprire un terminale locale oppure una sessione SSH con un utente amministratore Debian:

```bash
uname -m
python3 --version
dpkg-query -W python3-venv nginx
ip -Version
sudo nginx -t
ss -ltn
```

Risultati attesi: `x86_64`, Python `3.13.x`, pacchetti presenti, comando `ip` di iproute2 disponibile, configurazione Nginx valida e porta 8787 libera. Servono systemd e `sudo` (oppure eseguire i comandi amministrativi come root). `ip neigh` permette di leggere la cache vicini locale per correlare i MAC di management: non occorrono privilegi root al servizio. Non sostituire Python del sistema e non modificare l'ambiente di ping.me.

Se manca `python3-venv`, installare **solo il prerequisito mancante** da un repository Debian approvato:

```bash
sudo apt install python3-venv
```

Su un server senza Internet occorre predisporlo da supporto/repository Debian disponibile: i wheel allegati non sostituiscono questo pacchetto. SSH richiede che `openssh-server` sia gia' attivo; altrimenti usare USB e terminale locale. L'installer non esegue `apt`, non scarica pacchetti e non modifica DNS, firewall o Nginx.

Verificare che non esistano gia' un'applicazione/utente/servizio `watchme` o un virtual host `watchme.lan`: in caso di conflitto fermarsi. L'installer e' volutamente **solo prima installazione**, non un aggiornamento che sovrascrive i dati.

## 2A. Trasferimento con chiavetta USB

Copiare sulla chiavetta entrambi gli asset della release GitHub (non gli archivi automatici "Source code"):

- `watchme-0.1.0-rc.1-debian13-amd64.tar.gz`
- `watchme-0.1.0-rc.1-debian13-amd64.tar.gz.sha256`

Sul Lenovo copiarli in una cartella della home, ad esempio `~/watchme-install`, e aprire il terminale in quella cartella. Non installare dalla chiavetta: il supporto puo' essere FAT/NTFS, in sola lettura o montato `noexec`.

## 2B. Trasferimento con SSH

In alternativa dal Mac, nella cartella che contiene i due asset, sostituire `UTENTE` con il proprio utente Debian:

```bash
scp watchme-0.1.0-rc.1-debian13-amd64.tar.gz watchme-0.1.0-rc.1-debian13-amd64.tar.gz.sha256 UTENTE@192.168.0.100:~/
ssh UTENTE@192.168.0.100
```

Verificare l'impronta SSH del Lenovo al primo collegamento. Non disabilitare la verifica delle chiavi host. Per l'installazione SSH non serve Internet sul Lenovo.

## 3. Verifica e installazione offline

Nel terminale **del Lenovo**, dalla cartella dei due file:

```bash
sha256sum -c watchme-0.1.0-rc.1-debian13-amd64.tar.gz.sha256
tar -xzf watchme-0.1.0-rc.1-debian13-amd64.tar.gz
cd watchme-0.1.0-rc.1-debian13-amd64
sha256sum -c SHA256SUMS
sudo bash watch_me/deployment/install-debian13.sh
```

Tutti i checksum devono essere `OK`. Questi hash rilevano danni/modifiche del trasferimento: non sono una firma del produttore, quindi procurarsi gli asset dalla release GitHub corretta.

Lo script verifica piattaforma e prerequisiti, rifiuta destinazioni esistenti, crea l'utente di servizio e il virtualenv dedicato, installa **solo dai wheel locali con verifica degli hash** e avvia watch.me al boot con il suo poller. Non cambia la configurazione di ping.me. Se fallisce dopo aver creato qualche percorso, **non rilanciarlo alla cieca e non cancellare `/var/lib/watchme`**: conservare il messaggio e verificare lo stato prima della pulizia.

```bash
systemctl status watchme --no-pager
curl -fsS http://127.0.0.1:8787/api/health
```

La salute API deve rispondere `status: ok`. Prima di inserire seed, la raccolta puo' risultare inattiva/no targets: non equivale a un guasto di rete. Il primo valore di traffico richiede almeno due campioni; attendere alcuni cicli da 30 secondi.

## 4. Aggiungere solo il virtual host Nginx di watch.me

Questi comandi presumono il layout Debian standard `sites-available` / `sites-enabled`. Non modificare il file di ping.me, `nginx.conf`, DNS o porte esistenti. Se i percorsi indicati esistono gia', fermarsi invece di sovrascriverli. Verificare anche che nessun altro virtual host dichiari `watchme.lan`.

```bash
sudo test ! -e /etc/nginx/sites-available/watchme
sudo test ! -L /etc/nginx/sites-available/watchme
sudo test ! -e /etc/nginx/sites-enabled/watchme
sudo test ! -L /etc/nginx/sites-enabled/watchme
```

Procedere soltanto se **tutti** i controlli terminano con codice 0:

```bash
sudo install -m 0644 /opt/watchme/watch_me/deployment/watchme.nginx.conf /etc/nginx/sites-available/watchme
sudo ln -s /etc/nginx/sites-available/watchme /etc/nginx/sites-enabled/watchme
sudo nginx -t
```

Solo se `nginx -t` e' valido:

```bash
sudo systemctl reload nginx
curl -fsS -H 'Host: watchme.lan' http://127.0.0.1/api/health
```

Il template inoltra anche il WebSocket eventi. Un reload rilegge l'intera configurazione Nginx: ricontrollare subito anche l'URL abituale di ping.me. Se la validazione fallisce **non ricaricare**; disabilitare solo il nuovo link `sites-enabled/watchme` e correggere l'errore.

## 5. DNS e accesso dai client

Nel DNS gia' installato aggiungere il record **A `watchme.lan` -> `192.168.0.100`**. La procedura specifica dipende dal DNS presente; non cambiare il record di ping.me. I client devono usare quel DNS. Un record DNS non sostituisce il virtual host Nginx e non indica una porta.

Dal Lenovo o da un client configurato con il DNS LAN:

```bash
getent ahostsv4 watchme.lan
curl -fsS http://watchme.lan/api/health
```

Aprire **http://watchme.lan** (non HTTPS per questa prova). Gli altri segmenti/VLAN non appartenenti a `192.168.0.0/24` sono rifiutati da Nginx; per abilitarli serve una decisione esplicita, non eliminare `deny all`.

Se c'e' un firewall, mantenere la politica attuale e ammettere HTTP 80 solo dalla LAN richiesta; non aprire 8787 verso la rete. Il server deve poter raggiungere gli switch su UDP 161 e le sorgenti SMC HTTP/HTTPS tramite le route/VLAN effettivamente disponibili. Se gli switch hanno ACL SNMP legate all'indirizzo del Mac, autorizzare anche il nuovo collector `192.168.0.100`: un destinatario trap/inform non concede automaticamente l'accesso al polling. Il fatto che sia raggiungibile il DNS non prova che lo sia anche SNMP.

## 6. Collaudo funzionale

1. Verificare che ping.me funzioni come prima e che la porta 8787 sia solo loopback.
2. Aprire watch.me, aggiungere inizialmente un seed non critico con **Add Host**, verificare nome, interfacce e timestamp.
3. Attendere almeno 2-3 cicli da 30 secondi e confrontare stato e contatori con lo switch. Nessun test di guasto o stress viene avviato automaticamente.
4. Verificare aggiornamenti live/WebSocket, storico interfacce, ricerca e layout mappa.
5. Salvare un nome/layout, riavviare **solo** `sudo systemctl restart watchme` e verificare che resti salvato e il poller riparta.
6. Prima di considerarla stabile fare anche reboot del Lenovo in una finestra concordata (interessa ping.me) e osservazione continuativa 48-72 ore. API HTTP 200 da sola non certifica un monitor affidabile.

Log: `sudo journalctl -u watchme -n 100 --no-pager`. Stop: `sudo systemctl stop watchme`. Non avviare un secondo poller a mano.

## 7. Backup e migrazione privata dal Mac

L'installazione di prova e' nuova: l'inventario del Mac non e' pubblicato su GitHub. Per preservarlo usare la procedura backup/restore gia' presente **in un passaggio separato**; il backup include credenziali cifrate e chiave master, quindi va trattato come un segreto e non allegato alla release.

Il comando di backup sul Lenovo (crea anche la copia della chiave necessaria al restore):

```bash
cd /opt/watchme
sudo -u watchme .venv/bin/python -m watch_me.backup create --root /opt/watchme
```

Il backup standard copre DB, chiave master e cataloghi YAML, **non** la configurazione Mailpit o la sua CA pubblica. Custodire separatamente anche questi file se usati. L'invio email sulla nuova installazione e' disattivato finche' non viene configurato. Per riusare Mailpit Windows servono il file `watch.me.mailpit.json` e **solo** il certificato pubblico `mailpit-ca/ca.pem` in `/var/lib/watchme`; mai trasferire la chiave privata della CA o del server Windows. L'eventuale firewall di Windows deve ammettere il nuovo mittente `192.168.0.100` su TCP 1025. Non copiare il solo DB senza la sua chiave master.

Non eseguire un restore sopra un DB in uso; arrestare prima watch.me e verificare ownership e sidecar SQLite. Non far pollare insieme Mac e Lenovo sullo stesso DB condiviso; niente DB SQLite su share SMB/NFS.

## Riferimenti e ricostruzione

- [Debian 13: amd64 e Python 3.13](https://www.debian.org/releases/trixie/release-notes/whats-new.en.html)
- [Nginx: proxy WebSocket](https://nginx.org/en/docs/http/websocket.html)
- [Nginx: controllo accessi per subnet](https://nginx.org/en/docs/http/ngx_http_access_module.html)

Per il manutentore: il builder `python -m watch_me.release --version 0.1.0-rc.1 --wheelhouse /percorso/wheelhouse --output dist` usa solo file committati della allowlist, controlla la chiusura delle dipendenze per Linux/Python 3.13 e genera `RELEASE.json`, hash interni ed esterni. Non installa o scarica nulla. I wheel vanno ottenuti da PyPI con autorizzazione esplicita, per CPython 3.13 / manylinux x86_64; `requirements-debian13.lock` integra il lock originale con greenlet richiesto su questa piattaforma.
