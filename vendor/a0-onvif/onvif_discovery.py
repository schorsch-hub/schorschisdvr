"""ONVIF WS-Discovery - Ersetzt onvif.discovery.dll unter Linux.

Implementiert WS-Discovery über UDP Multicast (RFC 3923 / OASIS WS-Discovery)
zur Erkennung von ONVIF-konformen Netzwerk-Videogeräten im lokalen Netzwerk.
"""

from __future__ import annotations

import re
import socket
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import List, Optional


# WS-Discovery Multicast Adresse und Port
WS_DISCOVERY_ADDRESS = '239.255.255.250'
WS_DISCOVERY_PORT = 3702

# Socket-Konstanten
IPPROTO_IP = getattr(socket, 'IPPROTO_IP', 0)
IP_MULTICAST_TTL = getattr(socket, 'IP_MULTICAST_TTL', 1)
IP_ADD_MEMBERSHIP = getattr(socket, 'IP_ADD_MEMBERSHIP', 4)
IP_DROP_MEMBERSHIP = getattr(socket, 'IP_DROP_MEMBERSHIP', 5)
SOL_SOCKET = socket.SOL_SOCKET
SO_REUSEADDR = socket.SO_REUSEADDR
SO_BINDTODEVICE = getattr(socket, 'SO_BINDTODEVICE', 25)

# SOAP-Aktionen für Probe und Resolve
PROBE_ACTION = 'http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe'
RESOLVE_ACTION = 'http://schemas.xmlsoap.org/ws/2005/04/discovery/Resolve'

# ONVIF Device Typ
ONVIF_DEVICE_TYPE = 'dn:NetworkVideoTransmitter'


@dataclass
class ONVIFDevice:
    """Gefundenes ONVIF-Gerät aus der WS-Discovery-Antwort."""
    endpoint_reference: str
    types: List[str] = field(default_factory=list)
    scopes: List[str] = field(default_factory=list)
    xaddrs: List[str] = field(default_factory=list)
    metadata_version: Optional[int] = None
    raw_xml: str = ''

    @property
    def host(self) -> Optional[str]:
        """Extrahiert den Host aus der ersten xAddr."""
        if self.xaddrs:
            match = re.search(r'http://([^:/]+):', self.xaddrs[0])
            return match.group(1) if match else None
        return None

    @property
    def port(self) -> Optional[int]:
        """Extrahiert den Port aus der ersten xAddr."""
        if self.xaddrs:
            match = re.search(r':(\d+)/', self.xaddrs[0])
            return int(match.group(1)) if match else None
        return None

    def to_dict(self) -> dict:
        return {
            'endpoint_reference': self.endpoint_reference,
            'types': self.types,
            'scopes': self.scopes,
            'xaddrs': self.xaddrs,
            'metadata_version': self.metadata_version,
            'host': self.host,
            'port': self.port,
        }


class ONVIFDiscovery:
    """WS-Discovery Client zur Erkennung von ONVIF-Geräten.

    Sendet Probe-Nachrichten per UDP Multicast und sammelt
    ProbeMatches von erreichbaren ONVIF-Geräten.
    """

    def __init__(
        self,
        timeout: float = 5.0,
        interface: Optional[str] = None,
    ):
        self.timeout = timeout
        self.interface = interface
        self.devices: List[ONVIFDevice] = []
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None

    def _build_probe_message(self) -> str:
        """Baut eine WS-Discovery Probe-Nachricht."""
        message_id = f"uuid:{uuid.uuid4()}"
        return f'''<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope
    xmlns:soap="http://www.w3.org/2003/05/soap-envelope"
    xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing"
    xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery"
    xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <soap:Header>
    <wsa:Action>{PROBE_ACTION}</wsa:Action>
    <wsa:MessageID>{message_id}</wsa:MessageID>
    <wsa:ReplyTo>
      <wsa:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:Address>
    </wsa:ReplyTo>
    <wsa:To soap:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>
  </soap:Header>
  <soap:Body>
    <wsd:Probe>
      <wsd:Types>{ONVIF_DEVICE_TYPE}</wsd:Types>
    </wsd:Probe>
  </soap:Body>
</soap:Envelope>'''

    def _parse_probe_match(self, xml_data: str) -> Optional[ONVIFDevice]:
        """Parst eine ProbeMatch-Antwort und gibt ein ONVIFDevice zurück."""
        try:
            root = ET.fromstring(xml_data)
            ns = {
                'soap': 'http://www.w3.org/2003/05/soap-envelope',
                'wsa': 'http://schemas.xmlsoap.org/ws/2004/08/addressing',
                'wsd': 'http://schemas.xmlsoap.org/ws/2005/04/discovery',
                'dn': 'http://www.onvif.org/ver10/network/wsdl',
            }

            epr_elem = root.find('.//wsa:EndpointReference/wsa:Address', ns)
            epr = epr_elem.text if epr_elem is not None else 'unknown'

            types_elem = root.find('.//wsd:Types', ns)
            types = types_elem.text.split() if types_elem is not None and types_elem.text else []

            scopes_elem = root.find('.//wsd:Scopes', ns)
            scopes = scopes_elem.text.split() if scopes_elem is not None and scopes_elem.text else []

            xaddrs_elem = root.find('.//wsd:XAddrs', ns)
            xaddrs = xaddrs_elem.text.split() if xaddrs_elem is not None and xaddrs_elem.text else []

            meta_elem = root.find('.//wsd:MetadataVersion', ns)
            metadata_version = int(meta_elem.text) if meta_elem is not None and meta_elem.text else None

            return ONVIFDevice(
                endpoint_reference=epr,
                types=types,
                scopes=scopes,
                xaddrs=xaddrs,
                metadata_version=metadata_version,
                raw_xml=xml_data,
            )
        except Exception:
            return None

    def _listen(self, stop_event: threading.Event) -> None:
        """Hört auf UDP Multicast-Antworten."""
        while not stop_event.is_set():
            try:
                if self._sock is None:
                    break
                self._sock.settimeout(0.5)
                data, addr = self._sock.recvfrom(65535)
                xml_text = data.decode('utf-8', errors='ignore')

                if 'ProbeMatch' in xml_text or 'ProbeMatches' in xml_text:
                    device = self._parse_probe_match(xml_text)
                    if device:
                        with self._lock:
                            if not any(d.endpoint_reference == device.endpoint_reference for d in self.devices):
                                self.devices.append(device)
            except socket.timeout:
                continue
            except Exception:
                continue

    def discover(
        self,
        timeout: Optional[float] = None,
        types: Optional[str] = None,
    ) -> List[ONVIFDevice]:
        """Sendet WS-Discovery Probe und sammelt Antworten."""
        if timeout is None:
            timeout = self.timeout
        if types is None:
            types = ONVIF_DEVICE_TYPE

        self.devices = []
        probe_msg = self._build_probe_message()
        probe_bytes = probe_msg.encode('utf-8')

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)

        ttl = struct.pack('b', 4)
        sock.setsockopt(IPPROTO_IP, IP_MULTICAST_TTL, ttl)

        if self.interface:
            sock.setsockopt(SOL_SOCKET, SO_BINDTODEVICE, self.interface.encode())

        group = socket.inet_aton(WS_DISCOVERY_ADDRESS)
        mreq = struct.pack('4sL', group, socket.INADDR_ANY)
        sock.setsockopt(IPPROTO_IP, IP_ADD_MEMBERSHIP, mreq)

        sock.bind(('', WS_DISCOVERY_PORT))

        self._sock = sock
        stop_event = threading.Event()

        listener_thread = threading.Thread(target=self._listen, args=(stop_event,), daemon=True)
        listener_thread.start()

        try:
            for _ in range(3):
                sock.sendto(probe_bytes, (WS_DISCOVERY_ADDRESS, WS_DISCOVERY_PORT))
                time.sleep(0.1)

            time.sleep(timeout)
        finally:
            stop_event.set()
            try:
                sock.setsockopt(IPPROTO_IP, IP_DROP_MEMBERSHIP, mreq)
            except Exception:
                pass
            sock.close()
            self._sock = None

        listener_thread.join(timeout=1.0)
        return self.devices


def discover_onvif_devices(
    timeout: float = 5.0,
    types: Optional[str] = None,
) -> List[ONVIFDevice]:
    """Bequeme Funktion zur ONVIF-Gerätesuche."""
    discovery = ONVIFDiscovery(timeout=timeout)
    return discovery.discover(timeout=timeout, types=types)