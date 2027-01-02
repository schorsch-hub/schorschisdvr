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
import subprocess
import logging
import os
import time
import urllib.error
import urllib.request

from camera.rtsp import rtsp_url_with_creds

logger = logging.getLogger("proxy")

# Ports konfigurierbar (12.12.): erlaubt eine zweite Instanz auf derselben
# Box (Fresh-Install-Test) und eigene Ports auf anderen Hosts.
MMTX_API_PORT = os.environ.get("DVR_MMTX_API_PORT", "9997")
MMTX_RTSP_PORT = os.environ.get("DVR_MMTX_RTSP_PORT", "8554")
MMTX_API = f"http://127.0.0.1:{MMTX_API_PORT}"
MMTX_RTSP = f"rtsp://127.0.0.1:{MMTX_RTSP_PORT}"
# Kamera-Anbindung: permanent (Default). Mikes Ziel ist EIN guter Stream
# pro Kamera durch MediaMTX, dauerhaft verfügbar (keine Startlatenz bei
# ersten Consumer). On-Demand wurde am 11.12. live vermessen: bei
# Substream/RTSP-Umweg dauerte der erste Zugriff >14 s und Consumer
# brachen ab. Falls eine Kamera wirklich nur bei Bedarf geholt werden
# soll (Standby-Betrieb), kann das hier auf True gestellt werden.
PROXY_ON_DEMAND = False
# Transport, den MediaMTX für die KAMERA-Verbindung nutzt (default automatic).
PROXY_RTSP_TRANSPORT = os.environ.get("DVR_PROXY_RTSP_TRANSPORT", "automatic")
# Per-Kamera-Überschreibung: "id=tcp,id2=udp" (12.12., aus der Live-Abnahme).
# Hintergrund: ffprobe öffnet die .55 über TCP problemlos, MediaMTX bekommt
# mit 'automatic' aber 'unexpected interleaved frame'. Mit explizitem tcp
# ist der Pfad sofort ready — live bewiesen.
def _parse_transport_map(raw: str) -> dict:
    out: dict = {}
    for teil in (raw or "").split(","):
        if "=" in teil:
            k, v = teil.split("=", 1)
            k, v = k.strip(), v.strip().lower()
            if k and v in ("automatic", "tcp", "udp"):
                out[k] = v
    return out


PROXY_TRANSPORT_MAP = _parse_transport_map(
    os.environ.get("DVR_PROXY_CAM_TRANSPORT", ""))


def transport_for(cam_id: str) -> str:
    """Transport für MediaMTX (per-Kamera-Überschreibung vor global)."""
    return PROXY_TRANSPORT_MAP.get(str(cam_id), PROXY_RTSP_TRANSPORT)


# Kameras, deren Kamera-Server die RTP-Ports NICHT im SDP aushandelt
# ("server ports have not been provided. Use AnyPortEnable"): MediaMTX holt
# dann keine Frames, der Pfad steht als ready, bleibt aber stumm
# (12.12., Garten-.252: 0 Frames, nur "decode errors"). Format "id1,id2"
# oder "id1=tcp" (Transport optional, Default = normaler Transport).
def _parse_anyport_map(raw: str) -> dict:
    out: dict = {}
    for teil in (raw or "").split(","):
        teil = teil.strip()
        if not teil:
            continue
        if "=" in teil:
            k, v = teil.split("=", 1)
            k, v = k.strip(), v.strip().lower()
        else:
            k, v = teil, PROXY_RTSP_TRANSPORT
        if k and v in ("automatic", "tcp", "udp"):
            out[k] = v
    return out


ANYPORT_MAP = _parse_anyport_map(
    os.environ.get("DVR_PROXY_ANYPORT_CAMS", ""))


def use_anyport(cam_id: str) -> bool:
    """Braucht diese Kamera rtspAnyPort? (MediaMTX-seitig)"""
    return str(cam_id) in ANYPORT_MAP


def transport_for_anyport(cam_id: str) -> str:
    """Transport, ggf. aus der AnyPort-Liste überschrieben."""
    return ANYPORT_MAP.get(str(cam_id), transport_for(cam_id))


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


# Audio über den Proxy (14.12., Mikes Wunsch): welche Audio-Codes liefert
# MediaMTX sauber durch? G711 (ulaw/alaw) wurde live verifiziert
# (.55: 10 s → 960 KB PCM s16le, fehlerfrei). AAC (z. B. .61, 8 kHz)
# taucht zwar als Track auf, bleibt aber für RTSP-Leser stumm (0 Bytes —
# schon 12.12. gemessen, 14.12. erneut bestätigt). Deshalb: nur die
# bewährten PCM/Telefon-Codes gelten als "Proxy-tauglich"; alles andere
# läuft direkt von der Kamera (Altbefehl, bekannt stabil).
PROXY_SAFE_AUDIO = {"G711", "L16", "PCMU", "PCMA"}
_VIDEO_CODECS = {"H264", "HEVC", "MPEG-4 Video", "VP8", "VP9"}

# Kurzzeit-Cache: Track-Liste ändert sich nur bei Pfad-/Kamerawechsel,
# 10 s reichen für Audio-Starts locker (verhindert API-Hämmern).
_AUDIO_TRACK_TTL_S = 10.0
_audio_track_cache: dict = {}


def path_has_usable_audio(cam_id: str) -> bool:
    """Liefert der Proxy-Pfad der Kamera einen durch MediaMTX sauber
    passierbaren Audio-Track? (Blocking — nur im Thread/Executor!

    Fail-safe: API-Fehler/unklar → False → Audio läuft direkt von der
    Kamera (Altbefehl). Der No-Data-Fallback in audio_ws.py fängt auch
    Überraschungen ab, die der Track-Check nicht sieht."""
    if not proxy_enabled():
        return False
    now = time.time()
    hit = _audio_track_cache.get(str(cam_id))
    if hit and now - hit[0] < _AUDIO_TRACK_TTL_S:
        return hit[1]
    has = False
    try:
        data = _api("GET", "/v3/paths/list")
        for item in data.get("items", []):
            if item.get("name") != proxy_path(cam_id):
                continue
            tracks = item.get("tracks") or []
            if isinstance(tracks, list) and tracks:
                audio_tracks = [t for t in tracks if t not in _VIDEO_CODECS]
                has = bool(audio_tracks) and \
                    any(t in PROXY_SAFE_AUDIO for t in audio_tracks)
            break
    except Exception:
        has = False
    _audio_track_cache[str(cam_id)] = (now, has)
    return has


def invalidate_audio_track_cache(cam_id: str = None) -> None:
    """Track-Cache leeren (nach Pfad-Add/Delete oder MediaMTX-Neustart)."""
    if cam_id is None:
        _audio_track_cache.clear()
    else:
        _audio_track_cache.pop(str(cam_id), None)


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


def audio_source_url(cam, fallback: str) -> str:
    """Audio-URL: ZENTRAL-PROXY, wenn der Pfad einen durch MediaMTX
    sauber passierbaren Audio-Track liefert (G711 & Co. — live
    verifiziert 14.12.), sonst der Fallback (Direkt-Kamera-URL).

    Damit nutzt der Ton — wie das Bild — die eine MediaMTX-Session
    pro Kamera statt einer zweiten parallelen Kameraverbindung.
    AAC-Quellen (`.61`) bleiben direkt, weil MediaMTX deren Track
    für RTSP-Leser stumm macht (0 Bytes)."""
    if getattr(cam, "proxy_enabled", None) is False:
        return fallback
    if _proxy_path_configured(cam.id) and \
            path_has_usable_audio(cam.id):
        return f"{MMTX_RTSP}/{proxy_path(cam.id)}"
    return fallback


# Kameras, deren Quelle über einen lokalen ffmpeg-Relay läuft (statt dass
# MediaMTX direkt zieht). Grund: kaputtes SDP, das MediaMTX strikt ablehnt.
RELAY_CAMS = {x.strip()
              for x in os.environ.get("DVR_PROXY_RELAY_CAMS", "").split(",")
              if x.strip()}

# Transcode-Kameras (31.12.): ffmpeg-Relay mit H265→H264-Wandlung statt
# Stream-Copy. Für Kameras, deren HEVC-Stream über MediaMTX Decode-Fehler
# macht bzw. consumers mit HEVC-Problemen laufen (XM535/.252: "2 decode
# errors"/Min + verlorene Referenzframes → Bildmüll). MediaMTX selbst kann
# nicht transkodieren — das Relay übernimmt. Format:
#   DVR_PROXY_TRANSCODE_CAMS = "cam_id[/preset[:scale]]" (kommagetrennt)
#   z. B. "onvif_192_168_100_252/veryfast:1280" — Preset + Zielbreite.
#   scale (02.01.): Zielbreite in px (Höhe proportional, -2 für gerade
#   Höhe). 0/leer = keine Skalierung (volle Quelle). Der 2304×2592-
#   Hauptstream der .252 kostet auf 4 Kernen ~1 Kern Vollast — 1280px
#   senkt das um ~70-80 %.
TRANSCODE_CAMS: dict = {}
TRANSCODE_SCALE: dict = {}
for _entry in os.environ.get("DVR_PROXY_TRANSCODE_CAMS", "").split(","):
    _entry = _entry.strip()
    if not _entry:
        continue
    _parts = _entry.split("/")
    _cid = _parts[0].strip()
    if not _cid:
        continue
    _preset = "veryfast"
    _scale = 0
    if len(_parts) > 1 and _parts[1].strip():
        # "H264" als ersten Teil tolerieren (Menschen schreiben das oft)
        _second = _parts[1].strip() if _parts[1].strip().upper() != "H264" \
            else (_parts[2].strip() if len(_parts) > 2 and _parts[2].strip() else "")
        if _second:
            # "preset[:scale]" — z. B. "veryfast:1280"
            _sp = _second.split(":")
            _preset = _sp[0].strip() or "veryfast"
            if len(_sp) > 1 and _sp[1].strip().isdigit():
                _scale = int(_sp[1].strip())
    TRANSCODE_CAMS[_cid] = _preset
    TRANSCODE_SCALE[_cid] = _scale


def needs_transcode(cam_id: str) -> bool:
    """Soll die Quelle transkodiert (H265→H264) werden? (31.12.)"""
    return proxy_enabled() and str(cam_id) in TRANSCODE_CAMS


def needs_relay(cam_id: str) -> bool:
    """Muss die Quelle über ffmpeg umgeleitet werden? (SDP-Rettung
    oder Transcode — beides läuft über dasselbe Relay-ffmpeg.)"""
    return proxy_enabled() and (str(cam_id) in RELAY_CAMS
                                or str(cam_id) in TRANSCODE_CAMS)


def internal_relay_url(cam_id: str) -> str:
    """Lokaler Pfad, in den ffmpeg-Rely für diese Kamera schiebt."""
    return f"rtsp://127.0.0.1:8554/relay_{proxy_path(cam_id)}"


def ensure_proxy_path(cam) -> dict:
    """Pfad für Kamera anlegen/auf Punkt bringen (idempotent).

    Existiert er schon mit anderer Quelle (z. B. nach Kamera-URL-Wechsel,
    Token-Refresh oder Transportwechsel), wird er aktualisiert."""
    path = proxy_path(cam.id)
    source = _source_for(cam)
    cfg = {
        "source": source,
        "sourceOnDemand": PROXY_ON_DEMAND,
        # Kamera-transport an MediaMTX durchreichen (11.12.): manche Quellen
        # liefern nur über einen der beiden Transporte einen validen SDP
        # (ffprobe tcp ok ≠ MediaMTX tcp ok). Konfigurierbar per Env
        # DVR_PROXY_RTSP_TRANSPORT bzw. DVR_PROXY_CAM_TRANSPORT (id=tcp).
        "rtspTransport": transport_for_anyport(cam.id),
        # rtspAnyPort (12.12.): MediaMTX handelt den RTP-Port selbst aus, wenn
        # die Kamera ihn nicht im SDP nennt (Garten-.252, "server ports have
        # not been provided"). Ohne das: Pfad ready, aber 0 Frames.
        "rtspAnyPort": use_anyport(cam.id),
        # Quelle über einen zweiten Weg holen (12.12., Hikvision .59):
        # deren SDP wirbt einen AAC-Track aus, dessen config-Bytes leer
        # sind → MediaMTX lehnt die ganze Pfad-Konfiguration ab ("invalid
        # AAC config"), ffmpeg/fprobe dagegen ignorieren es. ffmpeg wandelt
        # daher in einen Roh-RTSP-Strom (nur kopierbarer Video-Track) um und
        # schiebt ihn in einen lokalen Pfad; MediaMTX zieht diesen.
        # (Eine Quelle, ein Satz Transport-Args — Duplikat hier war ein
        # Tippfehler beim Einbau, Python nahm still den letzten Wert.)
    }
    if needs_relay(cam.id):
        cfg["source"] = internal_relay_url(cam.id)
    try:
        existing = _api("GET", f"/v3/config/paths/get/{path}")
        # ACHTUNG: MediaMTX meldet rtspTransport immer zurück (auch bei
        # 'automatic') — ein Vergleich würde endlose Delete/Add-Zyklen
        # auslösen. Deshalb nur Quelle + On-Demand als Änderungssignal.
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


# ----------------------------------------------------------------------
# Quellen-Relay (12.12.): Rettung für Kameras mit SDP, das MediaMTX strikt
# ablehnt (Hikvision .59: AAC-Track mit leeren config-Bytes → "invalid AAC
# config", ganzer Pfad scheitert). ffmpeg ist toleranter: es liest die
# Kamera, verwirft den kaputten Audio-Track und publiziert einen sauberen
# Video-Strom in einen lokalen MediaMTX-Pfad. MediaMTX zieht dann diesen.
#
# Bewusst KEIN Parallel-Encoding: -c:v copy = kein CPU-Aufwand für das Bild.
# ----------------------------------------------------------------------

_relays: dict = {}
_relay_backoff_until: dict = {}
RELAY_BACKOFF_S = 15.0
_FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")


def _relay_cmd(cam) -> list:
    transport = transport_for(cam.id)
    args = [] if transport == "automatic" else ["-rtsp_transport", transport]
    # Transcode (31.12.): H265→H264 via libx264 statt Stream-Copy.
    # Für HEVC-Quellen, deren Stream über MediaMTX/consumers problems macht.
    # preset veryfast + baseline-tauglich, CRF 26 ≈ visuell verlustfrei bei
    # deutlich niedrigerer Last als copy+Re-Encode in jedem Consumer.
    if needs_transcode(cam.id):
        preset = TRANSCODE_CAMS.get(str(cam.id), "veryfast")
        vcodec = ["-c:v", "libx264", "-preset", preset,
                  "-crf", "26", "-g", "50", "-pix_fmt", "yuv420p"]
        # Skalierung (02.01.): Riesige Hauptstreams (z. B. .252: 2304×2592)
        # kosten auf kleinen Boxen ~1 Kern Vollast im Transcode. Zielbreite
        # in px setzen → Höhe proportional (-2 = gerade). 0/leer = ohne Skalierung (Original)
        _scale = TRANSCODE_SCALE.get(str(cam.id), 0)
        if _scale > 0:
            vcodec = ["-vf", f"scale={_scale}:-2", *vcodec]
        # Audio (02.01.): Video wird transkodiert, aber Audio durchgereicht
        # (copy) — die Kamera liefert G711, das MediaMTX sauber passt.
        # Vorher gab's -an → kein Ton über den Proxy-Pfad.
        acodec = ["-map", "0:a:0?", "-c:a", "copy"]
    else:
        # Nur der video-Track, kopiert (kein Re-Encode), saubere Zeitbasis.
        vcodec = ["-map", "0:v:0", "-c:v", "copy"]
        acodec = ["-an"]
    return [
        _FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt+igndts",
        *args, "-i", _source_for(cam),
        *(["-map", "0:v:0"] if needs_transcode(cam.id) else []),
        *vcodec,
        *acodec,
        "-f", "rtsp", "-rtsp_transport", "tcp",
        internal_relay_url(cam.id),
    ]


def relay_running(cam_id: str) -> bool:
    proc = _relays.get(cam_id)
    return bool(proc and proc.poll() is None)


def _ensure_relay_path(cam_id: str) -> bool:
    """Publisher-Pfad für das Relay in MediaMTX anlegen (API, idempotent).

    Wichtig (12.12.): ein Prefix-Eintrag in mediamtx.yml (relay_cam_) greift
    NICHT — MediaMTX matcht Pfade exakt. Ohne diesen Pfad antwortet es dem
    Relay-ffmpeg mit '400 Bad Request' (rc=8), genau die Falle vom 24.11.
    """
    name = f"relay_{proxy_path(cam_id)}"
    try:
        existing = _api("GET", f"/v3/config/paths/get/{name}")
        if existing.get("source") == "publisher":
            return True
        return False
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            logger.warning("Relay-Pfad %s prüfen: HTTP %s", name, exc.code)
    except Exception as exc:
        logger.warning("Relay-Pfad %s prüfen: %s", name, exc)
    try:
        _api("POST", f"/v3/config/paths/add/{name}",
             {"source": "publisher", "sourceOnDemand": False})
        invalidate_status_cache()
        logger.info("Relay-Pfad gesetzt: %s (publisher)", name)
        return True
    except Exception as exc:
        logger.warning("Relay-Pfad %s anlegen fehlgeschlagen: %s", name, exc)
        return False


def start_relay(cam) -> None:
    """Relay-ffmpeg für eine Kamera starten (idempotent, mit Backoff)."""
    if not needs_relay(cam.id) or relay_running(cam.id):
        return
    if not _ensure_relay_path(cam.id):
        _relay_backoff_until[cam.id] = time.time() + RELAY_BACKOFF_S
        return
    if time.time() < _relay_backoff_until.get(cam.id, 0.0):
        return
    try:
        proc = subprocess.Popen(
            _relay_cmd(cam),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception as exc:
        logger.warning("Relay-Start %s fehlgeschlagen: %s", cam.id, exc)
        _relay_backoff_until[cam.id] = time.time() + RELAY_BACKOFF_S
        return
    _relays[cam.id] = proc
    mode = (f"Transcode H264/{TRANSCODE_CAMS.get(str(cam.id), 'veryfast')}"
            if needs_transcode(cam.id) else "Video-copy")
    logger.info("Relay gestartet: %s (%s → %s)",
                cam.id, mode, internal_relay_url(cam.id))


def stop_relay(cam_id: str) -> None:
    try:
        _api("DELETE", f"/v3/config/paths/delete/relay_{proxy_path(cam_id)}")
    except Exception:
        pass
    proc = _relays.pop(cam_id, None)
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    _relay_backoff_until.pop(cam_id, None)


def relay_health(cam_id: str) -> str:
    """running | backoff | off"""
    if not needs_relay(cam_id):
        return "off"
    if relay_running(cam_id):
        return "running"
    return "backoff" if _relay_backoff_until.get(cam_id, 0) > time.time() else "off"


def sync_relays(cameras) -> dict:
    """Relays an die Kamera-Liste anpassen (start/stop), Status zurück."""
    wanted = {c.id: c for c in cameras if needs_relay(c.id)}
    for cid in list(_relays):
        if cid not in wanted:
            stop_relay(cid)
    out = {}
    for cid, cam in wanted.items():
        guard_register(cam)
        start_relay(cam)
        out[cid] = relay_health(cid)
    for cam in cameras:
        out.setdefault(cam.id, relay_health(cam.id))
    return out


# ---------------------------------------------------------------- Relay-Wache
# Wiedereinstieg für abgestürzte Relay-Prozesse (12.12., Live-Befund
# Homelab): `sync_relays` lief nur EINMAL beim App-Start. Starb der
# Relay-ffmpeg danach (oder scheiterte der Start beim Bootstrap, weil
# MediaMTX noch nicht bereit war), blieb der Pfad für immer stumm — die
# Kamera zeigt „Proxy nicht bereit", ohne dass irgendwas neu startet.
# Diese Schleife prüft alle 20 s und startet neu (Backoff steckt bereits
# in start_relay, hier wird sie nicht umgangen).
RELAY_GUARD_S = 20.0
# Relay-Prozess LÄUFT, aber der MediaMTX-Pfad liefert nicht (stolpern/EOF-
# nach dem Peer-Trennung, RTSP-Session ohne Daten). Live-Fund 13.12.: Das
# .59-Relay lief 6,5 Stunden am Stück, während MediaMTX die Publish-Session
# schon um 20:01 als "not in use" zerstört hatte — der Wache sah nur
# poll() != None und blieb stumm. Nach N Minuten ohne ready-Pfad → Neustart.
RELAY_STUCK_MIN = 5.0

_guard_cams: dict = {}          # cam_id -> Camera-Objekt (für Neustart)
_guard_task = None


def guard_register(cam) -> None:
    """Kamera für die Wache merken (aus proxy_sync_camera/sync_relays)."""
    if needs_relay(cam.id):
        _guard_cams[cam.id] = cam


def guard_unregister(cam_id: str) -> None:
    _guard_cams.pop(cam_id, None)


async def _guard_loop() -> None:
    stuck_since: dict = {}
    while True:
        try:
            for cid in list(_guard_cams):
                # 1) Prozess tot → neu starten.
                if not relay_running(cid):
                    stuck_since.pop(cid, None)
                    start_relay(_guard_cams[cid])
                    if relay_running(cid):
                        logger.info("Relay-Wache: %s neu gestartet", cid)
                    continue
                # 2) Prozess lebt, aber Pfad liefert nicht → Stuck.
                path = f"relay_{proxy_path(cid)}"
                try:
                    st = await _api_async("GET", f"/v3/paths/list")
                    entry = next(
                        (p for p in st.get("items", [])
                         if p.get("name") == path), {})
                    ready = bool(entry.get("ready"))
                except Exception as exc:
                    logger.debug("Relay-Wache %s: Status-Call: %s", cid, exc)
                    continue
                if ready:
                    stuck_since.pop(cid, None)
                else:
                    since = stuck_since.setdefault(cid, time.time())
                    if time.time() - since >= RELAY_STUCK_MIN * 60:
                        logger.warning(
                            "Relay-Wache: %s hängt (%.0f min ohne Daten) — Restart",
                            cid, (time.time() - since) / 60)
                        stuck_since.pop(cid)
                        stop_relay(cid)
                        start_relay(_guard_cams[cid])
        except Exception as exc:
            logger.warning("Relay-Wache: %s", exc)
        await asyncio.sleep(RELAY_GUARD_S)


def guard_start() -> None:
    """Wache starten (idempotent) — APP ruft das im Lifespan auf.

    Startet zwei Loops: Relay-Wache + Pfad-Recovery (13.12.).
    """
    global _guard_task, _recovery_task
    if _guard_task is None or _guard_task.done():
        _guard_task = asyncio.create_task(_guard_loop())
        logger.info("Relay-Wache gestartet (alle %ss)", int(RELAY_GUARD_S))
    if _recovery_task is None or _recovery_task.done():
        _recovery_task = asyncio.create_task(_recovery_loop())
        logger.info("Pfad-Recovery gestartet (alle %ss)", int(RECOVERY_CHECK_S))


def guard_stop() -> None:
    global _guard_task, _recovery_task
    for t in ("_guard_task", "_recovery_task"):
        task = globals().get(t)
        if task and not task.done():
            task.cancel()
    _guard_task = None
    _recovery_task = None


# ---------------------------------------------------------------- Pfad-Recovery
# Live-Befund 13.12. (Mikes SRT-Tests): MediaMTX-Neustarts/Config-Reloads
# ballern die RUNTIME-Kamera-Pfade (cam_*, relay_cam_*), weil die nur im
# Mediamtx-Speicher leben (nicht in mediamtx.yml). Baut die App die Pfade
# nur beim eigenen Start an, laufen die Kameras danach "direkt" bzw.
# Relay-stumm — und bei einem Start-Race (App vor Mediamtx hoch: "Connection
# refused") bleiben die Pfade für immer weg. Diese Wache merkt sich alle
# proxy-fähigen Kameras und legt nach einem Mediamtx-Ausfall die Pfade
# wieder an.
RECOVERY_CHECK_S = 30.0   # Intervall des MediaMTX-Ausfall-Checks
RECOVERY_DOWN_S = 15.0    # erst nach so langer Ausfallzeit wird neu angelegt

_recovery_cams: dict = {}
_recovery_down_since: float = 0.0
_recovery_task = None


def recovery_register(cam) -> None:
    """Kamera für die Pfad-Recovery merken (aus proxy_sync_camera)."""
    if getattr(cam, "proxy_enabled", None) is False:
        _recovery_cams.pop(cam.id, None)
    else:
        _recovery_cams[cam.id] = cam


def recovery_unregister(cam_id: str) -> None:
    _recovery_cams.pop(cam_id, None)


async def _recovery_loop() -> None:
    global _recovery_down_since
    while True:
        try:
            ok = await asyncio.to_thread(proxy_available)
            if not ok:
                if _recovery_down_since == 0.0:
                    _recovery_down_since = time.time()
            elif _recovery_down_since:
                down_for = time.time() - _recovery_down_since
                _recovery_down_since = 0.0
                if down_for >= RECOVERY_DOWN_S and _recovery_cams:
                    logger.warning(
                        "Pfad-Recovery: MediaMTX zurück nach %.0f s — %d "
                        "Pfade neu anlegen",
                        down_for, len(_recovery_cams))
                    for cid in list(_recovery_cams):
                        cam = _recovery_cams[cid]
                        try:
                            await asyncio.to_thread(ensure_proxy_path, cam)
                        except Exception as exc:
                            logger.warning("Pfad-Recovery %s: %s", cid, exc)
                        if needs_relay(cid):
                            try:
                                await asyncio.to_thread(
                                    _ensure_relay_path, cid)
                            except Exception as exc:
                                logger.warning(
                                    "Relay-Pfad-Recovery %s: %s", cid, exc)
                    invalidate_status_cache()
        except Exception as exc:
            logger.warning("Pfad-Recovery: %s", exc)
        await asyncio.sleep(RECOVERY_CHECK_S)
