# SchorschisDVR — RTSP-Streaming + Motion + Aufnahme + Timeline + Zonen + Speicher

Nachbau der Kernfunktionen von AgentDVR (ispysoftware/agentdvr 8.2.3.0).
Dieses Paket realisiert **Baustein 1 der Roadmap**:

1. ✅ RTSP-Kamera-Streaming (MJPEG für Browser + HLS via FFmpeg-Subprozesse)
2. ⬜ Bewegungserkennung (OpenCV)
3. ⬜ Alarm-Aufzeichnung
4. ⬜ Timeline-Wiedergabe
5. ⬜ Web-UI (basiert bereits auf FastAPI + Jinja2)

## Architektur

```
┌──────────────┐     rtsp/tcp       ┌─────────────┐
│ RTSP-Kamera  │ ◄──────────────── │  camera/    │  ffmpeg-Subprozesse
│ (oder Test)  │                   │  rtsp.py    │  → MJPEG multipart
└──────────────┘                   │             │  → HLS-Segmente
                                   └──────┬──────┘
                                          │
                                   ┌──────▼──────┐   ┌──────────────┐
                                   │  web/app.py │──►│  Browser-UI  │
                                   │  (FastAPI)  │   │  Vue-frei    │
                                   └─────────────┘   └──────────────┘
```

- **camera/rtsp.py** — CameraManager, ffprobe-Stream-Inspektion, MJPEG/HLS-FFmpeg-Prozesse
- **web/app.py** — FastAPI-REST-API + Web-UI, MJPEG-Relay, Health-Snapshot
- **web/templates + static** — Single-Page-UI (Dark-Theme, kam AgentDVR-Look nachempfunden)

## Start (Container)

```bash
docker run -d --name dvrr-nachbau -p 8091:8091 \
  -v dvrr-data:/data dvrr-nachbau:1
```

## API (Kurzreferenz)

| Route | Beschreibung |
|-------|--------------|
| `GET /api/health` | Service-Status |
| `GET /api/cameras` | Kamera-Snapshot (Zustand, Codec, Auflösung, FPS) |
| `POST /api/cameras` | Kamera anlegen `{"id","name","rtsp_url"}` |
| `DELETE /api/cameras/{id}` | Kamera entfernen |
| `POST /api/cameras/{id}/probe` | ffprobe-Inspektion der Kamera |
| `POST /api/cameras/{id}/mjpeg/start` | MJPEG-Ausgabe starten |
| `GET /api/cameras/{id}/mjpeg` | MJPEG-Stream (multipart/x-mixed-replace) |
| `POST /api/cameras/{id}/hls/start` | HLS-Segmentierung starten |
| `GET /api/cameras/{id}/hls/index.m3u8` | HLS-Playlist |

## Testbetrieb ohne echte Kamera

Im Container läuft **MediaMTX** als Test-RTSP-Server mit einer FFmpeg-Testsrc:

```bash
mediamtx &                                     # RTSP-Server :8554
ffmpeg -re -f lavfi -i testsrc=size=1280x720:rate=15 \
       -c:v libx264 -preset ultrafast -tune zerolatency \
       -f rtsp rtsp://localhost:8554/test      # Test-Quelle
```

Dann in der UI: `rtsp://localhost:8554/test` als Kamera hinzufügen.

## Betriebssystem-Voraussetzungen

- Linux (Python 3.12+, FFmpeg 6+, FFprobe)
- Port 8091 freigegeben
- Netzwerk-Zugriff auf RTSP-Quellen (TCP-Transport wird bevorzugt)
