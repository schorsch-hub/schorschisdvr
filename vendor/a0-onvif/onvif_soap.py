"""ONVIF SOAP/XML Client - Kerngrundlage für alle ONVIF-Service-Kommunikation.

Ersetzt die Funktionalität von onvif.services_or_utils.dll (SOAP-Nachrichtenbau,
HTTP-Transport, XML-Parsing) unter Linux.
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional

import requests
from requests.auth import HTTPDigestAuth, HTTPBasicAuth


# ONVIF Namespaces
ONVIF_NS = {
    'soapenv': 'http://www.w3.org/2003/05/soap-envelope',
    'wsse': 'http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd',
    'wsu': 'http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd',
    'wsa': 'http://schemas.xmlsoap.org/ws/2004/08/addressing',
    'tds': 'http://www.onvif.org/ver10/device/wsdl',
    'trt': 'http://www.onvif.org/ver10/media/wsdl',
    'tptz': 'http://www.onvif.org/ver20/ptz/wsdl',
    'timg': 'http://www.onvif.org/ver20/imaging/wsdl',
    'tev': 'http://www.onvif.org/ver10/events/wsdl',
    'tt': 'http://www.onvif.org/ver10/schema',
}


class ONVIFSOAPClient:
    """SOAP/XML Client für ONVIF-Dienste.

    Baut SOAP-Nachrichten auf, sendet HTTP-Requests und parst XML-Antworten.
    Unterstützt Basic und Digest Authentifizierung.
    """

    def __init__(
        self,
        host: str,
        port: int = 80,
        username: Optional[str] = None,
        password: Optional[str] = None,
        auth: str = 'digest',
        timeout: int = 10,
        verify_ssl: bool = False,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.auth = auth
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.session = requests.Session()
        self.setup_auth()

    def setup_auth(self) -> None:
        """Konfiguriert die Authentifizierung für die Session."""
        if self.username and self.password:
            if self.auth == 'basic':
                self.session.auth = HTTPBasicAuth(self.username, self.password)
            else:
                self.session.auth = HTTPDigestAuth(self.username, self.password)

    @property
    def base_url(self) -> str:
        """Basis-URL für den ONVIF-Dienst."""
        return f"http://{self.host}:{self.port}"

    def _build_soap_header(self, action: str, message_id: Optional[str] = None) -> str:
        """Baut den WS-Addressing und WS-Security Header."""
        if message_id is None:
            message_id = f"uuid:{uuid.uuid4()}"

        timestamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

        header_parts = [
            '<soapenv:Header>',
            f'<wsa:Action>{action}</wsa:Action>',
            f'<wsa:MessageID>{message_id}</wsa:MessageID>',
            '<wsa:ReplyTo>',
            '<wsa:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:Address>',
            '</wsa:ReplyTo>',
            f'<wsa:To>{self.base_url}/onvif/device_service</wsa:To>',
        ]

        if self.username and self.password:
            header_parts.extend([
                '<wsse:Security>',
                f'<wsse:UsernameToken wsu:Id="UsernameToken-{message_id}">',
                f'<wsse:Username>{self.username}</wsse:Username>',
                f'<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{self.password}</wsse:Password>',
                f'<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{self.username}</wsse:Nonce>',
                f'<wsu:Created>{timestamp}</wsu:Created>',
                '</wsse:UsernameToken>',
                '</wsse:Security>',
            ])

        header_parts.append('</soapenv:Header>')
        return '\n    '.join(header_parts)

    def _build_soap_envelope(self, body_xml: str, action: str) -> str:
        """Baut ein vollständiges SOAP-Envelope."""
        header = self._build_soap_header(action)

        ns_decls = '\n    '.join(
            'xmlns:%s="%s"' % (prefix, uri)
            for prefix, uri in ONVIF_NS.items()
        )

        envelope = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<soapenv:Envelope\n'
            '    ' + ns_decls + '\n'
            '>' + '\n'
            + header + '\n'
            '<soapenv:Body>\n'
            + body_xml + '\n'
            '</soapenv:Body>\n'
            '</soapenv:Envelope>'
        )
        return envelope

    def _strip_namespaces(self, xml_string: str) -> str:
        """Entfernt Namespace-Präfixe für einfacheres Parsing."""
        xml_string = re.sub(r'xmlns(:\w+)?="[^"]*"', '', xml_string)
        xml_string = re.sub(r'<\/?\w+:', '<', xml_string)
        return xml_string

    def send_request(
        self,
        service_ns: str,
        action: str,
        body_xml: str,
        xaddr: Optional[str] = None,
    ) -> requests.Response:
        """Sendet eine SOAP-Anfrage und gibt die HTTP-Antwort zurück."""
        url = xaddr if xaddr else f"{self.base_url}/onvif/device_service"

        envelope = self._build_soap_envelope(body_xml, action)

        headers = {
            'Content-Type': 'application/soap+xml; charset=utf-8',
            'SOAPAction': action,
        }

        response = self.session.post(
            url,
            data=envelope.encode('utf-8'),
            headers=headers,
            timeout=self.timeout,
            verify=self.verify_ssl,
        )
        return response

    def parse_response(self, response: requests.Response) -> ET.Element:
        """Parst eine SOAP-Antwort und gibt das Wurzelelement zurück."""
        xml_text = self._strip_namespaces(response.text)
        return ET.fromstring(xml_text)

    def find_text(self, root: ET.Element, tag: str) -> Optional[str]:
        """Findet den Text-Content des ersten Elements mit einem Tag."""
        elem = root.find(f".//{tag}")
        return elem.text if elem is not None else None

    def find_all_texts(self, root: ET.Element, tag: str) -> list:
        """Findet alle Text-Contents von Elementen mit einem Tag."""
        return [
            elem.text
            for elem in root.findall(f".//{tag}")
            if elem.text
        ]

    # --- ONVIF Device Service Request Builders ---

    def build_get_device_information_request(self) -> str:
        """Baut eine GetDeviceInformation-Anfrage."""
        return '<tds:GetDeviceInformation xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'

    def build_get_services_request(self) -> str:
        """Baut eine GetServices-Anfrage."""
        return '<tds:GetServices xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:IncludeCapability>true</tds:IncludeCapability></tds:GetServices>'

    def build_get_capabilities_request(self) -> str:
        """Baut eine GetCapabilities-Anfrage."""
        return '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><tds:Category>All</tds:Category></tds:GetCapabilities>'

    def build_get_hostname_request(self) -> str:
        """Baut eine GetHostname-Anfrage."""
        return '<tds:GetHostname xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'

    def build_get_system_date_and_time_request(self) -> str:
        """Baut eine GetSystemDateAndTime-Anfrage."""
        return '<tds:GetSystemDateAndTime xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'

    def build_get_users_request(self) -> str:
        """Baut eine GetUsers-Anfrage."""
        return '<tds:GetUsers xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'

    # --- ONVIF Media Service Request Builders ---

    def build_get_profiles_request(self) -> str:
        """Baut eine GetProfiles-Anfrage."""
        return '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>'

    def build_get_stream_uri_request(
        self,
        profile_token: str,
        protocol: str = 'RTSP',
    ) -> str:
        """Baut eine GetStreamUri-Anfrage."""
        return (
            '<trt:GetStreamUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl">\n'
            '    <trt:StreamSetup>\n'
            '        <trt:Stream>RTP-Unicast</trt:Stream>\n'
            '        <trt:Transport>\n'
            f'            <trt:Protocol>{protocol}</trt:Protocol>\n'
            '        </trt:Transport>\n'
            '    </trt:StreamSetup>\n'
            f'    <trt:ProfileToken>{profile_token}</trt:ProfileToken>\n'
            '</trt:GetStreamUri>'
        )

    def build_get_snapshot_uri_request(
        self,
        profile_token: str,
    ) -> str:
        """Baut eine GetSnapshotUri-Anfrage."""
        return (
            '<trt:GetSnapshotUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl">\n'
            f'    <trt:ProfileToken>{profile_token}</trt:ProfileToken>\n'
            '</trt:GetSnapshotUri>'
        )

    # --- ONVIF PTZ Service Request Builders ---

    def build_continuous_move_request(
        self,
        profile_token: str,
        velocity_x: float = 0.0,
        velocity_y: float = 0.0,
        velocity_zoom: float = 0.0,
        timeout: Optional[str] = None,
    ) -> str:
        """Baut eine ContinuousMove-Anfrage."""
        timeout_xml = f'<tptz:Timeout>{timeout}</tptz:Timeout>' if timeout else ''
        return (
            '<tptz:ContinuousMove xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl">\n'
            f'    <tptz:ProfileToken>{profile_token}</tptz:ProfileToken>\n'
            '    <tptz:Velocity>\n'
            '        <tptz:PTZSpeed xmlns:tt="http://www.onvif.org/ver10/schema">\n'
            f'            <tt:x>{velocity_x}</tt:x>\n'
            f'            <tt:y>{velocity_y}</tt:y>\n'
            f'            <tt:zoom>{velocity_zoom}</tt:zoom>\n'
            '        </tptz:PTZSpeed>\n'
            '    </tptz:Velocity>\n'
            + timeout_xml + '\n'
            '</tptz:ContinuousMove>'
        )

    def build_stop_request(
        self,
        profile_token: str,
        pan_tilt: bool = True,
        zoom: bool = True,
    ) -> str:
        """Baut eine Stop-Anfrage."""
        pan_tilt_str = 'true' if pan_tilt else 'false'
        zoom_str = 'true' if zoom else 'false'
        return (
            '<tptz:Stop xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl">\n'
            f'    <tptz:ProfileToken>{profile_token}</tptz:ProfileToken>\n'
            f'    <tptz:PanTilt>{pan_tilt_str}</tptz:PanTilt>\n'
            f'    <tptz:Zoom>{zoom_str}</tptz:Zoom>\n'
            '</tptz:Stop>'
        )

    def build_get_nodes_request(self) -> str:
        """Baut eine GetNodes-Anfrage."""
        return '<tptz:GetNodes xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"/>'

    def build_get_configurations_request(self) -> str:
        """Baut eine GetConfigurations-Anfrage."""
        return '<tptz:GetConfigurations xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"/>'

    # --- ONVIF Imaging Service Request Builders ---

    def build_get_imaging_settings_request(
        self,
        source_token: str,
    ) -> str:
        """Baut eine GetImagingSettings-Anfrage."""
        return (
            '<timg:GetImagingSettings xmlns:timg="http://www.onvif.org/ver20/imaging/wsdl">\n'
            f'    <timg:SourceToken>{source_token}</timg:SourceToken>\n'
            '</timg:GetImagingSettings>'
        )

    def build_set_imaging_settings_request(
        self,
        source_token: str,
        brightness: Optional[int] = None,
        color_saturation: Optional[int] = None,
        contrast: Optional[int] = None,
        sharpness: Optional[int] = None,
    ) -> str:
        """Baut eine SetImagingSettings-Anfrage."""
        settings = []
        if brightness is not None:
            settings.append(f'<tt:Brightness>{brightness}</tt:Brightness>')
        if color_saturation is not None:
            settings.append(f'<tt:ColorSaturation>{color_saturation}</tt:ColorSaturation>')
        if contrast is not None:
            settings.append(f'<tt:Contrast>{contrast}</tt:Contrast>')
        if sharpness is not None:
            settings.append(f'<tt:Sharpness>{sharpness}</tt:Sharpness>')
        settings_xml = '\n        '.join(settings)
        return (
            '<timg:SetImagingSettings xmlns:timg="http://www.onvif.org/ver20/imaging/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">\n'
            f'    <timg:SourceToken>{source_token}</timg:SourceToken>\n'
            '    <timg:ImagingSettings>\n'
            + settings_xml + '\n'
            '    </timg:ImagingSettings>\n'
            '</timg:SetImagingSettings>'
        )

    def build_get_service_capabilities_request(self) -> str:
        """Baut eine GetServiceCapabilities-Anfrage (Imaging)."""
        return '<timg:GetServiceCapabilities xmlns:timg="http://www.onvif.org/ver20/imaging/wsdl"/>'