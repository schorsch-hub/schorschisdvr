# Shinobi → SchorschisDVR Feature-Recherche

**Quelle:** AgentZero (A0) — document_query über `github.com/dcondomitti/shinobi` + `shinobi.video`
**Ziel-System:** SchorschisDVR
**Status:** Nur Recherche — kein Code

---

## Was es ist

Shinobi = **Open-Source-CCTV / Video-Management-Lösung in Node.js**.
Unterstützt IP- und USB-Kameras, „über 6.000 Geräte". Wird als
**Shinobi Pro** vermarktet: „The Next Generation in Open-Source Video
Management Software". Anwendungsfälle: Baby-Monitor → Baustelle → Laden-DVR.

Core-Developer beschreibt Shinobi als **„a thin shell around FFmpeg"** —
direkter FFmpeg-Einsatz statt Abstraktions-Layer.

## Kern-Features

| Feature | Details |
|---|---|
| Streaming | WebSocket, HLS (inkl. Audio), MJPEG |
| Browser-Limits umgehen | Base64-Stream-Typ + JPEG-Modus (Bandbreite sparen) |
| Aufnahme | IP- und lokale Kameras, **WebM/MP4** mit optionalem Audio |
| Prozess-Modell | **Ein Prozess pro Kamera** (Aufnahme + Streaming zusammen) |
| Motion-Detection | Regions-basiert (ZoneMinder-ähnlich), Motion-Gauge pro Monitor, Timeline |
| Push-Events | Fertige Videos erscheinen ohne Refresh im Dashboard |
| „No motion"-Notifications | Meldung bei Bewegungsmangel |
| Multi-Account | Sub-Accounts mit granular Rechten + **eigene API-Keys** |
| Cron-Filter | Zeitsteuerung auf Master-Account-Basis |
| Dashboard | Google Material Design Lite, jQuery, Bootstrap |
| FFprobe-GUI | Eingebauter Stream-Analyzer |
| Monitor-Gruppen | Gruppierung von Kameras |
| Snapshots | Direkt aus Streams via cgi-bin |
| Low-Bandwidth-Modus | JPEG-Modus für schmalbandige Verbindungen |
| Time-Lapse-Viewer | Eigene Zeitraffer-Ansicht |
| 2FA | Zwei-Faktor-Authentifizierung |
| Kamera-Steuerung | PTZ / Kamerasteuerung direkt aus der UI |

## Architektur

- **Runtime:** Node.js
- **Prozess-Modell:** Ein separater Node-Prozess pro Kamera — übernimmt
  gleichzeitig Recording und Streaming (Isolation vs. Overhead)
- **Docker:** ❌ **Nicht offiziell unterstützt** — Docker-Files in
  master/dev sind community-maintained
- **Datenbank-Schicht:** im Auszug nicht beschrieben (weder bestätigt
  noch ausgeschlossen)

## Kamera-Protokolle / Streaming

- **Delivery (explizit):** WebSocket, HLS (mit Audio), MJPEG
- **Bandbreite-Optimierung:** Base64-Stream-Typ, JPEG-Modus
- **IP- und USB-Kameras:** beide, „über 6.000 Geräte"

## Aufnahme

- WebM/MP4-Output mit optionalem Audio
- Region-Motion-Detection + Timeline
- „No motion"-Notifications
- **Konkrete Retention-Policies / Codec-Parameter im Auszug nicht spezifiziert**

## ⚠️ Nicht durch Quellen belegt (bewusst markiert)

- **RTSP / ONVIF:** im Auszug nicht explizit genannt (weder bestätigt noch ausgeschlossen)
- **Home Assistant / MQTT / Webhooks:** nicht erwähnt
- **Storage-Retention-Policies:** nicht spezifiziert
- **Video-Codecs:** nur Container WebM/MP4 genannt
- **AI / Objekterkennung:** ❌ **Keine** im Dokument — nur klassische
  Region-Motion-Detection. Keine neuronalen Netze, keine Objekt-Klassifikation.

## Systemanforderungen (sehr niedrig)

- Plattformen (Doku): Ubuntu 17.04/17.10, CentOS 7, macOS 10.7+
- Erfordert `root`
- Community-Belege: **16 Kameras @ 1080p/15fps auf Pentium E5500 (3 GB
  RAM)**; 16 FHD-Cams @ ~10fps auf Pentium (~2009) mit Load < 1.5

---

## Relevanz für SchorschisDVR — was A0 als interessant markiert hat

1. **Ein Prozess pro Kamera** statt zentraler Pipeline — Isolation vs.
   Overhead. (Wir: ein Python-Prozess, per-Kamera-Threads + MediaMTX-Proxy.)
2. **„Thin shell around FFmpeg"** — direkter FFmpeg-Einsatz statt
   Abstraktions-Layer; passt zu unserem MediaMTX-/FFmpeg-Ansatz.
3. **WebSocket/HLS/MJPEG-Triple-Streaming** für verschiedene Client-Fähigkeiten
   (wir haben MJPEG; HLS/WebRTC sind bewusst beim MediaMTX-Cleanup raus).
4. **Sub-Accounts + API-Keys pro Account** — Multi-Tenancy-Muster.
5. **Low-Bandwidth-JPEG-Modus** — für schwache Verbindungen (relevant
   für den mobilen Garten-PC).

**Wichtigster Unterschied zu Frigate:** Shinobi hat **keine
KI-Objekterkennung** — nur klassische Motion-Detection. Als
Detection-Vorbild nur eingeschränkt nützlich, aber als
**Recording/Streaming-Schicht** eine saubere Referenz.

---

## Quellen

- `github.com/dcondomitti/shinobi` (README/Docs, 27 chunks)
- `shinobi.video` (6 chunks)
- Recherche-Tool: A0 `document_query` (18.12., ~03:5x)
