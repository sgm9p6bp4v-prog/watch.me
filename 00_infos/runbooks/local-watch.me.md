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

`scripts/run_watch.me.sh` installiert fehlende Dependencies und darf deshalb
nur nach Install-/Download-Freigabe verwendet werden.

## Verifikation

```bash
curl -sf http://127.0.0.1:5173/api/health
curl -sf http://127.0.0.1:5173/api/snapshot >/dev/null
```

Danach die UI unter `http://127.0.0.1:5173/` oeffnen. Der Poller aktualisiert
Portstatus, Zaehler und Traffic automatisch alle 30 Sekunden. Der vollstaendige
SNMP-Inventarlauf fuer LLDP, VLANs, FDB, ARP und Topologie folgt alle 15 Minuten;
eine manuell angeforderte Discovery startet ihn sofort.

Verifiziert am 2026-10-09: Server allein gestartet, Poller automatisch aktiv;
ein simulierter Poller-Abbruch wurde nach etwa 6 Sekunden behoben.
Ein zweiter Poller-Start wurde ohne zusaetzlichen Pollinglauf abgewiesen.
Die Folgezyklen lagen etwa 30 Sekunden auseinander, der letzte Lauf war
mit 14 von 14 Geraeten erfolgreich. Regression: 132 Python- und
38 JavaScript-Tests bestanden.

## State und Security

- Persistenz: `data/watch.me_state.json`.
- Die Datei ist nicht Teil von Git.
- Der Light-Build speichert SNMP-Credentials dort im Klartext.
- Kein Internet-Expose, kein Multi-User-Betrieb, keine produktiven Secrets.
- Vor Weitergabe oder Reset die Datei sicher entfernen bzw. getrennt sichern.

## Fehlerbehebung

- Health nicht erreichbar: Uvicorn-Prozess und Port 5173 pruefen.
- SNMP-Seed fehlschlaegt: Erreichbarkeit, read-only SNMP und LLDP am Switch
  pruefen; Secrets nicht in Logs oder Tickets kopieren.
- Persistierter Fehlerzustand: Prozess stoppen, `data/watch.me_state.json`
  separat sichern und nur bewusst zuruecksetzen.
