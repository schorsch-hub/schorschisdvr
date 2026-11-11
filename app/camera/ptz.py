"""PTZ-Steuerung für SchorcisDVR via ONVIF.

Betreibt ONVIF-PTZ für Kameras, die es unterstützen (die .59 tut es:
PTZNODE_000, 100 Presets, Home unterstützt). Selektives Modul — Kameras
ohne PTZ liefern sauberes has_ptz=False statt Fehler.
"""

import base64
import hashlib
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

logger = logging.getLogger("ptz")


def _wsse(user: str, passwd: str) -> str:
    nonce_raw = os.urandom(16)
    nonce_b64 = base64.b64encode(nonce_raw).decode()
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(
        hashlib.sha1(nonce_raw + created.encode() + passwd.encode()).digest()
    ).decode()
    return (
        "<wsse:Security "
        'xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd" '
        'xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{user}</wsse:Username>"
        f'<wsse:Password Type="...#PasswordDigest">{digest}</wsse:Password>'
        f'<wsse:Nonce EncodingType="...#Base64Binary">{nonce_b64}</wsse:Nonce>'
        f"<wsu:Created>{created}</wsu:Created>"
        "</wsse:UsernameToken></wsse:Security>"
    )


@dataclass
class PtzCredentials:
    """ONVIF-Login für eine Kamera (oft admin / leer)."""
    user: str
    passwd: str


class PtzController:
    """ONVIF-PTZ-Befehle für eine Kamera."""

    def __init__(self, ip: str, port: int = 8899,
                 creds: Optional[PtzCredentials] = None):
        self.ip = ip
        self.port = port
        self.creds = creds or PtzCredentials("admin", "")
        self.last_error: Optional[str] = None
        # Profil-Token wird beim ersten detect() aus der Media-API geholt
        # (PTZ-Config-Tokens wie PTZCFG_000 funktionieren NICHT zum Bewegen;
        # die Kamera will den Media-Profil-Token, z. B. PROFILE_000).
        self.profile_token: Optional[str] = None
        self._ptz_service_path = "/onvif/ptz_service"
        self._detect_done = False

    # --- SOAP-Transport ------------------------------------------------
    def _soap(self, path: str, body: str, timeout: float = 8.0) -> tuple:
        env = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" '
            'xmlns:tt="http://www.onvif.org/ver10/schema">'
            f"<s:Header>{_wsse(self.creds.user, self.creds.passwd)}</s:Header>"
            f"<s:Body>{body}</s:Body></s:Envelope>"
        ).encode()
        req = urllib.request.Request(
            f"http://{self.ip}:{self.port}{path}", data=env,
            headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, ""
        except Exception as e:
            self.last_error = str(e)[:150]
            return 0, ""

    # --- Fähigkeiten ----------------------------------------------------
    def detect(self) -> bool:
        """True wenn PTZ geht. Findet Service-Pfad UND Media-Profil-Token."""
        # Zwei Versuche (11.11.): P2P-Kameras flappen. Die .59 lieferte heute
        # einmal supported:false und drei Läufe später 3x True
        # (PTZNODE_000, 100 Presets) — ein Einzeltreffer sah also aus wie
        # "kein PTZ". Der zweite Versuch kostet < 1s und trennt Flap von
        # echtem Nicht-Vorhandensein.
        #
        # Pro Pfad zwei Aktionen: manche Kasten implementieren
        # GetServiceCapabilities NICHT, dafür GetNodes. Ohne den zweiten
        # Zweig sähe echtes PTZ aus wie "kein PTZ" (False Negative).
        gefunden = False
        for _ in (1, 2):
            for path in ("/onvif/ptz_service", "/onvif/PTZ", "/onvif/ptz"):
                for aktion in ("GetServiceCapabilities", "GetNodes"):
                    st, body = self._soap(path, f"<tptz:{aktion}/>", 5.0)
                    if st == 200 and ("ServiceCapabilities" in body
                                      or "PTZNode" in body):
                        self._ptz_service_path = path
                        gefunden = True
                        break
                if gefunden:
                    break
            if gefunden:
                break
        if not gefunden:
            self._detect_done = False
            return False
        # Media-Profil-Token holen (PTZ-Config-Token bewegt die Kamera nicht)
        st, body = self._soap(
            "/onvif/media_service",
            '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>',
            5.0)
        if st == 200:
            for tok in re.findall(r'token="([^"]{1,40})"', body):
                if tok.upper().startswith("PROFILE"):
                    self.profile_token = tok
                    break
        self._detect_done = bool(self.profile_token)
        return self._detect_done

    def nodes(self) -> dict:
        """PTZ-Node-Infos: Presets max, Home, Limits."""
        st, body = self._soap(self._ptz_service_path, "<tptz:GetNodes/>")
        if st != 200:
            return {}
        out = {"name": None, "max_presets": None, "home": False}
        m = re.search(r"<[^>]*Name[^>]*>([^<]{1,60})", body)
        if m:
            out["name"] = m.group(1)
        m = re.search(r"<[^>]*MaximumNumberOfPresets[^>]*>(\d+)", body)
        if m:
            out["max_presets"] = int(m.group(1))
        out["home"] = "HomeSupported>true" in body
        return out

    # --- Bewegung -------------------------------------------------------
    def continuous_move(self, pan: float, tilt: float, zoom: float = 0.0,
                        timeout: float = 0.5) -> bool:
        """Dauerbewegung. Werte -1..1 (negativ=links/runter, positiv=rechts/hoch)."""
        def clamp(v: float) -> float:
            return round(max(-1.0, min(1.0, v)), 3)
        body = (
            "<tptz:ContinuousMove>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            "<tptz:Velocity>"
            f'<tt:PanTilt xmlns:tt="http://www.onvif.org/ver10/schema" '
            f'x="{clamp(pan)}" y="{clamp(tilt)}"/>'
            f'<tt:Zoom xmlns:tt="http://www.onvif.org/ver10/schema" '
            f'x="{clamp(zoom)}"/>'
            "</tptz:Velocity>"
            f"<tptz:Timeout>PT{timeout:.1f}S</tptz:Timeout>"
            "</tptz:ContinuousMove>"
        )
        st, _ = self._soap(self._ptz_service_path, body, 6.0)
        return st == 200

    def stop(self, pan_tilt: bool = True, zoom: bool = False) -> bool:
        body = (
            "<tptz:Stop>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            f"<tptz:PanTilt>{str(pan_tilt).lower()}</tptz:PanTilt>"
            f"<tptz:Zoom>{str(zoom).lower()}</tptz:Zoom>"
            "</tptz:Stop>"
        )
        st, _ = self._soap(self._ptz_service_path, body, 6.0)
        return st == 200

    def go_home(self) -> bool:
        body = (
            "<tptz:GotoHomePosition>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            "</tptz:GotoHomePosition>"
        )
        st, _ = self._soap(self._ptz_service_path, body, 6.0)
        return st == 200

    # --- Presets --------------------------------------------------------
    def list_presets(self) -> List[dict]:
        st, body = self._soap(
            self._ptz_service_path,
            "<tptz:GetPresets>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            "</tptz:GetPresets>")
        if st != 200:
            return []
        presets = []
        for block in re.findall(r"<tptz:Preset[^>]*>(.*?)</tptz:Preset>",
                                body, re.S):
            tok = None
            name = None
            m = re.search(r'token="([^"]{1,40})"', block)
            if m:
                tok = m.group(1)
            m = re.search(r"<[^>]*Name[^>]*>([^<]{1,40})", block)
            if m:
                name = m.group(1).strip()
            if tok:
                presets.append({"token": tok, "name": name or tok})
        return presets

    def goto_preset(self, token: str) -> bool:
        body = (
            "<tptz:GotoPreset>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{token}</tptz:PresetToken>"
            "</tptz:GotoPreset>"
        )
        st, _ = self._soap(self._ptz_service_path, body, 8.0)
        return st == 200

    def set_preset(self, name: str) -> Optional[str]:
        """Aktuelle Position als Preset speichern; gibt Token zurück."""
        body = (
            "<tptz:SetPreset>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            f"<tptz:PresetName>{name}</tptz:PresetName>"
            "</tptz:SetPreset>"
        )
        st, resp = self._soap(self._ptz_service_path, body, 8.0)
        if st != 200:
            return None
        m = re.search(r'token="([^"]{1,40})"', resp or "")
        return m.group(1) if m else None


def parse_rtsp_url(url: str) -> Optional[str]:
    """IP aus rtsp://user:pass@ip:port/... extrahieren."""
    m = re.match(r"rtsp://(?:[^@/]+@)?(\d+\.\d+\.\d+\.\d+|[a-z0-9.\-]+)(?::(\d+))?", url)
    return m.group(1) if m else None
