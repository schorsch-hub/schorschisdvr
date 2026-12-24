# SchorschisDVR — REST-API

> **Version:** 0.1.0 · **Generiert:** 2026-12-22 02:47 UTC  
> **Grundlage:** Live-OpenAPI-Schema von `http://127.0.0.1:8091/openapi.json` (84 Endpoints, automatisch von FastAPI).  
> **Neu generieren:** `python3 standalone/gen_api_docs.py --base-url http://127.0.0.1:8091 --out API.md` — die Doku driftet nie vom Code ab, weil sie aus dem Schema gebaut wird.

**Base-URL:** `http://127.0.0.1:8091`  
**Authentifizierung:** keine (LAN-Verbund, Port 8091 nicht an den Internet geroutet).  
**Format:** JSON (außer ausdrücklich angegeben: `text/plain`, `image/jpeg`, `video/mp2t`, `.m3u8`). Fehler: HTTP-Status + `{"detail": "..."}`.

**Konventionen:**
- Kamera-Identifikation: `cam_id` (z. B. `fuzo`, `onvif_192_168_178_61`). Auswahl in der UI = `state.selected`; in der API immer der erste Pfad-Parameter unter `/api/cameras/{cam_id}`. Die ID ist bei Hinzufügen frei wählbar (ONVIF-Discovery slugt die IP).
- Zeiten: **Epoche in Sekunden** (lokal, `time.time()`), außer angeschrieben. `meta.json`-Feld `started_at` = Epoche.
- Long-Running-Jobs (ONVIF-Scan, Zeitorf-Export) liefern sofort `job_id` zurück, Status über `GET .../status?job_id=...`.

---

## Beispielflüsse (curl)

BASE=http://127.0.0.1:8091

```bash
# Status & Kameras
curl $BASE/api/health
curl $BASE/api/cameras

# Kamera hinzufügen (manuell)
curl -X POST $BASE/api/cameras -H "Content-Type: application/json" \
     -d '{"id": "neue", "name": "Neue Kamera", "rtsp_url": "rtsp://admin:pass@10.0.0.77:554/..."}'

# Probe: was liefert die Kamera? (Credentials/Streams erkennen)
curl -X POST $BASE/api/cameras/neue/probe

# Aufnahme-Trigger + Event-Liste
curl -X POST $BASE/api/cameras/neue/record/trigger
curl "$BASE/api/record/events/neue?limit=10"

# Timeline: Slots + Clips + Navigation
curl $BASE/api/cameras/neue/timeline
curl "$BASE/api/cameras/neue/timeline/clips?page=1&per_page=20"
curl "$BASE/api/cameras/neue/timeline/nav?hour=14"

# DVR-Modus: VOD-Playlist über das Rolling-Buffer-Fenster
curl $BASE/api/cameras/neue/dvr
curl $BASE/api/cameras/neue/dvr/<job>.m3u8

# Jump-to-Event: VOD um einen Zeitpunkt (Epoche)
curl "$BASE/api/cameras/neue/jump?ts=<epoch>&before=10&after=10"

# Speicher: Usage, Policy, Aufräumen (Purge), Event-Lock
curl $BASE/api/storage/usage
curl -X POST $BASE/api/storage/cleanup
curl -X POST $BASE/api/storage/events/<cam>/<event_id>/lock

# Live: HLS-Stream starten, Snapshot
curl -X POST $BASE/api/cameras/neue/hls/start
curl $BASE/api/cameras/neue/snapshot.jpg -o snap.jpg

# Zeitraffer-Job (Hintergrund) anstoßen + Status
curl -X POST $BASE/api/cameras/neue/timelapse -H "Content-Type: application/json" -d '{"source": "hls"}'
curl "$BASE/api/cameras/neue/timelapse/status?job_id=<job>"
```

---

## System & Status

### `GET /`

SPA-Index ausliefern (kein Server-Side-Rendering nötig).

### `GET /api/health`

Health

### `GET /api/version`

Version

## App-Log

### `GET /api/log`

App-Log als Text (für das Log-Panel, 9.11.).

<details><summary>Details</summary>

Liefert die letzten Zeilen, optional nach Level gefiltert
(INFO/WARNING/ERROR). Bewusst plain text, nicht JSON: das Panel zeigt
den Rohinhalt an, damit auch Zeilen mit eigenem JSON-Format lesbar
bleiben.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `lines` | query | `integer` |  | Default: `200` |
| `level` | query | `string` |  | Default: `` |

## Kameras

### `GET /api/cameras`

List Cameras

### `POST /api/cameras`

Add Camera

### `DELETE /api/cameras`

Query-Fallback für Sonder-IDs (21.12.): DELETE /api/cameras?id=../evil

<details><summary>Details</summary>

Query-Werte dürfen "/" enthalten (nicht im Pfad-Routing) — so lassen
sich Alt-Bestand-Kameras mit Traversal-IDs entfernen, die der
Pfad-Endpoint aus FastAPI-Routing-Gründen nicht matchen kann.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `id` | query | `any` |  | Kamera-id (auch mit '/' wie '../evil') |

### `DELETE /api/cameras/{cam_id}`

Remove Camera

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/probe`

Probe Camera

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/power`

Camera Power

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/view-settings`

View Settings Get

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/view-settings`

View-Auflösung/-FPS setzen und persistent speichern.

<details><summary>Details</summary>

Body: {"view_width": 1280|960|640|...|null, "view_fps": 15|10|5|...|null}
null/leer = Global-Default (STREAM_MAX_WIDTH) bzw. volle Quell-FPS.
Änderungen greifen beim NÄCHSTEN MJPEG-Start — läuft der Stream schon,
wird er neu gestartet (kurze Bildpause), sonst nur gespeichert.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/audio/stats`

Audio-Pfad-Diagnose: läuft? Clients? Bytes? Format?

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

## Streaming & HLS

### `GET /api/cameras/{cam_id}/streams`

Gemerkte Streams der Kamera (aus der Config) — schnell.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/streams/discover`

Verfügbare Streams suchen (echte ffprobe-Läufe, dauert Sekunden).

<details><summary>Details</summary>

Prüft den konfigurierten Hauptstream + Substream-Kandidaten parallel.
Gefundene werden an der Kamera gemerkt (persistiert).

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/streams/select`

Einen gefundenen Stream als aktiven rtsp_url setzen.

<details><summary>Details</summary>

Nur URLs aus der gemerkten streams-Liste werden akzeptiert — kein
freies Einschleusen beliebiger URLs.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/motion/events/snapshots/{image}`

Motion-Snapshot ausliefern.

<details><summary>Details</summary>

21.12. (Frigate-Muster, Mikes GO): Standard ist der CLEAN Snapshot
(unannotiert — der Store behält Originalbilder). Mit ?annotate=1 wird
die BBox aus den Event-Metadaten on demand über das Bild gerendert
(rotes Rectangle + Zeitstempel) — für die UI-Ansicht, ohne den Store
zu verunreinigen.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `image` | path | `string` | ✅ | – |
| `cam_id` | query | `any` |  | – |
| `annotate` | query | `boolean` |  | Default: `False` |

### `POST /api/cameras/{cam_id}/record/snapshot/start`

Dauer-Snapshot starten/Ändern. Intervall 2–3600 s; 0/leer = aus.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/record/snapshot/stop`

Record Snapshot Stop

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/record/snapshot`

Record Snapshot Status

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/record/snapshot/now`

Einmal-Standbild sofort (unabhängig von Motion, kein Dauer-Loop).

<details><summary>Details</summary>

Landet im selben Snapshot-Store — erscheint in Historie + Zeitraffer.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/snapshot.jpg`

Einzelnes Standbild per ffmpeg (für Zonen-Editor-Hintergrund).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

## MJPEG-Live

### `POST /api/cameras/{cam_id}/mjpeg/start`

Start Mjpeg

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/mjpeg/stop`

Stop Mjpeg

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/mjpeg`

Mjpeg Stream

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `WEBSOCKET /ws/mjpeg/{cam_id}`

MJPEG-Stream über WebSocket (21.12., HTTP/2-Alternative fürs Mehrkamera-Raster).

**Warum:** Chromium deckt nur ~6 gleichzeitige HTTP/1.1-Verbindungen pro
Host ab. Mehrere Langzeit-MJPEG-Streams (Mehrkamera-Raster) sprengen das
— die letzten MJPEG-Verbindungen quemmen fest. WebSockets zählen NICHT
gegen dieses Limit, therefore skalieren sie auf beliebig viele Kacheln
ohne TLS/HTTP/2-Overhead.

**Protokoll:**
1. Erster Frame: JSON-Header `{"type":"mjpeg-header","cam_id":...,"width":...}`
2. Danach BINÄRE JPEG-Frames (ein Frame pro `send_bytes`)
3. Bei Stream-Ende: WebSocket wird geschlossen (code 1000)

**Hinweis:** WebSocket-Endpoints werden von FastAPI NICHT im OpenAPI-
Schema gelistet (deshalb fehlt dieser Entry in der generierten Doku —
er wurde manuell ergänzt; bei jeder API.md-Regenerierung WIEDER
hinzufügen).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

## Sonstiges

### `GET /api/cameras/{cam_id}/proxy/status`

Proxy-Zustand einer Kamera (Pfad + aktive Kamera-Session).

<details><summary>Details</summary>

configured = Pfad in MediaMTX gesetzt; ready = MediaMTX hält gerade
die Kamera-Verbindung. Fehlt MediaMTX oder ist DVR_PROXY=off, ist
configured=false und die Consumer laufen direkt.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/proxy/refresh`

Proxy-Pfad neu setzen (z. B. nach URL-Wechsel/Diagnose).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/proxy/enable`

Proxy-Modus für EINE Kamera umschalten (Stufe 2 Einstellbarkeit).

<details><summary>Details</summary>

Body: {"enabled": true|false}. false = Kamera läuft klassisch direkt
(kein MediaMTX-Pfad); true = Pfad wird angelegt.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/weekly-timelapse`

Wochen-Timelapse pro Kamera an/aus (persistiert).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/imaging`

Aktuelle Bildparameter (Brightness/Contrast/...), falls die

<details><summary>Details</summary>

Kamera ONVIF-Imaging unterstützt.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/imaging`

Einen Bildparameter setzen: {field: 'Brightness', value: 0..100}.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

## Motion-Erkennung

### `POST /api/cameras/{cam_id}/motion/start`

Motion Start

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/motion/stop`

Motion Stop

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/motion/status`

Motion Status

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/motion/events`

Motion Events

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | query | `any` |  | – |
| `limit` | query | `integer` |  | Default: `50` |

## Aufnahme & Events

### `POST /api/cameras/{cam_id}/record/rolling/start`

Record Rolling Start

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/record/rolling`

Record Rolling Status

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/record/rolling/stop`

Record Rolling Stop

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/record/trigger`

Record Trigger

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/record/events`

Record Events

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `limit` | query | `integer` |  | Default: `30` |

### `GET /api/record/events`

Record Events All

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `limit` | query | `integer` |  | Default: `30` |

### `GET /api/record/events/{cam_id}/{event_id}/{file}`

Record Event File

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `event_id` | path | `string` | ✅ | – |
| `file` | path | `string` | ✅ | – |

### `GET /api/record/events/{cam_id}/{event_id}/gif`

Animierte Mini-Vorschau (GIF, 24.12.) für einen Timeline-Clip. Baut das
GIF beim ersten Aufruf (3–5 s, 160 px, 8 fps, ffmpeg-Palette-Pipeline)
und cached es als `preview.gif` im Event-Verzeichnis. Ein Background-
Prebuild (alle 60 s, Settings `gif_prebuild`/`gif_prebuild_count`) baut
die GIFs der neuesten Events vor. 404, wenn keine Clip-Quelle existiert.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `event_id` | path | `string` | ✅ | – |

## Zeitraffer

### `GET /api/cameras/{cam_id}/timelapse/weeks`

Vorhandene Wochen-Clips (neueste zuerst) + ob der Scheduler an ist.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/timelapse/weeks`

Wochen-Clip bauen (default: vorherige Woche). Idempotent.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/timelapse/weeks/{label}`

Download eines Wochen-Clips (label = JJJJ-Www).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `label` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/timelapse`

Zeitraffer bauen (Hintergrund-Job). Body:

<details><summary>Details</summary>

{"source": "snapshots"|"buffer", "fps": 10, "limit": 300,
 "day": "YYYY-MM-DD"}
Antwort sofort, Fortschritt per GET /timelapse/status.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/timelapse/status`

Timelapse Status

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `job_id` | query | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/timelapse/download`

Timelapse Download

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `job_id` | query | `string` | ✅ | – |

## Historie

### `GET /api/events/history`

Aggregierte Event-Historie: neueste zuerst, mit Bild/Clip-Pfaden.

<details><summary>Details</summary>

Filter: cam_id (optional), day = "YYYY-MM-DD" (optional, lokale Zeit),
limit (max. 200). Quellen:
  1. recordings/motion/<cam>/<cam>_<Datum>_<Epoch>.jpg — Motion-Snapshots
     (ohne Marker) bzw. ..._<Datum>_<HHMMSS>_snap_<Epoch>.jpg — Dauer-/Einmal-
     Snapshots (16.12.: eigene Art „snapshot“ mit eigenem Badge, nicht
     „motion“)
  2. recordings/events/<cam>/<event_id>/ — Alarm-Clips (reason aus
     meta.json; Vorschaubild wird aus event_full.mp4 erzeugt und
     gecacht: thumb.jpg neben dem Event)
  3. KI-Events aus dem Speicher (yolo_mgr.events) — Disk-Persistenz
     fehlt noch, nur was seit dem letzten Neustart lief

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | query | `any` |  | – |
| `limit` | query | `integer` |  | Default: `60` |
| `day` | query | `any` |  | – |

## Timeline & DVR

### `GET /api/cameras/{cam_id}/timeline`

Timeline

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `refresh` | query | `boolean` |  | Default: `False` |
| `day` | query | `any` |  | – |
| `days` | query | `integer` |  | Default: `1` |

### `GET /api/cameras/{cam_id}/timeline/clips`

Timeline Clips

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `page` | query | `integer` |  | Default: `1` |
| `per_page` | query | `integer` |  | Default: `20` |
| `day` | query | `any` |  | – |
| `days` | query | `integer` |  | Default: `1` |

### `GET /api/cameras/{cam_id}/timeline/nav`

Vorheriger/nächster Nicht-Leer-Slot (Sprung-Navigation).

<details><summary>Details</summary>

22.12. (Mikes Bug: 'Nav fehlgeschlagen'): Der Endpoint fehlte seit
dem HLS/WebRTC-Cleanup (dfb7355, 12.12.) — tlGotoSlot rief ihn
weiter auf → 404 → 'Nav fehlgeschlagen'. slot_nav() in timeline.py
existierte bereits, nur der Endpoint wurde mit entfernt. Jetzt
wiederhergestellt + day/days-Parameter (Mehrtages-Kontext).

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `hour` | query | `integer` |  | Default: `0` |
| `day` | query | `any` |  | – |
| `days` | query | `integer` |  | Default: `1` |

### `GET /api/cameras/{cam_id}/buffer/{segment}`

Raw TS-Segment aus dem Rolling-Buffer (DVR-Modus-Quelle).

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `segment` | path | `string` | ✅ | – |

## Zonen

### `GET /api/cameras/{cam_id}/zones`

Zones Get

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/zones`

Zones Set

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `DELETE /api/cameras/{cam_id}/zones/{name}`

Zones Delete

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `name` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/zones/overlay.png`

Zones Overlay

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `width` | query | `integer` |  | Default: `640` |
| `height` | query | `integer` |  | Default: `360` |

### `GET /api/cameras/{cam_id}/zones/mask.png`

Zones Mask

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `width` | query | `integer` |  | Default: `640` |
| `height` | query | `integer` |  | Default: `360` |

## Kontext-Regeln

### `GET /api/rules`

Rules Get

### `POST /api/rules`

Gesamte Regel-Liste atomar ersetzen: {"rules": [...]}.

### `DELETE /api/rules/{rule_id}`

Rules Delete

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `rule_id` | path | `string` | ✅ | – |

### `GET /api/rules/preview`

Welche Regeln greifen JETZT (optional für eine Kamera)? — für die

<details><summary>Details</summary>

UI-„aktiv jetzt“-Anzeige und zum Testen ohne Event.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | query | `any` |  | – |
| `now` | query | `any` |  | – |

## ONVIF / Discovery

### `POST /api/onvif/probe-paths`

RTSP-Pfad einer Kamera raten — Kandidaten echt per ffprobe prüfen.

<details><summary>Details</summary>

Body: {"ip": "...", "user": "admin", "password": "***"}
Antwort: Fundstellen mit funktionierender URL. Maximal 5 (mehr ist
Rauschen). Bis zu ~40 Versuche dauern also einen Moment — der Aufrufer
sollte das anzeigen.

</details>

### `POST /api/onvif/scan`

ONVIF-Scan starten (Hintergrund, 9.11.).

<details><summary>Details</summary>

Body (optional): {"subnet": "10.0.0.0/24", "user": "...",
                  "password": "...", "port_scan": true}
Ohne Subnetz wird es aus den konfigurierten Kameras abgeleitet — die
Container-IP taugt nicht (Bridge-Netz). Antwort ist sofort da, das
Ergebnis wird per GET /api/onvif/scan/status abgeholt.

</details>

### `GET /api/onvif/scan/status`

Fortschritt/Ergebnis des Scans (Polling für das Panel).

### `POST /api/onvif/verify`

RTSP-URL echt prüfen (ffprobe) — vor dem Übernehmen.

<details><summary>Details</summary>

Body: {"rtsp_url": "..."}. Verhindert die .61-Falle: ONVIF gut, RTSP stumm.

</details>

### `GET /api/onvif/devices`

Zuletzt gefundene Geräte aus dem Cache.

### `POST /api/onvif/adopt`

Gefundenes Gerät als Kamera in den Nachbau übernehmen.

<details><summary>Details</summary>

Body: {"ip": "...", "port": 8899, "name": "...", "username": "...", "password": "...", "rtsp_url": "..."}
Wenn rtsp_url fehlt und Credentials da sind, wird sie per ONVIF geholt.

</details>

## Speicherverwaltung

### `GET /api/storage/policy`

Storage Policy Get

### `POST /api/storage/policy`

Storage Policy Set

### `GET /api/storage/usage`

Storage Usage

### `POST /api/storage/cleanup`

Jetzt aufräumen = harter Löschlauf (23.11., Mike): alle UNGESCHÜTZTEN

<details><summary>Details</summary>

Aufnahmen + Buffer-Segments weg. Der Policy-basierte Cleanup läuft
automatisch (alle check_interval_s); der Button soll voll räumen.
Geschützte Events (LOCK) bleiben immer.

</details>

### `GET /api/storage/events`

Storage Events

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `limit` | query | `integer` |  | Default: `50` |

### `POST /api/storage/events/{cam_id}/{event_id}/lock`

Storage Event Lock

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `event_id` | path | `string` | ✅ | – |

### `DELETE /api/storage/events/{cam_id}/{event_id}/lock`

Storage Event Unlock

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `event_id` | path | `string` | ✅ | – |

## Config & Backup

### `GET /api/config/export`

Export als JSON-Datei-Download.

<details><summary>Details</summary>

?scrub=true → Credentials redigiert (zum Weitergeben/Teilen).
Standard: vollständiges Backup inklusive Credential-Dateien.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `scrub` | query | `boolean` |  | Default: `False` |

### `POST /api/config/import`

Config-Paket importieren (RESTORE aus dem Export).

<details><summary>Details</summary>

Body: JSON-Export (vom Export-Endpoint, NICHT der redigierte).
Der App-Prozess wird danach sauber neu gestartet: alle Manager
stoppen (MJPEG/KI/Motion/Recorder/Audio — inkl. ffmpeg-Kinder),
dann Exit → Prozess-Manager zieht auf:
  * Standalone-Container: Entry-point wartet auf uvicorn, beendet
    sich → `restart: unless-stopped` startet den Container neu.
  * Host-Dev (start.sh): start.sh killt neu / Supervisor delegiert.
Ein frischer Prozess liest die neue Konfiguration vollständig —
das ist der einzige ehrliche Weg, das Paket in ALLE Manager zu
kriegen (Camera/Yolo/Motion/Recorder/Storage/Reachability).

</details>

## KI-Erkennung

### `GET /api/ki/status`

Ki Status

### `GET /api/ki/classes`

Ki Classes

### `POST /api/cameras/{cam_id}/ki/config`

KI-Einstellungen einer Kamera speichern (6.12., Mikes Auftrag).

<details><summary>Details</summary>

Pro Kamera persistiert (config.json) UND im laufenden Detektor
nachgezogen — eine Änderung im Panel gilt sofort und überlebt den
Neustart. Vorher gab es keinen Weg: Einstellungen lebten nur im
RAM von YoloManager und waren beim nächsten Start weg.

Teil-Payloads ok: nur die geschickten Felder ändern sich.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ki/start`

Ki Start

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ki/stop`

Ki Stop

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/ki/status`

Ki Cam Status

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/ki/events`

Ki Events

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | query | `any` |  | – |
| `limit` | query | `integer` |  | Default: `50` |

### `GET /api/cameras/{cam_id}/ki/last`

Letzte Erkennung aus dem KI-Loop (für Overlay-Polling).

<details><summary>Details</summary>

Kein eigenes FFmpeg nötig — der laufende KI-Loop liefert den Stand.
404 wenn KI für diese Kamera nicht läuft oder noch nichts erkannt wurde.

</details>

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ki/detect`

Einmal-Erkennung auf einem frischen Frame der Kamera.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

## PTZ

### `GET /api/cameras/{cam_id}/ptz/capabilities`

PTZ-Fähigkeiten: unterstützt? Node, Presets, Home.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ptz/move`

Dauerbewegung: {pan, tilt, zoom} je -1..1; fehlend = 0.

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ptz/stop`

Ptz Stop

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ptz/home`

Ptz Home

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `GET /api/cameras/{cam_id}/ptz/presets`

Ptz Presets

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ptz/goto/{token}`

Ptz Goto

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
| `token` | path | `string` | ✅ | – |

### `POST /api/cameras/{cam_id}/ptz/set-preset`

Ptz Set Preset

| Parameter | Ort | Typ | Pflicht | Beschreibung |
|---|---|---|---|---|
| `cam_id` | path | `string` | ✅ | – |
