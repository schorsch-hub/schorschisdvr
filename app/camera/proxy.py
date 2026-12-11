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

import asyncio
import json
import logging
import os
import time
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
    """Blockierender API-Call — NUR im Thread/executor aufrufen."""
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        MMTX_API + path, data=body, method=method,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


async def _api_async(method: str, path: str, data: dict = None):
    """Nicht-blockierender Wrapper: urllib läuft im Thread-Pool.

    WICHTIG (11.12., Optimierung): `proxy_status()` wurde vom /api/cameras-
    Poll SYNCHRON im Event-Loop aufgerufen (pro Kamera 2 HTTP-Roundtrips).
    Mehrere Browser-Tabs stauten damit den Loop auf >100ms pro Poll.
    """
    return await asyncio.to_thread(_api, method, path, data)


# Kurzzeit-Cache für Statusabfragen (häufig: UI-Poll alle 5s × N Kameras).
# Die Werte ändern sich nur bei Pfad-Anlage/-Löschung oder Kamera-Neustart;
# 2 s Frische reicht für Badges locker und verhindert HTTP-Hämmern.
_STATUS_TTL_S = 2.0
_status_cache: dict = {}
_status_cached_at: float = 0.0


def _cache_put(status: dict) -> None:
    global _status_cached_at
    _status_cache.clear()
    _status_cache.update(status)
    _status_cached_at = time.time()


def _cache_fresh() -> bool:
    return (time.time() - _status_cached_at) < _STATUS_TTL_S


def invalidate_status_cache() -> None:
    """Cache verwerfen (nach Pfad-Add/Delete oder Kamera-Änderung)."""
    global _status_cached_at
    _status_cached_at = 0.0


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
    invalidate_status_cache()
    try:
        _api("POST", f"/v3/config/paths/add/{path}", cfg)
        logger.info("Proxy-Pfad gesetzt: %s → %s", path, source)
        return {"path": path, "state": "set"}
    except Exception as exc:
        logger.warning("Proxy-Pfad %s anlegen fehlgeschlagen: %s", path, exc)
        return {"path": path, "state": "error", "error": str(exc)[:160]}


def remove_proxy_path(cam_id: str) -> bool:
    path = proxy_path(cam_id)
    invalidate_status_cache()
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


async def proxy_status(cam_id: str) -> dict:
    """Proxy-Zustand (async, aus 2s-Cache).

    Cache enthält eine Momentaufnahme ALLER Pfade — ein Aufruf (UI-Poll)
    befüllt ihn für alle Kameras. Ohne den Cache kostete jede Kamera zwei
    HTTP-Requests, obwohl sich die Werte zwischen Polls kaum ändern.
    """
    if not _cache_fresh():
        try:
            cfg_all = await _api_async("GET", "/v3/config/paths/list")
            st_all = await _api_async("GET", "/v3/paths/list")
            combined = {}
            st_by_name = {p.get("name"): p for p in st_all.get("items", [])}
            for cfg in cfg_all.get("items", []):
                name = cfg.get("name", "")
                st = st_by_name.get(name, {})
                combined[name] = {
                    "path": name, "configured": True,
                    "ready": bool(st.get("ready")),
                    "on_demand": bool(cfg.get("sourceOnDemand")),
                    "source": cfg.get("source", ""),
                }
            _cache_put(combined)
        except Exception as exc:
            logger.debug("Proxy-Status-Sammelabruf fehlgeschlagen: %s", exc)
    entry = _status_cache.get(proxy_path(cam_id))
    # Kopie: die Status-Route ergänzt per-Kamera-Felder — der Cache
    # soll davon nicht verschmutzt werden.
    if entry:
        return dict(entry)
    return {"path": proxy_path(cam_id), "configured": False,
            "ready": False, "on_demand": False}


async def proxy_status_all(cam_ids: list) -> dict:
    """Proxy-Status für mehrere Kameras in einem Rutsch (async, gecacht).

    Ein UI-Poll (5s) braucht genau zwei MediaMTX-Calls für ALLE Kameras,
    nicht zwei pro Kamera. Nicht vorhandene Pfade fehlen im Ergebnis.
    """
    out = {}
    if not cam_ids:
        return out
    if not _cache_fresh():
        try:
            cfg_all = await _api_async("GET", "/v3/config/paths/list")
            st_all = await _api_async("GET", "/v3/paths/list")
            st_by_name = {p.get("name"): p for p in st_all.get("items", [])}
            combined = {}
            for cfg in cfg_all.get("items", []):
                name = cfg.get("name", "")
                st = st_by_name.get(name, {})
                combined[name] = {
                    "path": name, "configured": True,
                    "ready": bool(st.get("ready")),
                    "on_demand": bool(cfg.get("sourceOnDemand")),
                    "source": cfg.get("source", ""),
                }
            _cache_put(combined)
        except Exception as exc:
            logger.debug("Proxy-Status-Sammelabruf fehlgeschlagen: %s", exc)
    for cid in cam_ids:
        entry = _status_cache.get(proxy_path(cid))
        out[cid] = dict(entry) if entry else {
            "path": proxy_path(cid), "configured": False,
            "ready": False, "on_demand": False}
    return out


async def wait_ready(cam_id: str, timeout: float = 12.0, cam=None) -> bool:
    """Warten, bis der MediaMTX-Pfad einen Stream liefert (async, sub-ms).

    Regressionsschutz (11.12.): MediaMTX legt den Pfad sofort an, ist aber
    erst Sekunden später „ready". Ein Consumer (ffmpeg), der in dieser Lücke
    startet, bekommt einen 404 und beendet sich — genau das passierte nach
    einem Container-Neustart: KI-Loop und HLS starben sofort.
    """
    if cam is not None and getattr(cam, "proxy_enabled", None) is False:
        return True
    if not proxy_enabled():
        return True
    path = proxy_path(cam_id)
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        try:
            st = await _api_async("GET", f"/v3/paths/get/{path}")
            if st.get("ready"):
                return True
            # Einmal pro Wartezyklus debuggen — sonst ist im Log nicht zu
            # sehen, WARUM der Consumer startet, obwohl der Pfad on-demand
            # 'nicht bereit' ist.
            logger.debug("wait_ready %s: noch nicht bereit (%s)", path,
                         {k: st.get(k) for k in ("ready", "source", "tracks")})
            # Pfad existiert nicht (noch) — 404 kommt als HTTPError
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                logger.debug("wait_ready %s: HTTP %s", path, exc.code)
        except Exception as exc:
            # MediaMTX-API kurz weg? Bis zur Deadline weiter versuchen —
            # ein einmaliger Aussetzer soll den Consumer nicht abwürgen.
            logger.debug("wait_ready %s: %s", path, exc)
        if time.time() >= deadline:
            return False
        await asyncio.sleep(0.25)
