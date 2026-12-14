"""Echtzeit-Audio über WebSocket für SchorschisDVR (12.11.).

Mikes Wunsch: Audio soll im Live-View NAHEZU ECHTZEIT ankommen, nicht mit
der HLS-Segment-Verzögerung (2s Segmente + hls.js-Puffer).

Warum ein eigener Pfad:
  * MJPEG (<img>) kann KEIN Audio übertragen — nur JPEG-Frames.
  * HLS (<video>) kann Audio, ist aber segment-gebunden: mindestens ein
    Segment alt + Client-Puffer. Strukturell 2-5s Versatz.
  * Ein separater WebSocket mit Roh-PCM (Web Audio API) kommt bei ~0,2-0,5s
    raus — der Spike hat das gemessen: erstes Byte nach 0,24s, 8s PCM in
    0,67s sauber durch (RMS konstant, kein Dropout).

DESIGN-ENTSCHEIDUNGEN
  1. PCM s16le 48kHz mono statt Opus/AAC:
     - Braucht im Browser KEINEN Decoder (Web Audio API nimmt rohes PCM).
     - 768 kbit/s sind im LAN egal; mediamtx-Publisher zeigt, dass das
       keine Last-Probleme macht (die Streams laufen seit Tagen stabil).
     - Der Browser bekommt eine FRAGMENTIERTE Raw-Stream-Pipeline statt
       eines Container-Formats — das ist der Preis, und er ist klein.
  2. Pro Kamera EIN ffmpeg-Prozess (wie MJPEG), nicht pro WebSocket-Client:
     - Sonst ziehen 5 Zuschauer 5 RTSP-Verbindungen zur selben Kamera —
       genau das haben wir bei P2P-Kameras schon als „Kamera voll" erlebt.
     - Stattdessen: ein Reader-Task verteilt PCM-Blöcke an alle Queues.
  3. Kein eigener Watchdog: stirbt der ffmpeg, endet der Stream und alle
     Clients bekommen EOF. Der Client subscribed neu (UI-Logik), statt dass
     hier ein zweiter Watchdog gegen den MJPEG-Watchdog kämpft.
     Ein eigener Watchdog wäre später ein eigener Task mit eigener
     Idle/Freigabe-Logik — an einem Abend zu viel Holz.

GEMEINSAME MUSTER (bewusst aus rtsp.py übernommen, nicht neu erfunden):
  * Lock pro Kamera  — verhindert Doppel-Start wie beim MJPEG-Fund (11.11.)
  * stderr=PIPE + eigener Drain-Task — ungelesene Pipes blockierten ffmpeg
    schon mal auf write() (Forensics 8.11.)
  * KEIN wait() auf getötete Prozesse — blockierte reproduzierbar 5s
  * Credentials/Transport über rtsp_args() + rtsp_url_with_creds()
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from camera.rtsp import _ffmpeg_path, rtsp_args, rtsp_url_with_creds, resolve_background_url

logger = logging.getLogger("audio")


# Proxy-Resolver (Stufe 2, 11.12., Mikes Auftrag): app.py hängt hier
# seine Resolver ein (consumer_url/args aus dem MediaMTX-Zentral-Proxy).
# Default = Direkt-Kamera, damit das Modul auch ohne app-Verkabelung
# funktioniert (Tests, Standalone).
def consumer_url(cam, background: bool = False) -> str:
    from camera.rtsp import rtsp_url_with_creds, resolve_background_url
    return resolve_background_url(cam) if background \
        else rtsp_url_with_creds(cam)


def consumer_args(cam) -> list:
    from camera.rtsp import rtsp_args
    return rtsp_args(cam)


def audio_source(cam) -> str:
    """Audio-Quelle (Default = ohne app-Verkabelung): Direkt-Kamera-URL —
    über `resolve_background_url` mit use_proxy=False. app.py hängt hier
    den track-geprüften Resolver ein (`audio_source_url` aus proxy.py),
    der G711-Pfade über den Proxy nimmt und AAC-Pfade direct lässt.
    Der No-Data-Fallback im Start fängt ab, was die Track-Prüfung
    nicht sah."""
    return resolve_background_url(cam, use_proxy=False)

# PCM-Parameter. MÜSSEN exakt zum Client passen (Web Audio API ScriptProcessor
# / AudioWorker erwartet diese Werte sonst als falsche Samplerate).
SAMPLE_RATE = 48000
CHANNELS = 1
# s16le = 2 Byte je Sample. 48000 * 2 = 96000 Byte/s ≈ 768 kbit/s.
BYTES_PER_SEC = SAMPLE_RATE * 2 * CHANNELS
# Blockgröße für die Verteilung: 100ms Audio je Chunk. Klein genug für
# Echtzeit-Gefühl, groß genug dass die Queue nicht pro Sample arbeitet.
CHUNK_MS = 100
CHUNK_BYTES = BYTES_PER_SEC // 10
# Upload-Takt der Queues. maxsize 4 = max. ~400ms Puffer je Client; langsame
# Clients werden gedrosselt statt den Reader zu blockieren (dasselbe Muster
# wie beim MJPEG-Fan-out am 8.11.).
QUEUE_MAXSIZE = 4

# No-Data-Watch (14.12.): Der (Proxy-)Source wird nach 12 s geprüft —
# unter 20 KB PCM = stumm → Direct-Source (Kamera) + Neustart. Mediamtx
# reicht manche Audio-Codes (AAC, z. B. .61) als Track aus, bleibt aber
# für RTSP-Leser stumm; der Prozess lebt ewig und der Client bekommt
# nichts. Gleiche Bug-Klasse wie der MJPEG-Zombie-Fix (58fe206), nur
# dass hier der Prozess NICHT stirbt.
NODATA_WATCH_S = 12.0
NODATA_MIN_BYTES = 20000


@dataclass
class AudioStream:
    """Laufender Audio-Prozess einer Kamera."""
    cam_id: str
    process: Optional[asyncio.subprocess.Process] = None
    reader: Optional[asyncio.Task] = None
    drain: Optional[asyncio.Task] = None
    watch: Optional[asyncio.Task] = None
    queues: List[asyncio.Queue] = field(default_factory=list)
    started_at: Optional[float] = None
    bytes_sent: int = 0
    stderr_tail: Optional[str] = None
    # True = die (Proxy-)Source lieferte keine Daten; jetzt läuft die
    # DIRECT-Kamera-URL (No-Data-Fallback 14.12.). Hält bis Stream-Stop.
    source_direct: bool = False
    # Die aktive ffmpeg-Input-URL (Proxy oder Direkt) — für stats/Diagnose.
    source_url: str = ""
    # Interner Source-Wechsel (Fallback-Neustart): Reader soll KEINE
    # EOF-Marker in die Queues legen — die Clients bleiben verbunden.
    internal_restart: bool = False
    # Kamera-Referenz für Neustarts ohne Client (Token-Refresh & Co.).
    cam: object = None


class AudioManager:
    """Verwaltet Echtzeit-Audio-Ströme: ein ffmpeg je Kamera, Fan-out per Queue.

    API für die WebSocket-Route:
      subscribe(cam_id)   -> eigene Queue (oder None wenn Start scheitert)
      unsubscribe(cam, q) -> Queue entfernen, bei letztem Client Prozess killen
      stats(cam_id)       -> Zahlen für UI/Diagnose
    """

    def __init__(self) -> None:
        self.streams: Dict[str, AudioStream] = {}
        self._locks: Dict[str, asyncio.Lock] = {}

    # --- Kamera-Helfer --------------------------------------------------
    def _lock_for(self, cam_id: str) -> asyncio.Lock:
        """Sperre je Kamera lazy anlegen (MJPEG-Muster: Doppel-Start vermeiden)."""
        lk = self._locks.get(cam_id)
        if lk is None:
            lk = asyncio.Lock()
            self._locks[cam_id] = lk
        return lk

    def is_running(self, cam_id: str) -> bool:
        st = self.streams.get(cam_id)
        return bool(st and st.process and st.process.returncode is None)

    def stats(self, cam_id: str) -> dict:
        st = self.streams.get(cam_id)
        if not st:
            return {"cam_id": cam_id, "running": False, "clients": 0,
                    "bytes_sent": 0, "sec_running": None, "error": None}
        return {
            "cam_id": cam_id,
            "running": bool(st.process and st.process.returncode is None),
            "clients": len(st.queues),
            "bytes_sent": st.bytes_sent,
            "sec_running": (round(time.time() - st.started_at, 1)
                            if st.started_at else None),
            "error": st.stderr_tail,
            "source": ("proxy" if st.source_url.startswith("rtsp://")
                       and "127.0.0.1" in st.source_url
                       and "cam_" in st.source_url else "direct"),
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
        }

    # --- Start/Stop -----------------------------------------------------
    async def _start(self, cam_id: str, cam) -> bool:
        """Einzelner ffmpeg-Start (ohne Lock/Subscribe-Verwaltung)."""
        st = self.streams.get(cam_id)
        if st is None:
            st = AudioStream(cam_id=cam_id)
            self.streams[cam_id] = st
        # Token-Refresh wie beim MJPEG: befristete ONVIF-URIs (.61!) vor dem
        # Start auffrischen. Fehler nicht fatal (fail-open).
        try:
            if getattr(cam, "token_ip", None):
                from camera.token_refresh import (
                    load_credential, log_refreshed, refresh_uri)
                user = load_credential(cam.token_cred_file or "",
                                       "USER_61", "")
                passwd = load_credential(cam.token_cred_file or "",
                                         "PW", "")
                if user and passwd:
                    # refresh_uri(ip, port, user, passwd) — NUR die
                    # Argumente, kein cam-Objekt (Signatur aus
                    # token_refresh.py). Gibt die frische URI oder None
                    # zurück; der Aufrufer setzt cam.rtsp_url.
                    fresh = await refresh_uri(
                        cam.token_ip, cam.token_port, user, passwd)
                    if fresh and fresh != cam.rtsp_url:
                        cam.rtsp_url = fresh
                        log_refreshed(cam_id, fresh)
        except Exception as exc:
            # Nie den Start killen — nur protokollieren. Genau wie beim
            # MJPEG-Pfad (fail-open: lieber degradiert als gar kein Ton).
            logger.warning("Audio-Token-Refresh %s: %s", cam_id, exc)

        # Source-URL: nach dem No-Data-Fallback (source_direct) IMMER die
        # Direkt-Kamera-URL — nie wieder den (stummen) Proxy, sonst
        # pendelt es in einer Endlosschleife hin und her.
        url = (resolve_background_url(cam, use_proxy=False)
               if st.source_direct else audio_source(cam))
        cmd = [
            _ffmpeg_path(),
            "-hide_banner", "-loglevel", "error",
            # Sync (12.12.): feste Ausgaberate, keine Puffer-Aufschaukelung.
            # ffmpeg hält den Ton dadurch an der Wanduhr; ohne das konnte der
            # PCM-Strom bei Netz-Schwankungen auseinanderlaufen.
            "-fflags", "+genpts+nobuffer",
            "-flags", "low_delay",
        ] + consumer_args(cam) + [
            # ZENTRAL-PROXY bevorzugen (14.12., Mikes Wunsch): Ton und Bild
            # nutzen dieselbe MediaMTX-Session pro Kamera statt zweier
            # paralleler Kameraverbindungen. `audio_source` liefert den
            # Proxy-Pfad, wenn der einen sauber durch MediaMTX
            # passierbaren Audio-Track hat (G711 — live verifiziert);
            # AAC-Quellen (`.61`, 8 kHz) liefert er direkt, weil MediaMTX
            # deren Track für RTSP-Leser stumm macht (0 Bytes, 12./14.12.
            # gemessen). Der No-Data-Fallback unten fängt ab, was der
            # Track-Check nicht sah.
            "-i", url,
            "-vn",                       # nur Ton
            "-f", "s16le",               # Rohformat, kein Container
            "-acodec", "pcm_s16le",
            "-ar", str(SAMPLE_RATE),
            "-ac", str(CHANNELS),
            "pipe:1",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                # stderr PIPE + eigener Drain-Task (Forensics 8.11.): ungelesen
                # würde der Puffer volllaufen und ffmpeg auf write() blockieren.
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            st.stderr_tail = f"Start fehlgeschlagen: {str(exc)[:150]}"
            logger.error("Audio-Start %s: %s", cam_id, exc)
            return False
        st.process = proc
        st.started_at = time.time()
        st.stderr_tail = None
        st.bytes_sent = 0
        st.cam = cam
        st.source_url = url
        st.reader = asyncio.create_task(self._loop(cam_id))
        await self._start_drain(st)
        # No-Data-Watch (14.12.): NUR bei Proxy-Quelle. Der Reader meldet
        # EOF bei echtem Ausfall; hier geht's um den stummen Fall
        # (Prozess lebt, liefert aber nichts — AAC-Passthrough über
        # MediaMTX). Direct-Quellen laufen wie vor 14.12. (bewährt);
        # bei stummen Direct-Kameras wäre ein Neustart schlicht sinnlos.
        via_proxy = False
        try:
            from camera import proxy as _px
            via_proxy = url.startswith(_px.MMTX_RTSP)
        except Exception:
            via_proxy = False
        logger.info("Audio gestartet: %s (PCM %dHz/%dch, %s)",
                    cam_id, SAMPLE_RATE, CHANNELS,
                    "Zentral-Proxy" if via_proxy else "Direkt")
        if via_proxy:
            st.watch = asyncio.create_task(self._nodata_watch(cam_id))
        return True

    async def _nodata_watch(self, cam_id: str) -> None:
        """Stumme (Proxy-)Quelle erkennen und auf Direct umschalten.

        Nach NODATA_WATCH_S: < NODATA_MIN_BYTES PCM = kein Ton. Prozess
        beenden (intern: kein EOF an die Clients — der Queue-Pump läuft
        weiter) und mit der Direkt-Kamera-URL neu starten. Fällt NICHT
        zurück auf den Proxy: ein stummer Pfad bleibt stumm, und der
        Track-Check lässt genau diese Cades ohnehin direct starten.
        """
        try:
            await asyncio.sleep(NODATA_WATCH_S)
        except asyncio.CancelledError:
            return
        st = self.streams.get(cam_id)
        if not st or st.process is None or st.source_direct:
            return
        if st.bytes_sent >= NODATA_MIN_BYTES:
            return
        logger.warning(
            "Audio %s: Proxy-Quelle stumm (%d Bytes nach %.0f s) — "
            "Fallback auf Direkt-Kamera-URL",
            cam_id, st.bytes_sent, NODATA_WATCH_S)
        await self._restart_direct(cam_id)

    async def _restart_direct(self, cam_id: str) -> None:
        """Läufenden (stummen) Source wechseln: kill + Direct-Neustart.

        Clients bleiben verbunden (KEIN EOF-Marker in die Queues) — der
        Ton setzt einfach fort. Neustart schief → normales Ende, Clients
        bekommen EOF und re-subscriben."""
        async with self._lock_for(cam_id):
            st = self.streams.get(cam_id)
            if not st or st.process is None or st.source_direct:
                return
            old = st.process
            # Reader erkennt den EOF und gibt KEINEN Marker raus
            # (intern = Queue bleibt am Leben, Pump läuft weiter).
            st.internal_restart = True
            try:
                old.kill()
            except ProcessLookupError:
                pass
            # Alten Reader abwarten (Pipe schließt bei Kill sofort) —
            # und hart kappen, falls es doch zu lang dauert: sonst
            # könnte sein finally nach dem Neustart in den NEUEN
            # Stream hineinwirken (EOF-Marker, process=None).
            try:
                if st.reader:
                    await asyncio.wait_for(st.reader, timeout=5)
            except asyncio.TimeoutError:
                if st.reader:
                    st.reader.cancel()
                    try:
                        await st.reader
                    except BaseException:
                        pass
            except Exception:
                pass
            # Cam referenzieren (Token-Refresh & Co. brauchen ihn).
            st.source_direct = True
            st.process = None
            ok = await self._start(cam_id, st.cam)
            st.internal_restart = False
            if not ok or not self.is_running(cam_id):
                # Fallback-Start schief (oder Prozess ist sofort tot):
                # normales Ende — EOF an die Clients, sie re-subscriben;
                # ein frischer Stream beginnt beim nächsten Subscribe.
                logger.warning(
                    "Audio %s: Direct-Fallback-Start fehlgeschlagen",
                    cam_id)
                for q in list(st.queues):
                    try:
                        q.put_nowait(None)
                    except asyncio.QueueFull:
                        pass

    async def _start_drain(self, st: AudioStream) -> None:
        """stderr-Drain-Task — hält den Pipe-Puffer leer."""
        old = st.drain
        if old and not old.done():
            old.cancel()
            try:
                await old
            except asyncio.CancelledError:
                pass
        st.drain = asyncio.create_task(self._drain(st))

    async def _drain(self, st: AudioStream) -> None:
        proc = st.process
        if not proc or not proc.stderr:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode(errors="replace").strip()
                if text:
                    st.stderr_tail = text[:200]
                    logger.warning("Audio-ffmpeg %s: %s", st.cam_id, text[:150])
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _stop(self, cam_id: str) -> None:
        """Prozess + Tasks beenden, Stream-Eintrag wegwerfen."""
        st = self.streams.pop(cam_id, None)
        if not st:
            return
        tasks = [st.reader, st.drain, st.watch]
        for t in tasks:
            if t and not t.done():
                t.cancel()
        proc = st.process
        if proc and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Audio-Kill %s: %s", cam_id, exc)
            # KEIN wait() — blockierte am 8.11. reproduzierbar 5s. asyncios
            # Child-Watcher reapt von allein.
        # Wartende Clients nicht hängen lassen: EOF-Marker in jede Queue.
        for q in st.queues:
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass
        for t in tasks:
            if t:
                try:
                    await t
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
        st.queues.clear()

    # --- Subscribe/Unsubscribe -----------------------------------------
    async def subscribe(self, cam_id: str, cam) -> Optional[asyncio.Queue]:
        """Client anmelden. Startet den ffmpeg beim ersten Client."""
        async with self._lock_for(cam_id):
            if not self.is_running(cam_id):
                ok = await self._start(cam_id, cam)
                if not ok:
                    return None
            st = self.streams.get(cam_id)
            if not st or not st.process or st.process.returncode is not None:
                return None
            q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
            st.queues.append(q)
            logger.info("Audio-Client %s: %d zu", cam_id, len(st.queues))
            return q

    async def unsubscribe(self, cam_id: str, q: asyncio.Queue) -> None:
        """Client abmelden; beim letzten wird der Prozess gekillt."""
        st = self.streams.get(cam_id)
        if not st:
            return
        if q in st.queues:
            st.queues.remove(q)
        logger.info("Audio-Client %s: %d uebrig", cam_id, len(st.queues))
        if not st.queues:
            # Letzter Zuschauer weg → rtsp:// Trennung, sonst bleibt die
            # Kamera belegt (bei P2P-Kameras haben wir das als „voll"
            # erlebt). KEIN Lock hier: der Client-Pfad haelt schon keins und
            # ein Lock-Rennen beim Disconnect wuerde den Stop nur verzoegern.
            await self._stop(cam_id)

    # --- Reader/Fan-out --------------------------------------------------
    async def _loop(self, cam_id: str) -> None:
        """EIN Reader je Kamera: PCM aus der Pipe, verteilt an alle Queues.

        Blöcke werden zu CHUNK_BYTES zusammengefasst (100ms Audio), damit
        die Verteilung nicht pro TCP-Segment arbeitet und der Browser
        gleichmäßig gefüttert wird.
        """
        st = self.streams.get(cam_id)
        if not st:
            return
        proc = st.process
        if not proc or not proc.stdout:
            return
        buffer = b""
        try:
            while True:
                chunk = await proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                buffer += chunk
                while len(buffer) >= CHUNK_BYTES:
                    block, buffer = buffer[:CHUNK_BYTES], buffer[CHUNK_BYTES:]
                    for q in list(st.queues):
                        if q.full():
                            # Langsamer Client: Block verwerfen statt den
                            # Reader (und damit alle anderen) zu blockieren.
                            continue
                        q.put_nowait(block)
                    st.bytes_sent += CHUNK_BYTES
            # EOF des ffmpeg (Prozess tot oder beendet) — Clients informieren.
            logger.info("Audio-Ende %s: ffmpeg-Pipe geschlossen", cam_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Audio-Loop %s: %s", cam_id, exc)
        finally:
            if st.internal_restart:
                # Fallback-Wechsel: Clients bleiben verbunden (kein EOF),
                # der neue Source legt sich um sie herum (14.12.).
                return
            # Restpuffer + EOF-Marker an alle Clients — sie sollen nicht im
            # Leeren hängen, sondern die Verbindung schließen können.
            if buffer:
                for q in list(st.queues):
                    if not q.full():
                        try:
                            q.put_nowait(buffer)
                        except asyncio.QueueFull:
                            pass
            for q in list(st.queues):
                try:
                    q.put_nowait(None)
                except asyncio.QueueFull:
                    pass
            st.process = None

    async def stop_all(self) -> None:
        for cam_id in list(self.streams.keys()):
            await self._stop(cam_id)

    def list_running(self) -> List[str]:
        return [c for c in self.streams if self.is_running(c)]
