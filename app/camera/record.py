"""Alarm-Aufzeichnung (Baustein 3 des SchorschisDVR).

Design: Ein durchlaufender Segment-Schreiber hält einen Ringpuffer aus
MPEG-TS-Segmenten (Pre-Buffer). Beim Alarm-Trigger werden die
fertigen Segmente als Pre-Buffer ins Event-Verzeichnis kopiert, ein
zweiter FFmpeg-Lauf nimmt die Post-Buffer-Zeit als MP4 auf, und ein
Concat-Schritt fügt Pre + Post zu einem Gesamtclip zusammen.

Liefert: Event-ID, Pre-Segmente, Post-MP4, gemergten MP4, Dauer, Größe.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

logger = logging.getLogger("record")

FFMPEG = "ffmpeg"

# Dauer-Snapshot (11.12.): Breite der Standbilder. Niedriger = kleiner
# Speicher; 1280 reicht für jeden Zeitraffer/Historie-Zweck.
SNAPSHOT_WIDTH = int(__import__("os").environ.get("DVR_SNAPSHOT_WIDTH", "1280"))


@dataclass
class RecordConfig:
    segment_time: int = 2      # Segmentlänge in Sekunden
    pre_segments: int = 12     # Vorhaltezeit = segment_time × pre_segments
    post_buffer_s: int = 10    # Nachlaufzeit nach Alarm


@dataclass
class ActiveRecording:
    event_id: str
    cam_id: str
    started_at: float
    post_s: float
    process: Optional[asyncio.subprocess.Process] = None
    finished_at: Optional[float] = None
    post_file: Optional[str] = None
    pre_files: List[str] = field(default_factory=list)
    merged_file: Optional[str] = None
    error: Optional[str] = None


def _ffmpeg_base(rtsp_url: str, rtsp_args: Optional[List[str]] = None) -> List[str]:
    return [
        FFMPEG, "-hide_banner", "-loglevel", "error",
    ] + list(rtsp_args or ["-rtsp_transport", "tcp"]) + [
        "-i", rtsp_url,
    ]


class RecordingManager:
    """Segment-Ringpuffer + Alarm-Aufzeichnung mit Pre/Post-Puffer."""

    def __init__(self, recordings_dir: Path):
        self.root = Path(recordings_dir)
        self.buffer_dir = self.root / "buffer"
        self.events_dir = self.root / "events"
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        self.events_dir.mkdir(parents=True, exist_ok=True)

        self.configs: Dict[str, RecordConfig] = {}
        self.segmenters: Dict[str, asyncio.subprocess.Process] = {}
        self.rolling: Dict[str, bool] = {}
        self.active: Dict[str, ActiveRecording] = {}
        self.completed: List[ActiveRecording] = []
        self._merge_workers: List[asyncio.Task] = []
        # Dauer-Snapshot (11.12., Mikes Auftrag): eigenständige
        # Standbild-Aufnahme, unabhängig von der Motion-Erkennung.
        # Schreibt in denselben Store wie Motion (motion/<cam>/<cam>_*.jpg)
        # → Zeitraffer-Export und Historie sehen die Bilder ohne Änderung.
        self.snapshots_dir = self.root / "motion"
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.snap_processes: Dict[str, asyncio.subprocess.Process] = {}
        self.snap_tasks: Dict[str, asyncio.Task] = {}
        self.snap_intervals: Dict[str, float] = {}
        self.snap_counts: Dict[str, int] = {}
        self.snap_last: Dict[str, float] = {}
        # Kontext-Regeln (22.11.): optional — taggt Events mit dem gültigen
        # Zeitfenster-Label (wird in app.py gesetzt, analog motion.rule_engine).
        self.rule_engine = None
        # Transport-Fallback-Callback (24.11.): wird von app.py gesetzt,
        # persistiert den gelernten Transport in die Kamera-Config, damit
        # Motion/KI/MJPEG/Probe automatisch mitziehen.
        self.on_transport_change: Optional[Callable] = None

    # --- Verwaltung -----------------------------------------------------

    def configure(self, cam_id: str, config: RecordConfig) -> None:
        self.configs[cam_id] = config

    # --- Dauer-Snapshot (11.12., Mikes Auftrag) ------------------------
    # Standbild-Aufnahme im Aufnahme-Menü, unabhängig von Motion. Wie
    # Motion schreibt sie JPEGs nach motion/<cam>/ — dieselbe Quelle, die
    # der Zeitraffer-Export (collect_snapshots) und die Historie lesen.
    # 16.12. (Mikes Wunsch): Dauer-/Einmal-Snapshots tragen zusätzlich den
    # Marker „_snap_“ vor dem Epoch-Zeitstempel im Dateinamen:
    #   <cam>_<YYYYMMDD>_<HHMMSS>_<epoch>.jpg        → Motion
    #   <cam>_<YYYYMMDD>_<HHMMSS>_snap_<epoch>.jpg   → Snapshot
    # Die Chronik (/api/events/history) markiert sie damit als eigene Art
    # (Badge „Snapshot“, nicht „Motion“). Der Zeitraffer-Export parst nur
    # das Epoch-Ende und bleibt unverändert. Die Parser im API-Layer
    # verstehen beide Formate (Alt-Dateien ohne Marker = Motion).

    def snapshot_active(self, cam_id: str) -> bool:
        proc = self.snap_processes.get(cam_id)
        return bool(proc and proc.returncode is None)

    def snap_dir(self, cam_id: str) -> Path:
        """Zielordner — bewusst derselbe wie Motion (geteilte Historie);
        die Art wird über den _snap_-Namensmarker erkennbar, nicht über
        einen eigenen Ordner (Zeitraffer + Chronik lesen weiter dieselbe
        Quelle)."""
        p = self.snapshots_dir / cam_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def snapshot_status(self, cam_id: str) -> dict:
        return {
            "active": self.snapshot_active(cam_id),
            "interval_s": self.snap_intervals.get(cam_id, 0.0),
            "count": self.snap_counts.get(cam_id, 0),
            "last": self.snap_last.get(cam_id),
        }

    async def start_snapshot(self, cam_id: str, rtsp_url: str,
                             interval_s: float = 10.0,
                             rtsp_args: Optional[List[str]] = None) -> bool:
        """Dauer-Snapshot starten (2–3600 s). Läuft ein FFmpeg als
        MJPEG-Dauerpipeline; gespeichert wird im Intervall (Frames
        zwischendrin werden verworfen) — kein ffmpeg-Prozess pro Bild."""
        interval = float(interval_s or 0)
        if interval < 2 or interval > 3600:
            interval = 0.0
        if self.snapshot_active(cam_id):
            # Neu setzen (anderes Intervall) → alten Lauf stoppen
            await self.stop_snapshot(cam_id)
        if interval <= 0:
            self.snap_intervals.pop(cam_id, None)
            return False
        self.snap_intervals[cam_id] = interval
        self.snap_counts[cam_id] = 0
        # Transport aus der Camera-Konfiguration (rtsp_args-Liste) —
        # robust extrahiert, sonst tcp.
        transport = "tcp"
        if rtsp_args:
            for i, a in enumerate(rtsp_args):
                if a == "-rtsp_transport" and i + 1 < len(rtsp_args):
                    transport = rtsp_args[i + 1]
                    break
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
               "-rtsp_transport", transport,
               "-i", rtsp_url,
               "-vf", f"scale={SNAPSHOT_WIDTH}:-2",
               "-q:v", "4",
               "-strict", "-2",  # 15.12.: Limited-Ranges-YUV akzeptieren (MJPEG rc=234)
               "-f", "mpjpeg", "-"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except Exception as exc:
            logger.error("Dauer-Snapshot %s: ffmpeg-Start fehlgeschlagen: %s",
                         cam_id, exc)
            self.snap_intervals.pop(cam_id, None)
            return False
        self.snap_processes[cam_id] = proc
        self.snap_tasks[cam_id] = asyncio.create_task(
            self._snapshot_loop(cam_id, interval))
        logger.info("Dauer-Snapshot gestartet: %s (alle %.0fs)",
                    cam_id, interval)
        return True

    async def stop_snapshot(self, cam_id: str) -> None:
        task = self.snap_tasks.pop(cam_id, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        proc = self.snap_processes.pop(cam_id, None)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except (ProcessLookupError, OSError):
                pass
        self.snap_intervals.pop(cam_id, None)
        logger.info("Dauer-Snapshot gestoppt: %s", cam_id)

    async def snapshot_now(self, cam_id: str, rtsp_url: str,
                           rtsp_args: Optional[List[str]] = None) -> dict:
        """Einmal-Standbild sofort (11.12., Mikes Auftrag).

        Zuerst aus dem Ring-Buffer extrahieren (keine Kamera-Session
        nötig, funktioniert auch ohne MediaMTX-Proxy).
        Bei fehlendem/leeren Buffer: RTSP-Direktabfrage als Fallback.
        Rückgabe: {ok, name} oder {ok:false, error}.
        """
        # 1. Puffer-Versuch (keine eigene Kamera-Session)
        res = await self.snapshot_from_buffer(cam_id)
        if res.get("ok"):
            res["source"] = "buffer"
            return res
        # 2. RTSP-Fallback
        transport = "tcp"
        if rtsp_args:
            for k, a in enumerate(rtsp_args):
                if a == "-rtsp_transport" and k + 1 < len(rtsp_args):
                    transport = rtsp_args[k + 1]
                    break
        out_dir = self.snap_dir(cam_id)
        tmp = Path("/tmp") / f"snapnow_{cam_id}_{int(time.time()*1000)}.jpg"
        try:
            proc = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-rtsp_transport", transport, "-i", rtsp_url,
                "-vf", f"scale={SNAPSHOT_WIDTH}:-2",
                "-frames:v", "1", "-q:v", "4", str(tmp),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            try:
                _, err = await asyncio.wait_for(proc.communicate(), timeout=20)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                return {"ok": False, "error": "Zeitüberschreitung (Kamera?)"}
            if not tmp.exists() or tmp.stat().st_size < 100:
                detail = (err or b"").decode(errors="replace").strip()[:200]
                return {"ok": False,
                        "error": "Kein Frame erhalten" +
                                 (f" ({detail})" if detail else "")}
            now = time.time()
            name = (f"{cam_id}_"
                    f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}"
                    f"_snap_{int(now)}.jpg")
            (out_dir / name).write_bytes(tmp.read_bytes())
            self.snap_counts[cam_id] = self.snap_counts.get(cam_id, 0) + 1
            self.snap_last[cam_id] = now
            return {"ok": True, "name": name, "cam_id": cam_id,
                    "time": time.strftime("%d.%m. %H:%M:%S",
                                          time.localtime(now))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    async def snapshot_from_buffer(self, cam_id: str) -> dict:
        """Einzelnes Standbild aus dem Ring-Buffer extrahieren (24.12.).

        Nutzt das neueste verfügbare TS-Segment im Rolling-Buffer
        (<recordings>/buffer/<cam>/) statt eine eigene Kamera-Session
        zu öffnen. Damit läuft der Snapshot auch ohne
        MediaMTX-Proxy / ohne parallele RTSP-Session.

        Rückgabe: {ok, name} oder {ok:false, error}.
        """
        buf_dir = self.cam_buffer_dir(cam_id)
        segs = sorted(buf_dir.glob("seg_*.ts"), key=lambda p: p.stat().st_mtime)
        if not segs:
            return {"ok": False, "error": "Kein Buffer-Segment vorhanden"}
        src = segs[-1]  # neustes Segment
        out_dir = self.snap_dir(cam_id)
        tmp = Path("/tmp") / f"snapnow_{cam_id}_{int(time.time()*1000)}.jpg"
        try:
            proc = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-i", str(src),
                "-frames:v", "1", "-q:v", "4", str(tmp),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            try:
                _, err = await asyncio.wait_for(proc.communicate(), timeout=15)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                return {"ok": False, "error": "Zeitüberschreitung (Buffer?)"}
            if not tmp.exists() or tmp.stat().st_size < 100:
                detail = (err or b"").decode(errors="replace").strip()[:200]
                return {"ok": False,
                        "error": "Kein Frame aus Buffer erhalten" +
                                 (f" ({detail})" if detail else "")}
            now = time.time()
            name = (f"{cam_id}_"
                    f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}"
                    f"_snap_{int(now)}.jpg")
            (out_dir / name).write_bytes(tmp.read_bytes())
            self.snap_counts[cam_id] = self.snap_counts.get(cam_id, 0) + 1
            self.snap_last[cam_id] = now
            return {"ok": True, "name": name, "cam_id": cam_id,
                    "time": time.strftime("%d.%m. %H:%M:%S",
                                          time.localtime(now)),
                    "source": "buffer"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    async def _snapshot_loop(self, cam_id: str, interval: float) -> None:
        """Dauer-Snapshot: bevorzugt aus Ring-Buffer (keine eigene
        Kamera-Session nötig). Wenn kein Buffer verfügbar, Fallback auf
        MJPEG-Pipe (alte Logik, setzt laufenden ffmpeg-Prozess voraus)."""
        last_saved = 0.0
        try:
            while True:
                now = time.time()
                if now - last_saved < interval:
                    await asyncio.sleep(0.5)
                    continue

                # 1. Puffer-Versuch (keine eigene Kamera-Session)
                res = await self.snapshot_from_buffer(cam_id)
                if res.get("ok"):
                    last_saved = now
                    continue

                # 2. Fallback: MJPEG-Pipe (nur wenn ffmpeg läuft)
                proc = self.snap_processes.get(cam_id)
                if proc is None:
                    # Weder Buffer noch Pipe – warte auf Buffer
                    await asyncio.sleep(1.0)
                    continue

                buf = b""
                try:
                    while proc.returncode is None:
                        chunk = await proc.stdout.read(8192)
                        if not chunk:
                            break
                        buf += chunk
                        while True:
                            start = buf.find(b"\xff\xd8")
                            end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                            if start < 0 or end < 0:
                                break
                            frame = buf[start:end + 2]
                            buf = buf[end + 2:]
                            if len(frame) < 100:
                                continue
                            now = time.time()
                            if now - last_saved < interval:
                                continue
                            last_saved = now
                            name = (f"{cam_id}_"
                                    f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}"
                                    f"_snap_{int(now)}.jpg")
                            try:
                                (self.snap_dir(cam_id) / name).write_bytes(frame)
                                self.snap_counts[cam_id] = \
                                    self.snap_counts.get(cam_id, 0) + 1
                                self.snap_last[cam_id] = now
                            except OSError as exc:
                                logger.warning("Dauer-Snapshot %s: Schreiben "
                                               "fehlgeschlagen: %s", name, exc)
                        if len(buf) > 2_000_000:
                            buf = b""
                    break  # Pipe-Ende → Schleife beenden (Buffer-Versuch läuft weiter)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Dauer-Snapshot-Loop %s: %s", cam_id, exc)
                    await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Dauer-Snapshot-Loop %s: %s", cam_id, exc)
        finally:
            logger.info("Dauer-Snapshot-Loop beendet: %s", cam_id)

    def cam_buffer_dir(self, cam_id: str) -> Path:
        p = self.buffer_dir / cam_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def cam_events_dir(self, cam_id: str) -> Path:
        p = self.events_dir / cam_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def rolling_active(self, cam_id: str) -> bool:
        proc = self.segmenters.get(cam_id)
        return bool(proc and proc.returncode is None)

    def is_recording(self, cam_id: str) -> bool:
        return cam_id in self.active

    # --- Ringpuffer-Segmentierer ----------------------------------------

    # --- Transport-Fallback (24.11., Mikes .61-Zicken) ---------------------
    # GLY/NAV-Kameras wechseln nach Reboot/Stromkick die Funktion des
    # Transports (24.11.: nach dem Kick lief nur TCP, davor UDP) — hart
    # konfiguriert = toter Buffer mit laufendem, aber datenlosem ffmpeg.
    # Deshalb: Segmentierer mit dem konfigurierten Transport starten und
    # kurz VERIFIZIEREN (Prozess lebt + erstes Segment an?). Fällt er,
    # nächster Transport; der Gewinner wird über on_transport_change
    # in die Kamera-Config persistiert (alle anderen Konsumenten —
    # Motion/KI/MJPEG/Probe — nutzen cam.rtsp_transport via rtsp_args).
    VERIFY_S = 12.0
    TRANSPORTS = ("tcp", "udp")

    async def _try_segmenter(self, cam_id: str, rtsp_url: str,
                             cfg: RecordConfig, transport: str,
                             has_audio: bool = True,
                             encode: bool = False) -> tuple:
        """Segmentierer mit EINEM Transport starten und verifizieren.

        Liefert (ok, proc, error). ok=True heißt: Prozess übersteht das
        Fenster UND schreibt Segmente. Bei ok=False ist der Prozess
        sauber beendet (kein Zombie, kein halbes Segment im Ring).
        """
        buf = self.cam_buffer_dir(cam_id)
        for old in buf.glob("seg_*.ts"):
            old.unlink(missing_ok=True)
        # Audio nur, wenn die Quelle eine Tonspur hat (12.12.): Kameras ohne
        # Audio (z. B. fuzo) brachen den Segmentierer sonst still ab
        # ("keine Ausgabe"), weil -c:a aac ohne Audio-Stream nichts zu
        # kodieren fand.
        # Ton nur kopieren, nicht neu kodieren (12.12.): Der AAC-Transcode
        # blockierte bei der GLY/NAV (.61, 8-kHz-AAC) den ganzen Segmentierer
        # ("keine Ausgabe"), obwohl Video einwandfrei lief. -c:a copy nimmt
        # den Strom wie er kommt (MPEG-TS kann alles, was RTSP liefert).
        audio_args = ["-c:a", "copy"] if has_audio else []
        # Video: standardmäßig COPY (12.12.). Der Re-Encode blockierte bei
        # der GLY/NAV (.61) den ganzen Segmentierer, obwohl das Bild über den
        # Proxy einwandfrei läuft — Re-Encoding ist hier reine Verlustleistung
        # und ein zusätzlicher Risikopfad. Nur wenn eine Quelle kein
        # MPEG-TS-taugliches Video liefert, wird neu kodiert (encode=True).
        if encode:
            # Explizites Video-Mapping (12.12.): nur so greift -an/-c:a
            # zuverlaessig getrennt vom Bild.
            video_args = ["-map", "0:v", "-c:v", "libx264", "-preset", "veryfast",
                          "-tune", "zerolatency", "-g", "48",
                          "-pix_fmt", "yuv420p"]
        else:
            video_args = ["-map", "0:v", "-c:v", "copy"]
        cmd = _ffmpeg_base(rtsp_url, ["-rtsp_transport", transport]) + [
            *video_args,
            *audio_args,
            "-f", "segment",
            "-segment_time", str(cfg.segment_time),
            "-segment_format", "mpegts",
            "-reset_timestamps", "1",
            "-strftime", "0",
            str(buf / "seg_%06d.ts"),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL,
            # stderr als PIPE (nicht DEVNULL wie im Dauerbetrieb): hier
            # müssen wir die Fehlermeldung haben — und das Fenster ist
            # kurz genug, dass die Pipe (loglevel error) nicht voll läuft.
            stderr=asyncio.subprocess.PIPE)

        async def _drain():
            try:
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    t = line.decode(errors="replace").strip()
                    if t:
                        err_lines.append(t)
                        if len(err_lines) > 200:   # Cap: Dauerrun ist
                            err_lines.pop(0)       # kein Speicher-Leak
            except Exception:
                pass

        err_lines: List[str] = []
        drain = asyncio.create_task(_drain())
        deadline = time.time() + self.VERIFY_S
        ok = False
        try:
            while time.time() < deadline:
                if proc.returncode is not None:
                    break                      # tot (Invalid data & Co.)
                if list(buf.glob("seg_*.ts")):
                    ok = True                  # erstes Segment da
                    break
                await asyncio.sleep(0.5)
            if not ok and proc.returncode is None:
                # Läuft weiter, liefert aber kein Segment im Fenster
                await asyncio.sleep(max(0.0, deadline - time.time()))
        finally:
            if not ok:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                try:
                    await proc.wait()
                except ProcessLookupError:
                    pass
                # Fehlerzeilen kurz flushen (Pipe ist leer, sobald ffmpeg tot)
                try:
                    await asyncio.wait_for(drain, timeout=2.0)
                except (asyncio.TimeoutError, Exception):
                    pass
            # ok=True: drain läuft im Hintergrund WEITER (nicht awaiten!
            # sonst würde start_rolling auf den Prozess-Tod warten). Samml
            # die stderr-Zeilen bis der Segmentierer stirbt — bei Bedarf
            # per err_lines-/Log-Extension lesbar.
        return ok, proc, " | ".join(err_lines[-3:])

    async def start_rolling(self, cam_id: str, rtsp_url: str,
                            config: Optional[RecordConfig] = None,
                            rtsp_args: Optional[List[str]] = None,
                            has_audio: bool = True) -> bool:
        if self.rolling_active(cam_id):
            return True
        if config is not None:
            self.configs[cam_id] = config
        cfg = self.configs.setdefault(cam_id, RecordConfig())

        # Transport-Reihenfolge: konfiguriert zuerst, dann der andere.
        preferred = "tcp"
        if rtsp_args:
            for i, a in enumerate(rtsp_args):
                if a == "-rtsp_transport" and i + 1 < len(rtsp_args):
                    preferred = rtsp_args[i + 1]
        order = [preferred] + [t for t in self.TRANSPORTS if t != preferred]

        for transport in order:
            ok, proc, err = await self._try_segmenter(
                cam_id, rtsp_url, cfg, transport, has_audio=has_audio)
            if not ok and has_audio:
                # Ton-Track unbrauchbar (12.12., GLY/NAV .61: AAC bricht den
                # Segmentierer ab). Bild ist wichtiger als Ton → ohne Ton
                # erneut versuchen, und zwar direkt für alle Transporte.
                logger.warning("Segmentierer %s (%s): mit Ton gescheitert "
                               "(%s) — neuer Versuch ohne Ton",
                               cam_id, transport, err or "keine Ausgabe")
                ok, proc, err = await self._try_segmenter(
                    cam_id, rtsp_url, cfg, transport, has_audio=False)
            if ok:
                self.segmenters[cam_id] = proc
                logger.info("Ringpuffer-Segmentierer gestartet: %s "
                            "(transport=%s)", cam_id, transport)
                if transport != preferred and self.on_transport_change:
                    logger.warning("Transport-Fallback %s: %s statt %s "
                                   "gewonnen — persistiere in Kamera-Config",
                                   cam_id, transport, preferred)
                    try:
                        await self.on_transport_change(cam_id, transport)
                    except Exception as exc:
                        logger.warning("on_transport_change fehlgeschlagen: %s", exc)
                return True
            logger.warning("Segmentierer-Versuch %s (%s) fehlgeschlagen: %s",
                           cam_id, transport, err or "keine Ausgabe")
        logger.error("Segmentierer %s: ALLE Transport-Versuche fehlgeschlagen",
                     cam_id)
        return False

    async def stop_rolling(self, cam_id: str) -> None:
        proc = self.segmenters.pop(cam_id, None)
        self.rolling.pop(cam_id, None)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        logger.info("Ringpuffer gestoppt: %s", cam_id)

    def _buffer_segments(self, cam_id: str, count: int) -> List[Path]:
        buf = self.cam_buffer_dir(cam_id)
        segs = sorted(buf.glob("seg_*.ts"))
        # Nur abgeschlossene Segmente: ein Segment ist "fertig", wenn ein
        # neueres existiert (das aktive wird vom Schreiber evtl. noch befüllt).
        return segs[:-1][-count:] if len(segs) > 1 else []

    def get_dvr_segments(self, cam_id: str) -> List[dict]:
        """Rolling-Buffer-Segmente, chronologisch (23.11., DVR-Modus).

        Für den Timeline-DVR-Modus: das komplette Roll-Fenster als
        seekbare VOD (statt nur des 60s-HLS-Live-Fensters). Liefert
        [{name, mtime}] — das aktiv geschriebene Segment (letztes) wird
        wie in _buffer_segments ausgeschlossen, weil es unvollständig sein
        kann. mtime = Zeitstempel am Ende des Segments (ffmpeg schreib-
        zeitpunkt), die Basis für Fenster-Anfang/-Ende im API-Report.
        """
        buf = self.cam_buffer_dir(cam_id)
        out: List[dict] = []
        if not buf.is_dir():
            return out
        try:
            segs = sorted(buf.glob("seg_*.ts"), key=lambda p: p.stat().st_mtime)
        except OSError:
            return out
        if len(segs) > 1:
            segs = segs[:-1]
        for p in segs:
            try:
                out.append({"name": p.name, "mtime": p.stat().st_mtime})
            except OSError:
                continue
        return out

    # --- Alarm-Aufzeichnung ----------------------------------------------

    async def trigger(self, cam_id: str, rtsp_url: str, reason: str = "motion",
                      post_buffer_s: Optional[float] = None,
                      rtsp_args: Optional[List[str]] = None) -> dict:
        cfg = self.configs.setdefault(cam_id, RecordConfig())
        post = float(post_buffer_s if post_buffer_s is not None else cfg.post_buffer_s)

        if self.is_recording(cam_id):
            return {"ok": False, "reason": "Aufnahme läuft bereits",
                    "event_id": self.active[cam_id].event_id}

        # Ringpuffer muss laufen, sonst gibt es keinen Pre-Buffer
        if not self.rolling_active(cam_id):
            await self.start_rolling(cam_id, rtsp_url, cfg, rtsp_args=rtsp_args)

        ts = time.strftime("%Y%m%d_%H%M%S", time.localtime())
        event_id = f"{cam_id}_{ts}_{int(time.time())}"
        ev_dir = self.cam_events_dir(cam_id) / event_id
        ev_dir.mkdir(parents=True, exist_ok=True)

        # Pre-Buffer: letzte N fertige Segmente kopieren
        pre_files: List[str] = []
        for seg in self._buffer_segments(cam_id, cfg.pre_segments):
            target = ev_dir / f"pre_{seg.name}"
            try:
                target.write_bytes(seg.read_bytes())
                pre_files.append(target.name)
            except OSError as exc:
                logger.warning("Pre-Buffer-Kopie fehlgeschlagen %s: %s", seg, exc)

        rec = ActiveRecording(
            event_id=event_id, cam_id=cam_id, started_at=time.time(),
            post_s=post, pre_files=pre_files,
        )

        # Metadaten: Auslöser (motion/ki/manual) für spätere Auswertung
        meta = {
            "event_id": event_id,
            "cam_id": cam_id,
            "reason": reason,
            "started_at": rec.started_at,
            "post_s": post,
        }
        # Kontext-Regeln (22.11.): gültiges Zeitfenster-Label mitspeichern
        # (z. B. "Nachtmodus") — erscheint in Historie & UI.
        if self.rule_engine is not None:
            labels = self.rule_engine.evaluate(cam_id).labels
            if labels:
                meta["rule_labels"] = labels
        (ev_dir / "meta.json").write_text(json.dumps(
            meta, indent=2, ensure_ascii=False), encoding="utf-8")

        # Post-Buffer als MP4 aufnehmen
        post_name = "post_buffer.mp4"
        cmd = _ffmpeg_base(rtsp_url, rtsp_args) + [
            "-t", str(post),
            "-c:v", "libx264", "-preset", "veryfast",
            "-g", "48", "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-movflags", "+faststart",
            str(ev_dir / post_name),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL,
                # stderr DEVNULL: siehe Ringpuffer-Kommentar oben
                stderr=asyncio.subprocess.DEVNULL,
            )
            rec.process = proc
            self.active[cam_id] = rec
            asyncio.create_task(self._watch(cam_id, rec, ev_dir))
            logger.info("Aufnahme gestartet: %s (post=%ss, pre=%s Segmente)",
                        event_id, post, len(pre_files))
            return {
                "ok": True, "event_id": event_id, "cam_id": cam_id,
                "post_s": post, "pre_segments": len(pre_files),
                "pre_seconds": len(pre_files) * cfg.segment_time,
            }
        except Exception as exc:
            rec.error = str(exc)
            logger.error("Aufnahme-Start fehlgeschlagen %s: %s", cam_id, exc)
            return {"ok": False, "reason": str(exc)}

    async def _watch(self, cam_id: str, rec: ActiveRecording, ev_dir: Path) -> None:
        proc = rec.process
        if not proc:
            return
        try:
            await proc.wait()
        except Exception as exc:
            rec.error = str(exc)
        rec.finished_at = time.time()
        rec.post_file = "post_buffer.mp4"
        post_path = ev_dir / rec.post_file
        # Mindestgröße für gültigen MP4-Container (~2 KB; leere = 48 Bytes)
        if post_path.exists() and post_path.stat().st_size > 2048:
            # Pre + Post zu einem Clip zusammenfügen
            task = asyncio.create_task(self._merge(cam_id, rec, ev_dir))
            self._merge_workers.append(task)
        else:
            rec.error = "Post-Buffer ungültig/leer (Stream brach ab)"
            logger.warning("Event %s: leerer Post-Buffer (%s Bytes)",
                           rec.event_id, post_path.stat().st_size if post_path.exists() else 0)
            # Pre-Buffer allein ist kein Event: Verzeichnis als failed markieren
            marker = ev_dir / "FAILED.txt"
            marker.write_text(rec.error, encoding="utf-8")
        self.active.pop(cam_id, None)
        self.completed.append(rec)

    async def _merge(self, cam_id: str, rec: ActiveRecording, ev_dir: Path) -> None:
        """Concat: Pre-Segmente + Post-MP4 → ein MP4 (best effort)."""
        try:
            post_ts = ev_dir / "post_buffer.ts"
            # Post-MP4 → TS (gleicher Codec → copy)
            conv = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-i", str(ev_dir / rec.post_file),
                "-c", "copy", "-bsf:v", "h264_mp4toannexb", "-f", "mpegts",
                str(post_ts),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await conv.wait()

            list_file = ev_dir / "concat.txt"
            lines = [f"file '{ev_dir / name}'" for name in rec.pre_files]
            lines.append(f"file '{post_ts}'")
            list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

            merged = ev_dir / "event_full.mp4"
            m = await asyncio.create_subprocess_exec(
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c", "copy", "-movflags", "+faststart",
                str(merged),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            rc = await m.wait()
            if rc == 0 and merged.exists():
                rec.merged_file = merged.name
                logger.info("Event-Clip gemergt: %s/%s", cam_id, rec.event_id)
            else:
                logger.warning("Merge fehlgeschlagen für %s (rc=%s)", rec.event_id, rc)
            # Temporärdatei aufräumen
            post_ts.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Merge-Fehler %s: %s", rec.event_id, exc)

    # --- Abfragen --------------------------------------------------------

    def list_events(self, cam_id: Optional[str] = None, limit: int = 30) -> List[dict]:
        entries: List[dict] = []
        dirs = self.events_dir.glob("*/*")
        for d in dirs:
            if not d.is_dir() or (cam_id and d.parent.name != cam_id):
                continue
            files = {f.name: f.stat().st_size for f in d.iterdir() if f.is_file()}
            # Auslöser aus Metadaten (Default "motion" für Alt-Events)
            reason = "motion"
            rule_labels: List[str] = []
            meta_file = d / "meta.json"
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    reason = meta.get("reason", "motion")
                    rule_labels = meta.get("rule_labels", [])
                except Exception as exc:
                    logger.warning("meta.json unlesbar %s: %s", d.name, exc)
            entries.append({
                "cam_id": d.parent.name,
                "event_id": d.name,
                "reason": reason,
                "rule_labels": rule_labels,
                "pre_segments": sum(1 for f in files if f.startswith("pre_")),
                "post": "post_buffer.mp4" in files,
                "merged": "event_full.mp4" in files,
                "size_bytes": sum(files.values()),
                "files": files,
                "mtime": int(d.stat().st_mtime),
            })
        entries.sort(key=lambda e: e["mtime"], reverse=True)
        return entries[:limit]

    async def stop_all(self) -> None:
        for cam_id in list(self.segmenters.keys()):
            await self.stop_rolling(cam_id)
        for cam_id in list(self.snap_processes.keys()):
            await self.stop_snapshot(cam_id)
        for rec in list(self.active.values()):
            if rec.process and rec.process.returncode is None:
                try:
                    rec.process.kill()
                except ProcessLookupError:
                    pass
        for t in self._merge_workers:
            if not t.done():
                t.cancel()
