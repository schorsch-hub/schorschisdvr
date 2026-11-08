"""RTSP-Kamera-Modul: Stream-Probe, ffmpeg-Verwaltung, MJPEG-Relay.

Baustein 1 des SchorschisDVR:
- Stream-Inspection (Codec, Auflösung, FPS) via ffprobe
- FFmpeg-Prozessmanagement als Subprozess (kein dauerhaftes Python-Decoding)
- Zwei Ausgabemodi: MJPEG (Browser-kompatibel) und HLS-Segmente
- Health-Monitoring mit Auto-Restart
"""

import asyncio
import logging
import shutil
import subprocess
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger("camera")


class StreamState(str, Enum):
    STOPPED = "stopped"
    CONNECTING = "connecting"
    RUNNING = "running"
    ERROR = "error"


@dataclass
class StreamInfo:
    width: int = 0
    height: int = 0
    fps: float = 0.0
    codec: str = ""
    bitrate_kbps: int = 0
    has_audio: bool = False


@dataclass
class Camera:
    id: str
    name: str
    rtsp_url: str
    state: StreamState = StreamState.STOPPED
    info: StreamInfo = field(default_factory=StreamInfo)
    error: Optional[str] = None
    mjpeg_process: Optional[asyncio.subprocess.Process] = None
    hls_process: Optional[asyncio.subprocess.Process] = None
    started_at: Optional[float] = None
    restart_count: int = 0
    # stderr-Abgrab-Tasks: halten den Pipe-Puffer leer (siehe _drain_stderr)
    mjpeg_drain: Optional[asyncio.Task] = None
    hls_drain: Optional[asyncio.Task] = None
    # Letzte stderr-Zeilen des jeweiligen Prozesses (für Watchdog-Diagnose)
    mjpeg_stderr_tail: Optional[str] = None
    hls_stderr_tail: Optional[str] = None


def _ffmpeg_path() -> str:
    path = shutil.which("ffmpeg")
    if path:
        return path
    for candidate in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("ffmpeg nicht gefunden")


def _ffprobe_path() -> str:
    path = shutil.which("ffprobe")
    if path:
        return path
    for candidate in ("/usr/bin/ffprobe", "/usr/local/bin/ffprobe"):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("ffprobe nicht gefunden")


async def probe_stream(rtsp_url: str, timeout: float = 8.0) -> StreamInfo:
    """Stream-Metadaten via ffprobe auslesen (Codec, Auflösung, FPS)."""
    info = StreamInfo()
    cmd = [
        _ffprobe_path(),
        "-v", "error",
        "-rtsp_transport", "tcp",
        "-analyzeduration", "2000000",
        "-probesize", "2000000",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        "-timeout", str(int(timeout * 1_000_000)),
        rtsp_url,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout + 3)
        import json
        data = json.loads(stdout.decode("utf-8", errors="replace"))
        streams = data.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        info.has_audio = any(s.get("codec_type") == "audio" for s in streams)
        if video:
            info.codec = video.get("codec_name", "")
            info.width = int(video.get("width", 0) or 0)
            info.height = int(video.get("height", 0) or 0)
            fps_raw = video.get("avg_frame_rate", "0/1")
            try:
                num, _, den = fps_raw.partition("/")
                info.fps = round(float(num) / float(den or 1), 2)
            except (ValueError, ZeroDivisionError):
                info.fps = 0.0
        fmt = data.get("format", {})
        try:
            info.bitrate_kbps = int(fmt.get("bit_rate", 0) or 0) // 1000
        except (ValueError, TypeError):
            info.bitrate_kbps = 0
    except asyncio.TimeoutError:
        logger.warning("ffprobe Timeout für %s", rtsp_url)
    except Exception as exc:
        logger.warning("ffprobe Fehler für %s: %s", rtsp_url, exc)
    return info


class CameraManager:
    """Verwaltet alle Kameras: Start/Stop von MJPEG- und HLS-Ausgaben.

    MJPEG-Watchdog (Auto-Restart): Pro Kamera läuft ein Task, der den
    ffmpeg-Prozess überwacht. Stirbt er unerwartet, wird er mit exponentiellem
    Backoff (1s -> 2 -> 4 -> … max 30s) neu gestartet. Gewollte Stopps
    (stop_mjpeg, stop_all, Kamera löschen) beenden den Watchdog.
    """

    def __init__(self, recordings_dir: Path, max_width: int = 1280,
                 watchdog_max_restarts: int = 0,
                 watchdog_backoff_max_s: float = 30.0,
                 hls_segment_time: int = 2,
                 hls_window_segments: int = 30):
        self.cameras: Dict[str, Camera] = {}
        self.recordings_dir = Path(recordings_dir)
        self.hls_dir = self.recordings_dir / "hls"
        self.max_width = max_width
        self.hls_dir.mkdir(parents=True, exist_ok=True)
        # Watchdog-Infrastruktur
        self._watchdogs: Dict[str, asyncio.Task] = {}
        self._watchdog_wanted: Dict[str, bool] = {}   # gewollt laufen?
        self._restart_counts: Dict[str, int] = {}
        # Start-Sperre pro Kamera: verhindert, dass zwei parallele
        # /mjpeg/start-Aufrufe (Doppelklick, oder Auto-Play + altes Grid-Raster)
        # sich gegenseitig killen und JEWEILS ihren eigenen ffmpeg starten.
        # Der überlebende Zweig überschrieb cam.mjpeg_process, der andere
        # Prozess lief als Waise weiter — genau diese Waisen haben die
        # Kamera-Verbindungen aufgefressen.
        self._start_locks: Dict[str, asyncio.Lock] = {}
        self.watchdog_max_restarts = watchdog_max_restarts   # 0 = unbegrenzt
        self.watchdog_backoff_max_s = watchdog_backoff_max_s
        # HLS: Segmentlänge + DVR-Fenster (Segmente x Segmentlänge)
        self.hls_segment_time = max(1, int(hls_segment_time))
        self.hls_window_segments = max(3, int(hls_window_segments))

    @property
    def hls_window_seconds(self) -> int:
        """DVR-Fenster in Sekunden (Segmentlänge x Fenstersegmente)."""
        return self.hls_segment_time * self.hls_window_segments

    async def _stream_has_audio(self, rtsp_url: str) -> bool:
        """Schneller ffprobe-Check: liefert der Stream Audio?"""
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
                "-select_streams", "a", "-show_entries", "stream=index",
                "-of", "csv=p=0", "-timeout", "4000000",
                "-analyzeduration", "1000000", rtsp_url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=12)
            return bool(out.decode().strip())
        except Exception:
            return False

    def hls_info(self, cam_id: str) -> dict:
        """HLS-Zustand: Varianten (aus Master-Playlist) + DVR-Fenster."""
        cam_hls = self.hls_dir / cam_id
        master = cam_hls / "index.m3u8"
        variants = []
        if master.exists():
            try:
                lines = master.read_text(encoding="utf-8").splitlines()
                pending = None
                for line in lines:
                    if line.startswith("#EXT-X-STREAM-INF:"):
                        pending = line
                    elif pending and line.strip():
                        bw = re.search(r"BANDWIDTH=(\d+)", pending or "")
                        res = re.search(r"RESOLUTION=(\d+x\d+)", pending or "")
                        variants.append({
                            "playlist": line.strip(),
                            "bandwidth_kbps": round(int(bw.group(1)) / 1000)
                            if bw else None,
                            "resolution": res.group(1) if res else None,
                        })
                        pending = None
            except Exception:
                pass
        segs = len(list(cam_hls.glob("index_*_*.ts"))) if cam_hls.is_dir() else 0
        return {
            "cam_id": cam_id,
            "active": (cam := self.get_camera(cam_id)) is not None
                      and cam.hls_process is not None
                      and cam.hls_process.returncode is None,
            "variants": variants,
            "segment_seconds": self.hls_segment_time,
            "window_segments": self.hls_window_segments,
            "window_seconds": self.hls_window_seconds,
            "segments_on_disk": segs,
        }

    def add_camera(self, cam_id: str, name: str, rtsp_url: str) -> Camera:
        cam = Camera(id=cam_id, name=name, rtsp_url=rtsp_url)
        self.cameras[cam_id] = cam
        return cam

    def get_camera(self, cam_id: str) -> Optional[Camera]:
        return self.cameras.get(cam_id)

    def list_cameras(self) -> List[Camera]:
        return list(self.cameras.values())

    def _lock_for(self, cam_id: str) -> asyncio.Lock:
        """Sperre je Kamera lazy anlegen (ein Lock je Kamera, nicht global)."""
        lk = self._start_locks.get(cam_id)
        if lk is None:
            lk = asyncio.Lock()
            self._start_locks[cam_id] = lk
        return lk

    async def start_mjpeg(self, cam_id: str) -> bool:
        """MJPEG-Stream über ffmpeg pipe starten (Browser-kompatibel).

        Startet zusätzlich den Watchdog-Task für Auto-Restart.
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        # Nur EIN Start zur Zeit pro Kamera. Zwei parallele Starts waren
        # intermittierend tödlich: beide killten und spawnten, ein Prozess
        # überlebte als Waise und die Kamera meldete irgendwann "voll".
        async with self._lock_for(cam_id):
            await self.stop_mjpeg(cam_id)
            ok = await self._spawn_mjpeg(cam_id)
            if ok:
                self._watchdog_wanted[cam_id] = True
                self._restart_counts[cam_id] = 0
                self._watchdogs[cam_id] = asyncio.create_task(
                    self._watchdog(cam_id))
            return ok

    async def _spawn_mjpeg(self, cam_id: str) -> bool:
        """Einzelner ffmpeg-Start (ohne Watchdog-Verwaltung)."""
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        cam.state = StreamState.CONNECTING
        cam.error = None
        try:
            cmd = [
                _ffmpeg_path(),
                "-hide_banner",
                "-loglevel", "error",
                "-rtsp_transport", "tcp",
                "-i", cam.rtsp_url,
                "-vf", f"scale={self.max_width}:-2",
                "-q:v", "5",
                "-f", "mpjpeg",
                "-",
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            cam.mjpeg_process = proc
            cam.state = StreamState.RUNNING
            cam.started_at = time.time()
            # stderr MUSS gelesen werden: wird die Pipe nicht geleert, vollläuft
            # der 64-KB-Puffer, ffmpeg blockiert auf write() und proc.wait()
            # kehrt nie zurück. Das war am 8.11. die Ursache dafür, dass POST
            # /mjpeg/start intermittierend >30s hing ("manchmal geht es,
            # manchmal nicht") — health blieb schnell, weil der Loop lebte.
            await self._start_drain(cam, "mjpeg_drain", "mjpeg_stderr_tail", proc)
            logger.info("MJPEG gestartet: %s (%s)", cam.name, cam.rtsp_url)
            return True
        except Exception as exc:
            cam.state = StreamState.ERROR
            cam.error = str(exc)
            logger.error("MJPEG-Start fehlgeschlagen %s: %s", cam.name, exc)
            return False

    @staticmethod
    async def _drain_stderr(cam: "Camera", tail_attr: str, proc) -> None:
        """stderr eines FFMPEG-Prozesses endlos abgraben (bis EOF).

        WARUM: Wird die stderr-Pipe nicht kontinuierlich gelesen, vollläuft
        ihr Puffer (typisch 64 KB). Danach blockiert FFMPEG bei write() ->
        proc.wait() kehrt nie zurück -> jeder await im Handler hängt für immer.
        Symptom am 8.11.: POST /mjpeg/start zeitweise >30s aus ("manchmal
        geht es, manchmal nicht"), während /health schnell blieb.
        """
        if not proc or not proc.stderr:
            return
        chunks: List[str] = []
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                chunks.append(line)
                if len(chunks) > 10:
                    chunks.pop(0)
                setattr(cam, tail_attr, "\n".join(chunks))
                logger.warning("ffmpeg stderr (%s): %s", cam.name, line)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Drain %s (stderr): %s", cam.name, exc)

    async def _start_drain(self, cam: "Camera", drain_attr: str,
                           tail_attr: str, proc) -> None:
        """Drain-Task starten (pro Kamera höchstens einer je Kanal)."""
        old = getattr(cam, drain_attr)
        if old and not old.done():
            old.cancel()
            try:
                await old
            except asyncio.CancelledError:
                pass
        task = asyncio.create_task(self._drain_stderr(cam, tail_attr, proc))
        setattr(cam, drain_attr, task)
        return task

    async def _watchdog(self, cam_id: str) -> None:
        """Überwacht den MJPEG-Prozess und startet ihn bei Abbruch neu.

        Backoff: restart_count 0 -> 1s, 1 -> 2s, 2 -> 4s, … max
        watchdog_backoff_max_s. Zähler resets nach 60s stabilem Lauf
        (nur dauerhafte Störungen eskalieren).
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return
        stable_since = time.time()
        try:
            while self._watchdog_wanted.get(cam_id, False):
                proc = cam.mjpeg_process
                if proc is None:
                    # Prozess fehlt (sollte nicht passieren) -> neu starten
                    logger.warning("Watchdog %s: Prozess fehlt, starte neu", cam_id)
                    await self._spawn_mjpeg(cam_id)
                    await asyncio.sleep(1)
                    continue
                # Warten auf Prozessende
                await proc.wait()
                # Gewollt gestoppt? -> Schleife beenden
                if not self._watchdog_wanted.get(cam_id, False):
                    logger.info("Watchdog %s: Stopp gewollt, beendet", cam_id)
                    return
                # Stabiler Lauf > 60s? -> Zähler reset
                if time.time() - stable_since > 60:
                    self._restart_counts[cam_id] = 0
                    stable_since = time.time()
                count = self._restart_counts.get(cam_id, 0) + 1
                self._restart_counts[cam_id] = count
                if (self.watchdog_max_restarts
                        and count > self.watchdog_max_restarts):
                    cam.state = StreamState.ERROR
                    cam.error = (f"Stream brach {count}x ab — "
                                 f"Auto-Restart aufgegeben")
                    cam.mjpeg_process = None
                    logger.error("Watchdog %s: %s", cam_id, cam.error)
                    self._watchdog_wanted[cam_id] = False
                    return
                # stderr für Diagnose sam
                err_txt = ""
                try:
                    if proc.stderr:
                        err = await asyncio.wait_for(proc.stderr.read(), 2)
                        if err:
                            err_txt = err.decode(errors="replace")[:200].strip()
                except Exception:
                    pass
                delay = min(2 ** (count - 1), int(self.watchdog_backoff_max_s))
                cam.state = StreamState.CONNECTING
                cam.error = f"Stream abgebrochen (rc={proc.returncode}), Neustart in {delay}s"
                logger.warning(
                    "Watchdog %s: ffmpeg beendet rc=%s%s — Neustart #%d in %ds",
                    cam_id, proc.returncode,
                    f" ({err_txt})" if err_txt else "", count, delay)
                await asyncio.sleep(delay)
                ok = await self._spawn_mjpeg(cam_id)
                if ok:
                    stable_since = time.time()
        except asyncio.CancelledError:
            logger.info("Watchdog %s: beendet", cam_id)
        except Exception as exc:
            logger.warning("Watchdog-Fehler %s: %s", cam_id, exc)

    async def stop_mjpeg(self, cam_id: str) -> None:
        cam = self.get_camera(cam_id)
        # Watchdog zuerst beenden (sonst startet er sofort neu)
        self._watchdog_wanted[cam_id] = False
        wd = self._watchdogs.pop(cam_id, None)
        if wd and not wd.done():
            wd.cancel()
            try:
                await wd
            except asyncio.CancelledError:
                pass
        if cam and cam.mjpeg_process and cam.mjpeg_process.returncode is None:
            try:
                cam.mjpeg_process.kill()
                # MIT Timeout. Vorher ohne: ein hängender wait() legte den
                # ganzen Request-Handler lahm (Symptom 8.11.: POST
                # /mjpeg/start hing >30s, "manchmal geht es, manchmal nicht").
                # Wieder einfangen statt durchhängen lassen — ein gekillter
                # Prozess wird vom Child-Watcher auch ohne unser wait() reaped.
                try:
                    await asyncio.wait_for(cam.mjpeg_process.wait(), timeout=5)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Stop-MJPEG %s: Prozess %s nicht gereapt nach 5s "
                        "(läuft im Watchdog weiter)", cam.name,
                        cam.mjpeg_process.pid)
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Stop-MJPEG %s: %s", cam.name, exc)
        if cam:
            cam.mjpeg_process = None
            cam.mjpeg_stderr_tail = None
            # Drain-Task explizit beenden (er würde auf EOF alleine enden,
            # aber so ist der Zeitpunkt definiert statt irgendwann später)
            drain = cam.mjpeg_drain
            cam.mjpeg_drain = None
            if drain and not drain.done():
                drain.cancel()
                try:
                    await drain
                except asyncio.CancelledError:
                    pass
            if cam.hls_process is None:
                cam.state = StreamState.STOPPED

    def watchdog_status(self, cam_id: str) -> dict:
        """Status für API/UI: läuft, Restarts, letzter Fehler."""
        cam = self.get_camera(cam_id)
        wd = self._watchdogs.get(cam_id)
        return {
            "cam_id": cam_id,
            "watchdog_active": bool(wd and not wd.done()),
            "wanted": self._watchdog_wanted.get(cam_id, False),
            "restart_count": self._restart_counts.get(cam_id, 0),
            "mjpeg_alive": bool(cam and cam.mjpeg_process
                                and cam.mjpeg_process.returncode is None),
            "state": cam.state.value if cam else None,
            "error": cam.error if cam else None,
        }

    async def start_hls(self, cam_id: str) -> bool:
        """Multi-Variant-HLS (480p + 720p) mit DVR-Fenster erzeugen.

        Nutzt den split-Filter: ein Input-Stream wird auf zwei Skalierungen
        verteilt, ffmpeg schreibt zwei Sub-Playlists + Master-Playlist.
        Audio wird bei Bedarf mitkodiert (wird vorher per ffprobe geprüft).
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        await self.stop_hls(cam_id)
        cam_hls = self.hls_dir / cam_id
        cam_hls.mkdir(parents=True, exist_ok=True)
        # Alte Segmente/Playlists entfernen (DVR-Fenster startet sauber)
        for old in cam_hls.iterdir():
            if old.suffix in (".ts", ".m3u8"):
                old.unlink(missing_ok=True)

        has_audio = await self._stream_has_audio(cam.rtsp_url)
        w = self.max_width                       # 1280 (oder kleiner)
        filter_c = (
            f"[0:v]split=2[v1][v2];"
            f"[v1]scale=854:480[v1out];"
            f"[v2]scale={w}:{w * 9 // 16}[v2out]"
        )
        cmd = [
            _ffmpeg_path(),
            "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-i", cam.rtsp_url,
            "-filter_complex", filter_c,
            "-map", "[v1out]", "-map", "[v2out]",
        ]
        if has_audio:
            cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k"]
        cmd += [
            "-c:v", "libx264",
            "-preset", "ultrafast", "-tune", "zerolatency",
            "-b:v:0", "800k",
            "-b:v:1", str(max(1200, w * 2)) + "k",
            "-g", "48", "-sc_threshold", "0",
            "-var_stream_map",
            "v:0,a:0 v:1,a:0" if has_audio else "v:0 v:1",
            "-master_pl_name", "index.m3u8",
            "-f", "hls",
            "-hls_time", str(self.hls_segment_time),
            "-hls_list_size", str(self.hls_window_segments),
            "-hls_flags", "delete_segments",
            "-hls_segment_filename", str(cam_hls / "index_%v_%d.ts"),
            str(cam_hls / "index_%v.m3u8"),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            cam.hls_process = proc
            logger.info(
                "Multi-Variant-HLS gestartet: %s (480p+%dp, %ds Fenster"
                " = %d Segmente%s)",
                cam.name, w, self.hls_window_seconds,
                self.hls_window_segments, ", Audio" if has_audio else "")
            # Gleiche Schutz wie beim MJPEG: stderr wird gelesen, sonst
            # vollläuft der Puffer und FFMPEG blockiert auf write().
            await self._start_drain(cam, "hls_drain", "hls_stderr_tail", proc)
            # Race-Condition-Fix: FFmpeg braucht einige Sekunden, bis die
            # erste Master-Playlist auf der Platte liegt. Ohne dieses Warten
            # liefert ein sofortiger hls.js-Request einen 404 (manifestLoadError).
            playlist = cam_hls / "index.m3u8"
            for _ in range(40):  # bis 20s (40 x 0.5s)
                if playlist.exists() and playlist.stat().st_size > 0:
                    return True
                if proc.returncode is not None:
                    cam.error = "FFmpeg beendet sich vor dem Schreiben der Playlist"
                    logger.error("HLS %s: %s", cam.name, cam.error)
                    return False
                await asyncio.sleep(0.5)
            cam.error = "HLS-Playlist wurde nicht rechtzeitig erzeugt"
            logger.error("HLS %s: %s", cam.name, cam.error)
            return False
        except Exception as exc:
            cam.error = str(exc)
            logger.error("HLS-Start fehlgeschlagen %s: %s", cam.name, exc)
            return False

    async def stop_hls(self, cam_id: str) -> None:
        cam = self.get_camera(cam_id)
        if cam and cam.hls_process and cam.hls_process.returncode is None:
            try:
                cam.hls_process.kill()
                # Mit Timeout — gleiche Begründung wie in stop_mjpeg()
                try:
                    await asyncio.wait_for(cam.hls_process.wait(), timeout=5)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Stop-HLS %s: Prozess %s nicht gereapt nach 5s",
                        cam.name, cam.hls_process.pid)
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Stop-HLS %s: %s", cam.name, exc)
        if cam:
            cam.hls_process = None
            cam.hls_stderr_tail = None
            drain = cam.hls_drain
            cam.hls_drain = None
            if drain and not drain.done():
                drain.cancel()
                try:
                    await drain
                except asyncio.CancelledError:
                    pass
            if cam.mjpeg_process is None:
                cam.state = StreamState.STOPPED

    async def stop_all(self) -> None:
        # Watchdogs zuerst beenden (sonst startet stop_mjpeg-Neustart-Kaskaden)
        for cam_id in list(self.cameras.keys()):
            self._watchdog_wanted[cam_id] = False
        for cam_id, wd in list(self._watchdogs.items()):
            if wd and not wd.done():
                wd.cancel()
                try:
                    await wd
                except asyncio.CancelledError:
                    pass
        self._watchdogs.clear()
        for cam_id in list(self.cameras.keys()):
            await self.stop_mjpeg(cam_id)
            await self.stop_hls(cam_id)

    def remove_camera(self, cam_id: str) -> None:
        """Kamera inkl. Watchdog entfernen (für DELETE-Route)."""
        self._watchdog_wanted[cam_id] = False
        wd = self._watchdogs.pop(cam_id, None)
        if wd and not wd.done():
            wd.cancel()
        self._restart_counts.pop(cam_id, None)
        self.cameras.pop(cam_id, None)

    def health_snapshot(self) -> List[dict]:
        snap = []
        for cam in self.cameras.values():
            alive_mjpeg = bool(cam.mjpeg_process and cam.mjpeg_process.returncode is None)
            alive_hls = bool(cam.hls_process and cam.hls_process.returncode is None)
            snap.append({
                "id": cam.id,
                "name": cam.name,
                "state": cam.state.value,
                "alive_mjpeg": alive_mjpeg,
                "alive_hls": alive_hls,
                "watchdog_active": bool(self._watchdogs.get(cam.id)
                                        and not self._watchdogs[cam.id].done()),
                "restart_count": self._restart_counts.get(cam.id, 0),
                "error": cam.error,
                "info": {
                    "codec": cam.info.codec,
                    "resolution": f"{cam.info.width}x{cam.info.height}" if cam.info.width else "unbekannt",
                    "fps": cam.info.fps,
                    "has_audio": cam.info.has_audio,
                },
            })
        return snap
