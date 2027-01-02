"""SchorschisDVR — Baustein 1: RTSP-Streaming (FastAPI-App).

Startet Kamera-Manager, Web-UI, MJPEG-Relay und Echtzeit-Audio.
"""

import asyncio
import errno
import ipaddress
import json
import logging
import os
import socket
import re
import time
from dataclasses import asdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
    FileResponse,
)
from fastapi.staticfiles import StaticFiles

from camera.rtsp import (CameraManager, probe_stream, StreamState,
                       rtsp_args, rtsp_url_with_creds,
                       resolve_background_url, probe_fallback_urls,
                       camera_credentials)
from camera import proxy as stream_proxy
from camera import creds_store
from camera.weekly import WeeklyTimelapse, prev_week_window, week_window_from_label
from camera.motion import MotionManager, MotionConfig
from camera.record import RecordingManager, RecordConfig
from camera.timeline import (TimelineIndex, paginate, slot_nav,
                             collect_snapshots)
from camera.zones import Zone, ZoneStore
from camera.storage import StorageManager, StoragePolicy
from camera.context_rules import ContextRuleEngine, DAYS as RULE_DAYS
from camera.yolo_detect import YoloManager, YoloDetector, COCO_CLASSES
from camera.ptz import PtzController, parse_rtsp_url
from camera.imaging import ImagingController, ImagingCredentials
from camera.audio_ws import AudioManager, SAMPLE_RATE, CHANNELS

# Binär-Frames über WebSocket: Starlette nimmt bytes direkt an.
from fastapi import WebSocket, WebSocketDisconnect

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("app")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("CONFIG_PATH", BASE_DIR / "config.json"))
RECORDINGS_DIR = Path(os.environ.get("RECORDINGS_DIR", BASE_DIR.parent / "recordings"))
# Pro-Kamera-Credentials (16.11.): im Workdir-Bind-Mount, überlebt
# Container-Recreates (Lektion .glynav.env vom 15.11.). Pfad relativ zum
# Config-Verzeichnis — im Container ist das der Workdir.
CREDS_DIR = Path(os.environ.get("CREDS_DIR", CONFIG_PATH.parent / "creds"))
MAX_WIDTH = int(os.environ.get("STREAM_MAX_WIDTH", "1280"))

# Wohin setup_creds.sh Kamerapasswörter schreibt (11.11., Token-Refresh).
# Liegt im Container, chmod 600, nicht im Repo.
TOKEN_CRED_FILE = "/root/.glynav.env"
# Erreichbar auch per Env (z. B. fuer Tests / anderes File).
TOKEN_CRED_FILE = os.environ.get("GLYNAV_CRED_FILE", TOKEN_CRED_FILE)

# App-Log für das Log-Panel (9.11.). Derselbe Pfad wie in start.sh —
# steht absichtlich NICHT im Repo (läuft im Container).
LOG_PATH = Path(os.environ.get("APP_LOG_PATH", "/tmp/schorschisdvr-app.log"))

# Multi-KI (8.11.): Wie viele Kameras dürfen gleichzeitig inferenzieren.
# Default = Kerne, denn jede KI-Instanz braucht mindestens 1 Inferenz-Thread.
# CPU_BUDGET (Env KI_CPU_BUDGET) teilt die Threads fair auf — steht es unter
# der Kernzahl, bleibt Reserve für MJPEG-Relay und Web-UI.
KI_CPU_BUDGET = int(os.environ.get("KI_CPU_BUDGET", os.cpu_count() or 2))
KI_MAX_CONCURRENT = int(os.environ.get("KI_MAX_CONCURRENT", KI_CPU_BUDGET))

# MJPEG-Watchdog-Schwellen (8.11.). Defaults passen zum Dauerbetrieb;
# per Env kurzfristig absenkbar — z. B. STALL_TIMEOUT_S=6 für einen
# E2E-Beweis, ohne erst deploien zu müssen.
STALL_TIMEOUT_S = float(os.environ.get("STALL_TIMEOUT_S", "30"))
IDLE_NO_CLIENT_S = float(os.environ.get("IDLE_NO_CLIENT_S", "60"))


def load_config() -> list:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cameras = data.get("cameras", []) if isinstance(data, dict) else (
                data if isinstance(data, list) else [])
            # Token-Refresh-Felder (11.11.): Defaults ergaenzen, damit ältere
            # Configs ohne diese Felder weiterhin laden (idempotent).
            # enabled/streams (15.11.): Kamera-Dialog — Default enabled=True,
            # ältere Configs verhalten sich weiter wie bisher.
            for entry in cameras:
                entry.setdefault("token_ip", None)
                entry.setdefault("token_port", 8899)
                entry.setdefault("token_cred_file", None)
                entry.setdefault("rtsp_transport", "tcp")
                entry.setdefault("enabled", True)
                if not isinstance(entry.get("streams"), list):
                    entry["streams"] = []
                entry.setdefault("cred_file", None)
                # View-Einstellungen (16.11.): None = Global-Default
                # (STREAM_MAX_WIDTH) bzw. volle Quell-Framerate.
                if entry.get("view_width") is not None:
                    entry["view_width"] = int(entry["view_width"])
                else:
                    entry["view_width"] = None
                if entry.get("view_fps") is not None:
                    entry["view_fps"] = float(entry["view_fps"])
                else:
                    entry["view_fps"] = None
            return cameras
        except Exception as exc:
            logger.error("Config nicht lesbar (%s): %s", CONFIG_PATH, exc)
    return []


def save_config(cameras: list) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"cameras": cameras}, indent=2, ensure_ascii=False)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(data, encoding="utf-8")
    try:
        tmp.replace(CONFIG_PATH)  # atomar
    except OSError as exc:
        if exc.errno != errno.EBUSY:
            raise
        # 24.11. (Mikes .61-Delete): config.json ist im eigenständigen
        # Container ein DATEI-Bind-Mount — os.replace() auf einen
        # Mount-Punkt schlägt mit EBUSY fehl. In-place in die vorhandene
        # Datei schreiben (nicht atomar, aber Config ist klein und das
        # Einzige, was zählt, ist dass sie landet). tmp bleibt liegen
        # (unlink auf Mount-Punkt-Name geht nicht, see below).
        with open(CONFIG_PATH, "r+b") as f:
            f.write(data.encode("utf-8"))
            f.truncate()      # PIL: ohne truncate bleibt der alte, längere
                              # Rest stehen → korruptes JSON (24.11. .61-Fall)
            f.flush()
            os.fsync(f.fileno())
        try:
            tmp.unlink()
        except OSError:
            pass  # .tmp neben Mount-Punkt: ungern, aber unkritisch
        logger.warning("config.json ist Bind-Mount (EBUSY) — in-place "
                       "geschrieben statt atomares Rename")


def camera_config(cam) -> dict:
    """Kamera als Config-Eintrag (inkl. Token-Refresh-Felder, 11.11.).

    Vorher bauten drei Stellen von Hand {"id", "name", "rtsp_url"} — die
    Token-Felder wären beim ersten Speichern verworfen worden und der
    Refresh still aufgegeben. Ein Helfer statt drei Kopien.
    """
    entry = {"id": cam.id, "name": cam.name, "rtsp_url": cam.rtsp_url}
    if cam.token_ip:
        entry["token_ip"] = cam.token_ip
        entry["token_port"] = cam.token_port
        entry["token_cred_file"] = cam.token_cred_file
    # Transport immer mitschreiben (kurz, und macht Migrationen explizit)
    entry["rtsp_transport"] = cam.rtsp_transport or "tcp"
    # ONVIF/PTZ-Port (26.11., Tapo): nur wenn gesetzt — sonst bleibt der
    # Eintrag klein und alte Configs kompatibel. FEHLTE beim ersten
    # Versuch (26.11. 03:1x): das Feld wurde geladen, aber nie wieder
    # gespeichert — der nächste save_config warf es weg, PTZ ging auf
    # 8899-Default und die .66 zeigte "kein PTZ".
    if getattr(cam, "onvif_port", None):
        entry["onvif_port"] = int(cam.onvif_port)
    # KI-Stream (27.11., Tapo .66): nur wenn gesetzt — siehe Kamera-Feld.
    # Gleiche Lektion wie onvif_port: das Feld muss WIEDER gespeichert
    # werden, sonst verliert es sich beim nächsten save_config.
    if getattr(cam, "background_stream_url", None):
        entry["background_stream_url"] = cam.background_stream_url
    # Power + Streams (15.11.): Persistenz für den Kamera-Dialog.
    entry["enabled"] = bool(cam.enabled)
    if cam.streams:
        entry["streams"] = cam.streams
    # Pro-Kamera-Credential-Datei (16.11.): Pfad reicht fürs Persistieren —
    # die Passwörter selbst bleiben in den 600er-Dateien im Bind-Mount.
    if cam.cred_file:
        entry["cred_file"] = cam.cred_file
    # View-Einstellungen (16.11.): nur mitschreiben wenn gesetzt — spart
    # Config-Platz und hält alte Configs kompatibel.
    if cam.view_width:
        entry["view_width"] = int(cam.view_width)
    if cam.view_fps:
        entry["view_fps"] = float(cam.view_fps)
    # KI-Panel-Einstellungen (6.12., Mikes Auftrag): pro Kamera
    # persistieren — gleiche Lektion wie onvif_port/view_width: Feld muss
    # WIEDER gespeichert werden, sonst verliert es sich beim nächsten
    # save_config. None-Werte bleiben weg (Defaults, kompatibel).
    if cam.ki_conf is not None:
        entry["ki_conf"] = float(cam.ki_conf)
    if cam.ki_classes is not None:
        entry["ki_classes"] = list(cam.ki_classes)
    if cam.ki_cooldown_s is not None:
        entry["ki_cooldown_s"] = float(cam.ki_cooldown_s)
    if cam.ki_auto_record is not None:
        entry["ki_auto_record"] = bool(cam.ki_auto_record)
    if cam.ki_trigger_classes is not None:
        entry["ki_trigger_classes"] = list(cam.ki_trigger_classes)
    if cam.ki_fps is not None:
        entry["ki_fps"] = float(cam.ki_fps)
    if cam.ki_post_buffer_s is not None:
        entry["ki_post_buffer_s"] = float(cam.ki_post_buffer_s)
    # Zentral-Proxy (11.12., Stufe 2): pro-Kamera-Option persistieren.
    # Wichtig für Config-Export/Restore (z. B. Garten-PC), sonst springt
    # eine deaktivierte Kamera nach dem Zurückspielen wieder auf den Proxy.
    if getattr(cam, "proxy_enabled", None) is not None:
        entry["proxy_enabled"] = bool(cam.proxy_enabled)
    # Wochen-Timelapse (17.12.): Default ist False, daher nur mitschreiben,
    # wenn aktiviert — beim Laden greift entry.get("weekly_timelapse", False).
    if getattr(cam, "weekly_timelapse", False):
        entry["weekly_timelapse"] = True
    return entry


manager = CameraManager(recordings_dir=RECORDINGS_DIR, max_width=MAX_WIDTH,
                       stall_timeout_s=STALL_TIMEOUT_S,
                       idle_no_client_s=IDLE_NO_CLIENT_S,
                       start_frame_timeout_s=float(
                           os.environ.get("START_FRAME_TIMEOUT_S", "60")))
zone_store = ZoneStore(zones_dir=RECORDINGS_DIR / "zones")
# Kontext-Regeln (22.11.): Persistenz neben den Zonen, eigene Datei.
rule_engine = ContextRuleEngine(RECORDINGS_DIR / "rules")
motion = MotionManager(recordings_dir=RECORDINGS_DIR, detector_width=640,
                      zone_store=zone_store)
recorder = RecordingManager(recordings_dir=RECORDINGS_DIR)


# --- MediaMTX-Zentral-Proxy (11.12., Stufe 2) --------------------------
# Eine Kamera-Session pro Kamera: MediaMTX zieht die Quelle (on-demand,
# nur solange Consumer lesen) und verteilt an alle Consumer (KI/Motion/
# Snapshot/Rolling/Alarm/Ton + Live-View MJPEG). Die Resolver
# liefern die Consumer-URL/-Args; ist der Proxy-Pfad nicht da (DVR_PROXY
# aus, MediaMTX weg, Pfad-Anlage fehlgeschlagen), kommen DIREKT-URL und
# Normal-Args zurück — ein ausgefallener MediaMTX darf die DVR nicht
# blind machen (weicher Fallback).
def consumer_url(cam, background: bool = False) -> str:
    """Consumer-URL: lokal über MediaMTX, sonst Direkt-Kamera-URL."""
    fallback = (resolve_background_url(cam) if background
                else rtsp_url_with_creds(cam))
    return stream_proxy.consumer_rtsp_url(cam, fallback)


def consumer_args(cam) -> list:
    """Transport-Argumente passend zur Consumer-URL."""
    return stream_proxy.consumer_rtsp_args(cam, rtsp_args(cam))


def audio_source(cam) -> str:
    """Audio-URL (14.12., Mikes Wunsch: Ton über den Zentral-Proxy).

    Proxy-Pfad, wenn der einen sauber durch MediaMTX passierbaren
    Audio-Track liefert (G711 & Co.), sonst Direkt-Kamera-URL (AAC,
    `.61` — deren Track ist für RTSP-Leser stumm). Fallback-Kette:
    background-URL (Substream-Logik) als Kamera-URL."""
    return stream_proxy.audio_source_url(cam, resolve_background_url(cam))


def proxy_sync_camera(cam) -> None:
    """Proxy-Pfad einer Kamera nachführen (add/edit/token/transport).

    Merkt die Kamera für die Relay-Wache und Pfad-Recovery (12./13.12.):
    sonst bleiben ein abgestürzter Relay bzw. nach einem MediaMTX-Neustart
    verlorene Pfade für immer weg.

    proxy_enabled=False → Pfad entfernen (Kamera läuft direkt, z. B. für
    eine exotische Quelle, die der Proxy nicht sauber durchreicht).
    """
    try:
        stream_proxy.guard_register(cam)
        stream_proxy.recovery_register(cam)
    except Exception:
        pass

    if getattr(cam, "proxy_enabled", None) is False:
        stream_proxy.remove_proxy_path(cam.id)
        return
    try:
        stream_proxy.ensure_proxy_path(cam)
    except Exception as exc:
        logger.warning("Proxy-Pfad für %s nicht gesetzt: %s", cam.id, exc)


def proxy_sync_all_cameras() -> None:
    """Alle Proxy-Pfade nachführen + Quellen-Relays starten/stoppen.

    Das Relay (camera/proxy.py) fängt Kameras mit SDP ab, das MediaMTX
    strikt ablehnt (Hikvision .59, AAC-Track ohne config).
    """
    cams = manager.list_cameras()
    try:
        stream_proxy.sync_relays(cams)
    except Exception as exc:
        logger.warning("Relay-Sync fehlgeschlagen: %s", exc)
    for cam in cams:
        proxy_sync_camera(cam)


async def proxy_sync_all_cameras_async() -> None:
    """Wie oben, aber parallel und mit Warten auf Bereitschaft (11.12.).

    Problem beim Start: pfad-anlegen ist synchron, die Consumer (Autostart)
    liefen sofort los und ffmpeg bekam 404, weil MediaMTX den Kamera-Pull
    noch nicht fertig hatte. Hier: alle Pfade anlegen, dann nebenläufig
    warten (nicht 5x8s hintereinander) — max ~8s statt bis 40s.
    """
    cams = manager.list_cameras()
    await asyncio.to_thread(
        lambda: [proxy_sync_camera(c) for c in cams])
    await asyncio.gather(
        *(stream_proxy.wait_ready(c.id, timeout=8.0, cam=c)
          for c in cams if getattr(c, "proxy_enabled", None) is not False),
        return_exceptions=True)


def proxy_drop_camera(cam_id: str) -> None:
    try:
        stream_proxy.remove_proxy_path(cam_id)
    except Exception as exc:
        logger.warning("Proxy-Pfad für %s nicht entfernt: %s", cam_id, exc)
    # Aus Relay-Wache + Pfad-Recovery rausschmeißen (12./13.12.):
    # sonst würde die Wache den Relay einer gelöschten Kamera neu starten
    # bzw. die Recovery deren Pfad nach einem MediaMTX-Neustart wieder
    # anlegen (Phantom-Pfad).
    try:
        stream_proxy.guard_unregister(cam_id)
        stream_proxy.recovery_unregister(cam_id)
    except Exception:
        pass


# Modul-Hooks: MJPEG (rtsp.py) und Audio (audio_ws.py) laufen ab hier
# zentral über die Proxy-Resolver. Muss NACH
# den obigen Definitionen stehen (Import-Zeit).
import camera.rtsp as _rtsp_mod
import camera.audio_ws as _audio_mod
_rtsp_mod.consumer_url = consumer_url
_rtsp_mod.consumer_args = consumer_args
_audio_mod.consumer_url = consumer_url
_audio_mod.consumer_args = consumer_args
_audio_mod.audio_source = audio_source


def _proxy_source_url(cam):
    """Quelle für den MediaMTX-Pfad (Kamera-URL, NICHT Consumer-URL!).

    Hintergrund-Stream (AUTO: Substream bevorzugt, .61-Token inkl.) mit
    Credentials — die Auswahl trifft resolve_background_url(). Der
    Proxy-Pfad ist damit die EINE Quelle, die MediaMTX zieht; alle
    Consumer (KI/Motion/Rolling/Live) lesen lokal.
    """
    return resolve_background_url(cam, use_proxy=False)


# Proxy-Quelle setzen (Kamera-URL), NACHdem die App ihren
# Kamera-Resolver kennt; schließt den Kreis, ohne dass proxy.py auf
# app.py importiert (keine Zirkularität).
stream_proxy.proxy_source_url = _proxy_source_url

async def _await_proxy_ready(cam) -> None:
    """Kurz warten, bis der MediaMTX-Pfad Stream liefert (Stufe 2).

    Consumer (MJPEG/Audio/Recording) starten SOFORT nach dem Anlegen des
    Pfads — MediaMTX braucht aber einige hundert ms bis Sekunden, bis die
    Kamera-Verbindung steht. Ohne Warten sterben die ffmpeg-Prozesse mit
    ``404 Not Found`` (live erlebt nach Container-Neustart, 11.12.).
    Timeout bewusst kurz: danach startet der Consumer trotzdem (weicher
    Fallback, der MJPEG-Watchdog fängt den Rest).
    """
    try:
        if cam is not None:
            await stream_proxy.wait_ready(cam.id, timeout=8.0, cam=cam)
    except Exception:
        pass


# Kontext-Regeln (22.11.): Engine in die Manager verdrahten — NACH der
# Instanziierung, sonst NameError.
motion.rule_engine = rule_engine
recorder.rule_engine = rule_engine


# Transport-Fallback (24.11., Mikes .61-Zicken): der Recorder verifiziert
# beim Start, dass der konfigurierte Transport auch DATEN liefert (UDP
# der GLY/NAV ist nach Reboots mal tot). Verliert der konfigurierte
# Transport, gewinnt der andere — dieser Callback persistiert ihn in der
# Kamera-Config, damit Motion/KI/MJPEG/Probe (alle nutzen cam.rtsp_transport
# via rtsp_args) automatisch mitziehen. Ohne Callback wäre der lernende
# Fallback pro Prozess — und tot beim nächsten Container-Restart.
async def _on_transport_change(cam_id: str, transport: str) -> None:
    cam = manager.get_camera(cam_id)
    if cam is None:
        return
    cam.rtsp_transport = transport
    _persist_cameras()
    proxy_sync_camera(cam)


async def _on_url_change(cam_id: str) -> None:
    cam = manager.get_camera(cam_id)
    if cam is not None:
        proxy_sync_camera(cam)


recorder.on_transport_change = _on_transport_change
manager.on_url_change = _on_url_change
yolo_mgr = YoloManager(models_dir=BASE_DIR.parent / "models", detector_width=640,
                       cpu_budget=KI_CPU_BUDGET,
                       max_concurrent_ki=KI_MAX_CONCURRENT,
                       # Disk-Persistenz (19.11.): KI-Events überleben
                       # App-Neustarts (JSONL je Kamera unter recordings/)
                       events_dir=RECORDINGS_DIR)
# Echtzeit-Audio (12.11.): eigener Pfad, weil MJPEG kein Audio kann (HLS
# segment-gebunden ist (2s Segmente + Puffer = nicht echtzeitfähig).
audio_mgr = AudioManager()


async def on_motion_event(cam_id: str, coverage: float) -> None:
    """Auto-Trigger: Alarm-Aufzeichnung bei Bewegungserkennung.

    Kontext-Regeln (22.11.): vor dem Trigger prüfen, ob ein aktives Zeitfenster
    Motion-Alarme unterdrückt (z. B. „Nachbarn mähen um 18:00“). Die
    Sensitivität selbst wurde bereits im Loop per Regel-Boost angepasst.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        return
    if not rule_engine.check_trigger(cam_id, "motion").allowed:
        logger.info("Motion-Alarm unterdrückt (Kontext-Regel): %s (coverage=%.2f%%)",
                    cam_id, coverage * 100)
        return
    # Ringpuffer sicherstellen (Pre-Buffer sonst leer)
    if not recorder.rolling_active(cam_id):
        await recorder.start_rolling(
            cam_id, consumer_url(cam, background=True),
            rtsp_args=consumer_args(cam),
            has_audio=bool(getattr(cam.info, "has_audio", False)))
    result = await recorder.trigger(cam_id, consumer_url(cam, background=True),
                                   reason="motion",
                                   rtsp_args=consumer_args(cam))
    if result.get("ok"):
        logger.info("Auto-Aufnahme ausgelöst: %s (coverage=%.2f%%)",
                    result["event_id"], coverage * 100)


# Motion-Auto-Trigger verdrahten
motion.on_event = on_motion_event


# --- KI→Alarm-Auto-Trigger -------------------------------------------

async def on_ki_event(cam_id: str, objects: list) -> None:
    """Auto-Trigger: Alarm-Aufzeichnung bei KI-Erkennung.

    Kontext-Regeln (22.11.): klassenfilternde Zeitfenster (z. B. „nur person“)
    oder generelle Unterdrückung greifen VOR dem Trigger — so bleiben
    „irrelevante“ Erkennungen (cat bei Tag) still, „relevante“ (person
    nachts) lösen weiter Alarme aus.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        return
    klassen = [o.get("class") for o in objects if o.get("class")]
    if not rule_engine.check_trigger(cam_id, "ki", klassen).allowed:
        logger.info("KI-Alarm unterdrückt (Kontext-Regel): %s (%s)",
                    cam_id, ", ".join(klassen))
        return
    # Ringpuffer sicherstellen (Pre-Buffer sonst leer)
    if not recorder.rolling_active(cam_id):
        await recorder.start_rolling(
            cam_id, consumer_url(cam, background=True),
            rtsp_args=consumer_args(cam),
            has_audio=bool(getattr(cam.info, "has_audio", False)))
    # 27.11.: Aufnahmelänge (Post-Buffer) aus der KI-Config — Mikes
    # "Aufnahmelänge"-Feld. Fehlt sie (alte Sessions), bleibt der
    # Standard (10 s) über den None-Pfad in trigger() bestehen.
    ki_cfg = yolo_mgr.configs.get(cam_id, {})
    post_s = ki_cfg.get("post_buffer_s")
    try:
        post_s = float(post_s) if post_s else None
    except (TypeError, ValueError):
        post_s = None
    result = await recorder.trigger(cam_id, consumer_url(cam, background=True),
                                   reason="ki",
                                   rtsp_args=consumer_args(cam),
                                   post_buffer_s=post_s)
    if result.get("ok"):
        klassen = ", ".join(o["class"] for o in objects)
        logger.info("KI-Alarm ausgelöst: %s (%s)", result["event_id"], klassen)


# KI-Alarm-Callback verdrahten
yolo_mgr.on_event = on_ki_event


# ------------------------------------------------------------------ GIF-Prebuild
# 24.12. (Mikes GO: "bau einen Background-Prebuild ein"): Die GIFs der
# neuesten Events werden im Hintergrund vorgerbaut, damit die Timeline
# sie instant hat (statt ~1.3s pro Clip beim ersten View). Läuft als
# Task im Lifespan, prüft regelmäßig (alle 60s) und baut nur fehlende
# GIFs der jüngsten N Events pro Kamera (Settings: gif_prebuild +
# gif_prebuild_count). CPU-schonend: nur 1 ffmpeg-Paar pro Event, sequentiell.

async def _gif_prebuild_once() -> int:
    """Ein Prebuild-Durchlauf: fehlende GIFs der neuesten Events bauen.

    Gibt die Anzahl neu gebauter GIFs zurück. Läuft sequentiell (ein
    ffmpeg-Paar nach dem anderen), damit die CPU nicht überlastet wird.
    """
    s = _load_settings()
    if not s.get("gif_prebuild", True):
        return 0
    try:
        limit = max(1, min(50, int(s.get("gif_prebuild_count", 10))))
    except (TypeError, ValueError):
        limit = 10

    def _collect_candidates() -> list[tuple[Path, Path]]:
        """Sync-Sync: Kandidaten-Liste sammeln (ohne Event-Loop zu blockieren)."""
        jobs = []
        events_root = recorder.events_dir
        if not events_root.is_dir():
            return jobs
        for cam_dir in sorted(events_root.iterdir()):
            if not cam_dir.is_dir():
                continue
            cam_id = cam_dir.name
            if not manager.get_camera(cam_id):
                continue
            ev_dirs = sorted(
                (d for d in cam_dir.iterdir() if d.is_dir()),
                key=lambda d: d.name.rsplit("_", 1)[-1] if "_" in d.name else "0",
                reverse=True,
            )
            for ev_dir in ev_dirs[:limit]:
                gif_path = ev_dir / "preview.gif"
                if gif_path.is_file() and gif_path.stat().st_size > 0:
                    continue  # schon gebaut
                src = ev_dir / "event_full.mp4"
                if not (src.is_file() and src.stat().st_size > 2048):
                    src = ev_dir / "post_buffer.mp4"
                if not (src.is_file() and src.stat().st_size > 2048):
                    continue
                jobs.append((src, gif_path))
        return jobs

    jobs = await asyncio.to_thread(_collect_candidates)
    built = 0
    for src, gif_path in jobs:
        ok = await _build_event_gif(src, gif_path)
        if ok:
            built += 1
    return built


async def _gif_prebuild_loop() -> None:
    """Hintergrund-Schleife: alle 60s einen Prebuild-Durchlauf."""
    # Starte 30s nach App-Start (damit MediaMTX/Recorder bereit sind)
    await asyncio.sleep(30)
    while True:
        try:
            n = await _gif_prebuild_once()
            if n:
                logger.info("GIF-Prebuild: %d neue GIFs gebaut", n)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — Loop darf nie sterben
            logger.warning("GIF-Prebuild-Fehler: %s", exc)
        await asyncio.sleep(60)




@asynccontextmanager
async def lifespan(app: FastAPI):
    for entry in load_config():
        t_ip = entry.get("token_ip")
        t_port = int(entry.get("token_port") or 8899)
        t_cred = entry.get("token_cred_file")
        t_trans = (entry.get("rtsp_transport") or "tcp").lower()
        manager.add_camera(entry["id"], entry.get("name", entry["id"]),
                           entry["rtsp_url"],
                           token_ip=t_ip, token_port=t_port,
                           token_cred_file=t_cred,
                           rtsp_transport=t_trans,
                           enabled=bool(entry.get("enabled", True)),
                           streams=entry.get("streams") or [],
                           cred_file=entry.get("cred_file"),
                           view_width=entry.get("view_width"),
                           view_fps=entry.get("view_fps"),
                           onvif_port=entry.get("onvif_port"),
                           background_stream_url=entry.get("background_stream_url"),
                           ki_conf=entry.get("ki_conf"),
                           ki_classes=entry.get("ki_classes"),
                           ki_cooldown_s=entry.get("ki_cooldown_s"),
                           ki_auto_record=entry.get("ki_auto_record"),
                           ki_trigger_classes=entry.get("ki_trigger_classes"),
                           ki_fps=entry.get("ki_fps"),
                           ki_post_buffer_s=entry.get("ki_post_buffer_s"),
                           proxy_enabled=entry.get("proxy_enabled"),
                           weekly_timelapse=entry.get("weekly_timelapse"))
        # 6.12. (Mikes Auftrag): persistierte KI-Einstellungen in den
        # YoloManager heben — sonst zeigt das Panel nach einem Neustart
        # Defaults, obwohl die Config was anderes sagt.
        if any(k in entry for k in
               ("ki_conf", "ki_classes", "ki_cooldown_s", "ki_auto_record",
                "ki_trigger_classes", "ki_fps", "ki_post_buffer_s")):
            yolo_mgr.set_config(
                entry["id"],
                conf=entry.get("ki_conf"),
                classes=entry.get("ki_classes"),
                cooldown_s=entry.get("ki_cooldown_s"),
                auto_record=entry.get("ki_auto_record"),
                trigger_classes=entry.get("ki_trigger_classes"),
                ki_fps=entry.get("ki_fps"),
                post_buffer_s=entry.get("ki_post_buffer_s"),
            )
        logger.info("Kamera geladen: %s (enabled=%s)",
                    entry.get("name", entry["id"]),
                    bool(entry.get("enabled", True)))
    # Proxy-Pfade für alle Kameras nachführen (Stufe 2). Fehlt MediaMTX
    # oder ist DVR_PROXY=off, bleiben die Consumer im Direkt-Modus
    # (weicher Fallback, siehe consumer_url/consumer_args).
    # Pfade schon jetzt anlegen (nicht blockierend abwarten): das
    # Bereitschafts-Warten passiert im Autostart-Task GEMEINSAM und
    # parallel — hier würde ein await den Lifespan um bis zu 8s ziehen
    # und /api/health (Docker-Healthcheck start_period=20s) verzögern.
    await asyncio.to_thread(proxy_sync_all_cameras)
    # Relay-Wache: startet abgestürzte Quellen-Relays neu (12.12.).
    try:
        stream_proxy.guard_start()
    except Exception as exc:
        logger.warning("Relay-Wache nicht startbar: %s", exc)
    storage_mgr.start()  # Auto-Cleanup mit Retention-Policy
    # Wochen-Timelapse (17.12.): tickt stündlich, baut für Kameras mit
    # aktivem Flag die letzte abgeschlossene Woche (idempotent).
    weekly_tl.start()
    # Reachability-Prober (20.11.): TCP-Ping je Kamera alle 60s →
    # Online-Badge im Kamera-Menü.
    reachability = ReachabilityProber(manager, interval_s=60.0)
    reachability.start()

    # Autostart (15.11., verlagert 17.11.): NACH dem yield — also erst,
    # wenn der Server (und damit /api/health) erreichbar ist. Vorher
    # blockierten langsame/hängende Kamera-Starts den Lifespan: bei 4
    # Kameras mit Retry-Pausen antwortete Health erst nach vielen Sekunden,
    # und start.sh schoss den Start als "failed" ab (Deploy-Rollback-Chain
    # vom 17.11. 03:47). Die Kamera-Starts sind Hintergrund-Arbeit — sie
    # müssen den Server-Start nicht aufhalten; der Watchdog fängt Fehler.
    async def _autostart():
        cams = [c for c in manager.list_cameras() if c.enabled]
        # Stufe 2 (11.12.): erst ALLE Pfade bereit werden lassen (parallel,
        # max 8s) — sonst prallt der erste ffmpeg je Kamera mit 404 ab und
        # der Watchdog zählt sinnlose Neustarts hoch (log- und CPU-Rauschen).
        try:
            await asyncio.gather(
                *(stream_proxy.wait_ready(c.id, timeout=8.0, cam=c)
                  for c in cams),
                return_exceptions=True)
        except Exception:
            pass
        for cam in cams:
            try:
                await manager.start_mjpeg(cam.id)
            except Exception as exc:
                logger.warning("Autostart %s fehlgeschlagen: %s", cam.id, exc)
    asyncio.create_task(_autostart())
    # 24.12. (Mikes GO): GIF-Prebuild im Hintergrund — baut die GIFs der
    # neuesten Events vor, damit die Timeline sie instant hat.
    _gif_prebuild_task = asyncio.create_task(_gif_prebuild_loop())

    yield
    _gif_prebuild_task.cancel()
    await manager.stop_all()
    await audio_mgr.stop_all()
    await motion.stop_all()
    await recorder.stop_all()
    await storage_mgr.stop()
    reachability.stop()
    weekly_tl.stop()


from camera.reachability import ReachabilityProber

app = FastAPI(title="SchorschisDVR (Baustein 2: RTSP-Streaming + Motion)", lifespan=lifespan)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.middleware("http")
async def _no_cache_static(request, call_next):
    """Statische Assets ohne Cache-Header ausliefern.

    Verhindert, dass ein Browser nach einem UI-Update das alte CSS/JS
    aus dem Cache holt und die Änderung "nicht ankommt" (die Panels
    bleiben dann sichtbar statt versteckt). Cache-Buster-Parameter im
    HTML ("/static/style.css?v=...") ergänzt das.
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        hdrs = getattr(response, "headers", None)
        if hdrs is not None:
            try:
                hdrs["Cache-Control"] = "no-cache, no-store, must-revalidate"
                hdrs["Pragma"] = "no-cache"
                hdrs.pop("ETag", None)
                hdrs.pop("Last-Modified", None)
            except (TypeError, AttributeError):
                pass
    return response


@app.get("/", response_class=HTMLResponse)
async def index():
    """SPA-Index ausliefern (kein Server-Side-Rendering nötig)."""
    # no-store: sonst liefert der Browser nach einem UI-Update die alte
    # SPA-Datei aus dem Cache (Symptom am 8.11.: "muss immer auf Play
    # klicken" — neuer Auto-Play-Code war serverseitig längst deployed).
    # FileResponse selbst setzt ETag/Last-Modified; dazu no-store, damit
    # bedingte Requests (If-None-Match/304) gar nicht erst greifen.
    #
    # Version (21.11., Mikes Wunsch): Git-Short-Hash der laufenden App.
    # Quelle (6.12.): Build-Arg APP_VERSION → Image-ENV (überlebt Recreate).
    # Die /tmp-Datei kommt nur noch aus Alt-Deploys (deploy.sh) — wenn
    # beide fehlen, lieber ehrlich "dev" als ein irreführendes Datum.
    version = _app_version()
    # Build-Datum daneben (6.12., Mikes Wunsch): Badge zeigt
    # "TT.MM.JJJJ (Version)". Quelle = mtime der index.html im Image —
    # also genau das Build-Datum dieser Version, KEIN Laufzeit-Datum.
    # (Vorher war mtime der IRREFÜHRENDE Fallback für die Version
    # selbst — jetzt hat das Datum seinen echten Platz.)
    version_date = _build_date()
    html = (BASE_DIR / "templates" / "index.html").read_text(encoding="utf-8")
    html = html.replace("{{ version }}", version)
    html = html.replace("{{ version_date }}", version_date)
    return Response(
        content=html,
        media_type="text/html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate",
                 "Pragma": "no-cache"},
    )


@app.get("/api/health")
async def health():
    return {"status": "ok", "cameras": len(manager.cameras), "time": time.time()}


@app.get("/api/system/stats")
async def system_stats():
    """Server-Auslastung für das UI-Panel (23.12., Mikes Wunsch).

    Liest /proc direkt (kein psutil nötig — Linux-only, aber die App
    läuft auf Linux-Boxen). Werte: CPU-Load (1/5/15min), RAM (belegt/
    gesamt), Swap, Disk (root + DVR-Daten), Prozess-Mem (App selbst).
    """
    out: dict = {"time": time.time()}
    try:
        # CPU-Load (os.getloadavg ist plattformneutral)
        l1, l5, l15 = os.getloadavg()
        cores = os.cpu_count() or 1
        out["cpu"] = {
            "load1": round(l1, 2), "load5": round(l5, 2), "load15": round(l15, 2),
            "cores": cores,
            "pct": round(min(100.0, l1 / cores * 100.0), 1),
        }
        # RAM + Swap aus /proc/meminfo
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    mem[parts[0].strip()] = int(parts[1].strip().split()[0])  # kB
        mem_total = mem.get("MemTotal", 0)
        mem_avail = mem.get("MemAvailable", mem.get("MemFree", 0))
        swap_total = mem.get("SwapTotal", 0)
        swap_free = mem.get("SwapFree", 0)
        out["mem"] = {
            "total_mb": round(mem_total / 1024),
            "used_mb": round((mem_total - mem_avail) / 1024),
            "used_pct": round((mem_total - mem_avail) / mem_total * 100, 1) if mem_total else 0,
            "swap_total_mb": round(swap_total / 1024),
            "swap_used_mb": round((swap_total - swap_free) / 1024),
        }
        # Disk (root + Daten-Verzeichnis)
        st = os.statvfs("/")
        disk_total = st.f_blocks * st.f_frsize
        disk_free = st.f_bavail * st.f_frsize
        out["disk"] = {
            "total_gb": round(disk_total / 1e9, 1),
            "free_gb": round(disk_free / 1e9, 1),
            "used_pct": round((1 - disk_free / disk_total) * 100, 1) if disk_total else 0,
        }
        # Eigener Prozess-Mem (RSS aus /proc/self/status)
        rss_kb = 0
        try:
            with open("/proc/self/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        rss_kb = int(line.split()[1])
                        break
        except OSError:
            pass
        out["app_mb"] = round(rss_kb / 1024, 1)
    except Exception as e:  # noqa: BLE001 — Stats sind nice-to-have
        out["error"] = str(e)
    return out

def ki_config_dict(cfg: dict) -> dict:
    """KI-Config für die UI/API (6.12.): nur gesetzte Felder.

    ki_fps fehlte vorher im Status — die UI konnte also nicht zeigen,
    was eingestellt war. Jetzt vollständig.
    """
    return {
        "conf": cfg.get("conf"),
        "classes": cfg.get("classes"),
        "cooldown_s": cfg.get("cooldown_s"),
        "auto_record": cfg.get("auto_record", False),
        "post_buffer_s": cfg.get("post_buffer_s"),
        "trigger_classes": cfg.get("trigger_classes"),
        "ki_fps": cfg.get("ki_fps"),
    }


def _app_version() -> str:
    """Git-Short-Hash der laufenden App.

    Reihenfolge (6.12.):
      1. APP_VERSION aus dem Image (Build-Arg, siehe Dockerfile) — der
         normale Standalone-Weg.
      2. /tmp/schorschisdvr-version — Alt-Deploy-Pfad (privates deploy.sh).
      3. "dev" statt Datei-Fallback: ein Datum IST KEINE VERSION und hat
         Mike schon einmal in die Irre geführt (Badge zeigte 06.12.26).
    """
    v = os.environ.get("APP_VERSION", "").strip()
    if v:
        return v[:12]
    try:
        vfile = Path("/tmp/schorschisdvr-version")
        if vfile.exists():
            t = vfile.read_text(encoding="utf-8").strip()
            if t:
                return t[:12]
    except Exception:
        pass
    return "dev"


def _build_date() -> str:
    """Build-Datum der laufenden App als TT.MM.JJJJ (lokale Zeit).

    Quelle = mtime der index.html **im Image** — der Build hat sie dort
    hingeschrieben, das Datum gehört also genau zu dieser Version (kein
    Laufzeit-Datum, das sich bei jedem Reload mitbewegen würde).
    Zeitzone: Container-TZ (Europe/Berlin seit 6.12.).
    """
    try:
        import time as _t
        return _t.strftime("%d.%m.%Y", _t.localtime(
            (BASE_DIR / "templates" / "index.html").stat().st_mtime))
    except Exception:
        return ""


@app.get("/api/version")
async def version():
    # 26.11.: Self-Update-Helfer — die SPA pollt hier und reloadet, wenn
    # die laufende Version von der eigenen abweicht (alter Tab/Cache).
    return {"version": _app_version()}


@app.get("/api/log")
async def api_log(lines: int = 200, level: str = ""):
    """App-Log als Text (für das Log-Panel, 9.11.).

    Liefert die letzten Zeilen, optional nach Level gefiltert
    (INFO/WARNING/ERROR). Bewusst plain text, nicht JSON: das Panel zeigt
    den Rohinhalt an, damit auch Zeilen mit eigenem JSON-Format lesbar
    bleiben.
    """
    lines = max(10, min(int(lines), 2000))
    level = (level or "").strip().upper()
    try:
        if not LOG_PATH.exists():
            return Response(f"(kein Log: {LOG_PATH} existiert nicht)",
                            media_type="text/plain")
        with open(LOG_PATH, "r", errors="replace") as fh:
            inhalt = fh.read().splitlines()
        if level:
            inhalt = [l for l in inhalt if level in l]
        rueck = "\n".join(inhalt[-lines:])
        return Response(
            rueck or (f"(keine Zeilen mit Level '{level}')"),
            media_type="text/plain",
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        return Response(f"Log nicht lesbar: {exc}",
                        media_type="text/plain", status_code=500)


@app.get("/api/cameras")
async def list_cameras():
    snap = manager.health_snapshot()
    # Proxy-Status ALLER Kameras parallel + gecacht holen (11.12.,
    # Optimierung): vorher 2 synchrone MediaMTX-HTTP-Calls je Kamera im
    # Event-Loop — 20 parallele UI-Polls stauten den Loop auf >100ms.
    try:
        proxy_all = await stream_proxy.proxy_status_all(
            [c["id"] for c in snap])
    except Exception:
        proxy_all = {}
    for c in snap:
        # Kameramenü-Badges (8.12., Mikes Auftrag): wird diese Kamera gerade
        # rollierend gebuffert (Rolling-Recorder aktiv) und/oder läuft ein
        # KI-Kanal auf ihr? Beide sind O(1)-Dict-Lookups — kein extra-Poll,
        # der 5-s-Zyklus von /api/cameras trägt sie mit.
        c["rolling"] = recorder.rolling_active(c["id"])
        c["ki_running"] = yolo_mgr.is_running(c["id"])
        # 17.12. (Mikes Auftrag): läuft gerade der Dauer-Snapshot auf der
        # Kamera? Ebenfalls O(1)-Dict-Lookup — der 5-s-Poll trägt es mit.
        c["snap_active"] = recorder.snapshot_active(c["id"])
        # 17.12.: Wochen-Timelapse-Schalter-State für's Aufnahme-Menü
        # (persistiert, kein Live-Prozess — daher direkt vom Kamera-Objekt).
        c["weekly_timelapse"] = bool(getattr(manager.get_camera(c["id"]), "weekly_timelapse", False))
        c["proxy"] = proxy_all.get(c["id"], {
            "configured": False, "ready": False})
    return snap


@app.post("/api/cameras")
async def add_camera(payload: dict):
    cam_id = str(payload.get("id", "")).strip()
    name = str(payload.get("name", cam_id)).strip()
    rtsp_url = str(payload.get("rtsp_url", "")).strip()
    if not cam_id or not rtsp_url:
        raise HTTPException(400, "id und rtsp_url sind Pflicht")
    # 19.12. (Security-Review): cam_id landet in Dateisystem-Pfaden
    # (recordings/zones/motion/events, weekly-Timelapse, /tmp) — ohne
    # Zeichen-Check wäre "../evil" ein Path-Traversal AUSSERHALB des
    # Data-Roots. proxy_path()/creds_store/zones sanitizen bereits —
    # hier an der Quelle hart ablehnen (konsistent zu denselben
    # erlaubten Zeichen: A-Z a-z 0-9 _ . -).
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", cam_id):
        raise HTTPException(
            400, "id enthält ungültige Zeichen (erlaubt: A-Z a-z 0-9 _ . -)")
    if not rtsp_url.startswith(("rtsp://", "rtsps://", "rtmp://")):
        raise HTTPException(400, "URL muss mit rtsp://, rtsps:// oder rtmp:// beginnen")
    # Pro-Kamera-Credentials (16.11.): wenn User+Passwort mitkommen, in
    # creds/<id>.env speichern (Bind-Mount, recreate-sicher) und die Datei
    # an die Kamera hängen. Leer = wie bisher (keine eigene Datei).
    cred_user = str(payload.get("username") or "").strip()
    cred_pass = str(payload.get("password") or "")
    cred_file = None
    if cred_user and cred_pass:
        cred_file = creds_store.save(CREDS_DIR, cam_id, cred_user, cred_pass)
    cam = manager.add_camera(cam_id, name, rtsp_url, cred_file=cred_file)
    save_config([camera_config(c) for c in manager.list_cameras()])
    proxy_sync_camera(cam)
    return {"ok": True, "id": cam_id}


async def _delete_camera_impl(cam_id: str) -> dict:
    """Gemeinsame Lösch-Logik (Pfad- + Query-Fallback-Endpoint).

    21.12.: Aus dem Pfad-Endpoint ausgelagert, damit der Query-Fallback
    (DELETE /api/cameras?id=../evil) dieselbe Logik nutzen kann —
    Sonder-IDs mit "/" (Alt-Bestand aus dem Security-Review) lassen
    sich sonst nicht mehr entfernen.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    await manager.stop_mjpeg(cam_id)
    await motion.stop(cam_id)
    await yolo_mgr.stop(cam_id)
    await recorder.stop_snapshot(cam_id)
    manager.remove_camera(cam_id)   # entsorgt auch den Watchdog
    proxy_drop_camera(cam_id)
    # Pro-Kamera-Credentials aufräumen (16.11.): tote .env-Dateien sammeln
    # sonst im Bind-Mount. Failure ist egal — Kamera ist ohnehin weg.
    if cam.cred_file:
        creds_store.delete(CREDS_DIR, cam_id)
    _ptz_controllers.pop(cam_id, None)
    _imaging_controllers.pop(cam_id, None)
    save_config([camera_config(c) for c in manager.list_cameras()])
    return {"ok": True}


@app.delete("/api/cameras/{cam_id}")
async def remove_camera(cam_id: str):
    # 21.12. (Bug-Fund nach Security-Fix): Alte Traversal-Kameras
    # (z. B. "../evil" aus dem Security-Review-Test von 19.12.) sind
    # über die URL NICHT mehr löschbar — der "/" im "/../" bricht das
    # FastAPI-Routing (404). Da die cam_id-Validierung (add_camera)
    # solche IDs neu ablehnt, können sie aber nicht mehr NEU angelegt
    # werden; Alt-Bestand muss aber raus können. Deshalb: ein
    # Query-Parameter-Fallback — DELETE /api/cameras?id=../evil
    # (Query-Werte dürfen "/" enthalten, da nicht im Pfad-Routing).
    if ".." in cam_id or "/" in cam_id or "\\" in cam_id:
        raise HTTPException(
            400, "Ungültige Kamera-id im Pfad — für Sonder-IDs "
                 "DELETE /api/cameras?id=<id> verwenden")
    return await _delete_camera_impl(cam_id)


@app.delete("/api/cameras")
async def remove_camera_by_query(id: Optional[str] = Query(
        default=None, description="Kamera-id (auch mit '/' wie '../evil')")):
    """Query-Fallback für Sonder-IDs (21.12.): DELETE /api/cameras?id=../evil

    Query-Werte dürfen "/" enthalten (nicht im Pfad-Routing) — so lassen
    sich Alt-Bestand-Kameras mit Traversal-IDs entfernen, die der
    Pfad-Endpoint aus FastAPI-Routing-Gründen nicht matchen kann.
    """
    if not id:
        raise HTTPException(400, "id-Query-Parameter fehlt")
    return await _delete_camera_impl(id)


@app.post("/api/cameras/{cam_id}/probe")
async def probe_camera(cam_id: str):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    # 02.01. (Garten .252): Bei aktiven Proxy-Pfad den LOKALEN Pfad
    # proben statt der Kamera-URL. Ein-Session-Kameras (XM535/.252)
    # blockieren jede zweite Verbindung mit "Operation not permitted",
    # wenn der Live-View die Session hält — der lokale MediaMTX-Pfad
    # hat aber immer Platz (MediaMTX hält DIE eine Kamera-Session,
    # alle Consumer lesen davon).
    use_proxy_path = False
    if stream_proxy._proxy_path_configured(cam.id):
        probe_url = stream_proxy.consumer_rtsp_url(
            cam, rtsp_url_with_creds(cam))
        if probe_url != rtsp_url_with_creds(cam):
            use_proxy_path = True
    if use_proxy_path:
        info = await probe_stream(probe_url)
        source = "proxy"
    else:
        info = await probe_stream(rtsp_url_with_creds(cam))
        source = "main"
    # 02.01. (HomeLab .59): Der lokale Proxy-Pfad hat oft KEINEN Audio-
    # Track (Relay kopiert nur Video oder MediaMTX lehnt das AAC-SDP ab),
    # die Kamera liefert aber AAC. Vor dem Fix sah die App "kein Audio"
    # und deaktivier den Ton-Button. Wenn der Proxy-Pfad keinen Audio
    # hat, wird ZUSÄTZLICH die Direkt-Kamera-URL auf Audio geprüft —
    # nur für has_audio, Codec/Auflösung bleiben vom Proxy (den sieht
    # der User im Live-View).
    if not info.has_audio:
        direct_info = await probe_stream(rtsp_url_with_creds(cam))
        if direct_info.has_audio:
            info.has_audio = True
    # 5.12. (Garten .252): Kameras wie die Hikvision-Klasse erlauben auf dem
    # HAUPTstream (stream=0) nur eine RTSP-Session — hält die Vorschau
    # (MJPEG) ihn, wird der Probe mit „Operation not permitted"
    # abgewiesen und liefert null Infos (bewiesen 5.12.: stream=0 scheitert,
    # stream=1 liefert 640x720 HEVC). Fallback auf den Substream: der ist
    # frei, und Codec/Auflösung reichen für die Anzeige. "source" kennzeichnet,
    # woraus die Infos kommen (substream ≠ Hauptstream-Auflösung).
    if not info.codec or not info.width:
        for alt in probe_fallback_urls(cam):
            info_sub = await probe_stream(rtsp_url_with_creds(cam, url=alt))
            if info_sub.codec and info_sub.width:
                info = info_sub
                source = "sub"
                break
    cam.info = info
    return {
        "id": cam_id,
        "codec": info.codec,
        "width": info.width,
        "height": info.height,
        "fps": info.fps,
        "bitrate_kbps": info.bitrate_kbps,
        "has_audio": info.has_audio,
        "source": source,
    }


# ------------------------------------------------------------------ Power
# Kamera ein-/ausschalten (15.11., Mikes Wunsch, v2 nach Rollback).
# "Ein"  = enabled-Flag + MJPEG starten (Viewer-Kanal).
# "Aus"  = Flag löschen + MJPEG/Motion/KI/Rolling stoppen — keine
#          Waisen-ffmpeg. Zustand wird persistiert und wirkt als Autostart-
#          Entscheidung beim nächsten App-Start.

def _persist_cameras() -> None:
    """Kamera-Liste in die Config schreiben.

    Bewusst SYNC (Lektion aus v1): als async def + Aufruf ohne await lief
    die Coroutine nie und die Config wurde still nicht geschrieben.
    save_config ist eine Datei-Operation, kein I/O-Await nötig.
    """
    save_config([camera_config(c) for c in manager.list_cameras()])


@app.post("/api/cameras/{cam_id}/power")
async def camera_power(cam_id: str, payload: dict):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    enabled = bool(payload.get("enabled"))
    cam.enabled = enabled
    if enabled:
        await _await_proxy_ready(manager.get_camera(cam_id))
        ok = await manager.start_mjpeg(cam_id)
        if not ok:
            logger.warning("Power ON %s: MJPEG-Start fehlgeschlagen", cam.name)
    else:
        await manager.stop_mjpeg(cam_id)
        await motion.stop(cam_id)
        await yolo_mgr.stop(cam_id)
        await recorder.stop_rolling(cam_id)
        await recorder.stop_snapshot(cam_id)
    _persist_cameras()
    return {"ok": True, "enabled": enabled, "state": cam.state.value}


# ------------------------------------------------------------------ View-Settings
# Auflösung + FPS des Live-View (16.11., Mikes Wunsch): Der View-Kanal
# muss nicht mit voller Kamera-Auflösung und vollen fps laufen — beides
# pro Kamera einstellbar, persistiert, wirksam beim nächsten MJPEG-Start.

@app.get("/api/cameras/{cam_id}/view-settings")
async def view_settings_get(cam_id: str):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    return {"id": cam_id, "view_width": cam.view_width,
            "view_fps": cam.view_fps,
            "default_width": MAX_WIDTH}


@app.post("/api/cameras/{cam_id}/view-settings")
async def view_settings_set(cam_id: str, payload: dict):
    """View-Auflösung/-FPS setzen und persistent speichern.

    Body: {"view_width": 1280|960|640|...|null, "view_fps": 15|10|5|...|null}
    null/leer = Global-Default (STREAM_MAX_WIDTH) bzw. volle Quell-FPS.
    Änderungen greifen beim NÄCHSTEN MJPEG-Start — läuft der Stream schon,
    wird er neu gestartet (kurze Bildpause), sonst nur gespeichert.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")

    def _norm_width(w):
        if w in (None, "", 0):
            return None
        try:
            w = int(w)
        except (TypeError, ValueError):
            raise HTTPException(400, f"ungültige Breite: {w}")
        if not 160 <= w <= 3840:
            raise HTTPException(400, "Breite muss 160–3840 sein")
        return w

    def _norm_fps(f):
        if f in (None, "", 0):
            return None
        try:
            f = float(f)
        except (TypeError, ValueError):
            raise HTTPException(400, f"ungültige FPS: {f}")
        if not 0.5 <= f <= 60:
            raise HTTPException(400, "FPS muss 0.5–60 sein")
        return f

    cam.view_width = _norm_width(payload.get("view_width"))
    cam.view_fps = _norm_fps(payload.get("view_fps"))
    _persist_cameras()

    # Läuft der View-Kanal, neu starten damit die Filter greifen (nur der
    # MJPEG-Kanal; KI hat ki_fps).
    restarted = False
    if cam.mjpeg_process and cam.mjpeg_process.returncode is None:
        await manager.start_mjpeg(cam_id)   # start_mjpeg stoppt sauber zuerst
        restarted = True
    return {"ok": True, "view_width": cam.view_width,
            "view_fps": cam.view_fps, "restarted": restarted,
            "state": cam.state.value}
# Verfügbare Videostreams (15.11., v2): Auswahlbox im Kamera-Dialog.

# Substream-Kandidaten: hängen an derselben IP wie der Hauptstream.
SUBSTREAM_CANDIDATES = [
    "/Streaming/Channels/102",               # Hikvision Substream
    "/Streaming/Channels/101",               # Hikvision Mainstream (Fallback)
    "/cam/realmonitor?channel=1&subtype=1",   # Dahua Substream
    "/cam/realmonitor?channel=1&subtype=0",   # Dahua Mainstream (Fallback)
    "/live/ch00_1",                           # macro-video / NoName Substream
    "/live/ch0",                              # macro-video (Fallback)
    "/stream2",                               # generisch Substream
    "/sub",                                   # generisch Substream
]


async def _probe_stream_variant(cam, path: str) -> Optional[dict]:
    """Eine Stream-Variante per ffprobe prüfen (Kamera-Creds inklusive)."""
    url = cam.rtsp_url or ""
    m = re.match(r"rtsp://(?:([^/@]+)@)?([^/:]+)(?::(\d+))?(/.*)?$", url)
    if not m:
        return None
    creds, host, port, _ = m.groups()
    variant_url = (f"rtsp://{creds + '@' if creds else ''}{host}"
                   f"{':' + port if port else ''}{path}")
    args = ["ffprobe", "-v", "error"] + rtsp_args(cam) + [
        "-analyzeduration", "1000000", "-probesize", "1000000",
        "-show_entries", "stream=codec_type,width,height",
        "-of", "csv=p=0", "-timeout", "8000000",
        variant_url]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 12.0)
        if proc.returncode != 0:
            return None
        for line in out.decode(errors="replace").splitlines():
            if line.startswith("video"):
                return {"url": variant_url, "path": path, "info": line[:80]}
    except Exception:
        return None
    return None


@app.get("/api/cameras/{cam_id}/streams")
async def list_streams(cam_id: str):
    """Gemerkte Streams der Kamera (aus der Config) — schnell."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    return {"id": cam_id, "streams": cam.streams or []}


@app.post("/api/cameras/{cam_id}/streams/discover")
async def discover_streams(cam_id: str):
    """Verfügbare Streams suchen (echte ffprobe-Läufe, dauert Sekunden).

    Prüft den konfigurierten Hauptstream + Substream-Kandidaten parallel.
    Gefundene werden an der Kamera gemerkt (persistiert).
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    gefunden: List[dict] = []
    try:
        info = await probe_stream(rtsp_url_with_creds(cam))
        if info.width:
            gefunden.append({
                "label": "Hauptstream",
                "url": cam.rtsp_url,
                "path": None,
                "info": f"{info.width}x{info.height} {info.codec}",
            })
    except Exception:
        pass

    sem = asyncio.Semaphore(4)

    async def _eins(pfad: str):
        async with sem:
            return pfad, await _probe_stream_variant(cam, pfad)

    aufgaben = [asyncio.create_task(_eins(p)) for p in SUBSTREAM_CANDIDATES]
    try:
        for coro in asyncio.as_completed(aufgaben):
            pfad, res = await coro
            if res:
                gefunden.append({
                    "label": f"Substream ({pfad})",
                    "url": res["url"],
                    "path": pfad,
                    "info": res["info"],
                })
    finally:
        for t in aufgaben:
            if not t.done():
                t.cancel()
    # Deduplizieren nach URL (Hauptstream kann mit Kandidat kollidieren)
    seen = set()
    gefunden = [s for s in gefunden
                if not (s["url"] in seen or seen.add(s["url"]))]
    cam.streams = gefunden
    _persist_cameras()
    return {"ok": True, "found": len(gefunden), "streams": gefunden}


@app.post("/api/cameras/{cam_id}/streams/select")
async def select_stream(cam_id: str, payload: dict):
    """Einen gefundenen Stream als aktiven rtsp_url setzen.

    Nur URLs aus der gemerkten streams-Liste werden akzeptiert — kein
    freies Einschleusen beliebiger URLs.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    url = str(payload.get("url", "")).strip()
    erlaubt = {s.get("url") for s in (cam.streams or [])}
    erlaubt.add(cam.rtsp_url)
    if url not in erlaubt:
        raise HTTPException(400, "URL ist keine bekannte Stream-Variante dieser Kamera")
    if url == cam.rtsp_url:
        return {"ok": True, "changed": False, "rtsp_url": cam.rtsp_url}
    war_an = cam.enabled
    await manager.stop_mjpeg(cam_id)
    cam.rtsp_url = url
    proxy_sync_camera(cam)
    if war_an:
        await manager.start_mjpeg(cam_id)
    _persist_cameras()
    return {"ok": True, "changed": True, "rtsp_url": cam.rtsp_url,
            "state": cam.state.value}


@app.post("/api/cameras/{cam_id}/mjpeg/start")
async def start_mjpeg(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    ok = await manager.start_mjpeg(cam_id)
    return {"ok": ok, "state": manager.get_camera(cam_id).state.value}


@app.post("/api/cameras/{cam_id}/mjpeg/stop")
async def stop_mjpeg(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    await manager.stop_mjpeg(cam_id)
    return {"ok": True, "state": manager.get_camera(cam_id).state.value}


@app.get("/api/cameras/{cam_id}/mjpeg")
async def mjpeg_stream(cam_id: str):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    if not (cam.mjpeg_process and cam.mjpeg_process.returncode is None):
        await _await_proxy_ready(manager.get_camera(cam_id))
        started = await manager.start_mjpeg(cam_id)
        if not started:
            raise HTTPException(503, f"Stream konnte nicht gestartet werden: {cam.error or cam.state.value}")

    boundary = "frameboundary"

    async def frame_generator():
        # Client verbunden — Zähler hoch (Idle-Freigabe startet erst, wenn
        # der letzte Client weg ist).
        manager.client_connect(cam_id)
        # Empfänger-Queue registrieren: der Fan-out-Reader (rtsp.py) liest
        # die stdout-Pipe EINMAL und verteilt Frames an alle Warteschlangen.
        # Vorher las JEDER Client selbst aus proc.stdout — mit zwei Lesern
        # auf derselben Pipe war der Zweite sofort tot:
        # "read() called while another coroutine is already waiting for
        # incoming data", NULL Frames (Log 8.11. 00:00: Test-curl 8,2MB,
        # Browser danach 0 Bytes).
        q = manager.mjpeg_queue(cam_id)
        # Kurz auf den ersten Frame warten. Kommt keiner (Kamera tot,
        # Watchdog restartet gerade), irrt der Client nicht endlos.
        warte_seit = time.time()
        try:
            while True:
                # Watchdog-Neustart-Lücke überbrücken: Reader endet mit
                # None in der Queue, wenn der Stream gerade weg ist.
                try:
                    frame = await asyncio.wait_for(q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    frame = "timeout"
                if frame is None:
                    # Reader beendet (Prozess tot). Watchdog am Werk?
                    if not manager.mjpeg_wanted(cam_id):
                        logger.info("MJPEG-Client %s: Stream beendet", cam_id)
                        break
                    if time.time() - warte_seit > 30:
                        logger.warning("MJPEG-Client %s: kein Stream seit "
                                       "30s — Verbindung beendet (Browser "
                                       "baut automatisch neu auf)", cam_id)
                        break
                    continue
                if frame == "timeout":
                    # Kein Frame innerhalb 1s: Idle-Timer für die Kamera
                    # frisch halten (WATCHDOG darf den Stream nicht für tot
                    # halten, solange ein Client verbunden ist).
                    manager.note_client_seen(cam_id)
                    continue
                warte_seit = time.time()   # echter Frame → Uhr zurücksetzen
                # Frame ausgeliefert → Stall-Timer zurücksetzen. Ohne das
                # würde der Watchdog einen gesunden Stream für hängend
                # halten und sinnlos neu starten.
                manager.note_frame(cam_id)
                # UND den Idle-Timer frisch halten — DAS war der Bug (9.11.):
                # note_client_seen lief nur im Timeout-Zweig unten. Läuft der
                # Stream (≈19 Frames/s), kommt der Timeout fast nie, stand der
                # Idle-Timer seit dem Verbinden still → nach genau
                # idle_no_client_s (60s) hat der Watchdog den Stream als
                # "niemand schaut zu" freigegeben, WÄHREND der Nutzer zusah.
                # Symptom: Stream stoppt nach ~62s. Ein aktiver Client ist der
                # lebendigste Beweis für Anwesenheit — also hier, nicht nur im
                # Timeout-Zweig.
                manager.note_client_seen(cam_id)
                yield (
                    b"--" + boundary.encode() + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n"
                    + frame + b"\r\n"
                )
        except asyncio.CancelledError:
            logger.info("MJPEG-Client getrennt: %s", cam.name)
        except Exception as exc:
            logger.warning("MJPEG-Fehler %s: %s", cam.name, exc)
        finally:
            # Queue abmelden (sonst erhält ein toter Client weiter Frames).
            manager.mjpeg_unqueue(cam_id, q)
            # Garantiert immer — auch wenn die Verbindung ohne CancelledError
            # gekappt wird. Ohne das bliebe active_clients für immer > 0 und
            # der Stall-Guard würde den Stream als "Client schaut zu"
            # behandeln, auch wenn längst niemand mehr da ist.
            manager.client_disconnect(cam_id)

    return StreamingResponse(
        frame_generator(),
        media_type=f"multipart/x-mixed-replace; boundary={boundary}",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Connection": "close",
        },
    )


# ------------------------------------------------------------------
# MediaMTX-Zentral-Proxy: Status + Steuerung (Stufe 2)
# ------------------------------------------------------------------

@app.get("/api/cameras/{cam_id}/proxy/status")
async def proxy_cam_status(cam_id: str):
    """Proxy-Zustand einer Kamera (Pfad + aktive Kamera-Session).

    configured = Pfad in MediaMTX gesetzt; ready = MediaMTX hält gerade
    die Kamera-Verbindung. Fehlt MediaMTX oder ist DVR_PROXY=off, ist
    configured=false und die Consumer laufen direkt.
    """
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    st = await stream_proxy.proxy_status(cam_id)
    cam = manager.get_camera(cam_id)
    # Per-Kamera-Schalter (UI/Config) hat Vorrang vor dem globalen
    # DVR_PROXY-Default.
    per_cam = getattr(cam, "proxy_enabled", None)
    st["proxy_enabled"] = (stream_proxy.proxy_enabled()
                           if per_cam is None else bool(per_cam))
    st["mmtx_available"] = stream_proxy.proxy_available()
    st["local_url"] = stream_proxy.proxy_rtsp_url(cam_id) \
        if st.get("configured") else None
    return st


@app.post("/api/cameras/{cam_id}/proxy/refresh")
async def proxy_cam_refresh(cam_id: str):
    """Proxy-Pfad neu setzen (z. B. nach URL-Wechsel/Diagnose)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    result = await asyncio.to_thread(stream_proxy.ensure_proxy_path, cam)
    stream_proxy.invalidate_status_cache()
    return result


@app.post("/api/cameras/{cam_id}/proxy/enable")
async def proxy_cam_enable(cam_id: str, payload: Optional[dict] = None):
    """Proxy-Modus für EINE Kamera umschalten (Stufe 2 Einstellbarkeit).

    Body: {"enabled": true|false}. false = Kamera läuft klassisch direkt
    (kein MediaMTX-Pfad); true = Pfad wird angelegt.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    want = bool(payload.get("enabled", True))
    if not hasattr(cam, "proxy_enabled") or cam.proxy_enabled is None:
        cam.proxy_enabled = True
    cam.proxy_enabled = want
    if want:
        stream_proxy.ensure_proxy_path(cam)
    else:
        stream_proxy.remove_proxy_path(cam_id)
    save_config([camera_config(c) for c in manager.list_cameras()])
    stream_proxy.invalidate_status_cache()
    return {"ok": True, "proxy_enabled": want}


# ------------------------------------------- Echtzeit-Audio per WebSocket (12.11.)
# Warum dieser Pfad existiert:
#   * MJPEG (<img>) kann KEIN Audio.
#   * (HLS kann Audio, ist aber segment-gebunden — entfiel am 12.12.)
#     — strukturell mehrere Sekunden Versatz, also kein Echtzeit-Gefühl.
# Ein separater roher-PCM-Stream über WebSocket kommt bei ~0,2-0,5s raus
# (gemessen im Spike: erstes Byte nach 0,24s).
#
# Format: s16le, 48kHz, mono — Roh-PCM, das die Web Audio API im Browser
# ohne Decoder abspielt. Die Konstanten MÜSSEN zum Client passen.

@app.websocket("/api/cameras/{cam_id}/audio")
async def audio_socket(websocket: WebSocket, cam_id: str):
    """Echtzeit-Audio-Stream: Binär-Frames mit Roh-PCM (s16le 48k mono).

    Der erste Frame ist KEIN Audio, sondern ein JSON-Header mit dem Format —
    der Client konfiguriert daran den AudioContext. Ohne den würde der
    Browser die Samplerate falsch raten und das Audio zu schnell/langsam
    abspielen.
    """
    await websocket.accept()
    cam = manager.get_camera(cam_id)
    if not cam:
        await websocket.close(code=4404, reason="Kamera nicht gefunden")
        return

    await websocket.send_json({
        "type": "format",
        "cam_id": cam_id,
        "sample_rate": SAMPLE_RATE,
        "channels": CHANNELS,
        "encoding": "s16le",
    })

    queue = await audio_mgr.subscribe(cam_id, cam)
    if queue is None:
        await websocket.close(code=4500, reason="Audio-Start fehlgeschlagen")
        return

    async def _pump() -> None:
        """PCM aus der Queue in den WebSocket; bei EOF (None) fertig."""
        try:
            while True:
                block = await queue.get()
                if block is None:
                    break  # ffmpeg beendet — Client schließen
                await websocket.send_bytes(block)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning("Audio-WS-Pump %s: %s", cam_id, exc)

    async def _watch_disconnect() -> None:
        """Bis zum Client-Disconnect warten (Close-Frame oder Abreißen).

        Starlette meldet den Disconnect je Version als WebSocketDisconnect-
        Raise oder als Message-Dict — beide Fälle abfangen.
        """
        try:
            while True:
                msg = await websocket.receive()
                if isinstance(msg, dict) and msg.get("type") == "websocket.disconnect":
                    return
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning("Audio-WS-Watch %s: %s", cam_id, exc)
            return

    # Live-Fund 13.12.: Der frühere Handler wartete NUR auf queue.get().
    # Brach der Client ohne WS-Close weg (geschlossenes Tab, Mobilfunk,
    # Test-Script), lief der Loop ewig gegen eine tote Queue — der
    # Audio-ffmpeg blieb am Leben und hielt die RTSP-Session der Kamera
    # (26 Min auf der .61, Ein-Session-Kamera; MediaMTX bekam die Session
    # nie wieder: endlose "request timed out"). Jetzt: Pump und Disconnect-
    # Watch im Rennen — wer zuerst fertig ist, beendet beide.
    send_task = asyncio.create_task(_pump())
    watch_task = asyncio.create_task(_watch_disconnect())
    try:
        await asyncio.wait(
            {send_task, watch_task},
            return_when=asyncio.FIRST_COMPLETED)
        if send_task.done() and not watch_task.done():
            # ffmpeg lief aus (EOF) — sauberes Close an den Client.
            try:
                await websocket.close()
            except Exception:
                pass
    finally:
        for t in (send_task, watch_task):
            if not t.done():
                t.cancel()
        await asyncio.gather(send_task, watch_task, return_exceptions=True)
        # Immer den Stream melden (killt den ffmpeg beim letzten Client):
        # sonst bleibt der Prozess (und die Kamera-Verbindung) belegt.
        logger.info("Audio-WS-Client getrennt: %s", cam_id)
        await audio_mgr.unsubscribe(cam_id, queue)


@app.get("/api/cameras/{cam_id}/audio/stats")
async def audio_stats(cam_id: str):
    """Audio-Pfad-Diagnose: läuft? Clients? Bytes? Format?"""
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    return audio_mgr.stats(cam_id)


@app.websocket("/ws/mjpeg/{cam_id}")
async def mjpeg_websocket(websocket: WebSocket, cam_id: str):
    """MJPEG-Stream über WebSocket (21.12., Mikes GO: HTTP/2-Alternative).

    WARUM: Chromium deckt nur ~6 gleichzeitige HTTP/1.1-Verbindungen pro
    Host. Mehrere Langzeit-MJPEG-Streams (Mehrkamera-Raster) + Polling
    sprengen das — die letzten MJPEG-Verbindungen quemmen fest. WebSockets
    zählen NICHT gegen dieses Limit, therefore skalieren sie auf beliebig
    viele Kacheln ohne TLS/HTTP/2-Overhead.

    Protokoll: Der erste Frame ist ein JSON-Header (wie beim Audio-WS):
      {"type": "mjpeg-header", "cam_id": ..., "width": ..., "height": ...}
    Danach BINÄRE JPEG-Frames (ein Frame pro send_bytes). Der Client
    zeichnet sie auf einen Canvas. Bei Stream-Ende (None aus Queue) wird
    der WS geschlossen (code 1000).

    Analog zum bestehenden MJPEG-REST-Endpoint (/api/cameras/{id}/mjpeg),
    aber als WebSocket — gleiche Fan-out-Queue-Logik (mjpeg_queue /
    mjpeg_unqueue), gleicher Idle-/Stall-Guard (note_client_seen /
    note_frame), gleicher client_connect/disconnect-Zyklus.
    """
    await websocket.accept()
    cam = manager.get_camera(cam_id)
    if not cam:
        await websocket.close(code=4404, reason="Kamera nicht gefunden")
        return

    # Stream sicherstellen (wie der REST-Endpoint): starten, falls tot.
    if not (cam.mjpeg_process and cam.mjpeg_process.returncode is None):
        await _await_proxy_ready(manager.get_camera(cam_id))
        started = await manager.start_mjpeg(cam_id)
        if not started:
            await websocket.close(code=4503,
                                  reason=f"Stream fehlgeschlagen: {cam.error or cam.state.value}")
            return

    # Header mit Auflösung (wie Audio-WS-Format-Header).
    await websocket.send_json({
        "type": "mjpeg-header",
        "cam_id": cam_id,
        "width": cam.view_width or manager.max_width,
        "height": None,   # wird vom Client aus dem ersten Frame bestimmt
    })

    manager.client_connect(cam_id)
    q = manager.mjpeg_queue(cam_id)
    warte_seit = time.time()
    try:
        while True:
            try:
                frame = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                frame = "timeout"
            if frame is None:
                # Reader beendet (Prozess tot). Watchdog am Werk?
                if not manager.mjpeg_wanted(cam_id):
                    logger.info("MJPEG-WS %s: Stream beendet", cam_id)
                    break
                if time.time() - warte_seit > 30:
                    logger.warning("MJPEG-WS %s: kein Stream seit 30s — "
                                   "Verbindung geschlossen", cam_id)
                    break
                continue
            if frame == "timeout":
                # Idle-Timer frisch halten (Watchdog hält den Stream lebendig).
                manager.note_client_seen(cam_id)
                continue
            warte_seit = time.time()
            manager.note_frame(cam_id)
            manager.note_client_seen(cam_id)
            await websocket.send_bytes(frame)
    except WebSocketDisconnect:
        logger.info("MJPEG-WS-Client getrennt: %s", cam_id)
    except Exception as exc:
        logger.warning("MJPEG-WS-Fehler %s: %s", cam_id, exc)
    finally:
        manager.mjpeg_unqueue(cam_id, q)
        manager.client_disconnect(cam_id)
        try:
            await websocket.close(code=1000)
        except Exception:
            pass


# ------------------------------------------------------------------ Baustein 2
# Bewegungserkennung
# ------------------------------------------------------------------

@app.post("/api/cameras/{cam_id}/motion/start")
async def motion_start(cam_id: str, payload: Optional[dict] = None):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    if motion.is_running(cam_id):
        return {"ok": True, "status": "already-running"}
    payload = payload or {}
    try:
        cfg = MotionConfig(
            sensitivity=int(payload.get("sensitivity", 50)),
            min_area=int(payload.get("min_area", 500)),
            cooldown_s=float(payload.get("cooldown_s", 2.0)),
            snapshot=bool(payload.get("snapshot", True)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"Ungültige Parameter: {exc}")
    if not 1 <= cfg.sensitivity <= 100:
        raise HTTPException(400, "sensitivity muss 1-100 sein")
    await _await_proxy_ready(cam)
    ok = await motion.start(cam_id, consumer_url(cam, background=True), cfg,
                            rtsp_args=consumer_args(cam))
    return {"ok": ok, "status": "running" if ok else "failed"}


@app.post("/api/cameras/{cam_id}/motion/stop")
async def motion_stop(cam_id: str):
    await motion.stop(cam_id)
    return {"ok": True, "status": "stopped"}


@app.get("/api/cameras/{cam_id}/motion/status")
async def motion_status(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    cfg = motion.configs.get(cam_id)
    return {
        "id": cam_id,
        "running": motion.is_running(cam_id),
        "event_count": motion.event_count(cam_id),
        "last_event": (
            {
                "ts": ev.ts,
                "coverage": round(ev.coverage * 100, 2),
                "bbox": list(ev.bbox),
                "snapshot": ev.snapshot,
            }
            if (ev := motion.last_event(cam_id))
            else None
        ),
        "config": (
            {
                "sensitivity": cfg.sensitivity,
                "min_area": cfg.min_area,
                "cooldown_s": cfg.cooldown_s,
                "snapshot": cfg.snapshot,
                # Dauer-Snapshot ist seit 11.12. im Aufnahme-Menü
            # (/record/snapshot) und nicht mehr Teil der Motion-Config.
            }
            if cfg
            else None
        ),
    }


@app.get("/api/motion/events")
async def motion_events(cam_id: Optional[str] = None, limit: int = 50):
    return {"events": motion.recent_events(cam_id=cam_id, limit=limit)}


@app.get("/api/motion/events/snapshots/{image}")
async def motion_snapshot(image: str, cam_id: Optional[str] = None,
                          annotate: bool = False):
    """Motion-Snapshot ausliefern.

    21.12. (Frigate-Muster, Mikes GO): Standard ist der CLEAN Snapshot
    (unannotiert — der Store behält Originalbilder). Mit ?annotate=1 wird
    die BBox aus den Event-Metadaten on demand über das Bild gerendert
    (rotes Rectangle + Zeitstempel) — für die UI-Ansicht, ohne den Store
    zu verunreinigen.
    """
    safe_name = Path(image).name
    path = None
    if cam_id:
        path = motion.motion_dir / cam_id / safe_name
    else:
        for sub in motion.motion_dir.glob("*/"):
            candidate = sub / safe_name
            if candidate.exists():
                path = candidate
                break
        if path is None:
            path = motion.motion_dir / safe_name
    if not path or not path.exists():
        raise HTTPException(404, "Snapshot nicht gefunden")

    if not annotate:
        return FileResponse(path, media_type="image/jpeg")

    # --- on-demand Annotation (Frigate-Muster) -------------------------
    # BBox aus dem zugehörigen Motion-Event holen (timestamp im Namen:
    # <cam>_<YYYYMMDD>_<HHMMSS>_<epoch>.jpg). Fällt das Event nicht ein,
    # bleibt das Bild unannotiert (sauberer Fallback statt Fehler).
    import cv2
    import numpy as np
    frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return FileResponse(path, media_type="image/jpeg")
    bbox = _motion_event_bbox_for_snapshot(path)
    if bbox:
        x, y, w, h = bbox
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 0, 255), 3)
    # Zeitstempel unten-links (dezent, wie Frigate)
    ts_txt = time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(path.stat().st_mtime))
    cv2.putText(frame, ts_txt, (10, frame.shape[0] - 12),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        return FileResponse(path, media_type="image/jpeg")
    from fastapi.responses import Response
    return Response(content=buf.tobytes(), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


def _motion_event_bbox_for_snapshot(path: Path) -> Optional[tuple]:
    """BBox (x,y,w,h) des Motion-Events, dessen Snapshot `path` ist.

    Der Snapshot-Name endet auf _<epoch>.jpg; das Event trägt denselben
    epoch in ts. Wir durchsuchen die letzten Events der Kamera und wählen
    das mit dem nächstgelegenen ts (Toleranz 2 s).
    """
    try:
        stem = path.stem
        epoch = float(stem.rsplit("_", 1)[-1])
    except (ValueError, IndexError):
        return None
    cam_id = path.parent.name
    best = None
    best_dt = 2.0
    for ev in motion.recent_events(cam_id=cam_id, limit=200):
        dt = abs(float(ev.get("ts", 0)) - epoch)
        if dt < best_dt:
            best_dt = dt
            best = ev
    if best and best.get("bbox"):
        b = best["bbox"]
        if isinstance(b, (list, tuple)) and len(b) == 4:
            return tuple(int(v) for v in b)
    return None


# ------------------------------------------------------------------ Baustein 3
# Alarm-Aufzeichnung (Ringpuffer + Pre/Post-Buffer)
# ------------------------------------------------------------------

@app.post("/api/cameras/{cam_id}/record/rolling/start")
async def record_rolling_start(cam_id: str, payload: Optional[dict] = None):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    recorder.configure(cam_id, RecordConfig())
    ok = await recorder.start_rolling(
        cam_id, consumer_url(cam, background=True),
        rtsp_args=consumer_args(cam),
        has_audio=bool(getattr(cam.info, "has_audio", False)))
    return {"ok": ok, "rolling": recorder.rolling_active(cam_id)}


@app.get("/api/cameras/{cam_id}/record/rolling")
async def record_rolling_status(cam_id: str):
    # 27.11.: UI-Sync — Rolling kann auch per Motion/KI-Event im
    # Hintergrund gestartet sein; die UI fragt den Status ab, damit
    # Start/Stop-Buttons nach Reload/Kamerawechsel den echten Stand
    # zeigen (statt beider Buttons auf "frei").
    return {"rolling": recorder.rolling_active(cam_id)}


# ------------------------------------------------------------------
# Dauer-Snapshot (11.12., Mikes Auftrag)
# Eigenständige Standbild-Aufnahme im Aufnahme-Menü, unabhängig von der
# Motion-Erkennung. Schreibt in denselben Store wie Motion
# (motion/<cam>/<cam>_*.jpg) — Zeitraffer-Export (collect_snapshots) und
# Historie (camera.timeline) sehen die Bilder ohne Änderung.
# ------------------------------------------------------------------

@app.post("/api/cameras/{cam_id}/record/snapshot/start")
async def record_snapshot_start(cam_id: str, payload: Optional[dict] = None):
    """Dauer-Snapshot starten/Ändern. Intervall 2–3600 s; 0/leer = aus."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    try:
        interval = float(payload.get("interval_s", 10))
    except (TypeError, ValueError):
        raise HTTPException(400, "interval_s muss eine Zahl sein")
    if interval and not (2 <= interval <= 3600):
        raise HTTPException(400, "interval_s muss 2–3600 sein (0 = aus)")
    ok = await recorder.start_snapshot(
        cam_id, consumer_url(cam, background=True), interval_s=interval,
        rtsp_args=consumer_args(cam))
    return {"ok": ok, **recorder.snapshot_status(cam_id)}


@app.post("/api/cameras/{cam_id}/record/snapshot/stop")
async def record_snapshot_stop(cam_id: str):
    await recorder.stop_snapshot(cam_id)
    return {"ok": True, **recorder.snapshot_status(cam_id)}


@app.get("/api/cameras/{cam_id}/record/snapshot")
async def record_snapshot_status(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    return {"id": cam_id, **recorder.snapshot_status(cam_id)}


@app.post("/api/cameras/{cam_id}/record/snapshot/now")
async def record_snapshot_now(cam_id: str):
    """Einmal-Standbild sofort (unabhängig von Motion, kein Dauer-Loop).

    Landet im selben Snapshot-Store — erscheint in Historie + Zeitraffer.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    return await recorder.snapshot_now(
        cam_id, consumer_url(cam, background=True),
        rtsp_args=consumer_args(cam))


# ------------------------------------------------------------------
# Wochen-Timelapse (17.12., Mikes Wunsch)
# Ein Clip pro Kamera pro Woche aus den Dauer-Snapshot-Standbildern.
# Auto: Scheduler baut die letzte abgeschlossene Woche für Kameras mit
# aktivem Flag. Manuell: „Jetzt bauen“ (vorherige Woche, default) und
# „Schalter an/aus“. Clips liegen persist in <recordings>/timelapse/<cam>/.

@app.get("/api/cameras/{cam_id}/timelapse/weeks")
async def timelapse_weeks_list(cam_id: str):
    """Vorhandene Wochen-Clips (neueste zuerst) + ob der Scheduler an ist."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    clips = weekly_tl.list_clips(cam_id)
    _, _, prev_label = prev_week_window()
    return {"cam_id": cam_id, "enabled": bool(cam.weekly_timelapse),
            "prev_week": prev_label, "clips": clips}


@app.post("/api/cameras/{cam_id}/timelapse/weeks")
async def timelapse_weeks_build(cam_id: str, payload: Optional[dict] = None):
    """Wochen-Clip bauen (default: vorherige Woche). Idempotent."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    week = (payload.get("week") or None)
    if week:
        try:
            t0, t1 = week_window_from_label(week)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        res = await weekly_tl.build(cam_id, week=week, t0=t0.timestamp(),
                                    t1=t1.timestamp())
    else:
        res = await weekly_tl.build(cam_id, week=week)
    if not res.get("ok"):
        raise HTTPException(409, f"keine Woche gebaut ({res.get('reason')}"
                                 f"{', Frames ' + str(res.get('frames')) if res.get('frames') is not None else ''})")
    return res


@app.get("/api/cameras/{cam_id}/timelapse/weeks/{label}")
async def timelapse_weeks_download(cam_id: str, label: str):
    """Download eines Wochen-Clips (label = JJJJ-Www)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    safe = re.fullmatch(r"\d{4}-W\d{1,2}", label or "")
    if not safe:
        raise HTTPException(400, "ungültiges Wochen-Label")
    path = weekly_tl.clip_path(cam_id, label)
    if not path.is_file():
        raise HTTPException(404, "Clip nicht gefunden")
    return FileResponse(path, media_type="video/mp4",
                        filename=path.name)


@app.post("/api/cameras/{cam_id}/weekly-timelapse")
async def weekly_timelapse_set(cam_id: str, payload: Optional[dict] = None):
    """Wochen-Timelapse pro Kamera an/aus (persistiert)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    cam.weekly_timelapse = bool((payload or {}).get("enabled"))
    _persist_cameras()
    return {"ok": True, "weekly_timelapse": cam.weekly_timelapse}


@app.post("/api/cameras/{cam_id}/record/rolling/stop")
async def record_rolling_stop(cam_id: str):
    await recorder.stop_rolling(cam_id)
    return {"ok": True, "rolling": recorder.rolling_active(cam_id)}


@app.post("/api/cameras/{cam_id}/record/trigger")
async def record_trigger(cam_id: str, payload: Optional[dict] = None):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    return await recorder.trigger(
        cam_id, consumer_url(cam, background=True),
        reason=str(payload.get("reason", "manual")),
        post_buffer_s=payload.get("post_buffer_s"),
        rtsp_args=consumer_args(cam),
    )


# ------------------------------------------------------------------ Events
# Event-Historie mit Bildern (19.11., Mikes Wunsch): Ein gemeinsamer
# Blick über ALLE Ereignis-Quellen — Motion-Snapshots (Platte),
# Alarm-Events (Platte) und KI-Events (Speicher) — aggregiert und
# chronologisch, mit Vorschaubild je Eintrag.


# Vorschaubild-Helfer für Alarm-Events (19.11.): event_full.mp4 →
# ein JPEG-Frame per ffmpeg, einmalig erzeugt und als thumb.jpg neben
# dem Event gecacht. Danach liest der Endpoint die Datei nur noch.
# Einfache Bool-Sperre je Event-Verzeichnis (kein asyncio.Lock — der
# Helfer läuft im Event-Loop-Thread des Requests und ein asyncio-Lock
# würde hier Deadlock-artig blockieren; ein genutzt/ung SSEN-Flag reicht,
# weil die parallele Anfrage das Bild beim NÄCHSTEN Aufruf sieht).
_alarm_thumb_lock: set = set()


def _alarm_thumb(cam_id: str, event_id: str) -> Optional[str]:
    """thumb.jpg für einen Alarm-Event — erzeugt bei Bedarf, cached."""
    if not cam_id or not event_id:
        return None
    ev_dir = recorder.events_dir / cam_id / event_id
    thumb = ev_dir / "thumb.jpg"
    if thumb.exists():
        return "thumb.jpg"
    video = ev_dir / "event_full.mp4"
    if not video.exists():
        return None
    # Doppel-Erzeugung verhindern: wenn ein paralleler Aufruf das Bild
    # gerade baut, gibt dieser Aufruf None zurück — beim nächsten Refresh
    # liegt die Datei dann da.
    marker = str(ev_dir)
    if marker in _alarm_thumb_lock:
        return None
    _alarm_thumb_lock.add(marker)
    try:
        import subprocess
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-i", str(video), "-frames:v", "1", "-q:v", "4",
             str(thumb)],
            timeout=30, capture_output=True)
        logger.info("thumb %s/%s: rc=%s existiert=%s", cam_id, event_id,
                    proc.returncode, thumb.exists())
        if proc.returncode == 0 and thumb.exists():
            return "thumb.jpg"
    except Exception as exc:
        logger.warning("thumb %s/%s fehlgeschlagen: %s", cam_id, event_id, exc)
        return None                        # still scheitern = kein Bild
    finally:
        _alarm_thumb_lock.discard(marker)
    return None


@app.get("/api/events/history")
async def events_history(cam_id: Optional[str] = None,
                         limit: int = 60,
                         day: Optional[str] = None):
    """Aggregierte Event-Historie: neueste zuerst, mit Bild/Clip-Pfaden.

    Filter: cam_id (optional), day = "YYYY-MM-DD" (optional, lokale Zeit),
    limit (max. 200). Quellen:
      1. recordings/motion/<cam>/<cam>_<Datum>_<Epoch>.jpg — Motion-Snapshots
         (ohne Marker) bzw. ..._<Datum>_<HHMMSS>_snap_<Epoch>.jpg — Dauer-/Einmal-
         Snapshots (16.12.: eigene Art „snapshot“ mit eigenem Badge, nicht
         „motion“)
      2. recordings/events/<cam>/<event_id>/ — Alarm-Clips (reason aus
         meta.json; Vorschaubild wird aus event_full.mp4 erzeugt und
         gecacht: thumb.jpg neben dem Event)
      3. KI-Events aus dem Speicher (yolo_mgr.events) — Disk-Persistenz
         fehlt noch, nur was seit dem letzten Neustart lief
    """
    limit = min(max(1, limit), 200)
    eintraege: List[dict] = []

    def _passt_cam(cid: str) -> bool:
        return not cam_id or cid == cam_id

    def _passt_day(ts: float, datum_aus_name: str) -> bool:
        """day-Filter: akzeptiert "YYYY-MM-DD" UND "TT.MM" (UI-Dropdown).
        Das UI baut seine Optionen aus dem Zeitstring ("19.11.") — der
        Backend-Vergleich normalisiert beide Formen auf dasselbe Datum.
        """
        if not day:
            return True
        if datum_aus_name:
            # Motion: "YYYY-MM-DD" (aus dem Dateinamen)
            if datum_aus_name == day:
                return True
        # Beide Seiten über struct_time vergleichen (Format-agnostisch)
        try:
            if "." in day:
                tt, mm = day.strip(".").split(".")
                return (time.strftime("%d.%m", time.localtime(ts))
                        == f"{int(tt):02d}.{int(mm):02d}")
            return time.strftime("%Y-%m-%d", time.localtime(ts)) == day
        except (ValueError, AttributeError):
            return False

    # --- Quelle 1: Motion-Snapshots (Platte) ---
    mdir = motion.motion_dir
    if mdir.is_dir():
        for cam in mdir.glob("*/"):
            if not _passt_cam(cam.name):
                continue
            for jpg in cam.glob("*.jpg"):
                # Name: <cam>_<YYYYMMDD>_<HHMMSS>[_snap]_<epoch>.jpg
                # 16.12.: Dauer-/Einmal-Snapshots tragen den Marker „snap“
                # vor dem Epoch — die Chronik zeigt sie als eigene Art
                # (Badge „Snapshot“) statt als Motion. Alt-Dateien ohne
                # Marker bleiben Motion. Der Datumsteil liegt je nach
                # Marker bei teile[-3] bzw. teile[-4].
                teile = jpg.stem.split("_")
                if len(teile) < 4:
                    continue
                is_snap = (len(teile) >= 5 and teile[-2] == "snap")
                try:
                    ts = float(teile[-1])
                except ValueError:
                    continue
                dtag_raw = teile[-4] if is_snap else teile[-3]
                if len(dtag_raw) != 8 or not dtag_raw.isdigit():
                    continue
                dtag = f"{dtag_raw[:4]}-{dtag_raw[4:6]}-{dtag_raw[6:8]}"
                if not _passt_day(ts, dtag):
                    continue
                eintraege.append({
                    "ts": ts,
                    "time": time.strftime("%d.%m. %H:%M:%S",
                                           time.localtime(ts)),
                    "cam_id": cam.name,
                    "kind": "snapshot" if is_snap else "motion",
                    "label": "📷 Snapshot" if is_snap else "Motion",
                    "image": jpg.name,
                    # 19.12. (Security-Review): cam.name als Query-Wert
                    # URL-encodieren — der Client schießt image_url in ein
                    # src-Attribut; ein " im Namen wäre sonst ein
                    # Attribut-Break (XSS). quote(safe="") deckt alle
                    # Sonderzeichen ab.
                    "image_url": (
                        f"/api/motion/events/snapshots/{quote(jpg.name, safe='')}"
                        f"?cam_id={quote(cam.name, safe='')}&annotate=1")
                })

    # --- Quelle 2: Alarm-Events (Platte) ---
    for ev in recorder.list_events(cam_id=cam_id, limit=limit):
        ts = float(ev.get("mtime") or 0)
        dtag = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""
        if not _passt_day(ts, dtag):
            continue
        eintrag = {
            "ts": ts,
            "time": time.strftime("%d.%m. %H:%M:%S",
                                   time.localtime(ts)) if ts else "?",
            "cam_id": ev.get("cam_id"),
            "kind": "alarm",
            "label": f"Alarm ({ev.get('reason') or 'motion'})",
            "event_id": ev.get("event_id"),
            "merged": bool(ev.get("merged")),
            "video_url": (
                f"/api/record/events/{quote(str(ev.get('cam_id')), safe='')}"
                f"/{quote(str(ev.get('event_id')), safe='')}"
                f"/event_full.mp4"
                if ev.get("merged") else None),
        }
        # Vorschaubild: aus event_full.mp4 erzeugen (einmalig, danach Cache).
        # 19.12. (Security-Review/Performance): _alarm_thumb kann ffmpeg
        # mit timeout=30 synchron laufen — im Event-Loopwould das jeden
        # Parallelsel-request bis zu 30 s blockieren. to_thread schiebt
        # es in den Thread-Pool.
        thumb = await asyncio.to_thread(
            _alarm_thumb, ev.get("cam_id", ""), ev.get("event_id", ""))
        if thumb:
            eintrag["image_url"] = (
                f"/api/record/events/{quote(str(ev.get('cam_id')), safe='')}"
                f"/{quote(str(ev.get('event_id')), safe='')}/{thumb}")
        eintraege.append(eintrag)

    # --- Quelle 3: KI-Events (Speicher) ---
    for cid, evs in (yolo_mgr.events or {}).items():
        if not _passt_cam(cid):
            continue
        for e in evs:
            ts = float(e.get("ts") or 0)
            dtag = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""
            if not _passt_day(ts, dtag):
                continue
            klassen = ", ".join(o["class"] for o in e.get("objects", []))
            eintraege.append({
                "ts": ts,
                "time": e.get("time") or "?",
                "cam_id": cid,
                "kind": "ki",
                "label": f"KI: {klassen}" if klassen else "KI",
                "inference_ms": e.get("inference_ms"),
            })

    eintraege.sort(key=lambda e: e.get("ts") or 0, reverse=True)
    return {"events": eintraege[:limit], "count": len(eintraege)}


@app.get("/api/cameras/{cam_id}/record/events")
async def record_events(cam_id: str, limit: int = 30):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    return {"cam_id": cam_id, "events": recorder.list_events(cam_id, limit=limit)}


@app.get("/api/record/events")
async def record_events_all(limit: int = 30):
    return {"events": recorder.list_events(limit=limit)}


# ------------------------------------------------------------------ Event-GIFs
# 24.12. (Mikes GO: "Event-GIFs wären in der timeline gut"): Animierter
# Mini-Vorschauer (3–5 s, ~160px, ~8 fps) pro Timeline-Clip. Rendered via
# ffmpeg-Palette-Pipeline (zwei-Pass für gute Farben bei kleiner Datei),
# liegt als preview.gif IM Event-Verzeichnis → wird nur einmal gebaut,
# danach cached (wie die Clip-Datei selbst). Bei fehlender Quelle oder
# ffmpeg-Fehler: 404, Frontend fällt dann auf den ▶-Button zurück.

async def _build_event_gif(src: Path, gif_path: Path) -> bool:
    """Rendert ein kleines Loop-GIF aus einem Clip (Palette-Pipeline).

    Zwei-Pass: pass 1 erzeugt die Palette (stats_mode=diff für kleine
    Änderung), pass 2 nutzt sie. Ergebnis: ~160px breit, 8 fps, erste
    5 s (oder Clip-Länge falls kürzer), optimiert für Vorschau (nicht
    Qualität). Läuft im Subprocess (blockiert nicht den Event-Loop).
    """
    palette = gif_path.with_suffix(".png")
    # Pass 1: Palette
    cmd1 = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src), "-t", "5",
        "-vf", "fps=8,scale=160:-2:flags=lanczos,palettegen=stats_mode=diff",
        str(palette),
    ]
    # Pass 2: GIF mit Palette
    cmd2 = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src), "-t", "5", "-i", str(palette),
        "-lavfi", "fps=8,scale=160:-2:flags=lanczos [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
        "-loop", "0",
        str(gif_path),
    ]
    try:
        for cmd in (cmd1, cmd2):
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err = await asyncio.wait_for(proc.communicate(), timeout=60)
            if proc.returncode != 0:
                logging.getLogger("gif").warning(
                    "GIF-Pass fehlgeschlagen (%s): %s",
                    cmd[0], err.decode()[-200:])
                return False
        return gif_path.is_file() and gif_path.stat().st_size > 0
    except asyncio.TimeoutError:
        return False
    except Exception as e:  # noqa: BLE001
        logging.getLogger("gif").warning("GIF-Bau Fehler: %s", e)
        return False
    finally:
        palette.unlink(missing_ok=True)


@app.get("/api/record/events/{cam_id}/{event_id}/gif")
async def record_event_gif(cam_id: str, event_id: str):
    """Animierte Mini-Vorschau (GIF) für einen Timeline-Clip.

    Baut das GIF beim ersten Aufruf (preview.gif im Event-Verzeichnis)
    und liefert es dann cached aus. 404, wenn keine Clip-Quelle oder
    ffmpeg fehlt — das Frontend zeigt dann nur den ▶-Button.
    """
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    safe_event = Path(event_id).name
    ev_dir = recorder.events_dir / cam_id / safe_event
    if not ev_dir.is_dir():
        raise HTTPException(404, "Event nicht gefunden")
    gif_path = ev_dir / "preview.gif"
    if gif_path.is_file() and gif_path.stat().st_size > 0:
        return FileResponse(gif_path, media_type="image/gif")
    # Noch kein GIF → aus der Clip-Quelle bauen
    src = ev_dir / "event_full.mp4"
    if not (src.is_file() and src.stat().st_size > 2048):
        src = ev_dir / "post_buffer.mp4"
    if not (src.is_file() and src.stat().st_size > 2048):
        raise HTTPException(404, "Keine Clip-Quelle für GIF")
    ok = await _build_event_gif(src, gif_path)
    if not ok or not gif_path.is_file():
        raise HTTPException(500, "GIF-Rendern fehlgeschlagen")
    return FileResponse(gif_path, media_type="image/gif")


@app.get("/api/record/events/{cam_id}/{event_id}/{file}")
async def record_event_file(cam_id: str, event_id: str, file: str):
    # 22.12. (Code-Review): cam_id wird nur über Path(x).name für event_id/
    # file gesäubert — cam_id selbst landet ungeprüft in
    # events_dir / cam_id / ... . Ein fremdes cam_id ("../../etc") würde
    # nach außerhalb des Data-Roots zeigen. Konsistent zu allen anderen
    # Endpunkten: erst prüfen, dass die Kamera existiert (get_camera),
    # dann den Pfad bauen.
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    safe_event = Path(event_id).name
    safe_file = Path(file).name
    path = recorder.events_dir / cam_id / safe_event / safe_file
    if not path.is_file():
        raise HTTPException(404, "Event-Datei nicht gefunden")
    suffix = path.suffix.lower()
    media = (
        "video/mp4" if suffix == ".mp4"
        else "video/mp2t" if suffix == ".ts"
        else "image/jpeg" if suffix in (".jpg", ".jpeg")
        else "application/octet-stream"
    )
    return FileResponse(path, media_type=media)


# ------------------------------------------------------------------ Baustein 4
# Timeline-Wiedergabe
# ------------------------------------------------------------------

timeline_index = TimelineIndex(events_dir=recorder.events_dir)

# Speicherverwaltung (Retention)
storage_mgr = StorageManager(recordings_dir=RECORDINGS_DIR)
storage_mgr.load_policy()
# Wochen-Timelapse (17.12., Mikes Wunsch): ein Clip pro Kamera pro Woche
# aus den Dauer-Snapshot-Standbildern — nur für Kameras mit aktivem Flag.
weekly_tl = WeeklyTimelapse(
    RECORDINGS_DIR,
    get_cameras=lambda: [
        {"id": c.id, "weekly_timelapse": bool(c.weekly_timelapse)}
        for c in manager.list_cameras()])

# ONVIF-Scan-Cache: cam_id -> Geräte-Infos (für spätere Adoption)
_onvif_cache: dict = {}


@app.get("/api/cameras/{cam_id}/timeline")
async def timeline(cam_id: str, refresh: bool = False,
                    day: Optional[str] = None, days: int = 1):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    return await timeline_index.build_timeline(cam_id, force=refresh,
                                                day=day, days=days)


@app.get("/api/cameras/{cam_id}/timeline/clips")
async def timeline_clips(cam_id: str, page: int = 1, per_page: int = 20,
                          day: Optional[str] = None, days: int = 1):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    if page < 1 or per_page < 1:
        raise HTTPException(400, "page und per_page müssen >= 1 sein")
    data = await timeline_index.build_timeline(cam_id, day=day, days=days)
    return paginate(data, page=page, per_page=per_page)


@app.get("/api/cameras/{cam_id}/timeline/nav")
async def timeline_nav(cam_id: str, hour: int = 0,
                        day: Optional[str] = None, days: int = 1):
    """Vorheriger/nächster Nicht-Leer-Slot (Sprung-Navigation).

    22.12. (Mikes Bug: 'Nav fehlgeschlagen'): Der Endpoint fehlte seit
    dem HLS/WebRTC-Cleanup (dfb7355, 12.12.) — tlGotoSlot rief ihn
    weiter auf → 404 → 'Nav fehlgeschlagen'. slot_nav() in timeline.py
    existierte bereits, nur der Endpoint wurde mit entfernt. Jetzt
    wiederhergestellt + day/days-Parameter (Mehrtages-Kontext).
    """
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    data = await timeline_index.build_timeline(cam_id, day=day, days=days)
    return slot_nav(data, hour)


@app.get("/api/cameras/{cam_id}/buffer/{segment}")
async def buffer_segment(cam_id: str, segment: str):
    """Raw TS-Segment aus dem Rolling-Buffer (DVR-Modus-Quelle)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    safe = Path(segment).name
    if not safe.startswith("seg_") or not safe.endswith(".ts"):
        raise HTTPException(400, "Ungültiger Segmentname")
    path = recorder.cam_buffer_dir(cam_id) / safe
    if not path.exists():
        raise HTTPException(404, "Segment nicht mehr im Ring (bereits ersetzt)")
    return FileResponse(path, media_type="video/mp2t")


# ------------------------------------------------------------------ Zeitraffer
# Zeitraffer-/Zeitraum-Export (19.11., Mikes Wunsch): Aus den
# Motion-Snapshots (oder den Rolling-Buffer-Segmenten) ein Video bauen.
#
# Zwei Baupläne teilen sich den Endpoint:
#   1. **Snapshots** (source=snapshots, Default): Bildsequenz → Video via
#      ffmpeg concat — JPGs in ein MP4, wählbare Zeitraffer-Geschwindigkeit
#      (fps der AUSGABE; Snapshots bleiben in Originalabständen).
#   2. **Buffer-Fenster** (source=buffer): die TS-Segmente aus dem Ringpuffer-
#      Fenster direkt concatenieren — ein echter Mitschnitt des
#      betrachteten Zeitraums (kein Zeitraffer, sondern Export).
#
# Beide laufen im Hintergrund (Job-State-Dict wie beim ONVIF-Scan) —
# ffmpeg dauert Sekunden und blockiert nicht den Event-Loop.

_timelapse_jobs: Dict[str, dict] = {}


@app.post("/api/cameras/{cam_id}/timelapse")
async def timelapse_start(cam_id: str, payload: Optional[dict] = None):
    """Zeitraffer bauen (Hintergrund-Job). Body:
    {"source": "snapshots"|"buffer", "fps": 10, "limit": 300,
     "day": "YYYY-MM-DD"}
    Antwort sofort, Fortschritt per GET /timelapse/status.
    """
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    source = payload.get("source", "snapshots")
    if source not in ("snapshots", "buffer"):
        raise HTTPException(400, "source muss 'snapshots' oder 'buffer' sein")
    try:
        fps = max(1, min(60, int(payload.get("fps", 10))))
    except (TypeError, ValueError):
        raise HTTPException(400, "fps muss 1-60 sein")
    day = str(payload.get("day") or "").strip() or None
    if day and not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
        raise HTTPException(400, "day muss YYYY-MM-DD sein")
    limit = min(max(1, int(payload.get("limit", 300))), 2000)
    # Event-Bereich (optional, 19.11.): statt Tag-Fenster einen konkreten
    # Ausschnitt wählen — z. B. „rund um den Alarm um 23:49". Ergibt ein
    # kurzes Video aus den Präpuffer-/Post-Segmenten des Events.
    event_id = str(payload.get("event_id") or "").strip() or None

    job_id = f"tl_{cam_id}_{int(time.time())}"
    _timelapse_jobs[job_id] = {"running": True, "ok": False, "file": None,
                               "error": None, "frames": 0, "started": time.time()}

    async def _job():
        job = _timelapse_jobs[job_id]
        tmp = Path("/tmp") / f"{job_id}.mp4"
        try:
            if source == "snapshots":
                snaps = collect_snapshots(cam_id, motion.motion_dir)
                if day:
                    snaps = [s for s in snaps
                             if time.strftime("%Y-%m-%d", time.localtime(s["ts"])) == day]
                snaps = snaps[-limit:]
                if len(snaps) < 2:
                    job["error"] = "zu wenige Snapshots (min. 2)"
                    return
                job["frames"] = len(snaps)
                # ffmpeg-Pattern-Sequenz: Snapshots nach /tmp verlinken mit
                # durchnummeriertem Namen (image2-Pattern will %04d.jpg).
                # Symlinks statt Kopie — 300 JPEGs à 40 KB sind egal, aber
                # bei 2000 LIMIT wäre Kopieren Zeitverschendung.
                seq = Path("/tmp") / job_id
                seq.mkdir(parents=True, exist_ok=True)
                for i, s in enumerate(snaps):
                    (seq / f"{i:05d}.jpg").symlink_to(s["file"])
                cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
                       "-framerate", "1", "-i", str(seq / "%05d.jpg"),
                       "-c:v", "libx264", "-preset", "veryfast",
                       "-pix_fmt", "yuv420p", "-r", str(fps),
                       "-movflags", "+faststart", str(tmp)]
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE)
                _, err = await asyncio.wait_for(proc.communicate(), timeout=300)
                if proc.returncode != 0:
                    job["error"] = err.decode(errors="replace")[-200:]
                    return
            else:  # buffer (Rolling-Buffer-Segmente)
                if event_id:
                    # Gezielter Event-Ausschnitt: die TS-Segmente des
                    # Event-Verzeichnisses (pre_seg_*.ts + post_buffer) —
                    # liegt als event_full.mp4 meist schon fertig vor,
                    # dann dient der Export als Fallback/Ersatz-Kopie.
                    ev_dir = recorder.events_dir / cam_id / Path(event_id).name
                    segs = sorted(ev_dir.glob("pre_seg_*.ts"))
                    post = ev_dir / "post_buffer.mp4"
                    if post.exists():
                        segs = segs + [post]
                    if (ev_dir / "event_full.mp4").exists():
                        segs = [ev_dir / "event_full.mp4"]
                else:
                    seg_dir = recorder.cam_buffer_dir(cam_id)
                    segs = sorted(seg_dir.glob("seg_*.ts")) if seg_dir.is_dir() else []
                if day:
                    # Timeline-Zeitraum: TS-Segmente nach mtime filtern
                    t0 = time.mktime(time.strptime(day, "%Y-%m-%d"))
                    t1 = t0 + 86400
                    segs = [s for s in segs if t0 <= s.stat().st_mtime < t1]
                segs = segs[-limit:]
                if not segs:
                    job["error"] = "keine Buffer-Segmente im Fenster"
                    return
                job["frames"] = len(segs)
                list_file = tmp.with_suffix(".txt")
                list_file.write_text(
                    "\n".join(f"file '{s}'" for s in segs) + "\n", encoding="utf-8")
                cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
                       "-f", "concat", "-safe", "0", "-i", str(list_file),
                       "-c", "copy", str(tmp)]
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE)
                _, err = await asyncio.wait_for(proc.communicate(), timeout=300)
                list_file.unlink(missing_ok=True)
                if proc.returncode != 0:
                    job["error"] = err.decode(errors="replace")[-200:]
                    return
            job["ok"] = True
            job["file"] = str(tmp)
        except Exception as exc:
            job["error"] = str(exc)[:200]
        finally:
            job["running"] = False

    asyncio.create_task(_job())
    return {"ok": True, "job_id": job_id,
            "status_url": f"/api/cameras/{cam_id}/timelapse/status?job_id={job_id}"}


@app.get("/api/cameras/{cam_id}/timelapse/status")
async def timelapse_status(cam_id: str, job_id: str):
    job = _timelapse_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job unbekannt")
    return dict(job, job_id=job_id)


@app.get("/api/cameras/{cam_id}/timelapse/download")
async def timelapse_download(cam_id: str, job_id: str):
    job = _timelapse_jobs.get(job_id)
    if not job or not job.get("ok") or not job.get("file"):
        raise HTTPException(404, "kein fertiges Video für diesen Job")
    name = f"timelapse_{cam_id}_{job_id}.mp4"
    return FileResponse(job["file"], media_type="video/mp4", filename=name)


# ------------------------------------------------------------------ Baustein 5a
# Zonen-Editor (Bewegung nur in Maskenbereichen)
# ------------------------------------------------------------------

@app.get("/api/cameras/{cam_id}/zones")
async def zones_get(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    return {"cam_id": cam_id, "zones": [z.to_dict() for z in zone_store.load(cam_id)]}


@app.post("/api/cameras/{cam_id}/zones")
async def zones_set(cam_id: str, payload: dict):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    raw = payload.get("zones", [])
    if not isinstance(raw, list):
        raise HTTPException(400, "zones muss eine Liste sein")
    if len(raw) > 8:
        raise HTTPException(400, "maximal 8 Zonen erlaubt")
    for z in raw:
        pts = z.get("points", [])
        if not isinstance(pts, list) or len(pts) < 3:
            raise HTTPException(400, "jede Zone braucht mindestens 3 Punkte")
        for p in pts:
            if not (isinstance(p, (list, tuple)) and len(p) == 2):
                raise HTTPException(400, "Punkte müssen [x, y] sein")
            x, y = float(p[0]), float(p[1])
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise HTTPException(400, "Punkte müssen im Bereich 0..1 liegen")
    zones = zone_store.replace(cam_id, raw)
    # Hot-Reload auf laufende Detektion
    motion.apply_zones(cam_id)
    return {"ok": True, "count": len(zones),
            "zones": [z.to_dict() for z in zones]}


@app.delete("/api/cameras/{cam_id}/zones/{name}")
async def zones_delete(cam_id: str, name: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    remaining = [z for z in zone_store.load(cam_id) if z.name != name]
    zone_store.save(cam_id, remaining)
    motion.apply_zones(cam_id)
    return {"ok": True, "count": len(remaining)}


@app.get("/api/cameras/{cam_id}/zones/overlay.png")
async def zones_overlay(cam_id: str, width: int = 640, height: int = 360):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    overlay = zone_store.zone_overlay(cam_id, width, height)
    ok, buf = cv2.imencode(".png", overlay)
    if not ok:
        raise HTTPException(500, "Overlay-Rendering fehlgeschlagen")
    return Response(content=buf.tobytes(), media_type="image/png")


@app.get("/api/cameras/{cam_id}/zones/mask.png")
async def zones_mask(cam_id: str, width: int = 640, height: int = 360):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    mask = zone_store.render_mask(cam_id, width, height)
    if mask is None:
        # Leere (schwarze) Maske = kein Zonenfilter aktiv
        mask = np.zeros((height, width), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", mask)
    if not ok:
        raise HTTPException(500, "Masken-Rendering fehlgeschlagen")
    return Response(content=buf.tobytes(), media_type="image/png")


# ------------------------------------------------------------------ Kontext-Regeln
# REA-Idee 4 (22.11., AgentZero-Sparring): Aufnahme/Alarmierung nach
# Tageszeit + erkannten Mustern steuern. Persistenz in
# recordings/rules/rules.json (eine Datei für alle Regeln).

@app.get("/api/rules")
async def rules_get():
    cams = [c.id for c in manager.list_cameras()]
    return {"rules": rule_engine.list(),
            "cameras": cams, "days": list(RULE_DAYS)}


@app.post("/api/rules")
async def rules_set(payload: dict):
    """Gesamte Regel-Liste atomar ersetzen: {"rules": [...]}."""
    raw = payload.get("rules", [])
    if not isinstance(raw, list):
        raise HTTPException(400, "'rules' muss eine Liste sein")
    fehler = rule_engine.replace_all(raw)
    if fehler:
        raise HTTPException(400, "Regeln ungültig: " + " | ".join(fehler))
    return {"ok": True, "count": len(rule_engine.rules),
            "rules": rule_engine.list()}


@app.delete("/api/rules/{rule_id}")
async def rules_delete(rule_id: str):
    if not rule_engine.delete(rule_id):
        raise HTTPException(404, "Regel nicht gefunden")
    return {"ok": True, "rules": rule_engine.list()}


@app.get("/api/rules/preview")
async def rules_preview(cam_id: Optional[str] = None,
                        now: Optional[float] = None):
    """Welche Regeln greifen JETZT (optional für eine Kamera)? — für die
    UI-„aktiv jetzt“-Anzeige und zum Testen ohne Event."""
    cams = ([cam_id] if cam_id and manager.get_camera(cam_id)
            else [c.id for c in manager.list_cameras()])
    jetzt = now or time.time()
    out = []
    for cid in cams:
        d = rule_engine.evaluate(cid, jetzt)
        base = motion.configs.get(cid)
        out.append({
            "cam_id": cid,
            "allowed": d.allowed,
            "sensitivity_base": base.sensitivity if base else 50,
            "sensitivity_effective": rule_engine.effective_sensitivity(cid, base.sensitivity if base else 50, jetzt),
            "labels": d.labels,
            "required_class": d.required_class,
            "active_rule_ids": d.active_rule_ids,
        })
    return {"time": time.strftime("%d.%m.%y %H:%M:%S", time.localtime(jetzt)),
            "now": jetzt, "results": out}


@app.get("/api/cameras/{cam_id}/snapshot.jpg")
async def camera_snapshot(cam_id: str):
    """Einzelnes Standbild per ffmpeg (für Zonen-Editor-Hintergrund)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    tmp = Path("/tmp") / f"snap_{cam_id}_{int(time.time())}.jpg"
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            *consumer_args(cam),
            "-i", consumer_url(cam, background=True),
            "-frames:v", "1",
            "-q:v", "3",
            str(tmp),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=15)
        if not tmp.exists() or tmp.stat().st_size < 100:
            raise HTTPException(503, "Snapshot konnte nicht erfasst werden")
        return FileResponse(tmp, media_type="image/jpeg")
    except asyncio.TimeoutError:
        raise HTTPException(503, "Snapshot-Timeout")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Snapshot-Fehler: {exc}")


# ------------------------------------------------------------------ ONVIF
# Kameras im LAN entdecken (Discovery + Port-Scan + Identifikation)
# ------------------------------------------------------------------

def _subnet_from_config() -> Optional[str]:
    """Subnetz aus den konfigurierten Kamera-URLs ableiten.

    Warum nicht die Container-IP: im Docker-Netzwerk ist das die Bridge
    (172.x.x.x) — ein Scan dort läuft ins Leere. Die konfigurierten Kameras
    stehen aber im echten Host-Subnetz, also ist das der verlässliche Weg.
    """
    for cam in manager.list_cameras():
        m = re.search(r"@(\d+\.\d+\.\d+\.\d+)", cam.rtsp_url or "")
        if not m:
            m = re.search(r"//(\d+\.\d+\.\d+\.\d+)", cam.rtsp_url or "")
        if m:
            try:
                return str(ipaddress.ip_network(f"{m.group(1)}/24", strict=False))
            except ValueError:
                continue
    return None


def _subnets_from_interfaces() -> List[str]:
    """Eigene /24-Subnetze der Box (19.12., Mikes VM-Test).

    Warum: In einer frischen VM sind (noch) keine Kameras konfiguriert,
    oder die RTSP-URLs zeigen auf ein anderes Netz als das der Box.
    Die Auto-Ableitung aus _subnet_from_config() findet dann das falsche
    (oder gar kein) Subnetz — der Scan läuft ins Leere. Deshalb zusätzlich
    die SUBNETZE der eigenen Netzwerk-Interfaces ableiten (lokal verbundene
    /24s). Das ist bei einer VM im echten LAN genau das, was gesucht wird.

    Liefert die lokale /24 je echtem Interface (z. B. '192.168.178.0/24').
    Docker-/Loopback-Bridges (172.17-31.x, 127.x) werden bewusst NICHT
    berücksichtigt (dort läuft kein echtes Kamera-LAN).

    Robust ohne Zusatz-Deps: `hostname -I` (alle IPv4 der Box), Fallback
    `ip -4 -o addr show`. socket.getaddrinfo(gethostname()) ist hier
    unzuverlässig (liefert auf Headless-Hosts oft nur 127.0.1.1).
    """
    ips: List[str] = []
    # 1) hostname -I (zuverlässigste Quelle für ALLEIPv4 der Box):
    try:
        import subprocess
        r = subprocess.run(["hostname", "-I"], capture_output=True,
                           text=True, timeout=5)
        if r.returncode == 0:
            ips.extend(r.stdout.split())
    except Exception:
        pass
    # 2) Fallback: ip -4 -o addr show:
    if not ips:
        try:
            import subprocess
            r = subprocess.run(["ip", "-4", "-o", "addr", "show"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    parts = line.split()
                    # Format: <iface> inet <ip>/<prefix> <scope> ...
                    if "inet" in parts:
                        i = parts.index("inet")
                        if i + 1 < len(parts):
                            ips.append(parts[i + 1].split("/")[0])
        except Exception:
            pass
    # Auf /24-Netze mappen, Docker-/Loopback-Bridges aussortieren:
    out: List[str] = []
    for ip in ips:
        if ip.startswith(("127.", "172.17.", "172.18.", "172.19.",
                          "172.2", "172.30.", "172.31.")):
            continue
        if ":" in ip:   # IPv6 raus
            continue
        try:
            net = str(ipaddress.ip_network(f"{ip}/24", strict=False))
        except ValueError:
            continue
        if net not in out:
            out.append(net)
    return out


def _scan_subnets() -> List[str]:
    """Zu scannende Subnetze: eigene Interface-/24s + Kamera-/24s.

    Kombiniert beides (19.12., Mikes VM-Test): Die Interface-Subnetze
    decken das echte LAN der Box ab (VM-Fall), die Kamera-Subnetze
    decken ab, falls Kameras in einem ANDEREN Netz hängen als der Host.
    Duplikate werden entfernt, Reihenfolge: erst Interfaces, dann Kameras.
    """
    subnets: List[str] = []
    for s in _subnets_from_interfaces():
        if s not in subnets:
            subnets.append(s)
    cfg = _subnet_from_config()
    if cfg and cfg not in subnets:
        subnets.append(cfg)
    return subnets


# Scan-Zustand (9.11.): ein Scan dauert bis ~90s — als Hintergrund-Job,
# nicht als blockierender Request. Sonst hängt der Browser und das Panel
# zeigt nichts (gleiche Lektion wie beim MJPEG-Fan-out).
_onvif_scan_state: dict = {"running": False, "subnet": None,
                           "found": 0, "devices": [], "error": None,
                           "started_at": None}


async def _verify_rtsp(rtsp_url: str, timeout: float = 12.0) -> dict:
    """RTSP-URL mit ffprobe prüfen — liefert wirklich Frames?

    Lektion aus .61 (AltoBeam-P2P): ONVIF meldete sich artig, akzeptierte
    jedes Credential, der RTSP-Port blieb stumm. Ein ONVIF-Treffer ist
    ALSO kein Beweis für einen nutzbaren Stream. Jede Fundstelle wird
    hier echt geprüft, bevor die UI sie als "gefunden" anbietet — sonst
    übernimmt Mike eine Kamera, die nach dem Hinzufügen schwarz bleibt.
    """
    cmd = ["ffprobe", "-v", "error", "-rtsp_transport", "tcp",
           "-analyzeduration", "2000000", "-probesize", "2000000",
           "-show_entries", "stream=codec_type,width,height",
           "-of", "csv=p=0", "-timeout", str(int(timeout * 1_000_000)),
           rtsp_url]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout + 4)
        text = out.decode(errors="replace").strip()
        if proc.returncode == 0 and text:
            return {"ok": True, "stream": text.splitlines()[0][:60]}
        return {"ok": False, "why": f"kein Stream (rc={proc.returncode})"}
    except asyncio.TimeoutError:
        return {"ok": False, "why": "ffprobe-Timeout"}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return {"ok": False, "why": str(exc)[:60]}
    finally:
        # Orphan-ffprobe killen (24.11.): asyncio-Task-Cancel reißt das
        # Kind-Process NICHT mit. Nach dem frühen Abbruch in probe-paths
        # liefen die übrigen Probes weiter und halten RTSP-Sessions an der
        # Kamera offen — die GLY/NAV .61 braucht nach so einem Burst
        # ~60s Abkühlzeit, bis sie neue Verbindungen annimmt (mehrfach
        # live gemessen). Ohne diesen Kill verlängert sich das Fenster.
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass


# Häufige RTSP-Pfade von Billig-Kameras (9.11.). Die .59 liefert ihren Pfad
# NICHT über ONVIF — GetStreamUri gibt selbst mit Credentials nichts zurück
# (live getestet: stream_uri blieb None). Also raten und echt prüfen, statt
# den Nutzer tippen zu lassen. Reihenfolge: die Gängigsten zuerst.
RTSP_PATH_CANDIDATES = [
    "/live/ch0",                        # macro-video-soft (.59), viele NoName
    "/live/ch00_0",
    "/ch0_0.h264",
    "/stream1",
    "/h264",
    "/Streaming/Channels/1",            # Hikvision
    "/Streaming/Channels/101",          # Hikvision (Substream)
    "/cam/realmonitor?channel=1&subtype=0",   # Dahua
    "/h264/ch1/sub/av_stream",
    "/video1",
    "/onvif1",
    "/onvif2",
    "/media/video1",
    "/profile1/media.smp",
]


def _rtsp_candidates(ip: str, user: Optional[str] = None,
                     passwd: Optional[str] = None,
                     rtsp_port: Optional[int] = None) -> List[str]:
    """Kandidaten-URLs für eine Kamera — mit und ohne Auth.

    Ohne übergebene Credentials beides erzeugen: manche Kameras akzeptieren
    leeren User, andere brauchen ihn. Lieber ein Versuch zu viel als ein
    verpasster Fund.
    """
    auths: List[str] = []
    if user is not None:
        auth = user + (f":{passwd}" if passwd else "")
        auths.append(auth + "@")   # mit Passwort
        auths.append(user + "@")   # manche wollen nur den User
    else:
        auths.extend(["", "admin@", "admin:@"])
    # RTSP-Port (26.11., Mikes Umbau): UI kann abweichend liefern —
    # Default 554 (Altbewährt; Tapo/O-KAM-Nischen laufen über die
    # ONVIF-Erst-Route mit ihrer eigenen URL).
    port = int(rtsp_port) if rtsp_port else 554
    return [f"rtsp://{a}{ip}:{port}{p}" for a in auths for p in RTSP_PATH_CANDIDATES]


def _url_with_auth(url: str, user: str, passwd: str) -> str:
    """Temporäre URL mit Credentials für die Verifikation (24.11.).

    Die SAUBERE URL (ohne userinfo) bleibt in der Config — hier wird die
    Auth nur für den ffprobe-Test injiziert, analog injectAuth() im
    Frontend. URL mit vorhandenem Userinfo (z.B. vom Pfad-Check) wird
    unverändert zurückgegeben.
    """
    if not user or "@" in url:
        return url
    return url.replace("rtsp://", f"rtsp://{user}:{passwd or ''}@", 1)


@app.post("/api/onvif/probe-paths")
async def onvif_probe_paths(payload: dict):
    """RTSP-Pfad einer Kamera raten — Kandidaten echt per ffprobe prüfen.

    Body: {"ip": "...", "user": "admin", "password": "***"}
    Antwort: Fundstellen mit funktionierender URL. Maximal 5 (mehr ist
    Rauschen). Bis zu ~40 Versuche dauern also einen Moment — der Aufrufer
    sollte das anzeigen.
    """
    ip = str(payload.get("ip", "")).strip()
    if not ip:
        raise HTTPException(400, "ip fehlt")
    user = payload.get("user")
    passwd = payload.get("password")
    onvif_port = payload.get("port")   # ONVIF-Port aus dem Scan (z.B. 10080)
    rtsp_port = payload.get("rtsp_port")  # RTSP-Port (26.11., Mikes Umbau)

    # ONVIF-Erst (24.11., .55-Fall): War das Gerät im Scan per ONVIF
    # identifiziert und liefert die UI Credentials, gibt GetStreamUri die
    # ECHTE URL — mit exotischen RTSP-Ports und Vendor-Pfaden, die die
    # Brute-Force-Matrix nie raten kann. Die O-KAM .55 streamt z.B. auf
    # :10554/tcp/av0_0 (nicht :554, nicht matrix-typisch) — nur ONVIF
    # kennt die Adresse. Nur wenn ONVIF leer bleibt, läuft die Pfad-Ratei.
    # Budget 15s: identifiziert sich die Kamera nicht zügig, fällt die UI
    # auf die Brute-Force zurück statt zu hängen.
    if user and passwd and onvif_port:
        try:
            from camera.onvif_scan import identify, _sanitize_for_log
            info = await asyncio.wait_for(
                identify(ip, int(onvif_port), user, passwd), timeout=15)
            if info.stream_uri:
                v = await _verify_rtsp(
                    _url_with_auth(info.stream_uri, user, passwd or ""))
                if v.get("ok"):
                    return {"ok": True, "versucht": 1, "kandidaten": 1,
                            "via": "onvif",
                            "candidates": [{"rtsp_url": info.stream_uri,
                                            "stream": v.get("stream", "")}]}
                logger.warning(
                    "probe-paths %s: ONVIF-URI %s verifiziert nicht: %s",
                    ip, _sanitize_for_log(info.stream_uri), v.get("why"))
        except asyncio.TimeoutError:
            logger.warning("probe-paths %s: ONVIF-Identifizierung >15s — "
                           "Fallback auf Pfad-Suche", ip)
        except Exception as exc:
            logger.warning("probe-paths %s: ONVIF-Erst fehlgeschlagen: %s: %s",
                           ip, type(exc).__name__, exc)

    urls = _rtsp_candidates(ip, user, passwd, rtsp_port=rtsp_port)
    gefunden: List[dict] = []
    geprueft = 0

    # PARALLEL mit frühem Abbruch. Hintereinander wären das bei 45 Kandidaten
    # und bis ~12s Timeout bis zu 9 Minuten Wartezeit im UI — fühlt sich an
    # wie ein Hänger (Lektion aus dem Stream-Fix: eine Uhr, die stillsteht,
    # ist für den Nutzer ein Bug). Semaphore begrenzt die Last, as_completed
    # liefert die ersten Treffer in Sekunden, und sobald 5 da sind: Schluss.
    # SEM=4 (24.11.): Die GLY/NAV .61 verträgt keinen großen Burst — 8
    # parallele RTSP-Sessions an EIN und dieselbe Kamera triggern ihren
    # Rate-Limiter und sie braucht danach ~45s, bis sie wieder connectet
    # (mehrfach live gemessen). 4 ist der Kompromiss: ~5-10s für den
    # kompletten Pfad-Scan (meiste Pfade scheitern in <1s), aber nur halb
    # so großer Burst → kürzere Kamera-Abkühlung bis der Live-Stream nach
    # dem Übernehmen direkt losgeht.
    sem = asyncio.Semaphore(4)

    async def _eins(url: str):
        async with sem:
            return url, await _verify_rtsp(url, timeout=8.0)

    aufgaben = [asyncio.create_task(_eins(u)) for u in urls]
    try:
        for coro in asyncio.as_completed(aufgaben):
            url, v = await coro
            geprueft += 1
            if v.get("ok"):
                gefunden.append({"rtsp_url": url, "stream": v.get("stream")})
                if len(gefunden) >= 5:
                    break
    finally:
        # Nie fertig werdende Tasks canceln — sonst laufen ffprobe-Prozesse
        # und Executor-Slots weiter, obwohl die Antwort längst raus ist.
        for t in aufgaben:
            if not t.done():
                t.cancel()

    return {"ok": bool(gefunden), "versucht": geprueft,
            "kandidaten": len(urls), "candidates": gefunden}


@app.post("/api/onvif/scan")
async def onvif_scan(payload: Optional[dict] = None):
    """ONVIF-Scan starten (Hintergrund, 9.11.).

    Body (optional): {"subnet": "10.0.0.0/24", "user": "...",
                      "password": "...", "port_scan": true}
    Ohne Subnetz wird es aus den konfigurierten Kameras abgeleitet — die
    Container-IP taugt nicht (Bridge-Netz). Antwort ist sofort da, das
    Ergebnis wird per GET /api/onvif/scan/status abgeholt.
    """
    payload = payload or {}
    if _onvif_scan_state["running"]:
        return {"ok": True, "status": "already-running",
                "subnet": _onvif_scan_state["subnet"]}

    subnet = (payload.get("subnet") or "").strip() or None
    if not subnet:
        # 19.12. (Mikes VM-Test): Ohne explizites Subnetz werden ALLE
        # auto-ermittelten Subnetze gescannt (eigene Interface-/24s der Box
        # + Kamera-/24s). Vorher schaute nur _subnet_from_config() — in einer
        # frischen VM (keine/andere Kameras) fand das kein/kein brauchbares
        # Subnetz und der Scan lief ins Leere. Jetzt: Interface-Subnetze
        # zuerst (das echte LAN der Box), dann Kamera-Subnetze (falls die
        # Kameras in einem anderen Netz hängen). Ergebnis wird gemergt.
        # 22.12. (Code-Review): _scan_subnets ruft subprocess auf
        # (hostname -I / ip addr, je 5s Timeout) — synchron im Event-Loop
        # würde das jeden parallelen Request bis zu 10s blockieren.
        # to_thread schiebt es in den Thread-Pool (wie _alarm_thumb).
        subnets = await asyncio.to_thread(_scan_subnets)
        if not subnets:
            raise HTTPException(
                400, "subnet fehlt (auch nicht aus Interfaces/Kamera-Config"
                     " ableitbar) — bitte angeben, z. B. 10.0.0.0/24")
    else:
        try:
            ipaddress.ip_network(subnet, strict=False)
        except ValueError as e:
            raise HTTPException(400, f"ungültiges Subnetz: {e}")
        subnets = [subnet]

    # Ports (17.11., Mikes Wunsch): eigene Portliste für den Port-Scan.
    # Akzeptiert einzelne Ports und Bereiche ("2000,8080-8085,8899") —
    # Komma/seminikolon/getrennt, Bereich mit Bindestrich. Ungültige Teile
    # werden verworfen (robust), bei leerer Ergebnisliste: Default-Ports.
    raw_ports = str(payload.get("ports") or "").strip()
    ports: List[int] = []
    if raw_ports:
        for teil in raw_ports.replace(";", ",").split(","):
            teil = teil.strip()
            try:
                if "-" in teil:
                    a, b = teil.split("-", 1)
                    lo, hi = int(a), int(b)
                    if 1 <= lo <= 65535 and 1 <= hi <= 65535 and lo <= hi:
                        ports.extend(range(lo, hi + 1))
                else:
                    p = int(teil)
                    if 1 <= p <= 65535:
                        ports.append(p)
            except ValueError:
                continue
    if ports:
        ports = sorted(set(ports))[:64]   # Cap: 64 Ports reichen, protects timeouts
    # ONVIF-Ziel-Port (26.11., Mikes Umbau): EIN Port statt Port-Liste —
    # die UI schickt ihn als 'onvif_port'. Wird vorangestellt, damit die
    # Identifizierung gezielt dort anläuft (Tapo 2020 etc.). Alte
    # 'ports'-API bleibt für Kompatibilität (Skripte).
    onvif_port = payload.get("onvif_port")
    try:
        onvif_port = int(onvif_port) if onvif_port else None
    except (TypeError, ValueError):
        onvif_port = None
    if onvif_port and 1 <= onvif_port <= 65535:
        ports = [onvif_port] + [p for p in (ports or []) if p != onvif_port]

    from camera.onvif_scan import scan_sync
    _onvif_scan_state.update({
        "running": True, "subnet": ",".join(subnets), "found": 0, "devices": [],
        "error": None, "started_at": time.time()})

    async def _job():
        try:
            # 19.12.: MEHERE Subnetze nacheinander scannen + mergen
            # (scan_sync hat eigenen Thread — to_thread hält den Event-Loop
            # frei). Geräte werden über die IP dedupliziert.
            all_devs: List[dict] = []
            seen_ips: set = set()
            for sn in subnets:
                try:
                    devs = await asyncio.to_thread(
                        scan_sync,
                        subnet=sn,
                        multicast=bool(payload.get("multicast", True)),
                        user=payload.get("user") or None,
                        passwd=payload.get("password") or None,
                        ports=ports,
                    )
                except Exception as exc:
                    logger.warning("ONVIF-Scan %s fehlgeschlagen: %s", sn, exc)
                    continue
                for d in devs:
                    ip = d.get("ip")
                    if ip and ip not in seen_ips:
                        seen_ips.add(ip)
                        all_devs.append(d)
            _onvif_scan_state.update({
                "found": len(all_devs), "devices": all_devs, "running": False})
        except Exception as exc:
            logger.warning("ONVIF-Scan fehlgeschlagen: %s", exc)
            _onvif_scan_state.update({
                "running": False, "error": str(exc)[:200]})

    asyncio.create_task(_job())
    return {"ok": True, "status": "started", "subnet": ",".join(subnets)}


@app.get("/api/onvif/scan/status")
async def onvif_scan_status():
    """Fortschritt/Ergebnis des Scans (Polling für das Panel)."""
    return _onvif_scan_state


@app.post("/api/onvif/verify")
async def onvif_verify(payload: dict):
    """RTSP-URL echt prüfen (ffprobe) — vor dem Übernehmen.

    Body: {"rtsp_url": "..."}. Verhindert die .61-Falle: ONVIF gut, RTSP stumm.
    """
    url = str(payload.get("rtsp_url", "")).strip()
    if not url:
        raise HTTPException(400, "rtsp_url fehlt")
    return await _verify_rtsp(url)


@app.get("/api/onvif/devices")
async def onvif_devices():
    """Zuletzt gefundene Geräte aus dem Cache."""
    return {"devices": list(_onvif_cache.values()), "found": len(_onvif_cache)}


@app.post("/api/onvif/adopt")
async def onvif_adopt(payload: dict):
    """Gefundenes Gerät als Kamera in den Nachbau übernehmen.

    Body: {"ip": "...", "port": 8899, "name": "...", "username": "...", "password": "...", "rtsp_url": "..."}
    Wenn rtsp_url fehlt und Credentials da sind, wird sie per ONVIF geholt.
    """
    ip = str(payload.get("ip", "")).strip()
    if not ip:
        raise HTTPException(400, "ip fehlt")
    name = str(payload.get("name") or ip).strip()
    user = payload.get("username")
    passwd = payload.get("password")
    rtsp_url = payload.get("rtsp_url")

    # Fallback: Credentials aus Datei (setup_creds.sh). Damit funktioniert
    # der UI-Adopt ohne Passwort-Eingabe — einmal eingerichtet, nie wieder
    # tippen. Datei ist root-only; die App läuft als root (gleiche
    # Vertrauens-Grenze wie der Refresh selbst).
    if not user:
        from camera.token_refresh import load_credential
        _u = load_credential(TOKEN_CRED_FILE, "USER_61", "")
        _w = load_credential(TOKEN_CRED_FILE, "PW", "")
        if _u:
            user = _u
        if _w:
            passwd = _w

    if not rtsp_url and user and passwd:
        from camera.onvif_scan import identify
        info = await identify(ip, int(payload.get("port", 8899)), user, passwd)
        if info.stream_uri:
            rtsp_url = info.stream_uri
        elif info.manufacturer or info.model:
            raise HTTPException(409, "Gerät erkannt, aber Stream-URI nicht abrufbar "
                                    "(Auth prüfen; Kamera evtl. app-gebunden)")
    if not rtsp_url:
        raise HTTPException(400, "rtsp_url fehlt (und konnte nicht per ONVIF geholt werden)")

    # Duplikat-Schutz über die IP, nicht nur die abgeleitete ID (9.11.).
    # Vorher wurde nur `onvif_<ip>` geprüft — die .59 ist aber als
    # `macrovideo59` konfiguriert, hätte also einen ZWEITEN Eintrag für
    # dieselbe Hardware bekommen. Zwei Einträge = zwei RTSP-Verbindungen zur
    # selben P2P-Kamera, und die kann in ihre Verbindungsgrenze laufen.
    # ACHTUNG Substring-Falle: `ip in url` matcht "10.0.0.5" auch in
    # "...178.59/..." — dann wäre eine .59 plötzlich „schon angelegt", weil
    # eine .5 existiert. Deshalb den Host explizit rauslesen und vergleichen.
    for cam in manager.list_cameras():
        m = re.search(r"//(?:[^/@]*@)?(\d+\.\d+\.\d+\.\d+)",
                      cam.rtsp_url or "")
        if m and m.group(1) == ip:
            raise HTTPException(409, (
                f"IP {ip} ist bereits Kamera {cam.id} "
                f"({cam.name}) — nicht doppelt anlegen"))

    cam_id = f"onvif_{ip.replace('.', '_')}"
    if manager.get_camera(cam_id):
        raise HTTPException(409, f"Kamera {cam_id} existiert bereits")

    # Token-Refresh nur fuer Kameras, die befristete Tokens nutzen —
    # erkannt an 'token=' in der URI (so liefert die .61 ihre Streams).
    # Ohne diesen Guard wuerde JEDE adoptierte Kamera einen Refresh
    # versuchen und dabei die .61-Credentials gegen fremde Geraete schicken
    # (Fehlversuche, Last, unnoetige Auth-Anfragen). Payload kann es erzwingen.
    needs_refresh = bool(re.search(r"[?&]token=", rtsp_url))
    if "token_refresh" in payload:
        needs_refresh = bool(payload.get("token_refresh"))
    t_ip = ip if needs_refresh else None
    t_port = int(payload.get("port", 8899))
    t_cred = TOKEN_CRED_FILE if needs_refresh else None
    # Pro-Kamera-Credentials (16.11.): eingebene Creds VOR dem Adopt
    # speichern — Lesepriorität (cam.cred_file) schlägt dann die Legacy-
    # .glynav.env. Gilt für JEDE adoptierte Kamera, nicht nur Token-Kameras.
    cred_user = str(payload.get("username") or "").strip()
    cred_pass = str(payload.get("password") or "")
    cam_cred_file = None
    if cred_user and cred_pass:
        cam_cred_file = creds_store.save(CREDS_DIR, cam_id, cred_user, cred_pass)
    # Transport explizit aus Payload, sonst Auto-Empfehlung:
    # .61 braucht UDP (volle Diagnose: TCP → refused/invalid, UDP →
    # 2304x1296). Bei Token-Kameras daher UDP empfohlen; .59/mediamtx
    # bleiben auf TCP.
    t_trans = payload.get("rtsp_transport")
    if not t_trans:
        t_trans = "udp" if needs_refresh else "tcp"
    t_trans = (t_trans or "tcp").lower()
    # ONVIF-Port (26.11., Tapo): Der Scan-Port (z.B. Tapo 2020) wird als
    # cam.onvif_port gespeichert — _ptz_for_camera nutzt ihn für den
    # PtzController. Ohne das Feld liefe PTZ gegen 8899 und scheiterte
    # still bei Kameras mit exotischem ONVIF-Port.
    o_port = payload.get("port")
    o_port = int(o_port) if o_port else None
    manager.add_camera(cam_id, name, rtsp_url,
                       token_ip=t_ip, token_port=t_port,
                       token_cred_file=t_cred, rtsp_transport=t_trans,
                       cred_file=cam_cred_file, onvif_port=o_port)
    save_config([camera_config(c) for c in manager.list_cameras()])
    _onvif_cache[cam_id] = {"ip": ip, "name": name, "rtsp_url": rtsp_url,
                             "token_refresh": needs_refresh,
                             "rtsp_transport": t_trans,
                             "adopted_at": time.time()}
    return {"ok": True, "cam_id": cam_id, "rtsp_url": rtsp_url,
            "token_refresh": needs_refresh, "rtsp_transport": t_trans}


# ------------------------------------------------------------------ Storage
# Speicherverwaltung: Retention-Policy, Auto-Cleanup, Event-Schutz
# ------------------------------------------------------------------

@app.get("/api/storage/policy")
async def storage_policy_get():
    return asdict(storage_mgr.policy)


@app.post("/api/storage/policy")
async def storage_policy_set(payload: dict):
    try:
        pol = StoragePolicy(
            enabled=bool(payload.get("enabled", True)),
            max_total_gb=float(payload.get("max_total_gb", storage_mgr.policy.max_total_gb)),
            max_age_days=int(payload.get("max_age_days", storage_mgr.policy.max_age_days)),
            buffer_max_age_days=int(payload.get("buffer_max_age_days",
                                               storage_mgr.policy.buffer_max_age_days)),
            buffer_max_gb=float(payload.get("buffer_max_gb",
                                            storage_mgr.policy.buffer_max_gb)),
            min_free_gb=float(payload.get("min_free_gb", storage_mgr.policy.min_free_gb)),
            check_interval_s=int(payload.get("check_interval_s",
                                             storage_mgr.policy.check_interval_s)),
            # 22.12. (Mikes GO): Snapshot-Alter-Limit (default 30).
            snapshot_max_age_days=int(payload.get("snapshot_max_age_days",
                                                  storage_mgr.policy.snapshot_max_age_days)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"Ungültige Werte: {exc}")
    if pol.max_total_gb < 0.05 or pol.max_total_gb > 10000:
        raise HTTPException(400, "max_total_gb muss 0.05–10000 sein")
    if pol.max_age_days < 0 or pol.max_age_days > 3650:
        raise HTTPException(400, "max_age_days muss 0–3650 sein (0 = kein Limit)")
    if pol.buffer_max_age_days < 0 or pol.buffer_max_age_days > 3650:
        raise HTTPException(400, "buffer_max_age_days muss 0–3650 sein (0 = kein Limit)")
    if pol.buffer_max_gb < 0 or pol.buffer_max_gb > 10000:
        raise HTTPException(400, "buffer_max_gb muss 0–10000 sein (0 = aus, nur Alters-Limit)")
    if pol.min_free_gb < 0 or pol.min_free_gb > 10000:
        raise HTTPException(400, "min_free_gb muss 0–10000 sein")
    if pol.check_interval_s < 30 or pol.check_interval_s > 86400:
        raise HTTPException(400, "check_interval_s muss 30–86400 sein")
    if pol.snapshot_max_age_days < 0 or pol.snapshot_max_age_days > 3650:
        raise HTTPException(400, "snapshot_max_age_days muss 0–3650 sein (0 = kein Limit)")
    storage_mgr.save_policy(pol)
    return {"ok": True, "policy": asdict(storage_mgr.policy)}


@app.get("/api/storage/usage")
async def storage_usage():
    return storage_mgr.usage()


@app.post("/api/storage/cleanup")
async def storage_cleanup():
    """Jetzt aufräumen = harter Löschlauf (23.11., Mike): alle UNGESCHÜTZTEN
    Aufnahmen + Buffer-Segments weg. Der Policy-basierte Cleanup läuft
    automatisch (alle check_interval_s); der Button soll voll räumen.
    Geschützte Events (LOCK) bleiben immer."""
    return storage_mgr.purge(reason="manual-purge")


@app.get("/api/storage/events")
async def storage_events(limit: int = 50):
    return {"events": storage_mgr.list_events(limit=limit)}


# ------------------------------------------------------------------ Settings
# 22.12. (Mikes GO): Server-Settings-Panel — Pfade (read-only, da Env-driven),
# Modelle (YOLO), Sprache. Persistent in settings.json (neben config.json,
# überlebt Neustarts/Recreates — wie die restlichen Daten Bind-Mounts).

SETTINGS_PATH = CONFIG_PATH.parent / "settings.json"

DEFAULT_SETTINGS = {
    "language": "de",          # UI-Sprache (de/en)
    "model_path": "",          # leer = Default (models/yolo11n_opset21.onnx)
    "ki_input_size": 640,      # YOLO-Inferenz-Auflösung
    "gif_prebuild": True,      # 24.12.: GIFs der neuesten Events im Hintergrund vorbauen
    "gif_prebuild_count": 10,  # wie viele der neuesten Events pro Kamera prebuilden
}


def _load_settings() -> dict:
    """settings.json lesen (Defaults für fehlende Felder)."""
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                s.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
        except (OSError, ValueError) as exc:
            logger.warning("settings.json unlesbar (%s) — Defaults", exc)
    return s


def _save_settings(s: dict) -> None:
    """settings.json atomar schreiben (nur bekannte Keys)."""
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)


@app.get("/api/settings")
async def settings_get():
    """Aktuelle Settings + Server-Kontext (Pfade read-only, Modell-Status).

    Pfade sind Env-driven (CONFIG_PATH/RECORDINGS_DIR/CREDS_DIR/MODELS) —
    im Container fest gemountet, hier nur ZUR ANZEIGE (nicht änderbar,
    das wäre ein Bruch mit dem Bind-Mount-Design).Änderbar: Sprache +
    Modell-Pfad + KI-Inferenz-Auflösung.
    """
    s = _load_settings()
    # Modell-Status: existiert die Datei?
    models_dir = BASE_DIR.parent / "models"
    model_file = Path(s["model_path"]) if s.get("model_path") else \
        models_dir / "yolo11n_opset21.onnx"
    return {
        "settings": s,
        "server": {
            "config_path": str(CONFIG_PATH),
            "recordings_dir": str(RECORDINGS_DIR),
            "creds_dir": str(CREDS_DIR),
            "models_dir": str(models_dir),
            "log_path": str(LOG_PATH),
            "max_width": MAX_WIDTH,
            "ki_cpu_budget": KI_CPU_BUDGET,
            "ki_max_concurrent": KI_MAX_CONCURRENT,
        },
        "model": {
            "path": str(model_file),
            "exists": model_file.exists(),
            "size_mb": round(model_file.stat().st_size / 1024 ** 2, 1)
                       if model_file.exists() else None,
        },
    }


@app.post("/api/settings")
async def settings_set(payload: dict):
    """Settings speichern (Sprache, Modell-Pfad, KI-Inferenz-Auflösung).

    Pfade sind NICHT änderbar (Env-driven, Bind-Mount-Design) — werden
    ignoriert. Gespeichert wird in settings.json (persistent).
    """
    s = _load_settings()
    if "language" in payload:
        lang = str(payload["language"]).lower()[:2]
        if lang in ("de", "en"):
            s["language"] = lang
    if "model_path" in payload:
        s["model_path"] = str(payload["model_path"]).strip()
    if "ki_input_size" in payload:
        try:
            sz = int(payload["ki_input_size"])
            if 160 <= sz <= 1280:
                s["ki_input_size"] = sz
        except (TypeError, ValueError):
            pass
    if "gif_prebuild" in payload:
        s["gif_prebuild"] = bool(payload["gif_prebuild"])
    if "gif_prebuild_count" in payload:
        try:
            n = int(payload["gif_prebuild_count"])
            if 1 <= n <= 50:
                s["gif_prebuild_count"] = n
        except (TypeError, ValueError):
            pass
    _save_settings(s)
    return {"ok": True, "settings": s}


@app.post("/api/storage/events/{cam_id}/{event_id}/lock")
async def storage_event_lock(cam_id: str, event_id: str):
    ok = storage_mgr.lock_event(cam_id, event_id, lock=True)
    if not ok:
        raise HTTPException(404, "Event nicht gefunden")
    return {"ok": True, "locked": True}


@app.delete("/api/storage/events/{cam_id}/{event_id}/lock")
async def storage_event_unlock(cam_id: str, event_id: str):
    ok = storage_mgr.lock_event(cam_id, event_id, lock=False)
    if not ok:
        raise HTTPException(404, "Event nicht gefunden")
    return {"ok": True, "locked": False}


# ------------------------------------------------------------------
# Config-Export/Backup (7.12., Mikes Auftrag)
# ------------------------------------------------------------------
# Export: alles, was eine Box wiederaufsetzt — config.json (inkl.
# KI-Pro-Kamera-Einstellungen), Credential-Dateien, Speicher-Policy,
# mediamtx.yml. Import: validieren, aktuelle Konfiguration vor dem
# Überschreiben als Auto-Backup sichern, Import anwenden, Service
# neu starten (stop_all → Config neu laden → Autostart).

CONFIG_BACKUP_DIR = CONFIG_PATH.parent / "config-backups"


def _config_backup_filename(ts: str) -> str:
    # ts ist lokal (TZ-Env gesetzt) — der lesbare Stempel steht im Namen.
    # Suffix .json: das Auto-Backup ist KEIN nacktes config.json-Snapshot
    # mehr, sondern ein KOMPLETTES, re-importierbares Export-Paket
    # (config + creds + policy + mediamtx). Damit ist es ein echter
    # Restore-Punkt für ALLES, was ein Import überschreibt/entfernt.
    return f"dvr-backup-auto-{ts.replace(':', '')}.json"


def _collect_export(scrub: bool = False) -> dict:
    """Export-Paket bauen. scrub=True redigiert alle Credentials
    (Passwörter/Token in URLs + Credential-Datei-Inhalte) — zum
    Weitergeben, nicht zum Zurückspielen."""
    import base64
    import datetime as _dt

    cam_entries = load_config()
    creds_files: list = []
    if not scrub:
        if CREDS_DIR.exists():
            for f in sorted(CREDS_DIR.iterdir()):
                if f.is_file():
                    try:
                        creds_files.append({
                            "name": f.name,
                            "content": base64.b64encode(
                                f.read_bytes()).decode("ascii"),
                        })
                    except OSError:
                        pass
    policy = None
    try:
        p = storage_mgr.root / "storage-policy.json"
        if p.exists():
            policy = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Export: Policy nicht lesbar: %s", exc)

    # mediamtx.yml: im Container /app/mediamtx.yml (Copy im Image).
    # Existiert sie nur außerhalb (Test), bleibt der Eintrag null.
    mediamtx_yml = None
    _m = BASE_DIR.parent / "mediamtx.yml" if (BASE_DIR.parent / "mediamtx.yml").exists() \
        else BASE_DIR / "mediamtx.yml"
    if _m.exists():
        mediamtx_yml = _m.read_text(encoding="utf-8")

    if scrub:
        for entry in cam_entries:
            url = str(entry.get("rtsp_url", "") or "")
            import re as _re
            url = _re.sub(r"password=([^&\s]+)", "password=***", url)
            url = _re.sub(r":([^:/@]+)@", ":***@", url)
            entry["rtsp_url"] = url
            if entry.get("background_stream_url"):
                entry["background_stream_url"] = "***"
    snapshots = []
    try:
        for cam_id, interval in recorder.snap_intervals.items():
            if recorder.snapshot_active(cam_id):
                snapshots.append({"cam_id": cam_id,
                                  "interval_s": interval})
    except Exception:
        pass
    return {
        "format": "schorschisdvr-config/v1",
        "exported_at": _dt.datetime.now().astimezone().isoformat(),
        "scrubbed": scrub,
        "cameras": cam_entries,
        "creds_files": creds_files,
        "storage_policy": policy,
        "mediamtx_yml": mediamtx_yml,
        "snapshots": snapshots,
    }


@app.get("/api/config/export")
async def config_export(scrub: bool = False):
    """Export als JSON-Datei-Download.

    ?scrub=true → Credentials redigiert (zum Weitergeben/Teilen).
    Standard: vollständiges Backup inklusive Credential-Dateien.
    """
    import datetime as _dt
    pkg = await asyncio.to_thread(_collect_export, scrub)
    stamp = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    name = f"schorschisdvr-config-{stamp}.json"
    return Response(
        content=json.dumps(pkg, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _apply_imported(pkg: dict) -> dict:
    """Import-Paket anwenden (blockiert — im Thread laufen lassen).

    Reihenfolge: Validierung → Auto-Backup der AKTUELLEN config.json →
    config.json schreiben → Credential-Dateien → Storage-Policy →
    mediamtx.yml (nur auf dem Host, im Container ist die Copy im
    Image die ehrliche Quelle — siehe unten).
    """
    import base64
    import datetime as _dt

    if not isinstance(pkg, dict) or pkg.get("format") != "schorschisdvr-config/v1":
        raise ValueError("Kein SchorschisDVR-Config-Paket (format fehlt/falsch)")
    cams = pkg.get("cameras")
    if not isinstance(cams, list) or not cams:
        raise ValueError("Paket enthält keine Kameras")
    for c in cams:
        if not isinstance(c, dict) or not c.get("id") or not c.get("rtsp_url"):
            raise ValueError(f"Kamera-Eintrag ungültig: {c!r}")
        # 19.12. (Security-Review): dieselbe cam_id-Härtung wie bei
        # add_camera — ein Import-Paket darf keine Traversal-IDs
        # ("../evil") einschmuggeln, die record/weekly/motion-Pfade
        # aus dem Data-Root+lenken.
        cid = str(c.get("id", ""))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", cid):
            raise ValueError(f"Ungültige Kamera-id im Paket: {cid!r}")

    # VOR-VALIDIERUNG (7.12., evil.json-Test-Fund): das gesamte Paket muss
    # vor dem ALLERERSTEN Schreiben geprüft sein — sonst kann ein abgelehnter
    # Import trotzdem die config.json verändert haben (Teil-Auftrag).
    # Credential-Namen hier schon validieren:
    new_creds = pkg.get("creds_files") or []
    if isinstance(new_creds, list):
        for cf in new_creds:
            if not isinstance(cf, dict):
                raise ValueError("Cred-Datei-Eintrag muss Objekt sein")
            name = str(cf.get("name", "") or "").strip()
            # Keine Pfad-Komponenten, kein leeres/.., kein NUL. Dotfiles
            # sind LEGITIM (.okam55.env, .glynav.env — beide echte
            # Cred-Dateien im Live-Betrieb). Nur der bare Name "."/".."
            # und Pfad-Trenner sind verboten.
            if not name or "/" in name or "\\" in name or "\x00" in name \
                    or name in (".", ".."):
                raise ValueError(f"Ungültiger Credential-Dateiname: {name!r}")
    if "creds_files" in pkg and not isinstance(new_creds, list):
        raise ValueError("creds_files muss eine Liste sein")

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)

    # Auto-Backup VOR dem Überschreiben — ein KOMPLETTES Export-Paket
    # (config + Credential-Dateien + Speicher-Policy + mediamtx), NICHT
    # nur config.json. Wichtig, weil der Import Credential-Dateien, die
    # im Paket nicht mehr vorkommen, ENTFERNT: ohne diese Dateien im
    # Backup gäbe es für sie keinen Restore-Punkt. Das Auto-Backup ist
    # damit selbst wieder importierbar (derselbe Format-Vertrag).
    ts = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    if CONFIG_PATH.exists():
        try:
            backup_path = CONFIG_BACKUP_DIR / _config_backup_filename(ts)
            CONFIG_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            full = _collect_export(scrub=False)
            full["auto_backup"] = True
            full["auto_backup_note"] = (
                "Automatisch vor dem Restore angelegt — selbst "
                "re-importierbar (gleicher Format-Vertrag).")
            backup_path.write_text(
                json.dumps(full, indent=2, ensure_ascii=False),
                encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"Auto-Backup vor dem Import gescheitert: {exc}")

    # config.json: exakt das Format, das save_config() schreibt.
    save_config(cams)

    # Credential-Dateien: das Paket ist die WAHRHEIT für CREDS_DIR —
    # alles Schreiben aus dem Paket, alles Benannte wird entfernt.
    # (Kameras, die im Paket nicht mehr vorkommen, dürfen keine
    # Credentials mehr zurücklassen.) Namen sind oben VOR-validiert.
    written_creds = 0
    if new_creds:
        CREDS_DIR.mkdir(parents=True, exist_ok=True)
        new_names = set()
        for cf in new_creds:
            name = str(cf.get("name", "") or "").strip()
            data = base64.b64decode(cf.get("content", ""), validate=False)
            (CREDS_DIR / name).write_bytes(data)
            try:
                os.chmod(CREDS_DIR / name, 0o600)
            except OSError:
                pass
            new_names.add(name)
            written_creds += 1
        for f in CREDS_DIR.iterdir():
            if f.is_file() and f.name not in new_names:
                f.unlink()

    # Dauer-Snapshot-Konfiguration (11.12.): nicht verbindlich — der
    # laufende Dienst wird beim Import nicht gestartet (frischer
    # Prozess, gleiche Logik wie bei Kameras).
    # Storage-Policy
    pol = pkg.get("storage_policy")
    policy_restored = False
    if isinstance(pol, dict):
        p = storage_mgr.root / "storage-policy.json"
        storage_mgr.root.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(pol, indent=2, ensure_ascii=False),
                     encoding="utf-8")
        policy_restored = True

    # mediamtx.yml: im Container ist /app/mediamtx.yml die COPY im
    # Image — ein Schreiben darin landet im Writable-Layer und ist
    # beim nächsten Container-Recreate weg (stiller Verlust). Auf dem
    # Host (Dev-Layout) ist BASE_DIR.parent/mediamtx.yml die echte
    # Quelldatei — die darf updated werden.
    mediamtx_restored = False
    yml = pkg.get("mediamtx_yml")
    in_container = Path("/.dockerenv").exists()
    if isinstance(yml, str) and yml.strip() and not in_container:
        target = BASE_DIR.parent / "mediamtx.yml"
        if target.exists() and os.access(target.parent, os.W_OK):
            tmp = target.with_suffix(".yml.tmp")
            tmp.write_text(yml, encoding="utf-8")
            try:
                tmp.replace(target)
                mediamtx_restored = True
            except OSError:
                try: tmp.unlink()
                except OSError: pass

    return {"cameras": len(cams),
            "creds_files": written_creds,
            "storage_policy": policy_restored,
            "mediamtx_yml": mediamtx_restored,
            "note": ("mediamtx.yml: im Container bleibt die Image-Copy "
                     "(Restore nur auf Host-Level wirksam)") if in_container else None}


@app.post("/api/config/import")
async def config_import(request: Request):
    """Config-Paket importieren (RESTORE aus dem Export).

    Body: JSON-Export (vom Export-Endpoint, NICHT der redigierte).
    Der App-Prozess wird danach sauber neu gestartet: alle Manager
    stoppen (MJPEG/KI/Motion/Recorder/Audio — inkl. ffmpeg-Kinder),
    dann Exit → Prozess-Manager zieht auf:
      * Standalone-Container: Entry-point wartet auf uvicorn, beendet
        sich → `restart: unless-stopped` startet den Container neu.
      * Host-Dev (start.sh): start.sh killt neu / Supervisor delegiert.
    Ein frischer Prozess liest die neue Konfiguration vollständig —
    das ist der einzige ehrliche Weg, das Paket in ALLE Manager zu
    kriegen (Camera/Yolo/Motion/Recorder/Storage/Reachability).
    """
    import datetime as _dt
    try:
        pkg = await request.json()
    except Exception:
        raise HTTPException(400, "Body muss JSON sein")
    if not isinstance(pkg, dict):
        raise HTTPException(400, "Body muss ein JSON-Objekt sein")
    if pkg.get("scrubbed"):
        raise HTTPException(400, "Paket ist redigiert (scrub) — kein Restore")
    try:
        result = await asyncio.to_thread(_apply_imported, pkg)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))

    logger.info("Config-Import angewendet: %s — Neustart in 2s", result)

    async def _restart_clean():
        # 2s Puffer, damit die HTTP-Antwort verlässlich rausgeht.
        await asyncio.sleep(2)
        logger.info("Config-Import: sauberes Stoppen aller Manager…")
        # Watchdogs + Streams + KI + Motion + Recorder + Audio beenden —
        # wichtig: MJPEG/HLS-ffmpeg-Kinder erst hier killen, sonst
        # überleben sie den Prozess-Exit und halten die Kamera-Streams
        # am Leben (alte Instanz neben der neuen).
        for stopper in (yolo_mgr.stop_all, audio_mgr.stop_all,
                        motion.stop_all, recorder.stop_all,
                        manager.stop_all):
            try:
                await stopper()
            except Exception as exc:
                logger.warning("Import-Neustart: %s", exc)
        logger.info("Config-Import: App-Prozess beendet (Exit 0)")
        os._exit(0)

    asyncio.create_task(_restart_clean())
    return {"ok": True, **result, "restarting": True,
            "at": _dt.datetime.now().isoformat()}


# ------------------------------------------------------------------ KI
# Objekterkennung (YOLO11 via onnxruntime)
# ------------------------------------------------------------------

@app.get("/api/ki/status")
async def ki_status():
    # Backend-Auswahl (31.12., Rock 3C-NPU): Im NPU-Modus zählt das
    # .rknn-Modell (im Sidecar auf dem Host), nicht die ONNX-Datei.
    # Das Badge soll "bereit" zeigen, wenn der Sidecar erreichbar ist.
    if os.environ.get("DVR_KI_BACKEND", "").lower() == "npu":
        host = os.environ.get("NPU_SIDECAR_HOST", "127.0.0.1")
        port = int(os.environ.get("NPU_SIDECAR_PORT", "8181"))
        try:
            sock = socket.create_connection((host, port), timeout=2.0)
            sock.close()
            sidecar_ok = True
        except OSError:
            sidecar_ok = False
        return {
            "model": "yolov8n (RKNN, NPU-Sidecar)",
            "model_available": sidecar_ok,
            "backend": "npu",
            "sidecar": f"{host}:{port}",
            "classes": len(COCO_CLASSES),
            "running_cameras": [c for c in yolo_mgr.tasks if yolo_mgr.is_running(c)],
            "capacity": yolo_mgr.capacity(),
        }
    has_model = (BASE_DIR.parent / "models" / "yolo11n_opset21.onnx").exists()
    return {
        "model": "yolo11n (opset 21, onnxruntime CPU)",
        "model_available": has_model,
        "backend": "onnx",
        "classes": len(COCO_CLASSES),
        "running_cameras": [c for c in yolo_mgr.tasks if yolo_mgr.is_running(c)],
        # Multi-KI-Kapazität (8.11.): Limit, Belegung, Threadverteilung.
        # Ohne das ist das Limit blind — der Nutzer sieht nicht, warum ein
        # Start abgelehnt wird.
        "capacity": yolo_mgr.capacity(),
    }


@app.get("/api/ki/classes")
async def ki_classes():
    return {"classes": COCO_CLASSES}


@app.post("/api/cameras/{cam_id}/ki/config")
async def ki_config(cam_id: str, payload: Optional[dict] = None):
    """KI-Einstellungen einer Kamera speichern (6.12., Mikes Auftrag).

    Pro Kamera persistiert (config.json) UND im laufenden Detektor
    nachgezogen — eine Änderung im Panel gilt sofort und überlebt den
    Neustart. Vorher gab es keinen Weg: Einstellungen lebten nur im
    RAM von YoloManager und waren beim nächsten Start weg.

    Teil-Payloads ok: nur die geschickten Felder ändern sich.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    payload = payload or {}
    known = ("conf", "classes", "cooldown_s", "auto_record",
             "trigger_classes", "ki_fps", "post_buffer_s")
    unknown = sorted(set(payload) - set(known))
    if unknown:
        raise HTTPException(400, f"Unbekannte Felder: {', '.join(unknown)}")
    # 1) YoloManager (RAM + laufender Detektor)
    yolo_mgr.set_config(cam_id, **payload)
    # 2) Kamera-Felder (→ config.json)
    # Key-Mapping payload → Camera-Feld. ACHTUNG Fallstrick (eigener
    # Live-Test hat ihn bewiesen): "ki_" + key ergibt für ki_fps
    # "ki_ki_fps" — das Feld existiert nicht, der Wert verschwindet
    # sang- und klanglos aus der config.json. Deshalb explizit.
    field_of = {
        "conf": "ki_conf",
        "classes": "ki_classes",
        "cooldown_s": "ki_cooldown_s",
        "auto_record": "ki_auto_record",
        "trigger_classes": "ki_trigger_classes",
        "ki_fps": "ki_fps",
        "post_buffer_s": "ki_post_buffer_s",
    }
    for key in known:
        if key not in payload:
            continue
        setattr(cam, field_of[key], payload[key])
    # 3) Persistieren
    save_config([camera_config(c) for c in manager.list_cameras()])
    return {"ok": True, "saved": sorted(payload.keys()),
            "config": ki_config_dict(yolo_mgr.configs.get(cam_id, {}))}


@app.post("/api/cameras/{cam_id}/ki/start")
async def ki_start(cam_id: str, payload: Optional[dict] = None):
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    if yolo_mgr.is_running(cam_id):
        return {"ok": True, "status": "already-running"}
    # Multi-KI-Limit: nur ablehnen wenn wir nicht eh schon laufen
    cap = yolo_mgr.capacity()
    if cap["free_slots"] <= 0:
        # Sauberes 429 statt stillem false — der Nutzer soll wissen, warum
        raise HTTPException(429, (
            f"KI-Limit erreicht ({cap['running']}/{cap['max_concurrent']} "
            f"laufen). Stoppe erst eine andere Kamera "
            f"oder erhöhe KI_MAX_CONCURRENT."))
    payload = payload or {}
    classes = payload.get("classes")
    tc = payload.get("trigger_classes")
    # ki_fps (16.11., Dauerbetrieb): Ziel-Framerate für den KI-Loop.
    # None/0/ungültig = altes Verhalten (jeder 5. Frame bei voller Quelle).
    raw_fps = payload.get("ki_fps")
    try:
        ki_fps = float(raw_fps) if raw_fps else None
    except (TypeError, ValueError):
        ki_fps = None
    if ki_fps is not None and not (0.1 <= ki_fps <= 30):
        raise HTTPException(400, "ki_fps muss zwischen 0.1 und 30 liegen")
    # 27.11.: Aufnahmelänge für Alarm-Aufnahmen (Post-Buffer, s).
    raw_pb = payload.get("post_buffer_s")
    try:
        post_buffer_s = float(raw_pb) if raw_pb else None
    except (TypeError, ValueError):
        post_buffer_s = None
    if post_buffer_s is not None and not (1 <= post_buffer_s <= 300):
        raise HTTPException(400, "post_buffer_s muss zwischen 1 und 300 liegen")
    # 27.11. (KI-Selbststopp-Fix): Die KI zieht den Substream — 2
    # stream1-Sessions kickt die Tapo. Die Vorschau bleibt auf stream1.
    await _await_proxy_ready(cam)
    ok = await yolo_mgr.start(cam_id, consumer_url(cam, background=True), {
        "conf": float(payload.get("conf", 0.4)),
        "classes": classes if isinstance(classes, list) else None,
        "cooldown_s": float(payload.get("cooldown_s", 5.0)),
        "auto_record": bool(payload.get("auto_record", False)),
        "trigger_classes": tc if isinstance(tc, list) else None,
        "ki_fps": ki_fps,
        "post_buffer_s": post_buffer_s,
        "rtsp_args": consumer_args(cam),
    })
    return {"ok": ok, "status": "running" if ok else "failed"}


@app.post("/api/cameras/{cam_id}/ki/stop")
async def ki_stop(cam_id: str):
    await yolo_mgr.stop(cam_id)
    return {"ok": True, "status": "stopped"}


@app.get("/api/cameras/{cam_id}/ki/status")
async def ki_cam_status(cam_id: str):
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    cfg = yolo_mgr.configs.get(cam_id, {})
    return {
        "id": cam_id,
        "running": yolo_mgr.is_running(cam_id),
        "event_count": yolo_mgr.event_count(cam_id),
        "config": ki_config_dict(cfg),
    }


@app.get("/api/ki/events")
async def ki_events(cam_id: Optional[str] = None, limit: int = 50):
    return {"events": yolo_mgr.recent_events(cam_id=cam_id, limit=limit)}


@app.get("/api/cameras/{cam_id}/ki/last")
async def ki_last(cam_id: str):
    """Letzte Erkennung aus dem KI-Loop (für Overlay-Polling).

    Kein eigenes FFmpeg nötig — der laufende KI-Loop liefert den Stand.
    404 wenn KI für diese Kamera nicht läuft oder noch nichts erkannt wurde.
    """
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    res = yolo_mgr.last_results.get(cam_id)
    if not res:
        raise HTTPException(404, "KI läuft nicht oder noch keine Erkennung")
    return res


@app.post("/api/cameras/{cam_id}/ki/detect")
async def ki_detect(cam_id: str, payload: Optional[dict] = None):
    """Einmal-Erkennung auf einem frischen Frame der Kamera."""
    cam = manager.get_camera(cam_id)
    if not cam:
        raise HTTPException(404, "Kamera nicht gefunden")
    if not (BASE_DIR.parent / "models" / "yolo11n_opset21.onnx").exists():
        raise HTTPException(503, "KI-Modell nicht vorhanden")

    payload = payload or {}
    import asyncio as _a
    import subprocess as _sp
    tmp = Path("/tmp") / f"ki_{cam_id}_{int(time.time())}.jpg"
    try:
        proc = await _a.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            *consumer_args(cam),
            "-i", consumer_url(cam, background=True),
            "-frames:v", "1", "-q:v", "3", str(tmp),
            stdout=_a.subprocess.DEVNULL, stderr=_a.subprocess.PIPE)
        await _a.wait_for(proc.wait(), timeout=20)
        if not tmp.exists() or tmp.stat().st_size < 100:
            raise HTTPException(503, "Frame konnte nicht erfasst werden")

        # Hilfsfunktion für den Thread-Pfad (17.11.): imread + Detector-Init
        # sind ebenfalls blockierend und gehören NICHT in den Event-Loop.
        def _load_and_prep():
            import cv2 as _cv2
            from camera.yolo_detect import YoloDetector
            frame = _cv2.imread(str(tmp))
            if frame is None:
                raise HTTPException(503, "Frame nicht lesbar")
            det = YoloDetector(
                str(BASE_DIR.parent / "models" / "yolo11n_opset21.onnx"),
                input_size=640,
                conf_threshold=float(payload.get("conf", 0.4)))
            return frame, det, payload.get("classes")

        # imread + YOLO-Inferenz im Thread (17.11., Code-Review): die
        # Inferenz dauert 200–300ms — synchron im Event-Loop riss für
        # diese Zeit alle anderen Requests (MJPEG-Frames, HLS, UI-Polling)
        # in einen Latenz-Spike.
        frame, det, classes = await asyncio.to_thread(_load_and_prep)
        dets, ms = await asyncio.to_thread(
            det.detect, frame,
            set(classes) if isinstance(classes, list) else None)
        return {
            "cam_id": cam_id,
            "inference_ms": round(ms, 1),
            "objects": [d.to_dict() for d in dets],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Erkennung fehlgeschlagen: {exc}")
    finally:
        tmp.unlink(missing_ok=True)


# ------------------------------------------------------------------ PTZ
# ONVIF-PTZ-Steuerung (für Kameras mit PTZ-fähigem ONVIF-Profil)
# ------------------------------------------------------------------

# Cache: cam_id -> (Controller, IP, Port)
_ptz_controllers: dict = {}


def _ptz_for_camera(cam_id: str) -> Optional[PtzController]:
    """Controller cachen oder neu bauen (inkl. IP aus RTSP-URL).

    Cache-Invalidierung (16.11.): an cam.cred_file gebaut? Dann bleibt er
    gültig. Auf der Legacy-.glynav.env gebaut? Auch ok. Aber: war die
    Credential-Datei beim Bau NICHT lesbar (Container-Recreate!), lief der
    Controller mit creds=None und blieb für immer kaputt (15.11.-Fund).
    Der Hash der gelösten Credentials im Cache-Key fängt das: andere Creds
    → neuer Controller.
    """
    cam = manager.get_camera(cam_id)
    if not cam:
        return None
    _u, _w = camera_credentials(cam)
    _sig = (_u or "", _w or "")
    cached = _ptz_controllers.get(cam_id)
    if cached:
        if cached[1] == _sig:
            return cached[0]
        # Credentials haben sich geändert → neu bauen
        _ptz_controllers.pop(cam_id, None)
    ip = parse_rtsp_url(cam.rtsp_url)
    if not ip:
        return None
    # Credentials: URL-Userinfo schlägt Dateien (bewusster Override), dann
    # die zentrale Lesepriorität camera_credentials() — pro-Kamera-Datei
    # vor Legacy-.glynav.env (16.11.).
    import re as _re
    m = _re.match(r"rtsp://([^:@/]+):([^@/]+)@", cam.rtsp_url)
    from camera.ptz import PtzCredentials
    if m:
        creds = PtzCredentials(m.group(1), m.group(2))
    elif _u and _w:
        creds = PtzCredentials(_u, _w)
    else:
        creds = None
    # ONVIF/PTZ-Port (26.11., Tapo .66): Default 8899, aber die Config
    # kann pro Kamera 'onvif_port' setzen (Tapo: 2020). Erkannt wird es
    # beim Adopt (Scan-Port wird mitgespeichert) oder manuell in
    # config.json. Ohne Feld: 8899 (Altbewährt, .59/.61).
    ptz_port = int(cam.onvif_port) if getattr(cam, "onvif_port", None) else 8899
    ctrl = PtzController(ip=ip, port=ptz_port, creds=creds)
    _ptz_controllers[cam_id] = (ctrl, _sig)
    return ctrl


@app.get("/api/cameras/{cam_id}/ptz/capabilities")
async def ptz_capabilities(cam_id: str):
    """PTZ-Fähigkeiten: unterstützt? Node, Presets, Home."""
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    ctrl = _ptz_for_camera(cam_id)
    # detect + nodes laufen im Thread (17.11.): synchrone urllib-Calls mit
    # 5–6s Timeout direkt im Event-Loop froren die ganze App ein (MJPEG,
    # HLS, alles) — genau das, was bei einer hängenden Kamera passiert.
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        return {"cam_id": cam_id, "supported": False,
                "reason": "kein ONVIF-PTZ erreichbar"}
    return {"cam_id": cam_id, "supported": True,
            **(await asyncio.to_thread(ctrl.nodes))}


@app.post("/api/cameras/{cam_id}/ptz/move")
async def ptz_move(cam_id: str, payload: dict):
    """Dauerbewegung: {pan, tilt, zoom} je -1..1; fehlend = 0."""
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    try:
        pan = float(payload.get("pan", 0))
        tilt = float(payload.get("tilt", 0))
        zoom = float(payload.get("zoom", 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "pan/tilt/zoom müssen Zahlen sein")
    ok = await asyncio.to_thread(ctrl.continuous_move, pan, tilt, zoom)
    return {"ok": ok}


@app.post("/api/cameras/{cam_id}/ptz/stop")
async def ptz_stop(cam_id: str, payload: Optional[dict] = None):
    payload = payload or {}
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    ok = await asyncio.to_thread(
        ctrl.stop,
        bool(payload.get("pan_tilt", True)),
        bool(payload.get("zoom", False)))
    return {"ok": ok}


@app.post("/api/cameras/{cam_id}/ptz/home")
async def ptz_home(cam_id: str):
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    return {"ok": await asyncio.to_thread(ctrl.go_home)}


@app.get("/api/cameras/{cam_id}/ptz/presets")
async def ptz_presets(cam_id: str):
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    return {"cam_id": cam_id, "presets": await asyncio.to_thread(ctrl.list_presets)}


@app.post("/api/cameras/{cam_id}/ptz/goto/{token}")
async def ptz_goto(cam_id: str, token: str):
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    return {"ok": await asyncio.to_thread(ctrl.goto_preset, token)}


@app.post("/api/cameras/{cam_id}/ptz/set-preset")
async def ptz_set_preset(cam_id: str, payload: dict):
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "name fehlt")
    ctrl = _ptz_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "PTZ nicht verfügbar")
    token = await asyncio.to_thread(ctrl.set_preset, name)
    if not token:
        raise HTTPException(502, "Kamera hat Preset nicht akzeptiert")
    return {"ok": True, "token": token, "name": name}


# ---------------------------------------------------------------------------
# ONVIF Imaging (27.11., A0-Mehrwert): Helligkeit/Kontrast/Sättigung/Schärfe.
# Eigener Controller + Cache (wie PTZ), eigener ONVIF-Port (Tapo 2020).
# ---------------------------------------------------------------------------
_imaging_controllers: dict = {}


def _imaging_for_camera(cam_id: str) -> Optional[ImagingController]:
    """ImagingController cachen (gleiche IP/Creds/Port-Logik wie PTZ)."""
    cam = manager.get_camera(cam_id)
    if not cam:
        return None
    _u, _w = camera_credentials(cam)
    _sig = (_u or "", _w or "")
    cached = _imaging_controllers.get(cam_id)
    if cached and cached[1] == _sig:
        return cached[0]
    ip = parse_rtsp_url(cam.rtsp_url)
    if not ip:
        return None
    import re as _re
    m = _re.match(r"rtsp://([^:@/]+):([^@/]+)@", cam.rtsp_url)
    if m:
        creds = ImagingCredentials(m.group(1), m.group(2))
    elif _u and _w:
        creds = ImagingCredentials(_u, _w)
    else:
        creds = None
    img_port = int(cam.onvif_port) if getattr(cam, "onvif_port", None) else 8899
    ctrl = ImagingController(ip=ip, port=img_port, creds=creds)
    _imaging_controllers[cam_id] = (ctrl, _sig)
    return ctrl


@app.get("/api/cameras/{cam_id}/imaging")
async def imaging_get(cam_id: str):
    """Aktuelle Bildparameter (Brightness/Contrast/...), falls die
    Kamera ONVIF-Imaging unterstützt."""
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    ctrl = _imaging_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        return {"cam_id": cam_id, "supported": False}
    return {"cam_id": cam_id, "supported": True,
            **(await asyncio.to_thread(ctrl.get_settings))}


@app.post("/api/cameras/{cam_id}/imaging")
async def imaging_set(cam_id: str, payload: dict):
    """Einen Bildparameter setzen: {field: 'Brightness', value: 0..100}."""
    if not manager.get_camera(cam_id):
        raise HTTPException(404, "Kamera nicht gefunden")
    ctrl = _imaging_for_camera(cam_id)
    if not ctrl or not await asyncio.to_thread(ctrl.detect):
        raise HTTPException(404, "Imaging nicht verfügbar")
    field = str(payload.get("field", ""))
    result = await asyncio.to_thread(ctrl.set_setting, field,
                                     payload.get("value"))
    if not result.get("ok"):
        raise HTTPException(400, result.get("reason", "Set fehlgeschlagen"))
    return result
