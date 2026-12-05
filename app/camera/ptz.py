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
import threading
import time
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
        f'<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</wsse:Password>'
        f'<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</wsse:Nonce>'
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
        # Beide Media-Profil-Tokens (14.11.2026): AgentDVR/ODM nutzen
        # unterschiedliche Tokens - Profile_token2 bewegte die .61.
        self.profile_tokens_available: List[str] = []

    # --- SOAP-Transport ------------------------------------------------
    # GLY/NAV .61 (14.11.2026, nutzer-verifiziert): Diese Kamera bewegt sich
    # NUR im ODM-Format des ONVIF Device Manager. Unterschied zum alten
    # Format unten: /onvif/device_service statt ptz_service, action-Parameter
    # im Content-Type, Default-Namespaces statt tptz:/tt:-Praefixen, voll-
    # staendige WSSE-Namespaces, und vor allem KEIN <Timeout> und KEIN
    # <Zoom> in der Velocity. Beweis: pcap-Mitschnitt + physische Bewegung.
    #
    # GetStatus ist bei dieser Kamera BLIND: Sie meldet waehrend echter
    # Bewegung MoveStatus=IDLE und unveraenderte Position. MoveStatus darf
    # daher NICHT als Erfolgspruefung dienen - nur die physische Beobachtung
    # zaehlt.
    ODM_SERVICE_PATH = "/onvif/device_service"
    # Kein Timeout im Request = Bewegung laeuft bis <Stop>. Dieses Netz haelt
    # den Motor an, wenn die UI nach diesem Zeitraum kein Stop schickt.
    ODM_MAX_MOVE_S = 10.0

    def _soap_odm(self, body: str, action: str, timeout: float = 6.0) -> tuple:
        """Request im beweislich funktionierenden ODM-Format senden."""
        nonce_raw = os.urandom(16)
        nonce_b64 = base64.b64encode(nonce_raw).decode()
        created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        digest = base64.b64encode(
            hashlib.sha1(nonce_raw + created.encode()
                         + self.creds.passwd.encode()).digest()
        ).decode()
        # Vollstaendige Namespaces - genau wie ODM sie sendet. Die gekuerzte
        # Variante "...#PasswordDigest" war unverifiziert.
        wsse = (
            '<Security s:mustUnderstand="1" '
            'xmlns="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-secext-1.0.xsd">'
            "<UsernameToken>"
            f"<Username>{self.creds.user}</Username>"
            '<Password Type="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
            f"{digest}</Password>"
            '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
            f"{nonce_b64}</Nonce>"
            '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/'
            'oasis-200401-wss-wssecurity-utility-1.0.xsd">'
            f"{created}</Created>"
            "</UsernameToken></Security>"
        )
        # WS-Addressing + SOAP-ENV wie AgentDVR (pcap 14.11.2026). Der
        # Headerblock war bei ODM nicht noetig, schadet aber nicht -
        # AgentDVR bewies: movement funktioniert MIT diesem Block.
        import uuid as _uuid
        _mid = "urn:uuid:" + str(_uuid.uuid4())
        env = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<SOAP-ENV:Envelope '
            'xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:wsa="http://www.w3.org/2005/08/addressing">'
            '<SOAP-ENV:Header>'
            f'<wsa:Action>http://www.onvif.org/ver20/ptz/wsdl/{action}</wsa:Action>'
            f'<wsa:To>http://{self.ip}:{self.port}{self.ODM_SERVICE_PATH}</wsa:To>'
            f'<wsa:MessageID>{_mid}</wsa:MessageID>'
            '<wsa:ReplyTo><wsa:Address>http://www.w3.org/2005/08/'
            'addressing/anonymous</wsa:Address></wsa:ReplyTo>'
            f'{wsse}</SOAP-ENV:Header>'
            f'<SOAP-ENV:Body>{body}</SOAP-ENV:Body></SOAP-ENV:Envelope>'
        ).encode()
        req = urllib.request.Request(
            f"http://{self.ip}:{self.port}{self.ODM_SERVICE_PATH}", data=env,
            headers={"Content-Type": "application/soap+xml; charset=utf-8; "
                     f'action="http://www.onvif.org/ver20/ptz/wsdl/{action}"'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, ""
        except Exception as e:
            self.last_error = str(e)[:150]
            return 0, ""

    def _soap(self, path: str, body: str, timeout: float = 8.0) -> tuple:
        """Textbook-SOAP-Request; bei 400 ein ODM-Versuch (26.11.).

        Die Tapo (.66, ONVIF auf :2020) antwortet NUR auf den ODM-Envelope
        (wsa:Action-Header + Default-Namespaces) — der Textbook-Envelope
        liefert 400. Statt jede PTZ-Methode doppelt zu bauen, probiert
        _soap selbst den ODM-Weg, wenn der erste Versuch abgelehnt wird.
        Das heilt nodes()/list_presets()/goto_preset()/set_preset() auf
        einen Schlag — und bleibt für die .59/.61 unverändert (die
        antworten auf Textbook bzw. haben ihren eigenen ODM-Pfad).
        """
        st, resp = self._soap_textbook(path, body, timeout)
        if st == 200:
            return st, resp
        # ODM-Fallback nur bei klarer Ablehnung (400) — nicht bei Netz-
        # Fehlern (0) oder echten Server-Fehlern (500), die zweimal zu
        # probieren wäre Zeitverschwendung.
        if st == 400 and path != self.ODM_SERVICE_PATH:
            st2, resp2 = self._soap_odm(
                re.sub(r'^<\?xml[^>]*\?>', '', body.strip()), "")
            if st2 == 200:
                return st2, resp2
        return st, resp

    def _soap_textbook(self, path: str, body: str,
                       timeout: float = 8.0) -> tuple:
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
        # Cache (17.11., Code-Review): _detect_done wurde gesetzt, aber NIE
        # gelesen — jeder move/stop/capabilities-Request lief die komplette
        # Discovery neu (bis zu 12 SOAP-Requests à 5–6s). Bei einer
        # hängenden Kamera blockierte das den Event-Loop (synchrone
        # urllib-Calls in async-Endpoints!) und fror die ganze App ein.
        # Negative Ergebnisse NICHT cachen — P2P-Kameras flappen (11.11.:
        # einmal false, drei Läufe später 3x True), ein gecachtes False
        # wäre der Flap-Falle wieder in die Arme gefallen.
        if self._detect_done:
            return True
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
            # False-Negative-Falle (14.11.2026, GLY/NAV .61): manche Kameras
            # blockieren GetNodes/GetServiceCapabilities (400 "Service Not
            # Supported"), akzeptieren aber ContinuousMove/Stop (200). Ein
            # reines Introspektions-Urteil sähe hier wie "kein PTZ" aus —
            # genau davor warnt der Kommentar oben. Deshalb: Media-Profil-
            # Token holen und mit einem HARMLOSEN Stop pruefen, ob der
            # PTZ-Dienst existiert. Stop bewegt nichts und gibt 200 zurück,
            # wenn Bewegung möglich ist.
            # 26.11. (Tapo): GetProfiles via _soap → 400; die Tapo antwortet
            # nur auf ODM-Envelope. Zweitversuch dort. Auch der Token-Filter
            # ist case-insensitive jetzt (tapos 'profile_1' kleingeschrieben).
            st, body = self._soap(
                "/onvif/media_service",
                '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>',
                5.0)
            if st != 200:
                st, body = self._soap_odm(
                    '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>',
                    "GetProfiles", 5.0)
            if st == 200:
                alle = list(dict.fromkeys(
                    re.findall(r'token="([^"]{1,40})"', body)))
                prof = [t for t in alle if t.upper().startswith("PROFILE")]
                rest = [t for t in alle
                        if not t.upper().startswith("PROFILE")
                        and not t.upper().startswith(("V_", "PTZ", "VS", "AS"))
                        and "_" in t]
                toks = prof + rest
                if toks:
                    self.profile_tokens_available = toks
                    self.profile_token = toks[-1]
            if not self.profile_token:
                self._detect_done = False
                return False
            # AgentDVR/pcap-Befund (14.11.2026): AgentDVR nutzt
            # Profile_token2, nicht token1. Ohne Token-Wechsel bleibt die
            # Kamera still - das war der Unterschied, der hier alles
            # entschied. Beide Tokens merken, Bewegung nutzt token2.
            if self.profile_tokens_available:
                self.profile_token = self.profile_tokens_available[-1]
            # Stop-Probe im BEWIESENEN Transport-Format (ODM/AgentDVR):
            # /onvif/device_service + action-Parameter + Default-Namespaces.
            for tok in ([self.profile_token]
                        + [t for t in self.profile_tokens_available
                           if t != self.profile_token]):
                if not tok:
                    continue
                self.profile_token = tok
                stop_body = (
                    '<Stop xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
                    f"<ProfileToken>{tok}</ProfileToken>"
                    "<PanTilt>true</PanTilt><Zoom>true</Zoom>"
                    "</Stop>")
                st, _ = self._soap_odm(stop_body, "Stop", 6.0)
                if st == 200:
                    self._ptz_service_path = self.ODM_SERVICE_PATH
                    self._detect_done = True
                    return True
            self._detect_done = False
            return False
        # Media-Profil-Token holen (PTZ-Config-Token bewegt die Kamera nicht)
        st, body = self._soap(
            "/onvif/media_service",
            '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>',
            5.0)
        if st != 200:
            # Tapo (26.11.): antwortet NUR auf den ODM-Envelope (mit
            # wsa:Action + Default-Namespaces), nicht auf den Textbook-
            # Envelope — GetProfiles via _soap → 400, via _soap_odm → 200.
            st, body = self._soap_odm(
                '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>',
                "GetProfiles", 5.0)
        if st == 200:
            # 26.11.-Fix (Tapo): Der Filter 'PROFILE'-GROSSBUCHSTABEN warf
            # tapos kleingeschriebenes 'profile_1' weg → detect=False trotz
            # voll funktionsfähigem PTZ. Case-insensitive, aber PRIORITÄT
            # für echte PROFILE_*-Tokens (die .59-Konvention bleibt).
            alle = list(dict.fromkeys(
                re.findall(r'token="([^"]{1,40})"', body)))
            prof = [t for t in alle if t.upper().startswith("PROFILE")]
            rest = [t for t in alle if not t.upper().startswith("PROFILE")
                    and not t.upper().startswith(("V_", "PTZ", "VS", "AS"))
                    and "_" in t]
            toks = prof + rest
            if toks:
                self.profile_tokens_available = toks
                self.profile_token = toks[-1]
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
        """Dauerbewegung. Werte -1..1 (negativ=links/runter, positiv=rechts/hoch).

        ODM-Format (14.11.2026, nutzer-verifiziert): KEIN <Timeout> und KEIN
        <Zoom> in der Velocity. Genau dieses Format bewog den Motor; mit
        Timeout-Element nahm die .61 den Befehl nur an (200 OK) ohne zu
        handeln. Default-Namespaces - die tptz:/tt:-Praefix-Variante ist nur
        fuer die .59 erprobt.

        Ohne <Timeout> laeuft die Bewegung bis <Stop>. Deshalb faengt ein
        Sicherheits-Timer nach ODM_MAX_MOVE_S automatisch ab, falls die UI
        das Stop nie schickt.
        """
        def clamp(v: float) -> float:
            return round(max(-1.0, min(1.0, v)), 3)
        # AgentDVR-Format (pcap 14.11.2026, nutzer-verifiziert): Timeout PT1S
        # begrenzt die Bewegung auf 1s; das UI sendet alle 250ms neu, daher
        # laeuft die Bewegung kontinuierlich weiter. Velocity traegt die
        # xsi/xsd/NS-Attribute wie AgentDVR sie sendet. Zoom wird bei reinem
        # PanTilt weggelassen - nur wenn tatsaechlich gezoomt wird, mitgegeben.
        _pt = f'<PanTilt x="{clamp(pan)}" y="{clamp(tilt)}" '
        _zm = ""
        if zoom:
            _zm = f'<Zoom x="{clamp(zoom)}"/>'
        body = (
            '<ContinuousMove xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{self.profile_token}</ProfileToken>"
            '<Velocity xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
            ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"'
            ' xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f'{_pt}xmlns="http://www.onvif.org/ver10/schema"/>{_zm}'
            "</Velocity>"
            "<Timeout>PT1S</Timeout>"
            "</ContinuousMove>"
        )
        st, _ = self._soap_odm(body, "ContinuousMove", 6.0)
        if st != 200:
            return False
        self._arm_safety_timer()
        return True

    def stop(self, pan_tilt: bool = True, zoom: bool = False) -> bool:
        body = (
            '<Stop xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{self.profile_token}</ProfileToken>"
            f"<PanTilt>{str(pan_tilt).lower()}</PanTilt>"
            f"<Zoom>{str(zoom).lower()}</Zoom>"
            "</Stop>"
        )
        self._cancel_safety_timer()
        st, _ = self._soap_odm(body, "Stop", 6.0)
        return st == 200

    # --- Sicherheits-Timer -------------------------------------------
    def _arm_safety_timer(self):
        """Falls die UI kein Stop schickt: Motor nach ODM_MAX_MOVE_S anhalten.

        Der Request hat kein <Timeout> - ohne diesen Timer wuerde z.B. ein
        abgebrochener Frontend-Call oder ein Absturz der App die Kamera
        endlos weiterfahren lassen.
        """
        self._cancel_safety_timer()

        def _halt():
            # 14.11.: hier stand LOG.warning — aber definiert ist `logger`.
            # Der Timer haette den Motor nicht gestoppt, sondern waere mit
            # NameError gecrasht (still steht kein Stop, sondern ein Fehler).
            logger.warning("ptz: Sicherheits-Timer stoppt Motor nach %.0fs",
                           self.ODM_MAX_MOVE_S)
            self.stop()

        t = threading.Timer(self.ODM_MAX_MOVE_S, _halt)
        t.daemon = True
        t.start()
        self._move_timer = t

    def _cancel_safety_timer(self):
        t = getattr(self, "_move_timer", None)
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
            self._move_timer = None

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
        # 25.11.-Fix: Der Token liegt im OPENING-TAG als Attribut
        # (<tptz:Preset token="PRESET_0">), die Kamera BEANTWORTET
        # GetPresets korrekt und speichert — aber der alte Regex hat
        # nur den inneren Content erfasst (die Kamera-Attribute wurden
        # vom findall-Muster consumed) und nach dem Token IM Content
        # gesucht → nie gefunden → UI zeigte immer "(leer)" und
        # SetPreset lieferte nie einen Token zurück. Die Kamera
        # .59 speicherte die ganze Zeit; wir konnten's nur nicht lesen.
        for attrs, inner in re.findall(
                r"<tptz:Preset\b([^>]*)>(.*?)</tptz:Preset>", body, re.S):
            tok = None
            name = None
            m = re.search(r'token="([^"]{1,40})"', attrs)
            if m:
                tok = m.group(1)
            m = re.search(r"<[^>]*Name[^>]*>([^<]{1,40})", inner)
            if m:
                name = m.group(1).strip()
            # PTZPosition mitliefern (25.11.): die .59 meldet für ALLE
            # Presets (0.0, 0.0) — die Firmware speichert die echte
            # Position nicht in GenericSpace. Die UI kann daraus eine
            # Warnung ableiten (GotoPreset fährt dann immer nach Home).
            pos = {"x": None, "y": None}
            m = re.search(
                r"<tt:PanTilt x=\"([\d.-]+)\" y=\"([\d.-]+)\"", inner)
            if m:
                pos = {"x": float(m.group(1)), "y": float(m.group(2))}
            if tok:
                presets.append({"token": tok, "name": name or tok,
                                **pos})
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
        # 25.11.-Fix: Die .59 liefert den neuen Token als ELEMENT-CONTENT
        # (<tptz:PresetToken>PRESET_3</tptz:PresetToken>), nicht als
        # Attribut — der alte Regex fand ihn nie → None trotz Status 200.
        m = re.search(r"<tptz:PresetToken>([^<]{1,40})</tptz:PresetToken>",
                      resp or "")
        return m.group(1) if m else None

    def remove_preset(self, token: str) -> bool:
        """Preset löschen. ProfileToken ist Pflicht (25.11.): ohne ihn
        antwortet die .59 mit 400 Bad Request."""
        body = (
            "<tptz:RemovePreset>"
            f"<tptz:ProfileToken>{self.profile_token}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{token}</tptz:PresetToken>"
            "</tptz:RemovePreset>"
        )
        st, resp = self._soap(self._ptz_service_path, body, 8.0)
        ok = st == 200
        if not ok:
            self.last_error = f"RemovePreset {token}: HTTP {st}"
        return ok


def parse_rtsp_url(url: str) -> Optional[str]:
    """IP aus rtsp://user:pass@ip:port/... extrahieren."""
    m = re.match(r"rtsp://(?:[^@/]+@)?(\d+\.\d+\.\d+\.\d+|[a-z0-9.\-]+)(?::(\d+))?", url)
    return m.group(1) if m else None
