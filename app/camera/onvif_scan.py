"""ONVIF-Scanner (Kameras im LAN entdecken).

WS-Discovery (Multicast) + Port-Scan-Fallback + ONVIF GetDeviceInformation
mit WS-Security. Liefert pro Kamera: IP, Hersteller, Model, Firmware,
Serial und — falls Credentials mitgegeben — die RTSP-Stream-URI.

Kein Login: Geräte werden per Discovery gefunden; Identität/StreamURI
brauchen optionale Credentials.
"""

import asyncio
import base64
import hashlib
import ipaddress
import logging
import os
import re
import socket
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger("onvif_scan")

ONVIF_PORTS = (8899, 80, 8080, 8000, 2020)
MCAST_GROUP = "239.255.255.250"
MCAST_PORT = 3702

# Media-Service-Pfade für GetProfiles/GetStreamUri (10.11.). Reihenfolge:
# Hikvision/Dahua-typisch zuerst, NoName hinten. GetProfiles liefert das
# echte ProfileToken, das GetStreamUri dann braucht.
MEDIA_PATHS = (
    "/onvif/media_service",
    "/onvif/Media",
    "/onvif/media",
    "/onvif/device_service",
)

PROBE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
            xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
            xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
            xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <e:Header>
    <w:MessageID>uuid:{os.urandom(16).hex}</w:MessageID>
    <w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
    <w:Action e:mustUnderstand="true"
     xmlns:a="http://www.w3.org/2005/08/addressing">
      http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe
    </w:Action>
  </e:Header>
  <e:Body>
    <d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe>
  </e:Body>
</e:Envelope>""".encode()


@dataclass
class Nvt:
    """Gefundenes ONVIF-Gerät."""
    ip: str = ""
    port: int = 8899
    xaddr: str = ""
    types: List[str] = field(default_factory=list)
    scopes: List[str] = field(default_factory=list)
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    firmware: Optional[str] = None
    serial: Optional[str] = None
    stream_uri: Optional[str] = None
    error: Optional[str] = None

    def summary(self) -> dict:
        return {
            "ip": self.ip,
            "port": self.port,
            "xaddr": self.xaddr,
            "types": self.types[:4],
            "scopes": self.scopes[:4],
            "manufacturer": self.manufacturer,
            "model": self.model,
            "firmware": self.firmware,
            "serial": self.serial,
            "stream_uri": self.stream_uri,
            "error": self.error,
        }


def _wsse_header(user: str, passwd: Optional[str]) -> str:
    nonce_raw = os.urandom(16)
    nonce_b64 = base64.b64encode(nonce_raw).decode()
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # None-sicher (27.11.): Kameras mit leerem Passwort (z. B. .59
    # "admin:@") liefern passwd=None — ohne Fallback crasht der SHA1-Call.
    pw_b = (passwd or "").encode()
    digest = base64.b64encode(
        hashlib.sha1(nonce_raw + created.encode() + pw_b).digest()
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


def _soap_envelope(body: str, user: Optional[str] = None,
                   passwd: Optional[str] = None) -> bytes:
    header = _wsse_header(user, passwd) if user else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
        'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
        'xmlns:tt="http://www.onvif.org/ver10/schema">'
        f"<s:Header>{header}</s:Header>"
        f"<s:Body>{body}</s:Body></s:Envelope>"
    ).encode()


def _xml_tag(text: str, tag: str) -> Optional[str]:
    """Ersten Textinhalt eines Tags holen (ohne Namensraum-Präfix).

    Länge 300 statt 160 (seit 10.11.): Stream-URIs enthalten oft
    Query-Parameter und kommen so über die alte Grenze hinaus — sie wurden
    stillschweigend abgeschnitten und die URI war unbrauchbar.
    """
    m = re.search(rf"<[^>]*{tag}[^>]*>([^<]{{1,300}})", text or "")
    return m.group(1).strip() if m else None


def _xml_tokens(text: str) -> List[str]:
    """Alle token-Attribute eines XML-Dokuments (für GetProfiles)."""
    return re.findall(r'<[^>]*\btoken="([^"]{1,120})"', text or "")

def _sanitize_for_log(text: str, limit: int = 400) -> str:
    """Text fuer Logs schwaerzen (Query-Secrets + Credentials in URIs).

    Warum (10.11., GLY/NAV): Die Stream-URI dieser Kamera enthaelt ein
    zeitlich begrenztes Token — rtsp://host:554/live/ch0?token=AbCdEf123456.
    Wer es hat, kann den Stream ansehen. Rohe SOAP-Antworten gehoeren also
    NICHT ungefiltert ins Log: das Token wuerde sonst in der Log-Datei und
    im Log-Panel landen (das Panel ist fuer andere sichtbar, sobald man den
    Bildschirm teilt).

    Geschwaerzt werden Query-Parameter (token/pwd/passwd/password/pass/key/
    apikey/api_key/session/auth) sowie userinfo (rtsp://user:pass@host).
    """
    if not text:
        return ""
    out = re.sub(
        r"([?&](?:token|pwd|passwd|password|pass|key|apikey|api_key"
        r"|session|auth)=)[^&\s<]{1,400}",
        r"\1***", text, flags=re.IGNORECASE)
    out = re.sub(r"(://)[^/\s@]+:[^/\s@]+@", r"\1***:***@", out)
    return out[:limit]



def _soap_post(ip: str, port: int, path: str, envelope: bytes,
               timeout: float = 8.0) -> str:
    url = f"http://{ip}:{port}{path}"
    req = urllib.request.Request(
        url, data=envelope,
        headers={"Content-Type": "application/soap+xml; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode(errors="replace")


async def discover_multicast(timeout: float = 4.0) -> Dict[str, Nvt]:
    """WS-Discovery Probe auf Multicast — Geräte antworten mit ihren Diensten."""
    found: Dict[str, Nvt] = {}
    loop = asyncio.get_running_loop()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            try:
                text = data.decode(errors="replace")
                root = ET.fromstring(text)
                for elem in root.iter():
                    if elem.tag.endswith("ProbeMatch"):
                        entry = found.setdefault(addr[0], Nvt(ip=addr[0]))
                        for child in elem.iter():
                            if child.tag.endswith("XAddrs") and child.text:
                                entry.xaddr = child.text.split()[0]
                                m = re.search(r":(\d{2,5})(/|$)", entry.xaddr)
                                if m:
                                    entry.port = int(m.group(1))
                            elif child.tag.endswith("Types") and child.text:
                                entry.types += [t.strip() for t in child.text.split()
                                                if t.strip()]
                            elif child.tag.endswith("Scopes") and child.text:
                                entry.scopes += [s.strip() for s in child.text.split()
                                                 if s.strip()]
            except ET.ParseError:
                pass

    try:
        # local_addr binden: Antworten der Geräte kommen als Unicast-UDP
        # zurück an genau diesen Port (die Geräte antworten dem Absender).
        transport, _ = await loop.create_datagram_endpoint(
            Proto, family=socket.AF_INET, local_addr=("0.0.0.0", 0))
        # TTL am Socket setzen — setsockopt reicht der TransportSocket-Wrapper
        # durch (nur sendto/recv blockiert er, siehe unten).
        sock = transport.get_extra_info("socket")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        # FIX (9.11.): sock.sendto() warf "'TransportSocket' object has no
        # attribute 'sendto'" — ab Python 3.12 blockt der Wrapper sendto,
        # weil das die I/O-Verwaltung von asyncio zerstören würde.
        # Die richtige API ist transport.sendto(data, addr): das Objekt, das
        # den Socket besitzt und ihn korrekt für den Event-Loop benutzt.
        # Genau daran starb die ganze Discovery-Phase: Fehler wurde gefangen
        # (except unten), also lieferte der Scan stillschweigend 0 Geräte.
        transport.sendto(PROBE_XML, (MCAST_GROUP, MCAST_PORT))
        await asyncio.sleep(timeout)
        transport.close()
    except Exception as exc:
        logger.warning("Multicast-Discovery fehlgeschlagen: %s", exc)
    return found


async def port_probe(subnet: str, ports=ONVIF_PORTS,
                     timeout: float = 1.2,
                     retry_timeout: float = 3.0) -> List[str]:
    """Paralleler TCP-Scan: alle Hosts mit offenem ONVIF-Port.

    Zwei Phasen (9.11., Flakiness-Fund): Phase 1 prüft alle Hosts mit
    kurzem Timeout. Was dabei nur ZEITLICH ausfällt, ist ein Vielleicht —
    P2P-Kameras (die .59/.61 hier) nehmen Verbindungen manchmal erst nach
    >1s an. „Connection refused" ist dagegen ein sicheres „hier ist kein
    Dienst" und wird NICHT wiederholt. Genau dieser Unterschied war der
    Bug: Der Scan fand mal die .59, mal die .61, mal keine der beiden
    (immer 4 von 5 Hosts, wechselnd welche) — im live-Betrieb sah das aus
    wie Zufall, war aber ein 0,8-s-Fenster, das mal passte und mal nicht.
    """
    net = ipaddress.ip_network(subnet, strict=False)
    hosts = [str(h) for h in net.hosts()]
    sem = asyncio.Semaphore(150)

    async def check(ip: str, port: int, t: float):
        """Gibt (ip, status) — status: offen | refused | timeout | unreachable.

        WICHTIG (Regressions-Fund, 9.11.): Host-Fehler wie EHOSTUNREACH
        („No route to host") dürfen hier NICHT durchschlagen. Vorher schluckte
        das breite `except Exception: return None` sie, und nach dem Umbau
        auf klare Status-Werte fehlte diese Falle: `as_completed` ließ die
        Ausnahme hoch, der Scan brach komplett ab und meldete found=0 —
        schlimmer als das vorherige Flakiness-Problem. Ein einzelner toter
        Host im Subnetz killte also den ganzen Scan.
        """
        async with sem:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, port), t)
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
                return ip, "offen"
            except (ConnectionRefusedError, ConnectionResetError):
                return ip, "refused"      # hier ist sicher kein Dienst
            except asyncio.TimeoutError:
                return ip, "timeout"       # vielleicht nur langsam
            except OSError:
                # EHOSTUNREACH/ENETUNREACH etc: kein Host, aber KEIN
                # Scan-Abbruch — andere Hosts im Subnetz sind davon
                # unbeeinflusst.
                return ip, "unreachable"
            except Exception:
                return ip, "unreachable"

    # --- Phase 1: alles mit kurzem Timeout ---
    hits: set = set()
    unsicher: List[str] = []
    for coro in asyncio.as_completed(
            [check(ip, p, timeout) for ip in hosts for p in ports]):
        ip, status = await coro
        if status == "offen":
            hits.add(ip)
        elif status == "timeout":
            unsicher.append(ip)

    # --- Phase 2: nur die Zeitausfälle, mit längerem Timeout ---
    # Doppelte IPs sind okay: die Ergebnismenge dedupt.
    if unsicher:
        logger.info("port_probe: %d Hosts mit Timeout — zweite Chance "
                    "(%.1fs)", len(set(unsicher)), retry_timeout)
        for coro in asyncio.as_completed(
                [check(ip, p, retry_timeout)
                 for ip in set(unsicher) for p in ports]):
            ip, status = await coro
            if status == "offen":
                hits.add(ip)

    return sorted(hits, key=lambda i: ipaddress.ip_address(i))


async def identify(ip: str, port: int = 8899,
                   user: Optional[str] = None,
                   passwd: Optional[str] = None) -> Nvt:
    """ONVIF GetDeviceInformation (+ optional StreamUri) für ein Gerät."""
    nvt = Nvt(ip=ip, port=port)
    paths = ["/onvif/device_service", "/onvif/Device", "/onvif/devices", "/"]
    body = _soap_envelope("<tds:GetDeviceInformation/>", user, passwd)
    ok = False
    for path in paths:
        try:
            resp = await asyncio.get_running_loop().run_in_executor(
                None, _soap_post, ip, port, path, body, 8.0)
            nvt.manufacturer = _xml_tag(resp, "Manufacturer")
            nvt.model = _xml_tag(resp, "Model")
            nvt.firmware = _xml_tag(resp, "FirmwareVersion")
            nvt.serial = _xml_tag(resp, "SerialNumber")
            if nvt.manufacturer or nvt.model:
                ok = True
                break
        except urllib.error.HTTPError as e:
            if e.code in (400, 500):
                # Endpoint existiert, aber Auth falsch/fehlt
                nvt.error = f"auth required ({e.code})"
            continue
        except Exception:
            continue
    if not ok and nvt.error is None:
        nvt.error = "no onvif device_service response"

    # Stream-URI nur mit Credentials (BEIDE nötig: _wsse_header rechnet mit
    # passwd.encode() — None würde hier crashen).
    #
    # WICHTIG (10.11., .61-/GLY-NAV-Fund): Die korrekte ONVIF-Sequenz ist
    # erst GetProfiles → echtes Token → GetStreamUri. Vorher stand hier ein
    # hardcoded 'Profile_token1' — das akzeptieren die wenigsten Kameras
    # (GLY/NAV antwortete mit 200, aber ohne Uri). Was die Kamera selbst
    # als Token hergibt, akzeptiert sie auch.
    if ok and user and passwd:
        tokens: List[str] = []
        for path in MEDIA_PATHS:
            try:
                resp = _soap_post(ip, port, path,
                                  _soap_envelope("<trt:GetProfiles/>", user, passwd), 10.0)
                tokens += _xml_tokens(resp)
                if tokens:
                    break
            except Exception:
                continue
        if tokens:
            logger.info("ONVIF %s: Profile-Tokens: %s", ip, tokens)
            for token in tokens:
                body = _soap_envelope(
                    "<trt:GetStreamUri>"
                    f"<trt:ProfileToken>{token}</trt:ProfileToken>"
                    "<trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
                    "<tt:Transport><tt:Protocol>RTSP</tt:Protocol>"
                    "</tt:Transport></trt:StreamSetup></trt:GetStreamUri>", user, passwd)
                for path in MEDIA_PATHS:
                    try:
                        resp = _soap_post(ip, port, path, body, 10.0)
                        uri = _xml_tag(resp, "Uri")
                        if uri:
                            nvt.stream_uri = uri
                            break
                        # Diagnose (10.11., GLY/NAV-Fund): Vorher war hier
                        # "except Exception: continue" ohne jede Spur — eine
                        # Kamera, die auf GetStreamUri schweigt oder faultet,
                        # war nicht von "kein Token" unterscheidbar.
                        # Hintergrund: identify() lieferte auf der .61 None,
                        # während die manuell nachgebaute Sequenz die URI
                        # fand. Ohne diesen Log wäre das nicht zu klären.
                        logger.warning(
                            "ONVIF %s: GetStreamUri(%s) via %s ohne Uri — Antwort: %s",
                            ip, token, path, _sanitize_for_log(resp))
                    except Exception as exc:
                        logger.warning(
                            "ONVIF %s: GetStreamUri(%s) via %s fehlgeschlagen: %s: %s",
                            ip, token, path, type(exc).__name__,
                            _sanitize_for_log(str(exc)))
                        continue
                if nvt.stream_uri:
                    break
    return nvt


async def scan(subnet: str, multicast: bool = True,
               user: Optional[str] = None,
               passwd: Optional[str] = None,
               port_scan: bool = True,
               ports: Optional[List[int]] = None) -> List[Nvt]:
    """Kompletter Scan: Discovery + Port-Scan + Identifikation.

    ports (17.11., Mikes Wunsch): eigene Portliste für den Port-Scan —
    z. B. eine Kamera auf einem exotischen Port gezielt suchen. None =
    die Standard-ONVIF-Ports.
    """
    devices: Dict[str, Nvt] = {}

    if multicast:
        try:
            devices.update(await discover_multicast(timeout=4.0))
        except Exception as exc:
            logger.warning("Discovery-Phase: %s", exc)

    if port_scan:
        ips = await port_probe(subnet, ports=ports or ONVIF_PORTS)
        for ip in ips:
            if ip not in devices:
                devices[ip] = Nvt(ip=ip)
        # Gefundene Ports merken (17.11., Port-Feld-Fix): port_probe sagt
        # nur WELCHE Hosts, nicht WELCHER Port offen war. Ohne dieses
        # Mapping bekam jedes Gerät port=8899 (Default) — ein Gerät auf
        # 8554/2000/… wurde also auf dem FALSCHEN Port identifiziert und
        # als "kein ONVIF" abgelegt. Jetzt: je Host die Ports aus der
        # Auftragliste nachtesten und dev.port auf den ersten Treffer.
        for ip in ips:
            if ip in devices and devices[ip].port == 8899:
                for p in (ports or ONVIF_PORTS):
                    try:
                        fut = asyncio.open_connection(ip, p)
                        _, w = await asyncio.wait_for(fut, 1.5)
                        w.close()
                        devices[ip].port = p
                        break
                    except Exception:
                        continue
        # Multicast-Geräte: Port ggf. korrigieren (bestehendes Verhalten,
        # beschränkt auf Standard-Ports — Multicast hat keine Custom-Liste)

    # Identifikation parallel (je Gerät)
    async def ident(dev: Nvt) -> Nvt:
        ports = [dev.port] + [p for p in ONVIF_PORTS if p != dev.port]
        for p in ports:
            info = await identify(dev.ip, p, user, passwd)
            if info.error is None or "auth required" not in (info.error or ""):
                if info.manufacturer or info.stream_uri:
                    return info
                # Kein Auth: Gerät existiert trotzdem
                if dev.error is None:
                    dev.error = info.error
                    dev.port = p
                    return dev
        return dev

    results = await asyncio.gather(*(ident(d) for d in devices.values()))
    return [r for r in results if r.ip]


def _scan_bg(subnet: str, multicast: bool, user: Optional[str],
               passwd: Optional[str], ports: Optional[List[int]] = None) -> List[dict]:
    """Läuft in eigenem Thread: blockiert bis Ergebnisse da sind."""
    async def _run():
        try:
            devices = await asyncio.wait_for(
                scan(subnet, multicast, user, passwd, ports=ports), timeout=90)
            return [d.summary() for d in devices]
        except asyncio.TimeoutError:
            return []

    return asyncio.run(_run())


def scan_sync(subnet: str, multicast: bool = True,
              user: Optional[str] = None,
              passwd: Optional[str] = None,
              ports: Optional[List[int]] = None) -> List[dict]:
    """Blockierter Wrapper — sicher aus Async-Code UND CLI aufrufbar.

    Nicht direkt aus einem laufenden Event-Loop (asyncio.run scheitert
    dort). Wird in einem separaten Thread mit eigenem Loop ausgeführt.
    """
    import threading
    result_box: dict = {}

    def _target():
        try:
            result_box["data"] = _scan_bg(subnet, multicast, user, passwd, ports)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=120)
    if "error" in result_box:
        raise result_box["error"]
    return result_box.get("data", [])
