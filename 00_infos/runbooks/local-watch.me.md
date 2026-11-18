# watch.me lokal betreiben

## Start

Voraussetzung ist eine bereits freigegebene und eingerichtete Python-Umgebung.

```bash
.venv/bin/python -m uvicorn watch_me.main:app \
  --host 127.0.0.1 --port 5173
```

Der Server startet den automatischen Poller selbst als separaten Prozess.
Ein zweites Terminal ist nicht erforderlich. Beendet sich der Poller unerwartet,
wird er innerhalb von etwa 5 Sekunden neu gestartet. Ein bereits laufender
Poller wird weiterverwendet; eine Dateisperre verhindert doppelte Worker.
Beim regulaeren Server-Shutdown wird nur der vom Server gestartete Poller
beendet. Ein zuvor manuell gestarteter Poller bleibt unabhaengig aktiv.

`scripts/run_watch.me.sh` verwendet nur die vorhandene `.venv` und installiert
nichts. Fehlt die Umgebung, bricht der Start ab; eine Installation benoetigt
eine separate Freigabe. Der Server ist nur auf diesem Mac erreichbar.

## Verifikation

```bash
curl -sf http://127.0.0.1:5173/api/health
curl -sf http://127.0.0.1:5173/api/snapshot >/dev/null
```

Danach die UI unter `http://127.0.0.1:5173/` oeffnen. Der Poller aktualisiert
Portstatus, Zaehler und Traffic automatisch alle 30 Sekunden. Der vollstaendige
SNMP-Inventarlauf fuer LLDP, VLANs, FDB, ARP und Topologie folgt alle 15 Minuten;
eine manuell angeforderte Discovery startet ihn sofort.

Historische Verifikation vom 2026-10-09: Server allein gestartet, Poller
automatisch aktiv; ein Poller-Abbruch wurde nach etwa 6 Sekunden behoben.
Ein zweiter Poller-Start wurde ohne zusaetzlichen Pollinglauf abgewiesen.
Aktuelle Nachweise und Grenzen stehen in `90_reports/`; historische Erfolge
beweisen nicht die aktuelle Erreichbarkeit der LAN.

## Port-Alarme

Im Monitor besitzt jedes Interface eines verwalteten SNMP-Seeds eine Checkbox
`Port alerts`. Standard bleibt der bisherige Wert; es werden keine Ports
automatisch ausgeschlossen. Aenderungen werden im Server-DB unter stabilen
Device-/Interface-IDs gespeichert und gelten auch nach Rediscovery/Neustart.

Deaktivieren unterdrueckt nur portbezogene Alarme. SNMP-Abfragen, Portstatus,
Traffic und Historie laufen weiter; der Host-Ausfallalarm bleibt aktiv.
Ein ausgeschlossener bestehender Vorfall wird als ausgeschlossen aufbewahrt,
nicht als behoben gemeldet. `Clear All` setzt mit dem Inventar auch diese
Port-Ausnahmen zurueck. Weitere Abnahmeschritte: `mvp-acceptance.md`.

## Lokaler Mailpit-Testbetrieb

Bei laufendem Mailpit ohne Relay oder Weiterleitung (`127.0.0.1:1025` fuer SMTP)
kann watch.me optionale Testbenachrichtigungen senden:

```bash
WATCH_ME_MAILPIT_ALERTS=1 ./scripts/run_watch.me.sh
```

Nur aktive, beobachtete und nicht ausgeschlossene kritische Live-Alarme werden
an `operator@watch.me` gesendet, mit Absender `monitor@watch.me`. Bereits offene
passende Alarme werden beim ersten Start mitgesendet. Die Datenbank speichert
die SMTP-Bestaetigung pro Alarmepisode; erneutes Polling sendet sie nicht erneut.
Nach einem SMTP-Fehler bleiben noch offene und beobachtete Alarme fuer den naechsten
Versuch berechtigt. Ohne lokale Aktivierung oder Umgebungsvariable bleibt der Versand aus.
Das ist kein externer Mailversand.

Fuer Mailpit auf einem anderen Rechner der isolierten LAN kann
`WATCH_ME_MAILPIT_HOST` auf dessen private IPv4-Adresse gesetzt werden. SMTP
bleibt auf Port `1025`. Der synthetische Test benutzt den normalen Versandweg,
aber keine Live-Datenbank und keine echten Alarme:

```bash
WATCH_ME_MAILPIT_HOST=192.168.0.11 .venv/bin/python -m watch_me.alert_email --test
```

Nach der Kontrolle im Windows-Posteingang kann die Einstellung dauerhaft in
`data/watch.me.mailpit.json` (nicht versioniert) gespeichert werden:

```json
{"enabled": true, "host": "192.168.0.11"}
```

watch.me uebernimmt die Einstellung beim normalen Neustart. `enabled: false`
deaktiviert den Versand wieder. Die Umgebungsvariablen `WATCH_ME_MAILPIT_ALERTS`
und `WATCH_ME_MAILPIT_HOST` haben Vorrang fuer den jeweiligen Start.

Der Zielwechsel sendet keine bereits bestaetigten Alarmepisoden erneut. Fuer
diesen unverschluesselten LAN-Test den Windows-SMTP-Port nur fuer die Adresse
des watch.me-Macs freigeben; die Mailpit-Weboberflaeche kann lokal bleiben.

### STARTTLS vorbereiten

STARTTLS ist optional im Code vorbereitet, aber ohne Zertifikat-Konfiguration
noch nicht aktiv. Die private Server-Schluesseldatei bleibt auf Windows.
Eine dedizierte CA muss ein Serverzertifikat mit `subjectAltName` vom Typ
`IP Address:192.168.0.11` und `serverAuth` ausstellen. watch.me benoetigt nur
das oeffentliche CA-Zertifikat, nicht den privaten CA- oder Server-Schluessel.

Nach Bereitstellung der Dateien Mailpit auf Windows mit den bisherigen
Bind-Adressen und diesen zusaetzlichen Optionen starten:

```powershell
--smtp-tls-cert C:\Mailpit\tls\server.pem --smtp-tls-key C:\Mailpit\tls\server-key.pem --smtp-require-starttls
```

Ein einzelner synthetischer Test kann TLS pruefen, bevor der automatische
Versand umgestellt wird:

```bash
WATCH_ME_MAILPIT_HOST=192.168.0.11 .venv/bin/python -m watch_me.alert_email --test --tls-ca /pfad/zur/watch-me-ca.pem
```

Erst danach die lokale Konfiguration ergaenzen und watch.me neu starten:

```json
{"enabled": true, "host": "192.168.0.11", "starttls": true, "ca_file": "tls/watch-me-ca.pem"}
```

Relative CA-Pfade sind relativ zur Konfigurationsdatei, im Beispiel also
`data/tls/watch-me-ca.pem`. Ab dann sind STARTTLS, eine vertrauenswuerdige
Zertifikatskette und die IP-Pruefung zwingend. Fehlt STARTTLS oder schlaegt
die Zertifikatspruefung fehl, gibt es keinen unverschluesselten Retry und
keine gespeicherte Zustellbestaetigung. Der Transport nutzt mindestens TLS 1.2.
Das verschluesselt die SMTP-Verbindung, nicht Mailpits gespeicherte Nachrichten.

## State und Security

- Operative Persistenz: SQLite `data/watch.me.db`, inklusive WAL/SHM waehrend
  des Betriebs. Ein explizites `DATABASE_URL` kann den Pfad aendern.
- SNMP-Credentials sind im DB verschluesselt. Die separate Master-Key-Datei
  `data/watch.me_master.key` muss erhalten und vertraulich bleiben.
- Die alte JSON-Datei ist ein Legacy-Importpfad, kein aktuelles Backup.
- DB, Schluessel und Backups gehoeren nicht in Git oder Tickets.
- Backup via `scripts/backup_watch.me.sh`; Restore nur offline nach Runbook.
  Archive enthalten den Schluessel und sind nicht als Gesamtarchiv verschluesselt.
- Kein LAN-/Internet-Expose und kein Multi-User-Betrieb; Authentifizierung und
  externe Benachrichtigungen sind bewusst nicht Teil dieses lokalen MVP.

## Fehlerbehebung

- Health nicht erreichbar: Uvicorn-Prozess und Port 5173 pruefen.
- SNMP-Seed fehlschlaegt: Erreichbarkeit, read-only SNMP und LLDP am Switch
  pruefen; Secrets nicht in Logs oder Tickets kopieren.
- Persistierter Fehlerzustand: zuerst DB/Schluessel mit dem Backup-Tool sichern.
  Nicht die DB oder WAL loeschen und nicht die Legacy-JSON-Datei darueberkopieren.
