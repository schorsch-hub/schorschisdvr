#!/usr/bin/env python3
"""NPU-Sidecar für SchorschisDVR (Rock 3C, Python 3.11).

Läuft auf dem HOST (nicht im Container), weil die rknnlite-C-Extensions
für Python 3.11 kompiliert sind (das Docker-Image nutzt 3.12).
Empfängt Frames per TCP-Socket (JPEG-Bytes), führt YOLOv8-Inferenz
auf der RK3566-NPU aus und gibt Detections als JSON zurück.

Protokoll (TCP, Länge-präfixiert):
  Client → Server: 4-Byte-Big-Endian-Länge + JPEG-Bytes
  Server → Client: 4-Byte-Big-Endian-Länge + JSON {"detections": [...], "ms": float}
  Bei Fehler: JSON {"error": "..."}
"""

import json
import socket
import struct
import sys
import time
import threading

import cv2
import numpy as np
from rknnlite.api.rknn_lite import RKNNLite

# COCO-Klassen (YOLO11/YOLOv8 trainiert auf COCO)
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


class NpuDetector:
    """RKNNLite-Detector (YOLOv8, NHWC uint8, 9 Outputs)."""

    def __init__(self, model_path: str, input_size: int = 640,
                 conf_threshold: float = 0.4, nms_threshold: float = 0.45):
        self.input_size = input_size
        self.conf_threshold = conf_threshold
        self.nms_threshold = nms_threshold
        self._lock = threading.Lock()
        self._rknn = RKNNLite()
        ret = self._rknn.load_rknn(model_path)
        if ret != 0:
            raise RuntimeError(f"RKNN-Modell laden fehlgeschlagen: {ret}")
        ret = self._rknn.init_runtime()
        if ret != 0:
            raise RuntimeError(f"RKNN-Runtime init fehlgeschlagen: {ret}")
        print(f"NPU-Detector bereit: {model_path}", flush=True)

    def release(self):
        try:
            self._rknn.release()
        except Exception:
            pass

    def detect(self, frame_bgr: np.ndarray, classes=None) -> tuple:
        """Objekterkennung. Gibt (Detections-Liste, Inferenz-ms)."""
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
        results = self._postprocess_yolov8(outs, ratio, pad, w0, h0, classes)
        return results, ms

    def _preprocess(self, img: np.ndarray):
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
                            classes=None) -> list:
        """YOLOv8-Output (9 Tensoren) → Detection-Liste (Dicts).

        DFL-Decode: box-Tensor (1, 64, S, S) = 4 Kanten × 16 Bins
        (logits). Distanz = Softmax über die 16 Bins × Bin-Indizes
        (erwartete Distanz in Zellen, dann × Stride).
        """
        strides = [8, 16, 32]
        bins = np.arange(16, dtype=np.float32)
        all_boxes, all_confs, all_ids = [], [], []
        for si, stride in enumerate(strides):
            box_t = outs[si * 3]      # (1, 64, S, S)
            cls_t = outs[si * 3 + 1]  # (1, 80, S, S)
            obj_t = outs[si * 3 + 2]  # (1, 1, S, S)
            S = box_t.shape[2]
            # 64 Kanäle → 4 Kanten × 16 Bins, Layout (S, S, 4, 16)
            box = box_t[0].transpose(1, 2, 0).reshape(S, S, 4, 16)
            # Softmax über die 16 Bins → erwartete Distanz
            e = np.exp(box - box.max(axis=-1, keepdims=True))
            prob = e / e.sum(axis=-1, keepdims=True)
            dist = (prob * bins).sum(axis=-1)  # (S, S, 4): l, t, r, b
            cls = cls_t[0].transpose(1, 2, 0)  # (S, S, 80)
            obj = obj_t[0, 0]  # (S, S)
            gx, gy = np.meshgrid(np.arange(S), np.arange(S))
            # Zellenzentrum (gx+0.5, gy+0.5) minus/plus Distanz × Stride
            x1 = ((gx + 0.5) - dist[:, :, 0]) * stride
            y1 = ((gy + 0.5) - dist[:, :, 1]) * stride
            x2 = ((gx + 0.5) + dist[:, :, 2]) * stride
            y2 = ((gy + 0.5) + dist[:, :, 3]) * stride
            confs = cls.max(axis=2) * obj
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
        boxes[:, 0] = (boxes[:, 0] - pad[0]) / r
        boxes[:, 1] = (boxes[:, 1] - pad[1]) / r
        boxes[:, 2] = (boxes[:, 2] - pad[0]) / r
        boxes[:, 3] = (boxes[:, 3] - pad[1]) / r
        boxes[:, 0] = np.clip(boxes[:, 0], 0, w0 - 1)
        boxes[:, 1] = np.clip(boxes[:, 1], 0, h0 - 1)
        boxes[:, 2] = np.clip(boxes[:, 2], 1, w0)
        boxes[:, 3] = np.clip(boxes[:, 3], 1, h0)
        xywh = np.stack([boxes[:, 0], boxes[:, 1],
                         boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]], axis=1)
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
                results.append({
                    "class": COCO_CLASSES[int(all_ids[i])],
                    "confidence": round(float(all_confs[i]), 3),
                    "box": [int(x), int(y), int(w), int(h)],
                })
        return results


def recv_exact(conn: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("Verbindung geschlossen")
        data += chunk
    return data


def send_msg(conn: socket.socket, payload: bytes):
    conn.sendall(struct.pack(">I", len(payload)) + payload)


def handle_client(conn: socket.socket, detector: NpuDetector):
    try:
        while True:
            header = recv_exact(conn, 4)
            length = struct.unpack(">I", header)[0]
            if length > 10_000_000:  # 10 MB Limit
                raise ValueError("Frame zu groß")
            jpeg = recv_exact(conn, length)
            frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8),
                                 cv2.IMREAD_COLOR)
            if frame is None:
                send_msg(conn, json.dumps({"error": "JPEG dekodieren fehlgeschlagen"}).encode())
                continue
            detections, ms = detector.detect(frame)
            send_msg(conn, json.dumps(
                {"detections": detections, "ms": round(ms, 1)}).encode())
    except (ConnectionError, OSError, ValueError):
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="/var/lib/schorschisdvr/models/yolov8n.rknn")
    ap.add_argument("--port", type=int, default=8181)
    ap.add_argument("--conf", type=float, default=0.4)
    ap.add_argument("--nms", type=float, default=0.45)
    args = ap.parse_args()

    detector = NpuDetector(args.model, conf_threshold=args.conf,
                           nms_threshold=args.nms)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", args.port))
    server.listen(4)
    print(f"NPU-Sidecar lauscht auf Port {args.port}", flush=True)
    try:
        while True:
            conn, addr = server.accept()
            print(f"Client verbunden: {addr}", flush=True)
            threading.Thread(target=handle_client,
                             args=(conn, detector), daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        detector.release()
        server.close()


if __name__ == "__main__":
    main()
