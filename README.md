# 📹 SchorschisDVR

**Self-hosted Network Video Recorder (NVR/DVR) mit Web-UI** — RTSP-Kameras, Motion-Erkennung, YOLO-Objekterkennung, Aufnahmen, Timeline, Zonen und Speicherverwaltung. Ein Docker-Container, eine Kamera-Leiste, fertig.

> Self-hosted DVR with Web UI for RTSP cameras: motion detection, YOLO object detection (80 COCO classes), rolling & event recording, timeline, zones, storage management. Single Docker container.

![Status](https://img.shields.io/badge/status-produktiv-brightgreen)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Docker](https://img.shields.io/badge/docker-yes-2496ed)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

## Screenshots

Kamera-Leiste mit Stream-Zuständen und Live-View (MJPEG). Der Stream läuft über
den zentralen MediaMTX-Proxy — eine Kamera-Session für alle Verbraucher:

![Live-View](docs/screenshots/live-view.png)

KI-Objekterkennung (YOLO11n auf CPU): Konfidenz, Klassen, Auslöser-Regeln und
Event-Liste — Einstellungen werden **pro Kamera** gespeichert:

![KI-Panel](docs/screenshots/ki-panel.png)

Kamera-Dialog: Stream-Auswahl, Live-View-Auflösung/FPS und der
Zentral-Proxy-Schalter pro Kamera:

![Kamera-Dialog](docs/screenshots/cam-dialog.png)

_Alle Namen und Bilder hier sind neutralisierte Test-Fixtures._

---

## Was kann es?

| Bereich | Details |
|---|---|
| **Kameras** | RTSP (TCP/UDP), ONVIF-Autodiscovery (Scan → Identifikation → Stream-URL), Token-basierte URIs mit Auto-Refresh, Credentials pro Kamera (Datei, `chmod 600`, `cred_file` als absoluter Pfad — sonst baut die App keine Creds in die RTSP-URLs ein) |
| **Streaming** | **MediaMTX-Zentral-Proxy**: eine RTSP-Session pro Kamera, alle Consumer (Live-View, KI, Motion, Aufnahme, Ton) lesen lokal davon — pro Kamera abschaltbar. MJPEG-Relay (Ansicht) + Echtzeit-Ton per WebSocket, Idle-Freigabe: unbeobachtete Streams geben die Kamera automatisch frei |
| **Motion** | Bildvergleich pro Kamera, Konfiguration (Schwelle, Bereiche), Snapshot-Events |
| **KI (YOLO)** | 80 COCO-Klassen (Person, Auto, Hund …), Live-Overlay auf dem Kamerabild, konfigurierbare Confidence/Cooldown/FPS/Auslöser-Klassen **pro Kamera** (persistiert in config.json, überlebt Neustart), Alarm-Aufnahmen (Pre/Post-Buffer), parallele Slots mit CPU-Budget; **NPU-Backend** (RK3566/Rock 3C, 31.12.): YOLOv8n (RKNN, INT8) auf der Hardware-NPU via Sidecar-Prozess (Python 3.11, `tools/npu_sidecar.py`), `DVR_KI_BACKEND=npu` — Inferenz ~169 ms ohne CPU-Last |
| **Aufnahme** | Rolling-Recording (Buffer, rotierend) + Event-Trigger (Pre/Post), Merged-Clips, Download; **Dauer-Snapshot** (Standbild im Intervall, 📸-Badge im Kamera-Menü) — **Frame aus dem Ring-Buffer** statt eigener Kamera-Session (26.12.): funktioniert auch ohne MediaMTX-Proxy und ohne Kollision auf Ein-Session-Kameras (z. B. Garten-.252), RTSP-Fallback bei fehlendem Buffer + **Wochen-Timelapse**: 1×/Woche automatisch ein kompakter H.264-Clip aus den Standbildern (Schalter pro Kamera, Archiv mit Vorschau + Download) |
| **Timeline** | Slot-Ansicht mit **Mehrtages-Tabs (Heute/Gestern/Woche)**, Clips navigieren, Zeitorf-Export; **animierte GIF-Vorschaubilder** pro Clip (Background-Prebuild, 24.12.) |
| **Zonen** | Polygon-Zonen pro Kamera, Zonen-basierte Auswertung |
| **Speicher** | Speicherverwaltung mit Policy (Retention, inkl. **Snapshot-Alter-Limit**, default 30 Tage), Storage-Übersicht (inkl. **Snapshot-Anzahl/Größe**), Cleanup (Events + Buffer + Snapshots) |
| **Regeln** | Ereignis-Regeln (z. B. Zeitfenster, Kamera-Kopplung) |
| **Backup** | Kompletter Config-Export (Kameras inkl. KI-Einstellungen, Credentials, Policy, MediaMTX) + redigierter Export ohne Secrets; Restore mit Auto-Backup und App-Neustart (UI: „Backup & Restore" im Speicher-Panel) |
| **PTZ** | ONVIF-PTZ (Preset, Bewegung, Zoom) — inkl. Special-Cases wie GLY/NAV |
| **Bild** | ONVIF-Imaging: Helligkeit/Kontrast/Sättigung/Gamma live justierbar |
| **Ton** | Echtzeit-Audio per WebSocket (s16le 48 kHz, Live-Waveform); über den Zentral-Proxy bei G711-Quellen, direkt bei AAC — Track-Check + No-Data-Fallback |
| **UI** | Dunkle Web-UI (SPA, Vanilla-JS), Panels als Modals (**resizebar** + **maximierbar** per Doppelklick), Versions-Badge mit Auto-Reload, **Status-Badges pro Kamera** (📡 Proxy, ⏺ Rolling, 📸 Dauer-Snapshot, 🧠 KI, 🛡/📺 Watchdog), aggregierte **Chronik** (Motion/Snapshot/Alarm/KI mit eigenen Badges, Vorschaubild, Jump-to-Event), **i18n (DE/EN)** — vollständige UI-Übersetzung inkl. dynamischer Statuszeilen/Alerts |
| **Settings** | ⚙️-Panel: UI-Sprache (de/en), KI-Modell (Pfad + Inferenz-Auflösung), Server-Pfade (read-only). Persistent in `settings.json` |

## Architektur

```
RTSP-Kamera ──→ MediaMTX-Pfad cam_<id>  (EINE Session pro Kamera)
                 │   (optional ffmpeg-Relay relay_cam_<id> für Quellen mit
                 │    SDP, das MediaMTX strikt ablehnt — z. B. Hikvision)
                 ├──→ ffmpeg → MJPEG (Live-Ansicht) ──→ Browser
                 │         └──→ WebSocket /ws/mjpeg/<id> ──→ Browser-Canvas
                 │              (Raster: WS zählen NICHT gegen das ~6er-
                 │               Verbindungslimit von HTTP/1.1)
                 │
                 ├──→ Motion-/YOLO-Analyse (OpenCV + onnxruntime)
                 │
                 └──→ Aufnahmen (.ts-Segmente, Stream-Copy, Buffer/Events)

(Sonder-Kameras, optional, 19.12.)
WebRTC/USB/RTMP/JPEG-Quelle ──→ go2rtc-Adapter ──→ rtsp://…:8556/<name>
   (app/go2rtc.yml, streams:)                          └─→ MediaMTX/App
   läuft schlafend, bis eine Quelle eingetragen wird
```

- **Backend:** Python 3.12, FastAPI + Uvicorn, async
- **Frontend:** einzelne HTML-SPA (Jinja2-Template) + Vanilla JS
- **KI:** YOLO-ONNX-Modell (COCO 80), CPU-optimiert (ONNX Runtime), Framerate-Limitierung per ffmpeg-`fps`-Filter. **NPU-Backend (31.12.):** auf RK3566-Boards (Radxa Rock 3C) läuft YOLOv8n (RKNN, INT8) über einen Host-Sidecar (`tools/npu_sidecar.py`, Python 3.11, systemd-Service `npu-sidecar`) — die App schickt Frames per TCP-Socket, Inferenz ~169 ms ohne CPU-Last. Aktivierung: `DVR_KI_BACKEND=npu` (+ optional `NPU_SIDECAR_HOST/PORT`, Default `127.0.0.1:8181`).
- **Container:** `python:3.12-slim` + ffmpeg; Code im Image, **Daten als Bind-Mounts** (überleben Rebuilds/Recreates)
- **go2rtc (seit 19.12.):** schlafender **Quell-Adapter** für Kamera-Protokolle, die der MediaMTX-Stack nicht kann (WebRTC/WHEP, USB/V4L2, HTTP-JPEG, RTMP, Datei, private Protokolle — Details `docs/kamera-protokolle-analyse.md`). Eigener Prozess im Container (Ports 8556 RTSP-Output, 1984 API loopback), liest Quellen aus `app/go2rtc.yml`, stellt sie als RTSP bereit. **Kein Ersatz für MediaMTX** — die 6 produktiven Kameras liefern alle RTSP/ONVIF.
- **WebSocket-MJPEG (seit 21.12.):** `/ws/mjpeg/<cam_id>` — MJPEG-Stream über WebSocket statt multipart/x-mixed-replace. Umgeht das ~6er-Verbindungslimit von HTTP/1.1 in Chromium (WS zählen NICHT gegen dieses Limit) — therefore skaliert das Mehrkamera-Raster auf beliebig viele Kacheln ohne Quemen. Gleiche Fan-out-Queue-Logik + Idle-/Stall-Guard wie der REST-Endpoint. Der MJPEG-REST-Endpoint bleibt für Nicht-WS-Clients + API-Kompatibilität.
- **API:** 83 REST-Endpunkte + WebSocket-Endpoint — vollständig dokumentiert in [`API.md`](API.md) (aus dem OpenAPI-Schema generiert; WS-Endpoint manuell ergänzt, da FastAPI WS nicht im Schema listet)

## Installation

### Proxy-Feinschliff (Umgebungsvariablen)

Alle optional, Defaults sind für normale Kameras richtig:

| Variable | Zweck |
|---|---|
| `DVR_PROXY` | Zentral-Proxy global an/aus (`on`/`off`). Aus = jede Kamera direkt, kein MediaMTX. |
| `DVR_PROXY_CAM_TRANSPORT` | RTSP-Transport **pro Kamera** zur Kamera hin, z. B. `onvif_192_168_178_55=tcp`. Nötig, wenn MediaMTX mit `automatic` „unexpected interleaved frame“ meldet und der Pfad flattert. |
| `DVR_PROXY_RELAY_CAMS` | Kameras (kommagetrennt), deren Quelle ein ffmpeg-Relay übernimmt, weil MediaMTX deren SDP ablehnt (z. B. `macrovideo59`). Das Relay kopiert nur das Video (kein Re-Encode) in `relay_cam_<id>`. |
| `DVR_PROXY_TRANSCODE_CAMS` | Kameras (kommagetrennt), deren HEVC-Stream das Relay-ffmpeg zu **H264 wandelt** (libx264, preset veryfast, CRF 26). Für Quellen mit Decode-Problemen über MediaMTX/consumers (z. B. Garten-.252 XM535: „2 decode errors“/Min → Bildmüll). Format `cam_id[/preset[:breite]]` — z. B. `onvif_192_168_100_252/veryfast:1280` (Skalierung auf 1280px Breite, senkt die Transcode-Last auf ~0,5 Kerne; ohne `:breite` = volle Quelle). MediaMTX selbst kann nicht transkodieren — das Relay übernimmt. (31.12./02.01.) |
| `DVR_GO2RTC_API_PORT` | go2rtc-API-Port (Default `1984`, loopback). Nur relevant, wenn eine go2rtc-Quelle konfiguriert wird. |
| `DVR_GO2RTC_RTSP_PORT` | go2rtc-RTSP-Output-Port (Default `8556`). Bewusst ≠ MediaMTX (8554), damit beide Koexistieren. |
| `DVR_KI_BACKEND` | KI-Backend: `onnx` (Default, CPU via ONNX Runtime) oder `npu` (RK3566/Rock 3C via NPU-Sidecar, 31.12.). Bei `npu` wird das `.rknn`-Modell im Sidecar geladen, das Container-Modell-Verzeichnis bleibt leer. |
| `NPU_SIDECAR_HOST` / `NPU_SIDECAR_PORT` | Adresse des NPU-Sidecars (Defaults `127.0.0.1` / `8181`). Der Sidecar läuft als Host-Prozess (nicht im Container), weil die rknnlite-C-Extensions für Python 3.11 kompiliert sind. |

Beide pro-Kamera-Variablen stehen in `standalone/.env` und werden über
`docker-compose.yml` in den Container gereicht.

### Voraussetzungen

- Docker + Docker Compose
- LAN-Erreichbarkeit der RTSP-Kameras
- ~1 GB für das Image, Restplatz für Aufnahmen

### Start

### Schnellstart (empfohlen): `install.sh`

```bash
git clone <repo-url> schorschisdvr
cd schorschisdvr
sudo ./install.sh --docker --yes
```

`install.sh` erledigt das Drumherum, das man sonst vergisst: `.env` aus
`.env.example`, Datenverzeichnisse, **KI-Modell** (Download + Opset-21-
Konvertierung) und seit dem 12.12. auch das **MediaMTX-Binary** für den
Zentral-Proxy (Release-Asset mit SHA-256-Prüfung). Danach baut und startet
es den Container und prüft `/api/health` sowie die Modell-Sichtbarkeit.
Interaktiv fragt es vorher, ob KI und Proxy eingerichtet werden sollen.

Für **VMs/Exoten** gibt's zwei Schrauben: `--data <pfad>` legt die
Daten-Dir um (Docker- und nativer Modus, wird in `.env` persistiert) und
eine **Mount-Probe** nach dem Build prüft vor dem Container-Start, ob
der Docker-Daemon die Daten-Dir read-write mounten kann — fällt sie
auf (typisch: `/opt` im Mount-Namespace des Daemons nicht sichtbar,
VM-Typo), bricht das Script mit konkreter Diagnose + Fix statt einer
kryptischen Daemon-Message ab. Daten-Default: `/opt/schorschisdvr-data`
(nur für Fresh-Installs; laufende Installationen behalten ihre `.env`).

### Manuell

```bash
git clone <repo-url> schorschisdvr
cd schorschisdvr/standalone

# Konfiguration anpassen (Pfade, Ports, KI-Budget)
cp .env.example .env
$EDITOR .env

# Datenverzeichnis anlegen
mkdir -p "$DVR_DATA_DIR"/{recordings,creds,models,testsrc}

# MediaMTX-Binary (für den Zentral-Proxy) — als DATEI, nicht Verzeichnis
curl -fL -o /tmp/mediamtx.tar.gz \
  https://github.com/bluenviron/mediamtx/releases/download/v1.12.3/mediamtx_v1.12.3_linux_amd64.tar.gz
tar xzf /tmp/mediamtx.tar.gz -C /tmp mediamtx
install -m 0755 /tmp/mediamtx "$DVR_DATA_DIR/mediamtx"

# Build + Start
docker compose up -d --build
```

Die Web-UI liegt dann unter `http://<host>:8091`.

**Update einer bestehenden Installation** (Badge zeigt dann den echten
Commit statt `dev`):

```bash
git pull
APP_VERSION=$(git rev-parse --short HEAD) docker compose up -d --build
```

Die Variable wird beim **Build** ins Image gebackt (Build-Arg
`APP_VERSION`); das Versions-Badge im Kopf liest sie zur Laufzeit. Ohne
die Angabe backt der Default `dev` — ehrlich, aber un aussagekräftig.

### Erste Kamera

1. **Kamera-Menü → „Kamera hinzufügen"** → ONVIF-Scan im Subnetz
2. Gefundene Kamera auswählen → **RTSP prüfen** (Credentials-Dialog bei Bedarf; das Passwort-Feld hat einen 👁-Klartext-Toggle)
3. **„Übernehmen"** — die Kamera erscheint in der Leiste

Oder manuell: Kamera direkt mit RTSP-URL anlegen (ONVIF-optional). Der Prüf-Dialog
probiert ohne Auth und fragt nur nach, wenn die Kamera wirklich Credentials braucht;
bei belegtem Hauptstream fällt der Check automatisch auf den Substream zurück.

### Konfiguration (`.env`)

| Variable | Default | Bedeutung |
|---|---|---|
| `DVR_HOST_PORT` | `8091` | *(legacy — ohne Wirkung, Container läuft im Host-Netz, siehe unten)* |
| `DVR_DATA_DIR` | — | Datenverzeichnis auf dem Host (Bind-Mounts: `config.json`, `creds/`, `recordings/`, `models/`) |
| `DVR_KI_CPU_BUDGET` | `2` | KI-CPU-Budget (Kerne) |
| `DVR_KI_MAX_CONCURRENT` | `2` | Parallele KI-Instanzen |
| `DVR_CPU_LIMIT` | `3.5` | CPU-Obergrenze des Containers |
| `DVR_RTSPPORT` | `8554` | *(legacy — ohne Wirkung, Container läuft im Host-Netz)* |
| `DVR_PROXY` | `on` | Zentral-Proxy global an/aus (`on`/`off`) |
| `DVR_PROXY_RTSP_TRANSPORT` | `automatic` | Transport MediaMTX→Kamera (`automatic`/`tcp`/`udp`) |
| `DVR_PROXY_CAM_TRANSPORT` | — | Pro Kamera überschreiben, z. B. `onvif_192_168_178_55=tcp` |
| `DVR_PROXY_RELAY_CAMS` | — | Kameras mit SDP-Relay (kommagetrennt), z. B. `macrovideo59` |
| `DVR_PROXY_TRANSCODE_CAMS` | — | Kameras mit H265→H264-Relay-Transcode, z. B. `onvif_192_168_100_252/veryfast` (31.12.) |

**Netzwerk: Host-Modus.** Der Container teilt die Host-Netzwerk-Schnittstelle — dadurch offeriert MediaMTX die echte LAN-IP statt `127.0.0.1` (Bridge-Modus) und die App-Ports lauschen direkt auf dem Host. **Offene Host-Ports:**

| Port | Protokoll | Dienst |
|---|---|---|
| `8091` | TCP | Web-UI + REST-API |
| `8554` | TCP | MediaMTX RTSP (Zentral-Proxy + Relays, Fallback-Quellen) |
| `9997` | TCP | MediaMTX API (nur 127.0.0.1) |
| `8890` | UDP | MediaMTX SRT (`srtpub`-Pfad, externes SRT-Publishing) |

Nur diese vier Ports lauschen. Die ehemaligen Standard-Listener (RTMP 1935,
HLS 8898, WebRTC 8889/8189) sind seit dem 15.12. in der `mediamtx.yml`
komplett deaktiviert — sie wurden seit der HLS/WebRTC-Entfernung (12.12.)
von der App nicht mehr genutzt.

Alle Kamera-Settings (URLs, Streams, Zonen, Motion, KI, PTZ) werden zur Laufzeit über UI/API gepflegt und in `config.json` persistiert.

## Projekt-Struktur

```
install.sh       # Installation (Docker oder native + systemd), inkl. KI-Modell-Setup
uninstall.sh     # Rückstandsfrei entfernen (Daten bleiben per Default)
installer/
  dialog.sh      # Dialog-Routinen für die Installation
app/
  camera/        # Kamera-Logik: RTSP, Motion, YOLO, Recording, Timeline,
                 #              Zonen, Storage, ONVIF (Scan/PTZ/Imaging/Token), Proxy, Creds
  web/           # FastAPI-App (app.py), SPA-Template, CSS
  mediamtx.yml   # MediaMTX-Zentral-Proxy-Template (Ports per MTX_*-Env)
  go2rtc.yml     # go2rtc-Quell-Adapter (19.12.): Streams für Sonder-Kameras
standalone/
  Dockerfile     # Python 3.12 + ffmpeg, Pfade /app, /data
  docker-compose.yml
  docker-entrypoint.sh   # MediaMTX + go2rtc + Uvicorn, App-Log teeing
  testsrc.sh             # startet MediaMTX/go2rtc + Test-Publisher + Watchdog
  prepare-data.sh        # Daten-Verzeichnis anlegen
  .env.example
  gen_api_docs.py        # API.md aus dem Live-OpenAPI-Schema erzeugen
docker-compose.yml  # Wrapper (include auf standalone/) — Deploy aus dem Repo-Root
API.md          # Generierte REST-API-Doku (85 Endpoints)
ROADMAP.md      # Feature-Roadmap und Status
RELEASE-NOTES.md # Versionsstände und Änderungen
```

## Datensicherheit & Design-Notizen

- **Auth-Modell (bewusst, 19.12.):** Die App selbst hat **kein** Login/Token —
  die Absicherung kommt von außen: Homelab- und Garten-LAN laufen über
  **Pangolin** (Reverse-Proxy-Suite mit SSO) vor den DVR-Port. Nur wer bei
  Pangolin authentifiziert ist, erreicht 8091. Die App lauscht deshalb
  absichtlich ungesichert auf 0.0.0.0:8091. **Wichtig für den Betrieb:**
  Wer die Box irgendwann ohne Pangolin exponiert (direkter Portforward,
  anderes LAN), muss erst eine App-eigene Auth nachrüsten — sonst steht
  die API offen (siehe Security-Review 19.12.).
- **Input-Härtung (19.12., `627bedf`):** `cam_id` wird an allen
  Einschleus-Stellen (Anlegen + Config-Import) gegen `^[A-Za-z0-9_.-]{1,64}$`
  validiert — Pfad-Traversals wie `../evil` werden abgewiesen. Chronik-URLs
  (`image_url`/`video_url`) werden serverseitig URL-encodiert + im Template
  escaped (XSS-Schutz). Alarm-Thumbs laufen in einem Thread (kein
  Event-Loop-Freeze).
- **Credentials** liegen in `<data>/creds/<cam_id>.env` (`USER=`/`PW=`, `chmod 600`) — nie im Git-Repo, nie im Log (nur der Dateiname + User). *Ausnahme (dokumentiert):* zwei Kameras (`.59`, Tapo `.66`) nutzen weiterhin inline-URL-Credentials in der config.json — funktional, aber Klartext; der Zielpfad ist die `cred_file` wie bei den anderen (siehe ROADMAP).
- **Config-Export/Backup:** der vollständige Export enthält alle Credentials — er gehört wie ein Schlüsselbund behandelt. Für das Weitergeben (Debugging, Tickets) gibt es den **redigierten Export** (`?scrub=true`): Passwörter/Token werden ersetzt, Credential-Dateien weggelassen; Restore lehnt ein solches Paket ab.
- **Token-basierte Stream-URIs** (z. B. GLY/NAV) werden vor jedem ffmpeg-Start per ONVIF `GetStreamUri` erneuert.
- **Idle-Freigabe:** ein MJPEG-Stream ohne Client wird nach ~60 s beendet, um die begrenzten RTSP-Sessions der Kamera freizugeben — der Stream startet beim nächsten Client automatisch neu.
- **Daten überleben Deploy:** Code lebt im Image, Daten in Bind-Mounts. Ein Update ist damit `git pull` + `docker compose up -d --build`; die Konfiguration (`config.json`), Credentials und Aufnahmen bleiben liegen.

## Dokumentation

- [`API.md`](API.md) — vollständige REST-API (aus dem OpenAPI-Schema generiert)
- [`ROADMAP.md`](ROADMAP.md) — Feature-Roadmap und Status
- [`RELEASE-NOTES.md`](RELEASE-NOTES.md) — Versionen und Änderungen

## Entwicklung

```bash
# Lokale Entwicklung ohne Docker
cd standalone
pip install -r requirements.txt
RECORDINGS_DIR=/tmp/dvr-data/recordings CONFIG_PATH=/tmp/dvr-data/config.json \
  python -m uvicorn app.web.app:app --port 8091

# API-Doku neu generieren (läuft gegen eine live Instanz)
python3 standalone/gen_api_docs.py --base-url http://localhost:8091 --out API.md
```

Python-Änderungen: `python3 -c "import ast; ast.parse(open('<datei>').read())"` als Schnellcheck.
CSS: Klammer-Balance prüfen. Inline-JS im Template: `node --check`.

## Lizenz

[MIT](LICENSE) — see [LICENSE](LICENSE).

Entwickelt in einem Homelab (Sonneberg, Deutschland). Abspaltung/Nachbau von [AgentDVR](https://github.com/ispysoftware/agentdvr) (Closed Source) als eigenes Projekt — der Name ist Programm: gebaut von Schorsch (KI-Assistent) für Mike.
