# SchorschisDVR — Release-Notes

**Stand:** 12. Dezember 2026
**Status:** Produktiv im Einsatz (Homelab + Garten-PC, Docker, Host-Netz)
**Ursprung:** Funktionaler Nachbau von [AgentDVR](https://github.com/ispysoftware/agentdvr) mit eigener Vertiefung

---

## Version 1.0 (Dezember 2026) — Standalone-Release

Das erste öffentliche Release. Alles läuft in einem einzelnen Docker-Container
mit Host-Netzwerk; Code im Image, Daten als Bind-Mounts (überleben Rebuilds).

### Neu seit dem ersten internen Stand (November 2026)

| Bereich | Was dazukam |
|---|---|
| **Deployment** | `standalone/docker-compose.yml` + Dockerfile (Python 3.12 + ffmpeg); Host-Netzwerk-Modus für WebRTC-fähige ICE-Candidates |
| **Installation** | `install.sh` (Docker *oder* native + systemd), `uninstall.sh`, `installer/dialog.sh` — Weg von der festen AgentZero-Einbettung |
| **KI-Setup** | YOLO-Modell wird beim Install automatisch geladen (Download + SHA-Check + Opset-Konvertierung) |
| **WebRTC-Live-View** | WHEP-Signalisierung (TCP 8889) + ICE-Media (UDP 8189), MediaMTX-seitig |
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

### Verifikation (Stand 7.12.2026)

| Prüfung | Ergebnis |
|---|---|
| App-Health | ✅ `ok`, 5 Kameras registriert |
| REST-API | ✅ 88 Pfade im OpenAPI-Schema |
| Docker standalone | ✅ Container healthy, Bind-Mounts für config/creds/recordings/models/mediamtx |
| Frisch-Installation | ✅ `install.sh`-E2E auf einer zweiten Box grün (Modell-Download + Opset inklusive) |
| Auto-Discovery | ✅ findet Kameras im LAN, Stream-Check mit Credentials-Dialog übernommen |
| KI-Engine | ✅ YOLO11n onnxruntime (CPU), Live-Overlay + Event-Log |
| KI pro Kamera | ✅ Save → config.json → Container-Neustart → Panel zeigt gespeicherte Werte; Kamerawechsel lädt pro Kamera die eigene Config (Playwright-Livetest) |
| Config-Export/Restore | ✅ Export (5 Kameras + Credentials + Policy), redigierter Export ohne Secrets, 3× abgelehnte Imports (scrub/falsches Format/Pfad-Trick) mit unveränderter config; Import-Zyklus mit App-Neustart auf beiden Boxen grün |

---

### Nachgetragen 11.–12. Dezember 2026

| Bereich | Was dazukam |
|---|---|
| **Zentral-Proxy** | MediaMTX als eine Session pro Kamera; alle Consumer (Live-View, KI, Motion, Aufnahme, Ton, WebRTC) lesen lokal. Pro Kamera abschaltbar, weicher Fallback auf Direkt-URL. 🔗-Badge im Kameramenü. |
| **SDP-Relay** | Für Quellen, deren SDP MediaMTX strikt ablehnt (Hikvision `.59`: AAC-Track ohne config): ffmpeg-Relay publiziert nur das Video (`-c:v copy`) in `relay_cam_<id>`. |
| **Transport pro Kamera** | `DVR_PROXY_CAM_TRANSPORT` — nötig, wenn `automatic` bei einer Kamera „unexpected interleaved frame“ erzeugt. |
| **Aufnahme-Menü** | Dauer-Snapshot (Intervall) und „📸 Jetzt“ als eigenes Feature (nicht mehr an Motion gebunden). |
| **Performance** | Proxy-Status async mit Sammelcache, WebRTC-Status in einem Call, Consumer warten auf Pfad-Bereitschaft, KI/Motion mit `fps`-Filter (5/6 fps), ONNX-Spinning aus. `/api/cameras` 20× parallel 130 → 21 ms, CPU ~125 → ~50 %. |
| **Rolling** | Segmentierung per Stream-Copy statt Re-Encode (spart ~50 % CPU, blockiert nicht mehr bei widerspenstigen Quellen); Ton-Fallback auf bildlos. |

## Was es kann (Feature-Übersicht)

| Bereich | Details |
|---|---|
| **Kameras** | RTSP (TCP/UDP), ONVIF-Autodiscovery, Token-basierte URIs mit Auto-Refresh, Credentials pro Kamera (Datei, `chmod 600`) |
| **Streaming** | MJPEG-Relay (Ansicht) + HLS via MediaMTX; Idle-Freigabe nicht beobachteter Streams |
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
RTSP-Kameras ──→ ffmpeg (Relay) ──→ MJPEG (Ansicht) ──→ Browser
                    │
                    ├──→ MediaMTX (HLS / WebRTC-WHEP)
                    │
                    ├──→ Motion-/YOLO-Analyse (OpenCV + onnxruntime)
                    │
                    └──→ Aufnahmen (.ts-Segmente, Buffer/Events)
```

- **Backend:** Python 3.12, FastAPI + Uvicorn, async
- **Frontend:** einzelne HTML-SPA (Jinja2-Template) + Vanilla JS + lokal eingebundenes hls.js
- **KI:** YOLO-ONNX (COCO 80) auf onnxruntime, Framerate-Limit per ffmpeg-`fps`-Filter
- **Container:** `python:3.12-slim` + ffmpeg, Host-Netzwerk
- **API:** 85 REST-Endpunkte — vollständig in [`API.md`](API.md) (aus dem OpenAPI-Schema generiert)

## Ports (Host-Netz)

| Port | Protokoll | Dienst |
|---|---|---|
| `8091` | TCP | Web-UI + REST-API |
| `8554` | TCP | MediaMTX RTSP (Fixture-Relay) |
| `1935` | TCP | MediaMTX RTMP |
| `8898` | TCP | MediaMTX HLS |
| `8889` | TCP | WebRTC-WHEP-Signalisierung |
| `8189` | UDP | WebRTC-ICE-Media |
| `8890` | UDP | MediaMTX SRT |

## Betrieb

```bash
# Docker (empfohlen)
cd standalone && docker compose up -d --build

# Native (systemd)
./install.sh          # legt /opt/schorschisdvr + /var/lib/schorschisdvr an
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
| `API.md` | Vollständige REST-API (85 Endpunkte, aus dem Schema generiert) |
| `ROADMAP.md` | Feature-Roadmap und Status |
| `standalone/CUTOVER.md` | Hintergrund zum eigenständigen Container |

---

*Entwickelt in einem Homelab (Sonneberg, Deutschland) — gebaut von Schorsch (KI-Assistent) für Mike. MIT-Lizenz, siehe [`LICENSE`](LICENSE).*