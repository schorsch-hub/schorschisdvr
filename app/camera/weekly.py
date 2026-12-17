"""Wochen-Timelapse (17.12., Mikes Wunsch) — ein Clip pro Kamera pro Woche.

Wenn auf einer Kamera der Dauer-Snapshot aktiv ist, sammeln sich Standbilder
in motion/<cam>/ (die _snap_-Bilder plus die Motion-Snapshots). Dieser
Manager baut daraus **pro ISO-Woche (Mo 00:00 → So 24:00) genau EINEN**
Zeitraffer-MP4 aus allen .jpg im Fenster der letzten **abgeschlossenen**
Woche — egal, ob der Dauer-Snapshot gerade noch läuft. Solange genug
Frames in der Woche liegen, entsteht der Clip.

* **Konfig:** Pro-Kamera-Flag `weekly_timelapse` (Default AUS), persistiert
  in config.json. Der Scheduler baut nur für Kameras mit Flag.
* **Scheduler:** Hintergrund-Task (Lifespan) tickt stündlich und baut für
  jede berechtigte Kamera die letzte abgeschlossene Woche, wenn die Datei
  noch fehlt (idempotent → genau ein Clip pro Woche). Kein Aufholen
  mehrerer Wochen — nach langer Offline-Zeit wird nur die aktuell
  abgeschlossene Woche gebaut (bewusst einfach).
* **Ausgabe:** <recordings>/timelapse/<cam>/<JJJJ>-W<ww>.mp4 (persists im
  Bind-Mount), auf MAX_FRAMES unterteilt → OUT_FPS ≈ 90 s, H.264 yuv420p
  +faststart (gleiche Pipeline wie der manuelle Zeitraffer).
* **Quelle:** nur motion/<cam>/*.jpg lesen (schreiben/löschen nie).
  Die Storage-Retention rührt motion/ nicht an, daher sind die Quellen
  bis zur Wochen-Grenze garantiert da.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger("weekly")

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

# Frame-Budget: auch bei 10-s-Intervall (~60k Frames/Woche) bleibt der
# Build schnell → jedes N-nte Frame. Die Frames werden mit OUT_FPS
# abgetastet (jedes hält 1/OUT_FPS s) → 1800 Frames = ~90-s-Clip.
# (Nicht -framerate 1: dann hält jedes Snapshot 1 s → 30-min-Marathon
# statt kompakter Zusammenfassung, die wir hier wollen.)
MAX_FRAMES = 1800
MIN_FRAMES = 50
OUT_FPS = 20
# Scheduler-Abstand (s). Der Build selbst ist idempotent und läuft nur
# einmal pro Woche — ein stündlicher Check ist also billig.
TICK_S = int(os.environ.get("WEEKLY_TL_TICK_S", "3600"))
# Start-Aufschub (s), damit Server + MediaMTX zuerst hochkommen.
STARTUP_DELAY_S = int(os.environ.get("WEEKLY_TL_START_S", "90"))


def iso_week_label(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def prev_week_window(now: Optional[datetime] = None) -> Tuple[datetime, datetime, str]:
    """Fenster der letzten *abgeschlossenen* ISO-Woche (Mo 00:00 → Mo 00:00)."""
    now = now or datetime.now()
    this_monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    prev_monday = this_monday - timedelta(days=7)
    return prev_monday, this_monday, iso_week_label(prev_monday)


def week_window_from_label(label: str) -> Tuple[datetime, datetime]:
    """'2026-W50' → (Mo 00:00, Mo+7d 00:00) dieser ISO-Woche."""
    m = re.match(r"^(\d{4})-W(\d{1,2})$", label or "")
    if not m:
        raise ValueError(f"ungültiges Wochen-Label: {label!r}")
    monday = datetime.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    return monday, monday + timedelta(days=7)


class WeeklyTimelapse:
    """Ein Clip pro Kamera pro Woche aus den Snapshot-Standbildern."""

    def __init__(self, recordings_dir: Path,
                 get_cameras: Callable[[], List[dict]]):
        """get_cameras: Callable → [{"id": str, "weekly_timelapse": bool}]."""
        self.root = Path(recordings_dir)
        self.out_root = self.root / "timelapse"
        self.motion_root = self.root / "motion"
        try:
            self.out_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("Wochen-Timelapse: Ausgabe-Dir nicht anlegbar: %s", exc)
        self.get_cameras = get_cameras
        self._task: Optional[asyncio.Task] = None
        self.last_run: Optional[float] = None
        self.last_build: Optional[dict] = None

    # --- Pfade / Liste ------------------------------------------------
    def out_dir(self, cam_id: str) -> Path:
        return self.out_root / cam_id

    def clip_path(self, cam_id: str, label: str) -> Path:
        return self.out_dir(cam_id) / f"{label}.mp4"

    def list_clips(self, cam_id: str) -> List[dict]:
        d = self.out_dir(cam_id)
        if not d.is_dir():
            return []
        out: List[dict] = []
        for f in sorted(d.glob("*.mp4"), key=lambda p: p.name, reverse=True):
            if f.name.endswith(".build.mp4"):
                continue  # laufender Build — nicht als fertiger Clip listen
            try:
                st = f.stat()
                out.append({"file": f.name, "label": f.stem,
                            "size": st.st_size, "mtime": st.st_mtime})
            except OSError:
                continue
        return out

    # --- Sammlung -----------------------------------------------------
    def _week_snaps(self, cam_id: str, t0: float, t1: float) -> List[dict]:
        """Alle .jpg der Kamera im [t0, t1) (Motion + _snap_), sortiert."""
        base = self.motion_root / cam_id
        if not base.is_dir():
            return []
        out: List[dict] = []
        for jpg in base.glob("*.jpg"):
            teile = jpg.stem.split("_")
            if len(teile) < 4:
                continue
            try:
                ts = float(teile[-1])
            except ValueError:
                continue
            if t0 <= ts < t1:
                out.append({"file": str(jpg), "ts": ts, "name": jpg.name})
        out.sort(key=lambda s: s["ts"])
        return out

    # --- Build --------------------------------------------------------
    async def build(self, cam_id: str, week: Optional[str] = None,
                    t0: Optional[float] = None,
                    t1: Optional[float] = None) -> dict:
        """Wochen-Clip bauen (idempotent: überschreibt nur, wenn neu aufgerufen)."""
        if t0 is None or t1 is None:
            p0, p1, default_label = prev_week_window()
            t0, t1 = p0.timestamp(), p1.timestamp()
            label = week or default_label
        else:
            label = week or iso_week_label(datetime.fromtimestamp(t0))
        snaps = self._week_snaps(cam_id, t0, t1)
        if len(snaps) < MIN_FRAMES:
            return {"ok": False, "reason": "too_few",
                    "frames": len(snaps), "min": MIN_FRAMES, "label": label}
        # Gleichmäßige Unterteilung auf MAX_FRAMES.
        step = max(1, math.ceil(len(snaps) / MAX_FRAMES))
        sel = snaps[::step]
        if len(sel) > MAX_FRAMES:
            sel = sel[:MAX_FRAMES]
        seq = Path("/tmp") / f"weeklytl_{cam_id}_{label}"
        try:
            seq.mkdir(parents=True, exist_ok=True)
        except FileExistsError:
            pass
        for old in seq.glob("*.jpg"):
            try:
                old.unlink()
            except OSError:
                pass
        try:
            for i, s in enumerate(sel):
                (seq / f"{i:05d}.jpg").symlink_to(s["file"])
            out = self.clip_path(cam_id, label)
            out.parent.mkdir(parents=True, exist_ok=True)
            # Orphan vom letzten (abgebrochenen) Build räumen.
            (out.with_name(out.name + ".build.mp4")).unlink(missing_ok=True)
            # WICHTIG: das Tmp-File muss eine echte .mp4-Endung haben —
            # ffmpeg kann die Ausgabemaske sonst nicht aus ".mp4.tmp"
            # raten ("Unable to choose an output format"). Der rename
            # (build.mp4 → 2026-W50.mp4) ist aber weiterhin atomar genug,
            # weil er denselben Inode-Baum trifft.
            tmp = out.with_name(out.name + ".build.mp4")
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
                   # Jedes Snapshot hält 1/OUT_FPS s (raufgezoomt) — das
                   # macht aus 1800 Standbildern einen ~90-s-Timelapse.
                   "-framerate", str(OUT_FPS), "-i", str(seq / "%05d.jpg"),
                   "-c:v", "libx264", "-preset", "veryfast",
                   "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
                   "-movflags", "+faststart", str(tmp)]
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(proc.communicate(), timeout=600)
            ok = proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0
        except Exception as exc:
            return {"ok": False, "reason": "error", "label": label,
                    "frames": len(sel), "error": str(exc)[:200]}
        finally:
            # Symlinks aufräumen (Datei bleibt, nur die Verlinkung).
            for old in seq.glob("*.jpg"):
                try:
                    old.unlink()
                except OSError:
                    pass
        if not ok:
            err = (err or b"").decode(errors="replace")[-200:]
            tmp.unlink(missing_ok=True)
            return {"ok": False, "reason": "ffmpeg", "label": label,
                    "frames": len(sel), "error": err}
        tmp.replace(out)  # atomar
        return {"ok": True, "file": out.name, "label": label,
                "frames": len(sel),
                "duration_s": round(len(sel) / OUT_FPS, 1),
                "size": out.stat().st_size}

    # --- Scheduler ----------------------------------------------------
    async def tick(self) -> dict:
        built: List[dict] = []
        try:
            cams = self.get_cameras()
        except Exception as exc:
            logger.warning("Wochen-Timelapse: get_cameras: %s", exc)
            self.last_run = time.time()
            return {"built": built, "error": str(exc)[:120]}
        p0, p1, label = prev_week_window()
        for c in cams:
            cid = c.get("id")
            if not cid or not c.get("weekly_timelapse"):
                continue
            if self.clip_path(cid, label).exists():
                continue  # diese Woche ist schon gebaut
            res = await self.build(cid, week=label,
                                   t0=p0.timestamp(), t1=p1.timestamp())
            self.last_build = {"cam_id": cid, "label": label, "res": res,
                               "at": time.time()}
            built.append({"cam_id": cid, **res})
            if res.get("ok"):
                logger.info("Wochen-Timelapse %s %s: %d Frames → %.0f s",
                            cid, label, res.get("frames", 0),
                            res.get("duration_s", 0))
        self.last_run = time.time()
        return {"built": built, "week": label}

    async def _loop(self) -> None:
        try:
            await asyncio.sleep(STARTUP_DELAY_S)
        except asyncio.CancelledError:
            return
        while True:
            try:
                await self.tick()
            except Exception as exc:
                logger.warning("Wochen-Timelapse tick: %s", exc)
            await asyncio.sleep(TICK_S)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
