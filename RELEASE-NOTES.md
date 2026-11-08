# SchorschisDVR 1.0 – Release-Notes

**Stand:** 7. November 2026, 03:40 Uhr
**Status:** Produktiv im Einsatz (Homelab, Docker)
**Abspaltung von:** AgentDVR (ispysoftware/agentdvr 8.2.3.0) als funktionaler Nachbau mit eigener Vertiefung

---

## 1. Was ist SchorschisDVR?

Ein vollständig lokales Video-Überwachungssystem (NVR/DVR), gebaut als Nachbau der
Kernfunktionen von AgentDVR und darüber hinaus vertieft. Läuft als Python/FastAPI-App
im `agentzero`-Docker-Container, steuert FFmpeg-Prozesse für Streams und spricht
ONVIF für Kamera-Steuerung.

**Design-Leitlinien:** Alles lokal, alles Open Source, kein Cloud-Abo, keine
externe Abhängigkeit zur Laufzeit. Jedes Feature wurde gegen echte Hardware
(=.59) oder realistische Streams verifizieren – nie nur "läuft irgendwie".

### Tech-Stack
| Schicht | Technologie |
|--------|-------------|
| Backend | Python 3.12, FastAPI, Uvicorn (async) |
| Video | FFmpeg-Subprozesse (MJPEG-Relay, HLS Multi-Variant, Segment-Ringpuffer) |
| KI | YOLO11n via onnxruntime 1.19 (CPU), OpenCV 4.11 für Bildverarbeitung |
| PTZ | ONVIF (WS-Security PasswordDigest) direkt gegen die Kamera |
| Frontend | Vanilla JS SPA, hls.js 1.7.4 (lokal), keine Build-Chain |
| Speicher | SQLite-Metadaten, Datei-basierte Events, JSON-Policies |

---

## 2. Feature-Matrix (13 Features)

### Kern-Pipeline
| # | Feature | Modul | Status |
|---|---------|-------|--------|
| 1 | **RTSP-Streaming** – Probe (ffprobe), MJPEG-Relay, HLS-Auslieferung | `camera/rtsp.py` | ✅ live |
| 2 | **Bewegungserkennung** – OpenCV Frame-Diff, sensitivität/Fläche/Cooldown, Zonen-fähig | `camera/motion.py` | ✅ live |
| 3 | **Alarm-Aufzeichnung** – FFmpeg-Segment-Ringpuffer, Pre-Buffer + Post-Buffer, Auto-Merge zum Clip | `camera/record.py` | ✅ live |
| 4 | **Timeline-Wiedergabe** – 24h-Slots, Dichte-Balken, Paginierung, Player | `camera/timeline.py` | ✅ live |
| 5 | **Zonen-Editor** – Polygon-Zeichnung auf Kamerabild, Live-Masken-Rendering, Hot-Reload | `camera/zones.py` | ✅ live |

### Video-Fähigkeiten
| # | Feature | Modul | Status |
|---|---------|-------|--------|
| 6 | **Multi-Variant-HLS** – 480p + 720p via split-Filter, Auto-Qualität durch hls.js | `camera/rtsp.py` | ✅ live |
| 7 | **DVR-Fenster** – 60 s Roll-Fenster, seekable, `delete_segments` hält Platte sauber | `camera/rtsp.py` | ✅ live |
| 8 | **hls.js-Integration** – lokal eingebunden, Low-Latency, Fehler-Recovery (Network/Media) | `web/static/hls.min.js` | ✅ live |
| 9 | **MJPEG-Watchdog** – Auto-Restart bei Stream-Abbruch, Backoff 1s→30s, Stability-Reset | `camera/rtsp.py` | ✅ live (6 Restarts im Feld) |

### Intelligenz & Steuerung
| # | Feature | Modul | Status |
|---|---------|-------|--------|
| 10 | **KI-Objekterkennung** – YOLO11n, 80 COCO-Klassen, Live-Bounding-Box-Overlay, Event-Log | `camera/yolo_detect.py` | ✅ live (person 68 % @ ~200 ms) |
| 11 | **PTZ-Steuerung** – ONVIF Move/Stop/Home/Presets, Steuerkreuz-UI, Preset-Speicherung | `camera/ptz.py` | ✅ live (echte .59) |
| 12 | **Multi-Kamera-Raster** – Kachel-Ansicht, Alle-starten/Alle-stoppen | `web/templates` | ✅ live |
| 13 | **Speicherverwaltung** – einstellbare Retention (GB/Tage), Event-Schutz (🔒), Notlauf-Reserve, Auto-Cleanup | `camera/storage.py` | ✅ live (101 Events / 1,84 GB / Limit 5 GB) |
| 14 | **DVR-Scrubbing-UI** – Live-HLS im Timeline-Player, seekable im 60s-Fenster, Umschalten Clip↔DVR per Button | `web/templates` + `camera/rtsp.py` | ✅ live |

### Meta-Infrastruktur
- **ONVIF-Scanner** – findet Kameras im LAN (Multicast + Port-Scan + Identifikation)
- **~40 REST-Endpoints** – dokumentiert in der App (`/docs` via FastAPI)
- **Modal-UI** – 8 Panels als verschiebbare Fenster, Cache-Buster + No-Cache-Header
- **Screenshot-Pipeline** – Playwright im Container (`ui-screenshot.sh`)

---

## 3. Architektur

```
Browser (UI)
   │  fetch() → REST
   ▼
FastAPI-App  ───────────────────────────────────────────┐
   │                                                    │
   ├── CameraManager ──┬─ FFmpeg-MJPEG (Watchdog)       │ Verwaltet
   │                   ├─ FFmpeg-HLS (Multi-Variant)     │ Prozesse
   │                   └─ FFmpeg-HLS (Segment/DVR)       │ asynchron
   │                                                    │
   ├── MotionManager ── FFmpeg → MJPEG-Frames → OpenCV  │
   ├── YoloManager ──── FFmpeg → MJPEG-Frames → onnxruntime (Executor)
   ├── RecordingManager FFmpeg-Segmenter + Post-Recorder│
   ├── PtzController ─── ONVIF SOAP/WS-Security ────────┼──→ Kamera (.59)
   ├── ZoneStore ─────── JSON + Masken-Rendering        │
   ├── StorageManager ── Retention + Auto-Cleanup-Task  │
   └── TimelineIndex ─── ffprobe-Dauer + Slot-Cache     │
                                                        │
   MediaMTX (Test-RTSP-Server) ← FFmpeg-Publisher ──────┘
```

### Wichtige Architektur-Entscheidungen
1. **FFmpeg als Subprozess, nicht Python-Decoding** – ein `ffmpeg -f mpjpeg -`
   pro Kamera skaliert besser als tiefer Python-Code; der Watchdog kann den
   Prozess sauber neu starten.
2. **Inferenz im Executor** – `loop.run_in_executor(None, detect, frame)` hält
   den Event-Loop frei; mehrere Kameras blockieren sich nicht.
3. **Erkennungs-Cache statt Poll-Inferenz** – das KI-Overlay pollt
   `/api/ki/last` (Cache aus dem laufenden Loop) statt pro Sekunde ein eigenes
   FFmpeg zu spawnen. (Das war der Fix für 0-Pixel-Overlays.)
4. **Normierte Zonen-Koordinaten** – Polygone in 0..1, gelten für jede
   Stream-Auflösung; Skalierung ins Detektor-Frame passiert im Backend.
5. **Modal-UI ohne Framework** – Vanille-JS, keine Build-Chain; Cache-Buster
   (`?v=`) + No-Cache-Header verhindern stale Browser-Stände.

---

## 4. Live-Verifikation (durchgeführt am 7. Nov 2026)

| Prüfung | Ergebnis |
|---------|----------|
| App-Health | ✅ `ok`, 3 Kameras registriert |
| Echte Kamera .59 | ✅ PTZ: `PTZNODE_000`, 100 Presets, Home unterstützt; Move/Stop/Home live ok |
| KI-Engine | ✅ Modell verfügbar, 80 Klassen; person 0.68 @ ~200 ms Inferenz |
| Speicher | ✅ 101 Events, 1,84 GB / Limit 5 GB, 253 GB frei, Retention aktiv |
| Watchdog im Feld | ✅ `kitest169`: 6 automatische Neustarts protokolliert |
| HLS/DVR | ✅ Fenster 60 s konfiguriert, Segmente rollen (62 auf Platte) |
| Alle 8 Panels | ✅ verschiebbar (Breite, Cursor, Drag getestet – 0 JS-Fehler) |

---

## 5. Bekannte Grenzen (ehrlich)

1. **Kein Mobile-App / kein Cloud-Fernzugriff** – bewusste Abspaltung; läuft nur
   im LAN. (Fernzugriff wäre über VPN/Reverse-Proxy möglich.)
2. **KI erkennt keine Bewegung als Alarm-Trigger** – KI-Log und Alarm-Aufnahme
   laufen getrennt. Kopplung ist Roadmap-2.0 („nur bei Person aufnehmen").
3. **HLS-Varianten fest** – 480p/720p werden automatisch gewählt, manuelles
   Erzwingen einer Stufe ist noch nicht in der UI.
4. ~~**DVR-Scrubbing nur serverseitig** – ein UI-Scrubber in der Timeline fehlte.~~ ✅ **erledigt** (7. Nov 2026, 23:19 Uhr): DVR-Modus-Button lädt den Live-HLS-Stream in den Timeline-Player — `readyState 4`, `videoWidth 854`, seekable im 60-s-Fenster, Sprung zu 0 s → `currentTime 1,5 s`; zurück zu Clip-Modus räumt die hls.js-Instanz auf. **Root-Cause-Fix (Race Condition):** `start_hls()` wartet jetzt bis zu 20 s, bis FFmpeg die Master-Playlist geschrieben hat – vorher lieferte der sofortige Browser-Request einen 404 `manifestLoadError`. Nebenbefund: `canPlayType('application/vnd.apple.mpegurl')` gibt in Chromium `'maybe'` (truthy) zurück und nahm fälschlich den nativen Pfad; beide HLS-Pfade prüfen jetzt `Hls.isSupported()` zuerst.
5. **Ein Detektor pro Kamera** – CPU begrenzt; bei vielen Kameras GK-Inferenz
   oder Frame-Reduktion nötig.
6. **Nur eine angebundene Hardware-Kamera** – die .59; .61 ist P2P-app-gebunden
   und ruht (siehe BOX-BUG-NOTIZ-Analyse).

---

## 6. Roadmap 2.0 (priorisiert)

| Prio | Feature | Nutzen |
|------|---------|--------|
| 1 | **KI→Alarm-Kopplung** – Aufnahme nur bei erkannter Klasse (z. B. Person) | killt Fehlalarme durch Licht/Schatten |
| 2 | ~~**DVR-Scrubbing in der Timeline**~~ ✅ **erledigt** (7. Nov 2026) | Aufnahmen gezielt abspielen statt nur Clips |
| 3 | **Multi-Kamera-KI** | ganzes Grundstück überwachen |
| 4 | **Benachrichtigungen** (E-Mail/Webhook/Push) bei Alarm | AgentDVR-Feature, noch offen |
| 5 | **Gesichtserkennung** (zweites ONNX-Modell) | bekannte vs. unbekannte Personen |
| 6 | **Benutzer/Rechte** | Mehrpersonen-Haushalt |
| 7 | **Manuelle Varianten-Auswahl** im Player | Bandbreiten-Kontrolle |

---

## 7. Betrieb

### Start / Stopp
```bash
# Im Container agentzero:
bash /a0/usr/workdir/schorschisdvr/start.sh      # App starten (killt alte Instanz zuverlässig)
```

### Ports & Adressen
| Dienst | Adresse |
|--------|---------|
| UI + API | `http://<Homelab>:8091/` |
| Test-RTSP (MediaMTX) | `rtsp://localhost:8554/<pfad>` |
| Kamera .59 | `rtsp://admin:@192.168.178.59:554/live/ch0` |

### Pfade (im Container)
| Was | Pfad |
|-----|------|
| Code | `/a0/usr/workdir/schorchisdvr/` |
| Aufnahmen/Events | `/a0/usr/workdir/schorchisdvr/recordings/` |
| HLS-Segmente | `recordings/hls/<cam_id>/` |
| KI-Modell | `models/yolo11n_opset21.onnx` |

### Health-Checks
```bash
curl -s localhost:8091/api/health
curl -s localhost:8091/api/ki/status
curl -s localhost:8091/api/storage/usage
curl -s localhost:8091/api/cameras/<id>/watchdog
```

### UI-Screenshot
```bash
~/.openclaw/scripts/ui-screenshot.sh http://localhost:8091/ ui.png 1400 1000
```

---

## 8. Doku-Verzeichnis

| Datei | Inhalt |
|-------|--------|
| `HLS-NOTIZ.md` | Multi-Variant + DVR-Fenster, Startup-Bug-Fix |
| `BOX-BUG-NOTIZ.md` | Box-Position-Analyse (Endergebnis: kein Bug) |
| `TEST-REPORT.md` | Alle 59 Einzeltests mit Ergebnissen |
| `doku-recherche.md` | Recherche über das Original AgentDVR |
| `shots/` | UI-Screenshots der Features |

---

*SchorschisDVR 1.0 – lokal, offen, vertieft. Gebaut in einer Nachtschicht.* 🎛️📹
