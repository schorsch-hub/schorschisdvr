# AgentDVR — Recherche-Ergebnisse (Schritt 1 & 2)

Datum: 2026-11-04
Version: ispysoftware/agentdvr:8.2.3.0 (Build 8230)
Installation: /opt/agentdvr (Container "AgentDVR", healthy, Port 8090)
Quellen: offizielle Doku (ispyconnect.com), Container-Inventar (docker exec), Web-UI-Probe

---

## SCHRITT 1: Funktionsumfang (offizielle Doku)

### 1. Kamera-Unterstützung
- Fast alle IP-, ONVIF-, RTSP- und USB-Kameras
- Lokale USB-Kameras und Mikrofone
- Dateien und Desktop-Aufzeichnung
- FFmpeg-Einstellungen und -Filter verfügbar
- Fernzugriff über iSpyConnect.com ohne Portweiterleitung, auch Mobilfunk
- P2P-Protokoll: unbekannt (nicht in Doku genannt)

### 2. Bewegungserkennung & Objekterkennung
- Einfache Detektoren mit konfigurierbaren Bereichen
- ONVIF-Bewegungsereignisse
- Tripwires, Geschwindigkeits- und Objektverfolgung
- Heatmaps, Zählmelder
- Schallerkennung (Listen-Plugin)
- KI: lokale integrierte Modelle für Objekterkennung, Gesichtserkennung, LPR/ANPR
- Drittanbieter-KI: DeepStack AI, CodeProject.AI, PlateRecognizer.com
- Verstärkungs-Lern-Feedback zur Reduzierung von Fehlalarmen
- Detektoren: Simple Detector, HAAR Object Detector, Corner Checking, Person Detector, Reolink, Hikvision, Speed Detection, Object Tracking, Trip Wires
- Empfindlichkeit, Objekte und Auslösekriterien einstellbar

### 3. Aufnahme & Speicher
- Formate: MP4, MP3, VP8, MKV (CPU- oder GPU-codiert); Rohstream mit ~null CPU-Last
- Aufnahmearten: Erkennung/Alarm/auf Anfrage, Zeitplan, API/externe Events, Timelapse, adaptiver Modus
- Dual-Streaming (niedrige Auflösung live, hohe Auflösung Aufnahme)
- Pre- und Post-Event-Buffer
- Speicherverwaltung: max. Größe, Altersgrenzen, Archivierung, Platzwarnungen, Auto-Archivierung + Archivlöschung
- Archivierte Aufnahmen in der UI

### 4. Wiedergabe & Export
- Timeline-, Foto-, Grundriss- und Aufzeichnungs-Viewer
- Steuerung: schnell, langsam, Such, Einzelbild
- Spiegeln, Drehen, Zeitstempel-Overlay anpassbar
- Aufnahmen schneiden, archivieren, löschen, hochladen
- Timelapse; Dateisperre
- Erweiterte Suche/Sortierung mit KI + manuellen Tags
- Exportformate/Wasserzeichen: unbekannt

### 5. Benachrichtigungen & Aktionen
- Push, E-Mail, SMS
- Aktionen: Nachricht durch Kamera sprechen, Geräusch abspielen, andere Kamera aufnehmen, PTZ-Voreinstellung, Webhook aufrufen, Gerät einschalten, Profil anwenden
- Talk (lokal + Gerät), Text-to-Speech via Aktionen
- Dienste: FTP/SFTP-Uploads, Cloud (Box, Google Drive, Dropbox, OneDrive), MQTT, SMTP, RTMP-Livestreaming
- Webhooks: Discord, Slack, Mattermost, Google Chat, Microsoft Teams, ntfy
- Ereignis-/Aktionssystem für Automatisierungen

### 6. Web-UI / Remote
- Jeder moderne Browser; komplett lokal ohne iSpyConnect-Login
- Fernzugriff über iSpyConnect.com ohne Portweiterleitung
- Skaliert Mobil → Multi-Monitor-Desktop
- Android/iOS mit Push-Benachrichtigungen
- 6 UI-Themen, 28 Sprachen, PTZ + Talk
- Rechtesystem: getrennt Anzeigen/Steuern/Regeln; lokale Server mit Login + 2FA
- Multi-Server-Verwaltung ("Organizing Servers")

### 7. Integrationen & API
- Vollständige HTTP-REST-API (interaktive Doku)
- Home Assistant, Alexa (Live-View), IFTTT, Telegram
- KI-Assistenten via MCP: Claude, ChatGPT, Gemini CLI, Cursor, VS Code
- MQTT, SMTP
- Plugins: Gain, Listen (Schallerkennung), LiveDelay, Wetter-Overlays (Quellcode auf GitHub)
- Webhooks für Discord, Slack und mehr

### 8. Systemanforderungen & Limitierungen
- Plattformen: Windows 10+, Docker, Linux (Ubuntu getestet), macOS (inkl. Apple Silicon), Raspberry Pi 4+
- Wenige Kameras: Desktop-CPU reicht; viele Kameras: GPU empfohlen; Detektionsrate senkbar
- Lokale Nutzung kostenlos; Cloud/Remote + Mobile-Apps: Abo ab 7,95 $/Monat
- Eingebauter MCP-Server: lokal kein Konto/Abo nötig
- Bekannte Grenzen des KI-Assistenten: keine Aufnahmen löschen, keine Geräte hinzufügen/entfernen, keine Passwörter/Kamera-Einstellungen ändern, keinen Server neu starten

---

## SCHRITT 2: Container-Inventar ( Ist-Zustand)

### Prozesse
| PID | Prozess | Bedeutung |
|-----|---------|-----------|
| 1 | `/AgentDVR/Agent` | Hauptapplikation (.NET, 78 MB Binary) |
| 94 | `/AgentDVR/TURN/turnserver` | WebRTC-TURN-Server, Ports 3478 (UDP/TCP) + Relay 50000-50100 |

### Applikations-Layout (/AgentDVR/)
- `Agent` (77,9 MB) — Hauptbinary
- `Media/` — WebServerRoot, Models, XML, HardwareLibs, Floorplans, Overlays, sounds, speech
- `XML/` + gemountet → config.json, layouts.json, NetworkDeviceList.json, haarcascades/face.xml, fileDB.db3
- `Commands/` → gemountet; 16 vordefinierte .bat-Befehle (Alerts On/Off, Record on Detect, Snapshot, Restart Agent, …)
- `ffmpeg9.0.2-lgpl/` — gebündelter FFmpeg 9.0.2
- `TURN/` — eigener TURN/STUN-Server (statisches Auth-Secret im env)
- `licenses/` + `Licenses/` — Lizenz-/Plugin-Ordner
- `Masks/` — Masken-Overlays

### Native Libraries (Kern-Technologie)
| Bibliothek | Zweck (aus Name/Kontext) |
|------------|--------------------------|
| `libonnxruntime.so` (23,8 MB) | ONNX-Runtime → KI-Inferenz |
| `libonnxruntime_providers_*.so` | Provider: OpenVINO/Shared/CPU |
| `libopenvino.so.2530` + Auto/Hetero/CPU-Plugins | Intel OpenVINO 2025.3 → GPU/NPU-Beschleunigung |
| `libtbb`, `libtbbmalloc` | Intel Threading Building Blocks |
| `libcvextern.so` (23,3 MB) | OpenCV-extern → Bildverarbeitung/-Detektion |
| `libndi.so` (26,2 MB) | NDI-Netzwerkvideo-Support |
| `libe_sqlite3.so` (1,4 MB) | SQLite (fileDB.db3 = Metadaten-DB) |
| `libSDL2.so` (9,1 MB) | SDL2 (Audio/Video) |
| `libSystem.IO.Ports.Native.so` | Serielle Ports (PTZ/GPIO-Steuerung) |
| `Media/HardwareLibs/` | Symlink-Ziel der OpenVINO-Libs |

### Konfiguration (config.json — Auszug)
- `Version: 8230`, `Defaultreco…` (Default-Recording-Settings)
- `FileVideoExtensions`: mp4, h264, mkv, avi, mov, wmv, flv, f4v, webm, hevc
- `FileAudioExtensions`: mp3, aac, ogg, wav, flac, aiff, pcm
- `AnalyticsEnabled: true`, `AnalyticsUseGPU: false`, `AnalyticsRetentionDays: 90`
- `ForceH264`, `WebRTCUseGPU: false`, `DefaultGPUDevice`
- `ONNXShardSize: 5` — KI-Modell-Splitting
- `FaceModelIdent: c607d3e9-…` — aktives Gesichtsmodell
- `LPRModelIdent: ""` — Nummernschild-Modell (nicht gesetzt)
- `JPEGQuality: 80`, `MJPEGStreamInterval: 20`
- `MailAlertSubject/Body` mit Template-Tokens {EVENT},{SERVER},{NAME}
- `SMTP*` (Server 587, SSL, EmbedImages)
- `STUNServers`: stun.l.google.com x3
- `AutoSchedule: true`, `Language: en`

### Web-UI
- ASP.NET-Style-Stack (monitor.min.js, vue.prod.js, bootstrap 5, moment-with-locales)
- 6 Themes / 28 Sprachen (lt. Doku)
- API-Routen (GET /api, /api/login, /health, /swagger, /live): 404 → API nur spezifische Pfade aus der REST-API-Doku
- WebRTC-Integration (TURN + STUN konfiguriert)

### Modelle & Detektion
- `Media/Models/ONNX/` — leer (Modelle werden on-demand geladen)
- `XML/haarcascades/face.xml` — HAAR-Cascade für Gesichtserkennung
- `Media/sounds/` — 10+ Alarm-Sounds (airhorn, doorbell, police, barks…)
- OpenVino-Hardware-Libs → CPU/GPU/NPU-Inferenz

### Ports (Compose)
- 8090/tcp — Web-UI
- 3478 (udp+tcp) + 50000-50100/udp — TURN/STUN + Relay-Range für WebRTC-Fernzugriff

---

## SCHRITT 3: Nachbau — Empfehlung (zur Diskussion)

### Echtzeit-Befund
Ein "Nachbilden aller Funktionen" = Reimplementierung einer ca. 15 Jahre gereiften,
geschlossenen .NET-Applikation (78-MB-Binary, FFmpeg-Bundle, ONNX-Pipeline,
WebRTC-Infrastruktur, Mobile-Apps, Cloud-Ökosystem). Realistisch als Lern-/
Prototyp-Projekt ist ein **Kern-System**, das die wichtigsten Funktionen
funktional abbildet:

**Kern (MVP):**
1. RTSP-Kamera-Streaming (FFmpeg → HLS/WebRTC/MJPEG)
2. Bewegungserkennung (OpenCV Frame-Diff + Zonen)
3. Aufnahme bei Alarm (MP4-Segmente + Pre-Buffer)
4. Timeline-Wiedergabe
5. Web-UI (Live-View, Kamera-Liste, Alarme)

**Erweiterungen (danach):**
6. ONNX-Objekterkennung (Person) — mit vorhandenem Provider-Set
7. Benachrichtigungen (E-Mail/Webhook)
8. Zeitpläne/Speicherverwaltung
9. TURN-Server für Fernzugriff

**Nicht sinnvoll nachzubauen:** Mobile-Apps, iSpy-Cloud, Lizenz/Entitlement-System.

### Offene Entscheidung
Stack-Vorschlag: Python (FastAPI + OpenCV + FFmpeg + SQLite) oder Node?
Und: welche der 5 Kern-FunktionenPriorität 1 hat?
