"""Zonen-Editor (Baustein 5a des SchorschisDVR).

Zonen sind Polygone im normalisierten Frame-Koordinatensystem (0..1),
damit sie unabhängig von der Detektor-Auflösung gelten. Gespeichert
wird pro Kamera eine JSON-Datei; aus den Zonen wird eine binäre Maske
gerendert, die die Bewegungserkennung auf die Zonenflächen beschränkt.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger("zones")


@dataclass
class Zone:
    name: str
    points: List[Tuple[float, float]]  # [(x, y), ...] normalisiert 0..1
    enabled: bool = True
    sensitivity_scale: float = 1.0     # Multiplikator auf die Schwelle

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "points": [list(p) for p in self.points],
            "enabled": self.enabled,
            "sensitivity_scale": self.sensitivity_scale,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Zone":
        return cls(
            name=str(d.get("name", "zone")),
            points=[(float(x), float(y)) for x, y in d.get("points", [])],
            enabled=bool(d.get("enabled", True)),
            sensitivity_scale=float(d.get("sensitivity_scale", 1.0)),
        )


class ZoneStore:
    """Persistenz + Masken-Rendering für Kamera-Zonen."""

    def __init__(self, zones_dir: Path):
        self.zones_dir = Path(zones_dir)
        self.zones_dir.mkdir(parents=True, exist_ok=True)
        self._cache: Dict[str, Tuple[float, List[Zone]]] = {}

    def _path(self, cam_id: str) -> Path:
        safe = "".join(c for c in cam_id if c.isalnum() or c in "-_")
        return self.zones_dir / f"{safe}.json"

    def load(self, cam_id: str) -> List[Zone]:
        entry = self._cache.get(cam_id)
        if entry and (time.time() - entry[0]) < 5.0:
            return entry[1]
        path = self._path(cam_id)
        zones: List[Zone] = []
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                zones = [Zone.from_dict(z) for z in data.get("zones", [])]
            except Exception as exc:
                logger.warning("Zonen-Datei korrupt (%s): %s", path, exc)
        self._cache[cam_id] = (time.time(), zones)
        return zones

    def save(self, cam_id: str, zones: List[Zone]) -> None:
        path = self._path(cam_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"cam_id": cam_id, "zones": [z.to_dict() for z in zones]},
                       indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
        self._cache[cam_id] = (time.time(), zones)
        logger.info("Zonen gespeichert: %s (%d Zonen)", cam_id, len(zones))

    def replace(self, cam_id: str, zone_dicts: List[dict]) -> List[Zone]:
        zones = [Zone.from_dict(d) for d in zone_dicts]
        # Validierung: mind. 3 Punkte pro Zone
        zones = [z for z in zones if len(z.points) >= 3]
        self.save(cam_id, zones)
        return zones

    def render_mask(self, cam_id: str, width: int, height: int) -> Optional[np.ndarray]:
        """Binärmaske (uint8, 0/255) über alle aktiven Zonen.

        Gibt None zurück wenn keine aktiven Zonen definiert sind
        (= Erkennung im ganzen Bild).
        """
        zones = [z for z in self.load(cam_id) if z.enabled and len(z.points) >= 3]
        if not zones:
            return None
        mask = np.zeros((height, width), dtype=np.uint8)
        for z in zones:
            pts = np.array(
                [[int(x * width), int(y * height)] for x, y in z.points],
                dtype=np.int32,
            )
            cv2.fillPoly(mask, [pts], 255)
        return mask

    def zone_overlay(self, cam_id: str, width: int, height: int) -> np.ndarray:
        """Transparentes Overlay (BGRA) mit den Zonen-Konturen zur Anzeige."""
        overlay = np.zeros((height, width, 4), dtype=np.uint8)
        for i, z in enumerate(self.load(cam_id)):
            pts = np.array(
                [[int(x * width), int(y * height)] for x, y in z.points],
                dtype=np.int32,
            )
            color = (0, 200, 255, 255) if z.enabled else (120, 120, 120, 255)
            cv2.polylines(overlay, [pts], True, color, 2)
            # Label
            if len(pts):
                x0, y0 = int(pts[:, 0].min()), int(pts[:, 1].min())
                cv2.putText(overlay, f"{i + 1}: {z.name}", (x0 + 4, max(14, y0 - 6)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
        return overlay
