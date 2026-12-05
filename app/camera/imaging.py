"""ONVIF Imaging (27.11., A0-Mehrwert): Helligkeit/Kontrast/Sättigung/Schärfe.

Quelle: A0s onvif_client.ImagingService (GetImagingSettings /
SetImagingSettings). Wir bauen die Requests ABER über den bewährten
Projekt-WSSE-Transport (volle URIs, Tapo-kompatibel — siehe onvif_scan
27.11.-Fix) statt über A0s requests-basierten Client.

Live-bewiesen auf der Tapo C500 (.66, ONVIF 2020):
  GetImagingSettings → Brightness/ColorSaturation/Contrast/Sharpness
  SetImagingSettings → OK (Read-back identisch)
  Service-Pfad: GET-Services meldet einen einzigen XAddr /onvif/service
  (alle Services dahinter) — daher probieren wir die üblichen Pfade,
  falls eine andere Kamera getrennte Pfade nutzt.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("imaging")

# Felder, die die Tapo C500 bekanntermaßen liefert (tt-Präfix).
# Gain/Exposure/WhiteBalance sind je nach Kamera optional.
FIELDS = ("Brightness", "ColorSaturation", "Contrast", "Sharpness",
          "Gain", "ExposureTime", "FocusDistance", "FocalLength",
          "WhiteBalanceMode", "WideDynamicMode")

# Service-Pfade: Tapo hängt ALLES unter /onvif/service, klassische
# Kameras nutzen getrennte Pfade. Reihenfolge = Tapo zuerst (bekannt),
# dann die ONVIF-Standardpfade.
# "/onvif/image_service" (Macro-Video-Nomenklatur, z. B. .55/.59) kommt
# VOR "/onvif/imaging_service" — viele Kameras melden in GetServices den
# exakten Pfad; die Reihenfolge hier ist Fallback, nicht Richtig/Unrecht.
IMAGING_PATHS = ("/onvif/service", "/onvif/image_service",
                 "/onvif/imaging_service", "/onvif/Imaging")

_NS_TIMG = "http://www.onvif.org/ver20/imaging/wsdl"
_NS_TT = "http://www.onvif.org/ver10/schema"


@dataclass
class ImagingCredentials:
    user: str
    passwd: str


def _wsse(user: str, passwd: str) -> str:
    """WSSE-Security-Header (VOLLE URIs — Tapo akzeptiert keine
    '...#PasswordDigest'-Kürzel, 27.11.-Fix in onvif_scan/ptz)."""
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
        f'<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/'
        f'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</wsse:Password>'
        f'<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/'
        f'oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</wsse:Nonce>'
        f"<wsu:Created>{created}</wsu:Created>"
        "</wsse:UsernameToken></wsse:Security>"
    )


def _envelope(header: str, body: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        f'xmlns:timg="{_NS_TIMG}" xmlns:tt="{_NS_TT}">'
        f"<s:Header>{header}</s:Header><s:Body>{body}</s:Body></s:Envelope>"
    ).encode("utf-8")


def _soap_post(ip: str, port: int, path: str, body: bytes,
               action: str, timeout: float = 6.0) -> str:
    url = f"http://{ip}:{port}{path}"
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/soap+xml; charset=utf-8",
        "SOAPAction": action,
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _first_tag(text: str, tag: str) -> Optional[str]:
    """Ersten numerischen Text-Inhalt eines tt:-Tags (namespace-agnostisch)."""
    m = re.search(rf"<[^>]*{re.escape(tag)}[^>]*>([^<]{{1,40}})", text or "")
    return m.group(1).strip() if m else None


class ImagingController:
    """ONVIF-Imaging für eine Kamera (Get/Set Bildparameter)."""

    def __init__(self, ip: str, port: int = 8899,
                 creds: Optional[ImagingCredentials] = None,
                 profile_token: Optional[str] = None):
        self.ip = ip
        self.port = port
        self.creds = creds
        # Token: aus GetProfiles (erster) oder explizit. Die Tapo nutzt
        # 'profile_1'; klassische Kameras 'MainProfile'.
        self.profile_token = profile_token
        self._token_tried = False

    # ------------------------------------------------------------- Transport
    def _post(self, body: str, action: str) -> Optional[str]:
        """Request über die Pfade im Fallback versenden. Erster Erfolg
        gewinnt. None = kein Pfad ging (offline/auth)."""
        if not self.creds:
            return None
        header = _wsse(self.creds.user, self.creds.passwd)
        data = _envelope(header, body)
        for path in IMAGING_PATHS:
            try:
                return _soap_post(self.ip, self.port, path, data, action, 6.0)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    logger.warning("Imaging %s: auth fehlgeschlagen (%s)",
                                   self.ip, e.code)
                    return None
                # 404/400 → nächsten Pfad probieren
                continue
            except Exception:
                continue
        return None

    # ------------------------------------------------------------------ API
    def detect(self) -> bool:
        """Unterstützt die Kamera Imaging? (GetProfiles + Settings)"""
        if not self._ensure_token():
            return False
        resp = self._post(
            f'<timg:GetImagingSettings><timg:Token>{self.profile_token}</timg:Token></timg:GetImagingSettings>',
            f"{_NS_TIMG}/GetImagingSettings")
        return resp is not None and "ImagingSettings" in resp

    def _ensure_token(self) -> bool:
        """Profile-Token holen (GetProfiles), falls noch keiner gesetzt."""
        if self.profile_token or self._token_tried:
            return self.profile_token is not None
        self._token_tried = True
        if not self.creds:
            return False
        header = _wsse(self.creds.user, self.creds.passwd)
        data = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:trt="http://www.onvif.org/ver10/media/wsdl">'
            f"<s:Header>{header}</s:Header>"
            "<s:Body><trt:GetProfiles/></s:Body></s:Envelope>"
        ).encode("utf-8")
        for path in ("/onvif/media_service", "/onvif/service", "/onvif/Device"):
            try:
                resp = _soap_post(self.ip, self.port, path, data,
                                  "http://www.onvif.org/ver10/media/wsdl/GetProfiles", 6.0)
                tokens = re.findall(r'token="([^"]{1,60})"', resp)
                if tokens:
                    # 'vsconf'/'asconf' sind Config-Profile, keine Video-Profile
                    self.profile_token = next(
                        (t for t in tokens if "conf" not in t), tokens[0])
                    return True
            except Exception:
                continue
        # Fallback: Tapo-Bekannte
        self.profile_token = "MainProfile"
        return True

    def get_settings(self) -> dict:
        """Aktuelle Bildparameter (nur die, die die Kamera liefert)."""
        if not self.profile_token:
            self._ensure_token()
        resp = self._post(
            f'<timg:GetImagingSettings><timg:Token>{self.profile_token}</timg:Token></timg:GetImagingSettings>',
            f"{_NS_TIMG}/GetImagingSettings")
        out = {"ok": False}
        if resp and "ImagingSettings" in resp:
            for f in FIELDS:
                v = _first_tag(resp, f)
                if v is not None:
                    out[f] = v
            out["ok"] = True
        return out

    def set_setting(self, field: str, value) -> dict:
        """Einen Bildparameter setzen (0..100 für die 4 Kernfelder)."""
        if field not in ("Brightness", "ColorSaturation", "Contrast",
                         "Sharpness", "Gain"):
            return {"ok": False, "reason": f"unkanntes Feld {field}"}
        try:
            val = float(value)
            if not (0 <= val <= 100):
                return {"ok": False, "reason": "Wert muss 0..100 sein"}
        except (TypeError, ValueError):
            return {"ok": False, "reason": "kein Zahl"}
        if not self.profile_token:
            self._ensure_token()
        body = (
            f'<timg:SetImagingSettings><timg:Token>{self.profile_token}</timg:Token>'
            f"<timg:ImagingSettings><tt:{field}>{val:g}</tt:{field}>"
            f"</timg:ImagingSettings></timg:SetImagingSettings>"
        )
        resp = self._post(body, f"{_NS_TIMG}/SetImagingSettings")
        if resp and "SetImagingSettingsResponse" in resp:
            return {"ok": True, "field": field, "value": val}
        return {"ok": False, "reason": "Set fehlgeschlagen"}
