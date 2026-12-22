"""Timeline-Wiedergabe (Baustein 4 des SchorschisDVR).

Liest die Event-Verzeichnisse, ermittelt per ffprobe die Clip-Dauer und
baut einen Tages-Zeitstrahl: pro Stunde ein Slot mit der Anzahl der
Events, Plus/Minus-Sprung, Dauer-Gesamtsumme und den Clips je Slot.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger("timeline")


def _ffprobe_path() -> str:
    return "ffprobe"


@dataclass
class ClipInfo:
    event_id: str
    cam_id: str
    file: str
    duration: float
    size_bytes: int
    ts: float  # Event-Zeitpunkt
    kind: str  # "merged" | "post"


@dataclass
class HourSlot:
    hour: int          # 0-23
    count: int = 0
    seconds: float = 0.0
    clips: List[ClipInfo] = field(default_factory=list)


class TimelineIndex:
    """Baut und cached den Zeitstrahl aus den Event-Clips."""

    def __init__(self, events_dir: Path):
        self.events_dir = Path(events_dir)
        self._cache: Dict[str, tuple] = {}  # cam_id -> (built_at, data)
        self.cache_ttl = 10.0

    def _needs_refresh(self, cam_id: str) -> bool:
        entry = self._cache.get(cam_id)
        if not entry:
            return True
        return (time.time() - entry[0]) > self.cache_ttl

    async def _probe_duration(self, path: Path) -> float:
        cmd = [
            _ffprobe_path(), "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
            return float(out.decode().strip() or 0)
        except Exception:
            return 0.0

    def _collect_clips(self, cam_id: str) -> List[ClipInfo]:
        cam_dir = self.events_dir / cam_id
        if not cam_dir.is_dir():
            return []
        clips: List[ClipInfo] = []
        for ev in sorted(cam_dir.iterdir()):
            if not ev.is_dir():
                continue
            merged = ev / "event_full.mp4"
            post = ev / "post_buffer.mp4"
            src = merged if merged.exists() and merged.stat().st_size > 2048 else (
                post if post.exists() and post.stat().st_size > 2048 else None
            )
            if src is None:
                continue
            # Event-Zeitpunkt aus Verzeichnisname …_<epoch>
            try:
                ts = float(ev.name.rsplit("_", 1)[1])
            except (IndexError, ValueError):
                ts = ev.stat().st_mtime
            clips.append(ClipInfo(
                event_id=ev.name,
                cam_id=cam_id,
                file=src.name,
                duration=0.0,  # später per ffprobe
                size_bytes=src.stat().st_size,
                ts=ts,
                kind="merged" if src is merged else "post",
            ))
        return clips

    async def build_timeline(self, cam_id: str, force: bool = False,
                              day: Optional[str] = None,
                              days: int = 1) -> dict:
        """Tages-Zeitstrahl für eine Kamera (24 Stunden-Slots).

        22.12. (Mikes GO: Mehrtages-Ansicht): `day` = "YYYY-MM-DD"
        (Standard: heute), `days` = 1 (nur der Tag) oder 7 (Woche:
        Tag + 6 vorherige Tage). Bei days>7 wird der Zeitstrahl pro
        Tag gruppiert (slots bekommen ein day-Feld). Cache-Key
        umfasst day+days (verschiedene Abfragen 캐시 nicht kollidieren).
        """
        if day is None:
            day = time.strftime("%Y-%m-%d")
        days = max(1, min(31, int(days or 1)))
        cache_key = (day, days)
        entry = self._cache.get(cam_id)
        if not force and entry and entry[0] and entry[2] == cache_key \
                and not self._needs_refresh(cam_id):
            return entry[1]

        clips = self._collect_clips(cam_id)
        for c in clips:
            c.duration = await self._probe_duration(
                self.events_dir / cam_id / c.event_id / c.file
            )

        # Ziel-Tag + (optional)有多少 Tage zurück
        try:
            target = datetime.strptime(day, "%Y-%m-%d").date()
        except ValueError:
            target = datetime.now().date()
        day_keys = set()
        for i in range(days):
            day_keys.add((target - timedelta(days=i)).strftime("%Y-%m-%d"))

        slots: Dict[int, HourSlot] = {h: HourSlot(hour=h) for h in range(24)}
        for c in clips:
            lt = time.localtime(c.ts)
            day_str = time.strftime("%Y-%m-%d", lt)
            if day_str not in day_keys:
                continue
            slot = slots[lt.tm_hour]
            slot.count += 1
            slot.seconds += c.duration
            slot.clips.append(c)

        total_seconds = sum(s.seconds for s in slots.values())
        data = {
            "cam_id": cam_id,
            "date": day,
            "days": days,
            "generated_at": time.time(),
            "total_clips": sum(s.count for s in slots.values()),
            "total_seconds": round(total_seconds, 1),
            "slots": [
                {
                    "hour": s.hour,
                    "label": f"{s.hour:02d}:00",
                    "count": s.count,
                    "seconds": round(s.seconds, 1),
                    "density": round(s.seconds / 3600.0, 3),
                    "clips": [
                        {
                            "event_id": c.event_id,
                            "file": c.file,
                            "kind": c.kind,
                            "duration": round(c.duration, 1),
                            "size_bytes": c.size_bytes,
                            "time": time.strftime("%H:%M:%S", time.localtime(c.ts)),
                            "day": time.strftime("%Y-%m-%d", time.localtime(c.ts)),
                            "url": f"/api/record/events/{cam_id}/{c.event_id}/{c.file}",
                        }
                        for c in sorted(s.clips, key=lambda x: x.ts)
                    ],
                }
                for s in slots.values()
            ],
        }
        self._cache[cam_id] = (time.time(), data, cache_key)
        return data

    def peek_slot_count(self, cam_id: str, hour: int) -> int:
        entry = self._cache.get(cam_id)
        if not entry:
            return 0
        return next((s["count"] for s in entry[1]["slots"] if s["hour"] == hour), 0)


def paginate(data: dict, page: int, per_page: int = 20) -> dict:
    """Cursorbasierte Seitentrennung über alle Slots/Clips (zeitlich sortiert)."""
    all_clips = []
    for slot in data["slots"]:
        all_clips.extend(slot["clips"])
    all_clips.sort(key=lambda c: c["time"])
    total = len(all_clips)
    start = max(0, (page - 1) * per_page)
    end = start + per_page
    return {
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": (total + per_page - 1) // per_page if total else 0,
        "has_next": end < total,
        "has_prev": page > 1,
        "clips": all_clips[start:end],
    }


# ---------------------------------------------------------------- Zeitraffer

def collect_snapshots(cam_id: str, motion_dir: Path) -> List[dict]:
    """Snapshots einer Kamera chronologisch — Basis für Zeitraffer.

    Dateiname: <cam>_<YYYYMMDD>_<HHMMSS>_<epoch>.jpg (Motion-Modul).
    Parse-Fehler (Fremddateien im Ordner) werden übersprungen.
    """
    base = Path(motion_dir) / cam_id
    if not base.is_dir():
        return []
    out: List[dict] = []
    for jpg in sorted(base.glob("*.jpg")):
        teile = jpg.stem.split("_")
        if len(teile) < 4:
            continue
        try:
            ts = float(teile[-1])
        except ValueError:
            continue
        out.append({"file": str(jpg), "ts": ts, "name": jpg.name})
    out.sort(key=lambda s: s["ts"])
    return out


def slot_nav(data: dict, hour: int) -> dict:
    """Vorheriger/nächster Nicht-Leer-Slot für die Sprung-Navigation."""
    filled = [s for s in data["slots"] if s["count"] > 0]
    prev = max((s["hour"] for s in filled if s["hour"] < hour), default=None)
    nxt = min((s["hour"] for s in filled if s["hour"] > hour), default=None)
    first = min((s["hour"] for s in filled), default=None)
    last = max((s["hour"] for s in filled), default=None)
    return {
        "current": hour,
        "current_count": next((s["count"] for s in data["slots"] if s["hour"] == hour), 0),
        "prev": prev,
        "next": nxt,
        "first": first,
        "last": last,
    }
