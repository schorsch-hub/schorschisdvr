"""Reachability-Prober: Ping je Kamera auf ihren RTSP-Port (20.11.).

Läuft als Hintergrund-Task im App-Prozess (alle 60s), Ergebnis in
cam.reachable (bool) + cam.last_probe_at. Der Port kommt aus der
rtsp_url (Standard 554); Ergebnis landet im health_snapshot.
"""
import asyncio
import logging
import socket
import time
from typing import Optional
from urllib.parse import urlparse

from camera.rtsp import StreamState

logger = logging.getLogger("reachability")


def rtsp_port_from_url(url: str, default: int = 554) -> int:
    try:
        parsed = urlparse(url)
        if parsed.port:
            return parsed.port
    except (ValueError, AttributeError):
        pass
    return default


async def ping_port(host: str, port: int, timeout: float = 3.0) -> bool:
    """TCP-Connect-Test — True, wenn Port offen (Verbindung annehmbar)."""
    try:
        _, w = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout)
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


class ReachabilityProber:
    """60s-Loop: alle Kameras TCP-pingen, Ergebnis am Camera-Objekt."""

    def __init__(self, manager, interval_s: float = 60.0):
        self.manager = manager
        self.interval_s = max(10.0, float(interval_s))
        self._task: Optional[asyncio.Task] = None
        self._wanted = False
        # Letzter bekannter Reachability-Status pro Kamera (für
        # Rückkehr-Erkennung: offline -> online triggert Neustart).
        self._last_reachable: dict[str, Optional[bool]] = {}

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._wanted = True
        self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        self._wanted = False
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        while self._wanted:
            try:
                await self.probe_all()
            except Exception as exc:
                logger.warning("Reachability-Probe fehlgeschlagen: %s", exc)
            await asyncio.sleep(self.interval_s)

    async def probe_all(self) -> None:
        # Parallel mit Timeout-Grenze (21.11., Bugfix-Runde): vorher SERIELL
        # — eine hängende Kamera (3s-Timeout) verzögerte alle dahinter um
        # ihre Wartezeit; bei 4 Kameras mit Flap waren das bis zu 12s pro
        # Zyklus, in denen die Badge-States gestaffelt aktualisiert wurden.
        cams = [c for c in self.manager.list_cameras()]
        ergebnisse = await asyncio.gather(
            *(self._probe_eins(c) for c in cams), return_exceptions=True)
        for cam, res in zip(cams, ergebnisse):
            if isinstance(res, Exception):
                logger.warning("Probe %s fehlgeschlagen: %s", cam.id, res)

    async def _probe_eins(self, cam) -> None:
        host = cam.host
        if not host:
            cam.reachable = None          # unbekannt (z. B. localhost ohne IP)
            return
        port = rtsp_port_from_url(cam.rtsp_url)
        erreichbar = await ping_port(host, port)
        cam.reachable = erreichbar
        cam.last_probe_at = time.time()

        # ---- Fall 5: Kamera-Rückkehr-Restart -----------------------------
        # War die Kamera zuletzt offline und ist sie jetzt wieder da,
        # während kein Stream läuft (watchdog aus, Idle-Freigabe)?
        # Dann automatisch neu starten — „Power zurück, DVR merkt nix"
        # löst sich von selbst. Bei enabled=False aus Respekt nicht
        # anrühren (der Nutzer hat die Kamera bewusst ausgeschaltet).
        vorher = self._last_reachable.get(cam.id)
        if (vorher is False and erreichbar
                and cam.enabled
                and cam.state in (StreamState.STOPPED, StreamState.ERROR)
                and cam.mjpeg_process is None):
            logger.info(
                "Reachability %s: zurückgekommen (%s:%s), starte Stream neu",
                cam.name, host, port)
            try:
                await self.manager.start_mjpeg(cam.id)
            except Exception as exc:
                logger.warning(
                    "Reachability %s: Rückkehr-Start fehlgeschlagen: %s",
                    cam.id, exc)
        self._last_reachable[cam.id] = erreichbar
        if not erreichbar:
            logger.info("Reachability %s: %s:%s offline",
                        cam.name, host, port)
