"""MediaMTX als zentraler Stream-Proxy (Mikes Architektur-Vorschlag, 11.12.).

Eine Kamera-Session pro Kamera: MediaMTX zieht den Kamera-Stream EINMAL
(On-Demand, nur solange Consumer lesen) und verteilt ihn an alle
Consumer (KI/Motion/Snapshot/Rolling/Alarm/Live-View). Damit endet das
RTSP-Session-Gedränge bei ein-Session-Kameras (Garten .252, Tapo .66).

Design-Entscheidungen:
- Eigener Pfad pro Kamera in MediaMTX (v1.12.3 kennt keinen Catch-All).
- Pfad-Lifecycle über die API (v3/config/paths/add|delete) — analog
  webrtc.py, kein Config-Edit + MediaMTX-Neustart.
- Quelle permanent (Default): eine dauerhafte Kamera-Session pro
  Kamera, sonst wäre bei Live-View-Wechsel/KI-Start immer eine
  Start-Latenz (verifiziert: On-Demand brauchte beim ersten Zugriff
  >14 s, Consumer brechen in der Zwischenzeit ab). Optional kann
  PROXY_ON_DEMAND für Standby-Betrieb eingeschaltet werden.
- Pro-Kamera-Schalter proxy_enabled (None = globaler Default):
  False entfernt den MediaMTX-Pfad, Consumer laufen direkt (1:1 wie
  vor Stufe 2). Persistiert in config.json + Config-Export.
- Transport: MediaMTX-Quelle = rtsp://<kamera-ip>/... mit Query-Creds
  ODER Userinfo (rtsp_url_with_creds); die App-Consumer lesen von
  rtsp://127.0.0.1:8554/cam_<id> (lokal, TCP, keine Kamera-Credentials
  im Consumer).
- Weicher Fallback: Ist der Proxy global (DVR_PROXY=off) oder der
  Pfad nicht konfiguriert, ruft der Consumer die Direkt-URL auf.
- Versehentliche Source-Rekursion (11.12.): proxy_source_url() und
  resolve_background_url(cam, use_proxy=False) erzwingen die DIREKTE
  Kamera-Quelle. Sonst könnte ein bereits geschriebener Consumer-Pfad
  sich selbst als Quelle setzen (Self-Loop; beim ersten Entwurf
  passiert und durch Registry-Patch entkoppelt).
"""

import json
import logging
import os
import urllib.error
import urllib.request

from camera.rtsp import rtsp_url_with_creds

logger = logging.getLogger("proxy")

MMTX_API = "http://127.0.0.1:9997"
MMTX_RTSP = "rtsp://127.0.0.1:8554"
# Kamera-Anbindung: permanent (Default). Mikes Ziel ist EIN guter Stream
# pro Kamera durch MediaMTX, dauerhaft verfügbar (keine Startlatenz bei
# ersten Consumer). On-Demand wurde am 11.12. live vermessen: bei
# Substream/RTSP-Umweg dauerte der erste Zugriff >14 s und Consumer
# brachen ab. Falls eine Kamera wirklich nur bei Bedarf geholt werden
# soll (Standby-Betrieb), kann das hier auf True gestellt werden.
PROXY_ON_DEMAND = False


def proxy_enabled() -> bool:
    """Globaler Schalter (Env DVR_PROXY). Default an — aber nur aktiv,
    wenn MediaMTX auch erreichbar ist (Auto-Fallback auf Direkt-Stream)."""
    return os.environ.get("DVR_PROXY", "on").lower() not in (
        "0", "off", "false", "no")


def proxy_path(cam_id: str) -> str:
    """MediaMTX-Pfadname für eine Kamera (eindeutig, ohne Sonderzeichen)."""
    safe = "".join(ch if ch.isalnum() or ch in "_-" else "_"
                   for ch in str(cam_id))
    return f"cam_{safe}"


def _api(method: str, path: str, data: dict = None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        MMTX_API + path, data=body, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def proxy_available() -> bool:
    """MediaMTX-API erreichbar? (Kamera-unabhängig, kurz gehalten.)"""
    if not proxy_enabled():
        return False
    try:
        _api("GET", "/v3/config/global/get")
        return True
    except Exception:
        return False


# Quelle für die Proxy-Quelle (Kamera-URL). app.py hängt hier die
# Auflösung ein (Haupt- oder Hintergrundstream inkl. Credentials + Token).
# Default: Hauptstream mit Credentials.
def proxy_source_url(cam) -> str:
    return rtsp_url_with_creds(cam)


def _source_for(cam) -> str:
    """Kamera-URL, die MediaMTX zieht (mit Credentials)."""
    return proxy_source_url(cam)


def _proxy_path_configured(cam_id: str) -> bool:
    if not proxy_enabled():
        return False
    try:
        st = _api("GET", f"/v3/config/paths/get/{proxy_path(cam_id)}")
        return bool(st.get("source"))
    except Exception:
        return False


def consumer_rtsp_url(cam, fallback: str) -> str:
    """Consumer-URL: im Proxy-Modus LOKAL (kein Kamera-Zugriff),
    sonst der von der App übergebene Fallback (Direkt-Kamera-URL)."""
    if getattr(cam, "proxy_enabled", None) is False:
        return fallback
    if _proxy_path_configured(cam.id):
        return f"{MMTX_RTSP}/{proxy_path(cam.id)}"
    return fallback


def consumer_rtsp_args(cam, fallback_args: list) -> list:
    """ffmpeg-Transport-Argumente für den Consumer-Aufruf.

    Im Proxy-Modus IMMER tcp (lokaler MediaMTX-RTSP-Server). Die
    Kamera-Transportwahl (z. B. UDP bei der .61) betrifft nur die
    MediaMTX-zu-Kamera-Verbindung, nicht den lokalen Consumer."""
    if getattr(cam, "proxy_enabled", None) is False:
        return fallback_args
    if _proxy_path_configured(cam.id):
        return ["-rtsp_transport", "tcp"]
    return fallback_args


def ensure_proxy_path(cam) -> dict:
    """Pfad für Kamera anlegen/auf Punkt bringen (idempotent).

    Existiert er schon mit anderer Quelle (z. B. nach Kamera-URL-Wechsel,
    Token-Refresh oder Transportwechsel), wird er aktualisiert."""
    path = proxy_path(cam.id)
    source = _source_for(cam)
    cfg = {
        "source": source,
        "sourceOnDemand": PROXY_ON_DEMAND,
    }
    try:
        existing = _api("GET", f"/v3/config/paths/get/{path}")
        if existing.get("source") == source \
                and bool(existing.get("sourceOnDemand")) == PROXY_ON_DEMAND:
            return {"path": path, "state": "unchanged"}
        _api("DELETE", f"/v3/config/paths/delete/{path}")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            logger.warning("Proxy-Pfad %s prüfen: HTTP %s", path, exc.code)
    except Exception as exc:
        logger.warning("Proxy-Pfad %s prüfen: %s", path, exc)
    try:
        _api("POST", f"/v3/config/paths/add/{path}", cfg)
        logger.info("Proxy-Pfad gesetzt: %s → %s", path, source)
        return {"path": path, "state": "set"}
    except Exception as exc:
        logger.warning("Proxy-Pfad %s anlegen fehlgeschlagen: %s", path, exc)
        return {"path": path, "state": "error", "error": str(exc)[:160]}


def remove_proxy_path(cam_id: str) -> bool:
    path = proxy_path(cam_id)
    try:
        _api("DELETE", f"/v3/config/paths/delete/{path}")
        logger.info("Proxy-Pfad entfernt: %s", path)
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return True
        logger.warning("Proxy-Pfad %s löschen: HTTP %s", path, exc.code)
    except Exception as exc:
        logger.warning("Proxy-Pfad %s löschen: %s", path, exc)
    return False


def proxy_ready(cam_id: str) -> bool:
    """Ist die Kamera-Verbindung (Session) gerade aktiv?"""
    path = proxy_path(cam_id)
    try:
        st = _api("GET", f"/v3/paths/get/{path}")
        return bool(st.get("ready"))
    except Exception:
        return False


def proxy_rtsp_url(cam_id: str) -> str:
    """Lokale Consumer-URL (kein Kamera-Zugriff!) für ffmpeg-Konsumenten."""
    return f"{MMTX_RTSP}/{proxy_path(cam_id)}"


def proxy_status(cam_id: str) -> dict:
    path = proxy_path(cam_id)
    try:
        cfg = _api("GET", f"/v3/config/paths/get/{path}")
        st = _api("GET", f"/v3/paths/get/{path}")
        return {"path": path, "configured": True,
                "ready": bool(st.get("ready")),
                "on_demand": bool(cfg.get("sourceOnDemand")),
                "source": cfg.get("source", "")}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"path": path, "configured": False,
                    "ready": False, "on_demand": False}
        return {"path": path, "configured": False,
                "ready": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"path": path, "configured": False,
                "ready": False, "error": str(exc)[:120]}
