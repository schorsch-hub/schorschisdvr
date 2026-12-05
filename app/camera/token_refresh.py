"""Token-Refresh für Kameras mit ablaufender ONVIF-Stream-URI.

Hintergrund (GLY/NAV .61, 10./11.11.): GetStreamUri liefert eine URI mit
Token, das 50 Minuten gilt (Timeout: PT0H50M0S). Ein adoptierter
Kamera-Eintrag mit statischer URL würde danach still aussteigen - der
MJPEG-Watchdog startet dann mit dem toten Token im Kreis und die Kamera
bleibt schwarz.

Design:
  Camera bekommt zwei optionale Felder (rtsp.py):
    token_ip         - IP des ONVIF-Geräts (leer = kein Refresh)
    token_cred_file  - Datei mit PW=/USER_61=-Zeilen (wie
                       /root/.glynav.env), chmod 600, nicht im Repo
  Vor jedem ffmpeg-Spawn (_spawn_mjpeg, also auch bei jedem
  Watchdog-Neustart) wird eine frische URI geholt und cam.rtsp_url
  aktualisiert. Schlägt das fehl, bleibt die alte URI - der Start läuft
  weiter (fail-open, lieber degradiert als gar kein Bild).

Sicherheit: Credentials stehen in einer 600-Datei im Container, nicht im
Repo. Logs enthalten die URI nur mit geschwaerztem Token.
"""

import asyncio
import logging
from typing import Optional

from camera.onvif_scan import (
    MEDIA_PATHS,
    _sanitize_for_log,
    _soap_envelope,
    _soap_post,
    _xml_tag,
    _xml_tokens,
)

logger = logging.getLogger("token_refresh")

# Gesamtbudget für einen Refresh-Versuch. Liegt über dem Worst-Case der
# Einzel-Timeouts, verhindert aber, dass ein haengendes Geraet den
# Stream-Start beliebig lange blockiert.
REFRESH_TOTAL_TIMEOUT_S = 30.0

# XML-Bausteine der ONVIF-Konversation. GetStreamUri braucht ein echtes
# Profile-Token: 'Profile_token1' hardcoded funktioniert bei kaum einer
# Kamera (Fund vom 10.11.). Transport UND Protocol müssen korrekt
# geschlossen werden - ein fehlendes </tt:Protocol> war der Malformed-
# XML-Bug, an dem die GLY/NAV stumm blieb (c6b44fe).
PROFILES_BODY = "<trt:GetProfiles/>"
STREAM_URI_TEMPLATE = (
    "<trt:GetStreamUri>"
    "<trt:ProfileToken>{token}</trt:ProfileToken>"
    "<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
    "<tt:Transport><tt:Protocol>RTSP</tt:Protocol>"
    "</tt:Transport></trt:StreamSetup></trt:GetStreamUri>"
)


def load_credential(path, key, default=""):
    """Credential aus einer KEY=VALUE-Datei lesen (Env-Datei-Format)."""
    if not path:
        return default
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key_part, _, value = line.partition("=")
                if key_part.strip() == key:
                    return value.strip().strip("\"'")
    except OSError as exc:
        logger.warning("Credential-Datei %s nicht lesbar: %s", path, exc)
    return default


def fetch_uri(ip, port, user, passwd):
    """Frische Stream-URI per ONVIF holen (blockiert - im Executor aufrufen)."""
    if not user:
        return None

    # 1) GetProfiles -> echte Tokens
    profiles_env = _soap_envelope(PROFILES_BODY, user, passwd)
    tokens = []
    for path in MEDIA_PATHS:
        try:
            resp = _soap_post(ip, port, path, profiles_env, 10.0)
            tokens = _xml_tokens(resp)
            if tokens:
                break
        except Exception:
            continue
    if not tokens:
        return None

    # 2) GetStreamUri mit dem ersten brauchbaren Token
    for token in tokens:
        body = _soap_envelope(
            STREAM_URI_TEMPLATE.replace("{token}", token), user, passwd)
        for path in MEDIA_PATHS:
            try:
                resp = _soap_post(ip, port, path, body, 10.0)
                uri = _xml_tag(resp, "Uri")
                if uri:
                    return uri
            except Exception:
                continue
    return None


async def refresh_uri(ip, port, user, passwd):
    """Async-Wrapper: blockiert den Event-Loop nicht."""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, fetch_uri, ip, port, user, passwd),
            timeout=REFRESH_TOTAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("Token-Refresh %s: Timeout nach %.0fs",
                       ip, REFRESH_TOTAL_TIMEOUT_S)
        return None


def log_refreshed(cam_id, uri):
    """Erfolg mit geschwaerztem Token protokollieren."""
    logger.info("Stream-URI erneuert für %s: %s",
                cam_id, _sanitize_for_log(uri, 120))
