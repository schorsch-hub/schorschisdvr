"""ONVIFCamera - Vollständiger ONVIF-Client für Linux.

Kombiniert WS-Discovery (onvif.discovery.dll) und SOAP/XML Services
(onvif.services_or_utils.dll) in einer einfach zu nutzenden Python-API.
"""

from __future__ import annotations

from typing import List, Optional, Dict, Any

from .onvif_discovery import ONVIFDiscovery, ONVIFDevice, discover_onvif_devices
from .onvif_soap import ONVIFSOAPClient


class DeviceService:
    """ONVIF Device Service - Geräteinformationen, Fähigkeiten, Benutzer."""

    def __init__(self, soap: ONVIFSOAPClient):
        self.soap = soap

    def get_device_information(self) -> Dict[str, str]:
        """Gibt Geräteinformationen zurück (Hersteller, Modell, Firmware, Seriennummer)."""
        body = self.soap.build_get_device_information_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetDeviceInformation',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        return {
            'manufacturer': self.soap.find_text(root, 'Manufacturer') or '',
            'model': self.soap.find_text(root, 'Model') or '',
            'firmware_version': self.soap.find_text(root, 'FirmwareVersion') or '',
            'serial_number': self.soap.find_text(root, 'SerialNumber') or '',
            'hardware_id': self.soap.find_text(root, 'HardwareId') or '',
        }

    def get_services(self, include_capability: bool = True) -> List[Dict[str, str]]:
        """Gibt alle verfügbaren ONVIF-Dienste mit ihren XAddrs zurück."""
        body = self.soap.build_get_services_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetServices',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        services = []
        for service_elem in root.findall('.//Service'):
            services.append({
                'namespace': service_elem.find('Namespace').text if service_elem.find('Namespace') is not None else '',
                'xaddr': service_elem.find('XAddr').text if service_elem.find('XAddr') is not None else '',
                'version': service_elem.find('Version').text if service_elem.find('Version') is not None else '',
            })
        return services

    def get_capabilities(self) -> Dict[str, str]:
        """Gibt Gerätefähigkeiten zurück."""
        body = self.soap.build_get_capabilities_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetCapabilities',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        return {
            'device': self.soap.find_text(root, 'Device') or '',
            'events': self.soap.find_text(root, 'Events') or '',
            'imaging': self.soap.find_text(root, 'Imaging') or '',
            'media': self.soap.find_text(root, 'Media') or '',
            'ptz': self.soap.find_text(root, 'PTZ') or '',
            'extensions': self.soap.find_text(root, 'Extension') or '',
        }

    def get_hostname(self) -> Dict[str, Any]:
        """Gibt den Hostnamen und DHCP-Status zurück."""
        body = self.soap.build_get_hostname_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetHostname',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        return {
            'hostname': self.soap.find_text(root, 'Hostname') or '',
            'dhcp': self.soap.find_text(root, 'DHCP') or 'false',
        }

    def get_system_date_and_time(self) -> Dict[str, str]:
        """Gibt Systemzeit und Datum zurück."""
        body = self.soap.build_get_system_date_and_time_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTime',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        return {
            'datetime': self.soap.find_text(root, 'DateTime') or '',
            'daylight_savings': self.soap.find_text(root, 'DaylightSavings') or 'false',
            'tz': self.soap.find_text(root, 'TZ') or '',
        }

    def get_users(self) -> List[Dict[str, str]]:
        """Gibt alle konfigurierten Benutzer zurück."""
        body = self.soap.build_get_users_request()
        response = self.soap.send_request(
            service_ns='tds',
            action='http://www.onvif.org/ver10/device/wsdl/GetUsers',
            body_xml=body,
        )
        root = self.soap.parse_response(response)

        users = []
        for user_elem in root.findall('.//User'):
            users.append({
                'username': user_elem.find('Username').text if user_elem.find('Username') is not None else '',
                'user_level': user_elem.find('UserLevel').text if user_elem.find('UserLevel') is not None else '',
            })
        return users


class MediaService:
    """ONVIF Media Service - Profile, Stream-URIs, Snapshots."""

    def __init__(self, soap: ONVIFSOAPClient):
        self.soap = soap

    def get_profiles(self) -> List[Dict[str, str]]:
        """Gibt alle Media-Profile zurück."""
        body = self.soap.build_get_profiles_request()
        response = self.soap.send_request(
            service_ns='trt',
            action='http://www.onvif.org/ver10/media/wsdl/GetProfiles',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/media',
        )
        root = self.soap.parse_response(response)

        profiles = []
        for profile_elem in root.findall('.//Profile'):
            profiles.append({
                'token': profile_elem.get('token', ''),
                'name': profile_elem.get('name', ''),
            })
        return profiles

    def get_stream_uri(
        self,
        profile_token: str,
        protocol: str = 'RTSP',
    ) -> Optional[str]:
        """Gibt die Stream-URI für ein Profil zurück."""
        body = self.soap.build_get_stream_uri_request(profile_token, protocol)
        response = self.soap.send_request(
            service_ns='trt',
            action='http://www.onvif.org/ver10/media/wsdl/GetStreamUri',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/media',
        )
        root = self.soap.parse_response(response)

        uri = self.soap.find_text(root, 'Uri')
        return uri

    def get_snapshot_uri(self, profile_token: str) -> Optional[str]:
        """Gibt die Snapshot-URI für ein Profil zurück."""
        body = self.soap.build_get_snapshot_uri_request(profile_token)
        response = self.soap.send_request(
            service_ns='trt',
            action='http://www.onvif.org/ver10/media/wsdl/GetSnapshotUri',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/media',
        )
        root = self.soap.parse_response(response)

        uri = self.soap.find_text(root, 'Uri')
        return uri


class PTZService:
    """ONVIF PTZ Service - Kamera-Steuerung (Pan/Tilt/Zoom)."""

    def __init__(self, soap: ONVIFSOAPClient):
        self.soap = soap

    def continuous_move(
        self,
        profile_token: str,
        velocity_x: float = 0.0,
        velocity_y: float = 0.0,
        velocity_zoom: float = 0.0,
        timeout: Optional[str] = None,
    ) -> bool:
        """Setzt die Kamera in kontinuierliche Bewegung."""
        body = self.soap.build_continuous_move_request(
            profile_token, velocity_x, velocity_y, velocity_zoom, timeout,
        )
        response = self.soap.send_request(
            service_ns='tptz',
            action='http://www.onvif.org/ver20/ptz/wsdl/ContinuousMove',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/ptz',
        )
        return response.status_code in (200, 202)

    def stop(
        self,
        profile_token: str,
        pan_tilt: bool = True,
        zoom: bool = True,
    ) -> bool:
        """Stoppt die Kamerabewegung."""
        body = self.soap.build_stop_request(profile_token, pan_tilt, zoom)
        response = self.soap.send_request(
            service_ns='tptz',
            action='http://www.onvif.org/ver20/ptz/wsdl/Stop',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/ptz',
        )
        return response.status_code in (200, 202)

    def get_nodes(self) -> List[Dict[str, str]]:
        """Gibt alle PTZ-Knoten zurück."""
        body = self.soap.build_get_nodes_request()
        response = self.soap.send_request(
            service_ns='tptz',
            action='http://www.onvif.org/ver20/ptz/wsdl/GetNodes',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/ptz',
        )
        root = self.soap.parse_response(response)

        nodes = []
        for node_elem in root.findall('.//Node'):
            nodes.append({
                'token': node_elem.get('token', ''),
                'name': node_elem.find('Name').text if node_elem.find('Name') is not None else '',
            })
        return nodes

    def get_configurations(self) -> List[Dict[str, str]]:
        """Gibt alle PTZ-Konfigurationen zurück."""
        body = self.soap.build_get_configurations_request()
        response = self.soap.send_request(
            service_ns='tptz',
            action='http://www.onvif.org/ver20/ptz/wsdl/GetConfigurations',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/ptz',
        )
        root = self.soap.parse_response(response)

        configs = []
        for config_elem in root.findall('.//PTZConfiguration'):
            configs.append({
                'token': config_elem.get('token', ''),
                'name': config_elem.find('Name').text if config_elem.find('Name') is not None else '',
            })
        return configs


class ImagingService:
    """ONVIF Imaging Service - Bildeinstellungen (Helligkeit, Kontrast, etc.)."""

    def __init__(self, soap: ONVIFSOAPClient):
        self.soap = soap

    def get_imaging_settings(self, source_token: str) -> Dict[str, Any]:
        """Gibt die aktuellen Bildeinstellungen zurück."""
        body = self.soap.build_get_imaging_settings_request(source_token)
        response = self.soap.send_request(
            service_ns='timg',
            action='http://www.onvif.org/ver20/imaging/wsdl/GetImagingSettings',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/imaging',
        )
        root = self.soap.parse_response(response)

        return {
            'brightness': self.soap.find_text(root, 'Brightness'),
            'color_saturation': self.soap.find_text(root, 'ColorSaturation'),
            'contrast': self.soap.find_text(root, 'Contrast'),
            'sharpness': self.soap.find_text(root, 'Sharpness'),
        }

    def set_imaging_settings(
        self,
        source_token: str,
        brightness: Optional[int] = None,
        color_saturation: Optional[int] = None,
        contrast: Optional[int] = None,
        sharpness: Optional[int] = None,
    ) -> bool:
        """Setzt Bildeinstellungen."""
        body = self.soap.build_set_imaging_settings_request(
            source_token, brightness, color_saturation, contrast, sharpness,
        )
        response = self.soap.send_request(
            service_ns='timg',
            action='http://www.onvif.org/ver20/imaging/wsdl/SetImagingSettings',
            body_xml=body,
            xaddr=self.soap.base_url + '/onvif/imaging',
        )
        return response.status_code in (200, 202)


class ONVIFCamera:
    """Hauptklasse für den ONVIF-Kamerazugriff unter Linux.

    Ersetzt die Funktionalität von onvif.discovery.dll und
    onvif.services_or_utils.dll für Linux-Systeme.

    Beispiel:
        cam = ONVIFCamera('192.168.1.100', 80, 'admin', 'password')
        info = cam.device.get_device_information()
        profiles = cam.media.get_profiles()
        cam.ptz.continuous_move(profiles[0]['token'], velocity_x=0.5)
    """

    def __init__(
        self,
        host: str,
        port: int = 80,
        username: Optional[str] = None,
        password: Optional[str] = None,
        auth: str = 'digest',
        timeout: int = 10,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password

        self.soap = ONVIFSOAPClient(
            host=host,
            port=port,
            username=username,
            password=password,
            auth=auth,
            timeout=timeout,
        )

        self.device = DeviceService(self.soap)
        self.media = MediaService(self.soap)
        self.ptz = PTZService(self.soap)
        self.imaging = ImagingService(self.soap)

    def discover_services(self) -> Dict[str, str]:
        """Ermittelt die XAddrs aller verfügbaren Dienste über GetServices."""
        services = self.device.get_services()
        result = {}
        for svc in services:
            ns = svc.get('namespace', '')
            xaddr = svc.get('xaddr', '')
            if 'device' in ns.lower():
                result['device'] = xaddr
            elif 'media' in ns.lower():
                result['media'] = xaddr
            elif 'ptz' in ns.lower():
                result['ptz'] = xaddr
            elif 'imaging' in ns.lower():
                result['imaging'] = xaddr
            elif 'events' in ns.lower():
                result['events'] = xaddr
        return result

    def get_info(self) -> Dict[str, str]:
        """Gibt grundlegende Geräteinformationen zurück."""
        return self.device.get_device_information()

    def get_capabilities(self) -> Dict[str, str]:
        """Gibt Gerätefähigkeiten zurück."""
        return self.device.get_capabilities()

    def get_profiles(self) -> List[Dict[str, str]]:
        """Gibt alle Media-Profile zurück."""
        return self.media.get_profiles()

    def get_stream_uri(
        self,
        profile_token: str,
        protocol: str = 'RTSP',
    ) -> Optional[str]:
        """Gibt die Stream-URI zurück."""
        return self.media.get_stream_uri(profile_token, protocol)

    def continuous_move(
        self,
        profile_token: str,
        velocity_x: float = 0.0,
        velocity_y: float = 0.0,
        velocity_zoom: float = 0.0,
    ) -> bool:
        """Setzt die Kamera in Bewegung."""
        return self.ptz.continuous_move(profile_token, velocity_x, velocity_y, velocity_zoom)

    def stop(self, profile_token: str) -> bool:
        """Stoppt die Kamerabewegung."""
        return self.ptz.stop(profile_token)