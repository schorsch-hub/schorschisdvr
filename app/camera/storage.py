"""Speicherverwaltung mit einstellbarer Retention (Nachbau).

Policy-basiert: maximale Gesamtgröße, maximales Alter, optionaler
Notlauf-Reserve. ÄltesteEvents werden zuerst gelöscht; geschützte
Events (LOCK-Marker) bleiben erhalten. Automatischer Background-Task
prüft periodisch; manuelles Cleanup jederzeit möglich.
"""

import asyncio
import json
import logging
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

logger = logging.getLogger("storage")

DEFAULT_POLICY = {
    "enabled": True,          # Auto-Cleanup aktiv
    "max_total_gb": 2.0,      # harte Grenze: älteste löschen bis erreicht
    "max_age_days": 7,        # Events älter als X Tage löschen (0 = nie)
    "buffer_max_age_days": 7, # Buffer-Segments (Rolling) älter als X Tage
                              # löschen (0 = nie) — 23.11.: ohne dieses Limit
                              # wuchs buffer/ endlos (14+ GB)
    "buffer_max_gb": 2.0,     # 8.12.: RING-Buffer — globale Obergrenze für
                              # buffer/ (alle Kameras). Älteste Segments
                              # raus, sobald überschritten (0 = aus, nur Alter).
    "min_free_gb": 5.0,       # Notlauf: nie unter X GB freien Speicher kommen
    "check_interval_s": 300,  # Auto-Check alle 5 Min
    # 22.12. (Mikes GO): Snapshots (motion/<cam>/*.jpg — Dauer-Snapshot +
    # Motion) altern ebenfalls. Ohne dieses Limit wuchs motion/ endlos
    # (Garten-PC: 27752 Snapshots / 3.8 GB seit Dec 6). 0 = nie löschen.
    "snapshot_max_age_days": 30,
}

# Pro Kamera: so viele JÜNGSTE Buffer-Segments bleiben IMMER stehen, auch
# wenn das GB-Limit kleiner ist. Schützt den aktiven ffmpeg-Schreiber
# (das frischste Segment) UND den Pre-Buffer (liest die letzten
# pre_segments≈12). Events speichern ihre eigene Kopie — der Rolling-
# Buffer ist nur Lookback, also darf das Limit ihn beschneiden.
RING_KEEP_RECENT = 30


@dataclass
class EventStat:
    event_id: str
    cam_id: str
    path: Path
    size_bytes: int
    mtime: float
    locked: bool
    reason: str = "motion"


@dataclass
class StoragePolicy:
    enabled: bool = True
    max_total_gb: float = 2.0
    max_age_days: int = 7
    buffer_max_age_days: int = 7
    buffer_max_gb: float = 2.0
    min_free_gb: float = 5.0
    check_interval_s: int = 300
    snapshot_max_age_days: int = 30   # 22.12. (Mikes GO): Snapshots altern

    @classmethod
    def from_dict(cls, d: dict) -> "StoragePolicy":
        return cls(
            enabled=bool(d.get("enabled", True)),
            max_total_gb=float(d.get("max_total_gb", 2.0)),
            max_age_days=int(d.get("max_age_days", 7)),
            buffer_max_age_days=int(d.get("buffer_max_age_days", 7)),
            buffer_max_gb=float(d.get("buffer_max_gb", 2.0)),
            min_free_gb=float(d.get("min_free_gb", 5.0)),
            check_interval_s=int(d.get("check_interval_s", 300)),
            snapshot_max_age_days=int(d.get("snapshot_max_age_days", 30)),
        )


class StorageManager:
    """Retention + Auto-Cleanup für das Event-Verzeichnis."""

    def __init__(self, recordings_dir: Path,
                 policy: Optional[StoragePolicy] = None,
                 clock: Optional[Callable[[], float]] = None):
        self.root = Path(recordings_dir)
        self.events_dir = self.root / "events"
        self.policy = policy or StoragePolicy()
        self._clock = clock or time.time
        self._task: Optional[asyncio.Task] = None
        self.last_run: Optional[dict] = None
        self.last_cleanup: Optional[dict] = None

    # --- Policy-Persistenz ------------------------------------------------

    def _policy_path(self) -> Path:
        return self.root / "storage-policy.json"

    def load_policy(self) -> StoragePolicy:
        p = self._policy_path()
        if p.exists():
            try:
                self.policy = StoragePolicy.from_dict(
                    json.loads(p.read_text(encoding="utf-8")))
            except Exception as exc:
                logger.warning("Policy-Datei korrupt: %s", exc)
        return self.policy

    def save_policy(self, policy: StoragePolicy) -> None:
        self.policy = policy
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._policy_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(policy), indent=2), encoding="utf-8")
        tmp.replace(self._policy_path())
        logger.info("Speicher-Policy gespeichert: %s", asdict(policy))

    # --- Events einsammeln -------------------------------------------------

    def _event_stats(self) -> List[EventStat]:
        stats: List[EventStat] = []
        if not self.events_dir.is_dir():
            return stats
        for cam_dir in self.events_dir.iterdir():
            if not cam_dir.is_dir():
                continue
            for ev in cam_dir.iterdir():
                if not ev.is_dir():
                    continue
                size = 0
                files = list(ev.iterdir())
                for f in files:
                    try:
                        size += f.stat().st_size
                    except OSError:
                        continue
                # Auslöser aus meta.json (Default „motion“ für Alt-Events)
                reason = "motion"
                meta = ev / "meta.json"
                if meta.is_file():
                    try:
                        reason = str(json.loads(
                            meta.read_text(encoding="utf-8")).get("reason", "motion"))
                    except (OSError, ValueError) as exc:
                        logger.warning("meta.json unlesbar %s: %s", ev.name, exc)
                stats.append(EventStat(
                    event_id=ev.name,
                    cam_id=cam_dir.name,
                    path=ev,
                    size_bytes=size,
                    mtime=ev.stat().st_mtime,
                    locked=(ev / "LOCK").exists(),
                    reason=reason,
                ))
        # Älteste zuerst
        stats.sort(key=lambda s: s.mtime)
        return stats

    def _snapshot_stats(self) -> dict:
        """Snapshot-Stats (motion/<cam>/*.jpg) — 22.12., Mikes Wunsch:
        Anzahl + Größe sollen in der Speicherverwaltung TAUCHEN und beim
        Aufräumen MITGELÖSCHT werden.

        Snapshots leben in recordings/motion/<cam>/ (Dauer-Snapshots mit
        _snap_-Marker + Motion-Snapshots). Der Ordner wird von
        recorder.snapshots_dir / motion.motion_dir genutzt — storage.py
        kannte ihn bisher NICHT (zählte nur events/ + buffer/).

        Gibt {count, bytes, gb, per_cam: {cam_id: count}} zurück.
        """
        motion_dir = self.root / "motion"
        count = 0
        total = 0
        per_cam: Dict[str, int] = {}
        if not motion_dir.is_dir():
            return {"count": 0, "bytes": 0, "gb": 0.0, "per_cam": {}}
        for cam_dir in motion_dir.iterdir():
            if not cam_dir.is_dir():
                continue
            cam_count = 0
            for f in cam_dir.iterdir():
                if not f.is_file() or not f.name.lower().endswith((".jpg", ".jpeg")):
                    continue
                try:
                    total += f.stat().st_size
                except OSError:
                    continue
                cam_count += 1
            if cam_count:
                per_cam[cam_dir.name] = cam_count
                count += cam_count
        return {
            "count": count,
            "bytes": total,
            "gb": round(total / 1024 ** 3, 3),
            "per_cam": per_cam,
        }

    def usage(self) -> dict:
        stats = self._event_stats()
        total = sum(s.size_bytes for s in stats)
        disk = shutil.disk_usage(self.root)
        locked = sum(1 for s in stats if s.locked)
        buf = self._buffer_stats()
        snaps = self._snapshot_stats()
        return {
            "events": len(stats),
            "locked_events": locked,
            "total_bytes": total,
            "total_gb": round(total / 1024 ** 3, 3),
            "buffer_bytes": buf["bytes"],
            "buffer_gb": round(buf["bytes"] / 1024 ** 3, 3),
            "buffer_segments": buf["segments"],
            # 22.12. (Mikes Wunsch): Snapshots mitzählen
            "snapshots": snaps["count"],
            "snapshot_bytes": snaps["bytes"],
            "snapshot_gb": snaps["gb"],
            "snapshots_per_cam": snaps["per_cam"],
            "disk_free_gb": round(disk.free / 1024 ** 3, 1),
            "disk_total_gb": round(disk.total / 1024 ** 3, 1),
            "oldest_event": time.strftime("%Y-%m-%d %H:%M", time.localtime(
                stats[0].mtime)) if stats else None,
            "policy": asdict(self.policy),
        }

    def _buffer_stats(self) -> dict:
        """Größe/Anzahl der Rolling-Buffer-Segments (23.11. —
        buffer/ war der unsichtbare Speicherplatzfresser)."""
        buf = self.root / "buffer"
        n = 0
        sz = 0
        if buf.is_dir():
            for cam_dir in buf.iterdir():
                if not cam_dir.is_dir():
                    continue
                for f in cam_dir.iterdir():
                    if f.is_file():
                        try:
                            sz += f.stat().st_size
                            n += 1
                        except OSError:
                            continue
        return {"bytes": sz, "segments": n}

    # --- Lösch-Logik --------------------------------------------------------

    def _delete_event(self, stat: EventStat) -> None:
        shutil.rmtree(stat.path, ignore_errors=True)

    def _would_clean(self, events: List[EventStat],
                     now: float) -> List[EventStat]:
        """Welche Events MÜSSTEN gelöscht werden (ohne min_free-Reserve)?"""
        doomed: List[EventStat] = []
        max_bytes = self.policy.max_total_gb * 1024 ** 3
        total = sum(s.size_bytes for s in events)

        # 1. Alter: Events älter als max_age_days
        if self.policy.max_age_days > 0:
            cutoff = now - self.policy.max_age_days * 86400
            for s in events:
                if s.locked:
                    continue
                if s.mtime < cutoff:
                    doomed.append(s)
            total -= sum(s.size_bytes for s in doomed)

        # 2. Größe: älteste zuerst bis unter max_total_gb (locked ausgenommen)
        if total > max_bytes:
            for s in events:
                if s.locked or s in doomed:
                    continue
                if total <= max_bytes:
                    break
                doomed.append(s)
                total -= s.size_bytes
        return doomed

    def _buffer_would_clean(self, now: float) -> list:
        """Buffer-Segments, die wegen Alters gelöscht werden (23.11.).
        0 = kein Limit. Lock-Marker gibt's im Buffer nicht — das ist
        bewusst: Rolling-Aufzeichnung ist kein bewahrtes Material."""
        if self.policy.buffer_max_age_days <= 0:
            return []
        buf = self.root / "buffer"
        if not buf.is_dir():
            return []
        cutoff = now - self.policy.buffer_max_age_days * 86400
        doomed = []
        for cam_dir in buf.iterdir():
            if not cam_dir.is_dir():
                continue
            for f in cam_dir.iterdir():
                if not f.is_file():
                    continue
                try:
                    if f.stat().st_mtime < cutoff:
                        doomed.append(f)
                except OSError:
                    continue
        return doomed

    def _snapshot_would_clean(self, now: float) -> list:
        """Snapshots (motion/<cam>/*.jpg), die wegen Alters gelöscht werden
        (22.12., Mikes GO: snapshot_max_age_days, default 30). 0 = kein
        Limit. Snapshots haben kein Lock-Konzept (beliebig regenerierbar —
        der Dauer-Snapshot schreibt alle 15 s neue). Analog zu
        _buffer_would_clean, aber über motion/ statt buffer/."""
        if self.policy.snapshot_max_age_days <= 0:
            return []
        motion_dir = self.root / "motion"
        if not motion_dir.is_dir():
            return []
        cutoff = now - self.policy.snapshot_max_age_days * 86400
        doomed = []
        for cam_dir in motion_dir.iterdir():
            if not cam_dir.is_dir():
                continue
            for f in cam_dir.iterdir():
                if not f.is_file() or not f.name.lower().endswith((".jpg", ".jpeg")):
                    continue
                try:
                    if f.stat().st_mtime < cutoff:
                        doomed.append(f)
                except OSError:
                    continue
        return doomed

    def _buffer_ring_doomed(self) -> list:
        """Ring-Buffer-Trim (8.12., Mikes Auftrag): buffer/ ist ein
        RING mit einer GLOBALEN Größen-Grenze (buffer_max_gb, alle
        Kameras zusammen). Solange die Summe über dem Limit liegt,
        verschwinden die äLTESTEN Segments — aber pro Kamera bleiben die
        RING_KEEP_RECENT jünsten IMMER stehen (schützt den aktiven
        ffmpeg-Schreiber + den Pre-Buffer, der die letzten ~12 Segments
        liest). Events tragen ihre eigene Kopie, also darf der Ring hier
        beschneidet werden.

        buffer_max_gb <= 0 = aus (nur das Alter-Limit greift).
        Liefert die zu löschenden Pfade (no-op, solange unter Limit)."""
        limit_bytes = self.policy.buffer_max_gb * 1024 ** 3
        if limit_bytes <= 0:
            return []
        buf = self.root / "buffer"
        if not buf.is_dir():
            return []
        # Pro Kamera: Segments nach mtime (älter → neuer), mit Größen.
        cams: dict = {}
        total = 0
        for cam_dir in buf.iterdir():
            if not cam_dir.is_dir():
                continue
            entries = []
            for f in cam_dir.iterdir():
                if not f.is_file() or not f.name.endswith(".ts"):
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                entries.append((st.st_mtime, f, st.st_size))
                total += st.st_size
            entries.sort(key=lambda e: e[0])  # älteste zuerst
            cams[cam_dir.name] = entries
        # Nur trimmen, wenn wirklich über dem Limit.
        if total <= limit_bytes:
            return []
        doomed = []
        while total > limit_bytes:
            # Globaal ältesten Kandidaten suchen — aber NIEMALS die
            # RING_KEEP_RECENT jünsten einer Kamera anfassen.
            victim_cam = None
            victim_idx = 0
            victim_key = None
            for name, entries in cams.items():
                # Anzahl jünger-geschützter = wie viele dürfen bleiben
                if len(entries) <= RING_KEEP_RECENT:
                    continue  # diese Kamera liegt am Boden, nichts zu trimmen
                # älteste TRIMMBARE = Index 0 (falls > KEEP)
                idx = 0
                if victim_key is None or entries[idx][0] < victim_key[0]:
                    victim_key = entries[idx]
                    victim_cam = name
                    victim_idx = idx
            if victim_cam is None:
                # Alle Kameras nur noch geschützt → Abbruch (Boden erreicht).
                break
            _mt, f, size = cams[victim_cam].pop(victim_idx)
            total -= size
            doomed.append(f)
        return doomed

    def cleanup(self, reason: str = "manual") -> dict:
        """Führt Retention aus. Gibt Report zurück."""
        now = self._clock()
        events = self._event_stats()
        before_bytes = sum(s.size_bytes for s in events)
        doomed = self._would_clean(events, now)

        freed = 0
        removed = 0
        buf_removed = 0
        for s in doomed:
            self._delete_event(s)
            freed += s.size_bytes
            removed += 1

        # Buffer-Aufzeichnung: (1) Alters-Limit (23.11.) + (2) RING-
        # Größen-Limit (8.12.) — beides zählt in buf_removed (beides ist
        # Rolling-Buffer, kein bewahrtes Material).
        buf_doomed = self._buffer_would_clean(now)
        for f in buf_doomed:
            try:
                freed += f.stat().st_size
            except OSError:
                pass
            try:
                f.unlink()
            except OSError:
                pass
            else:
                buf_removed += 1

        # (2) Ring-Buffer: globale GB-Grenze — älteste raus, jünste pro
        # Kamera geschützt. Läuft NACH dem Alter-Sweep, scannt live, also
        # wirkt es auf den aktuellen (bereits age-geräumten) Zustand.
        ring_doomed = self._buffer_ring_doomed()
        for f in ring_doomed:
            try:
                freed += f.stat().st_size
            except OSError:
                pass
            try:
                f.unlink()
            except OSError:
                pass
            else:
                buf_removed += 1

        # 22.12. (Mikes GO): Snapshots (motion/<cam>/*.jpg) altern nach
        # snapshot_max_age_days (default 30). Ohne dieses Limit wuchs
        # motion/ endlos (Garten-PC: 27752 Snapshots / 3.8 GB). Läuft
        # NACH dem Buffer-Sweep, unabhängig von Events/Buffer.
        snap_removed = 0
        snap_doomed = self._snapshot_would_clean(now)
        for f in snap_doomed:
            try:
                freed += f.stat().st_size
            except OSError:
                pass
            try:
                f.unlink()
            except OSError:
                pass
            else:
                snap_removed += 1

        # min_free_gb: Notlauf-Reserve — wenn wenig Speicher, mehr löschen
        after = self._event_stats()
        current_free = shutil.disk_usage(self.root).free
        reserve = self.policy.min_free_gb * 1024 ** 3
        emergency = 0
        if current_free < reserve:
            for s in after:
                if s.locked:
                    continue
                current_free += s.size_bytes
                self._delete_event(s)
                removed += 1
                emergency += 1
                if current_free >= reserve:
                    break

        report = {
            "ts": int(now),
            "reason": reason,
            "removed": removed,
            "buffer_removed": buf_removed,
            "snapshots_removed": snap_removed,
            "emergency_removed": emergency,
            "freed_bytes": freed,
            "freed_gb": round(freed / 1024 ** 3, 3),
            "events_before": len(events),
            "events_after": len(self._event_stats()),
            "bytes_before": before_bytes,
        }
        self.last_cleanup = report
        logger.info("Cleanup (%s): %d Events + %d Buffer-Segments + %d Snapshots gelöscht, %.2f GB frei",
                    reason, report["removed"], report["buffer_removed"],
                    snap_removed, report["freed_gb"])
        return report

    def purge(self, reason: str = "manual-purge") -> dict:
        """Harter Löschlauf (23.11., Mike): ALLE ungeschützten Aufnahmen +
        Buffer-Segments löschen — unabhängig von der Policy.
        Geschützte Events (LOCK) bleiben. Der Policy-basierte Cleanup
        bleibt dem Auto-Cleanup vorbehalten; der UI-Button macht genau
        das, was er verspricht: komplett aufräumen."""
        now = self._clock()
        events = self._event_stats()
        before_bytes = sum(s.size_bytes for s in events)

        freed = 0
        removed = 0
        for s in events:
            if s.locked:
                continue
            freed += s.size_bytes
            self._delete_event(s)
            removed += 1

        # Buffer: ALLE Segments (kein Alters-Limit, kein Lock-Konzept).
        # Achtung: Path.unlink() gibt IMMER None zurück (auch missing_ok) —
        # nicht als Truth-Value verwenden, sonst zählt buf_removed nie.
        buf = self.root / "buffer"
        buf_removed = 0
        if buf.is_dir():
            for cam_dir in buf.iterdir():
                if not cam_dir.is_dir():
                    continue
                for f in cam_dir.iterdir():
                    if not f.is_file():
                        continue
                    try:
                        sz = f.stat().st_size
                        f.unlink()
                        freed += sz
                        buf_removed += 1
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass

        # 22.12. (Mikes Wunsch): Snapshots (motion/<cam>/*.jpg) MIT Löschen.
        # Der Aufräum-Button räumt jetzt ALLES auf: Events + Buffer +
        # Snapshots. Snapshots haben kein Lock-Konzept (die sind beliebig
        # regenerierbar — Dauer-Snapshot schreibt alle 15 s neue).
        motion_dir = self.root / "motion"
        snap_removed = 0
        if motion_dir.is_dir():
            for cam_dir in motion_dir.iterdir():
                if not cam_dir.is_dir():
                    continue
                for f in cam_dir.iterdir():
                    if not f.is_file() or not f.name.lower().endswith((".jpg", ".jpeg")):
                        continue
                    try:
                        sz = f.stat().st_size
                        f.unlink()
                        freed += sz
                        snap_removed += 1
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass

        report = {
            "ts": int(now),
            "reason": reason,
            "removed": removed,
            "buffer_removed": buf_removed,
            "snapshots_removed": snap_removed,
            "emergency_removed": 0,
            "freed_bytes": freed,
            "freed_gb": round(freed / 1024 ** 3, 3),
            "events_before": len(events),
            "events_after": len(self._event_stats()),
            "bytes_before": before_bytes,
            "locked_kept": sum(1 for s in events if s.locked),
        }
        self.last_cleanup = report
        logger.info("Purge (%s): %d Events + %d Buffer-Segments + %d Snapshots gelöscht, %.2f GB frei (%d geschützt behalten)",
                    reason, removed, buf_removed, snap_removed, report["freed_gb"],
                    report["locked_kept"])
        return report

    # --- Auto-Task -----------------------------------------------------------

    async def _loop(self) -> None:
        while True:
            try:
                if self.policy.enabled:
                    self.cleanup(reason="auto")
                self.last_run = {"ts": int(self._clock()),
                                 "usage": self.usage()}
            except Exception as exc:
                logger.warning("Auto-Cleanup Fehler: %s", exc)
            await asyncio.sleep(max(30, self.policy.check_interval_s))

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())
        logger.info("Speicher-Verwaltung gestartet (Intervall %ss)",
                    self.policy.check_interval_s)

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Speicher-Verwaltung gestoppt")

    # --- Lock/Unlock -----------------------------------------------------------

    def lock_event(self, cam_id: str, event_id: str, lock: bool = True) -> bool:
        ev = self.events_dir / cam_id / event_id
        marker = ev / "LOCK"
        if not ev.is_dir():
            return False
        if lock:
            marker.write_text(str(int(self._clock())), encoding="utf-8")
        else:
            marker.unlink(missing_ok=True)
        logger.info("Event %s/%s: %s", cam_id, event_id,
                    "geschützt" if lock else "Schutz entfernt")
        return True

    def list_events(self, limit: int = 50) -> List[dict]:
        stats = sorted(self._event_stats(), key=lambda s: s.mtime, reverse=True)
        return [
            {
                "event_id": s.event_id,
                "cam_id": s.cam_id,
                "size_bytes": s.size_bytes,
                "size_mb": round(s.size_bytes / 1048576, 1),
                "age_days": round((self._clock() - s.mtime) / 86400, 2),
                "locked": s.locked,
                "reason": s.reason,
                "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(s.mtime)),
            }
            for s in stats[:limit]
        ]
