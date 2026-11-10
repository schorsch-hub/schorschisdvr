# ROADMAP — SchorschisDVR

Stand: 10. November 2026, ~04:45

---

## ✅ Erledigt: Auto-Discovery beim Kamera-Hinzufügen

**Wunsch (Mike, 9.11.):** Beim Hinzufügen einer Kamera soll das System
selbstständig im Netz suchen, statt IP/URL/Pfad von Hand einzutippen.

### Ergebnis — live abgenommen gegen echte Hardware

Der Scan findet zuverlässig 5 Hosts im `/24` und identifiziert die echte
`.59` vollständig:

```
found=5 · 192.168.178.1=(n.i.) · 192.168.178.57=(n.i.)
        · 192.168.178.59=macro-video-soft IPCamera (SN 123456789)
        · 192.168.178.61=GLY · 192.168.178.116=(n.i.)
```

UI-E2E (Playwright, echt): Panel öffnet, Scan startet, 5 Ergebnisse in
~72 s, `.59` mit Hersteller/Modell/**Seriennummer**, 3 davon als
„nicht identifiziert" abgeschwächt markiert, „RTSP prüfen" → **läuft ✅**,
„Übernehmen" wird erst nach bestätigtem Stream aktiv, 0 JS-Fehler.

### Was gebaut wurde (7 Commits)

- **Hintergrund-Scan** statt blockierender Request: `POST /api/onvif/scan`
  startet, `GET /api/onvif/scan/status` liefert Fortschritt. Ein 90-s-Scan
  im Request hätte das Panel im Leeren gelassen.
- **Subnetz aus der Kamera-Config ableiten** statt Container-IP — die
  Bridge-IP (`172.x.x.x`) taugt dafür nicht; manuelles Feld als Override.
- **RTSP-Pfad-Rater** `/api/onvif/probe-paths`: 15 gängige Pfade ×
  Auth-Varianten, echt per ffprobe geprüft, parallel (6 s statt bis zu
  9 min). War nötig, weil die `.59` per ONVIF **gar keine** Stream-URI
  liefert (GetStreamUri gibt selbst mit Credentials nichts zurück).
- **RTSP-Vorab-Check** `/api/onvif/verify`: nur was ffprobe bestätigt, ist
  übernehmbar. **⚠️ Korrektur (Mike, 10.11. ~03:15) zur .61:** „RTSP stumm"
  war **keine Hardware-Eigenschaft, sondern unser Fehler** — `onvif_scan.py`
  ruft GetStreamUri nur mit `user` UND `passwd` auf (Zeile 292:
  `if ok and user and passwd`). Scans ohne Credentials liefern daher keine
  Stream-URI. Mikes Erkenntnis: **die GLY/NAV-Kamera braucht Credentials für
  die Service-URL — dann kommt man auch an die Streams.**
- **UI:** „🔍 Kameras suchen" + Subnetz-Feld + Ergebnisliste im
  Kamera-hinzufügen-Panel; Polling nur solange geöffnet.

### Vier unterwegs gefundene Bugs (alle meine eigenen)

1. **Multicast war seit Baustein 1 tot:** `sock.sendto(...)` wirft ab
   Python 3.12 (`TransportSocket` hat kein `sendto`) — die Exception wurde
   gefangen, also lieferte der Scan stillschweigend 0 Geräte. Fix:
   `transport.sendto()`.
2. **Flakiness im Port-Scan:** 0,8-s-Connect-Timeout ist für P2P-Kameras
   ein Fenster, das mal passt und mal nicht — der Scan fand mal die `.59`,
   mal die `.61`, mal keine (immer 4 von 5 Hosts, wechselnd welche).
   Fix: Zwei-Phasen-Scan (1,2 s, dann zweite Chance mit 3 s für reine
   Timeouts; `refused` wird nie wiederholt).
3. **Regression aus dem eigenen Umbau:** Als ich `except Exception` durch
   klare Status-Werte ersetzte, fehlte die Falle für `EHOSTUNREACH`. Ein
   einzelner toter Host im `/24` ließ `as_completed` die Ausnahme hochgehen
   und der Scan brach komplett ab (`found=0`) — **schlimmer als das
   vorherige Flakiness-Problem**. Fix: `OSError` → `unreachable`, der Rest
   scant weiter.
4. **Substring-Falle im Duplikat-Schutz:** `ip in rtsp_url` matcht
   `192.168.178.5` auch in `...178.59/...` — eine `.59` wäre „schon
   angelegt" gewesen, weil eine `.5` existiert. Fix: Host explizit aus der
   URL lesen und vergleichen.

### Lektion

Discovery lässt sich **nicht** gegen eine Fixture testen — nur gegen echte
Hardware, inklusive Negativfälle (`.61`: ONVIF antwortet, aber ohne
Credentials keine Stream-URI — **korrigiert 10.11.: das ist unser Scan-Modus,
nicht die Hardware**; tote IP; Host mit offenem Port aber ohne ONVIF). Der
Multicast-Pfad ist bei AgentDVR (flutet alle 0,5 s) unzuverlässig —
**Port-Scan ist der
Hauptweg**, Multicast bleibt Best-Effort.

---

## 📌 Offen: GLY/NAV (.61) mit echten Credentials verifizieren

**Wunsch (Mike, 10.11.):** Die GLY/NAV-Kamera liefert mit richtigen
Credentials ihre Stream-URI; dann kommt man auch an die Streams.
Uebergabe an den naechsten Tag.

### Stand

- **Neue ONVIF-Sequenz ist gebaut und per Mock bewiesen** (`f7170fe`):
  GetProfiles → echtes Profile-Token → GetStreamUri (vorher hardcoded
  `Profile_token1` — dasselbe Muster wie beim PTZ-Fund vom 7.11.).
- **Live-Befund (10.11. ~04:00, Credentials teilweise maskiert):**
  Identifikation laeuft (GLY / NAV / FW 01.10716.11.39 /
  Serial WVCG1KPNVRCFVGUJ), aber `GetProfiles` antwortete mit **HTTP 400**
  und direkte RTSP-Versuche mit **401 Unauthorized** — mit dem Wert, der
  uebermittelt wurde, also keine Streams.
- **Wichtig:** Das Passwort kam maskiert an (`***`). Falls es maskiert war,
  sagt der 401-Test **nichts** ueber die echten Credentials aus — es wurde
  mit einem falschen Wert getestet. Diese Frage ist offen.

### Was vorbereitet ist

- Passwort liegt im Secrets-Store als `GLYNAV61_PASSWORD` (write-only —
  absichtlich nicht auslesbar; `openclaw secrets store get` liest nur
  env-Werte).
- Verifikationsskript liegt im Container:
  `/a0/usr/workdir/schorschisdvr/verify_61.py`
- Es liest das Passwort zur **Laufzeit** aus der Umgebungsvariable `PW`
  (plus `USER_61`), sodass es nie im Skript, Repo oder der Prozessliste
  landet.

### **Update (10.11. ~22:00): Ursache gefunden, Fix committet (`c6b44fe`)**

Der wesentliche Hinweis kam aus Mikes eigenem Debug-Lauf: `GetProfiles`
liefert 14 Tokens, und der manuell nachgebaute `GetStreamUri`-Call
bekommt die URI zurück — nur `identify()` nicht.

**Der Bug war ein fehlendes Closing-Tag** in meinem `GetStreamUri`-Body:

```python
"<tt:Transport><tt:Protocol>RTSP</tt:Transport>"    # ← malformed
"<tt:Transport><tt:Protocol>RTSP</tt:Protocol>"    # ← Fix
"</tt:Transport></trt:StreamSetup></trt:GetStreamUri>"
```

`<tt:Protocol>` wurde geöffnet und mit `</tt:Transport>` geschlossen —
die Kamera verwarf das stillschweigend. Fix deployed, App läuft.

Statisch verifiziert (gegen den deployeden Code): XML-Parse grün,
Tag-Balance 1/1 für alle vier Tags.

### Fertiger Befehl für den echten E2E-Test

```bash
docker exec -e PW='PASSWORT' agentzero \
  /opt/venv-a0/bin/python /a0/usr/workdir/schorschisdvr/verify_61.py
```

(`USER_61` ist optional, Default `ohZ1AvMX`.)

Das Skript prüft `identify()` gegen 192.168.178.61:8899, schwärzt das
Stream-Token in der Ausgabe und macht bei gefundener URI direkt einen
ffprobe-Check mit Credentials.

### Stolpersteine

- `.61` ist eine **AltoBeam-P2P-Kamera**: ONVIF meldet sich artig, aber
  nicht alles was ONVIF sagt ist nutzbar (frueherer Fund). Der
  RTSP-Vorab-Check (`/api/onvif/verify`) schuetzt davor, eine unbrauchbare
  Kamera zu uebernehmen.
- Die RTSP-Pfad-Suche (`/api/onvif/probe-paths`) sucht gaengige Pfade
  mit und ohne Auth — falls ONVIF gar keine URI liefert, ist das der
  zweite Weg.

---

## 📌 Offen: Install- / Uninstall-Script

**Wunsch (Mike, 9.11.):** Ein Script, das das Projekt sauber aufsetzt und
wieder zurückbaut.

### Befund vor dem Schreiben (live geprüft, 9.11. ~03:10)

| Was | Zustand | Konsequenz fürs Script |
|---|---|---|
| `app/requirements.txt` | 4 Pakete (fastapi, uvicorn, Jinja2, aiofiles) | **Unvollständig.** Die App braucht außerdem `cv2`, `numpy`, `onnxruntime`, `websockets` (ONVIF), `pillow`? — Install darf sich nicht auf diese Datei verlassen |
| mediamtx | 33-MB-Binary + 16-MB-Tar im **Container**, nicht im Repo | Beim Install: von GitHub-Releases ziehen (Version pinnen!) |
| KI-Modell | `yolo11n.onnx` (10,9 MB, Opset 22) + `yolo11n_opset21.onnx` (10,7 MB) im **Container**, nicht im Repo | onnxruntime 1.19 kann nur Opset 21 → **Konvertierung ist Pflicht**, nicht optional |
| ffmpeg / ffprobe | System-Abhängigkeit, nicht per pip | Install muss `apt`-Prüfung machen, sonst scheitert der erste Stream |
| Venv | nutzt das Container-Venv `/opt/venv-a0` | Install-Script darf kein eigenes anlegen — oder bewusst unterscheiden Container vs. Host |
| Config + Aufnahmen | `config.json` + `recordings/` sind **Nutzerdaten** | Uninstall muss fragen: löschen oder behalten? |

### Stolpersteine, die aus der Projektgeschichte bekannt sind

- **Opset-Konvertierung ist der klassische Stolz.** Wer nur
  `pip install` + Modell-Kopie macht, bekommt beim ersten Start einen
  Laden-Fehler statt einer Kamera. Weg steht in MEMORY.md
  (`onnx` Paket + `version_converter.convert_version(model, 21)`).
- **OpenCV kann YOLO11 nicht importieren** (Concat-Node-Fehler) →
  onnxruntime statt `cv2.dnn`, sonst läuft der KI-Pfad nicht.
- **ffprobe-Prüfung beim ersten Stream** — ein Install ohne echte Kamera
  ist nicht verifiziert. Abnahme braucht Hardware.

### Was das Script leisten sollte

**Install:** Voraussetzungen prüfen (ffmpeg, python, venv) → Abhängigkeiten
richtig installieren → mediamtx beschaffen (gepinnte Version) → Modell
beschaffen **und konvertieren** → Verzeichnisse anlegen → ersten
Health-Check fahren. Jeder Schritt mit sprechendem Fehler statt
Traceback.

**Uninstall:** erst **alle** laufenden Prozesse stoppen (uvicorn,
Watchdogs, KI-Loops, mediamtx, Test-Publisher) — sonst bleiben Waisen wie
der 3-Tage-ffmpeg hängen → optional Aufnahmen/Config erhalten → auf
Wunsch das Arbeitsverzeichnis mit weg.

**Nebst der Ablage:** Im Container-Wurzelverzeichnis liegen Testskripte
aus vergangenen Sessions (`qr_decode.py`, `ki_ui_test.py`,
`accordion_test.py`, `playwright_shot.py`, `ki-e2e-test.sh` …). Uninstall
kann die kennen oder das Aufräumen gleich mitanbieten — sie gehören nicht
zum Inventar.

---

## ✅ Erledigt (Überblick, Details in MEMORY.md + memory/)

- RTSP-Streaming · Bewegungserkennung · Alarm-Aufzeichnung · Timeline ·
  Zonen-Editor · Speicherverwaltung · ONVIF-Scanner (Backend)
- KI-Objekterkennung (YOLO11) · KI→Alarm-Kopplung · Auslöser-Dropdown
- MJPEG-Auto-Restart (Tod / Stall / Idle) — 62-Sekunden-Bug behoben
- Multi-KI mit fairer CPU-Aufteilung · MJPEG-Fan-out (2+ Clients)
- Auto-Probe + Auto-Play bei Kamerawechsel · Kamera-hinzufügen als Modal
- App-Log-Panel · Stream-Lebensdauer · Alarm-Checkbox-Fix
- **Auto-Discovery beim Kamera-Hinzufügen** (ONVIF-Scan, RTSP-Pfad-Rater,
  RTSP-Vorab-Check, Duplikat-Schutz)
