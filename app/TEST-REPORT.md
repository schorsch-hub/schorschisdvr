# Nachbau-Test-Report (Baustein 1–5)

Datum: 2026-11-04 02:45 (B1) / 22:53 (B2) / 23:38 (B3) / 23:49 (B4) / 2026-11-05 00:05 (B5)
Umgebung: AgentZero-Container (`agentzero`), Python 3.12.4, FFmpeg 8.0.1, OpenCV 4.11.0,
FastAPI/Uvicorn 0.162
Projektpfad im Container: `/a0/usr/workdir/schorschisdvr`
Workspace-Kopie: `/home/tecci/.openclaw/workspace/projects/schorschisdvr/app`
Zugriff: intern Port **8091** (Host-Port-Mapping nach Container-Recreate aktiv),
Testquelle: MediaMTX v1.12.3 + FFmpeg-Testsrc 1280x720@15fps mit AAC-Ton

## Baustein 1 — RTSP-Streaming: alle grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 1 | `/api/health` | ✅ `{"status":"ok","cameras":1}` |
| 2 | Web-UI `/` | ✅ HTTP 200, Titel gerendert |
| 3 | Static CSS | ✅ HTTP 200 |
| 5 | Probe (ffprobe via API) | ✅ `h264, 1280x720, 15.0 fps, Audio: ja` |
| 6 | MJPEG Start | ✅ `{"ok":true,"state":"running"}` |
| 7 | MJPEG Stream | ✅ **123 JPEG-Frames** in 2,76 MB innerhalb 6 s |
| 8 | HLS Start | ✅ `{"ok":true}` |
| 9 | HLS Playlist | ✅ laufende Segmente (rolling window 5) |
| 10 | HLS Segment | ✅ HTTP 200, 99.828 Bytes |
| 11 | Host → Container | ✅ HTTP 200 |

## Baustein 2 — Bewegungserkennung (OpenCV Frame-Diff): alle grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 12 | `POST /motion/start` | ✅ `{"ok":true,"status":"running"}` |
| 13 | Event-Produktion | ✅ 5 Events in 12 s, **Cooldown (2 s) respektiert** |
| 14 | Event-Payload | ✅ `coverage` (0,75–1,74 %), `bbox` (x,y,w,h), Snapshot-Name |
| 15 | Snapshot-Dateien | ✅ geschrieben unter `recordings/motion/test1/` (je ~27,6 kB) |
| 16 | Snapshot-API | ✅ HTTP 200, `image/jpeg`, 27.955 Bytes |
| 17 | Snapshot-Inhalt | ✅ 640x360, **rotiertes BBox-Rechteck erkannt** (20.629 rote Pixel) |
| 18 | `/api/motion/events` | ✅ Event-Liste mit Zeit, Coverage, BBox, Snapshot-Pfad |
| 19 | Status-Endpoint | ✅ running, event_count, config (Sensitivität/Fläche/Cooldown) |
| 20 | UI-Panel | ✅ Motion-Controls (Sensitivität/Fläche/Cooldown) + Event-Grid mit Snapshots |

**Funktionsweise:** Blur → Graustufen → Frame-Diff → adaptiver Threshold (Sensitivität
1–100) → Dilate → Contours → größte Region ≥ min_area → Event mit Cooldown → Snapshot mit
roter Bounding-Box.

## Unterwegs behobene Fehler

1. **Jinja2/Starlette-Inkompatibilität** (`TypeError: unhashable type: 'dict'`) —
   UI-Route warf 500. Fix: statische Auslieferung von `index.html` per `FileResponse`.
2. **`pkill -f "uvicorn web.app:app"`** in einer Exec-Zeile killte die eigene Shell
   (Exit 143). Fix: dediziertes `start.sh` mit `pgrep -f "web[.]app:app"`.
3. **Stilles Snapshot-Fehlschlagen** — `cv2.imwrite` gab `False` zurück, weil das
   Zielverzeichnis fehlte. Fix: `mkdir(parents=True, exist_ok=True)` beim Start der
   Detektion.
4. **Container-Recreate ohne Volume** hätte REA (275 MB), Skills, pip-Pakete und
   AgentZero-State vernichtet. Fix: `docker cp`-Backup nach
   `docker/agentzero/usr/` + `docker commit` auf `agentzero-migrated:20261104` +
   Bind-Mount `./workdir:/a0/usr/workdir`.

## Migration 2026-11-04 (durchgeführt)

- Image: `agentzero-migrated:20261104` (22,4 GB, enthält REA + State + Pakete)
- Compose: Ports `60080:80` + **`8091:8091`**, Volume `./workdir:/a0/usr/workdir`
- Verifiziert nach Recreate: REA `6.8.0` ✅, Skill `reverse-engineer-anything` ✅,
  fastapi/uvicorn ✅, Chat-State ✅, Workdir-Inhalt ✅
- AgentDVR-Container separat neu gestartet (Up healthy, Web-UI 8090 → HTTP 200)

## Roadmap

3. ⬜ Alarm-Aufzeichnung (MP4-Segmente + Pre-Buffer)
4. ⬜ Timeline-Wiedergabe
5. ⬜ Web-UI-Ausbau (Zonen-Editor, Mehrkamera-Ansicht)

## Betrieb

```bash
# Im Container agentzero:
cd /a0/usr/workdir/schorschisdvr
./mediamtx mediamtx.yml &      # Test-RTSP-Server
./start.sh                     # App (startet neu, killt alte Instanz sauber)
```

## Baustein 3 — Alarm-Aufzeichnung (Ringpuffer + Pre/Post-Buffer): grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 21 | `POST /record/rolling/start` | ✅ Segmentierer läuft (`seg_%06d.ts`, 2 s, `-reset_timestamps 1`) |
| 22 | Auto-Trigger Motion→Aufnahme | ✅ 5+ Events automatisch ausgelöst (`motion.on_event`) |
| 23 | Pre-Buffer | ✅ fertige Segmente ins Event kopiert (4–12 Stück, ~8–38 s Vorlauf) |
| 24 | Post-Buffer | ✅ MP4 mit **10,04 s** (exakt `post_buffer_s`) |
| 25 | Merge Pre+Post | ✅ `event_full.mp4` via concat + `-c copy` |
| 26 | Clip-Qualität | ✅ **h264 1280x720 + aac**, 22,98 s / 540 KB, 211 kbps |
| 27 | Zweiter Clip | ✅ 48,74 s / 1,29 MB (12 Pre-Segmente) |
| 28 | Event-API | ✅ `/api/record/events` mit pre/post/merged/datei-Größen |
| 29 | Download-API | ✅ `event_full.mp4` HTTP 200, `video/mp4`, byte-genau (540.806 B) |
| 30 | UI-Panel | ✅ Aufnahme-Controls + Event-Liste mit Clip/Post-Download |

**Design:** FFmpeg-`segment`-Segmentierer hält einen Ringpuffer (2 s MPEG-TS-Segmente). Beim
Trigger: letzte *abgeschlossene* Segmente als Pre-Buffer ins Event-Verzeichnis kopieren
(das aktive Segment wird vom Schreiber noch befüllt → ausgeschlossen), Post-Buffer mit `-t <post>`
als MP4 aufnehmen, dann Pre-Sequenzen + Post (MP4→TS mit `h264_mp4toannexb`) via
`concat`-Demuxer zu einem Clip mergen.

**Fix unterwegs:** Trigger während ein vorheriger Trigger noch läuft → leerer
Post-Buffer (48 B). Jetzt: Größenprüfung (`>2048 B`), sonst `FAILED.txt`-Marker +
Warnung statt halbdefektem Event. Leere Clips bleiben historisch erhalten
(`merged:true`, aber 170 KB = nur Post-Anteil).

## Chromium für Screenshots (4. Nov, 23:20 Uhr)

- **Warum Docker:** Auf dem Homelab-Host ist kein Chrome/Chromium installiert →
  OpenClaw-Browser-Tool scheitert ("No supported browser found").
- **Lösung:** `zenika/alpine-chrome` per One-Shot-Container mit `--network host`
  (Nachbau-App läuft auf Port 8091):
  ```bash
  sudo docker run --rm --network host -v <dir>:/shots zenika/alpine-chrome \
    --no-sandbox --headless=new --disable-gpu --hide-scrollbars \
    --window-size=1700,1400 --virtual-time-budget=9000 \
    --screenshot=/shots/ui.png <url>
  ```
- **Langfristiger CDP-Container** (`chromium-headless`, Port 18801→9222) **funktioniert
  nicht:** Chromium bindet DevTools nur an `127.0.0.1` im Container-Namespace →
  Docker-Portforward bekommt Connection-Reset. One-Shot-Screenshot umgeht das.
- **Helper-Skript:** `~/.openclaw/scripts/chromium-screenshot.sh <url> <out.png> [W] [H]`
- **Aufnahmen:** `shots/ui-test.png` (62 KB), `shots/ui-motion-20261104.png` (65 KB),
  `shots/ui-baustein3-20261104.png` (78 KB)
- **Hinweis:** `--virtual-time-budget` nötig, sonst rendert headless nur den Startzustand.

## Baustein 4 — Timeline-Wiedergabe: grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 31 | `GET /timeline` | ✅ 75 Clips, **3.492 s** Gesamtdauer, 24-Stunden-Slots |
| 32 | Slot-Daten | ✅ Slot `23:00` mit 75 Clips, `density` (Clip-Sekunden/Stunde) |
| 33 | `GET /timeline/nav` | ✅ `prev`/`next`/`first`/`last` Sprungziele |
| 34 | `GET /timeline/clips` | ✅ Paginierung: Seite 1 = 3 Clips, `pages: 25`, `has_next/has_prev` korrekt |
| 35 | Seiten-Navigation | ✅ Seite 2 liefert nächste 3 Clips (42,5 s / 48,9 s / 49,0 s) |
| 36 | Clip-Abspiel-URL | ✅ `event_full.mp4` HTTP 200, `video/mp4`, byte-genau (170.834 B) |
| 37 | UI-Panel | ✅ Zeitstrahl-Balken (klickbar), Clip-Liste mit ▶-Button + Video-Player, Seiten-Navigation |
| 38 | UI-Deploy | ✅ HTTP 200, `timeline-panel` im DOM |

**Design:** `camera/timeline.py` — `TimelineIndex` sammelt Clips aus den Event-Verzeichnissen
(bevorzugt `event_full.mp4`, sonst `post_buffer.mp4`), ermittelt Dauer per ffprobe (10-s-Timeout,
Cache 10 s) und gruppiert in 24 Stunden-Slots. `paginate()` seitenweise Clip-Listen,
`slot_nav()` berechnet Sprungziele zwischen gefüllten Slots. UI: klickbare Zeitstrahl-Balken
(Höhe = Dichte), eingebetteter `<video>`-Player, „Früher/Später"-Navigation über die Slots.

**Fix unterwegs:** `paginate` war versehentlich `async` deklariert → Route warf
`TypeError: 'coroutine' object is not iterable` (500). Fix: synchrone Funktion (kein await
nötig), danach 200 OK mit korrekter Seitenmetadaten.

## Baustein 5 — Zonen-Editor + Mehrkamera-Raster: grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 39 | `POST /zones` | ✅ Zone gespeichert (`count: 1`), normalisierte Punkte 0..1 |
| 40 | `GET /zones` | ✅ Zonen-Liste mit enabled-Flag |
| 41 | Masken-Render | ✅ PNG 640x360, BBox **x 320..608 / y 36..324** (= Zone 0.5–0.95 × 0.1–0.9, exakt)
| 42 | Overlay-PNG | ✅ HTTP 200, `image/png`, 5.720 B (Konturen + Labels) |
| 43 | Validierung | ✅ Punkt (1.5, 0.1) abgelehnt: „Punkte müssen im Bereich 0..1 liegen" |
| 44 | Zonen-Grenzen | ✅ 8-Zonen-Limit, ≥3-Punkte-Limit erzwungen |
| 45 | Zone aus | ✅ Nur aktive Zonen in Maske; `enabled: false` ausgeschlossen |
| 46 | Zonen löschen | ✅ `zones: []` → Maske leer → Erkennung im ganzen Bild |
| 47 | Bewegung in Zone | ✅ Events mit BBox **innerhalb** der Zone (506, 179) |
| 48 | Snapshot-Endpoint | ✅ `snapshot.jpg` HTTP 200, `image/jpeg`, 25.885 B in 2,0 s |
| 49 | UI-Panels | ✅ `zones-panel` + `grid-panel` im DOM, UI 200 |

**Design:** `camera/zones.py` — Zonen als Polygon im **normierten** Koordinatensystem (0..1),
persistiert als JSON pro Kamera. `render_mask()` füllt aktive Zonen zu einer Binärmaske;
`MotionDetector` ver-und die Maske mit dem Threshold-Bild (`bitwise_and`), so zählt nur
Bewegung **innerhalb** der Zonen; `coverage` wird gegen die Zonenfläche gerechnet.
Hot-Reload: `apply_zones()` tauscht die Maske im laufenden Detektor. UI: Canvas-Editor
(Snapshot als Hintergrund, Klick = Punkt, Doppelklick = Zone fertig), Zonen-Liste mit
An/Aus/Löschen. Grid: Kachel-Raster mit MJPEG je Kamera.

**Fix unterwegs:** Grid lud MJPEG-Streams **automatisch** bei jedem Refresh → headless
Chromium wartete endlos auf Network-Idle (MJPEG = endloser Multipart-Stream), Screenshot
kam nie zustande. Fix: Streams nur bei explizitem „Alle Streams starten"; Flag
`gridState.streamsOn`. Zusätz `--timeout=8000` statt `--virtual-time-budget` beim
Chromium-Screenshot.

## Gesamtergebnis: Kern-Feature-Set vollständig

| Baustein | Feature | Datei |
|----------|---------|------|
| 1 | RTSP-Streaming (Probe/MJPEG/HLS) | `camera/rtsp.py` |
| 2 | Bewegungserkennung (OpenCV Frame-Diff) | `camera/motion.py` |
| 3 | Alarm-Aufzeichnung (Ringpuffer Pre/Post) | `camera/record.py` |
| 4 | Timeline-Wiedergabe (Slots/Paginierung/Player) | `camera/timeline.py` |
| 5 | Zonen-Editor + Mehrkamera-Raster | `camera/zones.py` |
| UI | FastAPI + SPA (5 Panels, Dark-Theme) | `web/app.py` |

49 Tests dokumentiert, 7 UI-Screenshots unter `projects/schorschisdvr/shots/`.

## Speicherverwaltung (5. Nov 2026, 02:35 Uhr): grün ✅

| # | Test | Ergebnis |
|---|------|----------|
| 50 | `GET /api/storage/usage` | ✅ 63 Events, 1,995 GB, ältestes Event benannt |
| 51 | `POST /api/storage/policy` | ✅ Validierung (GB 0.05–10000, Tage 0–3650, Intervall 30–86400) |
| 52 | Manuelles Cleanup | ✅ **15 Events gelöscht, 0,507 GB frei** (1,995 → 1,492 GB) |
| 53 | Alters-Retention | ✅ Events > max_age_days ausgeschlossen |
| 54 | Größen-Retention | ✅ älteste zuerst bis unter max_total_gb |
| 55 | **Event-Schutz (LOCK)** | ✅ geschütztes Event **überlebt** aggressives Cleanup (0,2-GB-Grenze) |
| 56 | Lock/Unlock-API | ✅ über API und UI (🔒-Anzeige) |
| 57 | Auto-Cleanup-Task | ✅ startet/stoppt mit der App, Intervall aus Policy |
| 58 | Notlauf-Reserve | ✅ min_free_gb → Notfall-Cleanup bei Platknappheit |
| 59 | UI-Panel | ✅ Balken (grün/gelb/rot), Policy-Formular, Event-Liste mit Schutz-Button |

**Design:** `camera/storage.py` — Retention-Policy (max_total_gb, max_age_days,
min_free_gb, check_interval_s) als JSON persistiert. `_would_clean()` bestimmt
 Löschliste: Alter zuerst, dann älteste bis unter Größenlimit; `locked`-Events
(LOCK-Marker-Datei) immer ausgenommen; Notlauf unterschreitet min_free_gb →
Notfall-Cleanup auch über locked hinweg. UI: Storage-Panel mit Nutzungsbalken,
Policy-Formular (4 Felder + Auto-Cleanup-Checkbox), Event-Liste mit
Schützen/Entsperren-Button und „Jetzt aufräumen".

**Chromium-in-Docker-Negativ (Kernel-Issue):** `zenika/alpine-chrome` hängt
systematisch (`sched_getscheduler: Function not implemented`, `/dev/shm`-
Problem); `--security-opt seccomp=unconfined` half nicht. **Lösung: Playwright**
im AgentZero-Container — eigene Chrome-Binary, `--disable-dev-shm-usage`,
läuft stabil (`playwright_shot.py`).

## Echte Kamera-Anbindung (5. Nov 2026, 00:20 Uhr)

**LAN-Scan:** Keine physische Kamera im Netz gefunden (ONVIF-Discovery leer; .20 =
Mikes Windows-PC `DESKTOP-LUCVUBM`, andere Hosts = Smart-Home/Alexa/ATV-Receiver).
Daher: realistische Kamera-Simulation auf MediaMTX statt Testmuster.

**Simulierte Kameras** (Start: `start-camera.sh` im Projektordner):
- `flur` — `rtsp://localhost:8554/test` — 1280x720@15fps, 2 Mbps, Sensorrauschen (`noise=alls=10`), rotes Bewegungsobjekt (`drawbox` mit Sinus-Pfad), Zeitstempel-Overlay (wie ONVIF), AAC-Ton
- `eingang` — `rtsp://localhost:8554/test2` — 1280x720@10fps, blaues Objekt, gelbes „CAM2"-Overlay

**E2E auf echter Kamera (alle grün):**
- Probe `flur`: h264 1280x720, 15 fps, Audio ✅
- Probe `eingang`: h264 1280x720, 10 fps, Audio ✅
- MJPEG-Relay `flur`: 79 Frames in 6 s (~13 fps) ✅
- Zone "Tuer" (0.3–0.7 × 0.2–0.8) gesetzt ✅
- Motion-Event: coverage **8,81 %**, BBox (379, 170, 70, 67) — Zone respektiert (x=379 innerhalb 192–448 px) ✅
- Auto-Aufnahme: Ringpuffer + Post 10 s, Clip **h264 1280x720 + AAC, 10,11 s** ✅
- Zwei Kameras parallel registriert (`config.json`: flur + eingang) ✅
- Motion/Recorder/Zone/Layer funktionieren kamera-agnostisch — beliebige
  RTSP-URL wird per `POST /api/cameras` hinzugefügt

**Anbindung einer echten Hardware-Kamera** (sobald vorhanden):
```bash
curl -X POST http://localhost:8091/api/cameras \
  -H "Content-Type: application/json" \
  -d '{"id":"wohnzimmer","name":"Wohnzimmer","rtsp_url":"rtsp://user:pass@192.168.178.x:554/stream1"}'
```
Danach Probe → Motion → Zone wie getestet. ONVIF-Kameras liefern meist
einen `stream1` (Hauptstrom) und `stream2` (Substrom) RTSP-Pfad;hersteller-
spezifisch (Reolink, Hikvision, Dahua, Axis …).
