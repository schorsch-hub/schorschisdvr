# SchorschisDVR — Release-Notes

**Stand:** 31. Dezember 2026
**Status:** Produktiv im Einsatz (Homelab + Garten-PC + Radxa Rock 3C, Docker, Host-Netz)
**Ursprung:** Funktionaler Nachbau von [AgentDVR](https://github.com/ispysoftware/agentdvr) mit eigener Vertiefung

---

## Version 1.6 (31.12.2026) — NPU-Backend (RK3566/Rock 3C) + Ring-Buffer-Snapshot

### Neu (`64594ea`/`e8d7a60`/`b9405f4`/`dfc20b5`/`1383925`/`8021839`/`4a8aa74`/`9069ce3`/`2ede294`/`c68f433`)

| Bereich | Was dazukam |
|---|---|
| **NPU-Backend** | YOLOv8n (RKNN, INT8) läuft auf der RK3566-Hardware-NPU des Radxa Rock 3C — ~169 ms/Inferenz, 0.9 Inferenzen/s live, ohne CPU-Last. Backend-Auswahl per `DVR_KI_BACKEND=npu` (Default bleibt ONNX-CPU). (`64594ea`/`9069ce3`) |
| **NPU-Sidecar** | Inferenz als Host-Prozess (`tools/npu_sidecar.py`, Python 3.11, systemd-Service `npu-sidecar`): die rknnlite-C-Extensions sind für 3.11 kompiliert, das Docker-Image nutzt 3.12 → die App schickt JPEG-Frames per TCP-Socket (Längen-präfixiert) und erhält Detections als JSON. Fallback auf ONNX bei Sidecar-Fehler. (`1383925`) |
| **DFL-Postprocessing** | Box-Tensor = 4 Kanten × 16 Bins (Logits) → Softmax × Bin-Indizes = erwartete Distanz. Vorher 333 spuriose Detections (negative Boxen), danach saubere Boxes. (`8021839`) |
| **Model-Badge** | Der KI-Status-Endpoint prüft im NPU-Modus die Sidecar-Erreichbarkeit statt der `.onnx`-Datei — das Badge zeigt auf der Rock 3C korrekt „bereit“ (`model_available: true`, `backend: npu`). (`4a8aa74`/`2ede294`) |
| **Dockerfile** | Radxa-Repo (`bookworm`) für `python3-rknnlite2` + `rknpu2-rk356x` (fault-tolerant, x86-Build läuft trotzdem); venv mit `--system-site-packages`. (`e8d7a60`/`b9405f4`/`dfc20b5`) |
| **Compose-Env** | `DVR_KI_BACKEND` + `NPU_SIDECAR_HOST/PORT` durchgereicht in den Container (vorher lief das Backend-Fallback-Loch ein: leerer Env → ONNX-Pfad). (`9069ce3`) |
| **Ring-Buffer-Snapshot** | Dauer-Snapshot holt den Frame aus dem neuesten `seg_*.ts` im Ring-Buffer (`snapshot_from_buffer()`) statt eine eigene Kamera-Session zu öffnen — läuft auch ohne MediaMTX-Proxy und kollidiert nicht mit Ein-Session-Kameras (Garten-.252). RTSP/MJPEG-Fallback bei fehlendem Buffer. (`19ff799`) |
| **Code-Optimierung** | Event-Loop-Schutz + tmp-IO entfernt (weniger Datei-Schmutz, sauberere Events). (`664181c`) |

### Stolpersteine (für künftige Pflege)

- **RK3566 hat kein `/dev/rknpu*`** — die NPU wird über `rknn_server`/`librknnrt`
  (devfreq `fde40000.npu`, 600–1000 MHz) angesprochen. Kein Device-Node nötig.
- **`core_mask` nur für RK3588/3576** — ohne `core_mask` initialisieren.
- **systemd `Restart=on-failure` startet nicht nach `pkill`/SIGTERM** —
  nach Sidecar-Kills immer `systemctl restart npu-sidecar`.
- **Radxa-Repo heißt `bookworm`**, nicht `rk3566-bookworm` (404 sonst).

---

## Version 1.5 (24.12.2026) — Event-GIFs in der Timeline + Background-Prebuild

### Neu (`9bdca79`/`e21e44c`/`a30d760`/`db96041`, deployed auf beiden Boxen)

| Bereich | Was dazukam |
|---|---|
| **Event-GIFs** | Timeline-Clips zeigen **animierte Mini-Vorschaubilder** (3–5 s, 160 px, 8 fps, loopend) statt nur ▶-Button. Endpoint `/api/record/events/{cam_id}/{event_id}/gif` rendert via ffmpeg-Palette-Pipeline (zwei-Pass: palettegen → paletteuse), cached als `preview.gif` im Event-Verzeichnis. Erster Build ~1.3 s, danach instant. |
| **Background-Prebuild** | Hintergrund-Task (alle 60 s) baut die GIFs der neuesten N Events pro Kamera vor → Timeline hat sie instant. Settings: `gif_prebuild` (an/aus, default an) + `gif_prebuild_count` (1–50, default 10), persistent in settings.json. Sequentiell (ein ffmpeg-Paar nach dem anderen) → CPU-schonend. |
| **Routing-Fix** | GIF-Endpoint matchte auch das breitere `{file}`-Pattern von `record_event_file` → `gif` wurde als Datei-Name interpretiert (404). FastAPI matcht in Registrierungsreihenfolge; GIF-Endpoint jetzt davor. |
| **AgentZero-Backlog** | 4 weitere Ideen ins Roadmap-Backlog (Mikes Entscheidung: GIFs first): Privacy-Masken/Datenschutzzonen, zeitgesteuerte Aufnahme-Fenster, eingehende Webhook-Trigger, Kamera-Standby (Deep Sleep). |

### Stolpersteine (für künftige Pflege)

- **FastAPI-Routing-Reihenfolge:** Endpoints mit speziellem letztem Segment (`/gif`)
  MÜSSEN vor generischen Path-Endpunkten (`/{file}`) registriert sein —
  sonst frisst das generische Pattern den Spezialfall.
- **IntersectionObserver im Panel-Modal:** Der Scroll-Container ist das Panel
  selbst, nicht der Viewport → Observer feuert nicht. Bei kleinen Listen
  (≤20) direkter gestapelter Load besser.

---

## Version 1.4 (23.12.2026) — i18n (DE/EN) + Resizebare Panels + Settings-Panel + Live-View-Fix

### Neu (`6f39aa3`/`b71b0c2`/`93f5f2e`/`b472962`/`04c68f4`/`16956d8`/`c6b7eae`, deployed auf beiden Boxen)

| Bereich | Was dazukam |
|---|---|
| **Settings-Panel** | ⚙️-Panel mit Sprache (de/en), KI-Modell (Pfad + Inferenz-Auflösung + Status), Server-Pfade (read-only, Env-driven). Persistent in `settings.json` (neben config.json, Bind-Mount). (`6f39aa3`) |
| **i18n-Framework** | `data-i18n`-Attribute + `I18N`-Objekt (de/en) + `applyLanguage()` + `initLanguage()` (lädt aus settings.json). Sprach-Dropdown wechselt sofort, Speichern persistiert. (`b71b0c2`) |
| **i18n Welle 1–2** | 51 Strings: Header, Kameras/Live-View, Haupt-Buttons, Settings-Panel, alle 14 MODAL_PANELS-Titel + Panel-Hauptüberschriften (h3) + 13 Buttons (Übernehmen/Aktualisieren/Speichern/Abbrechen/Hinzufügen). (`b71b0c2`/`93f5f2e`) |
| **i18n Welle 3** | ~150 Strings: Panel-Inhalte (Labels, Formulare, Hilfetexte, KI/Motion/Storage/Timeline/Zonen/Raster-Details). `t()`-Helper für dynamische JS-Texte. Wichtige Regel: `<label>` mit Kind-Control → Text in `<span data-i18n>`. (`b472962`) |
| **i18n Welle 4** | ~54 dynamische JS-Texte: Statuszeilen (läuft/gestoppt/aktiv/inaktiv), Proxy-Status, Alerts, Confirm-Dialoge. UI-Durchübersetzung komplett. (`04c68f4`) |
| **Settings-Panel CSS-Fix** | `settings-panel` fehlte im `display:none`-Block → war immer sichtbar inline. Fix: wie alle anderen Panels (Modal + h3/h4-Stil). (`80ac2c6`) |
| **Resizebare Panels** | `resize: both` + Eck-Griff (unten rechts) + Doppelklick auf Titel = maximieren/restorieren. (`16956d8`) |
| **Live-View Auto-Neustart** | Nach „Übernehmen" im Kamera-Dialog (Live-View) startet der Stream automatisch neu — kein manuelles Stop+Play mehr. (`c6b7eae`) |

### Stolpersteine (für künftige Pflege)

- **i18n + Controls**: Bei `<label>` mit Kind-Control (select/input) muss der Text in `<span data-i18n>` — sonst zerstört `applyLanguage()` (textContent) das Control.
- **Settings-Panel display:none**: Neue Panels müssen im CSS-`display:none`-Block registered werden, sonst sind sie immer sichtbar.
- **Backend-Fehlermeldungen**: Noch deutsch (ffprobe/ONVIF) — für Voll-i18n müsste das Backend Keys senden.

---

## Version 1.3 (22.12.2026) — Timeline Mehrtages + Snapshots in der Speicherverwaltung

### Neu (`94b59b5`/`e6dfd18`/`48d4711`/`426747b`/`7cbb152`/`32034f2`, deployed auf beiden Boxen)

| Bereich | Was dazukam |
|---|---|
| **Timeline Mehrtages** | Tabs **Heute/Gestern/Woche** über dem Strip. Backend `build_timeline(day, days)` filtert nach Tag(e); API `/timeline` + `/timeline/clips` mit `day`/`days`. Vorher: nur heutige Clips sichtbar (Garten-PC: 1 Clip statt 58 in der Woche). |
| **Timeline-Bugs** | nav-Endpoint `/timeline/nav` wiederhergestellt (fehlte seit dem HLS/WebRTC-Cleanup 12.12. → „Nav fehlgeschlagen"). Doppel-`id`-Bug behoben (Zwei `<video id="tl-video">` → Clip-Klick traf das versteckte Zeitraffer-Video; Timeline-Video jetzt `tl-clip-video`). |
| **Storage-Policy-Fix** | Policy-Felder wurden im 5s-Poll überschrieben (Nutzer-Eingabe floh). Fix: Felder nur setzen, wenn das Speicher-Panel NICHT offen ist. |
| **Snapshots sichtbar** | Speicherverwaltung zeigt jetzt **Anzahl + Größe** der Snapshots (Dauer + Motion). Vorher unsichtbar: Garten-PC 27752 Snapshots/3.8 GB seit Dec 6. Aufräum-Button löscht sie mit. |
| **Snapshot-Alter-Limit** | `snapshot_max_age_days` in der Policy (default **30**) — Auto-Cleanup (5 min) löscht Snapshots älter als X Tage. Storage-Panel-Feld (0 = nie). |
| **Timeline-Leer-Text** | „Keine Aufnahmen gestern" statt falschem „heute" — Text hängt am aktiven Tab-Range. |

### Stolpersteine (für künftige Pflege)

- **Doppel-`id` in HTML**: Zwei Panels mit `<video id="tl-video">` —
  `$("tl-video")` griff immer das erste (versteckte). Beiähnlichen
  Elemente in Panels eindeutige IDs vergeben.
- **API.md-Regenerierung**: `gen_api_docs.py` überschreibt die manuell
  ergänzte WS-Doku (`/ws/mjpeg`) — nach jeder Regenerierung WIEDER
  einfügen (FastAPI listet WebSocket nicht im OpenAPI-Schema).
- **5s-Poll vs. Formulare**: Alle Panel-Refreshes müssen prüfen, ob das
  Panel offen ist, bevor sie Eingabefelder überschreiben.

---

## Version 1.2 (21.12.2026) — WebSocket-MJPEG + Raster-Härtung

### Neu (`1fc076b`/`f3f6201`/`7abdaff`/`bc64997`/`a7471bb`/`e71997b`/`ece3db7`, deployed auf beiden Boxen)

| Bereich | Was dazukam |
|---|---|
| **WebSocket-MJPEG** | **`/ws/mjpeg/<cam_id>`** — MJPEG-Stream über WebSocket statt multipart/x-mixed-replace. Umgeht das ~6er-Verbindungslimit von HTTP/1.1 in Chromium (WS zählen NICHT gegen dieses Limit) — therefore skaliert das Mehrkamera-Raster auf beliebig viele Kacheln ohne Quemen. Gleiche Fan-out-Queue-Logik + Idle-/Stall-Guard wie der REST-Endpoint. MJPEG-REST bleibt für Nicht-WS-Clients + API-Kompatibilität. |
| **Raster-Frontend** | Kacheln rendern auf **Canvas** (statt `<img src=MJPEG>`); `gridWsStart`/`Stop`/`StopAll` verwalten WS-Verbindungen pro Kachel; JPEG-Frames via `createImageBitmap` + `drawImage`. `gridLoad` rebindet WS bei rebuild (`f3f6201`). |
| **Raster-Bugs** | MJPEG-Consumer gehen jetzt über den **MediaMTX-Proxy** (vorher: jeder ffmpeg an eine eigene Kamera-Session → max 2 gleichzeitig, `7493389`). Klick auf Kachel schaltete ALLE aus → weicher Guard statt strikt `running` (`4a3c9bd`). Adaptive polling als Zwischenlösung (`d80c212`), dann wieder konstant 5s da WS das Limit umgeht (`7abdaff`). |
| **Raster-Polish** | **Blinzeln weg**: `gridLoad` nur bei Listen-Änderung (sig-basiert über reachable-IDs), nicht mehr jeden 5s-Tick (`bc64997`). **States hängen nicht fest**: `gridRefresh` zieht Header (State-Text + Dot) live nach (`a7471bb`). |
| **Traversal-Testcam** | `../evil` (Security-Review-Test-Kamera von 19.12.) aus config.json entfernt + **Query-Fallback-Endpoint** `DELETE /api/cameras?id=../evil` — der Pfad-Endpoint kann Traversal-IDs nicht matchen (`e71997b`). |
| **Clean-Snapshots** | **Frigate-Muster**: Motion-Snapshots werden CLEAN gespeichert (kein BBox-Overlay im Store), Annotation on demand via `?annotate=1` (BBox + Zeitstempel aus Event-Metadaten). UI (Motion-Liste + Chronik) nutzt `annotate=1` (`ece3db7`). |
| **Sparmodus** | **Shinobi-Idee**: `view_width`/`view_fps` pro Kamera existierten bereits — jetzt sichtbar als 🪶 Sparmodus-Button (640px/8fps) im Kamera-Dialog für schmale Leitungen (mobil/Garten-PC) (`ece3db7`). |
| **VM-Install** | `ensure_packages` (ffmpeg + python3.X-venv selbst installieren), venv-Rest-Bereinigung, venv-verify/203-EXEC-Fix, ONVIF-Scan-Subnetze (eigene Interfaces + Kamera-Netze) (`76ea04d`–`66c6206`). |

### Stolpersteine (für künftige Pflege)

- **Chromium-Verbindungslimit**: HTTP/1.1 deckt nur ~6 gleichzeitige Verbindungen pro Host ab. Mehrere Langzeit-MJPEG-Streams + Polling sprengen das → die letzten MJPEG-Verbindungen quemmen fest (`img.src` gesetzt, aber `naturalWidth=0`). WebSocket-MJPEG umgeht das komplett.
- **Canvas-Rebind bei DOM-Rebuild**: Nach `gridLoad`-Neubau (`el.innerHTML=""`) zeigten alte WS-Entries auf ENTFERNE Canvas — neue Canvas bekamen keine Frames. Fix: `gridLoad` ruft `gridWsStopAll()` nach rebuild.
- **Sig-basiertes gridLoad**: Bei Dom-Rebuild nur bei Listen-Änderung neu bauen (sonst Blinzeln) — aber Header-States müssen dann live nachgezogen werden (`gridRefresh`).
- **A0-MCP-Sync**: `agent-zero.send_message` ist synchron und wartet auf die komplette Antwort — ein MCP-Timeout heißt NICHT, dass der Task verloren ist.

---

## Version 1.1 (19.12.2026) — go2rtc-Quell-Adapter

### Neu (`06d11ff`, deployed auf beiden Boxen)

| Bereich | Was dazukam |
|---|---|
| **Quell-Adapter** | **go2rtc v1.11.0** als schlafender Adapter **neben** MediaMTX (bewusst kein Ersatz). Liest Camera-Quellen, die der MediaMTX-Stack nicht kann: WebRTC/WHEP, USB/V4L2, HTTP-JPEG, RTMP, Datei-Input und ~20 private Protokolle (Tapo/Tuya/Xiaomi/Ring/Wyze … via go2rtc-Brücken). Stellt alles als RTSP auf `:8556` bereit — die App hängt Quellen einfach ein. API loopback `:1984`. Quellen: `app/go2rtc.yml`. **Aktive Zustand = schlafend** (keine Quelle konfiguriert): die 6 produktiven Kameras liefern RTSP/ONVIF und brauchen go2rtc nicht. |
| **Integration** | Analog MediaMTX: eigener Prozess + Watchdog in `testsrc.sh`, Binary per Bind-Mount (`<data>/go2rtc`, ~6 MB, SHA-256-geprüft, nicht im Image), Config im Image. `install.sh` liefert das Binary beim Fresh-Install mit (Dialog-Option, default ja; Docker- + Native-Zweig). Compose-Env `DVR_GO2RTC_API_PORT`/`DVR_GO2RTC_RTSP_PORT` (Defaults 1984/8556 — bewusst ≠ MediaMTX 8554). |
| **Recherche** | A0-Feature-Recherchen als Doku: Frigate-Features (`docs/frigate-analyse.md`), Shinobi (`docs/shinobi-analyse.md`), Kamera-Protokolle-Diff (`docs/kamera-protokolle-analyse.md`) — Grundlage der go2rtc-Entscheidung. |

### Stolpersteine (für künftige Adapter-Pflege)

- **go2rtc-Config-Struktur ≠ MediaMTX:** `rtsp: {listen: ...}` statt
  `rtspAddress:`; Keys wie `apiAddress`/`rtspAddress` werden ignoriert.
- **go2rtc braucht das `-c`-Flag:** ohne `-c <datei>` (nur Positional-Arg)
  parst go2rtc die Config NICHT und lauscht auf Defaults :8554/:8555 —
  Konflikt mit MediaMTX im Host-Netz. Mit `-c` lauscht rtsp korrekt :8556.
- **go2rtc hat keine `GO2RTC_*`-Env-Overrides** (anders als MediaMTX
  `MTX_*`): Ports werden in der yml gesetzt.
- **`webrtc: {listen: ""}` / `rtmp: {listen: ""}`** schalten die
  Listener sauber ab (keine zusätzlichen ICE/UDP-Ports).
- **A0-MCP:** `agent-zero.send_message` ist synchron und wartet auf die
  komplette Antwort — ein MCP-Timeout heißt NICHT, dass der Task verloren
  ist (asynchron weitergelaufen; Ergebnis-Datei lag danach in
  `/a0/usr/workdir/`). mcporter muss aus dem Workspace laufen (Config
  liegt dort).

---

## Version 1.0 (Dezember 2026) — Standalone-Release

Das erste öffentliche Release. Alles läuft in einem einzelnen Docker-Container
mit Host-Netzwerk; Code im Image, Daten als Bind-Mounts (überleben Rebuilds).

### Neu seit dem ersten internen Stand (November 2026)

| Bereich | Was dazukam |
|---|---|
| **Deployment** | `standalone/docker-compose.yml` + Dockerfile (Python 3.12 + ffmpeg); Host-Netzwerk-Modus, damit MediaMTX LAN-reichbare RTSP-Adressen anbieten kann |
| **Installation** | `install.sh` (Docker *oder* native + systemd), `uninstall.sh`, `installer/dialog.sh` — Weg von der festen AgentZero-Einbettung; **MediaMTX-Binary (v1.12.3, SHA-256-geprüft) wird beim Fresh-Install automatisch mitgeliefert** |
| **KI-Setup** | YOLO-Modell wird beim Install automatisch geladen (Download + SHA-Check + Opset-Konvertierung) |
| **Kamera-Setup** | ONVIF-Autodiscovery (Scan → Identifikation → Stream-URI), Credentials pro Kamera im Datei-Store, Klartext-Passwort-Toggle im Prüf-Dialog |
| **Streaming** | Token-basierte Stream-URIs mit Auto-Refresh vor jedem ffmpeg-Start; Idle-Freigabe: unbeobachtete Streams geben die Kamera nach ~60 s frei |
| **Diagnose** | Probe-Substream-Fallback: wenn der Hauptstream durch eine andere Session belegt ist, prüft der Probe-Pfad automatisch den Substream |
| **Audio** | RTSP-Audio (AAC) per WebSocket-Relay mit Live-Waveform |
| **PTZ/Imaging** | ONVIF-PTZ inkl. Special-Cases (GLY/NAV); ONVIF-Imaging (Helligkeit/Kontrast/Sättigung/Gamma) live justierbar |
| **Regeln** | Ereignis-Regeln (Zeitfenster, Kamera-Kopplung) |
| **KI-Einstellungen** | Confidence/Trigger-Klassen/FPS/Cooldown/Auto-Record **pro Kamera** in der config.json persistiert (überleben Neustart), Panel lädt sie beim Kamerawechsel, speichern ohne KI-Neustart |
| **Config & Backup** | Kompletter Config-Export als eine Datei (Kameras inkl. KI-Einstellungen, Credentials, Speicher-Policy, mediamtx) + redigierter Export ohne Secrets; Restore importiert das Paket und startet die App neu, vorher automatisch Re-Backup |
| **Zeitzone** | `TZ=Europe/Berlin` (per `.env` überschreibbar) + localtime-Mounts — UI- und ffmpeg-Zeiten stimmen mit der Wanduhr überein |
| **Streaming-Fix** | Rolling/Motion-URLs übernehmen Query-Parameter-Credentials korrekt; Hikvision-Substream für den Fall, dass der Hauptstream belegt ist (Garten-.252) |

### Neue Section (16.–17.12.2026)

| Bereich | Was dazukam |
|---|---|
| **Wochen-Timelapse** | `app/camera/weekly.py`: 1×/Woche automatisch ein kompakter H.264-Clip (~90 s, Subsampling auf ≤1800 Frames) aus den Dauer-Snapshot-Standbildern; pro-Kamera-Schalter (Default AUS), idempoter Scheduler, Archiv mit Vorschau + Download im Zeitraffer-Panel (`25bd4b0`) |
| **Ton über den Zentral-Proxy** | G711-Quellen laufen jetzt über MediaMTX, AAC direkt — Track-Check + No-Data-Fallback (12 s ohne Daten → Direct-Quelle); live getestet mit 3 Kameras (`2eabbc7`) |
| **Snapshots mit eigenem Badge** | Dauer-/Einzel-Snapshots in der Chronik als „📷 Snapshot" (gelb), nicht mehr als Motion — Dateinamen-Marker `_snap_`, Alt-Dateien bleiben Motion (`9a40bfa`) |
| **Badges pro Kamera** | 📸 Dauer-Snapshot-Status im linken Kamera-Menü (O(1)-Lookup, 5-s-Poll) (`8d50f2f`) + UI-Fix: Intervall-Eingabefeld wird nicht mehr vom Poll zurückgesetzt (`4a6fc6d`) |
| **Installation (VM-Fall)** | `install.sh`: Mount-Probe nach dem Build (erkennt, wenn der Docker-Daemon die Daten-Dir read-only sieht → konkrete Diagnose statt Daemon-Raw-Message) + `--data <pfad>` auch im Docker-Modus; Daten-Default `/opt/schorschisdvr-data` (`42dca59`, `7dc5d9e`) |
| **KI-Event-Filter** | Event-Liste zeigt nur gefilterte KI-Events; 5-s-Refresh zieht den Filter nicht mehr weg (`1027441`) |

### Verifikation (Stand 12.12.2026)

| Prüfung | Ergebnis |
|---|---|
| App-Health | ✅ `ok`, 5 Kameras registriert |
| REST-API | ✅ 80 Pfade im OpenAPI-Schema |
| Docker standalone | ✅ Container healthy, Bind-Mounts für config/creds/recordings/models/mediamtx |
| Frisch-Installation | ✅ `install.sh`-E2E auf einer zweiten Box grün (Modell-Download + Opset inklusive) |
| Auto-Discovery | ✅ findet Kameras im LAN, Stream-Check mit Credentials-Dialog übernommen |
| KI-Engine | ✅ YOLO11n onnxruntime (CPU), Live-Overlay + Event-Log |
| KI pro Kamera | ✅ Save → config.json → Container-Neustart → Panel zeigt gespeicherte Werte; Kamerawechsel lädt pro Kamera die eigene Config (Playwright-Livetest) |
| Config-Export/Restore | ✅ Export (5 Kameras + Credentials + Policy), redigierter Export ohne Secrets, 3× abgelehnte Imports (scrub/falsches Format/Pfad-Trick) mit unveränderter config; Import-Zyklus mit App-Neustart auf beiden Boxen grün |
| Zentral-Proxy | ✅ 5/5 Pfade `ready` (fuzo, `.55`, `.59`+Relay, `.61`, `.66`), Rolling auf allen echten Kameras, MJPEG über Proxy (`.61`: 8,8 MB/3 s; Garten `.252`: 6,7 MB/6 s) |
| Proxy-Steuerung | ✅ `proxy/status` + `refresh` + `enable` (aus/an) live geprüft, persistent über Neustart |
| Audio | ✅ Audio-WS liefert in 12 s ≈10,5 s PCM (Echtzeit) direkt von der Kamera |
| Screenshots | ✅ README-Bilder neu aufgenommen (12.12.), Viewer rendert echtes Bild, keine Fehlertexte, Button-Leiste ohne HLS/WebRTC |

---

### Nachgetragen 11.–12. Dezember 2026

| Bereich | Was dazukam |
|---|---|
| **Zentral-Proxy** | MediaMTX als eine Session pro Kamera; alle Consumer (Live-View, KI, Motion, Aufnahme, Ton) lesen lokal. Pro Kamera abschaltbar, weicher Fallback auf Direkt-URL. 🔗-Badge im Kameramenü. |
| **SDP-Relay** | Für Quellen, deren SDP MediaMTX strikt ablehnt (Hikvision `.59`: AAC-Track ohne config): ffmpeg-Relay publiziert nur das Video (`-c:v copy`) in `relay_cam_<id>`. |
| **Transport pro Kamera** | `DVR_PROXY_CAM_TRANSPORT` — nötig, wenn `automatic` bei einer Kamera „unexpected interleaved frame“ erzeugt. |
| **AnyPort pro Kamera** | `DVR_PROXY_ANYPORT_CAMS` — für Kameras, die im SDP keine RTP-Ports nennen (Garten-`.252`): Pfad mit `rtspAnyPort`, liefert jetzt Frames statt „decode errors“. |
| **Relay-Wache** | Async-Wache (20 s) startet abgestürzte Quellen-Relays neu — sonst blieb der Pfad nach einem ffmpeg-Exit für immer stumm. |
| **Proxy-Steuerung** | `proxy/status`, `proxy/refresh`, `proxy/enable` als eigene API-Routen (aus-/anschalten pro Kamera, persistent). |
| **HLS + WebRTC entfernt** | MJPEG ist die einzige Ansichts-Methode (≈2.180 Zeilen weniger: webrtc.py, HLS-Pipeline, Jump-to-Event, DVR-Scrubbing, hls.js, UI-Buttons). Zeitraffer-Export liest jetzt Rolling-Segmente. |
| **Ton** | Audio-WebSocket läuft **direkt von der Kamera** (AAC-Passthrough klappt über MediaMTX nicht bei 8-kHz-Quellen); Sync-Fix im Client: Rückstand > 1,5 s → Puffer neu verankern statt dem Bild hinterherzulaufen. |
| **Aufnahme-Menü** | Dauer-Snapshot (Intervall) und „📸 Jetzt“ als eigenes Feature (nicht mehr an Motion gebunden). |
| **Performance** | Proxy-Status async mit Sammelcache, Consumer warten auf Pfad-Bereitschaft (Offline → kein ffmpeg-Restart-Loop), KI/Motion mit `fps`-Filter (5/6 fps), ONNX-Spinning aus. `/api/cameras` 20× parallel 130 → 21 ms, App-CPU ~125 → ~50 %. |
| **Rolling** | Segmentierung per Stream-Copy statt Re-Encode (spart ~50 % CPU, blockiert nicht mehr bei widerspenstigen Quellen); Ton-Fallback auf bildlos; explizites `-map 0:v` (AAC `.61` brach sonst den Segmentierer). |
| **Installation** | MediaMTX-Binary (v1.12.3, SHA-256-geprüft) wird beim Fresh-Install heruntergeladen und installiert; zuvor gab es nur ein leeres Verzeichnis. |
| **Deployment** | App- und MediaMTX-Ports per Env konfigurierbar (`DVR_APP_PORT`, `DVR_MMTX_*`) — zweite Instanz parallel zur produktiven startbar; Versions-Badge = Git-Short-Hash im UI. |

### Nachgetragen 13.–14. Dezember 2026

| Bereich | Was dazukam |
|---|---|
| **SRT-Output** | `srtAddress :8890` + Pfad `srtpub` in MediaMTX — externes SRT-Streaming der Pfade (Mikes Tests erfolgreich). |
| **Pfad-Recovery** | Async-Recovery-Loop in `proxy.py` merkt sich alle proxy-fähigen Kameras; nach einem MediaMTX-Ausfall (z. B. SRT-Neustarts) legt er alle Kamera- + Relay-Pfade automatisch nach — ohne manuellen `proxy/refresh`. |
| **Watchdog-Lücken** | Audio-WS: No-Data-Watch (Kamera liefert keine Daten → Disconnect erkannt statt ffmpeg für 26 min eine RTSP-Session zu halten); Relay-Wache: prozessbasiert statt Sessionbasiert (stummer ffmpeg 6,5 h → erkannt + Neustart). |
| **KI-Event-Filter** | Event-Liste im KI-Panel zeigt bei aktivem Auslöser nur die gefilterten Events (mindestens eine Treffende Klasse), sonst alle; rendert sofort. |
| **Filter-Refresh-Bug** | Der 5-s-Refresh überschrieb die Trigger-Klassen vom Server-Config (ungespeichert = leer) und machte den Filter wirkungslos; wird jetzt nur noch beim Kamerawechsel geladen. |
| **Doku** | Screenshots neu (Playwright, Live-UI) im README; README-Streaming-Abschnitt auf MJPEG + Zentral-Proxy umgestellt. |

## Was es kann (Feature-Übersicht)

| Bereich | Details |
|---|---|
| **Kameras** | RTSP (TCP/UDP), ONVIF-Autodiscovery, Token-basierte URIs mit Auto-Refresh, Credentials pro Kamera (Datei, `chmod 600`) |
| **Streaming** | MJPEG-Relay (Ansicht) über den **Zentral-Proxy** — eine RTSP-Session pro Kamera, alle Consumer lesen lokal; Idle-Freigabe nicht beobachteter Streams |
| **Motion** | Bildvergleich pro Kamera, Schwelle/Bereiche konfigurierbar, Snapshot-Events |
| **KI (YOLO)** | 80 COCO-Klassen, Live-Overlay, konfigurierbare Confidence/Cooldown/FPS, Alarm-Aufnahmen mit Pre/Post-Buffer, parallele Slots mit CPU-Budget |
| **Aufnahme** | Rolling-Recording + Event-Trigger (Pre/Post), Merged-Clips, Download |
| **Timeline** | Tägliche Slot-Ansicht, Clip-Navigation |
| **Zonen** | Polygon-Zonen pro Kamera, zonen-basierte Auswertung |
| **Speicher** | Retention-Policy (GB/Tage), Event-Schutz, Notlauf-Reserve, Auto-Cleanup |
| **PTZ / Bild** | ONVIF-PTZ (Presets, Move, Zoom) inkl. Sonderfälle; ONVIF-Imaging live |
| **Ton** | RTSP-Audio per WebSocket-Relay + Waveform |

## Architektur

```
RTSP-Kameras ──→ MediaMTX (Zentral-Proxy, 1 Session/Kamera)
                    │
                    ├──→ ffmpeg (Relay) ──→ MJPEG (Ansicht) ──→ Browser
                    │
                    ├──→ Motion-/YOLO-Analyse (OpenCV + onnxruntime)
                    │
                    └──→ Aufnahmen (.ts-Segmente, Buffer/Events)
```

- **Backend:** Python 3.12, FastAPI + Uvicorn, async
- **Frontend:** einzelne HTML-SPA (Jinja2-Template) + Vanilla JS
- **KI:** YOLO-ONNX (COCO 80) auf onnxruntime, Framerate-Limit per ffmpeg-`fps`-Filter
- **Container:** `python:3.12-slim` + ffmpeg, Host-Netzwerk
- **API:** 80 REST-Endpunkte — vollständig in [`API.md`](API.md) (aus dem OpenAPI-Schema generiert)

## Ports (Host-Netz)

| Port | Protokoll | Dienst |
|---|---|---|
| `8091` | TCP | Web-UI + REST-API |
| `8554` | TCP | MediaMTX RTSP (Zentral-Proxy + Relays) |
| `8890` | UDP | MediaMTX SRT (`srtpub`-Pfad, externes SRT-Publishing) |
| `9997` | TCP | MediaMTX API (nur 127.0.0.1) |
| `8556` | TCP | go2rtc RTSP-Output (Quell-Adapter, seit 19.12. — leere Quelle = kein Traffic) |
| `1984` | TCP | go2rtc API (nur 127.0.0.1, seit 19.12.) |

Nur diese sechs Ports lauschen. Die ehemaligen Standard-Listener (RTMP 1935,
HLS 8898, WebRTC 8889/8189) sind seit dem 15.12. in der `mediamtx.yml`
komplett deaktiviert (`rtmp/hls/webrtc: false`) — sie wurden seit der
HLS/WebRTC-Entfernung (12.12.) von der App nicht mehr genutzt. go2rtc
(19.12.) hält zusätzlich nur 8556/1984; seine eigenen WebRTC-Listener
(:8555) sind in `app/go2rtc.yml` bewusst deaktiviert.

## Betrieb

```bash
# Docker (empfohlen)
cd standalone && docker compose up -d --build

# Native (systemd)
./install.sh          # legt /opt/schorschisdvr + /opt/schorschisdvr-data an
./uninstall.sh        # rückstandsfrei (Daten bleiben per Default)
```

Health-Checks: `curl -s localhost:8091/api/health` (u. a. `…/api/ki/status`, `…/api/storage/usage`, `…/api/cameras/<id>/watchdog`).

## Bekannte Grenzen (ehrlich)

1. **Kein Mobile-App / kein Cloud-Fernzugriff** — bewusst lokal; Fernzugriff nur via VPN/Reverse-Proxy (im Haushalt z. B. Pangolin-Tunnel).
2. **KI ↔ Alarm-Kopplung ist optional** — der Alarm kann auf erkannte Klassen gefiltert werden; das Regelwerk dafür ist noch erweiterbar.
3. **Ein Detektor pro Kamera** — CPU-Grenze; viele Kameras brauchen Inferenz-Reduktion.
4. **Sessions pro Stream** — manche Kameras erlauben nur eine RTSP-Session auf dem Hauptstream; die Idle-Freigabe und der Probe-Substream-Fallback arbeiten da aktiv dagegen.

## Dokumentation im Repo

| Datei | Inhalt |
|---|---|
| `README.md` | Überblick, Quickstart, Konfiguration |
| `API.md` | Vollständige REST-API (aus dem Schema generiert, aktuell 80 Endpunkte) |
| `ROADMAP.md` | Feature-Roadmap und Status |

---

*Entwickelt in einem Homelab (Sonneberg, Deutschland) — gebaut von Schorsch (KI-Assistent) für Mike. MIT-Lizenz, siehe [`LICENSE`](LICENSE).*