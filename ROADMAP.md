# ROADMAP — SchorschisDVR

**Stand: 31. Dezember 2026** — Standalone-Release läuft produktiv auf drei Boxen (Homelab + Garten-PC + Rock 3C), Public-Repo sauber. i18n (DE/EN) komplett, resizebare Panels, Server-Stats, Settings-Panel, Event-GIFs mit Background-Prebuild, Dauer-Snapshot aus Ring-Buffer, Firmware-Analyse .252, **NPU-Backend (RK3566/Rock 3C, YOLOv8n auf der Hardware-NPU via Sidecar)**.

> Für Einsteiger: erst [`README.md`](README.md) lesen. Diese Roadmap hält fest, **was läuft**, **was offen** ist und **wie es dazu kam**.

---

## 📍 Aktueller Stand (Dezember 2026)

### Läuft produktiv

| Baustelle | Zustand |
|---|---|
| **Deployment** | Standalone-Container (Host-Netz), `install.sh`/`uninstall.sh`, Docker oder native + systemd; **Mount-Probe + `--data`** für VM-Fälle (16.12., `42dca59`) |
| **Zwei Boxen** | Homelab + Garten-PC, beide per SSH-Deploy-Key aktuell zu halten |
| **Streaming** | MJPEG (einzige Ansichts-Methode) über den **Zentral-Proxy** (MediaMTX) — eine RTSP-Session pro Kamera, alle Consumer lesen lokal |
| **WebSocket-MJPEG** | **`/ws/mjpeg/<cam_id>` (21.12., `1fc076b`/`f3f6201`)** — MJPEG über WebSocket statt multipart. Umgeht das ~6er-Verbindungslimit von HTTP/1.1 in Chromium (WS zählen NICHT gegen dieses Limit) — therefore skaliert das Mehrkamera-Raster auf beliebig viele Kacheln ohne Quemen. Gleiche Fan-out-Queue + Idle-/Stall-Guard wie der REST-Endpoint. MJPEG-REST bleibt für Nicht-WS-Clients. |
| **Quell-Adapter** | **go2rtc (19.12., `06d11ff`)** — schlafender Adapter für Camera-Protokolle außerhalb RTSP/SRT/ONVIF (WebRTC/WHEP, USB/V4L2, HTTP-JPEG, RTMP, Datei, private Protokolle). Ports 8556 (RTSP-Output) + 1984 (API, loopback). Liest Quellen aus `app/go2rtc.yml`. **Kein Ersatz für MediaMTX** — aktive Kameras brauchen ihn nicht. |
| **Kameras** | 5 registriert; ONVIF-Discovery, Token-Refresh, Idle-Freigabe, Probe-Substream-Fallback |
| **KI** | YOLO11n (onnxruntime, CPU), Live-Overlay + Alarm-Aufnahmen; Event-Liste mit **Auslöser-Filter** (14.12.); Modell wird beim Install eingerichtet |
| **Aufnahme/Timeline** | Rolling + Event-Recording, Slot-Timeline mit Clip-Navigation, Zeitraffer-Export (liest Rolling-Segmente), **Dauer-Snapshot** (11.12.) + **Wochen-Timelapse** (17.12., `25bd4b0`): automatisch 1 kompakter Clip pro Woche aus den Standbildern |
| **Ton** | Echtzeit-Audio per WebSocket (s16le 48 kHz); **über den Zentral-Proxy** bei G711-Quellen, direkt bei AAC (Track-Check + No-Data-Fallback, 16.12., `2eabbc7`) |
| **Historie** | Aggregierte Chronik (Motion-Snapshots, 📸 **Snapshots mit eigenem Badge** 16.12. `9a40bfa`, Alarm-Clips, KI-Events) + Vorschaubilder + Jump-to-Event |
| **UI** | **Badges pro Kamera** im Menü (🛡/📺/📡/⏺/🧠/📸), Panels als Modals, Versions-Badge mit Auto-Reload; **Mehrkamera-Raster**: Kachel-Klick = Stream an/aus, nur erreichbare Kameras (18.12., `3485976`); **WebSocket-Canvas-Rendering** (21.12., `1fc076b`), **sig-basiertes gridLoad** (kein Blinzeln, `bc64997`), **Live-State-Header** (hängen nicht fest, `a7471bb`) |
| **Steuerung** | PTZ (inkl. GLY/NAV-Sonderfälle), ONVIF-Imaging, Audio-WebSocket |
| **Public-Repo** | `schorsch-hub/schorschisdvr` — saubere Historie, keine echten Geräte-Daten |

### ✅ Erledigt 31.12.: NPU-Backend (RK3566/Rock 3C) — YOLOv8n auf der Hardware-NPU

Mikes GO: „kannst du die NPU des Rock 3C für SchorschisDVR nutzbar machen?"
AgentZero hatte die NPU schon getestet (devfreq fde40000.npu, 600–900 MHz,
rknn_server läuft, kein /dev/rknpu-Node nötig).

- **NPU-Sidecar** (`tools/npu_sidecar.py`, Python 3.11 auf dem Host):
  Die rknnlite-C-Extensions sind für Python 3.11 kompiliert, das
  Docker-Image nutzt 3.12 → Inferenz läuft in einem Sidecar-Prozess
  (RKNNLite + rknn_server), die App schickt JPEG-Frames per TCP-Socket
  (Längen-präfixiert) und erhält Detections als JSON. YOLOv8-Postprocessing
  mit DFL-Decode (Softmax über 16 Bins). systemd-Service
  `npu-sidecar.service` (auto-start, restart on failure).
- **Backend-Auswahl** (`YoloNpuSidecarDetector`): `DVR_KI_BACKEND=npu`
  + `NPU_SIDECAR_HOST/PORT` (Default 127.0.0.1:8181) → Sidecar, sonst
  ONNX-CPU. Fallback auf ONNX bei Sidecar-Fehler.
- **Dockerfile**: Radxa-Repo (`bookworm`, nicht `rk3566-bookworm`) für
  `python3-rknnlite2` + `rknpu2-rk356x` (fault-tolerant, `|| true` —
  auf x86 läuft der Build trotzdem). venv mit `--system-site-packages`.
- **Verifiziert auf dem Rock 3C:** Inferenz 0.149 s (Test-Bild, 6.7 fps),
  live: 0.9 Inferenzen/s, Ø 169 ms, KI läuft auf der .59. Das Modell
  `yolov8n.rknn` kommt aus dem rknn_model_zoo (INT8, rk3566).

### ✅ Erledigt 27.12.: Firmware-Analyse .252 + Creds-Fix (Proxy/Rolling-Buffer wieder live)

- **Firmware-Analyse (XM535_X6E-WEQ_8M, V5.07.X02.20250906):** ZIP mit
  6 separaten u-boot-Images (Linux 3.10.103+, ARM; mtdparts boot/kernel/
  romfs/user/custom/mtd; `verify=n` → keine Signaturprüfung; TFTP-Flash-
  Befehle in u-boot.env). user-x = squashfs mit Sofia-ARM-ELF + Web-Viewer
  + Squirrel-Skripte (PTZ/RS485). ONVIF komplett. AgentZero/ARTEX-Sparring:
  FW-Update per Web-Admin möglich (nur Original-FW für Hardware-Revision,
  vorher mtd-Backup), Umbau nur für erfahrene Reverse-Engineer (Brick-Gefahr).
- **Live-ONVIF-Check:** .252 läuft auf **V5.04.R02 (21.06.2021)** — die
  V5.07-Datei (06.09.2025) ist die neueste bekannte. `identify()` mit den
  neuen Creds (Tecci123) liefert GetDeviceInformation + GetStreamUri
  (admin/tlJwpbo6-Token-URL). Beide Streams sind 2304×2592 HEVC (kein
  echter Substream) — erklärt die CPU-Last.
- **Creds-Fix (Proxy/Rolling-Buffer):** Nach Creds-Wechsel stand die
  Config-URL noch auf `admin:@` (leeres Passwort) und `cred_file` war
  `None` → `rtsp_url_with_creds` gab die URL unverändert zurück →
  Proxy `ready: false`, Rolling-Buffer `ok: false`. Fix: `admin:@` aus
  allen 4 URLs entfernt + `cred_file` auf absoluten Pfad
  `/data/creds/onvif_192_168_100_252.env` gesetzt → Proxy `ready: true`,
  Rolling-Buffer läuft. **Lektion:** `cred_file` muss absoluter Pfad sein
  (`creds_store.save` gibt `str(path)` zurück); nach Creds-Wechsel muss
  die Config-URL frei von Userinfo sein, sonst greift der Creds-Einbau nicht.

### ✅ Erledigt 26.12.: Dauer-Snapshot aus Ring-Buffer + Code-Optimierung

Mikes Auftrag (26.12.): „können wir auch einen dauer-snapshot ohne mediamtx-proxy bewerkstelligen (z. B. frame ausm ring-buffer?)"

- **Dauer-Snapshot aus Ring-Buffer** (`19ff799`): `snapshot_now` und der
  Dauer-Snapshot-Loop ziehen Frames zuerst aus dem neuesten
  TS-Segment im Rolling-Buffer (`<recordings>/buffer/<cam>/`) statt
  einer eigenen RTSP-Session. Fallback auf RTSP-Direktabfrage bei
  fehlendem Buffer. Vorteil: keine Kollision mit Live-View/Aufnahme
  auf Ein-Session-Kameras (z. B. Garten-.252), funktioniert ohne
  MediaMTX-Proxy. Nachteil: ~1 Segment (~2–5 s) Lag — für Dauer-
  Snapshots vernachlässigbar.
- **Code-Optimierung** (`664181c`): `_gif_prebuild_once` File-IO
  (glob/stat/is_dir) in `asyncio.to_thread` ausgelagert (Event-Loop
  blockiert nicht mehr bei vielen Events); `snapshot_from_buffer` +
  `snapshot_now` schreiben direkt ins Zielverzeichnis (kein tmp +
  read_bytes/write_bytes mehr). Beide Boxen deployed, Health ok.

### ✅ Erledigt 23.12.: i18n (DE/EN) komplett + resizebare Panels + Server-Stats + Settings-Panel + Bug-Fixes

Mike-Session am 23.12. (Urlaftsbeginn, „vibe coding" — 10 Commits, alle deployed + Browser-/Health-verifiziert):

- **i18n-Framework + Wellen 1–4** (`b71b0c2`/`93f5f2e`/`b472962`/`04c68f4`):
  `data-i18n`-Attribute + `I18N`-Objekt (de/en) + `applyLanguage()` +
  `initLanguage()` (lädt aus settings.json) + `t()`-Helper für dynamische
  JS-Texte. ~200 data-i18n + 165 t()-Aufrufe: Header, alle 14 Panel-Titel,
  Panel-Inhalte (Labels/Formulare/Hilfetexte), dynamische Statuszeilen/
  Alerts/Confirm-Dialoge. UI-Durchübersetzung komplett. Sprachwechsel
  persistiert in settings.json.
  **Kritische Regel (zweifacher Bug-Fund):** `data-i18n` NIE direkt auf ein
  Element mit Kind-Elementen setzen — `applyLanguage()` setzt textContent und
  zerstört sonst Controls (Select/Input) bzw. den Close-Button (Raster-Panel
  `07b5a04`, add-panel). Text immer in child-`<span data-i18n>` packen.
- **Settings-Panel** (`6f39aa3` + CSS-Fix `80ac2c6`): ⚙️-Panel mit UI-Sprache
  (de/en), KI-Modell (Pfad + Inferenz-Auflösung + Live-Status), Server-Pfade
  (read-only, Env-driven). Persistent in `settings.json` (Bind-Mount).
  CSS-Fix: Panel fehlte im display:none-Block → war immer sichtbar.
- **Resizebare Panels** (`16956d8`): `resize: both` + Eck-Griff unten rechts.
  Maximieren (Doppelklick) auf Mikes Wunsch sofort wieder raus (`5473623`).
- **Server-Auslastungspanel** (`6501e79`): `GET /api/system/stats` —
  CPU-Load (os.getloadavg + Cores), RAM/Swap (/proc/meminfo), Disk (statvfs),
  App-RSS (/proc/self/status). Kein psutil nötig. UI: 3 Balken unter dem
  Kamera-Menü, 10s-Poll, Farbcodierung <60/85%.
- **Live-View Auto-Neustart** (`c6b7eae`): Nach „Übernehmen" der
  View-Einstellungen (Kamera-Dialog) startet der Stream automatisch neu —
  kein manuelles Stop+Play mehr.
- **Doku** (`5f0c752`): README + RELEASE-NOTES v1.4.

### ✅ Erledigt 22.12. (Spätabend): Garten-Cam .252 — Direkt-Betrieb + Creds-Fix

- **Stromzyklus** (Mike, morgens 23.12.): Cam sendete seit 21:01 korrupte
  H265-Frames (13.425 Decode-Errors), Reboot über Web-Viewer brachte sie
  nicht zurück („cam-server is down"). Nach Stromlos-Zyklus wieder live.
- **401 am Proxy-Pfad** (23.12. ~18:40): Nach dem Reboot fehlte die
  Creds-Datei `/data/creds/onvif_192_168_100_252.env` → MediaMTX-Source
  bekam 401. Mike lieferte User/Pass, Datei neu angelegt. **Wichtig:**
  creds_store.py liest `USER`/`PW` (nicht RTSP_USER/RTSP_PASS).
- **Entscheidung Mike:** .252 läuft **direkt** (ohne Proxy) — 2 Streams
  gefunden, Bild läuft. Proxy-Pfad bleibt auf Eis. Decode-Error-Spam im
  MediaMTX-Log (~24/min, nur Source-Track) bewusst akzeptiert.

### ✅ Erledigt 22.12.: Timeline Mehrtages + Snapshots in der Speicherverwaltung + Bug-Fixes

Mike-Session am 22.12. (6 Commits, alle deployed + verifiziert):

- **Timeline Mehrtages-Ansicht** (`94b59b5`): Tabs Heute/Gestern/Woche
  über dem Strip. Backend `build_timeline(day, days)` filtert nach
  Tag(e); API `/timeline` + `/timeline/clips` mit day/days. Garten-PC:
  Woche zeigt jetzt 58 Clips (vorher nur 1 — die 15.12.-Clips waren
  unsichtbar gefiltert).
- **Timeline-Bugs** (`e6dfd18`): nav-Endpoint fehlte seit dem
  HLS/WebRTC-Cleanup (12.12.) → „Nav fehlgeschlagen"; Doppel-`id`
  (Zwei `<video id="tl-video">`) → Clip-Klick traf das versteckte
  Zeitraffer-Video, Player blieb leer. Beides gefixt.
- **Storage-Policy-Feld-Overwrite** (`48d4711`): Policy-Felder wurden
  im 5s-Poll überschrieben (Eingabe des Nutzers floh). Fix: Felder nur
  setzen, wenn das Panel NICHT offen ist.
- **Snapshots in der Speicherverwaltung** (`426747b`): Anzahl + Größe
  werden jetzt angezeigt (vorher unsichtbar: Garten-PC 27752 Snapshots/
  3.8 GB!); Aufräum-Button löscht sie mit.
- **Snapshot-Alter-Limit** (`7cbb152`): `snapshot_max_age_days` in der
  Policy (default 30) — Auto-Cleanup löscht Snapshots älter als X Tage.
  Storage-Panel-Feld zum Einstellen (0 = nie).
- **Timeline-Leer-Text** (`32034f2`): „Keine Aufnahmen gestern" statt
  falschem „heute" (Text hängt am Tab-Range, nicht an days).

### ✅ Erledigt 21.12.: WebSocket-MJPEG + Raster-Härtung + Traversal-Cam-Fix

Mikes GO + mehrere Bug-Fund-Runden am Mehrkamera-Raster:

- **WebSocket-MJPEG** (`1fc076b`/`f3f6201`): `/ws/mjpeg/<cam_id>` — MJPEG über WebSocket statt multipart/x-mixed-replace. Umgeht das ~6er-Verbindungslimit von HTTP/1.1 in Chromium (WS zählen NICHT gegen dieses Limit). Kacheln rendern auf Canvas (gridWsStart/Stop), gridLoad rebindet WS bei rebuild. **Live-verifiziert:** alle 4 Kacheln 84-100% non-black.
- **Raster-Bugs** (`7493389`/`4a3c9bd`/`d80c212`): MJPEG-Consumer über MediaMTX-Proxy (vorher: jeder ffmpeg an eigene Kamera-Session → max 2 gleichzeitig); Klick schaltete ALLE aus (weicher Guard statt strikt `running`); adaptive polling als Zwischenlösung.
- **Polling wieder 5s** (`7abdaff`): WS-Streams machen das adaptive Drosseln überflüssig.
- **Blinzeln weg** (`bc64997`): gridLoad nur bei Listen-Änderung (sig-basiert), nicht mehr jeden 5s-Tick.
- **States hängen nicht fest** (`a7471bb`): gridRefresh zieht Header (State-Text + Dot) live nach.
- **Traversal-Testcam-Fix** (`e71997b`): `../evil` aus config.json entfernt + Query-Fallback-Endpoint `DELETE /api/cameras?id=../evil` (Pfad-Endpoint kann Traversal-IDs nicht matchen).
- **Clean-Snapshots + Sparmodus** (`ece3db7`): Frigate-Muster (clean Store + Annotation on demand) + Shinobi-Sparmodus-Preset (640px/8fps).
- **VM-Install-Fixes** (`76ea04d`–`66c6206`): ensure_packages (ffmpeg/python3.X-venv selbst installieren), venv-Rest-Bereinigung, venv-verify/203-EXEC-Fix, ONVIF-Scan-Subnetze (eigene Interfaces + Kamera-Netze).

### ✅ Erledigt 19.12.: go2rtc-Quell-Adapter + Feature-Recherche (A0) — `06d11ff`

Mikes GO: „Können wir auch go2rtc einbauen?" → **Option B: schlafender
Quell-Adapter NEBST MediaMTX** (nicht als Ersatz).

- **Warum:** der MediaMTX-Stack deckt nur RTSP/SRT/ONVIF ab. go2rtc
  (vom Frigate-Autor) liest fast jede Camera-Quelle (WebRTC/WHEP, USB,
  HTTP-JPEG, RTMP, Datei, ~20 private Protokolle) und stellt sie als RTSP
  bereit. Die 6 produktiven Kameras liefern alle RTSP/ONVIF → go2rtc
  läuft bewusst schlafend, bis eine Sonder-Kamera dazukommt.
- **Integration analog MediaMTX:** `app/go2rtc.yml` (api :1984, rtsp
  :8556, webrtc/rtmp aus), `testsrc.sh` startet ihn + Watchdog, Dockerfile
  COPY yml + Binary per Bind-Mount (`/data/go2rtc`, 6 MB), Compose-Env
  `DVR_GO2RTC_API_PORT`/`DVR_GO2RTC_RTSP_PORT`, `install.sh` liefert das
  Binary mit (SHA-geprüft, Dialog-Option default ja).
- **Kritische Lektion:** go2rtc braucht das `-c`-FLAG für die Config —
  ohne -c parst go2rtc die Datei NICHT und lauscht auf die Defaults
  :8554/:8555 (Konflikt mit MediaMTX im Host-Netz). Mit -c lauscht rtsp
  korrekt :8556 (verifiziert an beiden Boxen).
- **Dazu (gleicher Auftrag, A0-Recherche):** AgentDVR-Vergleich,
  **Frigate-Feature-Analyse** (`docs/frigate-analyse.md`),
  **Shinobi-Analyse** (`docs/shinobi-analyse.md`) und der
  **Kamera-Protokolle-Diff** (`docs/kamera-protokolle-analyse.md`) —
  letzterer ist die Grundlage der go2rtc-Entscheidung.

### 🔒 Security-Entscheidung 19.12.: Auth kommt von aussen (Pangolin) — kein App-Login

Mikes Aussage: Homelab- und Garten-LAN sind über **Pangolin** (Reverse-
Proxy-Suite mit SSO) abgesichert. Damit ist die Auth-Frage aus dem
Security-Review (19.12.) geklärt: Die App hat **bewusst kein eigenes
Login** —wer unautorisiert ist, erreicht den Port gar nicht (Pangolin
TTY-Terminates vor 8091). Dokumentation + harte Merkschrift in README
("Abschnitt Datensicherheit"). **Kann sich ändern, wenn:** die Box je
ohne Pangolin exponiert wird (direkter Portforward/anderes LAN) → dann
zuerst App-eigene Auth nachrüsten.

Bereits umgesetzt aus demselben Review (`627bedf`): cam_id-Validierung
(Traversal), URL-Encoding + escapeHtml (XSS), to_thread für Alarm-Thumbs.

### 🟡 Offene Ideen (nicht beauftragt, priorisiert)

0. **Gemerkt 22./23.12. (Mikes Auftrag, warten auf GO):**
   - **YOLO-Hebel** (CPU-Optimierung, 3 Schrauben): Inferenz-Auflösung 320px
     (schon einstellbar im ⚙️-Panel), **ROI pro Kamera** (KI schaut nur auf
     Ausschnitt — größter Hebel, nächster sinnvoller Schritt), intelligente
     Frame-Skips (ki-fps existiert schon; „bei Motion mehr Frames, bei Ruhe
     weniger" verdrahten).
   - **Frigate-Prio 2-4**: Retain-Tiers, Zonen-Inertia/Loitering, Review-Grid.
   - **Audio-over-Proxy Live-Test** (WIP-Commit `43d96e5`, nur lokal).
   - **WS fürs Live-View** (Empfehlung: bleibt auf MJPEG, WS nur fürs Raster).
   - **Backend-Fehlermeldungen i18n** (ffprobe/ONVIF-Fehler sind noch deutsch
     —Backend müsste Keys senden; für normale Bedienung reicht Frontend-i18n).
   - **AgentZero-Sparring 24.12. — backlog:**
     - **Privacy-Masken / Datenschutzzonen** (Rechtecke ins Live-Bild, von
       YOLO/Aufnahme ausgenommen oder verwischt; DSGVO + weniger Fehlalarme
       + CPU-Sparung). Mittel/Hoch. Baut auf Zonen-Editor + Overlay.
     - **Zeitgesteuerte Aufnahme-/Detektionsfenster** (pro Kamera planbar,
       z. B. Mo–Fr 22–06; außerhalb Leerlauf → CPU-/Speicher-Entlastung).
       Niedrig–Mittel/Hoch. Überschneidung mit Kontext-Regeln (die steuern
       schon Zeitfenster für Alarmierung — auf Aufnahme/KI erweitern).
     - **Eingehende Webhook-Trigger** (geschützter /webhook/trigger-Endpoint
       für externe Sensoren: Türkontakt, Taster, Home Assistant → Snapshot
       oder kurze Aufnahme). Niedrig/Mittel.
     - **Kamera-Standby (Deep Sleep)** (manueller Schalter pro Kamera:
       Decode + YOLO + Recording pausieren, optional nur MediaMTX-Proxy
       bleibt; CPU freischaufeln, z. B. Garten-PC nachts). Mittel/Hoch.
   - **Event-GIFs in der Timeline** (24.12., Mikes GO — ✅ erledigt,
     `9bdca79`/`e21e44c`/`a30d760`/`db96041`): animierte Mini-Vorschau
     (3–5 s, 160 px, 8 fps) pro Timeline-Clip statt nur ▶-Button.
     Backend: `/api/record/events/{cam_id}/{event_id}/gif` (ffmpeg-
     Palette-Pipeline, cached als preview.gif im Event-Verzeichnis).
     **Background-Prebuild** (`db96041`): alle 60 s werden die GIFs der
     neuesten N Events pro Kamera vorgebaut (Settings `gif_prebuild` +
     `gif_prebuild_count`, default an/10) → Timeline hat sie instant.
     Routing-Fix (`e21e44c`): GIF-Endpoint muss VOR dem {file}-Pattern
     registriert sein (FastAPI matcht in Reihenfolge).
1. **Benachrichtigungen bei Alarm** (Telegram/Push/Webhook) — `on_event`-Callback existiert, Verdrahtung fehlt. *A0-Ranking 6.12.: höchste Priorität.*
2. ~~**Kamera-Rückkehr-Restart**~~ — ~~Kamera nach LAN-Ausfall automatisch neu starten (Watchdog-Fall „Power zurück, DVR merkt nix“).~~ ✅ **erledigt 10.12. (8a43fed)**: ReachabilityProber erkennt offline→online und startet den MJPEG-Stream automatisch neu, wenn kein Stream läuft und die Kamera enabled ist.
3. **KI-Slot-Priorität** — bei knappem CPU-Budget: welche Kamera inferiert zuerst.
4. **Home/Away-Schaltung** — zu Hause stumm, unterwegs scharf (manuell oder per WLAN-Pickup).
5. **Falschalarm-Review** — KI-Events mit Konfidenz + Daumen-Runter, daraus Zonen-Empfehlungen.
6. ~~**Ton über den Zentral-Proxy**~~ — ~~Mikes Wunsch (13.12.): „ein synchroner Audio-Ton über den Proxy wäre super".~~ ✅ **erledigt 16.12. (2eabbc7)**: G711 via MediaMTX-Proxy, AAC direct, No-Data-Fallback. Live getestet (.55 G711 über Proxy, .59/.61 AAC direct).
6. **Speicher-Traffic-Licht** — Belegung + Resttage-Projektion im Storage-Panel (`/api/storage/usage` existiert; Rolling-Buffer hat seit 8.12. eine GB-Obergrenze `buffer_max_gb`).
7. **Kamera-Gesundheits-Ticker** — Stillstands-Alert pro Kamera (> 10 min ohne Frame). *A0: einfacher, sofortige Sichtbarkeit bei stummen Ausfällen.*
8. ~~**Container-Zeitzone**~~ — ✅ **erledigt 6.12.** (eigene Zeile unten; Mikes Auftrag): `TZ=Europe/Berlin` + localtime-Mount.
9. ~~**Synchroner Ton über MediaMTX**~~ — ✅ **erledigt 16.12. (2eabbc7)**: Gleiche Story wie Punkt 6 — G711 läuft über den Proxy, AAC bleibt direkt (Medien-MTX macht deren Track für RTSP-Leser stumm). Live getestet mit 3 Kameras, gemergt + deployed.
10. ~~**Config-Export/Backup**~~ — ✅ **erledigt 7.12. (53c6d74)**: Export/Restore mit App-Neustart (A0-Lücken-Auftrag).

### 🟢 Frische Ideen aus dem A0-Sparring (16.12. ~23:50, nemotron-120B — Mikes Auftrag "merk dir das für später")

AgentZero hat mit Projekt-Kontext + Ausschluss der o.a. offenen Punkte 7 frische
Ideen geliefert. **Schorschis Einschätzung** (Sparring, nicht 1:1):

1. **Ein-Klick-Beweis-Paket** — Button am Event → ZIP mit Clip, 3 Snapshots,
   Metadaten (ISO-Zeit, Kamera, Objekte, SHA-256). Versicherungs-/Polizei-Szenario.
   *Schorsch: ✅ Top-Kandidat für nächsten Sprint — baut auf bestehender
   Export-Pipeline auf, wenige Stunden, sofort sichtbarer Wert.*
2. **Story-Mode** — Alarm-Events zu „Story-Karten“ pro Zeitfenster gruppieren
   (z. B. *15:02–15:04 Lieferant am Hoftor* mit verknüpften Clips + YOLO-Klassen).
   Neues `event_clustering.py`, `story_id` auf Events, neue UI-Ansicht.
   *Schorsch: echtes Differenzierungsmerkmal, mittlere Komplexität — nach #1.*
3. **Audio-Trigger-Log (Sound-Events)** — bei auffälligen Geräuschen (Klingel,
   Hund, Glas) 3–5 s-Clip + Label. YAMNet-ONNX auf der Audio-Pipeline, eigene
   `audio_event`-Tabelle + Badge in der Chronik.
   *Schorsch: frischer als A0 weiß — die Audio-Pipeline ist JETZT produktiv
   (2eabbc7), Rohstoff läuft gratis in die Queues. Aber zweites ONNX-Modell
   = extra CPU + Download. Bester Langfrist-Kandidat.*
4. **Stimmungs-Zeitraffer (gewichtet)** — Time-Lapse, der bei viel Bewegung
   kürzere Schnitte macht, bei Stille schneller zieht. Python generiert
   dynamischen FFmpeg-Filter-Graph (`setpts` variabel) aus Motion-Score.
   *Schorsch: günstig (Time-Lapse-Export + Motion-Scores existieren), nette Spielerei.*
5. **Adaptive Zonen-Lupe im Live-View** — Zone markieren, bei Motion poppt
   gecroptes PIP auf (via MediaMTX-Hub, keine 2. Kamera-Session).
   *Schorsch: geht dank Proxy, aber 2. Consumer + PIP-UI = Nischen-Feature.*
6. **Blind-Spot-Detektor** — nach 48 h Motion-Daten Heatmap-Overlay, wo im Bild
   nichts passiert (tote Winkel). *Schorsch: Einmal-Wert, wenn's sich ergibt.*
7. **Semantische Clip-Suche** („Zeig mir rotes Auto mit Person") — YOLO um
   Farb-/Attribut-Head erweitern + FAISS-Index.
   *Schorsch: ❌ Forschungsprojekt, nicht Feature — Stock-YOLO11n-ONNX, kein
   Training geplant. FAISS-Index obendrauf. Überkill.*

**Einig mit A0:** zuerst #1 (Beweis-Paket), dann #2 (Story-Mode).
A0 bietet an, die Tech-Spez für beide durchzugehen (steht offen).
Mikes Auftrag: "merk dir das alles mal für später :o)" (00:03).

### Klein / kosmetisch

- `kitest169`-Publisher läuft ad hoc (nicht per Supervisor) — nur relevant, wenn der Pfad öfter gebraucht wird.
- Inline-URL-Credentials an zwei Kameras (`.59`, Tapo `.66`) — functional, aber Klartext in der config.json; ideal wäre `cred_file` wie die anderen (A0-Sparring 6.12.).

---

## ✅ Erledigt 17.12.: Wochen-Timelapse (automatisch) — `25bd4b0`

Mikes Überlegung: Dauer-Snapshot-Standbilder pro Woche automatisch zu
EINEM kompakten Clip zusammenfassen. Neu: `app/camera/weekly.py`
(WeeklyTimelapse: Build mit Subsampling auf ≤1800 Frames → ~90-s-H.264,
Scheduler stündlich für die letzte abgeschlossene ISO-Woche, idempotent),
Pro-Kamera-Schalter `weekly_timelapse` (Default AUS, persistiert),
API (Liste/Build/Download/Toggle), UI (Schalter im Aufnahme-Menü +
Wochen-Archiv mit Vorschau im Zeitraffer-Panel). Live-Test fuzo W50:
1295 Frames → 64,8 s / 3,7 MB. Siehe Memory 17.12.

---

## ✅ Erledigt 14.12.: KI-Event-Liste — Filter + Refresh-Bug

Zwei zusammenhängende Nachschärfungen am KI-Panel, beide aus Mikes
Live-Feedback.

### Event-Liste zeigt nur gefilterte Events (`91a9b63`)

Mikes Wunsch: „zeig nur die gefilterten KI-Events in der Liste, wenn
Filter aktiv, sonst alle". Die Event-Liste filtert jetzt client-seitig
gegen die Auslöser-Klassen: aktiv → nur Events mit mind. einer
treffernden Klasse, leer → alle. `kiTriggerSet()` rendert sofort, ohne
auf den 5-s-Refresh zu warten. Der Server-Endpunkt `/api/ki/events`
bleibt unverändert (alle Events werden weiterhin protokolgiert) —
Filterung ist reine Ansicht.

### Filter wurde vom 5-s-Refresh weggerissen (`1027441`)

Mikes Bug-Fund: „die Liste wird allgemein nicht aktualisiert, wenn ein
Filter gesetzt ist". Ursache: `kiRefresh()` übernahm bei **laufendem
Betrieb** (`fromServer = st.running`) die `trigger_classes`-Felder jeden
5. Tick von der Server-Config — ungespeichert = leer. Der Filter wurde
also jeden 5. Tick auf „leer" zurückgeschrieben und wirkte nie; die
Liste zeigte weiterhin alle Events. Gleiche Regel wie die von 9.11.
("setzt sich ständig zurück"), diesmal bei den Trigger-Chips:
`ki-trigger-classes` wird **nur beim Kamerawechsel** vom Server geladen,
manuelle Änderungen bleiben im laufenden Betrieb erhalten.

Beide Boxen auf dem neuen Stand, Playwright-Test: Filter bleibt an,
Liste zieht sich live weiter (top-Event wandert durch die 5-s-Intervalle).

---

## ✅ Erledigt 11.–12.12.: Proxy-Härtung — AnyPort, Relay-Wache, Routen-Restore

Drei Nachschärfungen, nachdem der Proxy produktiv lief — alles aus echtem
Betrieb an den beiden Boxen.

### Kameras ohne SDP-Ports: AnyPort (`0423378`)

Die Garten-Kamera (XM535, HEVC Main 2304×2592) nennt im SDP **keine
RTP-Ports**. MediaMTX lehnte das ab („server ports have not been provided.
Use AnyPortEnable") — der Pfad stand als `ready` mit Tracks da und lieferte
**0 Frames** (nur „decode errors").

Fix: `DVR_PROXY_ANYPORT_CAMS` (kommagetrennt, `kamera_id[=transport]`)
setzt für den Pfad `rtspAnyPort: true` (Transport bleibt explizit `tcp`).
Live-Abnahme: `.252` ready, MJPEG **6,7 MB/6 s** — der bisher beste Wert
auf dem Garten-PC.

### Relay-Wache: stumme Quellen-Relays starten neu (`d484c55`)

Das `.59`-Relay startete nur **einmal** beim App-Start (`sync_relays` im
Lifespan). Starb das ffmpeg danach — oder scheiterte der Start beim
Bootstrap, weil MediaMTX noch nicht bereit war — blieb der Pfad für immer
stumm: MediaMTX „no stream is available on path 'relay_cam_…'".

Jetzt prüft eine async-Wache (20-s-Intervall) die Relay-Prozesse und startet
abgestürzte neu (Backoff 15 s in `start_relay`). Registrierung über
`proxy_sync_camera`/`sync_relays`, Start im Lifespan, idempotent.

### Proxy-Routen versehentlich mitgelöscht — wiederhergestellt (`c1b304d`)

Beim HLS-Cleanup (`dfb7355`) waren `proxy/status`, `proxy/refresh` und
`proxy/enable` mit dem Block weg — die UI meldete „Proxy-Status nicht
lesbar“, im Dialog `404 / {"detail":"Not Found"}`. Aus `8a77f4f`
wiederhergestellt (ohne den WebRTC-Teil); alle drei Routen live geprüft
(Status mit echten Werten, Refresh, Enable aus→an → `ready=true`).

**Lektion (zweites Mal, nach `add_camera`):** Bei großen Lösch-Blöcken die
Routen-/Methoden-Liste vorher-nachher diffen, nicht nur den Diff lesen.

### Offline-Start ohne Restart-Schleife (`371a4a6`)

MJPEG-Start prüft die Proxy-Bereitschaft: Offline-Kamera → **kein** ffmpeg
(war: 404-Restarts alle 1–8 s), Zustand bleibt `connecting` mit Fehlertext,
der Watchdog übernimmt bei Rückkehr. Autostart wartet parallel (max 8 s).
(Deutlich ausgeführt im Performance-Abschnitt unten.)

### Ports konfigurierbar (`8a77f4f`)

`DVR_APP_PORT` und `DVR_MMTX_*` (RTSP/RTMP/HLS/API/…) kommen aus der
Umgebung, damit eine **zweite Instanz** parallel zur produktiven läuft
(gebraucht für den echten Fresh-Install-Test; siehe „Nicht getestet" im
install.sh-Abschnitt).

### Deploy

Beide Boxen auf `c1b304d`; Garten-PC per SSH inklusive Build deployed und
verifiziert (MJPEG `.252` 6,7 MB/6 s).

### Doku: aktuelle Screenshots (`61c1850`)

Die README-Bilder waren vom 6.12. und zeigten die entfernten HLS/WebRTC-
Buttons. Neu aufgenommen (echte Instanz, Playwright): Live-View über den
Zentral-Proxy, KI-Panel, Kamera-Dialog mit Proxy-Schalter. Vor dem Commit
geprüft: Viewer rendert echtes Bild, keine Fehlertexte im DOM, Button-Leiste
ohne HLS/WebRTC. Veraltetes `ki-persist-home.png` entfernt.

---

## ✅ Erledigt 12.12.: HLS/WebRTC raus, synchroner Ton (direkt an der Quelle)

**Mikes Auftrag:** „nimm hls und webrtc komplett raus, mjpeg langt und ein
synchroner audio-ton übern proxy wäre super".

**Entfernt (≈2.180 Zeilen):**
- `app/camera/webrtc.py` komplett (Relay-Manager, WHEP-Proxy) — Modul gelöscht.
- HLS-Routen (`/hls/start|stop|index.m3u8|info|{segment}`) und die ganze
  HLS-Pipeline in `CameraManager` (`start_hls`, `_spawn_hls`, `stop_hls`,
  `_cleanup_hls`, `_hls_watchdog`, `note_hls_client_seen`, `hls_info`,
  `hls_window_seconds`, HLS-Felder an Camera/health_snapshot).
- Jump-to-Event und Timeline-DVR-Modus (beide bauten hls.js-Playlists).
- UI: HLS-/WebRTC-Buttons, `<video id="hls|webrtc">`, `hls.min.js`,
  `playHls`, `playWebrtc`, `webrtcToggleAudio`, `jumpState`, `tlDvr*`.

**Erhalten / verbessert:**
- Zeitraffer-Export bleibt, liest jetzt aber die **Rolling-Buffer-Segmente**
  (`source=buffer` statt `hls`).
- **Ton läuft weiter über den WebSocket** (Roh-PCM s16le 48 kHz mono), aber
  **direkt an der Kamera statt über MediaMTX**: MediaMTX listete den
  AAC-Track der `.61` zwar in seinen Tracks, ein RTSP-Leser dort bekam aber
  **0 Bytes** (nach 20 s Timeout hart gekillt, rc=137). Direkt von der Kamera
  kamen in 4 s 409 KB. Ursache ist das 8-kHz-AAC der GLY/NAV, das MediaMTX
  nicht sauber weiterreicht.
- **Sync-Fix im Client:** Der Browser reihte PCM-Blöcke bisher unbegrenzt
  aneinander — nach Netzhängern wuchs der Rückstand immer weiter, der Ton
  lief dem Bild dauerhaft hinterher. Jetzt: Rückstand > 1,5 s oder < −0,25 s
  → Puffer verwerfen und neu verankern.
- ffmpeg-Audio mit `-fflags +genpts+nobuffer -flags low_delay` gegen
  Aufschaukeln.

**Live-Abnahme (Homelab, .61):** MJPEG 6,0 MB/3 s (HTTP 200), Audio-WS
liefert in 12 s **10,5 s PCM** (≈ Echtzeit), Format-Header korrekt,
`/hls/*`, `/webrtc/*`, `/jump`, `/dvr` antworten 404.

**Unterwegs gefunden (eigene Fehler, behoben):** Beim Entfernen hatte ich
zuerst `CameraManager.add_camera` **und** die MJPEG-Stream-Route
mitgelöscht — der Container startete nicht mehr („no attribute add_camera")
und `/api/cameras/<id>/mjpeg` gab 404. Beides aus dem Backup
wiederhergestellt und per Routen-Liste geprüft (89 Routen, keine HLS/WebRTC).

---

## ✅ Erledigt 12.12.: install.sh liefert MediaMTX mit (Fresh-Install)

**Problem:** `install.sh` legte `$DVR_DATA_DIR/mediamtx` per `mkdir -p` als
**Verzeichnis** an — das Binary wurde nirgends beschafft. Ein frischer Stand
hatte damit zwar den Proxy-Code, aber keinen RTSP-Server: `testsrc.sh` meldete
„BINARY FEHLT“, jeder Consumer fiel still auf die Direkt-URL zurück. Bei
Ein-Session-Kameras (Garten-`.252`) ist das genau der Engpass, den der Proxy
lösen sollte.

**Fix:**

1. Neue Funktion `setup_mediamtx <data_dir>` in `install.sh`: lädt das
   offizielle Release **v1.12.3** (`mediamtx_v1.12.3_linux_amd64.tar.gz`),
   prüft **SHA-256** (`1be3ec04…5ed6`, am 12.12. gegen das Release-Asset
   gemessen und mit dem laufenden Homelab-Binary identisch), entpackt und
   installiert als **Datei** `$data_dir/mediamtx` (`0755`).
2. `mkdir -p .../mediamtx` entfernt — sonst hätte es die Datei blockiert.
3. Dialog: `Zentral-Proxy (MediaMTX, ~33 MB) einrichten?` (Default ja),
   erscheint in der Zusammenfassung.
4. Docker-Zweig ruft `setup_mediamtx` **vor** `compose up` auf (der
   Entry-Point startet `testsrc.sh` sofort und braucht `/data/mediamtx`).
5. Native-Zweig legt es ebenfalls nach `$DATA/mediamtx`; dort startet aber
   niemand MediaMTX (das Setup gehört zum Container) — die Consumer fallen
   weich auf Direkt-URL zurück.
6. `.env.example` dokumentiert jetzt `DVR_PROXY`, `DVR_PROXY_RTSP_TRANSPORT`,
   `DVR_PROXY_CAM_TRANSPORT`, `DVR_PROXY_RELAY_CAMS`; README hat einen
   Schnellstart-Abschnitt (`sudo ./install.sh --docker --yes`) und die
   erweiterte Env-Tabelle.

**Getestet (nicht nur geschrieben):**

- `bash -n install.sh` grün; Dry-Run zeigt die MediaMTX-Zeile in der
  Zusammenfassung.
- Funktion isoliert gegen `/tmp`: Download (16 MB), SHA ok, Binary
  `v1.12.3` startet, zweiter Lauf meldet „vorhanden — übersprungen".
- Negativfall „Verzeichnis an dieser Stelle" wird erkannt und nicht
  blind überschrieben.
- `PROXY_MODELL=no` überspringt sauber, ohne Verzeichnis anzulegen.
- Fresh-Layout-Simulation in leerem `/tmp/freshdata`: `config.json`,
  `mediamtx.yml`, `mediamtx` (Datei, `0755`), `recordings/`, `creds/`,
  `models/`, `testsrc/` — genau das, was die Compose-Mounts erwarten.

**Nicht getestet:** ein kompletter Fresh-Install-Container auf einer zweiten
Box (der Test-Container kollidiert im Host-Netz mit der laufenden Instanz auf
8091/8554). Auf dem Homelab ist die Datei-Annahme im laufenden Setup
gegengeprüft (`/data/mediamtx` ist eine Datei, `v1.12.3`, gleiche SHA).

---

## ✅ Erledigt 12.12.: Performance + echte Kameras wieder online

**Anlass:** Mike fragte nach Code-/Loop-Optimierung, danach kamen alle vier
IP-Kameras (`.59`, `.55`, `.61`, `.66`) wieder ins Netz — damit ließen sich
die Proxy-Pfade erstmals an echter Hardware abnehmen.

### Performance (gemessen, 1 KI + Live-View auf derselben Box)

| Metrik | vorher | nachher |
|---|---|---|
| `/api/cameras`, 20× parallel | 130 ms | **21 ms** |
| `/api/cameras`, einzeln | 8,3 ms | **2,8 ms** |
| KI-Stream-Dekodierung | volle Kamera-FPS | **5 fps** (~75 % weniger) |
| Motion-Stream | volle FPS | **6 fps** |
| App-CPU (5 Streams, ohne KI) | ~125 % | **~45–53 %** |
| Host-Load (avg 1 min) | 5,1 | 2,6 |

**Ursachen und Fixes:**

1. `proxy_status()` lief **synchron** (zwei blockierende `urllib`-Calls je
   Kamera) mitten im Event-Loop bei jedem UI-Poll. Jetzt `asyncio.to_thread`
   plus 2-s-Sammelcache für alle Pfade in einem Rutsch
   (`proxy_status_all()`); nach Pfad-Add/Delete wird der Cache invalidiert.
2. `webrtc.status_all()` holte die Pfadliste N-mal seriell → ein Call,
   Relay-Zustände lokal abgeleitet.
3. `mmtx_available()` war **für immer** gecacht — ein kurzer Aussetzer
   hätte WebRTC bis zum App-Neustart deaktiviert. Jetzt 10-s-TTL.
4. Consumer-Start ohne Bereitschaftsprüfung: MediaMTX legt den Pfad sofort
   an, ist aber erst Sekunden später `ready`; ffmpeg prallte mit 404 ab und
   der Watchdog zählte sinnlose Neustarts (CPU-Rauschen). Neu:
   `wait_ready()` vor MJPEG/HLS/Audio/KI/Motion, Autostart wartet parallel
   (max 8 s). Ist die Kamera offline, startet **kein** ffmpeg — Zustand
   bleibt `connecting` mit Fehlertext, der Watchdog übernimmt bei Rückkehr.
5. KI/Motion-Pipeline dekodierte die volle Kamera-Rate, obwohl der Loop nur
   jedes 5. Frame nutzte → `fps=5` bzw. `fps=6` in der ffmpeg-Kette.
6. ONNX-Runtime-Intra/Inter-Op-Spinning deaktiviert; KI-Durchsatz-Log
   (Inferenzen/s, Ø ms, Last %) ergänzt, damit „CPU ist hoch“ künftig messbar
   statt gefühlt ist.

### Proxy-Abnahme an echter Hardware — zwei echte Fehler gefunden

1. **Die `.55` flatterte** (`ready` ↔ `unexpected interleaved frame`).
   Ursache: MediaMTX-Transport `automatic`. Mit explizitem `tcp` steht der
   Pfad sofort. Neu: `DVR_PROXY_CAM_TRANSPORT` (`kamera_id=tcp,...`) in
   `standalone/.env`, per-Kamera > global.
2. **Die `.59` war über den Proxy komplett tot.** Ihre Kamera wirbt im SDP
   einen AAC-Track mit leeren config-Bytes aus; MediaMTX lehnt daraufhin die
   **ganze** Pfad-Konfiguration ab („invalid AAC config“), während ffprobe
   das ignoriert. Lösung: schlankes ffmpeg-Relay (`DVR_PROXY_RELAY_CAMS`),
   das die Kamera liest und **nur das Video per `-c:v copy`** in
   `relay_cam_<id>` publiziert; MediaMTX zieht diesen Pfad.
   **Wichtig:** Der Relay-Pfad wird zur Laufzeit per API angelegt — ein
   Prefix-Eintrag in `mediamtx.yml` greift nicht, MediaMTX matcht exakt
   (live widerlegt, kostete einen Anlauf).

### Rolling-Recorder

- Video/Audio per **Stream-Copy** statt Re-Encode: der libx264-Transcode
  blockierte den Segmentierer bei der `.61` vollständig („keine Ausgabe“),
  obwohl das Bild einwandfrei lief.
- Ton nur, wenn die Quelle eine Tonspur meldet; scheitert der Versuch mit
  Ton, wird es ohne Ton erneut versucht (Bild vor Ton).
- KI-decoder toleranter: `-err_detect ignore_err`, `+discardcorrupt`.

### Live-Ergebnis

Alle 5 Pfade `ready` (fuzo, `.55`, `.59`, `.61`, `.66` + Relay), Rolling auf
allen vier echten Kameras mit wachsenden Segmenten, KI an `.61` (~147 ms) und
`.66` (~288 ms), MJPEG-Streams liefern (`.61`: 8,8 MB/3 s, `.55`: 2,4 MB/3 s).

### Bewusst nicht geändert

- Rolling re-encodiert bei Bedarf weiter (Fallback `encode=True`), weil nicht
  jede Quelle MPEG-TS-taugliches Video liefert. Standard ist jetzt Copy.
- Der Rolling-Recorder ist **kein** Autostart — nach einem Recreate müssen
  Rolling/Motion/KI per API gestartet werden (bestehendes Verhalten).

### Deploy

Homelab: `1773e8b` healthy, Image == Repo. Garten-PC: Pull `aa377ce→1773e8b`
+ Rebuild (eine Kamera `.252`, keine Runner aktiv gewesen).

---

## ✅ Erledigt 11.12.: MediaMTX-Zentral-Proxy (Stufe 2, Mikes Auftrag)

**Ziel:** Eine RTSP-Session pro Kamera. MediaMTX zieht die Quelle einmal und
verteilt an alle Consumer (Live-View MJPEG/HLS, WebRTC-WHEP, KI, Motion,
Snapshot, Rolling, Audio). Ein-Session-Kameras (Garten `.252`, Tapo `.66`)
sollen damit aufhören, Sessions zwischen Consumern aufzuteilen.

**Umsetzung:**

1. Neues Modul `app/camera/proxy.py`: legt je Kamera einen MediaMTX-Pfad über
   die v3-API an (`cam_<id>`, Quelle mit Credentials/Token, permanent:
   `sourceOnDemand=False`). `consumer_rtsp_url()`/`consumer_rtsp_args()`
   liefern den lokalen Pfad + TCP, falls konfiguriert, sonst Direkt-URL
   (Auto-Fallback, wenn MediaMTX/DVR_PROXY aus).
2. Resolver in `rtsp.py` (`resolve_source_url`/`resolve_background_url`),
   eingehängt in alle Consumer: MJPEG/HLS, `record.py`, `motion.py`,
   `yolo_detect.py`, `audio_ws.py`, `webrtc.py` (Relay).
3. Kamera-Quellen-Hook: Token-Refresh + Transportwechsel + Stream-Wechsel
   rufen `proxy_sync_camera()` → Pfad-Update in MediaMTX.
4. Pro-Kamera-Schalter `proxy_enabled` (Kamera-Dialog): Pfad an/aus,
   persistent in config.json und Config-Export/Restore; Neustart-safe.
5. Sichtbarkeit: `🔗`-Badge im Kameramenü (bereit = grün, Pfad ohne
   Session = gedimmt), Status-API `/api/cameras/<id>/proxy/status`.

**Unterwegs gefunden (eigene Tests):**

1. **Source-Loop:** Der Resolver lieferte für den MediaMTX-Pfad die bereits
   proxyfizierte URL zurück — MediaMTX-Quelle = `rtsp://127.0.0.1:8554/cam_x`
   (Selbstbezug). Fix: `proxy_source_url()` und
   `resolve_background_url(cam, use_proxy=False)` erzwingen die echte Quelle.
2. **ffplay/ffmpeg-Rückkopplung:** Ohne `DVR_PROXY` war zunächst unklar, ob
   Direkt-URL-Logs wirklich direkte Prozesse beweisen. Neue Log-Zeile
   „Quelle …“ macht die Consumer-URL pro Start sichtbar.
3. **Status-API überschrieb UI-Schalter:** `proxy/status` gab immer den
   globalen `DVR_PROXY`-Wert zurück — Checkbox sprang nach dem Speichern
   wieder an. Fix: Per-Kamera-Flag hat Vorrang.
4. **Snapshot-Status-Race:** 10-s-Poll überschrieb die „📸 gespeichert“-
   Kurzmeldung. Epoch-Schutz (`snapEpoch`) im Frontend.

**Abnahme:** UI-E2E (Playwright) für Snapshot („Jetzt“, Dauer-Snapshot,
Stop, Race) und Proxy-Dialog (Checkbox, Badge, Config-Export `proxy_enabled`)
sowie Neustart-Persistenz bewiesen. **Nicht live bewiesen:** die vier
echten IP-Kameras — sie sind seit 11.12. vormittags (vor dem Proxy-Bau)
netzseitig nicht erreichbar (ARP FAILED, auch Host→Kamera und Raspi/TV).
Der lokale Fixture-Stream `fuzo` läuft durchgehend über den Proxy
(`ready=true`, MJPEG/Rolling/KI/Snapshot/HLS-Quelle verifiziert); die
Kamera-Consumer müssen nach Netz-Rückkehr erneut geprüft werden.

---

## ✅ Erledigt 7.12.: Config-Export/Backup (Mikes Auftrag, aus A0-Sparring)

**Problem:** Es gab keine Sicherung der Gesamt-Konfiguration. Credentials, KI-Einstellungen,
Speicher-Policy und mediamtx.yml lagen verstreut; ein Box-Wechsel oder eine fehlerhafte
Kamera-Änderung hatte keinen Restore-Punkt.

**Fix (`53c6d74`):**

1. `GET /api/config/export` — komplettes Backup als eine JSON-Datei: config.json (inkl.
   KI-Pro-Kamera-Einstellungen), Credential-Dateien (base64), storage-policy.json, mediamtx.yml.
   `?scrub=true` redigiert alle Passwörter/Token — zum Weitergeben, Restore verweigert das Paket.
2. `POST /api/config/import` — Restore: komplettes Vor-Validieren **vor dem allerersten
   Schreiben** (Format, Kamera-Einträge, Cred-Dateinamen gegen Pfad-Tricks — Dotfiles sind
   legitim, z. B. `.okam55.env`), dann Auto-Backup der aktuellen Konfiguration als
   **selbst re-importierbares Export-Paket** (`config-backups/`), dann Schreiben + sauberer
   App-Neustart (alle Manager stop_all → Exit 0 → Docker/Supervisor zieht neu).
3. UI: „Backup & Restore"-Sektion im Speicher-Panel — Export, Export redigiert,
   Restore-Upload mit Vorschau (Kameras/Cred-Dateien/Export-Zeit + Scrub-Warnung).

**Unterwegs gefunden (eigene Tests):**

1. **Teil-Auftrag-Trap:** die Cred-Name-Validierung saß im Schreib-Loop — ein abgelehnter
   Pfad-Trick-Import hätte die config.json bereits verändert. Fix: Vor-Validierung; md5-
   Abgleich beweist unveränderte config bei 400.
2. **Restore-Punkt-Lücke:** der Import ENTFERNT Cred-Dateien, die im Paket fehlen — ein
   config.json-only-Backup hätte dafür keinen Rückweg. Fix: Auto-Backup ist komplettes Paket.

**Abnahme:** Homelab (5 Kameras) + Garten-PC (1 Kamera) beide: Export/Scrub, 3× abgelehnte
Imports (scrub/falsches Format/Pfad-Trick), voller Import-Zyklus mit Container-Neustart
(down ~4 s → up), Credentials `600` intakt, KI-Werte überleben den Restore.

---

## ✅ Erledigt 10.12.: Kamera-Rückkehr-Restart (Mikes Auftrag, heute)

**Problem:** Nach einem LAN/WLAN-Ausfall einer Kamera (z. B. der flatterige
.61 oder ein Wiederanstecken) startete der DVR den Stream nicht automatisch
neu. Der Watchdog lief nur für laufende Streams; die Idle-Freigabe beendete
den Stream bei leerem Zuschauer. Die Kamera war zurück, der DVR merkte nichts.

**Fix (`8a43fed`):**

Der `ReachabilityProber` (bereits da: TCP-Ping je Kamera alle 60s →
Online-Badge) merkt sich den letzten Reachability-Status pro Kamera. Bei
dem Übergang **offline → online** prüft er:
- Ist die Kamera `enabled`? (sonst nichts tun — Respekt vor manuellem Aus)
- Läuft kein Stream (`state` STOPPED/ERROR, `mjpeg_process` None)?

Wenn ja: automatischer Neustart über `manager.start_mjpeg()` — derselbe
Pfad wie beim manuellen Play-Klick, inklusive Token-Refresh und Watchdog.

„Power zurück, DVR merkt nix" löst sich damit von selbst.

**Abnahme:** Kommit 8a43fed, Container auf `schorschisdvr:local` neu gebaut
und recreated (APP_VERSION=8a43fed), `/api/health` grün (`status: ok`),
neuer Reachability-Code aktiv im Prozess.

---

## ✅ Erledigt 8.12.: Ring-Buffer-Größe (Mikes Auftrag)

**Problem:** Der Rolling-Buffer wuchs unbeschränkt — ffmpeg schreibt
`seg_%06d.ts` mit endlosem Zuwachs, der einzige Cleanup-Pfad war das
**Alters**-Limit. Mit `buffer_max_age_days=0` also unendliches Wachstum,
und selbst mit Alter-Setzen gab es keine **Größe**-Grenze. Mikes Idee:
"max.buffergrösse … evtl sogar nen ring-buffer, weil bei Events wird ja eh
nen extra stream gespeichert" (stimmt: Events tragen ihre eigene
Pre/Post-Kopie, der Rolling-Buffer ist nur Lookback → darf beschneiden).

**Fix (`bad34d6`):**
1. `StoragePolicy.buffer_max_gb` (Default 2.0, 0 = aus) — globale Obergrenze
   für `buffer/` (alle Kameras gemischt).
2. `_buffer_ring_doomed()`: solange über Limit, verschwinden die **global
   ältesten** Segments — pro Kamera bleiben aber die **30 jünsten IMMER**
   (`RING_KEEP_RECENT`): schützt den aktiven ffmpeg-Schreiber + den
   Pre-Buffer (liest die letzten ~12). m3u8/Unterordner ignoriert.
3. `cleanup()` ruft den Ring-Trim nach dem Alter-Sweep auf.
4. `/api/storage/policy` + UI-Feld "Buffer-Größe (GB, 0 = aus)".
5. Migration: alte Policies ohne das Feld laden sauber mit Default 2.0.

**Beweise:** Unit (unter-Limit / Trim / 0=aus / kein-Endlos-Loop),
**deployed-Code-Proof im Container** (50 Fake-Segments, Limit 30MB →
älteste 20 weg, jüngste 30 intakt, 2. Lauf 0), Live-E2E (0.005GB →
Cleanup → 2.0GB), UI-Playwright (Feld lädt 2.0).

---

## ✅ Erledigt 6.12.: KI-Einstellungen pro Kamera (Mikes Neben-Anmerkung)

**Problem:** KI-Config lebte NUR im RAM von YoloManager — config.json hatte null ki_-Felder,
Panel zeigte nach Neustart die HTML-Defaults, kein Save-Endpoint bei laufender KI.

**Fix (`01bc259`, `7133ab1`):**

1. Camera-Dataclass ki_*-Felder; `camera_config()` schreibt mit; load hebt in YoloManager
2. `YoloManager.set_config()`: **Merge statt ersetzen** (configure() setzte jede nicht
   angegebene Option zurück) + laufenden Detektor nachziehen
3. `POST /api/cameras/{id}/ki/config`: Teil-Payload ok, Validierung, persistiert + live
4. UI: Kamerawechsel lädt conf/cooldown/fps/trigger (auch im Stop-Zustand),
   „Einstellungen speichern"-Button, KI-Start persistiert vorab

**Zwei eigene Testfunde:**

1. `setattr(cam, "ki_" + key)` produzierte für `ki_fps` das Feld `ki_ki_fps` — existiert
   nicht, der Wert verschwand klanglos aus der config.json (API meldete ok:true).
   Fix: explizites Key→Feld-Mapping.
2. Kamerawechsel zeigte die Werte der VORHERIGEN Kamera: der select()-Wrapper rief kein
   kiRefresh(); und `Number.isFinite(null) === false` ließ das Feld unberührt statt auf
   Default. Fix: null ⇒ expliziter Default (0.4/5/leer/leer).

**Abnahme:** UI-Playwright A(0.65/8/3/person) → B(Default) → A(0.65/person); API: Save →
config.json → Container-Neustart → Status zeigt weiter 0.65; Garten-.252: conf 0.75 +
trigger person persistiert.

---

## ✅ Erledigt 6.12.: Container-Zeitzone (Mikes Auftrag)

**Problem:** Das Image bringt UTC mit — alle UI-Zeiten (Timeline-Slots, Event-Listen, Log-Panel-Zeitstempel) waren 1 h gegenüber der Wanduhr zurück.

**Fix (`5b0e99a`) — zwei Stellen, weil zwei Leser:**
1. `TZ=Europe/Berlin` als Compose-Env (per `.env` überschreibbar) — Python/uvicorn
2. `/etc/localtime` + `/etc/timezone` als read-only-Mounts — ffmpeg/MediaMTX sind C-Programme und kennen kein `TZ`-Env

**Abgenommen:** Homelab + Garten-PC — Container-Datum → CET, `time.tzname` `('CET','CEST')`, `/etc/timezone` → Europe/Berlin, Health ok.

---

## 🗂️ Verlauf — Detail-Protokoll (Chronik, 11.–12/2026)

> Ab hier die Entstehungsgeschichte mit Datums-Köpfen. Neue Erkenntnisse kamen immer an das jeweilige Tagesdatum unten dran; dieser Block ist bewusst **nicht** umsortiert — er zeigt, wie die Roadmap gewachsen ist.

---

> **Neu (24.11. — .61-Bekämpfung + Features):**
> - **Transport-Auto-Fallback (UDP↔TCP)** im Recorder: `start_rolling`
>   verifiziert jetzt den konfigurierten Transport (12 s: Prozess lebt
>   + 1. Segment), Fehlschlag → nächster Transport; Gewinner wird per
>   `on_transport_change` in `cam.rtsp_transport` + config.json
>   persistiert (Motion/KI/MJPEG ziehen automatisch mit). E2E: UDP-
>   zuerst → Fallback 14,5 s (tcp gewonnen, Callback); TCP-zuerst →
>   2,5 s direkt. Damit ist die .61 gegen ihre Post-Reboot-Transport-
>   Zicken gefeit (Commit 146e9c6).
> - **.61-Fall (24.11. ~02:00):** Zwei Cutover-Blindstellen gefixt:
>   1. `save_config()`: `os.replace()` auf `config.json` schlägt EBUSY
>      fehl (Datei-Bind-Mount = kein Rename auf Mount-Punkt) → jeder
>      Config-Write crashte NACH der In-Memory-Änderung (Delete
>      unsichtbar, Discovery lieferte nie). Fix: EBUSY-Fallback mit
>      In-place-Write + `truncate()` (ohne Truncate: Alt-Rest →
>      korruptes JSON, passierte und wurde repariert).
>   2. Token-Datei `.glynav.env` war nach dem Cutover nicht im
>      Container → ONVIF-Adopt/Token-Refresh blind. Fix: Bind-Mount
>      `creds/.glynav.env:/root/.glynav.env:ro`. (Commit 997e034)
>   Danach: .61 per `onvif/adopt` korrekt wieder übernommen (die
>   richtige Methode — Token-Kameras finden die Standard-Stream-Pfad-
>   Suche naturgemäß nicht).
> - **Timeline DVR-Modus** (Mike: „clipmodus - dvrmodus umschaltbar"): der
>   alte DVR-Toggle lud nur das 60 s-HLS-Live-Fenster. Neu: das
>   KOMPLETTE Rolling-Buffer (7–15 min) als seekbare VOD (ENDLIST-
>   Playlist, Scrubber, Playhead-Wall-Clock, Timeline-Stundenklick
>   seekt). Commits a943914.
> - **REST-API-Doku** (`API.md`, 84/84 Endpoints in 16 Gruppen) +
>   Generator aus dem Live-OpenAPI-Schema (`standalone/gen_api_docs.py`)
>   — driftet nie vom Code ab. Commits 2745ef2/5032001.
> - **Log-Panel:** Auto-Aktualisierung ein-/ausschaltbar (Checkbox) +
>   Intervall wählbar (1/2/5/10/30 s), Persistenz in localStorage
>   (Commit 94557b8).
>
> **Nachtrag (23.11. abend, nach dem Roadmap-Snapshot):**
> - **"Jetzt aufräumen" = harter Purge** (Commit 831efa7): Mike — der
>   Button soll alle UNGESCHÜTZTEN Aufnahmen löschen, nicht nur den
>   Policy-Überschuss. Neu: `POST /api/storage/cleanup` → `purge()`
>   (alle ungeschützten Events + gesamter Rolling-Buffer, LOCK bleibt);
>   der Policy-basierte Cleanup läuft nur noch im Auto-Loop (5 min).
>   Erster echter Lauf: 210 Events + 7,44 GB Buffer = 10,59 GB frei.
>   Nebensächlicher Bug: `Path.unlink(missing_ok=True)` gibt immer
>   `None` zurück (nicht als Truth-Value verwenden) → Buffer-Zähler
>   hatte nie gezählt.
> - **Root-`docker-compose.yml`** (Commit d35dd5a): `include` auf
>   `standalone/docker-compose.yml` — Deploy geht direkt aus dem
>   Projekt-Root. Standalone-Compose auf Cutover-Stand aktualisiert.
>
> **Hinweis:** Diese Chronik beginnt am 24.11.-Stand; ältere Tagesstände
> (16.–23.11.) stehen weiter unten und sind durch die späteren Abschnitte
> überholt. Die 16.11.-Übersicht (KI-Dauerbetrieb, Kamera-Dialog,
> Credentials) bleibt referenzierbar.

> **Neu (16.11. abends):**
> - **KI-Dauerbetrieb gelöst:** `ki_fps`-Parameter (ffmpeg fps-Filter vor
>   der Pipe) + KI-FPS-Feld im KI-Panel. Messreihe an der .59: Volllast
>   266 % → fps=2: 125 % → fps=1: 65 %. Damit sind 2 Kameras mit KI
>   dauerhaft machbar, alle 4 bei fps=1.
> - **Live-View Zustandsanzeige:** Badge + Placeholder zeigen ehrlich
>   wird-gestartet/läuft/wird-gestoppt/gestoppt/Fehler — inkl. Watchdog-
>   Restarts und Power-aus, ohne Klick (refresh-Polling).
> - **Live-View Auflösung/FPS pro Kamera:** im Kamera-Dialog einstellbar
>   (640–1920 + FPS), persistiert, laufender Kanal startet neu. Bewiesen:
>   640px eingestellt → 640x360 im laufenden Stream gemessen.
>
> **Neu (16.11. ~03:30):**
> - **Kamera-Dialog fertig** (15./16.11.): Klick auf Kamera → Ein/Aus-Schalter
>   + Stream-Auswahlbox; Auto-Search beim Öffnen, Autoplay beim Wechsel.
>   Browser-E2E 11/11 (`camdlg_e2e.py`).
> - **Credentials-Fluss komplett:** User/Pass-Felder im add-Panel (Discovery
>   + manuell) mit 👁-Klartext-Toggle; **pro Kamera** `creds/<id>.env`
>   (`camera/creds_store.py`, Bind-Mount, recreate-sicher, chmod 600);
>   Lesepriorität pro-Kamera-Datei vor Legacy-.glynav.env; PTZ-Cache
>   invalidiert bei Cred-Änderung (fixt den 15.11.-known-issue).
> - **.61-AusfallRoot-Cause** (15.11. ~03:00): Container-RECREATE löschte
>   `/root/.glynav.env` → kein Token-Refresh → kein Bild. Dauerhaft gelöst
>   durch creds/ im Bind-Mount.
> - **Lessons:** TDZ („$ before initialization") legte die ganze UI lahm —
>   node --check fängt das nicht, nur der Browser-Lauf. Und: Hintergrund-
>   git-Läufe beißen sich mit index.lock — Git-Work nur synchron.
>
> **Neu (16.11. ~18:00): KI-Dauerbetrieb gelöst — `ki_fps` (Commit 152cbed)**
> - Diagnose: der Loop inferierte jeden 5. Frame bei VOLLEN 20 fps Quelle
>   → ~4 Inferenzen/s @ 640px. `frame_count % 5` war hardcoded, jede Frame
>   wurde dekodiert. Das war die 300%-CPU-Grundlast.
> - Fix: `ki_fps`-Parameter → ffmpeg `fps=`-Filter VOR der Pipe (senkt
>   Dekodierung+Pipe+Inferenz zusammen, nicht nur die Inferenz). UI:
>   KI-FPS-Feld im KI-Panel, Default 2. Valide 0.1–30, leer = altes
>   Verhalten.
> - **Gemessen an der echten .59** (25s-Fenster, uvicorn+ffmpeg):
>
>   | Modus        | CPU gesamt |
>   |--------------|-----------|
>   | fps=1        | **65 %**  |
>   | fps=2 (Default) | **125 %** |
>   | alt (voll, /5) | 266 %   |
>
> - **Empfehlung Dauerbetrieb:** 1 Kamera → fps=2 läuft dauerhaft neben
>   allem anderen (125 % von 400 %). 2 Kameras → fps=1 je (130 %) oder
>   fps=2 mit Blick auf Load. 4 Kameras → fps=1 je (260 %) oder KI nur
>   für die kritischen Kameras. Praxistipp: 1 fps reicht für Personen an
>   Türen/Zufahrten völlig; 2 fps für Rasendiebe ;) — Motion kann als
>   Vorstufe dienen (KI nur bei Bewegung starten, weiterer Ausbau falls
>   gebraucht).
>
> **Neu (16.11. ~04:00):** Testskript-Müll weg — siehe Punkt 2 oben.
>
> **Neu (15.11. ~02:15):** Kamera-Dialog — Klick auf Kamera im Menü öffnet
> Fenster mit Power-Schalter + Stream-Auswahlbox (wie add-panel). Backend:
> `POST /power`, `GET|POST /streams(+/discover|/select)`, `enabled`+`streams`
> in der Config, Autostart nur für enabled-Kameras.
>
> **Neu (12.11. ~00:15):** PTZ-Befund zur .61 — siehe Abschnitt
> „PTZ: .61 hat keinen PTZ-Service" unten.

---

## ✅ Erledigt: Auto-Discovery beim Kamera-Hinzufügen

**Wunsch (Mike, 9.11.):** Beim Hinzufügen einer Kamera soll das System
selbstständig im Netz suchen, statt IP/URL/Pfad von Hand einzutippen.

### Ergebnis — live abgenommen gegen echte Hardware

Der Scan findet zuverlässig 5 Hosts im `/24` und identifiziert die echte
`.59` vollständig:

```
found=5 · 10.0.0.1=(n.i.) · 10.0.0.57=(n.i.)
        · 10.0.0.59=macro-video-soft IPCamera (SN 123456789)
        · 10.0.0.61=GLY · 10.0.0.116=(n.i.)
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
   `10.0.0.5` auch in `...178.59/...` — eine `.59` wäre „schon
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

## ✅ Erledigt: GLY/NAV (.61) mit echten Credentials verifiziert — E2E bewiesen (11.11. ~03:00–04:00)

**Wunsch (Mike, 10.11.):** Die GLY/NAV-Kamera liefert mit richtigen
Credentials ihre Stream-URI; dann kommt man auch an die Streams.
Uebergabe an den naechsten Tag.

### Stand

- **Neue ONVIF-Sequenz ist gebaut und per Mock bewiesen** (`f7170fe`):
  GetProfiles → echtes Profile-Token → GetStreamUri (vorher hardcoded
  `Profile_token1` — dasselbe Muster wie beim PTZ-Fund vom 7.11.).
- **Live-Befund (10.11. ~04:00, Credentials teilweise maskiert):**
  Identifikation laeuft (GLY / NAV / FW 01.10716.11.39 /
  Serial <serial>), aber `GetProfiles` antwortete mit **HTTP 400**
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

### 🟢 E2E-BEWEIS ERBRACHT (11.11. ~03:15–03:50) — komplett, gegen echte Kamera

#### 1) ONVIF + Stream (Stufe 1, Hardware-Nähe)

```
identify() → GLY / NAV / FW 01.10716.11.39 / Serial <serial>
  Stream-URI: rtsp://…61:554/live/ch0?token=***  · Fehler: None
ffprobe mit Credentials → ✅ video,2304,1296 + audio
```

Die offene Frage aus „Stand" ist damit beantwortet: die hinterlegten
Credentials (PW 16 Zeichen, USER 61 8 Zeichen) sind die echten — der
401-Test vom 10.11. lief gegen einen maskierten/anderen Wert und sagte
nichts über die echten. Das XML-Closing-Tag-Fix (`c6b44fe`) wirkt.

**Korrektur meiner eigenen UDP-Diagnose:** TCP *und* UDP liefern beide
2304×1296, sobald `user:pw@` in der URI steht (live gegeneinander
vermessen). Der Auslöser war **fehlende Userinfo**, nicht der Transport.
Die nächtliche Behauptung „.61 braucht UDP" war falsch und ist im Code
kommentar korrigiert.

#### 2) DER WICHTIGSTE FUND: Der nächtliche Fix war nie deployed

Der E2E begann mit `restart_count: 4, Fehler: Stream abgebrochen (rc=145)`.
Ursache: der nächtliche Fix (`4dd13ca`) lag im Repo, aber die **laufende
App hatte ihn nicht** — `camera/rtsp.py` im Container kannte die Helfer
`rtsp_args()`/`rtsp_url_with_creds()` **als Definition, rief sie aber an
keiner Spawn-Stelle auf**. `_spawn_mjpeg` baute weiter hartverdrahtet
`-rtsp_transport tcp -i cam.rtsp_url` (ohne Credentials) — die Kamera
lehnt ab, rc=145/183 im 3–4-Sekunden-Takt.

> **Lektion: „Repo committed" ist nicht „Produktion deployed."** Mein
> nächtlicher Bericht behauptete, der MJPEG-Pfad sei verdrahtet — richtig
> im Repo, unwirksam im Container. Vor jedem E2E/Abnahme-Bericht: deployed
> Stand gegen Repo diffen. `deploy.sh` hat den Unterschied eine Sekunde
> nach dem Deploy selbst bewiesen („2 Dateien deployt").

Nach dem Deploy: **kein einziger rc=145/183 mehr** — Stream lief 60 s
sauber und endete nur über den Idle-Timer („kein Client seit 60s").

#### 3) Beweis durch die App (echte Bytes, nicht nur Prozess-Status)

| Pfad | Beweis | Ergebnis |
|---|---|---|
| MJPEG | 10 s Frames über die App gezogen | **5.849.136 Bytes, 180 JPEG-Frames** (SOI-Marker == EOI-Marker, 180:180) |
| ffmpeg-Call | `ps` im Container | `-rtsp_transport tcp -i rtsp://***:***@10.0.0.61:554/live/ch0?token=…` — beide Helfer live wirksam |
| Watchdog | API | `state: running, mjpeg_alive: true, restart_count: 0, sec_since_frame: 0.1` |
| Snapshot | `/snapshot.jpg` | **129.663 Bytes, JPEG 2304×1296** (vorher: 503, weil diese Spawn-Stelle noch roh `cam.rtsp_url` benutzte) |
| HLS | `/hls/info` + Segment | Playlist mit 2 Varianten (854×480 + 1280×720), **306.816 Bytes echtes .ts-Segment**, Audio (`mp4a.40.2`) nur in Variante 0 |
| KI-Detect | `/ki/detect` | 243,9 ms Inferenz, `objects: []` — Erkennung **lief**, aber das Balkon-Bild enthält keine COCO-Klasse (kein False-Positive) |

Zusätzliche Lücke, die der E2E selbst fand und die ich mit gefixt habe
(`33ac34f`): **vier** Spawn-Stellen gingen roh auf `cam.rtsp_url` — HLS,
Snapshot, KI-Detect und `probe_stream`. Der Fix im MJPEG-Pfad allein
hätte den Rest unbemerkt kaputt gelassen.

#### 4) HLS: rc=234 — zweiter echter Bug, per Isolation bewiesen

HLS startete zunächst nicht: ffmpeg starb, bevor die Playlist entstand.
Der Isolationstest (gleicher Graph, andere Quellen) isolierte den Täter
eindeutig — **nicht die Kamera**:

```
BUG (deployter Stand): testsrc+sine + var_stream_map "v:0,a:0 v:1,a:0"
  rc=234 · Playlist=False · 0 Segmente
  stderr: [hls] Same elementary stream found more than once in two
          different variant definitions #0 and #1
          Variant stream info update failed
          Could not write header (incorrect codec parameters ?)
```

Vier getrennte ffmpeg-Läufe gegen dieselbe Frage belegten es:
`testsrc+split` ohne Audio ✅ · `mit Audio, Bug-Map` ❌ · `mit Audio,
Fix-Map "v:0,a:0 v:1"` ✅ (38 Segmente, Audio in Playlist) · `ohne
Audio` ✅. Fix (`81d157a`): Audio nur in Variante 0, plus `-map 0:a:0?`
statt hart `0:a:0` (toleriert Kameras ohne Spur).

#### 5) Drei eigene Harness-Fehler auf dem Weg (jeder hätte falsch geschlossen)

| Fehler im Testwerkzeug | Falscher Schluss, den er provoziert hätte |
|---|---|
| `subprocess.run(capture_output=True, stdout=DEVNULL)` → ValueError | „HLS-Test geht nicht" — dabei war der Test ungültig |
| `-map 0:a:0` gegen lavfi-Video-only-Input → „matches no streams" | „Bug liegt in der Kamera/nicht in var_stream_map" |
| `.ts`-Segmente als UTF-8 gelesen → UnicodeDecodeError | Abbruch mitten im Fix-Beweis — der Bug-Lauf darüber stand, der Fix-Lauf fehlte |

Viertens: mein v1-Diagnose-Skript druckte `rc`, las aber **nie stderr** —
genau die Zeile, die die Ursache enthielt.

> **Lektion (die vierte dieser Art):** Gegenproben in BEIDE Richtungen
> (Bug reproduziert / Fix trägt / Gegenfall ohne Audio) — und wenn die
> Ursache im stderr steht, stderr lesen, nicht interpretieren.

#### Ergebnis

Die `.61` (GLY/NAV Balkon) ist vollständig abgenommen: **Adopt → MJPEG →
Snapshot → HLS (mit Audio) → KI**, alles live gegen echte Hardware, mit
Credentials aus der Datei (nie im Repo, nie in der Prozessliste).

Commits: `33ac34f` (Helfer an allen Spawn-Stellen) · `81d157a` (HLS-Audio).
Testartefakte im Container und /tmp entfernt, 0 ffmpeg-Waisen, App läuft.

---

### Fertiger Befehl für den echten E2E-Test

```bash
docker exec -e PW='PASSWORT' agentzero \
  /opt/venv-a0/bin/python /a0/usr/workdir/schorschisdvr/verify_61.py
```

(`USER_61` ist optional, Default `<user_61>`.)

Das Skript prüft `identify()` gegen 10.0.0.61:8899, schwärzt das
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

## 📌 Offen: Kleinigkeiten (11.11. nach Multi-KI-Abnahme notiert)

1. ~~**HLS-Watchdog fehlt**~~ — ✅ **erledigt 11.11. ~20:00** (eigener
   Abschnitt unten).
2. ~~**Testskript-Müll im Container**~~ — ✅ **erledigt 16.11. ~04:00**.
   8 Einmal-Diagnosen (qr_*, playwright_shot, verify_61, token_info,
   start-camera.sh) aus dem Root in `diagnostik/` konsolidiert (das
   bestehende Archiv mit 21 Dateien) — nichts gelöscht, nur verschoben.
   Root enthält jetzt nur App-Inventar (camera/web/creds/models/… +
   mediamtx, start.sh, teststream.sh). Deploy-Dry-Run + Health danach
   grün.
3. **`kitest169`-Publisher nur ad hoc** — läuft nicht per Supervisor.
   `teststream.sh` ist auf `kitest` hardcoded; wer `kitest169` braucht,
   startet den Publisher von Hand (mehrfach passiert, u. a. beim
   Multi-KI-Test). Generalisieren, falls der Pfad öfter gebraucht wird.
4. ~~**`.59` offline**~~ — ✅ **wieder online (12.11. ~01:29)**. Ports 554 +
   8899 offen, `state: running`, `alive_mjpeg: true`, `restart_count: 0`.
   Live bewiesen: 8 s gezogen = **14.955.987 Bytes / 241 vollständige
   JPEG-Frames** (SOI == EOI). Probe: **h264, 1280×720, 20 fps, mit
   Audio**. `sec_since_frame: 0.0` — frisch wie am ersten Tag.
   (Vorherige „offline"-Meldung war ein transienter Zustand, vermutlich
   P2P-Flap wie bei der .61 bekannt.)

---

## ✅ Erledigt: Live-View Stream-Zustandsanzeige (16.11. ~19:45)

**Wunsch (Mike):** Der Live-View soll den korrekten Stream-Zustand zeigen —
wird gestartet / wird gestoppt / gestoppt.

- **Badge** (`#stream-state`) im Viewer-Kopf: „⏳ Stream wird gestartet…“ →
  „▶ läuft (MJPEG/HLS)“ → „⏳ wird gestoppt…“ → „■ Stream gestoppt“ /
  „⚠ Stream-Fehler“; **Placeholder-Text** ehrlich („Stream gestoppt“).
- **Alle Übergänge verdrahtet:** Play (MJPEG/HLS), Stop, Kamera-Wechsel
  UND das zentrale `refresh()`-Polling — Watchdog-Restarts und „Power aus“
  im Kamera-Dialog ziehen die Anzeige nach, ohne Klick.
- Browser-E2E: Laeuft → Waehrend-Stop → Nach-Stop → Wechsel, 0 JS-Fehler.

Commit: `5e0374a`.

---

## ✅ Erledigt: Live-View Auflösung + FPS pro Kamera (16.11. ~20:00)

**Wunsch (Mike):** Die Live-View muss nicht mit voller Auflösung und
vollen fps laufen — am besten einstellbar.

- **Backend:** `Camera.view_width`/`view_fps` (persistiert in config.json,
  null = Global-Default `STREAM_MAX_WIDTH` bzw. volle Quellrate);
  `GET|POST /api/cameras/{id}/view-settings` (width 160-3840, fps 0.5-60,
  validiert). POST startet einen laufenden MJPEG-Kanal automatisch neu
  (`restarted: true`), sonst greift es beim nächsten Start.
- **Architektur wie `ki_fps`:** ffmpeg-Filter `fps=N` VOR `scale` in
  `_spawn_mjpeg` — fps zuerst heißt, weniger Frames werden überhaupt
  dekodiert; scale/Pipe profitieren mit. Derselbe Hebel wie bei der KI.
- **UI:** Kamera-Dialog, „Live-View"-Zeile: Auflösungsstufen (Standard
  1280 / 1920 / 1280 / 960 / 640 sparsam) + fps-Feld (leer = voll).
- **Browser-E2E:** 640/10 gesetzt → „neu gestartet", API + config.json
  bestätigen Persistenz, 0 JS-Fehler. Mikes eigene 960/15 danach
  wiederhergestellt (er hatte im Dialog schon selbst eingestellt).

Commit: `5d7a7d3`.

---

## ✅ Erledigt: HLS-Watchdog (11.11. ~20:00–20:10)

**Befund (Ausgangslage):** MJPEG hat seit 8.11. einen Watchdog (Tod /
Stall / Idle, 62-Sekunden-Bug behoben). HLS hatte keinen —
`start_hls()` spawnt den ffmpeg-Prozess, aber niemand überwachte
`cam.hls_process`. Starb der HLS-Stream, gab es keinen Restart **und keine
Log-Zeile** (dasselbe stille-Ende-Muster wie beim KI-Loop).

### Was gebaut wurde (`48ab8ea`, `05c067c`, `765d866`)

**Getrennte Infrastruktur, nicht mit MJPEG vereint.** Die MJPEG-Variante hat
ihre Fallen live gelernt (Idle vor Stall, `wanted`-Flag, eigener Task) — ein
gemeinsamer Loop hätte sie gefährdet. HLS bekommt deshalb `_hls_watchdogs`,
`_hls_watchdog_wanted`, `_hls_restart_counts` und eigene Statusfelder.

- **Drei Abbruch-Arten** wie beim MJPEG: Prozess tot, kein neues Segment
  (Stall), kein Client (Idle). Segment-Mtime statt Frames in einer Pipe.
- **`_spawn_hls()` vs `start_hls()` getrennt** — der Watchdog ruft nur
  `_spawn_hls`. `start_hls` würde über `stop_hls` den eigenen Task canceln
  („Task cannot await on itself"), genau die Falle, die beim MJPEG schon
  dokumentiert ist.
- **`stop_hls()` teilt sich** in Watchdog-Abschaltung + `_cleanup_hls()`,
  damit der Idle-Pfad killen kann ohne sich selbst zu canceln.
- **UI:** eigenes 📺-Badge für HLS neben 🛡 für MJPEG — sonst weiß man nicht,
  welcher Kanal läuft. Status via `/watchdog` (`hls_watchdog_active`,
  `hls_restart_count`, `hls_sec_since_segment`, `hls_error`).
- **State-Fix:** lief HLS, zeigte die Liste weiter `stopped`. Jetzt
  `Running` sobald die Playlist steht — das war ein echter UI-Widerspruch.

### Zwei eigene Fehler vor dem Live-Test gefunden und korrigiert

1. **Segment-Uhr stand außerhalb der Poll-Schleife.** Die innere Schleife
   läuft bis zu 30 s ohne die Uhr aufzufrischen — ein Stream, der brav
   Segmente schreibt, wäre als Stall erkannt worden: kill+restart-Churn,
   genau der Fehler, gegen den der Schutz gebaut war.
2. **Stall ohne Client-Bedingung.** Ein Stream ohne Zuschauer wäre ewig im
   kill+restart-Churn gekreist statt per Idle freigegeben zu werden. Jetzt
   wie beim MJPEG: Stall nur wenn `hls_client_seen_at` gesetzt ist; Idle
   zusätzlich mit `hls_started_at` als Bezug, damit ein nie gesehener Stream
   auch freigegeben wird.

### Live bewiesen (alle drei Fälle, echte .61)

| Fall | Auslöser | Log-Zeile |
|---|---|---|
| Tod | `kill -9` auf den HLS-ffmpeg | `ffmpeg beendet rc=-9 — Neustart #1 in 1s` → läuft wieder |
| Stall | `SIGSTOP` (Prozess lebt, schreibt keine Segmente) + Zuschauer per Poll | `kein neues Segment seit 31s (Schwelle 30s) — kill + Neustart #1 in 1s` |
| Idle | HLS läuft, kein Client | `kein Client seit 60s — HLS beendet, Kamera freigegeben` |

Verifikation danach: neuer HLS-ffmpeg, `hls_alive: true`,
`hls_restart_count: 1`, Playlist + echtes 366.976-Byte-Segment über die App,
alter Prozess weg, 0 Waisen.

> **Merke:** Ein Schutz, der im Erfolgsfall Churn erzeugt, ist keine
> Verbesserung. Beide Korrekturen oben habe ich am Code gesehen, **bevor**
> der Test sie live produzieren konnte — genau die Lektion aus dem
> Idle-Timer vom 8.11.

---

## ✅ Erledigt: PTZ-Befund zur .61 (11./12.11. ~23:45–00:20)

**Mikes Beobachtung:** „PTZ bei der .61 geht nicht obwohl ich einen
config-token gesehen hab."

### Die Antwort: Der Token ist eine Deklaration, kein Dienst

Die .61 liefert in ihren **Media-Profilen** tatsächlich ein
`tt:PTZConfiguration token="PTZConf1"` — genau das, was Mike gesehen hat.
Aber das ist ONVIF-Boilerplate: die Kamera *deklariert* damit einen Slot
im Profil, **nicht** dass ein PTZ-Dienst läuft. Der entscheidende
Unterschied:

| | .59 | .61 (GLY/NAV) |
|---|---|---|
| `GetDeviceInformation` | 200 | 200 |
| `GetProfiles` / `GetStreamUri` | 200 | 200 |
| `GetServiceCapabilities` (PTZ) | **200, 1722B** | Connection closed |
| `GetNodes` (PTZ) | **200, 3666B** | 400 |
| `GetPresets` | **200, PTZPreset** | — |
| Media-Profil-Tokens | `PROFILE_000` + `PTZCFG_000` | `Profile_token1/2` + `PTZConf1` |
| PTZ-Nodes | `PTZNODE_000`, 100 Presets, Home | **keine** |
| **`GetServices` (Dienst-Liste)** | **200, 6 Namespaces — `ver20/ptz/wsdl` dabei** | **HTTP 400** |

### Update (12.11. ~00:50): Mikes Hardware-Hinweis + belastbarer Diskriminator

**Mikes Fund (GALAYOU/Gly Y4):** ONVIF muss in der Smartphone-App erst
eingeschaltet werden — *Einstellungen → Lokale Anwendung → ONVIF*,
dazu ein *Lokales Konto* (User/Passwort). Der ONVIF-Port kann **80** statt
8899 sein. Kein optischer Zoom (nur digital per App). Das ist ein
autoritativer Hinweis: Bei Gerät+Media ja, PTZ nein kann das auch ein
**Konfigurations-Zustand** statt fehlender Hardware sein.

Port 80 auf der .61 ist offen, flapt aber (`Connection reset` mitten im
Probe). Was dort ankommt, ist identisch: `GetDeviceInformation`/`GetProfiles`
200, alle PTZ-Aktionen verweigert. Ein Port-Wechsel ändert also nichts.

**Korrektur an meiner eigenen Methodik:** Ich hatte zunächst
`GetCapabilities(Category=PTZ)` als Diskriminator benutzt und „keine
PTZ-XAddr = kein PTZ" geschlossen. Der Kontroll-Lauf (v10) hat das
widerlegt: **die .59 antwortet dort genauso 200 ohne PTZ-Block** — der
Call diskriminiert nicht. Dazu war mein Auswertungs-Check ein
`"XAddr" in body`-Substring-Treffer statt eines Elements; er schloss
fälschlich „beide haben PTZ”. Zweimal dieselbe Falle wie im Projekt
schon dokumentiert (Harness statt Code, Regex statt Parse).

**Belastbar ist nur, was beide Kameras unterschiedlich tun** — mit grüner
Kontrolle (`GetDeviceInformation`: beide 200) im selben Lauf:

| Aufruf | .59 | .61 |
|---|---|---|
| `GetServices` (device_service) | 200, **6 Namespaces inkl. `ver20/ptz/wsdl`** | **400** |
| `GetNodes` (ptz_service) | 200, `PTZNODE_000` | 400 |

Die .59 *nennt ihren PTZ-Dienst selbst* in der autoritativen Liste; die
.61 tut es nicht. Das ist der Unterschied, der trägt.

### Abschluss (12.11. ~01:00): onvif-zeep als zweite Instanz + Port-Scan

**onvif-zeep installiert** (`onvif-zeep 0.2.12` + `zeep 4.3.3`) und gegen die
echte Kamera gefahren. Die Bibliothek arbeitet WSDL-basiert — ein komplett
anderer Codepfad als mein rohes SOAP, also eine echte zweite Instanz:

```
[1] ONVIFCamera konstruiert
[3] media -> GetProfiles: OK, 2 Profile (Profile_token1/2)
[4] ptz -> create_ptz_service(): ERREICHT
[5] ptz -> GetNodes:            ONVIFError: Service Not Supported
[5] ptz -> GetPresets:          ONVIFError: Service Not Supported
[6] ContinuousMove:             ONVIFError: Missing Attribute
```

Wichtig: `create_ptz_service()` gelingen ist **kein Beweis** — die Bibliothek
baut nur einen Proxy. Der Funktionsaufruf sagt dann klar „Service Not
Supported”. Mein SOAP-Code ist damit entlastet (der Verdacht „lag es an
meinem Code” ist verneint).

**Port-Scan (36 Ports) + Port-80-Statistik:** nur **80, 554, 8899** offen —
kein alternativer ONVIF-Port. Port 80 ist tot: **6/6 `Connection reset`**,
selbst auf ein plain `GET /`. Mikes Doku-Port (`PORT = 80`) ist an dieser
Kamera nicht nutzbar.

**Fazit:** Gerät + Media + StreamUri gehen, PTZ wird von der Kamera selbst
abgelehnt — über beide Ports und über beide Codepfade. Bei Hardware, die
laut Hersteller 335° Pan / 90° Tilt kann und ein lokales ONVIF-Konto hat,
ist das am ehesten eine Firmware-Einschränkung: „ONVIF an” deckt hier wohl
nur Streaming, nicht PTZ.

**Wiederholungs-Test (12.11. ~01:05, Bestätigung):** Nochmal gegen 8899,
je 3 Versuche pro Aufruf. Ergebnis identisch, **kein Flapping**:

| Aufruf | 3× Ergebnis |
|---|---|
| `media.GetProfiles` (Kontrolle) | OK — `Profile_token1`, `Profile_token2` |
| `ptz.GetNodes` | **Service Not Supported ×3** |
| `ptz.GetPresets` | **Service Not Supported ×3** |
| `ptz.GetConfigurations` | Connection closed ×3 |

> **Methodik-Notiz zur Beweislast:** Nicht jeder Fehler ist eine
> Kameraussage. `GetServices` („Missing element IncludeCapability”) und
> `GetCapabilities` („Missing Attribute”) sind **zeep-seitige Parse-Fehler** —
> die Antwort kam, die Bibliothek konnte sie nur nicht mappen. Nur ein
> sauberer ONVIF-Fault wie **„Service Not Supported”** stammt von der
> Kamera. Gezählt wurde deshalb nur, was die Kamera selbst sagt — und die
> sagt dreimal hintereinander „kein PTZ”.

### Dritte Instanz (12.11. ~01:20): `onvif-python` — Groks Alternative

**Mikes Hinweis:** Vielleicht geht es über `onvif-python` (`ONVIFClient`)
statt `onvif-zeep` (`ONVIFCamera`). Die Bibliothek existiert real
(PyPI 0.4.7), sie wurde installiert. Ergebnis — wieder eine **eigene
Codepfad**-Familie, wieder dasselbe:

```
[0] from onvif import ONVIFClient        — erfolgreich (v0.4.7)
[1] ONVIFClient(IP, 8899, USER, PW)      — konstruiert
[2] client.media() / client.ptz()        — beide ERREICHT (Proxy!)
[3] media.GetProfiles()                  — OK: Profile_token1/2
[4] ptz.GetNodes()        -> ONVIFOperationException:
        SOAP Fault code=s:Sender subcode=Action
        msg="Service Not Supported"
[4] ptz.GetConfigurations() -> Connection closed
[4] ptz.GetPresets()      -> SOAP Fault "Service Not Supported"
```

Besonders wertvoll: diese Bibliothek liefert den **rohen SOAP-Fault**
(`code=s:Sender, subcode=Action, ServiceNotSupported`) statt einer
Bibliotheks-eigenen Fehlermeldung. Damit ist „Service Not Supported”
jetzt **ungefiltert von der Kamera selbst** bestätigt — nicht durch einen
Parser, nicht durch einen Proxy-Zustand.

**Nebenbefund (Vorsicht, kein Produktionsproblem):** `onvif-python` und
`onvif_zeep` belegen **beide** `onvif/__init__.py` — die Installation hat
den Modulnamen überschrieben, `onvif_zeep` exportiert seitdem kein
`ONVIFCamera` mehr. Solche Import-Kollisionen sind der Grund, warum ich
Bibliotheken nur im Diagnose-Pfad installiere. **Die App nutzt keine der
beiden** (rohes SOAP via urllib, `grep` bestätigt) — Diagnose-Installation
hatte keinen Einfluss auf Production.

### Gesamtbild PTZ .61 — fünf Instanzen, ein Befund

| # | Instanz | Kontrolle (Media) | PTZ-Ergebnis |
|---|---|---|---|
| 1 | Rohes SOAP (mein Code) | 200 | 400 / Connection closed |
| 2 | `onvif-zeep` (WSDL) | OK | **Service Not Supported** |
| 3 | `onvif-zeep` Wiederholung | OK | **Service Not Supported ×3** |
| 4 | `onvif-python` (Client-API) | OK | **Service Not Supported (SOAP-Fault)** |
| 5 | `onvif-python` nach Reparatur | OK | **Service Not Supported ×3** |

Fünf unabhängige Wege (eine urllib-SOAP-Variante + zwei WSDL-Bibliotheken,
davon drei Läufe), fünfmal dasselbe — **kein Flapping**. Die `.61`
implementiert ONVIF-PTZ in dieser Firmware nicht.

> Instanz 5 war nötig, weil `pip uninstall onvif-zeep` das gemeinsame
> `onvif/__init__.py` mitentfernt und `onvif-python` dabei zerlegt hatte
> (Nebenbefund, repariert per `--force-reinstall`). Ein Lauf gegen eine
> kaputte Installation wäre kein valider Befund gewesen — erst nach der
> Reparatur und mit grüner Media-Kontrolle zählt er.

### Was das für Mike bedeutet

Das Bild ist konsistent: die .61 betreibt Geräte-Info und Media/Stream,
aber **keinen PTZ-Dienst**. Da der Hersteller PTZ kann (335°/90°) und
laut Dokumentation ONVIF-PTZ über `onvif-zeep` läuft, aber App-Schalter,
lokales Konto und beide Codepfade grün sind, ist die wahrscheinlichste
Ursache: **Firmware dieser Kamera implementiert ONVIF-PTZ nicht**
(FW 01.10716.11.39). Optionen: PTZ über die Hersteller-App belassen, auf
ein Firmware-Update hoffen, oder ein proprietäres lokales Protokoll
suchen (manche GALAYOU/Wansview-Kisten haben eins — eigenes Projekt).

**Diskriminator (damit „400” nicht falsch gedeutet wird):** Müll auf dem
PTZ-Pfad bekommt genauso 400 wie `GetNodes` — in Isolation sagt 400 also
*nichts*. Zwei Auffälligkeiten entscheiden: (a) `GetServiceCapabilities`
bekommt als **einzige** Aktion „Connection closed” statt 400, (b) auf
`device_service` liefert `GetDeviceInformation` 200, `GetServices` aber
400. Die .61 implementiert genau zwei Dinge: Geräte-Info und
Media/StreamUri. **Kein PTZ-Service.**

> Damit ist das **kein** Token-Fund wie am 7.11. bei der .59 (dort ging
> der Config-Token nicht, der Profil-Token schon). Hier scheitert es eine
> Ebene davor: es gibt keinen Dienst, der irgendein Token annähme.
> „PTZConf1" im Profil != PTZ-Fähigkeit.

### Zwei echte Code-Funde auf dem Weg (`52e0efd`)

1. **`detect()` war flapblind.** Die .59 lieferte heute einmal
   `supported:false` und drei Läufe später 3× `True` (`PTZNODE_000`,
   100 Presets) — ein Einzeltreffer sah also aus wie „kein PTZ" (P2P-
   Flap). `detect()` macht jetzt zwei Versuche und trennt Flap von
   echtem Nicht-Vorhandensein. Zusätzlich `GetNodes` als zweite Aktion:
   manche Kisten implementieren `GetServiceCapabilities` nicht, `GetNodes`
   dagegen — ohne den Zweig wäre echtes PTZ ein False Negative.
2. **PTZ-Credentials kamen nicht bei ONVIF-Token-Kameras an.**
   `_ptz_for_camera` liest `user:pw@` aus `cam.rtsp_url` — aber genau dort
   steht bei der .61 absichtlich **keins** (würde sonst bei `save_config`
   in die `config.json` wandern). Jetzt Fallback auf `cam.token_cred_file`
   wie bei den ffmpeg-Spawns. Auf der .59 fiel das nicht auf: ihre URL
   lautet `rtsp://admin:@…` — leeres Passwort, das ohnehin prüft.

**Status (KORRIGIERT 14.11. ~20:34):** .59 → `supported:true` (stabil).
.61 → **`supported:true` — die Kamera bewegt sich.** Alles unten im
Durchbruch-Abschnitt; das `supported:false` vom 12./13.11. war richtig
gemessen, aber auf dem falschen Weg (tptz:/tt:-Format statt ODM).

---

## 🎉 DURCHBRUCH: PTZ auf der .61 FUNKTIONIERT (14.11. ~20:34)

**Mikes Bestätigung nach dem Live-Test: „ja hat sich bewegt”.**

### Was geschehen ist

AgentZero (REA) hatte `camera/ptz.py` gepatcht; ich habe den Patch
committet (`aa0b2dc`) und beim Peer-Review einen echten Bug darin gefixt.
Danach der Live-Test: `POST /ptz/move` mit `{"pan":0.3}`, gefolgt von
`POST /ptz/stop` — beides `{"ok":true}` — und **Mike hat die physische
Bewegung bestätigt.**

### Warum meine Diagnose vom 12./13.11. falsch war

Ich hatte mit fünf unabhängigen Instanzen „kein ONVIF-PTZ” geschlossen.
Jede einzelne Messung war korrekt — aber alle nutzten das
`tptz:`/`tt:-Prefix-Format sowie `/onvif/ptz_service` als Pfad. Die .61
bewegt sich ausschliesslich im **ODM-Format des ONVIF Device Managers**:

| Aspekt | mein Format (scheiterte) | ODM-Format (funktioniert) |
|---|---|---|
| Pfad | `/onvif/ptz_service` | **`/onvif/device_service`** |
| Namespaces | `tptz:`/`tt:-Prefixe` | **Default-Namespaces** |
| Content-Type | `application/soap+xml` | **+ `action=`-Parameter** |
| WSSE | gekürzte URIs (`…#PasswordDigest`) | **vollständige Namespaces** |
| Zoom | immer mitgeschickt (auch `x=0`) | **nur bei echtem Zoom** |
| Profil-Token | `Profile_token1` (erstes) | **`Profile_token2` (letztes)** |
| Addressing | keiner | **WS-Addressing-Header** (wie AgentDVR) |

**Zeitliche Staffelung (der subtilste Teil):** Jede einzelne Bewegung
trägt `<Timeout>PT1S</Timeout>`; das UI sendet alle 250 ms neu, dadurch
läuft die Bewegung kontinuierlich. Während der Entwicklung war ein
längeres Timeout-Element die Falle: Damit nahm die .61 den Befehl nur an
(200 OK) **ohne zu handeln**.

### Code-Fund nebenbei (beim Peer-Review meines eigenen Commits)

Der Sicherheits-Timer (`_arm_safety_timer`, 10-s-Deckel für den Fall, dass
das UI nach einem Abbruch kein Stop mehr schickt) rief `LOG.warning` —
definiert ist aber `logger`. Bewiesen: statisch per AST **und** runtime
gegen die Datei (Traceback zeigte `NameError`). Vor meinem Deploy waren
**4 echte NameErrors** im App-Log (19:25–19:27, aus AgentZeros Vortest);
seit dem Deploy (20:07) **0**. Fix committet in `aa0b2dc`.

### Stand

- .61 → `supported:true`, physische Bewegung **durch Mike bestätigt**
- .59 → `supported:true` (stabil, keine Regression durch den Patch)
- Commits: `662c44f` (PPPP-Modul + REA-Evidence), `aa0b2dc` (ODM + Fix)
- Methodik: Ein `200 OK` dieser Kamera beweist **nichts** — nur physische
  Beobachtung zählt. Für künftige PTZ-Tests an der .61 gilt: immer
  physische Bestätigung einholen.

---

## ✅ Erledigt: Audio-Steuerung im Live-View (12.11. ~01:50–02:25)

**Mikes Wunsch:** Ein Button für An/Aus, einer für Lautstärke, und wenn im
Stream Audio ist, soll es auch abgespielt werden (z. B. im Live-View).

### Die technische Grenze, die die UI respektieren muss

**MJPEG kann kein Audio übertragen** — nur JPEG-Frames im `<img>`. Audio
gibt es nur über HLS (`<video>`). Deshalb:

- Im MJPEG-Modus bleiben die Audio-Controls **deaktiviert** — statt etwas
  anzubieten, was nicht kommen kann.
- Der Hinweis dazu steht als `title` am Button. Wer Ton will, nimmt HLS.

### Was gebaut wurde

- **Zwei harte Gates statt blindem Regler:**
  1. `_stream_has_audio()` prüft beim Start, ob die Kamera Ton liefert
     (ffprobe auf `0:a`).
  2. `hls_info` liefert neu ein **`audio`-Feld** — und nicht nur global,
     sondern **pro Variante**, gelesen aus der `CODECS=`-Zeile der
     Master-Playlist (`mp4a` = AAC-Spur).
  Damit sind die Buttons nur aktiv, wenn wirklich Ton kommt: mediamtx und
  `kitest` sind video-only → Controls gesperrt. `.59` **und** `.61`
  liefern `mp4a` → Controls frei.

- **UI:** 🔇/🔊-Toggle + Lautstärke-Slider in der Viewer-Leiste, nur im
  HLS-Modus sichtbar. Default ist stumm (Browser blockieren Autoplay mit
  Ton ohnehin) — Mike dreht selbst auf.

- **Kennzeichnung im UI:** `📺`-Badge für HLS-Watchdog, `🛡` für MJPEG.

### Zwei echte Funde auf dem Weg (beide vom UI-Test gefunden)

1. **Audio war nur in der 480p-Variante** (`cf11c9a`, sofort behoben).
   Der ursprüngliche Fix (`v:0,a:0 v:1`) legte Ton nur in Variante 0 —
   schaltete hls.js auf 720p, war der Stream still. Lösung: die Spur per
   `asplit=2` in zwei eigenständige Streams teilen, je Variante einen
   mappen (`v:0,a:0 v:1,a:1`). Deterministisch bewiesen: alt → nur
   Variante 0 mit Ton, neu → **beide Varianten mit Ton**, video-only
   unverändert.

2. **Der HLS-Watchdog schoss frisch gestartete Streams ab** (`152ea8a`,
   vom gleichen Test aufgedeckt). `_spawn_hls` setzte
   `hls_started_at` zurück, aber **nicht** `hls_client_seen_at` — ein
   frischer Stream erbte den stale Client-Timestamp der Vorsitzung und
   wurde nach 3 s per Idle gekillt. Beleg im Log:
   ```
   02:02:05  Multi-Variant-HLS gestartet: .59
   02:02:08  HLS-Watchdog: kein Client seit 358s — HLS beendet
   ```
   Nach dem Reset (`hls_client_seen_at = None`) fällt der Idle-Check
   korrekt auf `hls_started_at` zurück. Live bestätigt: Stream
   überlebt, 16+ Segmente.

### Live bewiesen (Playwright, echte .59 + kitest + .61)

```
1) .59 → HLS          Buttons FREI, Default 🔇                    [OK]
2) Ton anschalten     Symbol 🔊, vid.muted = false                [OK]
3) Lautstärke         volume = 0.42, Aufdrehen nimmt Stumm zurück  [OK]
4) kitest             Buttons GESPERRT (video-only)               [OK]
5) MJPEG-Modus        Buttons GESPERRT (kein Audio im Protokoll)  [OK]
6) JS-Fehler          keine                                       [OK]
                    ERGEBNIS: 14/14 grün
```

### Commits

`d1c0082` UI-Audio-Controls · `152ea8a` Watchdog-Reset ·
`cf11c9a` Audio in beiden Varianten · `2710296` ROADMAP

---

## ✅ Erledigt: Echtzeit-Audio per WebSocket (12.11. ~03:30–04:10)

**Mikes Beobachtung nach dem Audio-UI-Bau:** „Den Audio-Stream könnte man
auch separat in Echtzeit und synchron abspielen." — Er hatte recht: Der
HLS-Pfad ist segment-gebunden (2s Segmente + hls.js-Puffer), also
strukturell kein Echtzeit-Gefühl.

### Was gebaut wurde (`de4b691`)

- **`app/camera/audio_ws.py`** — neuer `AudioManager`: ein ffmpeg je Kamera,
  zieht **Roh-PCM** (s16le, 48 kHz, mono) aus dem RTSP-Stream und verteilt
  per Queue an alle Clients. Bewusst übernommene Muster aus `rtsp.py`:
  Lock pro Kamera (gegen Doppel-Start), stderr-Drain-Task, kein `wait()`
  auf getötete Prozesse, Token-Refresh. **Kein eigener Watchdog** — stirbt
  der ffmpeg, bekommen die Clients EOF und subscriben neu; ein zweiter
  Watchdog könnte gegen den MJPEG-Watchdog kämpfen.
- **Route** `WS /api/cameras/{cam_id}/audio` (erstes Frame = JSON-Format-
  Header, danach Binär-PCM) plus `GET /api/cameras/{cam_id}/audio/stats`.
- **Client:** Web Audio API (kein Decoder nötig), GainNode als Lautstärke,
  Blöcke zeitlich gestaffelt statt `start()`-Chaos. Der 🔊-Button steuert
  jetzt den WS-Pfad; das HLS-`<video>` bleibt **stumm** — sonst wäre der Ton
  zweimal zu hören (verzögert aus HLS + echtzeitig aus dem WS).

### Warum PCM und nicht Opus

768 kbit/s sind im LAN egal (mediamtx zeigt, dass das keine Last-Probleme
macht), und der Browser braucht **keine Decoder-Bibliothek**. Der Preis
ist eine fragmentierte Raw-Pipeline statt Container-Format — klein.

### Live-Vermessung gegen die echte .59

| Messwert | Ergebnis |
|---|---|
| WS-Verbindung | 0,04 s |
| Format-Header | sofort, korrekt (48000/s16le/1ch) |
| Blöcke in 15 s | 135 Blöcke / 1,29 MB |
| **Durchsatz nach Start** | **912 kbit/s** (Echtzeit = 768) — schneller als Echtzeit, kein Rückstand |
| Block-Intervall | median 86 ms |
| Aufräumen nach Disconnect | ✅ ffmpeg weg, 0 Clients |

### Browser-Beweis (echter Chrome, 12.11. ~04:40 — 8/8 grün)

Der Python-Client-Test bewies nur das Protokoll. Die **UI-Verdrahtung**
(Button → WebSocket → Web Audio API) wurde noch nie live verifiziert —
diese Lücke ist jetzt geschlossen:

```
Zaehler (window.WebSocket gepatcht, jeder Binär-Frame mitgezählt):
  frames:  110        bytes: 1.056.000
  opened:  1          host:  ws://…/api/cameras/macrovideo59/audio
  erstes PCM-Frame: 2.759 ms nach WS-Start
  effektive Rate:  941 kbit/s (768 = Echtzeit)
  AudioContext: state=running, currentTime=11.8s
```

Geprüft und grün: Buttons nur bei echtem Ton frei · HLS-`<video>` bleibt
`muted` (kein Doppel-Ton) · WS öffnet · Format-Header kommt an ·
**Binär-PCM kommt an** · AudioContext läuft · Gain folgt dem Regler ·
Aus-Klick schließt den WS · Kamerawechsel bricht den alten WS ab ·
kitest (video-only) hat die Buttons gesperrt · kein ffmpeg-Waise ·
keine JS-Fehler.

> **Selbstkorrektur zum Methodischen:** Der erste E2E-Lauf hatte
> 2 FAILs („0 Binär-Frames") — obwohl im **selben** Lauf der Format-Header
> über `ws.onmessage` ankam. Das war mein Playwright-Hook
> (falsches Callback-Signature), nicht die App. Ein grüner Nachbar im
> selben Lauf war der Schlüssel — sonst hätte ich einen Bug gesucht, der
> nie existierte. Robuster Zähler: `window.WebSocket` vor dem Laden
> patchen, Player-State-unabhängig.

### 🔴 Die ehrliche Einschränkung: Startlatenz 1,9–3,7s

Mein Spike vom Vorabend behauptete 0,24s erste Byte — das stimmte nur für
**RTSP-direkt via ffprobe**. Über den echten PCM-Pfad messe ich jetzt
**1,9–3,7s bis zum ersten Block**. Getestete Gegenmaßnahmen, alle
wirkungslos:

| Variante | erstes Byte |
|---|---|
| Standard | 1913 ms |
| `-analyzeduration 500000` | 2714 ms |
| `+ -fflags nobuffer` | 2726 ms |
| `+ -flags low_delay` | 2508 ms |
| all-in (avio direct, probesize 200k) | 2446 ms |

Keine Variante unter 1,9s — die Latenz liegt woanders (vermutlich
AAC-Decoder-Init + SDP-Aushandlung der Kamera, nicht ffmpeg-Pufferung).

> **Fazit:** Für Dauerbetrachtung (Stream läuft) ist das gut — der Ton
> fließt schneller als Echtzeit. Für „eben mal schnell reinhören" bleibt
> eine spürbare Anlaufzeit. Das ist nicht, was der Spike versprochen hat,
> und es steht hier, damit künftiges-Ich nicht wieder darauf reinfällt.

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
- HLS-Watchdog (Auto-Restart für HLS: Tod / Stall / Idle) — 11.11., live
  gegen echte .61 in allen drei Fällen bewiesen
- Auto-Probe + Auto-Play bei Kamerawechsel · Kamera-hinzufügen als Modal
- App-Log-Panel · Stream-Lebensdauer · Alarm-Checkbox-Fix
- **Auto-Discovery beim Kamera-Hinzufügen** (ONVIF-Scan, RTSP-Pfad-Rater,
  RTSP-Vorab-Check, Duplikat-Schutz)
- **.61-E2E-Beweis** (11.11.): Adopt → MJPEG → Snapshot → HLS → KI alles live
  gegen echte Hardware
- **Multi-KI auf echter .61** (11.11. ~18:40–19:30): 3 Instanzen parallel,
  faire Thread-Aufteilung (4 → 2 → 1), .61 verträgt MJPEG + KI gleichzeitig
  (13 MB / 166 Frames in 8 s)

---

## ✅ Multi-KI-Abnahme (11.11.) — Details

**Fairness nachweisbar:** 1 Kamera → 4 Threads, 2 Kameras → 2, 3 Kameras → 1
(Log „KI-Detektion gestartet: … (N Threads, X/4 aktiv)"). Limit-Pfad und
429-Verhalten im Code, `capacity()` liefert `running/max_concurrent/
thread_share_now/free_slots`.

**Wichtigste Erkenntnis: CPU ist das reale Limit, nicht das KI-Budget.**
3 Instanzen à 640px + MJPEG-Streams auf 4 Kernen → Load Average **9–12**
(gemessen). mediamtx meldete daraufhin in `/tmp/mediamtx.log`:

```
WAR [RTSP] [session …] connection is too slow, discarding 112 frames
INF [RTSP] [session …] destroyed: write tcp: i/o timeout
```

Die zwei Testkameras starben dadurch still (EOF im Reader). **Kein
Hardware-Problem — die Box war am Limit.** Für 4+ Kameras im Dauerbetrieb:
Detektions-Auflösung oder Intervall senken, `KI_MAX_CONCURRENT` nicht erhöhen.

> Merke: mediamtx loggt nach `/tmp/mediamtx.log`, nicht ins App-Log. Und
> „connection is too slow, discarding N frames" ist ein **CPU-Sättigungs-
> signal**, kein Netzwerkfehler.

**Zwei Commits daraus:** `33557d3` (Credentials + Transport an ALLEN
ffmpeg-Spawns — KI, Motion, Record; die fünfte Stelle war der KI-eigene
Spawn) und `46af81d` (KI-Loop loggt ffmpeg-EOF statt still zu sterben).
Ein stilles Loop-Ende ohne Log-Zeile war die Diagnose-Falle des Abends.

---

## ✅ Erledigt: Code-Review — 3 Funde gefixt (17.11. ~03:30–03:55)

**Anlass (Mike):** „guck mal über den Projekt-Code, finde Bugs und optimiere."

1. **PTZ-Detect-Cache war dead code (schwer):** `_detect_done` wurde
   gesetzt, aber NIE gelesen — jeder capabilities/move/stop/home/preset-
   Request lief die komplette Discovery neu (bis zu 12 SOAP-Requests à
   5–6s Timeout). Fix: Early-Return bei `_detect_done`; **negative
   Ergebnisse bewusst NICHT gecacht** (P2P-Kameras flappen — 11.11.-Fund:
   einmal false, drei Läufe später 3× True).
2. **Event-Loop-Blocker (schwer):** Die synchronen urllib-SOAP-Calls
   liefen DIREKT in den async-Endpoints — eine hängende Kamera fror die
   ganze App ein (MJPEG, HLS, UI-Polling alles). Fix: alle 7 PTZ-Endpoints
   auf `asyncio.to_thread` umgestellt.
3. **ki/detect-Latenz-Spike:** imread + YOLO-Inferenz (200–300 ms) liefen
   synchron im Event-Loop und rissen für die Zeit alle anderen Requests
   mit. Fix: `_load_and_prep` + `detect` im Thread.

**Nebenbefund (Deploy-Incident 03:47):** Erster Deploy scheiterte —
Ursache war NICHT der Code, sondern der **Autostart im Lifespan vor dem
yield**: 4 Kameras mit „No route to host" (beide echte Kameras waren derweil
offline) blockierten den Server-Start, `/api/health` kam zu spät, start.sh
schoss den Start ab → Auto-Rollback-Chain. Fix: Autostart läuft jetzt als
`create_task` NACH dem yield — Health ist sofort erreichbar, Kamera-Starts
sind Hintergrund-Arbeit. Zweiter Deploy: rc=0.

**Verifikation:** `to_thread` 7× im deployed Code, Cache-Timing
152 ms → 37 ms beim Zweitaufruf, Health ok.

Commits: `d9a9320` (erster Versuch, gerollt), `ff4bbc3` (Fixes + Autostart-
Reihenfolge, deployed).

**Methodik-Lektion:** Der Deploy-RC von deploy.sh ist konservativ — beim
03:47-Lauf meldete Stufe 5 „fehlgeschlagen", während Stufe 6 Health „ok"
sah. Das Rollback-Verhalten war trotzdem korrekt. Und: Nicht die
Deploy-Fehlermeldung glauben, sondern den deployed Stand diffen
(hier: 2 alte to_thread-Treffer = alter Code war aktiv).

---

## ✅ Erledigt: Port-Feld beim Kamera-Hinzufügen (18.11. ~00:15)

**Wunsch (Mike):** Eingabefeld für Ports im add-Panel, damit gezielt
danach gesucht werden kann.

- **UI:** `#disc-ports` neben dem Subnetz-Feld — Einzelports und Bereiche
  („2000, 8080-8085, 8899"), leer = Standard-ONVIF-Ports.
- **Parsing im Endpoint:** Komma/Semikolon-getrennt, Bereiche mit
  Bindestrich, ungültige Teile verworfen, Cap 64 Ports.
- **Durchgereicht bis port_probe:** scan-Endpoint → scan_sync → _scan_bg →
  scan(ports=...) → port_probe(ports=...).
- **🐛 Bigger-Fix unterwegs:** port_probe lieferte nur Hosts, nicht den
  offenen Port — jedes Gerät bekam port=8899 (Nvt-Default). Ein Gerät auf
  8554/2000/etc. wurde also auf dem FALSCHEN Port identifiziert und als
  „kein ONVIF" abgelegt. Fix: nach dem Probe je Host die Auftrags-Ports
  nachtesten und dev.port auf den ersten Treffer setzen (bewiesen:
  172.21.0.2 mit ports=[8554] → port: 8554 statt 8899).
- **UI-E2E:** Scan aus dem Panel mit ports=8554 → gefunden, port 8554 im
  Ergebnis, 0 JS-Fehler. (Hinweis: Der Scan braucht ~15-25s im /24 — das
  Status-Feld zeigt live „läuft Ns…".)

Commits: Port-Feld `…` (deploy rc=0) · Port-Mapping-Fix + Deploy.

---

## ✅ Erledigt: Watchdog Fall 4 — No-Frame-Timeout beim Start (18.11. ~02:20)

**Anlass:** Die .61 hing am 18.11. mit „Port offen, aber stumm" (RTSP-Dienst
der Kamera nach Flap) — ffmpeg lief formal, aber kam nie zu Frames. Der
Stall-Watchdog braucht `active_clients > 0`; ohne Viewer lief der Hang
stumm bis zum Idle-Freigeben.

**Neu:** `start_frame_timeout_s` (Default 60 s, env `START_FRAME_TIMEOUT_S`):
Liefert ein Stream innerhalb des Fensters nach Start **keinen einzigen
Frame**, startet der Watchdog neu — **ohne Client-Abhängigkeit** (das ist
der Unterschied zum Stall-Fall). Backoff/Max-Restarts gelten weiter
(dauerhaft tote Kameras eskalieren sauber).

**Kontext bei der Abnahme:** Die .61 erholtete sich (nach Mikes Power-
Cycle) während des Tests — der Watchdog hatte nichts zu feuern, aber der
Frame-Nachweis lief: `last_frame_at` tickte sekündlich, state running.
Die Mechanik steht und greift beim nächsten Flap (der kommt, siehe
12.11. + 18.11.).

Commits: `…` (rtsp.py + app.py, deploy rc=0).

---

## ✅ Erledigt: Echtzeit-Ton im MJPEG-Modus (18.11. ~02:46–03:10)

**Bug (Mike):** „Der Echtzeit-Ton im MJPEG-Modus lässt sich nicht aktivieren."
Der 🔊-Button blieb disabled.

**ZWEI Bugs zusammen:**

1. **`playMjpeg` disabled den Button hart** (`audioEnable(false)` —
   Legacy aus der Zeit, als Ton nur aus dem HLS-<video> kam; seit dem
   WS-Pfad (12.11.) ist der Ton modus-unabhängig). Fix: gleiche Prüfung
   wie im HLS-Pfad.
2. **`audioAvailable` fragte das falsche Flag:** `hls/info.audio` kommt
   aus der Master-Playlist — die existiert nur bei laufendem HLS. Im
   MJPEG-Modus: `audio: false` trotz Ton (Beweis: okam55 ffprobe
   pcm_alaw, hls/info audio:false). Fix: Erst `cam.info.has_audio`
   (aus der Probe, modus-unabhängig), hls/info als Fallback.

**Und ein dritter auf dem Weg:** Der Autoplay-Pfad (`autoSelectStream`
— läuft bei JEDEM Kamera-Klick) rief `audioEnable` NIE (nur der
manuelle Play-Button tat es), und die erste Fix-Position stand hinter
dem `if (!needProbe) return` — bei Kameras mit bekannter Auflösung
verließ die Funktion vorher. Endposition: VOR dem needProbe-Block.

**E2E (Playwright, echtes Mikrofon-freies Browser-Audio):**
Button aktiv im MJPEG-Autoplay → Klick → 🔊 → **WS running, 1 client,
192.000 bytes übertragen** — Echtzeit-Ton im MJPEG-Modus läuft.

Commits: audioEnable-Position `…` (3 Deploys, zwei mit Syntax-/Positions-
Fehlern — der deploy.sh-JS-Check fing den ersten sauber ab).

---

## 💡 Ideen-Pool (18.11. ~03:35, Mike sammelt Erfahrungen — freie Vorschläge)

Nicht beauftragt, aber aus der Architektur heraus sinnvoll weiterzubauen.
Reihenfolge = mein Vorschlag nach Nutzen/Aufwand. _(Stand 23.11.: Abhängigkeiten aktualisiert.)_

1. ~~**Event-Historie mit Bildern**~~ — ✅ **erledigt 19.11.** (eigener Abschnitt).
2. **Benachrichtigungen** — KI-Erkennung (z. B. Person auf dem Balkon,
   .61) → Push aufs Handy. Telegram-Kanal existiert im Setup; der
   on_event-Callback ist die einzige Verdrahtungsstelle. *(23.11.: jetzt
   trivial im eigenständigen Container — keine A0-Kopplung mehr.)*
3. ~~**Zeitraffer / Zeitraum-Export**~~ — ✅ **erledigt 19.11.** (eigener Abschnitt).
4. **Grid-Sync-Playback** — Mehrkamera-Raster existiert; Live-Sync aller
   Streams mit gemeinsamer Timeline-Position wäre der nächste Schritt
   (HLS-Latenz macht das knifflig, MJPEG einfacher).
5. **KI-Regel-Ebene** — ✅ **Kern erledigt 22.11. als Kontext-Regeln**
   (Zeitfenster + Wochentage + Klassenfilter + Unterdrücken + Boost, Panel
   „Regeln"). Übrig: Zonen-Einbindung in die Regeln („Person in Zone X
   ABER nur 22:00–06:00") — Bausteine vorhanden (zonen + rule_engine).
6. **No-Frame-Watchdog-Erweiterung** — der 18.11.-Fall („.61 hängt
   formal-laufend") ist behoben; next level: Flap-Erkennung mit
   exponentiellem Backoff PRO Kamera (verhindert Reboot-Churn bei
   dauerhaft toter Hardware). *(23.11.: .61 hat WLAN-Zicken gehabt —
   Kandidat, falls es sich wiederholt.)*

7. ~~**Native Installation auf dem Homelab-Host**~~ — **obsolet (23.11.):**
   der eigenständige Container ist die sauberere Lösung — Isolation bleibt
   erhalten, das Recreate-Risiko ist durch den A0-Entkopplung weg, und
   das Image `schorschisdvr:local` ist der Disaster-Recovery-Baustein
   (Rebuild aus `standalone/Dockerfile` in ~2 min).

8. **Kamera-Rückkehr-Restart** (24.11., aus der .61-/LAN-Ausfall-
   Erfahrung) — der Autostart läuft nur beim Container-Boot; wenn 'ne
   Kamera nach einer Abschalt-/Offline-Phase **zurückkommt**, startet der
   Recorder/Motion/KI **nicht** automatisch. Der Reachability-Watchdog
   sieht den Online-Übergang (offline→online) aber schon — die
   Verdrahtungsstelle wäre: bei `reachable`-Kante `record/rolling` +
   `motion` + `ki` (bzw. die konfigurierten) neu triggern. Saubere,
   kleine Erweiterung.

9. **KI-Slot-Priorität** (24.11., nach dem Neustart) — bei
   `KI_MAX_CONCURRENT=2` und 3 KI-Kameras verdrängt das System bei einem
   Start die **letztgestartete** (FIFO-Drang), und wer nach einem
   Container-Restart die 2 Slots bekommt, ist unbestimmt. Optionen:
   (a) `KI_MAX_CONCURRENT=3` auf der 4-Kern-Box (messen, wie viel Last),
   oder (b) eine **Prioritätsliste** pro Kamera (wer bekommt bei Knappheit
   den Slot — z. B. Balkon .61 > Flur .59 > O-KAM .55).

10. **Container-Zeitzone** (24.11., Kosmetik) — der DVR-Container läuft
    in **UTC**, die Log-Timestamps sind also MEZ minus 1h. Nichts kaputt,
    nur verwirrend im Log-Panel. Fix: `TZ=Europe/Berlin` in der Compose
    (oder die App auf explizite lokale Zeit umstellen).

**AgentZero-Sparring (24.11. ~04:00, Mike: „frag A0 nach neuen Ideen")**
— A0-Vorschläge für den Schritt „Spielerei → morgens-checken":

11. **Morgens-Briefing (Telegram)** — automatische Zusammenfassung der
    letzten 12 h: Anzahl KI-/Motion-Events, Top-3-Thumbnails als
    Kollage, „alles ruhig" oder Handlungsbedarf. *(A0-Empfehlung Nr. 1 —
    kombiniert mit Idee 2 = der Morgen-Check.)*
12. **Kamera-Gesundheits-Ticker** — pro Kamera: letzte Frame-Zeit,
    Online/Offline-Kachel, Alert bei Stillstand > 10 min. Verhindert,
    dass man abends entdeckt, dass 'ne Kamera seit Tagen tot ist.
    *(A0-Empfehlung Nr. 2. Verknüpft mit Idee 8 (Rückkehr-Restart).)*
13. **Home/Away-Schaltung** — Schalter (manuell oder per WLAN-Pickup
    des Handys): zu Hause = keine Pushes/Aufnahmen innen, unterwegs =
    scharf. Alltags-tauglich ohne tägliches Konfigurieren.
14. **Falschalarm-Review** — KI-Events mit Konfidenz-Score +
    Daumen-runter; bei gehäuften Fehlauslösers Zone-Empfehlung.
    Baut Vertrauen in die KI.
15. **Speicher-Traffic-Licht** — Belegung, geschätzte Resttage, größte
    Verbraucher pro Kamera. Ein Blick: „Platz reicht" oder „Aufräumen".
    *(Bausteine existieren: /api/storage/usage — fehlt nur die "Resttage"
    -Projektion + Visualisierung.)*

---

## ✅ Erledigt: Supervisor-Recreate-Schutz (19.11. ~12:00–12:55)

**Fund (nach dem Recreate vom 19.11.):** `/etc/supervisor/conf.d/
supervisord.conf` wird bei jedem Container-Recreate aus dem **Image**
neu erzeugt (die Datei ist nicht gemountet) — danach fehlten ALLE
Projekt-Programme. App, mediamtx und fuzo-Publisher liefen nur noch als
Handstart und wären beim nächsten Recreate still gestorben. Dasselbe
Muster kostete am 15.11. schon die Credentials.

**Fix (Commit `8f6f6cf`):**

1. **Kanonische Config in den Bind-Mount:**
   `supervisord.programs.conf` (11 Programme) liegt jetzt in
   `/a0/usr/workdir/schorschisdvr/` — überlebt jeden Recreate.
2. **Wächter `ensure-supervisor.sh`** als Supervisor-Programm
   (`run_ensure_supervisor`): prüft zyklisch (60 s), ob
   `[program:run_schorschisdvr]` in der Live-Config steht; fehlt er,
   stellt er die kanonische Config wieder her (Backup des Ist-Stands
   nach /tmp, dann `reread` + `update`). Idempotent.
3. **fuzo-Publisher unter Aufsicht** geholt (war der letzte Handstart).

**Live getestet:** Programme aus der Live-Config entfernt (Recreate-
Schaden simuliert) → Wächter hat innerhalb von 60 s selbst geheilt
(11 Programme wieder da), App/Streams unbeschadet.

**Ergebnis:** Ein Recreate beschädigt die Prozessaufsicht nicht mehr —
das 15.11.-Muster („Recreate löscht still Project-Dateien aus dem
Image-Layer-Kontext“) ist für den Supervisor abgedeckt. Credentials
sind seit 15.11. recreate-sicher, Config-Live-Datei jetzt auch.

---

---

## ✅ Erledigt: Event-Historie mit Bildern (19.11. ~21:45)

**Wunsch (Mike):** „Baue die Event-Historie mit Bildern" (Ideen-Pool-1).

**Feature:** Neues „🕘 Historie"-Panel in der Button-Leiste — eine
aggregierte Chronik über ALLE Ereignis-Quellen:

- **`GET /api/events/history`** (cam_id, day, limit) fusioniert drei
  Quellen chronologisch (neueste zuerst):
  1. **Motion-Snapshots** (Platte, recordings/motion/<cam>/) — 1930 Stück,
     Timestamp aus dem Dateinamen geparst
  2. **Alarm-Events** (Platte, recordings/events/<cam>/) mit Clip-Link
     (event_full.mp4) **und Vorschaubild**: thumb.jpg wird per ffmpeg aus
     dem Event-Video erzeugt und gecacht (erster Aufruf baut, danach
     nur noch Lesen) — Bool-Sperre gegen Doppel-Erzeugung
  3. **KI-Events** (Speicher) mit erkannter Klasse + Inferenz-Dauer
     (Hinweis: nur seit letztem App-Neustart, Disk-Persistenz für
     KI-Events fehlt noch — notiert für später)
- **UI:** Tages-Dropdown, Kamera-Scope (folgt der aktuellen Auswahl),
  Vorschaubild je Eintrag,far­bige Badges (motion/alarm/ki),
  Clip-Download. Echter Lazy-Load der Bilder.

**Zwei Bugs auf dem Weg (beide deployed):**
1. `asyncio.Lock().acquire_nowait()` in einem **sync** Helfer — crashte
   mit 500 (`AttributeError`). Fix: Bool-Set-Marker statt Lock
   (Python-Standard-Wissen: Lock gehört in async-Code).
2. Die erste Lock-Variante wurde nie freigegeben → alle Thumbs blieben
   None (Endpoint lieferte img:false). Mit Log-Zeilen im Helfer
   verifiziert: rc=0, existiert=True — jetzt img:true in der API.

**E2E (Playwright):** Panel öffnet sich, 60 Einträge geladen, Badge
1990, Scope „alle Kameras", erstes Item „Alarm (ki)" mit **geladenem
Vorschaubild (1280px breit)**, 0 JS-Fehler.

Commit: `…` (app.py + index.html + style.css).

---

## ✅ Erledigt: Zeitraffer / Zeitraum-Export (19.11. ~23:40)

**Wunsch (Mike):** „Zeitraffer/Zeitraum-Export" (Ideen-Pool-3).

**Feature:** Neues „⏱️ Zeitraffer"-Panel mit zwei Bauplänen:

1. **Alarm-Export** (`source=hls`, Default): Event-Dropdown (alle
   Alarm-/KI-Events der gewählten Kamera) → der Clip des Events wird
   bereitgestellt (event_full.mp4 direkt, sonst concat der
   TS-Segmente). Ein echter **Mitschnitt** des Zeitraums.
2. **Snapshot-Zeitraffer** (`source=snapshots`): Motion-Snapshots →
   ffmpeg-Bildsequenz (`%05d.jpg` via Symlinks) → MP4 mit wählbarer
   Ausgabe-FPS. Zeitraffer-Geschwindigkeit = Ausgabe-fps.

**Backend:** `POST /api/cameras/{id}/timelapse` (Hintergrund-Job,
   Job-Dict wie beim ONVIF-Scan) + `GET .../status?job_id` +
   `GET .../download?job_id`. History-Endpoint bleibt unberührt.

**UI:** Quellwahl, Event-Dropdown (aus /record/events), FPS-Feld,
   Job-Polling (1,5s), Ergebnis als `<video>` + Download-Link.

**Drei Deploy-Funde (alle gefixt):**
1. `Dict` nicht importiert (NameError beim App-Start → Rollback)
2. Deploy-Rollback überlagert neue Datei — docker cp nach manuellem
   Rollback erforderte **doppeltes** Kopieren (erst Deploy schlug fehl,
   dann cp, dann supervisorctl restart: ok)
3. `recorder.hls_dir` existierte nicht (hls liegt am manager) —
   `manager.hls_dir` korrigiert

**E2E (Playwright):** Panel offen, 4 Events im Dropdown („KI · 19.11.
2026, 21:28"), Klick → Job läuft → **„Fertig — Video unten, Download
rechts"**, `<video>`-src + Download-Link auf den Job zeigen,
0 JS-Fehler.

**Material-Lage (realistisch):** Alarm-Events liefern 20-48s-Clips —
genau das war der Plan. Reine Snapshot-Zeitraffer brauchen eine
regelmäßige Snapshot-Quelle (derzeit nur Motion-ausgelöste Snapshots,
also dünn gesät) — Zeitraffer wird richtig interessant, wenn eine
Dauer-Snapshot-Option (z. B. alle 5s ein Standbild) dazukommt.
Notiert als nächster Ausbaustufe.


---

## ✅ Erledigt: Online-Badge mit Reachability-Ping (20.11. ~03:05–03:25)

**Wunsch (Mike):** Der Online/Offline-Badge braucht einen Timer — Ping
alle 60 s auf einen bekannten Port, Erfolg = online.

**Umsetzung:**
- **Neues Modul `camera/reachability.py`:** ReachabilityProber, 60s-Loop
  (start/stop am Lifespan), TCP-Connect-Test auf den **RTSP-Port aus der
  rtsp_url** (geparst, nicht hardcoded — die .55 hat 10554, die .59 554).
  Ergebnis: `cam.reachable` (True/False/None=ungeprüft) + `last_probe_at`.
- **health_snapshot** liefert beide Felder an die UI.
- **Badge-Logik (4 Zustände):**
  - **grün leuchtend** = online + eingeschaltet
  - **grün hohl** = online, aber ausgeschaltet (Kamera hängt am Netz, ist
    nur per Power-Button deaktiviert)
  - **rot** = OFFLINE (RTSP-Port nicht erreichbar — der eigentliche Alarm)
  - **grau** = noch nie geprobt
  Tooltips erklären jeden Zustand.
- Ping-Intervall: 60 s (Mikes Vorgabe), konfigurierbar im Prober.

**Live-Beweis:** Alle 4 Kameras geprobt (1. Lauf); im 2. Lauf war die .55
tatsächlich offline (10554+10080 beide zu — Kamera-Flap) → Badge **rot**,
die anderen grün. Genau der gewünschte Effekt: Netzwerk-Flaps sichtbar,
ohne dass ein Stream laufen muss.

Commits: reachability-Modul + Badge-Logik + CSS (deploy rc=0).

---

## ✅ Erledigt: Dauer-Snapshot-Option (20.11. ~22:20–23:20)

**Wunsch (Mike):** „Dauer-Snapshot-Option, einstellbar" — der fehlende
Baustein für echte Zeitraffer (Ideen-Pool-3-Ausbau).

**Feature:** `timelapse_interval_s` in der Motion-Config (Default 0 = aus):
alle N Sekunden ein **reines Szene-Standbild** (ohne bbox/Rechteck — der
Zeitraffer soll die Szene zeigen, nicht unsere Diagnose-Zeichnung),
unabhängig von Bewegung, im selben Ordner wie die Motion-Snapshots →
der Zeitraffer-Endpoint frisst beide Arten unverändert.

**UI:** „Dauer-Snapshot"-Feld im Motion-Panel (2–3600 s, leer = aus),
Tooltip erklärt den Zweck. **motion/status** liefert den Wert zurück.

**E2E (echte Kamera fuzo, 5s-Intervall):**
- Snapshots-Zuwachs: **156 → 160 in 15 s** (= 3–4 im 5s-Takt ✓)
- Dateinamen mit 5s-Abstand: …202, …207, …212, (…214 = Motion-Event
  dazwischen — beide Arten koexistieren) ✓
- motion/status config: timelapse_interval_s: 5.0 ✓
- Deploys rc=0, Motion läuft, danach sauber gestoppt.

**Nutzen:** Damit baut der Zeitraffer-Endpoint jetzt echte Tag-Zeitraffer —
Dauer-Snapshot an (z. B. 10 s) → über den Tag sammeln → „Tag in 60
Sekunden" mit einem Klick.


---

## ✅ Erledigt: Grid-Sync-Playback (20.11. ~23:33–00:10)

**Wunsch (Mike):** „jetzt kommt das Grid-Sync-Playback" (Ideen-Pool-4).

**Feature:** KI-Sync-Checkbox im Mehrkamera-Raster — **KI-Bounding-Boxen
in ALLEN Kacheln gleichzeitig**:

- **Canvas je Kachel** (`.grid-ki-canvas`), liegt absolut über dem
  Kachel-<img> (dieselbe Technik wie das Einzel-KI-Overlay im Viewer)
- **Gemeinsamer 1s-Poll** (`gridSyncTick`): fragt `/ki/last` je Kamera
  parallel ab (`Promise.all`), zeichnet Boxen + Labels in den Kachel-Canvas
- **Statuszeile:** „N Kachel(n) mit KI · M Objekte" — auf einen Blick,
  was die KI im gesamten Raster sieht
- **Skalierung:** Canvas nutzt die nativen Bildmaße (960/1280/2304…) und
  skaliert per CSS auf die Kachel — Boxen bleiben exakt auf den Personen
- **Aus-Schalter:** Checkbox aus = alle Canvas sauber leeren + Timer stop

**E2E (Playwright, echte Streams + echte KI):** fuzo-KI lieferte
9 Personen im letzten Frame → Checkbox an → **Canvas sichtbar (block,
960px), Statuszeile „1 Kachel(n) mit KI · 4 Objekte"** (nur die letzte
Objektgruppe im KI-Cache zählt — pollt weiter) · 0 JS-Fehler.
Wichtig gelernt: das MJPEG-Bild braucht 5–8s bis zum ersten Frame — die
Canvases warten korrekt auf `naturalWidth > 0` (kein Zeichnen ins Leere).

**Damit abgehakt:** Ideen-Pool-4. Das Raster ist jetzt ein echtes
Multi-Kamera-KI-Cockpit — alle KI-aktiven Kameras gleichzeitig mit
Personen-Boxen im Blick.


---

## ✅ Erledigt: Bugfix-Runde (21.11. ~00:30–01:15)

**Anlass (Mike):** „und jetzt noch ne bugfix-runde."

**Vier Funde, alle gefixt + deployed (rc=0 je Stufe):**

1. **KI-Events-RAM-Wachstum (schwer):** `self.events[cam_id].append(event)`
   in eine **unbegrenzte Liste** — bei Dauer-KI (fuzo, ~5 Events/min =
   **7200/Tag**) frisst das RAM sichtbar. Fix: `deque(maxlen=100)` wie im
   Motion-Modul (bewährtes Muster), inkl. beim Disk-Load.
2. **Reachability-Probing serial:** eine hängende Kamera (3s-Timeout)
   verzögerte alle dahinter — bei 4 Kameras mit Flap bis zu 12s gestaffelte
   Badge-Updates. Fix: `asyncio.gather` parallel.
3. **hist-day-Filter Format-Mismatch:** Das UI baute seine Tages-Optionen
   aus dem Zeitstring (`"19.11."`), der Backend-Filter verglich aber
   `"YYYY-MM-DD"` → **der Filter griff nie** (0 Events für jeden Tag).
   Fix: Backend akzeptiert beide Formen (Normalisierung über struct_time),
   UI baut Optionen als `"TT.MM"` dynamisch aus den Events.
4. **Day-Optionen dynamisch:** Statt statischem Dropdown werden die
   vorhandenen Tage beim Laden in die Selectbox injiziert (nur Tage mit
   Events erscheinen überhaupt).

**Verifikation:** `day=21.11` → 0 (korrekt, noch keine Events heute),
ohne Filter → 2664 (alle). JSONL-Wachstum jetzt durch maxlen begrenzt
(100 je Kamera im RAM; die Platte wächst weiter — dafür gibt's ja die
Storage-Retention).

Commits: b190546, 13ebdae, 6a630c3 (+ Deploys).

---

## ✅ Erledigt: Versions-Badge + Credit im Header (21.11. ~02:55–03:05)

**Wunsch (Mike):** Im WebUI-Titel (neben „SchorschisDVR") die
Versionsnummer + „developed by Schorsch (KI-Assistent)".

**Umsetzung:**
- **deploy.sh schreibt den Git-Commit + Datum in
  `/tmp/schorschisdvr-version`** (docker cp nach Stufe 2) — die Version
  ist damit DEPLOY-gebunden, nicht manuell gepflegt
- **App-Index ersetzt `{{ version }}`** beim Ausliefern (Fallback:
  Datei-Datum, falls die Versions-Datei fehlt)
- **Header:** Versions-Badge (Akzent-Farbe, Git-Hash + Deploy-Datum)
  + rechtsbündiger Credit „developed by **Schorsch** (KI-Assistent)"

**E2E:** Badge zeigt `9439179 21.11.26 03:03` (der Deploy-Commit von eben
— automatisch), Credit rechts im Topbar, 0 JS-Fehler.

Nutzen: Mike sieht auf einen Blick, WELCHE Version im Browser läuft —
besonders nach Deploys (vorher: Raterei, ob der neue Code schon da ist;
jetzt: Hash vergleichen).

Commit: `9439179` (selbstreferenziell die erste Version im eigenen Badge).

---

## 💡 Neue Ideen-Runde 21.11. (Mikes Nachtschicht-Auftrag + REA-Sparring mit AgentZero)

Mikes Auftrag (21.11. ~03:11): „wenn du von neuen ideen träumst, setz es
auf die roadmap — du kannst auch agentzero um hilfe bitten, der hat REA
onboard".

### 🤖 AgentZero-Vorschläge (REA-Sparring, 21.11. ~19:30)

**Technik-Nachtrag:** AgentZero-MCP läuft jetzt auf `host:60080 →
container:80` (Web-UI auch 60080!). TOOLS.md-Pfad „5080" ist veraltet.

1. **Kameraübergreifende Event-Korrelation** — YOLO-/Motion-Events der
   4 Kameras zu einer durchgängigen Timeline verknüpfen (Person verlässt
   Cam A → wird auf Cam B weiterverfolgt). *REA:* Person-Tracking über
   Kamera-Grenzen wäre echtes Alleinstellungsmerkmal vs. AgentDVR.
   **Haken:** Ohne Re-Identifikation (Gesicht/Body-Embeddings) bleibt's
   heuristisch (Zeitfenster + Zonen-Übergänge) — als Stufe 1 machbar.
2. **Kameras-Hot-Standby mit Failover** — Health-Check pro Stream, bei
   Ausfall automatisch auf Backup-Stream/Zuletzt-gesehenes-Standbild.
   *REA:* Nachts darf kein Feed schwarz bleiben. **Bei uns relevant:**
   Genau das .61-Szenario (RTSP-Hang) — wir haben Watchdog-Stufe 1,
   fehlendes Standbild-Fallback wäre der nächste Schritt.
3. **KI-gefilterte Zeitleiste (Jump-to-next-event)** — nur
   YOLO-/Motion-Ereignisse abspulen statt Stunden Leerlauf. *REA:*
   Größte Hürde bei DVRs = Durchsehen. **Bei uns:** Historie-Panel hat's
   halb (Event-Liste + Clip-Links) — im Player-View noch ein
   „Nächstes Event"-Button (kleiner Aufwand, großer Gewinn).
4. **Kontextbezogene Aufnahme-Regeln** — Recording/Alerts nach
   Tageszeit + erkannten Mustern (z. B. verstärkte Alarmierung ab 22 Uhr).
   *REA:* Reduziert Speicher- und False-Alarm-Last. **Bei uns:**
   = Idee 5 (KI-Regel-Ebene), von REA bestätigt als Priorität.

**Ehrliches REA-Feedback (Lücken vs. AgentDVR):**
- Multi-User/Lizenzverwaltung (kaum relevant privat)
- **Mobile Push mit Rich Media** → = Idee 2 (Telegram), REA-Bestätigung
- ONVIF-Kompatibilitätsmatrix (für uns: die .61-Reboot-Lücke dokumentieren)

### 🌙 Schorschs eigene Nacht-Ideen (21.11. ~03:15)

5. **Motion-Heatmap über den Tag** — Stundenverteilung der Events
   (12/24-Stunden-Histogramm) „Wann läuft was?" — nützlich für
   Kamera-Feinabstimmung, klein und hübsch.
6. **Snapshot-Diff-Alarm** — Dauer-Snapshots vergleichen; Alarm wenn sich
   was ändert OHNE Motion-Trigger (Sicherung für knifflige
   Motion-Empfindlichkeit).
7. **Export-Bundle** — Zeitraffer + Historie + Clips als ZIP für
   Archivierung/Fallübergabe.

**Priorisierung (Schorsch-Vorschlag):** 3 (Jump-to-event) & 4/5
(Regel-Ebene) zuerst — kleinste Hebel, größte Wucht. 1 (Korrelation)
als großes Ziel, 5 (Heatmap) als schnelles UI-Schmankerl.

---

## ✅ Erledigt: Recreate-Fix — Host-Guard für Supervisor-Programme (22.11. ~02:45–02:55)

**Problem (2. Vorkommnis nach 15.11. Credentials):** Container-Recreate
erzeugt `/etc/supervisor/conf.d/supervisord.conf` neu aus dem Image →
alle 6 DVR-Programme weg. Der In-Container-Wächter
(`run_ensure_supervisor`) überlebt ein Recreate NICHT, weil er selbst
ein beaufsichtigtes Programm ist.

**Fix (Defense in Depth, 2. Ebene):**
- **Host-Guard** `/home/<user>/.openclaw/scripts/agentzero-dvr-supervisor-guard.sh`
  — läuft als **root crontab alle 5 min** (lebt außerhalb des
  Containers, überlebt JEDES Recreate):
  - Marker `[program:run_schorschisdvr]` fehlt in der Container-Config →
    kanonische Config aus Bind-Mount zurückkopieren (mit
    Sicherheits-Snapshot), `supervisorctl reread + update`, verifizieren
  - Sonst ruhiger Exit (kein Log, keine Aktionen)
- **E2E-bewiesen:** Marker simuliert entfernt → Guard hat's in ~6s
  repariert (Log: AKTION → OK, App RUNNING), idempotenter Regelbetrieb
  ohne Log-Spam.
- In-Container-Wächter bleibt als 1. Ebene (60s-Zyklus), Host-Guard als
  2. (5min-Zyklus) — beide idempotent, beide aus derselben kanonischen
  Quelle im Bind-Mount.

**Log:** `/home/<user>/.openclaw/scripts/agentzero-dvr-supervisor-guard.log`
(cron `*/5`, root). Recreate ist damit kein DVR-Fallrisiko mehr.

---

## ✅ Erledigt: Feature-Runde 22.11. — REA-Ideen 3 & 4 (22.11. ~03:00–04:50)

**Ideenquelle:** AgentZero-REA-Sparring (21.11.), Mikes Segen: „machen
wir 3 und 4".

### 3) Jump-to-event (Player springt auf Events)
- **`GET /api/cameras/{cam_id}/jump?ts=…&before=6&after=6`** baut aus dem
  HLS-Ringpuffer eine **VOD-Playlist** (ENDLIST) rund um den Event-
  Zeitpunkt — Segmente werden NICHT kopiert, nur referenziert
- **Window wird aus der echten Playlist geparst** (E2E-Fund: ffmpeg-
  Segmente sind 3.2s, nicht die nominale 2s — Nennwert hätte Events um
  ~12s falsch verortet); Event außerhalb des Rings → saubere Ablehnung
  mit Hinweis auf den Clip-Link
- **UI:** Jeder Historie-Eintrag bekommt „▶ Event" (springt im Player zum
  ±6s-Fenster), Player zeigt VOD-Banner mit „⏮ Zurück zum Live"
- **Bug des Tages (gefixt, E2E-Nachweis):** Parser-Branch für
  `#EXTINF:` hatte kein `continue` → EXTINF-Zeilen landeten als
  Segment-Namen in der Jump-Playlist. Kontrollierter 19-Segment-Test +
  30×-Loop + Playwright-E2E (frisches Event → Banner „▶ Alarm (e2e-fresh)",
  3 Segmente, „▶ läuft (JUMP)", 0 JS-Fehler)

### 4) Kontext-Regeln (tageszeitabhängige Alarmierung)
- **`app/camera/context_rules.py`** — Engine + JSON-Persistenz
  (`recordings/rules/rules.json`, Bind-Mount → überlebt Recreate)
- **Effekte (kombinierbar):** Sensitivitäts-Boost (−100…+100, wirkt
  LIVE im Motion-Loop, 30s-Refresh), KI-Klassen-Filter („nur person"),
  Alarm-Unterdrücken, Label (in Historie/Event-Meta sichtbar)
- **Gate-Logik:** `on_motion_event`/`on_ki_event` prüfen VOR dem Trigger
  (`check_trigger`); Recorder taggt Events mit `rule_labels`
- **API:** `GET/POST /api/rules`, `DELETE /api/rules/{id}`,
  `GET /api/rules/preview` („aktiv jetzt" — pro Kamera: Sens Basis→effektiv,
  Labels, Alarm an/aus)
- **UI:** neues Panel „🕐 Regeln" (Liste + Live-Preview + Editor mit
  Wochentag-Chips, Kamera-, Zeitfenster-, Klassen-, Boost-, Label-,
  Unterdrückungs-Feld)
- **Bug des Tages #2 (gefixt):** Rule-Engine wurde vor der
  `MotionManager`-Instanzierung verdrahtet → `NameError: motion` beim
  Start (Deploy-Rollback fing's, App blieb laufen). Reihenfolge korrigiert.
- **E2E:** Nachtmodus-Testregel 22–06 Uhr → Preview 03:44 zeigte
  „Sens 50 → 65 · Label Nacht" pro Kamera, Trigger-Gate loggte
  Unterdrückungen; Testregel danach wieder gelöscht

**Commits:** Engine+Gate+API, Parser-Fix, UI (siehe git log).
**Nächster Kandidat aus dem REA-Sparring:** 2 (Standbild-Failover bei
RTSP-Hang) — direkt motiviert durch die .61-Saga; oder 5 (Motion-Heatmap)
als schnelles UI-Schmankerl.

### 🛡️ Recreate-Fix: Update-Pfad E2E-bewiesen (22.11. ~05:00)
Mikes Erklärung (04:56): AgentZero updatet sich regelmäßig selbst
(self_update_manager.py), Inline-Updates scheitern oft → Container-
Recreate. **Das ist der reale Trigger für den Recreate-Fix** — kein
einmaliger Zufall. E2E gegen den Update-Pfad: Supervisor-Config auf
"Recreate-Zustand" gesimmt (nur Image-Programme) → Host-Guard
ausgeführt → alle 6 DVR-Programme wiederhergestellt, 12/12 RUNNING,
DVR-Health ok. Ab jetzt überlebt die DVR **jedes** AgentZero-Self-Update
automatisch (≤5 min Lücke, Guard-Intervall).

AgentZero-seitig offen (nicht DVR): Inline-Update-Abstürze —
Mike/AgentZero sehen da nach. Konsequenz (Recreate) ist unabhängig
davon abgedeckt.

### 🛠️ AgentZero-Update-Fix: Root Cause der Inline-Fehlschläge (22.11. ~05:30)
Mikes Hinweis (04:56) bestätigt & gelöst: Die Inline-Self-Updates
"krachten", weil der Update-Backup **50 GB** zippt — `/a0/usr/workdir`
ist ein Host-Bind-Mount (AgentDVR-Nachbau 38G + SchorschisDVR 12G),
der NICHT in den Backup-Exclusions stand. Single-Thread ~3 MB/s →
~3h. (24.10. — letztes funktionierendes Update — war der Zip 37 KB.)

**Fix:** `/exe/self_update_manager.py` gepatcht (`.bak-20261122`):
`workdir` (Bind-Mount, Host-persistent) wird aus dem usr-Backup
ausgeschlossen. Sicherheit: Bind-Mount ist separates FS (git clean
unantastbar) + `.gitignore usr/**/*` + `clean -ffd` ohne `-x`.

**Beweis:** Neuer Trigger → **v2.14 → v2.16 in 26 s** (statt ~3 h),
Backup-Zip 7,7 MB, workdir 50 G intakt, DVR-Health ok, AgentZero
antwortet per MCP. Update-Mechanismus-Doku: `trigger-update` schreibt
`/exe/a0-self-update.yaml`, `run_ui`-Neustart konsumiert es
(Inline: git-fetch/reset in `/a0` — **kein** Container-Recreate;
Recreate-Fallback erst bei Inline-Fehler → dort greift der DVR-Guard).

### 🛡️ Self-Update-Patch-Loop geschlossen (22.11. ~05:46)
**Befund:** Der Self-Update resetet `self_update_manager.py` (tracked in
`/a0`) → der workdir-Backup-Patch war nach dem Update WEG. Lösung im
bekannten Schema: kanonische gepatchte Version auf dem Host
(`~/.openclaw/scripts/agentzero-selfupdate-patched.py`), Guard-Check 2
stellt ihn nach jedem Reset wieder her (≤5 min) und frscht die .bak mit
der gepatchten Version auf. E2E-bewiesen (Simulation 05:46:28).
**Endzustand:** AgentZero-Updates = dauerhaft ~26 s (nicht ~3 h),
DVR überlebt jedes Update/Recreate, 50-GB-Bind-Mount dreifach gesichert.

### ⏰ AgentZero-Weekly-Update-Cron (22.11. ~05:55)
Mikes Wunsch: Update-Lauf als Cron, **Montag 18:00**.
- Wrapper `~/.openclaw/scripts/agentzero-weekly-update.sh` (host-cron-
  Pattern): Guard vorgelassen → trigger → run_ui-Neustart → auf
  Status-**MTIME** warten (ehrliches Signal) → Report.
- root crontab `0 18 * * 1`. **E2E-bewiesen** (live-Testlauf, harmlos da
  latest: 34 s, success, v2.16→v2.16, DVR ok).
- Log: `~/.openclaw/scripts/agentzero-weekly-update.log`

---

## 🧠 Architektur-Idee (22.11. ~06:20, Mikes Idee): SchorschisDVR bekommt einen **eigenen Container**

**Kernaussage:** Die DVR lebt heute im AgentZero-Container (`agentzero`, Image
`agentzero-migrated:20261110`) als Supervisor-Programme (`run_schorschisdvr`,
`run_mediamtx`, 3× Publisher, `run_ensure_supervisor`). Das ist der
Kopplungsgrund **aller** Schutzmechanismen, die wir die letzte Woche gebaut
haben — und sie alle heben nur Symptome, nicht die Ursache.

**Warum ein eigener Container (Motivation, direkt aus der Erfahrung):**
1. **Update-Kopplung:** AgentZero updatet sich selbst (Self-Update) →
   Container-Recreate → Supervisor-Config aus dem Image → DVR-Programme
   weg. Der 15.11. (Credentials) + 21.11. (Supervisor) + 22.11. (Patch-Reset)
   waren alles *derselbe* Grund in drei Verkleidungen. Ein eigener Container
   macht AgentZero-Updates **irrelevant** für die DVR — der 50-GB-Bind-Mount,
   der Update-Patch und der Recreate-Guard wären alle überflüssig.
2. **Isolation:** DVR-Load (4× ffmpeg-MJPEG + HLS + YOLO-KI-Loop, die
   Load-Average treiben auf 4 Kernen auf 9–12) konkurriert heute direkt
   mit AgentZero (REA, Browser, Codex-CLI, UI). Getrennte Container =
   separate Resource-View, `cpus`/`mem` Limits je Container, ein Crash/
   Update auf einer Seite trifft die andere nicht.
3. **Eigener Lifecycle:** DVR deployen/neustarten ohne AgentZero zu
   rühren und umgekehrt. Saubere `docker compose` für die DVR,
   eigene Health-Checks, eigene Backups.
4. **Port-Sauberkeit:** 8091 (DVR) + 80 (AgentZero-UI) + mediamtx 8554
   hocken heute alle auf einem Container; getrennt ist nachvollziehbarer.

**Zustand/Abhängigkeiten zu klären (vor dem Bau):**
- **Persistenz:** `recordings/`, `config.json`, `rules/`, `zones/`,
  `models/`, HLS-Ring müssen als **Bind-Mounts** an den neuen Container
  (oder Volumes) — so überlebt er Recreate wie jetzt. `recordings/` liegt
  aktuell im AgentZero-Bind-Mount `./workdir:/a0/usr/workdir` →
  `recordings/schorschisdvr`/`recordings` müssten auf Host neu gemountet
  oder migriert werden (50 GB, ein `rsync`, kein Problem).
- **Netzwerk:** Kameras (.59/.55/.61/.60) sind im LAN `10.0.0.0/24` —
  neuer Container braucht `network_mode: host` ODER ein Bridge-Netz, das
  die FritzBox-Reiches erreichen kann. Aktuell nutzt die DVR im
  AgentZero-Container das Container-Netz; RTSP/ONVIF zum LAN muss weiter
  funktionieren (ggf. `--add-host` / host-Netz).
- **KI-Modelle:** `models/yolo11n_opset21.onnx` (10 MB) + `onnxruntime`
  in die neue Image/venv.
- **Deploy-Pipeline:** `deploy.sh` deployt heute per `docker cp` in den
  AgentZero-Container (`agentzero`) + `supervisorctl restart`. Für einen
  eigenen Container: `docker compose` mit Build/Recreate, `deploy.sh`
  entsprechend umbauen (Compose-Datei + Image-Build statt cp+supervisor).
- **Audio/Speise:** mediamtx (RTSP-Testquelle `kitest`/`kitest169`) gehört
  dann entweder mit in die DVR-Compose oder bleibt Test-Artefakt.

**Empfohlene Umsetzung (Stufen, low-risk):**
1. **Dockerfile + docker-compose.yml** für SchorschisDVR (Python 3.x base,
   `uvicorn web.app:app`, `ffmpeg`, `mediamtx`, ONNX-Runtime; Bind-Mounts
   für recordings/config/rules/zones/models).
2. **Paralleler Betrieb:** neuer Container bauen + starten, beide
   kurz parallel (Port 8091 frei machen für die Test-Instanz), E2E
   (4 Kameras, KI, Motion, Timeline, PTZ, Jump, Regeln) — beweisen, dass
   der eigenständige Container alles kann.
3. **Cutover:** AgentZero-DVR-Programme aus der Supervisor-Config nehmen
   (oder Container-Port 8091 umleiten), Host-DNS/Doku auf die neue
   Adresse zeigen, alten Pfad als Fallback behalten.
4. **Aufräumen:** Guard/Recreate-Fix-Logik vereinfachen (die war
   Kopplungs-Symptom-Handling); nur noch der DVR-eigene
   Lifecycle-Schutz bleibt.

**Trade-off (ehrlich):** Ein eigener Container kostet ein Image zu
bauen + Deploy-Pipeline-Umbau + kurz Zeit bei Migration, dafür verschwindet
die ganze AgentZero-Kopplung (Updates, Recreate, Patch-Reset, CPU-
Konkurrenz) auf einen Schlag. Die Guards, die wir gebaut haben, werden
nicht *falsch* — sie wären nur *nicht mehr nötig*.

**Status:** ✅ **ERLEDIGT 23.11.** — siehe Meilenstein-Abschnitt
„✅ 23.11.2026: DVR eigenständig (Cutover DONE)" unten.

---

## ✅ 23.11.2026: DVR eigenständig (Cutover DONE)

**Meilenstein:** SchorschisDVR läuft nicht mehr im AgentZero-Container, sondern in
eigenem Container `schorschisdvr` (Port 8091, Compose in `standalone/`).
AgentZero-Updates/Recreates treffen die DVR **nicht** mehr.


### Was damit erledigt/entkoppelt ist
- [x] Standalone-Image `schorschisdvr:local` (Dockerfile + Compose + prepare-data.sh)
- [x] E2E auf 8092 (alle 3 echten Kameras: .59, .55, .61 + fuzo-Testquelle)
- [x] 19 GB LIVE-Daten übernommen (cp, reversibel; Rollback-Sicherheitsnetz steht)
- [x] Cutover auf 8091, Live-Aufzeichnung verifiziert
- [x] DVR aus A0 entfernt: Supervisor-Block weg, `supervisord.programs.conf`
      (kanonische Quelle) ohne DVR, Marker in `ensure-supervisor.sh` + Guard auf
      `run_mediamtx`, A0-Compose ohne `8091:8091`
- [x] Guard-Cron: schützt jetzt A0-Projekt-Programme (nicht mehr die DVR)

### Nachsoak-Cleanup — ✅ erledigt 23.11. ~03:00 (Mike: vorzeitig)
- [x] Orphan-Daten `docker/agentzero/workdir/schorschisdvr/` (17 GB)
      selektiv geräumt — **wichtig:** A0-Testinfrastruktur blieb stehen
      (mediamtx, teststream.sh, Fixture-Bilder, Wächter-Dateien; die laufen
      die A0-Programme)
- [x] `/tmp/*`-Backups im A0-Container räumen (48× broken-Backups + Cutover)
- [x] ensure-supervisor-Loop fixiert (Marker → run_mediamtx, neu gestartet)
- [ ] Bei dauerhaft stabil: `standalone/docker-compose.yml`-Kommentare
      (Parallelphase) aufräumen — Kosmetik, kein Risiko
- [x] A0-Image auf v2.16 neu committet (20261123) + Compose-Punkt —
      Recreate-Rückfall auf v2.14 damit behoben

## ✅ Abgeschlossen: SchorschisDVR auf GitHub veröffentlichen (25.11. GO → 6.12. fertig)

_Ziel: öffentliches GitHub-Repo — sauber, sicher, für andere installierbar._
_Datum 2026-11-25: Inventur, Secret-Scan, Install-/Uninstall-Routinen._
_6.12.: Public-Release abgenommen — frisches Repo mit sauberer 1-Commit-Historie._

### ✅ Erledigt: Install-/Uninstall-Routinen (25.11.)

- `install.sh` (Repo-Root): **native Installation ohne Docker** —
  `/opt/schorschisdvr` (venv + App), `/var/lib/schorschisdvr` (Daten;
  Default 16.12. auf `/opt/schorschisdvr-data` umgelegt),
  systemd-Service `schorschisdvr`, Port 8091 (default), Health-Check
  mit Rollback-Hinweis. Flags: `--port`, `--prefix`, `--data`, `--dry-run`.
  Vorab-Checks: root, python3 ≥3.10, ffmpeg/ffprobe, Port frei.
  Env-Laufzeitwerte nach `/etc/schorschisdvr.env` (600) — die App liest
  dieselben Variablen wie der Container (CONFIG_PATH/RECORDINGS_DIR/…).
- `uninstall.sh`: Service stoppen + deaktivieren, Unit + Env + App weg.
  **Daten bleiben per Default** (Aufnahmen/config/Creds), `--purge` mit
  Bestätigung. Idempotent (keine Installation → "nichts zu tun").
- Docker bleibt der empfohlene Weg (`docker compose up -d`); native
  Install ist für Docker-freie Hosts und die öffentliche Verifizierung.

### ✅ Pflicht vor dem Push (Secrets/IPs) — **abgenommen 5.12. (`c09c1d6`)**

> **WICHTIGER HINTERGRUND:** Das Repo war bereits seit 29.11. **public**
> (Push passierte außerhalb der damaligen Checkliste). Der aktuelle
> Baum ist seit `c09c1d6` sauber — die **233 Commits der Historie
> enthalten die alten Werte noch** (Forks: 0, Stars: 0). Siehe Punkt
> „Commit-Historie“ unten für die endgültige Entscheidung.

- [x] `.61`-Username + **GLY NAV Seriennummer** (`<user_61>` / `<serial>`)
      → Platzhalter (ROADMAP 210/253/358/1797, ptz_gly.py). Die Seriennummer
      war im ersten Scan übersehen worden — im 2. Pass raus.
- [x] `standalone/.env` — war bereits NICHT getrackt (nur `.env.example`),
      `.gitignore` enthält `.env`. Nachgewiesen per `git ls-files`.
- [x] LAN-IPs → `10.0.0.x` / `10.1.0.x` (API.md, ROADMAP, RELEASE-NOTES,
      TEST-REPORT, CUTOVER, app-Code-Kommentare, docker-compose, vendor).
      Dazu: öffentliche VPN-IP → `<öffentliche-VPN-IP>`, Tunnel-Domains →
      `*.example-tunnel.de`, Host-Login → `user/sudo`, Host-Pfade →
      `/home/<user>/`.
- [x] `rea-evidence/` + `memory/` + `tapo-c500-fw/` (16 MB Vendor-Firmware)
      + `shots/` (alle 21 Screenshots zeigen echte Kameranamen — kein
      sauberes) + Dev-Notizen (`BOX-BUG-NOTIZ`, `doku-recherche`,
      `HLS-NOTIZ`) + A0-Tooling (`deploy*.sh`, `ensure-supervisor.sh`,
      `camdlg_e2e.py`, `make_fuzo_video.py`, kitest-Bilder) —
      `git rm --cached` (Dateien bleiben lokal) + `.gitignore` + `.dockerignore`.
- [x] **Abnahme wie ein Fremder:** frisches HTTPS-Klon des Public-Repos
      (`c09c1d6`), grep auf Usernames/Serials/LAN-IPs/VPN-IP/Tunnel-Domains/
      `rtsp://user:pass`-Creds → **null Treffer**. Public-Tree: 67 Dateien,
      14 Top-Level-Einträge (sauberes Produktinventar).

### 🟡 Repo aufwerten (GitHub-Erwartung)

- [x] `README.md` — vorhanden (Features, Quickstart Docker + native,
      API-Verweis, Screenshot-Badge). LICENSE = MIT.
- [ ] Screenshots: `shots/` ist jetzt **nicht** public (echte Kameranamen).
      Wenn das Repo Screenshots zeigen soll: 2-3 neutrale UI-Shots neu
      schießen (Testbild-Kameras, ohne echte Kamera-Namen/IPs) nach
      `docs/screenshots/`.
- [x] **Commit-Historie — ✅ sauber gelöst (6.12., Mikes Wahl „a“):**
      Das alte Public-Repo (233 Dev-Commits, echte Werte in der Historie)
      wurde **gelöscht**. Neues Public-Repo `schorsch-hub/schorschisdvr`
      mit **genau 1 clean Initial-Commit** (`54a0159`, Autor
      `schorsch-hub <…+schorsch-hub@users.noreply.github.com>`), Baum
      identisch zum bereinigten Stand (tree-nachweisbar). Die 236
      Dev-Commits bleiben **privat** im Homelab-Repo auf Branch
      `dev-full-history` (Stand `0f038b1`). Repo-URL unverändert →
      keine Link-Updates. Deploy-Key `gartenpc-deploy` im neuen Repo
      neu registriert, Garten-PC auf `54a0159` umgezogen (Code-Tree
      funktional identisch → kein Rebuild), Container healthy.

### 🟢 Der Push

- [x] GitHub-Repo public existiert (`schorsch-hub/schorschisdvr`, id
      1485224908, 1 Commit), Push via Remote `github` (SSH,
      Host-Key `~/.ssh/id_ed25519_github`; **Remote heißt `github`,
      nicht `origin`**).
- [x] `API.md` als Doku-Verweis im README (ist schon da).
- [x] Optional: GitHub-Actions Smoke-Test — **läuft grün** (6.12.):
      Image baut, Container startet mit leerer Test-config, Health-Endpoint
      antwortet. Lief dabei über drei echte Runner-Funde:
      (1) BuildKit „additional privileges requested“ → Build über
      `docker buildx build --allow network.host` statt Compose-Build;
      (2) Image-Tag muss auf `schorschisdvr:local` zeigen (Compose-Sektion);
      (3) Prüfung im Container (Host-Netz — kein Runner-Port).
- [x] Optional: neutrale UI-Screenshots — **2 Stück** in
      `docs/screenshots/` (Live-View + KI-Panel), aufgenommen gegen die
      laufende Instanz mit laufender MediaMTX-Test-Fixture. Echte Kamera-
      Namen/IPs (5 registrierte Kameras rendern immer mit) wurden per
      JS-Treewalker neutralisiert. OCR-Abnahme: null echte Werte drin.

### Abgrenzung

- **Native Install ≠ Docker-Pfade:** `deploy.sh`/`ensure-supervisor.sh`
  bleiben A0-Container-Tooling und gehöreN nicht ins Public-Repo
  (oder: klar als "werkzeug-intern" kennzeichnen/raus).
- **KI-Modell-Dateien:** `/models`-Mount bleibt leer im Repo (Modelle
  werden runtergeladen/gebunden — Größe), README erklärt das.


## 🧪 Spike: WebRTC als dritte Stream-Art (29.11., Mikes GO)

**Frage:** Wäre WebRTC für die Live-View ein Vorteil? **Spike-Befund: Ja — und es funktioniert schon, aber mit einem echten Netz-Aufwand.**

### Bewiesen (aiortc-Client gegen die laufende MediaMTX, fuzo-Fixture)
Ein echter `RTCPeerConnection`-Client (recvonly-Video) hat den kompletten WHEP-Handshake gegen `http://<container>:8889/fuzo/whep` durchgespielt und **echtes Video dekodiert**:

| Kennzahl | Gemessen |
|---|---|
| Signaling (SDP-Offer→Answer) | **10,7 ms** |
| First Frame nach Answer | **0,19 s** |
| Dauer-Framerate | **15,3 fps** (Quell-FPS) |
| Codec / Auflösung | **H.264** / 960×540 |
| ICE-Endzustand | `closed` (nach sauberem Abbruch) |

Das ist ein **echter Media-Flow** (RTP empfangen + dekodiert), kein nur-Signaling-Test. → **Go/No-Go: GO.**

### Die zwei Integrations-Fakten, die den Aufwand bestimmen
1. **WebRTC braucht zwei Ports, nicht einen.** MediaMTX-Log: `[WebRTC] listener opened on :8889 (HTTP), :8189 (ICE/UDP)`. Signaling = TCP 8889, **Media = UDP 8189**. Ein reines 8889-Forward reicht *nicht* — der Browser braucht den UDP-ICE-Pfad.
2. **ICE-Candidaten sind mit der aktuellen `bridge`-Netzwerk-Modus nicht LAN-reichbar.** Die Antwort-SDP bietet nur `127.0.0.1:8189` und `172.17.0.3:8189` (Docker-Bridge-IP) an. Ein LAN-Browser auf `10.0.0.x` erreicht **keine** davon → ICE bricht ab, bevor ein Frame kommt. **Das ist der eigentliche Haken.**

### Optionen, um (2) zu lösen (für den echten Build, noch nicht gemacht)
- **A (sauber, empfohlen):** MediaMTX mit `network_mode: host` (oder eigene `webrtcAddress`/`ip`-Config auf die Host-LAN-IP), dann ICE-Candidate = `10.0.0.116:8189` → LAN-reichbar. Dann 8889/tcp + 8189/udp in der Compose mapen.
- **B:** TURN-Server (coturn) dazwischen — mehr Betrieb, dafür Netzwerk-Modus `bridge` bleibt.
- **C:** Host-Port-Forward `8189/udp→172.17.0.3:8189` (socat) + die Kandidaten-IP problematisch — bröckelt am leichtesten.

### Ehrliche Einordnung zur Latenz
Die gemessenen **0,19 s (First-Frame-nach-Answer)** sind die *inhärente WebRTC-Abgabelatenz* bei einer bereits laufenden Quelle in MediaMTX. Zum Vergleich gemessen: MJPEG lieferte das erste JPEG nach **2,16 s** (inkl. ffmpeg-Relay-Spawn) bei ~19 fps. Die echte **source-to-glass-Latenz** (Kamera→Screen) habe ich *nicht* mit eingebrannter Zeitstempel gemessen — das wäre der letzte, definitive Test (drawtext-Wallclock auf der Quelle, dann Bild im Player abfotzen und die Differenz lesen). Für die Go/No-Go-Entscheidung reicht der bewiesene Media-Flow aber: WebRTC ist der klar niedrigste-Latenz-Pfad und bringt **Audio im selben Stream** (MJPEG kann kein Audio → der heute aktive PCM-WebSocket-Workaround wäre damit überflüssig).

### Empfehlung
**Roadmap, nicht Sofort-Fix.** Der aktuelle MJPEG+HLS-Zustand ist stabil (Mikes Live-Tests grün). WebRTC als nächstes größeres Feature nach dem GitHub-Release, los über **Option A** (MediaMTX host-Netz oder LAN-IP-Bind) + **Zwei-Port-Mapping (8889/tcp, 8189/udp)**, dann E2E-Latenz mit Zeitstempel verifizieren und die View-Logik um eine `webrtc`-Stream-Art erweitern (Fallback auf MJPEG/HLS wenn ICE fehlschlägt). Profilvermutung GLY NAV (H.264 High @ 2304×1296) real testen, sobald eine echte Kamera via WebRTC läuft.

### ✅ Update (29.11., ~02:30): Option A UMGESETZT + bewiesen (Mikes GO „mach option a“)
- Compose: `network_mode: bridge` → **`host`** (Begründung im Kopfkommentar). `DVR_HOST_PORT`/`DVR_RTSPPORT` sind damit wirkungslos — Dienste lauschen direkt auf den Host-Ports: 8091/tcp, 8554/tcp, 1935/tcp, 8898/tcp (HLS), 8889/tcp (WHEP), 8189/udp (ICE), 8890/udp (SRT).
- Kollisions-Fix: **searxng** (anderes Projekt) hält Host-`8888` → MediaMTX-HLS auf `hlsAddress: :8898` (verifiziert 200; die App-HLS nutzt die eigenen cam_hls-Dateien, nicht diesen Port).
- WHEP via Host-LAN-IP (`http://10.0.0.116:8889/fuzo/whep`) → **201**, Antwort-SDP offeriert **`10.0.0.116:8189`** (LAN-reichbar!).
- E2E aiortc-Client via `10.0.0.116` → **media_ok, 15,3 fps H.264, ICE closed** (2× verifiziert, u. a. nach kurzem WLAN-Wackeln, bei dem alle 4 Kameras ~2 min offline waren — von selbst zurück, kein DVR-Fehler).
- **Nicht verifiziert (nächste Schritte):** source-to-glass-Latenz mit eingebrannter Zeitstempel-Quelle; echte Kamera (z. B. .61 H.264 High @ 2304×1296) via WebRTC; UI-Integration (View-Logik kennt noch keine `webrtc`-Stream-Art, kein Fallback-Verhalten). Erst nach diesen drei: Produktiv-Einsatz.
- Housekeeping: Rolling `.59` nach Recreate neu angeführt (frische Segmente), Versions-Badge gesetzt, README um Port-Tabelle + Host-Mode-Erläuterung ergänzt.

**Beweis-Artefakte:** `/tmp/whep_client.py` (aiortc-WHEP-Client), `/tmp/whep_offer.py` (roher SDP-Test). MediaMTX v1.12.3 im Container.


### 🌳 Einsatz-Szenario: Garten-LAN (29.11., Mike) — Remote-Zugriff via 4G
**Kontext:** Die WebRTC-Frage entstand aus einem realen Deployment: Garten-Kameras in einem **eigenen LAN** (Linux-Server), Anbindung via **Mobilfunk (4G/Uplink)**, Reverse-Proxy **Pangolin mit SSO-Auth**. Mike bestätigt: **Pangolin kann auch UDP** weiterleiten.

**Befunde aus der Homelab-Verifikation (am 29.11.):**
| Frage | Befund |
|---|---|
| WHEP via HTTP (TCP) | ✅ läuft, LAN-reichbar nach host-Mode-Option-A (ICE-Candidate = Host-IP) |
| WHEP **over WebSocket** (1× TCP-Port, kein UDP) | ❌ **405** auf `/fuzo/whep`-WS-Upgrade in v1.12.3 — also: **TCP-only reicht NICHT**, UDP muss mit (Pangolin kann's → okay) |
| **Öffentliche IP ≠ lokale IP** (4G-dynamisch!) | 🔑 **offener Punkt.** Keys im Binary: `webrtcAdditionalHosts` (zusätzliche Advertised-IP eintragen), `webrtcIPsFromInterfacesList` (Interfaces wählen), `webrtcICEServers` (STUN). Empirischer Test mit Probe-Instanz war noch offen (Port-Kollision bei Probe-2, abgebrochen) |
| SSO/CORS | `webrtcAllowOrigin` vorhanden (Origin-Whitelist für den Browser) |

**Aufbau-Plan Garten (wenn's angegangen wird):**
1. MediaMTX im Garten-Server: host-Mode (oder Container + LAN-IP-Bind), `webrtcAdditionalHosts` = DDNS/Pangolin-Adresse (oder dynamic-DNS-Push)
2. Pangolin: TCP-Pfad für `/fuzo/whep` (+8889) **und UDP** für ICE-Port (8189) durchleiten
3. TLS-Kette: Pangolin terminiert (SSO-Cookies leben dort) → MediaMTX `webrtcEncryption: no` hinterm Proxy **oder** End-to-End-TLS mit `webrtcServerCert/Key` — dann aber WHEPS, SSO-Cookies über Pangolin
4. Advertised-ICE-IP muss die **öffentliche** sein (sonst bricht der 4G-Client ICE ab) → exakt der `webrtcAdditionalHosts`-Test, der noch steht
5. UI: View-Logik um `webrtc`-Stream-Art + Fallback (siehe oben)
**Status (Update 1.12.): ✅ **Garten-Deployment LÄUFT + WebRTC VOLLSTÄNDIG E2E + UI-Integration deployed.** Mike hat SchorschisDVR per Docker auf dem Garten-PC installiert, erreichbar unter `https://dvr.example-tunnel.de/` (Pangolin + SSO). **Auto-Discovery fand die Garten-Cam `10.1.0.252` auf Anhieb, es streamt.** Schorsch war per SSH (`pc.example-tunnel.de:2222`, user/sudo) auf dem Garten-PC und hat die WebRTC-Basis nachgerüstet:
- **MediaMTX-Binary** (33 MB) vom Homelab transferiert + als DATEI-Bind-Mount angelegt (Garten-Setup hatte stattdessen ein leeres VERZEICHNIS → `nohup: Permission denied` im Loop)
- **`webrtcAdditionalHosts: [<öffentliche-VPN-IP>]`** (VPN-Egress) in die Mediamtx-Config + Host-Mount `mediamtx.yml:/app/mediamtx.yml`
- **Resultat:** MediaMTX läuft (8889/tcp + 8189/udp lauschen), **WHEP-POST → 201**, ICE-Candidates offerieren sowohl `10.1.0.253` (LAN) als auch **`<öffentliche-VPN-IP>` (VPN)** — der dynamische-IP-Haken ist damit überbrückt (Key funktioniert in v1.12.3!)
- **Gefundener Install-Bug (generell!):** `config.json` war auf dem Garten ein leeres VERZEICHNIS — Docker legt fehlende Bind-Mount-Source als VERZEICHNIS an → `save_config` brach (`IsADirectoryError`), Kameras hätten sich nie persistieren lassen. Behoben (Backup: `config.json.dir-backup-*`), Warnhinweis in `standalone/docker-compose.yml` ergänzt.

**E2E-Kette (1.12. bewiesen, alle mit echter Garten-Cam):**
1. ✅ Signaling: WHEP-POST → 201, ICE offeriert LAN- + VPN-IP
2. ✅ **Medien durch die VPN**: aiortc-Client (Homelab) → `<öffentliche-VPN-IP>:8889` WHEP + `:8189` ICE/UDP → Pangolin → 35–45 Frames, ICE `checking→completed`
3. ✅ **HEVC-Problem gelöst**: Cam ist H265 (Browser kann's nicht) → App-Relay transkodiert immer nach H264 (ffmpeg-Subprozess → MediaMTX-Pfad)
4. ✅ **App-Integration deployed** (Commit `88cf6e8`, Garten-Rebuild): `camera/webrtc.py` (RelayManager: dynamische Pfade per MediaMTX-API, idle-gated 45 s, Watchdog), App-Routen `/webrtc/start|stop|status|whep` (WHEP = Signalisierungs-Proxy für die HTTPS-Origin; Medien laufen direkt über die ICE-Candidates), UI-Button **WebRTC** mit HLS-Fallback
5. ✅ **Finale E2E über die App-Kette**: Relay via App-Route gestartet → WHEP per VPN-IP → 20 Frames in 12 s, ICE completed

**Noch offen (klein):** (1) **Echter Browser-Test hinter SSO** — die Kette ist per aiortc bewiesen, aber der Klick im Browser (RTCPeerConnection + SSO-Session) ist nicht selbst gemacht; Mikes Go = UI-Button drücken. (2) H264-Quellen werden aktuell auch transkodiert (v1-Entscheidung, generisch) — `-c:v copy`-Pass-Through wäre eine spätere CPU-Optimierung. (3) Audio ist im WebRTC-Pfad aus (Relay video-only) — MJPEG/HLS-Pfade behalten den Audio-WS.
