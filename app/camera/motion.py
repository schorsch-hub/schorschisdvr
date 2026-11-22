"""Bewegungserkennung (Baustein 2 des SchorschisDVR).

Frame-Differenzierung mit OpenCV: Vergleicht aufeinanderfolgende Frames,
findet zusammenhängende Bewegungsregionen (Contours) und erzeugt Events
mit Cooldown, Coverage und Bounding-Box. Optionaler Snapshot pro Event.
"""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Dict, List, Optional

import cv2
import numpy as np

from camera.zones import ZoneStore

logger = logging.getLogger("motion")


@dataclass
class MotionConfig:
    sensitivity: int = 50    # 1-100, höher = empfindlicher
    min_area: int = 500      # minimale Contour-Fläche in Pixeln
    cooldown_s: float = 2.0  # Mindestabstand zwischen Events
    frame_skip: int = 2      # jedes N-te Frame vergleichen
    snapshot: bool = True    # JPEG-Snapshot bei Event speichern
    # Dauer-Snapshot (20.11., Mikes Wunsch): alle N Sekunden ein Standbild
    # — unabhängig von Bewegung. 0 = aus (Default). Speicherort identisch
    # mit Motion-Snapshots → Zeitraffer-Endpoint kann beide Arten nutzen.
    timelapse_interval_s: float = 0.0


@dataclass
class MotionEvent:
    ts: float
    cam_id: str
    coverage: float
    bbox: tuple  # (x, y, w, h)
    snapshot: Optional[str] = None


class MotionDetector:
    """Frame-Diff-basierte Bewegungserkennung (optional zonen-beschränkt)."""

    def __init__(self, config: MotionConfig, mask: Optional[np.ndarray] = None):
        self.config = config
        self.mask = mask  # uint8 0/255; None = ganzes Bild
        self._prev_gray: Optional[np.ndarray] = None
        self.frame_index = 0
        # Kontext-Regeln (22.11.): effektive Sensitivität, die der Loop aus
        # der Rule-Engine einspeist. None = Config-Wert gilt unverändert.
        self.sensitivity_override: Optional[int] = None
    def set_mask(self, mask: Optional[np.ndarray]) -> None:
        """Zone-Maske zur Laufzeit tauschen (None = ganzes Bild)."""
        self.mask = mask

    def _threshold(self) -> int:
        # Empfindlichkeit 1..100 -> Schwellwert 60..5 (höher sens = niedriger threshold)
        # Kontext-Regeln (22.11.): sensitiv_override erlaubt den Loop einen
        # tageszeitabhängigen Wert einzuspeisen (z. B. Nacht +15).
        sens = self.config.sensitivity
        if self.sensitivity_override is not None:
            sens = max(1, min(100, self.sensitivity_override))
        return max(5, min(60, int(60 - (sens / 100) * 55)))

    def process(self, frame_bgr: np.ndarray) -> Optional[tuple]:
        """Gibt (coverage, bbox) zurück, wenn Bewegung erkannt wurde."""
        self.frame_index += 1
        if self.frame_index % self.config.frame_skip:
            return None

        gray = cv2.GaussianBlur(
            cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), (21, 21), 0
        )
        if self._prev_gray is None or gray.shape != self._prev_gray.shape:
            self._prev_gray = gray
            return None

        delta = cv2.absdiff(self._prev_gray, gray)
        thresh = cv2.threshold(delta, self._threshold(), 255, cv2.THRESH_BINARY)[1]
        thresh = cv2.dilate(thresh, None, iterations=2)
        self._prev_gray = gray

        # Zonen-Maske: nur Bewegung innerhalb der Zonen zählt
        if self.mask is not None and self.mask.shape == thresh.shape:
            thresh = cv2.bitwise_and(thresh, thresh, mask=self.mask)

        contours, _ = cv2.findContours(
            thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        best_bbox, best_area, total_area = None, 0, 0
        # Fläche der Maske statt des ganzen Frames: prozentuale Aussage
        # bezieht sich auf die überwachten Zonen
        if self.mask is not None and self.mask.shape == gray.shape:
            monitored = int(np.count_nonzero(self.mask))
        else:
            monitored = gray.shape[0] * gray.shape[1]
        for c in contours:
            area = cv2.contourArea(c)
            total_area += area
            if area > best_area:
                best_area, best_bbox = area, cv2.boundingRect(c)

        if best_bbox is None or best_area < self.config.min_area:
            return None
        return min(1.0, total_area / max(1, monitored)), best_bbox


class MotionManager:
    """Detektions-Schleifen pro Kamera + Event-Ringpuffer + Snapshots."""

    def __init__(self, recordings_dir: Path, detector_width: int = 640,
                 zone_store: Optional[ZoneStore] = None):
        self.detector_width = detector_width
        self.motion_dir = Path(recordings_dir) / "motion"
        self.motion_dir.mkdir(parents=True, exist_ok=True)
        self.tasks: Dict[str, asyncio.Task] = {}
        self.processes: Dict[str, asyncio.subprocess.Process] = {}
        self.detectors: Dict[str, MotionDetector] = {}
        self.configs: Dict[str, MotionConfig] = {}
        self.events: Dict[str, Deque[MotionEvent]] = {}
        self.max_events = 200
        # Optionaler Event-Callback: coroutine fn(cam_id, coverage, bbox)
        self.on_event: Optional[object] = None
        # Zonen (Baustein 5): Masken je Kamera; None = ganzes Bild
        self.zone_store = zone_store
        self.active_zones: Dict[str, bool] = {}  # cam_id -> Zonen aktiv?
        # Kontext-Regeln (22.11.): liefert tageszeitabhängige
        # Sensitivitäts-Boosts. Optionaler Referenz; None = keine Regeln.
        self.rule_engine = None

    # --- Verwaltung -----------------------------------------------------

    def is_running(self, cam_id: str) -> bool:
        task = self.tasks.get(cam_id)
        return bool(task and not task.done())

    def configure(self, cam_id: str, config: MotionConfig) -> None:
        self.configs[cam_id] = config

    def event_count(self, cam_id: str) -> int:
        return len(self.events.get(cam_id, ()))

    def refresh_rule_sensitivity(self, cam_id: str) -> None:
        """Kontext-Regeln (22.11.): tageszeitabhängige Sensitivität für den
        laufenden Detektor einspeisen. Alle ~30s vom Loop aufgerufen —
        Regeln, die z. B. um 22:00 anspringen, greifen ohne Neustart."""
        if self.rule_engine is None:
            det = self.detectors.get(cam_id)
            if det is not None:
                det.sensitivity_override = None
            return
        cfg = self.configs.get(cam_id)
        det = self.detectors.get(cam_id)
        if cfg is None or det is None:
            return
        eff = self.rule_engine.effective_sensitivity(
            cam_id, cfg.sensitivity)
        det.sensitivity_override = eff if eff != cfg.sensitivity else None

    def last_event(self, cam_id: str) -> Optional[MotionEvent]:
        ev = self.events.get(cam_id)
        return ev[-1] if ev else None

    def recent_events(self, cam_id: Optional[str] = None, limit: int = 50) -> List[dict]:
        items: List[MotionEvent] = []
        if cam_id:
            items.extend(self.events.get(cam_id, ()))
        else:
            for evs in self.events.values():
                items.extend(evs)
        items = sorted(items, key=lambda e: e.ts, reverse=True)[:limit]
        return [
            {
                "ts": e.ts,
                "time": time.strftime("%H:%M:%S", time.localtime(e.ts)),
                "cam_id": e.cam_id,
                "coverage": round(e.coverage * 100, 2),
                "bbox": list(e.bbox),
                "snapshot": e.snapshot,
            }
            for e in items
        ]

    # --- Start/Stop -----------------------------------------------------

    async def start(
        self, cam_id: str, rtsp_url: str, config: Optional[MotionConfig] = None,
        rtsp_args: Optional[List[str]] = None
    ) -> bool:
        if self.is_running(cam_id):
            return False
        if config is not None:
            self.configs[cam_id] = config
        cfg = self.configs.get(cam_id) or MotionConfig()
        self.configs[cam_id] = cfg
        # Aktuelle Zonen-Maske (Detektor-Auflösung 640 x n)
        mask = None
        if self.zone_store is not None:
            try:
                mask = self.zone_store.render_mask(
                    cam_id, self.detector_width, self.detector_width * 9 // 16
                )
            except Exception as exc:
                logger.warning("Zonen-Maske Render fehlgeschlagen %s: %s", cam_id, exc)
        self.detectors[cam_id] = MotionDetector(cfg, mask=mask)
        self.events.setdefault(cam_id, deque(maxlen=self.max_events))
        cam_motion_dir = self.motion_dir / cam_id
        cam_motion_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
        ] + list(rtsp_args or ["-rtsp_transport", "tcp"]) + [
            "-i", rtsp_url,
            "-vf", f"scale={self.detector_width}:-2",
            "-q:v", "5",
            "-f", "mpjpeg",
            "-",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                # stderr DEVNULL: die Pipe würde von niemandem gelesen und
                # irgendwann volllaufen → FFMPEG blockiert auf write() und
                # proc.wait() kehrt nie zurück (gleicher Fehler wie in
                # rtsp.py am 8.11.: intermittierend hängende Streams).
                stderr=asyncio.subprocess.DEVNULL,
            )
            self.processes[cam_id] = proc
            self.tasks[cam_id] = asyncio.create_task(self._loop(cam_id, cfg))
            logger.info("Detektion gestartet: %s (%s)", cam_id, rtsp_url)
            return True
        except Exception as exc:
            logger.error("Detektions-Start fehlgeschlagen %s: %s", cam_id, exc)
            return False

    async def stop(self, cam_id: str) -> None:
        task = self.tasks.pop(cam_id, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        proc = self.processes.pop(cam_id, None)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
        self.detectors.pop(cam_id, None)
        logger.info("Detektion gestoppt: %s", cam_id)

    def apply_zones(self, cam_id: str) -> None:
        """Zonen-Maske auf laufenden Detektor anwenden (Hot-Reload).

        Die Maske wird in der ersten Frame-Größe des Detektors gerendert;
        grobe Aspect-Annahme 16:9 (Detector-Scale skaliert auf Breite).
        """
        detector = self.detectors.get(cam_id)
        if detector is None or self.zone_store is None:
            return
        # Zielgröße aus aktuellem Frame ableiten
        target_w, target_h = self.detector_width, self.detector_width * 9 // 16
        try:
            mask = self.zone_store.render_mask(cam_id, target_w, target_h)
            detector.set_mask(mask)
            self.active_zones[cam_id] = mask is not None
            logger.info("Zonen angewendet: %s (aktiv=%s)", cam_id, mask is not None)
        except Exception as exc:
            logger.warning("Zonen-Anwendung fehlgeschlagen %s: %s", cam_id, exc)

    async def stop_all(self) -> None:
        for cam_id in list(self.tasks.keys()):
            await self.stop(cam_id)

    # --- Detektions-Schleife --------------------------------------------

    async def _loop(self, cam_id: str, cfg: MotionConfig) -> None:
        proc = self.processes[cam_id]
        detector = self.detectors[cam_id]
        cam_motion_dir = self.motion_dir / cam_id
        buffer = b""
        last_event_ts = 0.0
        last_tl_ts = 0.0          # letzter Dauer-Snapshot (20.11.)
        last_rule_ts = 0.0        # letzter Kontext-Regel-Refresh (22.11.)
        try:
            while proc.returncode is None:
                chunk = await proc.stdout.read(8192)
                if not chunk:
                    break
                buffer += chunk
                # Kontext-Regeln (22.11.): tageszeitabhängige Sensitivität
                # ~alle 30s frisch aus der Engine ziehen (Regeln können um
                # 22:00 etc. ohne Neustart anfangen zu greifen).
                if time.time() - last_rule_ts >= 30:
                    last_rule_ts = time.time()
                    self.refresh_rule_sensitivity(cam_id)
                while True:
                    start = buffer.find(b"\xff\xd8")
                    end = buffer.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                    if start < 0 or end < 0:
                        break
                    frame_bytes = buffer[start:end + 2]
                    buffer = buffer[end + 2:]
                    if len(frame_bytes) < 100:
                        continue
                    frame = cv2.imdecode(
                        np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR
                    )
                    if frame is None:
                        continue
                    # Dauer-Snapshot (20.11.): alle timelapse_interval_s ein
                    # Standbild OHNE bbox/Rechteck — reines Szene-Bild für
                    # den Zeitraffer. VOR der Motion-Prüfung (dann zählt
                    # auch die Zeit ohne Bewegung ins Video).
                    if cfg.timelapse_interval_s > 0:
                        jetzt_tl = time.time()
                        if jetzt_tl - last_tl_ts >= cfg.timelapse_interval_s:
                            last_tl_ts = jetzt_tl
                            tl_name = (f"{cam_id}_"
                                       f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(jetzt_tl))}"
                                       f"_{int(jetzt_tl)}.jpg")
                            try:
                                cv2.imwrite(str(cam_motion_dir / tl_name), frame)
                            except OSError as exc:
                                logger.warning("Dauer-Snapshot %s fehlgeschlagen: %s",
                                               tl_name, exc)
                    result = detector.process(frame)
                    if result is None:
                        continue
                    coverage, bbox = result
                    now = time.time()
                    if now - last_event_ts < cfg.cooldown_s:
                        continue
                    last_event_ts = now

                    snapshot_name = None
                    if cfg.snapshot:
                        x, y, w, h = bbox
                        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 0, 255), 3)
                        snapshot_name = (
                            f"{cam_id}_{time.strftime('%Y%m%d_%H%M%S')}_{int(now)}.jpg"
                        )
                        cv2.imwrite(str(cam_motion_dir / snapshot_name), frame)
                    self.events[cam_id].append(
                        MotionEvent(
                            ts=now,
                            cam_id=cam_id,
                            coverage=coverage,
                            bbox=bbox,
                            snapshot=snapshot_name,
                        )
                    )
                    # Auto-Trigger (z. B. Alarmaufzeichnung) außerhalb des Loops
                    if self.on_event:
                        try:
                            asyncio.get_running_loop().create_task(
                                self.on_event(cam_id, coverage)
                            )
                        except Exception as exc:
                            logger.warning("Event-Callback fehlgeschlagen: %s", exc)
                    logger.info(
                        "Motion %s: %.2f%% bbox=%s snapshot=%s",
                        cam_id, coverage * 100, bbox, snapshot_name,
                    )
                if len(buffer) > 2_000_000:
                    buffer = b""
        except asyncio.CancelledError:
            logger.info("Detektions-Loop beendet: %s", cam_id)
        except Exception as exc:
            logger.warning("Detektions-Fehler %s: %s", cam_id, exc)
