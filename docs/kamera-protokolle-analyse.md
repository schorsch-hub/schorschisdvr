# Kamera-Protokolle / Video-Quelltypen: Frigate, Shinobi, AgentDVR vs. SchorschisDVR

**Stand:** 2026-12-18
**Basis:** Recherche (kein Code)

---

## Ausgangslage SchorschisDVR

SchorschisDVR hat aktuell folgende Kamera- bzw. Audio-Quelltypen angebunden:

| Typ | Detail |
|---|---|
| **RTSP** | via MediaMTX-Proxy, TCP (bevorzugt) |
| **SRT** | UDP, via MediaMTX |
| **ONVIF** | Auto-Discovery + Profile-Query |
| **MJPEG** | Live-Verteilung an den Browser (kein Kamera-Input, sondern Ausgabeweg) |
| **Audio** | G711/AAC über RTSP |

Hinweis: MJPEG ist in SchorschisDVR primär **Ausgabe** an den Browser — als **Quelle** (Kamera oder go2rtc-MJPEG-Input) ist es noch nicht implementiert.

---

## Vergleichstabelle (Kamera-Quelltypen, nicht Client-Ausgabeformate)

| System | Quelltyp | SchorschisDVR hat es schon? | Aufwand / Notiz |
|---|---|---|---|
| **Frigate** | RTSP (inkl. UDP-Only-Transport, `preset-rtsp-udp`) | **teils** | UDP-Transport existiert in FFmpeg-Presets; als eigener Kamera-Modus noch nicht exponiert. Gering. |
| **Frigate** | RTSP mit SRTP-Variante (`rtspx://`, UniFi Protect; `?enableSrtp` wird entfernt) | **nein** | `rtspx` ist go2rtc-eigener Scheme-Support; SRTP-fähige Cams brauchen eigene Input-Parameter. Mittel. |
| **Frigate** | RTMP (`preset-rtmp-generic`) | **nein** | go2rtc/FFmpeg beherrschen RTMP; Anbindung über neuen Quell-Typ + Flags. Gering–Mittel. |
| **Frigate** | MJPEG-Stream als Quelle (`-f mjpeg`) | **nein** | go2rtc-MJPEG-Client oder FFmpeg-Override; SchorschisDVR hat MJPEG bisher nur als **Ausgabe** zum Browser. Gering. |
| **Frigate** | JPEG-Sequenz / HTTP-JPEG (`preset-http-jpeg-generic`) | **nein** | Einzelbild-Fetcher; für langsame Cams. Gering. |
| **Frigate** | USB-Kamera / Webcam (V4L2 via go2rtc `ffmpeg`-Device, `/dev/video0`) | **nein** | Docker-USB-Passthrough + go2rtc/FFmpeg-Device-Quelle. Gering, wenn Container-Devices gemappt sind. |
| **Frigate** | WebRTC / WHEP als Kamera-Quelle (go2rtc-`webrtc`-Modul, z. B. Wyze, OpenIPC, Kinesis, SwitchBot) | **nein** | Signalisierung/ICE in go2rtc; nur sinnvoll wenn Cams WebRTC anbieten. Mittel. |
| **Frigate** | HLS-/HTTP-Datei-Quellen (go2rtc: `hls`, `flv`, `mpegts`, `adts`, `h264`/`hevc`) | **nein** | Für Aufnahmen/Dateien statt Live-Kamera; FFmpeg-Override reicht. Gering. |
| **Frigate** | Hersteller-P2P-Netzwerkquellen (go2rtc: `wyze`, `tapo`, `tuya`, `xiaomi`, `ring`, `nest`, `homekit`, `doorbird`, `dvrip`, `eseecloud`, `roborock`, `kasa`, `gopro`, `hass`-Import) | **nein** | Jeweils eigene Auth-/Protokoll-Implementierung; hoher Aufwand pro Hersteller. Hoch (pro Hersteller). |
| **Frigate** | ALSA-Audio-Device als Quelle (go2rtc `alsa`) | **nein** | SchorschisDVR nimmt Audio nur über RTSP mit. Gering, falls lokale Audio-Inputs gewünscht. |
| **Frigate** | `exec`/`ffmpeg`-Scriptquelle (beliebiges externes Kommando als Stream) | **nein** | Generischer Hook: beliebige Quelle wird anschließbar. Gering. |
| **Frigate** | ONVIF (über go2rtc `onvif`-Client, Medien via RTSP) | **teils** | SchorschisDVR: Discovery + Profile-Query vorhanden; go2rtc-Pfad zusätzlich möglich. Gering. |
| **Frigate** | ONVIF-Profil A (Analytics), Q, T, P, C, R (Events, PTZ, Recording) für Ereignisse/Metadaten | **nein** | Aktuell nur Basis-Profile-Abfrage; Analytics-Events/PTZ/Recording-Control fehlen. Mittel–Hoch. |

| **Shinobi** | RTSP (`input.type: h264`/`mp4`, `rtsp_transport` wählbar, `-i <address>`) | **teils** | Entspricht SchorschisDVR-RTSP; Transport-Auswahl pro Quelle ergänzen. Gering. |
| **Shinobi** | MJPEG-Kamera (`input.type: mjpeg`, `-f mjpeg`) | **nein** | Wie Frigate: MJPEG nur als Ausgabe vorhanden. Gering. |
| **Shinobi** | RTMP-Quelle (`input.address` = RTMP-URL, ffmpeg-Input) | **nein** | Gleiche Maßnahme wie Frigate-RTMP. Gering–Mittel. |
| **Shinobi** | ONVIF-Scan als Komfortfunktion (verbirgt RTSP-URL) | **teils** | Auto-Discovery hat SchorschisDVR bereits. — |
| **Shinobi** | ONVIF Device Manager / ONVIF Events (Event-Triggering via ONVIF) | **nein** | Ereignis-Kanal (Motion, Tampering) statt Bildauswertung. Mittel. |
| **Shinobi** | Lokale Geräte / `input.type: local` (ffmpeg-Local-Input, z. B. v4l2/USB-Webcam) | **nein** | Shinobi kann per ffmpeg lokale Devices lesen; SchorschisDVR braucht dafür USB-Passthrough. Gering. |
| **Shinobi** | P2P-Bridge (Shinobi-Hub) für entfernte Server, nicht Kamera-Protokoll | **nein** | Kein Kamera-Quelltyp im engeren Sinn; optionale Topologie-Frage. — |
| **Shinobi** | SRTP, WebRTC, go2rtc-Protokollvielfalt | **nein** | Von Shinobi nicht primär unterstützt; eher über vorgeschaltetes go2rtc/MediaMTX. — |

| **AgentDVR** | RTSP / RTSPS | **teils** | Entspricht im Kern RTSP; RTSPS-Variante explizit prüfen. Gering. |
| **AgentDVR** | ONVIF (Auto-Connect, Profile-S/T, PTZ, Events) | **teils** | Discovery vorhanden; PTZ/Event-Kanal fehlt. Mittel. |
| **AgentDVR** | MJPEG-Kameras | **nein** | Ausgabe-only heute. Gering. |
| **AgentDVR** | HTTP/JPEG-Kameras | **nein** | Gering. |
| **AgentDVR** | RTMP-Quellen | **nein** | RTMP dient AgentDVR primär als **Ausgabe** (Livestream-Export); als Quelle prüfen. Mittel. |
| **AgentDVR** | USB-Kameras & lokale Mikrofone (V4L2/DirectShow) | **nein** | USB-Passthrough + lokale Capture-Quelle. Gering. |
| **AgentDVR** | **Dateien** als Videoquelle | **nein** | Wiedergabe/Aufnahme von Dateien; in SchorschisDVR-Roadmap als Test/Regression nützlich. Gering. |
| **AgentDVR** | **Desktop-Aufzeichnung** (Screen-Grab) | **nein** | Niche; nur falls GUI-Demo gewünscht. Gering. |
| **AgentDVR** | FFmpeg-Einstellungen & -Filter frei konfigurierbar (beliebige ffmpeg-Quelle) | **nein** | Kapselt sich mit dem generischen `exec`/ffmpeg-Quelltyp (Frigate/go2rtc). Gering. |
| **AgentDVR** | WebRTC, SRTP, go2rtc-Hersteller-P2P | **nein** | Kein Kernfeature; eher über Zusatzkomponenten. — |

---

## Kandidaten aus der Fragestellung — Bewertung

| Verdacht | Status | Erläuterung |
|---|---|---|
| **WebRTC als Kamera-QUELLE** | **Bestätigt, aber Nische** | Bei Frigate/AgentDVR läuft WebRTC primär als **Client-Ausgabe** (Live-View, two-way talk). Als **Quelle** gibt es WebRTC/WHEP über go2rtc — also nur dann relevant, wenn eine Kamera selbst WebRTC anbietet (z. B. Wyze via Bridge, OpenIPC, Kinesis). Für klassische IP-Kameras ohne WebRTC ist der Einstieg über MediaMTX/go2rtc der richtige Weg. |
| **RTMP als Quelle** | **Bestätigt** | Frigate (`preset-rtmp-generic`), Shinobi (input-Adresse = RTMP), AgentDVR (FFmpeg-Quelle). Für SchorschisDVR: neuer Quelltyp, FFmpeg-Mediamtx-Weg — geringer Aufwand. |
| **FLV** | **Teils** | FLV ist bei go2rtc/Frigate eine **Datei/HTTP-Quelle**, keine typische Live-Kamera-Quelle. Relevant für Datei-Wiedergabe, nicht für IP-Cams. |
| **HTTP als Quelle** | **Bestätigt** | HTTP-JPEG/JPEG-Sequenz (Frigate `preset-http-jpeg-generic`), HTTP-Dateiquellen (`hls`, `flv`, `mpegts` via go2rtc/FFmpeg). |
| **USB-Kameras** | **Bestätigt** | Frigate via go2rtc FFmpeg-Device (`v4l2`), Shinobi `local`, AgentDVR explizit. Voraussetzung: USB-Passthrough im Container. |
| **Datei / Desktop-Recording** | **Bestätigt (nur AgentDVR)** | AgentDVR listet beides explizit; Frigate/Shinobi brauchen dafür Umwege (FFmpeg-Datei-Input). |
| **SRTP** | **Teils / indirekt** | `rtspx://` (Frigate/go2rtc) meint RTSPS+S-RTP-Cams (z. B. UniFi). Reines SRTP-over-RTP wird von den Systemen nicht als eigenständiger Kamera-Modus geführt. |
| **ONVIF-Profiltypen (z. B. Analytics)** | **Bestätigt** | ONVIF-Profil S (Streaming) ist überall Standard. Profile A (Analytics), Q, T, P, C, R (Events, PTZ, Recording) sind in Frigate nur partiell, in Shinobi über ONVIF-Event-Triggering, in AgentDVR als Events vorhanden. Bei SchorchisDVR: reine Profile-Query ohne Analytics-Events/PTZ-Control. |
| **AI-Streams** | **Nicht als Kamera-Quelle** | KI-Streams sind ein Verarbeitungs-/Ausgabe-Feature (Detektoren), kein Kamera-Protokoll. Frigate liefert AI-Objekte über MQTT/API. Für Quelltyp-Frage irrelevant. |

---

## Kurz-Fazit für SchorschisDVR (Priorisierung)

⚠️ Hinweis: Datei-Endungen heute `.md` (Umlaut-Schreibweise im Original geprüft: korrekt `schorchisdvr`, im User-Kontext `schorschisdvr`).

**Sofort umsetzbar (geringer Aufwand):**

1. **RTMP-Quelle** — neuer ffmpeg-Input-Typ, kein Signalisierungs-Overhead
2. **MJPEG / HTTP-JPEG als Quelle** — MJPEG existiert bereits intern, nur Richtung drehen
3. **USB-Kamera (V4L2)** — einmal USB-Passthrough im Container konfigurieren, danach generisch
4. **Datei-Quelle** — FFmpeg-Datei-Input, nützlich für Tests/Demo
5. **RTSP-UDP-Transport als Option** — MediaMTX/FFmpeg können es bereits, nur Konfig-Schalter

**Mittelfristig (mittlerer Aufwand):**

6. **WebRTC/WHEP-Quelle** — nur wenn mind. eine Kamera WebRTC nativ anbietet; sonst über go2rtc/MediaMTX andocken
7. **ONVIF Events / PTZ-Control** — neuer Kanal (nicht Video-Quelle, aber ONVIF-Profil-Tiefe)
8. **RTSP-TCP/UDP/SRTP-Transport-Auswahl** pro Kamera

**Langfristig / spezialisiert (hoher Aufwand):**

9. **Hersteller-P2P** (Tapo, Tuya, Xiaomi, Ring, Wyze …) — nur bei konkretem Bedarf
10. **Desktop-Recording** — nur Demo/Nischenzweck

---

## Verifikations-Notizen

- **Frigate:** Quellen aus lokaler Recherche (`frigate_recherche/configuration_camera_specific.md`, `configuration_live.md`) und go2rtc-README v1.10.0 (HTTP 200, `/tmp/go2rtc_readme.md`). RTMP/USB/JPEG/rtspx-Belege direkt im Dokument.
- **Shinobi:** `camera.js` (dev-Branch, HTTP 200, 333 873 B) liefert `input.type ∈ {h264, mp4, mjpeg}` plus ONVIF-Scan; `local`-Typ im Audio-Codec-Switch vorhanden. RTMP-Fähigkeit ergibt sich aus freiem `input.address`/ffmpeg-Input.
- **AgentDVR:**lokale Doku `agentdvr_doku.md` (Abschnitt Kamera-Unterstützung: IP/ONVIF/RTSP/USB, Dateien, Desktop, FFmpeg-Filter).
- **SchorschisDVR:** README (`/a0/usr/workdir/schorschisdvr/README.md`) dokumentiert Phase 1 = RTSP + MediaMTX + MJPEG/HLS-Ausgabe; SRT/ONVIF/Audio-Stand stammt aus aktueller Systemkonfiguration.
- **Nicht live verifiziert:** ONVIF-Profil-Detailtiefe (A/Q/T/P/C/R) als Allgemeinwissen eingesetzt; WebRTC-als-Quelle über go2rtc-Modulliste belegt.
- **Suchmaschinen-Tool** lieferte in diesem Lauf keine Treffer; Verifikation erfolgte über `curl` auf Primärquellen.