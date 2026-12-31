"""KI-Objekterkennung fuer SchorschisDVR (YOLO11 via onnxruntime).

Lädt YOLO11n (Opset 21, fuer onnxruntime 1.19 konvertiert), fuehrt
Inferenz auf Frames aus und liefert erkannte Objekte mit Klasse,
Bounding-Box und Confidence. Dient als Alarm-Ausloeser und fuer
Live-Annotation.
"""

import asyncio
import concurrent.futures
import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

try:
    import onnxruntime as ort
    HAS_ORT = True
except ImportError:
    HAS_ORT = False

try:
    from rknnlite.api.rknn_lite import RKNNLite
    HAS_RKNN = True
except ImportError:
    HAS_RKNN = False

logger = logging.getLogger("yolo")

# COCO-Klassen (YOLO11 trainiert auf COCO)
COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train",
    "truck", "boat", "traffic light", "fire hydrant", "stop sign",
    "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep",
    "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard",
    "sports ball", "kite", "baseball bat", "baseball glove", "skateboard",
    "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork",
    "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv",
    "laptop", "mouse", "remote", "keyboard", "cell phone", "microwave",
    "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase",
    "scissors", "teddy bear", "hair drier", "toothbrush",
]


@dataclass
class Detection:
    cls_id: int
    cls_name: str
    confidence: float
    x: int
    y: int
    w: int
    h: int

    def to_dict(self) -> dict:
        return {
            "class": self.cls_name,
            "confidence": round(self.confidence, 3),
            "box": [self.x, self.y, self.w, self.h],
        }


class YoloDetector:
    """Thread-sicherer YOLO11-Detector (onnxruntime, CPU)."""

    def __init__(
        self,
        model_path: str,
        input_size: int = 640,
        conf_threshold: float = 0.4,
        nms_threshold: float = 0.45,
        threads: int = 4,
    ):
        if not HAS_ORT:
            raise RuntimeError("onnxruntime nicht installiert")
        self.model_path = model_path
        self.input_size = input_size
        self.conf_threshold = conf_threshold
        self.nms_threshold = nms_threshold
        self._sessions: Dict[int, ort.InferenceSession] = {}
        self._lock = threading.Lock()
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.log_severity_level = 3
        # Optimierung (11.12.): ORT-Thread-Spin auf 0 — die Inferenz läuft im
        # eigenen Thread-Pool und blockiert dort ohnehin; Spinning-Wartezeiten
        # verbrannten zusätzlich CPU, während die Box mit ffmpeg/MediaMTX
        # beschäftigt ist.
        try:
            so.add_session_config_entry("session.intra_op.allow_spinning", "0")
            so.add_session_config_entry("session.inter_op.allow_spinning", "0")
        except Exception:
            pass
        self._so = so
        self._input_name = ort.InferenceSession(
            model_path, so, providers=["CPUExecutionProvider"]
        ).get_inputs()[0].name
        logger.info("YOLO11 bereit: %s (input %s)", model_path, self._input_name)

    def _session(self) -> ort.InferenceSession:
        tid = threading.get_ident()
        if tid not in self._sessions:
            with self._lock:
                if tid not in self._sessions:
                    self._sessions[tid] = ort.InferenceSession(
                        self.model_path, self._so,
                        providers=["CPUExecutionProvider"])
        return self._sessions[tid]

    def detect(self, frame_bgr: np.ndarray,
               classes: Optional[set] = None) -> Tuple[List[Detection], float]:
        """Objekterkennung auf einem Frame. Gibt (Detections, Inferenz-ms)."""
        if frame_bgr is None or frame_bgr.size == 0:
            return [], 0.0
        t0 = time.time()

        h0, w0 = frame_bgr.shape[:2]
        blob, ratio, pad = self._preprocess(frame_bgr)
        sess = self._session()
        out = sess.run(None, {self._input_name: blob})[0]  # (1, 84, N)
        ms = (time.time() - t0) * 1000

        preds = out[0].T  # (N, 84)
        boxes_xywh = preds[:, :4]
        scores = preds[:, 4:]

        klass_ids = np.argmax(scores, axis=1)
        confs = np.max(scores, axis=1)

        keep = confs >= self.conf_threshold
        if classes:
            allowed = np.array([COCO_CLASSES.index(c) if c in COCO_CLASSES else -1
                                for c in classes])
            klass_ok = np.isin(klass_ids, allowed)
            keep = keep & klass_ok

        if not np.any(keep):
            return [], ms

        boxes_xywh = boxes_xywh[keep]
        klass_ids = klass_ids[keep]
        confs = confs[keep]

        boxes = self._postprocess(boxes_xywh, ratio, pad, w0, h0)

        idxs = cv2.dnn.NMSBoxes(
            boxes.tolist(), confs.tolist(),
            self.conf_threshold, self.nms_threshold)
        results = []
        if len(idxs):
            for i in np.array(idxs).flatten():
                x, y, w, h = boxes[i]
                results.append(Detection(
                    cls_id=int(klass_ids[i]),
                    cls_name=COCO_CLASSES[int(klass_ids[i])],
                    confidence=float(confs[i]),
                    x=int(x), y=int(y), w=int(w), h=int(h),
                ))
        return results, ms

    def _preprocess(self, img: np.ndarray) -> Tuple[np.ndarray, float, Tuple[float, float]]:
        h0, w0 = img.shape[:2]
        r = self.input_size / max(h0, w0)
        nw, nh = int(round(w0 * r)), int(round(h0 * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        pad_w = (self.input_size - nw) / 2
        pad_h = (self.input_size - nh) / 2
        top, bottom = int(round(pad_h - 0.1)), int(round(pad_h + 0.1))
        left, right = int(round(pad_w - 0.1)), int(round(pad_w + 0.1))
        padded = cv2.copyMakeBorder(
            resized, top, bottom, left, right,
            cv2.BORDER_CONSTANT, value=(114, 114, 114))
        blob = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = blob.transpose(2, 0, 1)[None]
        return np.ascontiguousarray(blob), r, (pad_w, pad_h)

    def _postprocess(self, boxes: np.ndarray, r: float, pad: Tuple[float, float],
                     w0: int, h0: int) -> np.ndarray:
        out = boxes.copy()
        out[:, 0] = (boxes[:, 0] - pad[0]) / r
        out[:, 1] = (boxes[:, 1] - pad[1]) / r
        out[:, 2] = boxes[:, 2] / r
        out[:, 3] = boxes[:, 3] / r
        out[:, 0] -= out[:, 2] / 2
        out[:, 1] -= out[:, 3] / 2
        out[:, 0] = np.clip(out[:, 0], 0, w0 - 1)
        out[:, 1] = np.clip(out[:, 1], 0, h0 - 1)
        out[:, 2] = np.clip(out[:, 2], 1, w0 - out[:, 0])
        out[:, 3] = np.clip(out[:, 3], 1, h0 - out[:, 1])
        return out


class YoloNpuDetector:
    """RK3566-NPU-Detector (RKNNLite, INT8-quantisiert).

    31.12. (Mikes GO: NPU auf dem Rock 3C nutzen): Dieselbe detect()-
    Schnittstelle wie YoloDetector, aber Inferenz auf der Rockchip-NPU
    statt CPU. Modell muss im RKNN-Format vorliegen (.rknn, z. B.
    yolov8n.rknn aus dem rknn_model_zoo). Input: NHWC uint8 (quantisiert),
    Output: 9 Tensoren (3 Skalen × box/cls/obj) — eigenes Postprocessing
    (YOLOv8-Style, nicht die ONNX-84-Kanal-Form).

    Thread-Sicherheit: RKNNLite ist nicht thread-safe → ein Detector
    pro Kamera, Inference über einen eigenen Lock serialisiert.
    """

    def __init__(
        self,
        model_path: str,
        input_size: int = 640,
        conf_threshold: float = 0.4,
        nms_threshold: float = 0.45,
    ):
        if not HAS_RKNN:
            raise RuntimeError("rknnlite nicht installiert")
        self.model_path = model_path
        self.input_size = input_size
        self.conf_threshold = conf_threshold
        self.nms_threshold = nms_threshold
        self._lock = threading.Lock()
        self._rknn = RKNNLite()
        ret = self._rknn.load_rknn(model_path)
        if ret != 0:
            raise RuntimeError(f"RKNN-Modell laden fehlgeschlagen: {ret}")
        # RK3566 hat nur einen NPU-Core — core_mask ist nur für
        # RK3588/RK3576; ohne ihn initialisieren.
        ret = self._rknn.init_runtime()
        if ret != 0:
            raise RuntimeError(f"RKNN-Runtime init fehlgeschlagen: {ret}")
        logger.info("YOLO-NPU bereit: %s (input %d)", model_path, input_size)

    def release(self):
        try:
            self._rknn.release()
        except Exception:
            pass

    def detect(self, frame_bgr: np.ndarray,
               classes: Optional[set] = None) -> Tuple[List[Detection], float]:
        """Objekterkennung auf einem Frame (NPU). (Detections, Inferenz-ms)."""
        if frame_bgr is None or frame_bgr.size == 0:
            return [], 0.0
        t0 = time.time()
        h0, w0 = frame_bgr.shape[:2]
        blob, ratio, pad = self._preprocess(frame_bgr)
        with self._lock:
            outs = self._rknn.inference(inputs=[blob])
        ms = (time.time() - t0) * 1000
        if not outs:
            return [], ms
        # YOLOv8-Postprocessing: 3 Skalen (80, 40, 20) × (box, cls, obj)
        results = self._postprocess_yolov8(outs, ratio, pad, w0, h0, classes)
        return results, ms

    def _preprocess(self, img: np.ndarray) -> Tuple[np.ndarray, float, Tuple[float, float]]:
        """BGR → RGB, Letterbox, NHWC uint8 (quantisiert für NPU)."""
        h0, w0 = img.shape[:2]
        r = self.input_size / max(h0, w0)
        nw, nh = int(round(w0 * r)), int(round(h0 * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        pad_w = (self.input_size - nw) / 2
        pad_h = (self.input_size - nh) / 2
        top, bottom = int(round(pad_h - 0.1)), int(round(pad_h + 0.1))
        left, right = int(round(pad_w - 0.1)), int(round(pad_w + 0.1))
        padded = cv2.copyMakeBorder(
            resized, top, bottom, left, right,
            cv2.BORDER_CONSTANT, value=(114, 114, 114))
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        blob = np.expand_dims(rgb, axis=0)  # NHWC: 1x640x640x3, uint8
        return np.ascontiguousarray(blob), r, (pad_w, pad_h)

    def _postprocess_yolov8(self, outs: list, r: float, pad, w0: int, h0: int,
                            classes: Optional[set]) -> List[Detection]:
        """YOLOv8-Output (9 Tensoren) → Detection-Liste.

        Layout (rk3566 yolov8n.rknn): je Skala (80, 40, 20):
          box (1, 64, S, S) — distanz-codiert (4 Werte × 16 Anker)
          cls (1, 80, S, S) — Klassen-Scores (sigmoid)
          obj (1, 1, S, S)  — Objektivität
        Stride: 80→8, 40→16, 20→32.
        """
        strides = [8, 16, 32]
        all_boxes, all_confs, all_ids = [], [], []
        for si, stride in enumerate(strides):
            box_t = outs[si * 3]      # (1, 64, S, S)
            cls_t = outs[si * 3 + 1]  # (1, 80, S, S)
            obj_t = outs[si * 3 + 2]  # (1, 1, S, S)
            S = box_t.shape[2]
            # Box: 64 Kanäle = 4 (l,t,r,b) × 16 Anker
            box = box_t[0].transpose(1, 2, 0).reshape(S, S, 16, 4)
            cls = cls_t[0].transpose(1, 2, 0)  # (S, S, 80)
            obj = obj_t[0, 0]  # (S, S)
            # Anker-Positionen (Zellenzentren)
            gx, gy = np.meshgrid(np.arange(S), np.arange(S))
            for a in range(16):
                lt = box[:, :, a, :2]  # left, top (distanz)
                rb = box[:, :, a, 2:]  # right, bottom
                # YOLOv8-Distanz → xyxy in Pixel (Input-Koordinaten)
                x1 = (gx - lt[:, :, 0]) * stride
                y1 = (gy - lt[:, :, 1]) * stride
                x2 = (gx + rb[:, :, 0]) * stride
                y2 = (gy + rb[:, :, 1]) * stride
                confs = cls.max(axis=2) * obj  # (S, S)
                ids = cls.argmax(axis=2)
                mask = confs >= self.conf_threshold
                if not np.any(mask):
                    continue
                ys, xs = np.where(mask)
                for y, x in zip(ys, xs):
                    all_boxes.append([x1[y, x], y1[y, x], x2[y, x], y2[y, x]])
                    all_confs.append(float(confs[y, x]))
                    all_ids.append(int(ids[y, x]))
        if not all_boxes:
            return []
        boxes = np.array(all_boxes, dtype=np.float32)
        # Input → Original-Koordinaten (Letterbox zurückrechnen)
        boxes[:, 0] = (boxes[:, 0] - pad[0]) / r
        boxes[:, 1] = (boxes[:, 1] - pad[1]) / r
        boxes[:, 2] = (boxes[:, 2] - pad[0]) / r
        boxes[:, 3] = (boxes[:, 3] - pad[1]) / r
        boxes[:, 0] = np.clip(boxes[:, 0], 0, w0 - 1)
        boxes[:, 1] = np.clip(boxes[:, 1], 0, h0 - 1)
        boxes[:, 2] = np.clip(boxes[:, 2], 1, w0)
        boxes[:, 3] = np.clip(boxes[:, 3], 1, h0)
        # xyxy → xywh
        xywh = np.stack([boxes[:, 0], boxes[:, 1],
                         boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]], axis=1)
        # Klassen-Filter
        if classes:
            allowed = {COCO_CLASSES.index(c) for c in classes if c in COCO_CLASSES}
            keep = [i for i, cid in enumerate(all_ids) if cid in allowed]
            if not keep:
                return []
            xywh = xywh[keep]
            all_confs = [all_confs[i] for i in keep]
            all_ids = [all_ids[i] for i in keep]
        idxs = cv2.dnn.NMSBoxes(
            xywh.tolist(), all_confs,
            self.conf_threshold, self.nms_threshold)
        results = []
        if len(idxs):
            for i in np.array(idxs).flatten():
                x, y, w, h = xywh[i]
                results.append(Detection(
                    cls_id=int(all_ids[i]),
                    cls_name=COCO_CLASSES[int(all_ids[i])],
                    confidence=float(all_confs[i]),
                    x=int(x), y=int(y), w=int(w), h=int(h),
                ))
        return results


class YoloManager:
    """Verwaltet YOLO-Detektoren pro Kamera + Event-Puffer (asyncio).

    Multi-KI (8.11.): Mehrere Kameras können gleichzeitig laufen, aber die
    CPU wird fair geteilt — sonst frisst eine Kamera die anderen.
    Berechnung: Jede Kamera bekommt max(1, cpu_budget // laufende_Instanzen)
    Inferenz-Threads, und ein EIGENER ThreadPool statt des Default-Executors.
    Default-Executor hat min(32, cpu+4) Worker und wird von Schnappschüssen,
    andere Module und asyncio-Interna mitbenutzt — dort konkurriert KI mit
    Allem. Eigener Pool: klar abgegrenzt, abschaltbar bei stop_all().
    """

    def __init__(self, models_dir: Path, detector_width: int = 640,
                 cpu_budget: Optional[int] = None,
                 max_concurrent_ki: Optional[int] = None,
                 events_dir: Optional[Path] = None):
        self.models_dir = Path(models_dir)
        # Disk-Persistenz für KI-Events (19.11.): JSONL-Datei je Kamera,
        # ein Event pro Zeile. Ohne events_dir = nur Speicher (altes
        # Verhalten, z. B. für Tests).
        self.events_dir = Path(events_dir) if events_dir else None
        if self.events_dir:
            (self.events_dir / "ki").mkdir(parents=True, exist_ok=True)
        self.detector_width = detector_width
        self.detectors: Dict[str, YoloDetector] = {}
        self.tasks: Dict[str, asyncio.Task] = {}
        self.processes: Dict[str, object] = {}
        self.events: Dict[str, List[dict]] = {}
        self.configs: Dict[str, dict] = {}
        self.max_events = 100
        # Disk-Events je Kamera beim Start laden (19.11.) — die letzten
        # N Stück, damit die Historie/UI über Neustarts hinweg etwas
        # zu zeigen hat. Speicher bleibt die schnelle Quelle.
        # MUSS NACH max_events stehen: _read_disk_events nutzt es.
        # RAM-Grenze (21.11., Bugfix-Runde): append wuchs unbegrenzt —
        # bei Dauer-KI (fuzo, 5 Events/min = 7200/Tag) frisst das RAM.
        # Deque mit maxlen wie im Motion-Modul (bewährt): alte Events
        # fallen automatisch hinten raus.
        if self.events_dir:
            for cam_id in (c.name for c in (self.events_dir / "ki").glob("*") if c.is_dir()):
                disk = self._read_disk_events(cam_id)
                if disk:
                    self.events[cam_id] = deque(disk, maxlen=self.max_events)
        # Alarm-Callback: on_event(cam_id, objects) — wie im Motion-Modul
        self.on_event: Optional[object] = None
        # Letzte Erkennung je Kamera (für Overlay-Polling ohne Cooldown)
        self.last_results: Dict[str, dict] = {}
        self.model_path = self.models_dir / "yolo11n_opset21.onnx"
        # --- Multi-KI: CPU-Budget -----------------------------------
        self.cpu_count = os.cpu_count() or 2
        self.cpu_budget = int(cpu_budget or self.cpu_count)
        self.max_concurrent_ki = int(max_concurrent_ki or self.cpu_budget)
        self._infer_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None

    # --- Multi-KI: Kapazität & Fairness ------------------------------

    def _infer_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        """Eigener Pool für Inferenz — lazy angelegt, abschaltbar."""
        if self._infer_executor is None:
            self._infer_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.cpu_budget,
                thread_name_prefix="yolo-infer")
        return self._infer_executor

    def _thread_share(self, running_after_start: int) -> int:
        """Threads für die neue Kamera: fairer Anteil des CPU-Budgets.

        1 Kamera → cpu_budget (also heute 4, kein Leistungsverlust).
        2 Kameras → 2, 3+ Kameras → 1. min(1) — weniger geht nicht.
        Bewusst nach LAUFENDEN Instanzen geteilt, nicht nach max_concurrent:
        sonst würde eine einzelne Kamera sofort auf 1 Thread degradieren.
        """
        return max(1, self.cpu_budget // max(1, running_after_start))

    def capacity(self) -> dict:
        """Zustand für API/UI: Limit, Belegung, Threadverteilung."""
        running = self.running_count()   # echt laufende, nicht Dict-Einträge
        return {
            "running": running,
            "max_concurrent": self.max_concurrent_ki,
            "cpu_budget": self.cpu_budget,
            "cpu_count": self.cpu_count,
            "thread_share_now": self._thread_share(running),
            "free_slots": max(0, self.max_concurrent_ki - running),
        }

    def is_running(self, cam_id: str) -> bool:
        t = self.tasks.get(cam_id)
        return bool(t and not t.done())

    def running_count(self) -> int:
        """WIRKLICH laufende Instanzen (nicht nur Dict-Einträge).

        Live-Bugfund 8.11.: capacity/limit nutzten len(self.tasks) — das
        zählt auch EREIGNISLOS beendete Loops. Eine Kamera, deren ffmpeg
        starb (Kamera offline), hinterliess einen erledigten Task im Dict.
        Drei solcher Leichen belegten das Limit, obwohl nichts lief:
        "laeuft: 2/4" bei running_cameras:['kitest'].\
        """
        return sum(1 for t in self.tasks.values() if not t.done())

    def _prune_tasks(self) -> int:
        """Erledigte Task-Einträge entfernen (self.taps und veraltete
        Prozess-/Detektor-Reste damit). Gibt Anzahl der Aufgeraeumten
        zurueck. Aufgabe des Aufrufs ist, dass der Dict sauber bleibt —
        sonst reisst bei jedem Neustart-Zyklus die Luecke weiter auf.
        """
        tot = [c for c, t in self.tasks.items() if t.done()]
        for c in tot:
            self.tasks.pop(c, None)
            self.detectors.pop(c, None)
            # Prozess nur killen wenn er wirklich noch lebt — sonst wäre
            # das Aufraeumen gefaehrlicher als das Liegenlassen.
            p = self.processes.get(c)
            if p is not None and getattr(p, "returncode", None) is None:
                try:
                    p.kill()
                except Exception:
                    pass
            self.processes.pop(c, None)
        return len(tot)

    def set_config(self, cam_id: str, **values) -> dict:
        """KI-Config einer Kamera MERGEN (6.12., Mikes Auftrag).

        NUR die übergebenen Keys überschreiben — der Rest bleibt.
        Vorher (configure()) wurde die Config KOMPLETT ersetzt, jeder
        nicht angegebene Wert flog auf den Default zurück. Genau das
        passierte, wenn die UI nur ein Feld (z. B. conf) schickte.
        None wird als „nicht gesetzt" respektiert (kein Reset).
        """
        cfg = self.configs.setdefault(cam_id, {
            "conf": 0.4, "classes": None, "cooldown_s": 5.0,
            "auto_record": False, "trigger_classes": None,
            "ki_fps": None, "post_buffer_s": None,
        })
        for key in ("conf", "cooldown_s", "ki_fps", "post_buffer_s"):
            if key in values and values[key] is not None:
                try:
                    cfg[key] = float(values[key])
                except (TypeError, ValueError):
                    pass  # ungültiger Wert: alten beibehalten
        for key in ("classes", "trigger_classes"):
            if key in values:
                v = values[key]
                cfg[key] = list(v) if isinstance(v, list) else None
        if "auto_record" in values:
            cfg["auto_record"] = bool(values["auto_record"])
        # Laufenden Detektor direkt nachziehen: die Änderung soll OHNE
        # Neustart der KI greifen (Mikes Erwartung an ein Panel).
        det = self.detectors.get(cam_id)
        if det is not None:
            d = getattr(det, "cfg", None)
            if isinstance(d, dict):
                d["conf"] = cfg["conf"]
                d["cooldown_s"] = cfg["cooldown_s"]
                d["classes"] = cfg["classes"]
                d["trigger_classes"] = cfg["trigger_classes"]
        return cfg

    # Rückwärtskompatibler Alias (wird noch von /api/cameras/…/ki/start
    # über den payload-Pfad benutzt; start() baut intern anders).
    configure = set_config

    # --- Disk-Persistenz (19.11.) ---------------------------------------
    # JSONL: eine Zeile je Event, append-only. Lesen beim Start: die
    # letzten N Zeilen. Ein kaputter/abgeschnittener Eintrag wird beim
    # Lesen übersprungen (Log-Zeile) statt die ganze Datei zu verwerfen.

    def _ki_event_file(self, cam_id: str) -> Optional[Path]:
        if not self.events_dir:
            return None
        safe = "".join(c for c in cam_id if c.isalnum() or c in "_.-")
        d = self.events_dir / "ki" / safe
        d.mkdir(parents=True, exist_ok=True)
        return d / "events.jsonl"

    def _read_disk_events(self, cam_id: str) -> List[dict]:
        """Letzte max_events Einträge aus der JSONL-Datei je Kamera."""
        f = self._ki_event_file(cam_id)
        if not f or not f.exists():
            return []
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            logger.warning("KI-Events unlesbar %s: %s", f, exc)
            return []
        out: List[dict] = []
        for line in lines[-self.max_events:]:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except (ValueError, TypeError):
                logger.warning("KI-Event-Zeile kaputt in %s", f)
                continue
        return out

    def _append_disk_event(self, cam_id: str, event: dict) -> None:
        """Event an die JSONL-Datei hängen (append, fsync-frei)."""
        f = self._ki_event_file(cam_id)
        if not f:
            return
        try:
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError as exc:
            # Disk-Schreibfehler darf den KI-Loop nie killen — der läuft
            # weiter und hat das Event im Speicher (gleiche Philosophie wie
            # der Token-Refresh-Failopen).
            logger.warning("KI-Event nicht speicherbar %s: %s", f, exc)

    def event_count(self, cam_id: str) -> int:
        return len(self.events.get(cam_id, []))

    def recent_events(self, cam_id: Optional[str] = None, limit: int = 30) -> List[dict]:
        items = []
        if cam_id:
            items.extend(self.events.get(cam_id, []))
        else:
            for evs in self.events.values():
                items.extend(evs)
        items.sort(key=lambda e: e["ts"], reverse=True)
        return items[:limit]

    async def start(self, cam_id: str, rtsp_url: str, config: dict) -> bool:
        if self.is_running(cam_id):
            return False
        # Tote Einträge loswerden, BEVOR gezählt wird: ein KI-Loop, der
        # wegen toter Kamera endete, hinterlässt sonst einen erledigten
        # Task im Dict. Ohne das Aufräumen reisst die Lücke bei jedem
        # Neustart-Zyklus weiter auf (und Detektoren/Prozesse bleiben als
        # Reste liegen). running_count() ist zusätzlich die ehrliche Zahl.
        aufgeraeumt = self._prune_tasks()
        if aufgeraeumt:
            logger.info("KI: %d tote Task(s) aufgeräumt", aufgeraeumt)
        # Multi-KI-Limit: Lieber klar ablehnen als die Box überbuchen.
        # running_count() (nicht len(tasks)) — erledigte Loops zählen nicht
        # mit, sonst blocken tote Kamera-Einträge das Limit.
        running = self.running_count()
        if running >= self.max_concurrent_ki:
            logger.warning("KI-Start %s abgelehnt: Limit erreicht (%d/%d)",
                           cam_id, running, self.max_concurrent_ki)
            return False
        cfg = self.configure(
            cam_id,
            conf=float(config.get("conf", 0.4)),
            classes=config.get("classes"),
            cooldown_s=float(config.get("cooldown_s", 5.0)),
            auto_record=bool(config.get("auto_record", False)),
            trigger_classes=config.get("trigger_classes"),
            ki_fps=config.get("ki_fps"),
        )
        if not self.model_path.exists():
            logger.error("KI-Modell fehlt: %s", self.model_path)
            return False
        # Faire Thread-Zuteilung: inklusive der KAMERA, die jetzt dazukommt.
        # Aufruft _thread_share mit running_count()+1; die Methode entfernt
        # zusätzlich alles Tote, damit die Zaeinteilung nicht auf einem
        # veralteten Stand beruht.
        threads = self._thread_share(running + 1)
        # Backend-Auswahl (31.12., Rock 3C-NPU): DVR_KI_BACKEND=npu nutzt
        # den RKNN-NPU-Detector, wenn rknnlite verfügbar ist und ein
        # .rknn-Modell im models-Verzeichnis liegt (z. B. yolov8n.rknn).
        # Sonst ONNX-CPU (Standard). Fallback: NPU-Init-Fehler → ONNX.
        npu_model = self.models_dir / "yolov8n.rknn"
        use_npu = (os.environ.get("DVR_KI_BACKEND", "").lower() == "npu"
                   and HAS_RKNN and npu_model.exists())
        try:
            if use_npu:
                det = YoloNpuDetector(
                    str(npu_model), input_size=640,
                    conf_threshold=cfg["conf"],
                    nms_threshold=0.45,
                )
                logger.info("KI-Backend: NPU (RKNN) für %s", cam_id)
            else:
                det = YoloDetector(
                    str(self.model_path), input_size=640,
                    conf_threshold=cfg["conf"],
                    nms_threshold=0.45,
                    threads=threads,
                )
            self.detectors[cam_id] = det
        except Exception as exc:
            if use_npu and HAS_ORT and self.model_path.exists():
                logger.warning("NPU-Init fehlgeschlagen (%s) — Fallback auf ONNX", exc)
                try:
                    det = YoloDetector(
                        str(self.model_path), input_size=640,
                        conf_threshold=cfg["conf"],
                        nms_threshold=0.45,
                        threads=threads,
                    )
                    self.detectors[cam_id] = det
                except Exception as exc2:
                    logger.error("Detector-Init fehlgeschlagen %s: %s", cam_id, exc2)
                    return False
            else:
                logger.error("Detector-Init fehlgeschlagen %s: %s", cam_id, exc)
                return False
        self.events.setdefault(cam_id, deque(maxlen=self.max_events))

        # fps-Filter (16.11., Dauerbetrieb): ki_fps reduziert die Framerate
        # VOR der Pipe — ffmpeg dekodiert/encodiert weniger, die Pipe
        # transportiert weniger, der Loop inferiert jedes ankommende Frame.
        # Das ist der eigentliche CPU-Hebel; der Skip im Loop allein würde
        # nur den Inferenzanteil, nicht den Dekodier-/Pipe-Anteil senken.
        vf = f"scale={self.detector_width}:-2"
        ki_fps = cfg.get("ki_fps")
        if ki_fps:
            vf = f"fps={ki_fps},{vf}"
        else:
            # Optimierung (11.12.): Ohne ki_fps inferierte der Loop nur jedes
            # 5. Frame, ffmpeg dekodierte aber die VOLLE Kamera-Rate (20–25
            # fps) und re-encodierte jedes Bild in die Pipe. Das war reine
            # Verschwendung: fps=5 liefert exakt die 5 Frames/s, die der
            # Skip ohnehin nutzt — gleiches Ergebnis, ~80 % weniger
            # Dekodier-/Encode-Arbeit pro KI-Stream.
            vf = f"fps=5,{vf}"
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            # AAC-Decoder-Toleranz (12.12.): manche Quellen (Hikvision .59)
            # senden kaputte AAC-Streams. Ohne den Schalter decodiert der Stream
            # nicht und ffmpeg bricht sofort ab.
            "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt",
        ] + list(config.get("rtsp_args") or ["-rtsp_transport", "tcp"]) + [
            "-i", rtsp_url,
            "-vf", vf,
            "-q:v", "5", "-strict", "-2", "-f", "mpjpeg", "-",
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            # stderr DEVNULL: ungelesene Pipe lauft voll → FFMPEG blockiert auf
            # write(), proc.wait() kehrt nie zurück (gleicher Fehler wie in
            # rtsp.py am 8.11.: intermittierend hängende Streams).
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.processes[cam_id] = proc

        # asyncio-Task wie im Motion-Modul
        self.tasks[cam_id] = asyncio.create_task(self._loop(cam_id, cfg))
        logger.info("KI-Detektion gestartet: %s (%d Threads, %d/%d aktiv)",
                    cam_id, threads, self.running_count(), self.max_concurrent_ki)
        return True

    async def stop(self, cam_id: str) -> None:
        t = self.tasks.pop(cam_id, None)
        if t:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        proc = self.processes.pop(cam_id, None)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        self.detectors.pop(cam_id, None)
        logger.info("KI-Detektion gestoppt: %s", cam_id)

    async def stop_all(self) -> None:
        for cam_id in list(self.tasks.keys()):
            await self.stop(cam_id)
        # Inferenz-Pool herunterfahren. Sonst anhäuft sich bei jedem
        # Start/Stop-Zyklus (oder App-Neustart) ein neuer Pool mit
        # cpu_budget Threads — die alten halten die CPU weiter besetzt.
        # ACHTUNG: kein wait() auf laufende Futures — ein noch aktiver
        # KI-Loop könnte sonst blockieren. cancel_futures + shutdown ohne
        # wait: die Threads beenden sich, sobald ihre aktive Inferenz fertig
        # ist (die läuft sowieso in <1s).
        ex = self._infer_executor
        self._infer_executor = None
        if ex is not None:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                # Python <3.9 kennt cancel_futures nicht
                ex.shutdown(wait=False)
            logger.info("Inferenz-Pool heruntergefahren")

    async def _loop(self, cam_id: str, cfg: dict) -> None:
        proc = self.processes[cam_id]
        det = self.detectors[cam_id]
        classes = set(cfg["classes"]) if cfg["classes"] else None
        buffer = b""
        last_event = 0.0
        frame_count = 0
        # Messung (11.12., Optimierung): Frames/s und Inferenz-Last sichtbar
        # machen — sonst ist „CPU ist hoch" nur ein Gefühl, und man optimiert
        # das Falsche (Encoding statt Inferenz). Gleitendes Fenster, 1x/30s Log.
        t_win = time.time()
        n_win = 0
        infer_sum_ms = 0.0
        try:
            while proc.returncode is None:
                chunk = await proc.stdout.read(8192)
                if not chunk:
                    # EOF des ffmpeg. Vorher brach der Loop hier STILL aus —
                    # genau das war die Diagnose-Falle am 11.11.: eine tote
                    # Kamera (mediamtx "i/o timeout") liess den KI-Loop ohne
                    # EINE Log-Zeile enden, und ich suchte den Fehler in der
                    # CPU statt in der Verbindung. Die Ursache bleibt
                    # ffmpeg-seitig, aber das Ende wird jetzt sichtbar.
                    logger.warning(
                        "KI-Loop Ende %s: ffmpeg-Stream beendet (EOF, rc=%s)"
                        " — Kamera liefert keine Frames mehr",
                        cam_id, proc.returncode)
                    break
                buffer += chunk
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
                        np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        continue

                    frame_count += 1
                    # Frame-Skip dynamisch (16.11., Dauerbetrieb): mit
                    # aktivem fps-Filter im ffmpeg kommen schon nur noch
                    # ki_fps Frames/s an — JEDES empfangene Frame wird
                    # inferiert. Ohne Filter (ki_fps=None) gilt der alte
                    # feste Skip: jeder 5. Frame (~4 Inferenzen/s bei 20fps
                    # Quelle, das war die 300%-CPU-Grundlast).
                    if cfg.get("ki_fps"):
                        skip = 1
                    elif frame_count % 5:
                        continue

                    # Inferenz im EIGENEN Executor (nicht None = Default).
                    # Grund: run_in_executor(None) teilt sich den Default-Pool
                    # mit allem Übrigen (Schnappschüsse, andere asyncio-
                    # Interna). Bei Multi-KI würde die KI dort mit Allem
                    # konkurrieren und die Event-Loop-Latenz nach oben
                    # treiben. Eigener Pool ist klar abgegrenzt.
                    loop = asyncio.get_running_loop()
                    dets, ms = await loop.run_in_executor(
                        self._infer_pool(), det.detect, frame, classes)
                    # Durchsatz messen (nur Statistik, kein Verhalten)
                    n_win += 1
                    infer_sum_ms += ms
                    if time.time() - t_win >= 30.0:
                        fps = n_win / (time.time() - t_win)
                        logger.info(
                            "KI-Durchsatz %s: %.1f Inferenzen/s, Ø %.0f ms,"
                            " Ziel %s fps → Last %.0f%%",
                            cam_id, fps, infer_sum_ms / max(1, n_win),
                            cfg.get("ki_fps") or "voll",
                            fps * (infer_sum_ms / max(1, n_win)) / 10.0)
                        t_win, n_win, infer_sum_ms = time.time(), 0, 0.0
                    now = time.time()
                    # Letzte Erkennung IMMER speichern (Overlay ohne Cooldown)
                    fh, fw = frame.shape[:2]
                    self.last_results[cam_id] = {
                        "ts": now,
                        "inference_ms": round(ms, 1),
                        "frame_w": fw,
                        "frame_h": fh,
                        "objects": [d.to_dict() for d in dets],
                    }
                    if dets and now - last_event >= cfg["cooldown_s"]:
                        last_event = now
                        event = {
                            "ts": now,
                            "time": time.strftime("%H:%M:%S"),
                            "cam_id": cam_id,
                            "inference_ms": round(ms, 1),
                            "objects": [d.to_dict() for d in dets],
                        }
                        self.events[cam_id].append(event)
                        # Disk-Persistenz (19.11.): überlebt App-Neustart
                        self._append_disk_event(cam_id, event)
                        logger.info(
                            "KI-Event %s: %s (%.0f ms)", cam_id,
                            [(d.cls_name, round(d.confidence, 2)) for d in dets], ms)

                        # Alarm-Aufnahme auslösen (wie Motion-Auto-Trigger)
                        # Nur im Event-Zweig: referenziert `event`, das nur
                        # hier existiert. Vorher stand der Block AUSSERHALB
                        # des if — eine Erkennung innerhalb der Cooldown
                        # löste NameError aus und riss den ganzen Loop mit.
                        # Bei Multi-KI + Dauerbetrieb passierte das garantiert.
                        tc = cfg.get("trigger_classes")
                        triggers = (not tc or any(
                            o["class"] in tc for o in event["objects"]))
                        if cfg.get("auto_record") and triggers and self.on_event:
                            try:
                                asyncio.get_running_loop().create_task(
                                    self.on_event(cam_id, event["objects"]))
                            except Exception as exc:
                                logger.warning(
                                    "KI-Alarm-Callback fehlgeschlagen %s: %s",
                                    cam_id, exc)
                if len(buffer) > 2_000_000:
                    buffer = b""
        except asyncio.CancelledError:
            logger.info("KI-Loop beendet: %s", cam_id)
        except Exception as exc:
            logger.warning("KI-Loop Fehler %s: %s", cam_id, exc)
