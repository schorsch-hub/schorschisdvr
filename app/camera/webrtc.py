"""WebRTC-Relay (1.12.): Kamera → MediaMTX → WHEP für Browser-WebRTC.

Warum dieses Modul
------------------
Die UI liefert Kameras per MJPEG (latenzarm, aber 1 Stream pro Client und
schwer komprimiert) oder per HLS (mehrere Minuten Latenz). WebRTC ist der
dritte Weg: <1 s Latenz, H264, ein Upstream pro Kamera (fan-out macht
MediaMTX). Bewiesen am 30./1.12. im Garten-Deployment (Pangolin-VPN, 4G):

  Echte Garten-Cam (H265!) → ffmpeg-Transcode → MediaMTX-Pfad
  → WHEP (<öffentliche-VPN-IP>:8889) → ICE/UDP 8189 → aiortc-Client: 35 Frames.

Architektur (bewussten Entscheidungen, nicht Zufall)
----------------------------------------------------
* **Relay = ffmpeg-Subprozess** (wie MJPEG/HLS in rtsp.py): dekodiert die
  Kamera-RTSP-URL und publishd per RTSP in einen MediaMTX-Pfad. KEIN Python-
  Decoding, KEIN eigener WebRTC-Stack im Container.
* **Immer transkodieren (auch H264-Quellen)**: v1-Entscheidung. Die
  Garten-Cam ist H265 (Browser dekodiert H265 NICHT → Transcode zwingend).
  H264-Quellen durchzukopieren (`-c:v copy`) sparte CPU, wäre aber pro
  Kamera-Profile/Level fallweise und ungetestet — bei 1–2 Kameras auf dem
  OptiPlex kostet die Transkodierung ~1 Kern und ist dafür generisch
  verlässlich. Optimierung für später (siehe ROADMAP).
* **Pfade DYNAMISCH per MediaMTX-API** (`/v3/config/paths/add|delete`):
  kein Config-Edit + mediamtx-Restart pro Kamera. Lokal bewiesen (1.12.):
  add → 200, Pfad erscheint, delete → 200. MediaMTX v1.12.3 kennt KEINEN
  Catch-All-Path ({} und Regex werden beim Laden verworfen — validiert
  gegen das Binary), daher ein Pfad pro Kamera.
* **Idle-Logik wie MJPEG**: ohne WebRTC-Reader (nreaders=0) wird das Relay
  nach 45 s freigegeben, der Pfad bleibt (leer). Sonst würde eine
  vergessene Kamera 24/7 transkodieren.
* **WHEP-Signaling über den App-Proxy** (`/api/webrtc/{cam}/whep`): die UI
  läuft auf HTTPS (Pangolin/SSO) — ein direktes `http://host:8889/whep`
  wäre Mixed Content und wäre blockiert. Medien (ICE/RTP/DTLS) laufen
  NICHT über den Proxy, sondern direkt zu den ICE-Candidates, die
  MediaMTX offeriert (LAN-IP + webrtcAdditionalHosts = VPN-Egress-IP).

MediaMTX-Voraussetzungen (im host-Netz, siehe Compose-Kommentar):
  * Binary läuft (testsrc.sh start, Entry-Point)
  * Config: api: true + apiAddress: 127.0.0.1:9997 (app/mediamtx.yml)
  * webrtcAdditionalHosts: [VPN-Egress-IP] (gibt's nur bei Remote-Deployment)
"""

import asyncio
import json
import logging
import os
import time
import urllib.error
import urllib.request

from camera.rtsp import (
    _ffmpeg_path,
    probe_stream,   # Auto-Probe vor Relay-Start (2.12.)
    rtsp_args,
    rtsp_url_with_creds,
)

logger = logging.getLogger("webrtc")


# Proxy-Resolver (Stufe 2, 11.12.): app.py hängt hier die zentrale
# Consumer-Auflösung ein. Default = Direkt-Kamera (standalone-fähig).
def consumer_url(cam, background: bool = False) -> str:
    from camera.rtsp import rtsp_url_with_creds, resolve_background_url
    return resolve_background_url(cam) if background \
        else rtsp_url_with_creds(cam)


def consumer_args(cam) -> list:
    from camera.rtsp import rtsp_args
    return rtsp_args(cam)


# MediaMTX-API (nur loopback — 127.0.0.1, nie via LAN/VPN erreichbar).
# Ports konfigurierbar (12.12.) — zweite Instanz auf derselben Box / andere Hosts.
MMTX_API_PORT = os.environ.get("DVR_MMTX_API_PORT", "9997")
MMTX_RTSP_PORT = os.environ.get("DVR_MMTX_RTSP_PORT", "8554")
MMTX_WEBRTC_PORT = os.environ.get("DVR_MMTX_WEBRTC_PORT", "8889")
MMTX_API = f"http://127.0.0.1:{MMTX_API_PORT}"
# WHEP-Port (host-Modus: direkt auf dem Host-Port).
MMTX_WHEP = f"http://127.0.0.1:{MMTX_WEBRTC_PORT}"
# Relay-Parameter (bewiesen 1.12. E2E):
RELAY_WIDTH = 1280       # Breite nach Scale (Höhe prop., -2 = gerade)
RELAY_FPS = 15
RELAY_BITRATE = "1200k"  # 4G-Upstream-freundlich (Garten)
RELAY_IDLE_S = 45        # ohne Reader: so lange laufen, dann freigeben
RELAY_MAX_RESTARTS = 4
RELAY_AUDIO_DEFAULT = ""  # "" | "on": Video-only vs. Opus-Audio mit


def _sanitize(cam_id: str) -> str:
    """MediaMTX-Pfad-Name: nur alphanumerisch/._~/-/: erlaubt."""
    return "".join(c if (c.isalnum() or c in "._~/-:") else "_" for c in cam_id)


def path_for(cam_id: str) -> str:
    return f"webrtc_{_sanitize(cam_id)}"


class WebRTCRelay:
    """Ein Kamera-Relay: ffmpeg-Prozess + MediaMTX-Pfad + Idle-Bookkeeping."""

    def __init__(self, cam_id: str):
        self.cam_id = cam_id
        self.path = path_for(cam_id)
        self.process: asyncio.subprocess.Process | None = None
        self.active = False
        self.ready = False
        self.error: str | None = None
        self.started_at: float | None = None
        self.last_reader_at: float | None = None
        self.restart_count = 0
        self.relay_mode: str = "transcode"  # v1: immer transcode
        self.stderr_tail: str = ""
        self._drain_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None


class WebRTCRelayManager:
    """Verwaltet die Relays (max. einer pro Kamera) + die MediaMTX-Pfade."""

    def __init__(self, camera_manager):
        self._cameras = camera_manager
        self.relays: dict[str, WebRTCRelay] = {}
        self.api_ok: bool | None = None  # None = noch nie geprüft

    # ---------- MediaMTX-API (urllib, SYNC — immer in async-to-thread) ----------

    @staticmethod
    def _api(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
        url = MMTX_API + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.status, r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")
        except Exception as e:  # ConnectionRefused etc.
            return -1, repr(e)

    def _api_async(self, method: str, path: str, body: dict | None = None):
        loop = asyncio.get_running_loop()
        return loop.run_in_executor(None, self._api, method, path, body)

    async def mmtx_available(self) -> bool:
        """Ist MediaMTX + API erreichbar? (10-s-TTL)

        Vorher für immer gecacht — ein kurzer Aussetzer machte WebRTC bis
        zum App-Neustart dauerhaft „nicht verfügbar", obwohl MediaMTX
        längst wieder da war. TTL statt für-immer.
        """
        import time as _t
        if (self.api_ok is None
                or _t.time() - getattr(self, "api_ok_at", 0.0) > 10.0):
            status, _ = await self._api_async("GET", "/v3/paths/list")
            self.api_ok = status == 200
            self.api_ok_at = _t.time()
        return self.api_ok

    async def _path_status(self, cam_id: str) -> dict | None:
        """Pfad-Status aus der API (None = kein Pfad/fehler)."""
        status, body = await self._api_async("GET", "/v3/paths/list")
        if status != 200:
            return None
        try:
            for p in json.loads(body).get("items", []):
                if p.get("name") == path_for(cam_id):
                    return p
        except Exception:
            pass
        return None

    async def _ensure_path(self, cam_id: str) -> bool:
        """MediaMTX-Pfad anlegen (idempotent: 'already exists' ignorieren)."""
        st, body = await self._api_async(
            "POST", f"/v3/config/paths/add/{path_for(cam_id)}",
            {"source": "publisher"},
        )
        if st == 200:
            logger.info("MediaMTX-Pfad angelegt: %s", path_for(cam_id))
            return True
        if st == 400 and "exists" in body.lower():
            return True
        logger.error("MediaMTX-Pfad-Fehler (%s): %s", st, body[:120])
        return False

    async def _delete_path(self, cam_id: str) -> None:
        await self._api_async("DELETE", f"/v3/config/paths/delete/{path_for(cam_id)}")

    # ---------- Relay-Start/Stop ----------

    def _relay_cmd(self, cam_id: str) -> list:
        cam = self._cameras.get_camera(cam_id)
        # Codec-Info (29.11./1.12.): 'hevc' → Transcode ZWINGEND (Browser),
        # 'h264' → v1-Entscheidung: gleich transkodieren (siehe Modul-Doku).
        cmd = [
            _ffmpeg_path(), "-hide_banner", "-loglevel", "error",
        ] + consumer_args(cam) + [
            # Stufe 2 (11.12.): Der Relay holt die Vorschau aus dem
            # Zentral-Pfad (kein direkter Kamera-Zugriff mehr) und
            # transkodiert ihn für den Browser in den webrtc_<id>-Pfad.
            "-i", consumer_url(cam),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-tune", "zerolatency",
            "-pix_fmt", "yuv420p",
            "-r", str(RELAY_FPS),
            "-vf", f"scale={RELAY_WIDTH}:-2",
            "-b:v", RELAY_BITRATE,
        ] + self._audio_args(cam) + [
            "-f", "rtsp",
            f"rtsp://127.0.0.1:{MMTX_RTSP_PORT}/{path_for(cam_id)}",
        ]
        return cmd

    def _audio_args(self, cam) -> list:
        """Audio-Argumente fuer den Relay-Command (2.12., Mikes Wunsch).

        Quelle liefert Ton (info.has_audio) → Opus mit. Opus ist der
        WebRTC-Standard und läuft im Browser ohne Transcoding — WAEN
        die Kamera aac/alaw/pcm_alaw liefert, muss ffmpeg re-encoden,
        das deckelt die CPU nicht (separater Kern fuer den Audio-Encoder).

        Ton in DERSELBEN ffmpeg-Pipeline wie das Video = A/V-Sync ist
        automatisch (kein nachtraegliches Matching von Video-Frames und
        separatem Audio-Socket wie im WS-Pfad).

        Quelle ist stumm (oder Audio ausgeschaltet) → -an wie zuvor.
        """
        if not getattr(cam.info, "has_audio", False):
            return ["-an"]
        on = True
        ov = getattr(self, "_audio_override", {}).get(cam.id)
        if ov is not None:
            on = ov
        else:
            cfg = getattr(self, "_audio_cfg", None)
            if cfg is not None:
                try: on = bool(cfg.get("on", True))
                except Exception: on = True
        if not on:
            return ["-an"]
        return ["-c:a", "libopus", "-b:a", "64k", "-ac", "1", "-ar", "48000"]

    async def _spawn(self, cam_id: str) -> bool:
        cam = self._cameras.get_camera(cam_id)
        if not cam:
            return False
        relay = self.relays.get(cam_id)
        if relay is None:
            relay = WebRTCRelay(cam_id)
            self.relays[cam_id] = relay
        try:
            await self._cameras._refresh_token(cam)  # fail-open wie MJPEG
            proc = await asyncio.create_subprocess_exec(
                *self._relay_cmd(cam_id),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            relay.process = proc
            relay.active = True
            relay.started_at = time.time()
            relay.error = None
            relay._drain_task = asyncio.create_task(self._drain_stderr(cam_id))
            # Stufe 2: KEIN eigener Publisher-Pfad mehr — der Relay
            # published in den Zentral-Pfad (source ist der Kamera-Pull).
            # Ein gleichnamiger Pfad mit source=publisher würde den
            # Zentral-Pfad nach Aktivierung überschreiben (400 Bad Request).
            # Ready-Warten (Publisher muss verbinden; max. ~10 s):
            for _ in range(10):
                await asyncio.sleep(1)
                st = await self._path_status(cam_id)
                if st and st.get("ready"):
                    relay.ready = True
                    logger.info("WebRTC-Relay bereit: %s (%s, %s)",
                                cam.name, cam.info.codec, relay.relay_mode)
                    return True
            # Nicht bereit, aber Prozess lebt: evtl. kurz vor ready — warten
            # lohnt sich nicht, Client sieht's eh. Fehlgeschlagen melden.
            relay.error = "MediaMTX-Pfad wurde nicht bereit (Quelle?)"
            logger.warning("WebRTC-Relay nicht bereit: %s (%s)",
                           cam.name, relay.stderr_tail[-160:])
            return False
        except Exception as exc:
            relay.active = False
            relay.error = str(exc)
            logger.error("WebRTC-Relay-Start fehlgeschlagen %s: %s", cam.name, exc)
            return False

    async def _kill(self, cam_id: str) -> None:
        relay = self.relays.get(cam_id)
        if not relay or not relay.process:
            return
        proc = relay.process
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()
        if relay._drain_task:
            relay._drain_task.cancel()
        relay.process = None
        relay.active = False
        relay.ready = False

    async def _ensure_probed(self, cam, max_age_s: float = 300.0) -> bool:
        """Kamera-Info auffrischen, wenn sie fehlt oder aelter als max_age_s.

        Warum (2.12., Mikes Wunsch Auto-Probe): Nach jedem Container-Neustart
        ist cam.info leer — _audio_args() sieht has_audio=False und baut
        defensiv -an. Der Relay startet also stumm, obwohl die Kamera Ton
        hat (Falle: erster WebRTC-Klick nach Deploy). Die Probe ist ein
        einziger ffprobe-Call (~1-2 s), der hier genau dann passiert, wenn
        er gebraucht wird — nicht periodisch im Hintergrund.

        Rückgabe True = Info ist frisch/erfolgreich. Fehler ist nicht
        fatal: der Relay startet auch ohne frische Info (dann ohne Ton),
        genau wie vorher.
        """
        try:
            info_at = getattr(cam, "last_probe_at", None) or 0.0
            if (cam.info and cam.info.codec and info_at > 0
                    and (time.time() - info_at) < max_age_s):
                return True
            cam.info = await probe_stream(rtsp_url_with_creds(cam))
            cam.last_probe_at = time.time()
            logger.info("Auto-Probe (Relay-Start): %s (%s, audio=%s)",
                        cam.name, cam.info.codec, cam.info.has_audio)
            return True
        except Exception as exc:
            logger.warning("Auto-Probe fehlgeschlagen %s: %s", cam.name, exc)
            return False

    async def start(self, cam_id: str, audio: bool | None = None) -> bool:
        """Relay starten (idempotent). True = läuft oder lief an.

        audio=None → Server-Policy; True/False = expliziter UI-Wunsch.
        Bei laufendem Relay erfordert ein Audio-Wechsel einen Neustart
        (ffmpeg-Cmd ist fest) — bei audio=None ist nichts zu tun.
        """
        if audio is not None:
            if not hasattr(self, "_audio_override"):
                self._audio_override = {}
            self._audio_override[cam_id] = bool(audio)
        relay = self.relays.get(cam_id)
        if relay and relay.active and relay.process and relay.process.returncode is None:
            if audio is None:
                return relay.ready
            # Audio-Wechsel an laufendem Relay: alter ffmpeg hat das falsche
            # Profil — kill + neu spawnen (stopView macht der Client mit).
            await self._kill(cam_id)
            await self._delete_path(cam_id)
        if not await self.mmtx_available():
            logger.warning("MediaMTX-API nicht erreichbar — WebRTC-Relay nicht möglich")
            return False
        # Auto-Probe (2.12.): frische Codec/Audio-Info VOR dem Spawn, sonst
        # baut _audio_args() -an (Ton weg).
        await self._ensure_probed(self._cameras.get_camera(cam_id))
        ok = await self._spawn(cam_id)
        if ok:
            relay = self.relays[cam_id]
            relay.restart_count = 0
            if relay._watchdog_task is None or relay._watchdog_task.done():
                relay._watchdog_task = asyncio.create_task(self._watchdog(cam_id))
        return ok

    async def stop(self, cam_id: str) -> None:
        relay = self.relays.get(cam_id)
        if relay and relay._watchdog_task:
            relay._watchdog_task.cancel()
        await self._kill(cam_id)
        await self._delete_path(cam_id)
        logger.info("WebRTC-Relay gestoppt: %s (Pfad gelöscht)", cam_id)

    async def _watchdog(self, cam_id: str) -> None:
        """Idle-Freigabe + Auto-Restart (Muster wie rtsp._watchdog)."""
        relay = self.relays.get(cam_id)
        if relay is None:
            return
        try:
            while relay.active:
                await asyncio.sleep(5)
                proc = relay.process
                # Reader-Zähler: nreaders>0 = WebRTC-Client hängt an.
                st = await self._path_status(cam_id)
                n_readers = len(st.get("readers", [])) if st else 0
                relay.ready = bool(st and st.get("ready"))
                if n_readers > 0:
                    relay.last_reader_at = time.time()
                # Idle: kein Reader seit RELAY_IDLE_S → freigeben.
                if (relay.last_reader_at is not None
                        and time.time() - relay.last_reader_at > RELAY_IDLE_S
                        and n_readers == 0):
                    logger.info("WebRTC-Relay idle (keine Client): %s — freigegeben",
                                cam_id)
                    break
                # Prozess gestorben → Restart (limitiert).
                if proc is None or proc.returncode is not None:
                    if relay.restart_count >= RELAY_MAX_RESTARTS:
                        relay.error = "Relay mehrfach abgestürzt"
                        break
                    relay.restart_count += 1
                    logger.warning("WebRTC-Relay Neustart %s (Try %d): %s",
                                   cam_id, relay.restart_count,
                                   relay.stderr_tail[-120:])
                    await self._spawn(cam_id)
                    if not relay.active:
                        break
        except asyncio.CancelledError:
            pass

    async def _drain_stderr(self, cam_id: str) -> None:
        relay = self.relays.get(cam_id)
        if not relay or not relay.process or not relay.process.stderr:
            return
        chunks: list[str] = []
        try:
            while True:
                raw = await relay.process.stderr.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                chunks.append(line)
                if len(chunks) > 10:
                    chunks.pop(0)
                relay.stderr_tail = "\n".join(chunks)
        except asyncio.CancelledError:
            pass

    # ---------- Status (für UI/Health) ----------

    def _audio_on(self, cam_id: str) -> bool:
        """Laeuft dieser Relay MIT Ton? (UI zeigt daran Button-State)"""
        cam = self._cameras.get_camera(cam_id)
        if not cam or not getattr(cam.info, "has_audio", False):
            return False
        ov = getattr(self, "_audio_override", {}).get(cam_id)
        if ov is not None:
            return ov
        cfg = getattr(self, "_audio_cfg", None)
        if cfg is not None:
            try: return bool(cfg.get("on", True))
            except Exception: pass
        return True

    async def status(self, cam_id: str) -> dict:
        relay = self.relays.get(cam_id)
        cam = self._cameras.get_camera(cam_id)
        out = {
            "available": bool(await self.mmtx_available()),
            "active": bool(relay and relay.active),
            "ready": bool(relay and relay.ready),
            "codec": cam.info.codec if cam else "",
            "has_audio": bool(cam.info.has_audio) if cam else False,
            "audio_on": self._audio_on(cam_id) if cam else False,
            "path": path_for(cam_id) if cam else None,
            "error": relay.error if relay else None,
            "whep": f"{MMTX_WHEP}/{path_for(cam_id)}/whep" if cam else None,
        }
        return out

    async def status_all(self, cam_ids: list[str]) -> dict:
        """Status aller Kameras mit EINEM MediaMTX-Abruf (Optimierung).

        Vorher: status() je Kamera → je ein /v3/paths/list-HTTP-Call
        (seriell) bei jedem UI-Poll. Jetzt einmal Pfade+Config holen und
        die Relay-Zustände lokal daraus bauen.
        """
        avail = await self.mmtx_available()
        paths = {}
        if avail:
            try:
                status, body = await self._api_async("GET", "/v3/paths/list")
                if status == 200:
                    paths = {p.get("name"): p
                             for p in json.loads(body).get("items", [])}
            except Exception:
                pass
        out = {}
        for cid in cam_ids:
            relay = self.relays.get(cid)
            cam = self._cameras.get_camera(cid)
            st = paths.get(path_for(cid), {}) if cam else {}
            out[cid] = {
                "available": bool(avail),
                "active": bool(relay and relay.active),
                "ready": bool(relay and relay.ready),
                "codec": cam.info.codec if cam else "",
                "has_audio": bool(cam.info.has_audio) if cam else False,
                "audio_on": self._audio_on(cid) if cam else False,
                "path": path_for(cid) if cam else None,
                "error": relay.error if relay else None,
                "whep": f"{MMTX_WHEP}/{path_for(cid)}/whep" if cam else None,
                "readers": len(st.get("readers", [])),
            }
        return out

    # ---------- WHEP-Proxy (synchroner urllib-Call im Threadpool) ----------

    @staticmethod
    def _whep_proxy(cam_id: str, offer_sdp: str) -> tuple[int, str, str]:
        """Client-Offer an MediaMTX-WHEP weiterleiten.

        Rückgabe: (http_status, answer_sdp, location_url). Medien laufen
        NICHT durch diesen Proxy — nur die Signalisierung (SDP-hin/SDP-zurück),
        weil die UI auf HTTPS läuft und direktes :8889 Mixed Content wäre.
        """
        url = f"{MMTX_WHEP}/{path_for(cam_id)}/whep"
        req = urllib.request.Request(
            url, data=offer_sdp.encode(),
            headers={"Content-Type": "application/sdp"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode(errors="replace"), r.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace"), ""
        except Exception as e:
            return 502, f"MediaMTX-WHEP nicht erreichbar: {e!r}", ""
