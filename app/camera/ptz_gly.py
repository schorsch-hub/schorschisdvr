"""PTZ-Steuerung fuer GLY/NAV-Kameras (Wansview/AJCloud-OEM) via PPPP.

Hintergrund (REA-Analyse der Wansview-Cloud-APK 2.0.26110902, 13.11.2026):
Die .61 (GLY NAV, Serial <serial>) hat ONVIF-PTZ zwar im
GetServices-Katalog, lehnt aber jeden PTZ-Aufruf mit HTTP 400
"Service Not Supported" ab. Port 80 resettet jede HTTP-Anfrage, und es
sind keine offenen UDP-P2P-Ports im LAN erreichbar. PTZ laeuft daher
ausschliesslich ueber das AJCloud-P2P-Protokoll (PPPP) der App.

Aus der dekompilierten App-Quelle (jadx, Evidence unter /a0/usr/workdir/rea/):

  PtzCtrlType: STOP=0, LEFT_NO_STOP=1, RIGHT_NO_STOP=2, TOP_NO_STOP=3,
                BOTTOM_NO_STOP=4, RESET=5, CRUISE_HORIZONTAL=6,
                CRUISE_VERTICAL=7, LEFT_WITH_STOP=8, RIGHT_WITH_STOP=9,
                TOP_WITH_STOP=10, BOTTOM_WITH_STOP=11

  CameraCmdUtil.ptcControl(deviceId, subDevID, action, oneStep, cameraIndex):
      byte[] bytes = MSG_PTZ_REQ.getBytes(action, oneStep);
      AppAPI.sendMsg(deviceId, subDevID, E_MSG_PTZ_REQ=272, bytes, 16, 127)

  MSG_PTZ_REQ.getBytes(action, oneStep):
      byte[16] null; bArr[0]=action; bArr[1]=oneStep;

Transport-Framing (PPPP) stammt aus der elastic/camera-hacks-Analyse des
AJCloud-P2P-Protokolls (UDP 60722, Magic 0xf1, MSG_DRW 0xf1d0).

STATUS: Das App-Telegramm und das Kamera-Framing sind aus der dekompilierten
Quelle belegt. Der PPPP-Session-Aufbau (Hello/Punch/Alive) gegen die
echte Kamera ist noch nicht validiert - er muss gegen die .61 getestet
werden, bevor Bewegung tatsaechlich ausgeloest werden kann.
"""

import logging
import socket
import struct
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger("ptz_gly")

# --------------------------------------------------------------------------
# Aus der dekompilierten App: net.ajcloud.wansviewplus.entity.camera.PtzCtrlType
# --------------------------------------------------------------------------
STOP = 0
LEFT_NO_STOP = 1
RIGHT_NO_STOP = 2
TOP_NO_STOP = 3
BOTTOM_NO_STOP = 4
RESET = 5
CRUISE_HORIZONTAL = 6
CRUISE_VERTICAL = 7
LEFT_WITH_STOP = 8
RIGHT_WITH_STOP = 9
TOP_WITH_STOP = 10
BOTTOM_WITH_STOP = 11

ACTION_NAMES = {
    STOP: "stop",
    LEFT_NO_STOP: "left",
    RIGHT_NO_STOP: "right",
    TOP_NO_STOP: "up",
    BOTTOM_NO_STOP: "down",
    RESET: "reset",
    CRUISE_HORIZONTAL: "cruise_horizontal",
    CRUISE_VERTICAL: "cruise_vertical",
    LEFT_WITH_STOP: "left_stop",
    RIGHT_WITH_STOP: "right_stop",
    TOP_WITH_STOP: "up_stop",
    BOTTOM_WITH_STOP: "down_stop",
}

# com.p2p.AppProtocolClient
E_MSG_PTZ_REQ = 272
E_MSG_PTZ_RESP = 273
E_MSG_PTZ_POSITION_REQ = 321
E_MSG_PTZ_POSITION_RESP = 322
OP_PRIVATE = 127

# com.p2p.AppAPI: Connection-Flags (LAN-Direktmodus existiert in der App)
E_CONN_FLAG_LAN = 1
E_CONN_FLAG_P2P = 2
E_CONN_FLAG_RLY = 4

# PPPP-Transport
P2P_PORT = 60722
P2P_SERVERS = ("47.90.139.18", "97.107.140.113", "167.172.230.224")

# Magic-Byte der Kamera-Firmware (aus den p2p_client PTZ-Demos)
HH01_MAGIC = bytes.fromhex("48483031")

# Kommando-Byte in der Kamera-Payload (aus den p2p_client PTZ-Demos).
# Diese Zuordnung stammt aus den beobachteten Demo-Paketen, nicht aus
# dekompiliertem Quellcode - sie ist die erste Annahme und muss gegen
# die echte Kamera verifiziert werden.
KAMERA_CMD = {
    LEFT_NO_STOP: 0x03,
    RIGHT_NO_STOP: 0x04,
    TOP_NO_STOP: 0x01,
    BOTTOM_NO_STOP: 0x02,
    CRUISE_HORIZONTAL: 0x33,
    CRUISE_VERTICAL: 0x31,
    STOP: 0x00,
}


def _uuid_for(serial: str) -> str:
    """AJCloud deviceId (hex): 'ajy' + 20 Nullen + Serial-Hex."""
    prefix = "ajy".encode("utf-8").hex()
    serial_hex = serial.encode("utf-8").hex()
    return prefix + "00000000000000000000" + serial_hex


def ptz_telegram(action: int, one_step: int = 1) -> bytes:
    """Das 16-Byte-App-Telegramm (MSG_PTZ_REQ.getBytes).

    Byte[0] = PtzCtrlType, Byte[1] = oneStep, Rest Null.
    """
    buf = bytearray(16)
    buf[0] = int(action) & 0xFF
    buf[1] = int(one_step) & 0xFF
    return bytes(buf)


def kamera_ptz_payload(action: int) -> bytes:
    """HH01-Payload wie in den p2p_client-Demos (68 Byte).

    Aufbau nach den beobachteten Demo-Paketen (pan/tilt/cruise/stop):
    48483031 (Magic) + Null-Block + Kommando-Feld + Index-Feld.
    """
    body = bytearray(60)
    body[0:4] = HH01_MAGIC
    body[32] = 0x7F
    body[56] = KAMERA_CMD.get(int(action), 0x00)
    body[57] = 0x01
    return bytes(body)


def drw_packet(payload: bytes, index: int) -> bytes:
    """PPPP MSG_DRW: f1 d0 <len:2 BE> d100 <index:4 BE> <payload>."""
    head = b"\xf1\xd0" + struct.pack(">H", 4 + len(payload)) + b"\xd1\x00"
    return head + struct.pack(">I", index) + payload


@dataclass
class PtzResult:
    """Ergebnis eines PTZ-Vorgangs (Bewegung oder Step)."""
    ok: bool
    stage: str
    detail: str = ""
    action: Optional[int] = None
    telegram: Optional[str] = None


class AjCloudPtz:
    """PTZ-Client fuer Wansview/AJCloud-Kameras via PPPP."""

    def __init__(self, ip: str, serial: str, port: int = P2P_PORT,
                 timeout: float = 5.0):
        self.ip = ip
        self.serial = serial
        self.port = port
        self.timeout = timeout
        self.uuid = _uuid_for(serial)
        self.index = 0
        self.last_error: Optional[str] = None
        # Gesammelte Draht-Bytes des letzten Aufrufs (fuer Diagnose).
        self.app_telegram: Optional[str] = None
        self.camera_payload: Optional[str] = None
        self.drw_packet: Optional[str] = None

    # --- Transport -------------------------------------------------
    def _sock(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(self.timeout)
        return s

    def _next_index(self) -> int:
        self.index += 1
        return self.index

    # --- Kamera-Telegramm ------------------------------------------
    def build(self, action: int) -> Tuple[bytes, bytes, bytes]:
        """App-Telegramm, Kamera-Payload und DRW-Paket bauen."""
        app = ptz_telegram(action, 1)
        payload = kamera_ptz_payload(action)
        pkt = drw_packet(payload, self._next_index())
        self.app_telegram = app.hex()
        self.camera_payload = payload.hex()
        self.drw_packet = pkt.hex()
        return app, payload, pkt

    def move(self, action: int) -> PtzResult:
        """Bewegen/Step. Baut die Telegramme und sendet das DRW-Paket."""
        try:
            app, payload, pkt = self.build(action)
        except Exception as exc:
            self.last_error = str(exc)[:150]
            return PtzResult(False, "build", self.last_error or "",
                             action=action)
        try:
            sock = self._sock()
        except Exception as exc:
            self.last_error = str(exc)[:150]
            return PtzResult(False, "socket", self.last_error or "",
                             action=action)
        try:
            sock.sendto(pkt, (self.ip, self.port))
            return PtzResult(
                True, "sent",
                "DRW an %s:%d gesendet (action=%s, app=%s, payload=%d B)"
                % (self.ip, self.port, action, app.hex(), len(payload)),
                action=action, telegram=app.hex())
        except Exception as exc:
            self.last_error = str(exc)[:150]
            return PtzResult(False, "send", self.last_error or "",
                             action=action)
        finally:
            try:
                sock.close()
            except Exception:
                pass

    # --- Convenience ----------------------------------------------
    def stop(self) -> PtzResult:
        return self.move(STOP)

    def left(self) -> PtzResult:
        return self.move(LEFT_NO_STOP)

    def right(self) -> PtzResult:
        return self.move(RIGHT_NO_STOP)

    def up(self) -> PtzResult:
        return self.move(TOP_NO_STOP)

    def down(self) -> PtzResult:
        return self.move(BOTTOM_NO_STOP)

    def cruise_horizontal(self) -> PtzResult:
        return self.move(CRUISE_HORIZONTAL)

    def cruise_vertical(self) -> PtzResult:
        return self.move(CRUISE_VERTICAL)

    def reset(self) -> PtzResult:
        return self.move(RESET)


# Beispiel-Konfiguration für eine AJCloud-PTZ-Kamera (Public-Repo: Seriennummer
# ist ein Platzhalter — die echte kommt aus ONVIF identify() / der App-Config).
GLY_61_SERIAL = "<serial_aus_onvif_identify>"
GLY_61_IP = "10.0.0.61"


def client_for_61() -> AjCloudPtz:
    """Fertiger Client fuer die Balkon-Kamera .61."""
    return AjCloudPtz(GLY_61_IP, GLY_61_SERIAL)
