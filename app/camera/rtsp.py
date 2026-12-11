"""RTSP-Kamera-Modul: Stream-Probe, ffmpeg-Verwaltung, MJPEG-Relay.

Baustein 1 des SchorschisDVR:
- Stream-Inspection (Codec, Auflösung, FPS) via ffprobe
- FFmpeg-Prozessmanagement als Subprozess (kein dauerhaftes Python-Decoding)
- Zwei Ausgabemodi: MJPEG (Browser-kompatibel) und HLS-Segmente
- Health-Monitoring mit Auto-Restart
"""

import asyncio
import logging
import shutil
import subprocess
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from camera.token_refresh import load_credential  # noqa: E402

logger = logging.getLogger("camera")


# Proxy-Resolver (Stufe 2, 11.12.): app.py hängt hier die zentrale
# MediaMTX-Consumer-Auflösung ein (consumer_url/consumer_args).
# Default = Direkt-Kamera (kein Proxy) — das Modul bleibt standalone
# lauffähig (Tests, Diagnose-Skripte). Die App setzt die Hooks nach
# Instanziierung von CameraManager.
def consumer_url(cam, background: bool = False) -> str:
    return resolve_background_url(cam) if background \
        else rtsp_url_with_creds(cam)


def consumer_args(cam) -> list:
    return rtsp_args(cam)


# Proxy-Anbindung (Stufe 2): Lazy-Import, weil proxy.py seinerseits
# rtsp_url_with_creds aus diesem Modul zieht (Zirkularität).
def _proxy_configured(cam_id: str) -> bool:
    """Ist ein MediaMTX-Proxy-Pfad für diese Kamera eingerichtet?

    Lazy/fail-safe: Fehler (Proxy-Modul fehlt, API weg) → False →
    Consumer laufen direkt (nie komplett blind)."""
    try:
        from camera import proxy as _proxy
        return _proxy._proxy_path_configured(cam_id)
    except Exception:
        return False


def _proxy_rtsp(cam_id: str) -> str:
    from camera import proxy as _proxy
    return f"{_proxy.MMTX_RTSP}/{_proxy.proxy_path(cam_id)}"




class StreamState(str, Enum):
    STOPPED = "stopped"
    CONNECTING = "connecting"
    RUNNING = "running"
    ERROR = "error"


@dataclass
class StreamInfo:
    width: int = 0
    height: int = 0
    fps: float = 0.0
    codec: str = ""
    bitrate_kbps: int = 0
    has_audio: bool = False


@dataclass
class Camera:
    id: str
    name: str
    rtsp_url: str
    state: StreamState = StreamState.STOPPED
    info: StreamInfo = field(default_factory=StreamInfo)
    error: Optional[str] = None
    mjpeg_process: Optional[asyncio.subprocess.Process] = None
    hls_process: Optional[asyncio.subprocess.Process] = None
    started_at: Optional[float] = None
    restart_count: int = 0
    # stderr-Abgrab-Tasks: halten den Pipe-Puffer leer (siehe _drain_stderr)
    mjpeg_drain: Optional[asyncio.Task] = None
    hls_drain: Optional[asyncio.Task] = None
    # Letzte stderr-Zeilen des jeweiligen Prozesses (für Watchdog-Diagnose)
    mjpeg_stderr_tail: Optional[str] = None
    # MJPEG-Fan-out (8.11.): EIN Reader-Task pro Kamera liest die stdout-Pipe
    # und verteilt komplette JPEG-Frames an alle angeschlossenen Clients.
    # Vorher las JEDER Client selbst aus proc.stdout — bei zwei Lesern auf
    # derselben Pipe war der zweite sofort tot: "read() called while another
    # coroutine is already waiting for incoming data", null Frames. Genau das
    # passierte, als ein Test-curl und ein Browser gleichzeitig zusahen.
    mjpeg_queues: List = field(default_factory=list)
    mjpeg_reader: Optional[asyncio.Task] = None
    hls_stderr_tail: Optional[str] = None
    # Stall-Erkennung (8.11.): wann kam zuletzt ein Frame vom ffmpeg, und
    # wann hat zuletzt ein Client zugeguckt. Siehe _watchdog().
    last_frame_at: Optional[float] = None
    client_seen_at: Optional[float] = None
    # Anzahl offener MJPEG-Verbindungen. Entscheidend für den Watchdog:
    #   active_clients > 0 + kein Frame  → Kamera hängt, NEUSTART (lohnt sich)
    #   active_clients == 0              → keiner schaut zu, FREIGEBEN
    # Ohne diesen Zähler würde ein suspendierter Tab (Laptop-Deckel zu, aber
    # Verbindung offen) als "Kamera hängt" fehlgedeutet → sinnloser
    # Restart-Churn, und die Kamere irgendwann "voll".
    active_clients: int = 0
    # HLS-Watchdog (11.11.): Wann hat zuletzt ein HLS-Client eine Playlist
    # oder ein Segment geholt (Idle-Erkennung), wann lief der HLS-Start,
    # wann das jüngste Segment, und der letzte HLS-Fehler.
    # hls_error getrennt von error: das MJPEG-Watchdog-Layer und das
    # HLS-Layer schreiben sonst gegenseitig ihre Meldung weg.
    hls_client_seen_at: Optional[float] = None
    hls_started_at: Optional[float] = None
    hls_last_segment_at: Optional[float] = None
    hls_error: Optional[str] = None
    # Token-Refresh (11.11., GLY/NAV .61): Manche ONVIF-Kameras liefern eine
    # Stream-URI mit Token, das nur befristet gilt (.61: 50 Minuten). Ein
    # adoptierter Eintrag mit statischer URL würde still aussteigen, sobald
    # das Token ausläuft. Steht hier eine IP, holt _spawn_mjpeg vor jedem
    # Start eine frische URI (GetProfiles → Token → GetStreamUri).
    # token_cred_file: Datei mit PW=/USER_61=-Zeilen, chmod 600, NICHT im
    # Repo (siehe setup_creds.sh). Schlägt der Refresh fehl, läuft der Start
    # mit der alten URI weiter (fail-open, lieber degradiert als kein Bild).
    token_ip: Optional[str] = None
    token_port: int = 8899
    token_cred_file: Optional[str] = None
    # RTSP-Transport (11.11., .61-Fund): Die GLY/NAV liefert über TCP nur
    # "Connection refused" / "Invalid data", über UDP dagegen 2304x1296
    # (volle ffprobe-Diagnose). Default TCP — die .59 und mediamtx laufen
    # damit stabil. Pro Kamera umschaltbar via 'rtsp_transport' in der
    # Config (".61" läuft seit dem Fund per UDP).
    rtsp_transport: str = "tcp"
    # ONVIF/PTZ-Port (26.11., Tapo .66): die Tapo hat ONVIF NICHT auf
    # 8899, sondern auf 2020 — ohne dieses Feld liefe PTZ gegen 8899
    # und scheiterte still. Optional; Default 8899 (Altbewährt).
    onvif_port: Optional[int] = None
    # Reachability (20.11.): Online-Badge im Kamera-Menü. Wird vom
    # ReachabilityProber gesetzt (TCP-Ping auf den RTSP-Port alle 60s).
    # None = noch nie geprüft (z. B. kurz nach dem Start).
    reachable: Optional[bool] = None
    last_probe_at: Optional[float] = None
    # Power + Stream-Auswahl (15.11., Mikes Wunsch): Kamera-Dialog im UI.
    # enabled ist persistent (Autostart-Entscheid beim App-Start), streams
    # merkt sich gefundene Alternativ-URLs für die Auswahlbox.
    enabled: bool = True
    streams: List[dict] = field(default_factory=list)
    # Hintergrund-Stream (27.11., Tapo .66): URL für ALLE Hintergrund-Consumer
    # (KI, Rolling-Aufnahme, Alarm-Post-Buffer, Echtzeit-Ton), losgelöst von
    # der Vorschau-URL. Hintergrund: Kameras wie die Tapo C500 erlauben nur
    # WENIGE parallele RTSP-Sessions pro Stream — 2× stream1 = die Kamera
    # kickt die ältere (Test: KI starb per EOF, Vorschau lief weiter).
    # stream2 (Substream) hat genug Platz für mehrere Sessions (Test: 1×s1 +
    # 2×s2 parallel stabil). None = AUTO: sub_stream_url() räumt aus den
    # bekannten Stream-Varianten ein passendes Substream aus, sonst Hauptstream.
    background_stream_url: Optional[str] = None
    # Pro-Kamera-Credential-Datei (16.11.): creds/<cam_id>.env im Bind-Mount
    # (USER=/PW=, chmod 600). Lesepriorität vor der Legacy-.glynav.env —
    # siehe camera/creds_store.py.
    cred_file: Optional[str] = None
    # Live-View-Einstellungen (16.11., Mikes Wunsch): Auflösung + FPS des
    # VIEW-Kanals (MJPEG), pro Kamera. Der ffmpeg-Filter senkt Dekodierung
    # und Pipe-Last VOR dem Relay — genau wie ki_fps bei der KI. None =
    # Global-Default (max_width) bzw. volle Quell-Framerate.
    view_width: Optional[int] = None
    view_fps: Optional[float] = None
    # MediaMTX-Zentral-Proxy (11.12., Stufe 2): pro Kamera aktiv/inaktiv.
    # None = Global-Default (an). False = diese Kamera läuft klassisch
    # direkt (kein MediaMTX-Pfad), z. B. weil sie einen exotischen Stream
    # braucht, den der Proxy nicht sauber durchreicht.
    proxy_enabled: Optional[bool] = None
    # --- KI-Panel-Einstellungen (6.12., Mikes Auftrag) -----------------
    # Pro Kamera persistiert — vorher lebten conf/Trigger/Alarm-Record
    # nur im RAM des YoloManagers und starben mit jedem Neustart. Die UI
    # zeigte danach Defaults statt der eingestellten Werte.
    ki_conf: Optional[float] = None
    ki_classes: Optional[List[str]] = None
    ki_cooldown_s: Optional[float] = None
    ki_auto_record: Optional[bool] = None
    ki_trigger_classes: Optional[List[str]] = None
    ki_fps: Optional[float] = None
    ki_post_buffer_s: Optional[float] = None

    @property
    def host(self) -> Optional[str]:
        """IP/Hostname aus der RTSP-URL (für den Reachability-Ping)."""
        from camera.ptz import parse_rtsp_url
        return parse_rtsp_url(self.rtsp_url or "")


def _ffmpeg_path() -> str:
    path = shutil.which("ffmpeg")
    if path:
        return path
    for candidate in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("ffmpeg nicht gefunden")


def _ffprobe_path() -> str:
    path = shutil.which("ffprobe")
    if path:
        return path
    for candidate in ("/usr/bin/ffprobe", "/usr/local/bin/ffprobe"):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError("ffprobe nicht gefunden")


async def probe_stream(rtsp_url: str, timeout: float = 8.0) -> StreamInfo:
    """Stream-Metadaten via ffprobe auslesen (Codec, Auflösung, FPS)."""
    info = StreamInfo()
    cmd = [
        _ffprobe_path(),
        "-v", "error",
        "-rtsp_transport", "tcp",
        "-analyzeduration", "2000000",
        "-probesize", "2000000",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        "-timeout", str(int(timeout * 1_000_000)),
        rtsp_url,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout + 3)
        import json
        data = json.loads(stdout.decode("utf-8", errors="replace"))
        streams = data.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        info.has_audio = any(s.get("codec_type") == "audio" for s in streams)
        if video:
            info.codec = video.get("codec_name", "")
            info.width = int(video.get("width", 0) or 0)
            info.height = int(video.get("height", 0) or 0)
            fps_raw = video.get("avg_frame_rate", "0/1")
            try:
                num, _, den = fps_raw.partition("/")
                info.fps = round(float(num) / float(den or 1), 2)
            except (ValueError, ZeroDivisionError):
                info.fps = 0.0
        fmt = data.get("format", {})
        try:
            info.bitrate_kbps = int(fmt.get("bit_rate", 0) or 0) // 1000
        except (ValueError, TypeError):
            info.bitrate_kbps = 0
    except asyncio.TimeoutError:
        logger.warning("ffprobe Timeout für %s", rtsp_url)
    except Exception as exc:
        logger.warning("ffprobe Fehler für %s: %s", rtsp_url, exc)
    return info


def camera_credentials(cam: "Camera") -> Tuple[Optional[str], Optional[str]]:
    """User/Passwort einer Kamera nach Lesepriorität.

    1. cam.cred_file (pro-Kamera-Datei, USER=/PW=)
    2. cam.token_cred_file (Legacy .glynav.env, USER_61=/PW=)
    """
    from camera import creds_store
    if cam.cred_file:
        u, w = creds_store.load(cam.cred_file)
        if u and w:
            return u, w
    if cam.token_cred_file:
        u = load_credential(cam.token_cred_file, "USER_61", "")
        w = load_credential(cam.token_cred_file, "PW", "")
        return (u or None, w or None)
    return None, None


def _url_has_query_credentials(url: str) -> bool:
    """Stecken die Credentials schon als Query-Parameter in der URL?

    Hikvision/XM535-Klasse (Garten-.252, 6.12.):
    rtsp://host/user=NAME_password=PASS_channel=0_stream=0&onvif=0.sdp?real_stream
    Solche Kameras kennen KEIN user:pw@-Userinfo — blindes Vorsetzen
    macht die URL kaputt ("Operation not permitted").

    ACHTUNG Fallstrick (eigener Unit-Test hat es bewiesen): Die Creds
    können im PFAD stehen, das echte Query-Trennzeichen kommt DANACH
    (…&onvif=0.sdp?real_stream). Deshalb nicht nur hinter dem ? suchen,
    sondern den ganzen String nach rtsp://<host>:/<port> durchsuchen.
    """
    if not url:
        return False
    tail = url.lower()
    # Host+Port abtrennen, dann im Rest (Pfad+Query) suchen — so kann das
    # Trennzeichen sitzen wo es will.
    m = re.match(r"rtsp://[^/]+/(.*)", tail)
    if m:
        tail = m.group(1)
    return ("user=" in tail and "password=" in tail)


def rtsp_url_with_creds(cam: "Camera", url: Optional[str] = None) -> str:
    """Stream-URI einer Kamera, bei Bedarf mit Credentials als Userinfo.

    Hintergrund (GLY/NAV .61, 11.11.): Die Kamera liefert über GetStreamUri
    eine URI MIT Token, aber OHNE Credentials. Ohne user:pw@ lehnt sie den
    Stream ab (rc=145/183 über TCP, und auch über UDP). Der erfolgreiche
    ffprobe-Lauf hatte die Credentials in der URI.

    WICHTIG: cam.rtsp_url selbst bleibt OHNE Credentials — sonst würden sie
    beim nächsten save_config in die config.json geschrieben. Hier wird nur
    ein lokaler String für den ffmpeg-Aufruf gebaut.

    Kameras ohne token_cred_file (also ohne ONVIF-Credentials) bekommen ihre
    URL unverändert zurück.
    """
    url = url if url is not None else (cam.rtsp_url or "")
    if (not cam.cred_file and not cam.token_cred_file) or "@" in url:
        return url
    # 6.12. (Garten-.252, Live-Test): Credentials können schon IN der URL
    # stecken — Hikvision/XM-Klasse nimmt sie als Query-Parameter
    # (user=…&password=…), nicht als user:pw@-Userinfo. Wer dann trotzdem
    # user:pw@ vorsetzt, baut eine Kamel-URL, die die Kamera ablehnt
    # ("Operation not permitted" — bewiesen: ffprobe mit Query-Form läuft,
    # Segmentierer mit @-Form stirbt; Rolling/Motion/KI traf es alle).
    # Erkennung: urlquery-Form ⟹ unverändert lassen.
    if _url_has_query_credentials(url):
        return url
    user, passwd = camera_credentials(cam)
    if not user or not passwd:
        return url
    return url.replace("rtsp://", "rtsp://" + user + ":" + passwd + "@", 1)


def sub_stream_url(cam: "Camera") -> Optional[str]:
    """URL des Substreams (720p/etc.) aus den bekannten Stream-Varianten.

    27.11., Tapo .66: Kameras wie die Tapo C500 erlauben nur wenige
    parallele RTSP-Sessions pro Stream — 2× stream1 kickt die ältere
    (Test: KI starb per EOF, Vorschau lief weiter). stream2 (Substream)
    hat genug Platz für mehrere Sessions (Test: 1×s1 + 2×s2 parallel
    stabil). Die Vorschau bleibt auf stream1; alle Hintergrund-Consumer
    ziehen den Substream — vorausgesetzt, die Kamera hat einen.

    Erkennung: streams[]-Eintrag mit /stream2-Pfad oder „stream2“ in der
    URL (Tapo/NV-Notation). Sonst None → Consumer fällt auf die
    Hauptstream-URL zurück (Verhalten wie vorher).
    """
    for s in (getattr(cam, "streams", None) or []):
        url = str(s.get("url") or "")
        path = str(s.get("path") or "")
        if not url.lower().startswith("rtsp"):
            continue
        if path == "/stream2" or "stream2" in url:
            return url
    return None


def probe_fallback_urls(cam: "Camera") -> list:
    """Alternative URLs für den Probe-Fallback (5.12., Garten .252).

    Kameras wie die Hikvision-Klasse (`.252`) erlauben auf dem HAUPTstream
    (stream=0) nur eine RTSP-Session: hält die Vorschau (MJPEG/HLS) ihn,
    wird jede weitere Verbindung mit „Operation not permitted" abgewiesen
    (bewiesen: ffprobe stream=0 scheitert, stream=1 liefert 640x720 HEVC).
    Der Probe muss dann den Substream fragen, sonst liefert er null Infos.

    Quellen (in Reihenfolge):
    1. sub_stream_url() — Tapo/NV-Notation (streams[]-Eintrag, /stream2)
    2. Hikvision-Notation: stream=0 → stream=1 in der Haupt-URL
    """
    urls: list = []
    sub = sub_stream_url(cam)
    if sub:
        urls.append(sub)
    # 6.12.: gleiche Hikvision-Notation wie resolve_background_url —
    # eine Helfer-Funktion statt zweier Kopien.
    sub = _hikvision_substream(cam)
    if sub:
        urls.append(sub)
    return urls


def _hikvision_substream(cam: "Camera") -> Optional[str]:
    """Substream per Hikvision-Notation (stream=0 → stream=1).

    Garten-.252 (6.12.): Die Auto-Discovery hat keinen streams[]-Eintrag
    mit /stream2 gefunden, die URL trägt aber stream=0. Der Substream
    existiert real (live gemessen: hevc 640x720 @ 12 fps) und hat Platz
    für weitere Sessions. None, wenn die URL die Notation nicht hat.
    """
    main = cam.rtsp_url or ""
    if "stream=0" in main:
        return main.replace("stream=0", "stream=1", 1)
    return None


def resolve_background_url(cam: "Camera", use_proxy: bool = True) -> str:
    """URL für ALLE Hintergrund-Consumer (KI, Rolling, Alarm, Ton).

    Priorität: explizites background_stream_url → AUTO (Substream, falls
    vorhanden) → Hauptstream. Credentials werden wie bei der Vorschau
    ergänzt (rtsp_url_with_creds übernimmt das).

    use_proxy=False (Proxy-Quelle!): liefert IMMER die Kamera-URL, nie
    die lokale MediaMTX-URL — sonst würde MediaMTX sich selbst als
    Quelle eintragen (Endlosschleife).
    """
    explicit = getattr(cam, "background_stream_url", None)
    if explicit:
        return rtsp_url_with_creds(cam, url=explicit)
    auto = sub_stream_url(cam)
    if auto:
        return rtsp_url_with_creds(cam, url=auto)
    # 6.12. (Garten-.252): Kameras ohne streams[]-Eintrag, deren URL aber
    # die Hikvision-Notation stream=0 trägt, haben real einen Substream
    # (stream=1, live gemessen: hevc 640x720). Background-Consumer
    # (Rolling/Motion/KI) sollen den nehmen — sonst beißen sie sich mit
    # der Vorschau um die EINZELNE Hauptstream-Session.
    auto = _hikvision_substream(cam)
    if auto:
        return rtsp_url_with_creds(cam, url=auto)
    # Stufe 2: Proxy-Pfad → alle Consumer ziehen lokal von MediaMTX.
    # Die Auswahl (Haupt/Substream) ist bereits in der Proxy-Quelle
    # getroffen — hier nur noch die lokale URL.
    if use_proxy and _proxy_configured(cam.id):
        return _proxy_rtsp(cam.id)
    return rtsp_url_with_creds(cam)


def rtsp_args(cam: "Camera") -> list:
    """Transport-Argumente für ffmpeg/ffprobe je Kamera.

    Default TCP (stabil mit .59 und mediamtx). Die .61 läuft ebenfalls über
    TCP — der 11.11.-Fund war fehlende Userinfo, NICHT der Transport
    (TCP und UDP liefern beide 2304x1296, sobald user:pw@ in der URI steht).
    Pro Kamera umschaltbar für Fälle, die UDP brauchen.
    """
    # Im Proxy-Modus ist der Consumer-Transport IMMER tcp (lokaler
    # MediaMTX-RTSP-Server). Die Kamera-Transportwahl (z. B. UDP bei
    # der .61) betrifft nur die MediaMTX-zu-Kamera-Verbindung.
    if _proxy_configured(cam.id):
        return ["-rtsp_transport", "tcp"]
    transport = (cam.rtsp_transport or "tcp").lower()
    if transport not in ("tcp", "udp", "udp_multicast", "http"):
        transport = "tcp"
    return ["-rtsp_transport", transport]


class CameraManager:
    """Verwaltet alle Kameras: Start/Stop von MJPEG- und HLS-Ausgaben.

    MJPEG-Watchdog (Auto-Restart): Pro Kamera läuft ein Task, der den
    ffmpeg-Prozess überwacht. Stirbt er unerwartet, wird er mit exponentiellem
    Backoff (1s -> 2 -> 4 -> … max 30s) neu gestartet. Gewollte Stopps
    (stop_mjpeg, stop_all, Kamera löschen) beenden den Watchdog.
    """

    def __init__(self, recordings_dir: Path, max_width: int = 1280,
                 watchdog_max_restarts: int = 0,
                 watchdog_backoff_max_s: float = 30.0,
                 stall_timeout_s: float = 30.0,
                 idle_no_client_s: float = 60.0,
                 start_frame_timeout_s: float = 60.0,
                 hls_segment_time: int = 2,
                 hls_window_segments: int = 30):
        self.cameras: Dict[str, Camera] = {}
        # Stufe 2: Callback nach Token-Refresh (Proxy-Quelle aktualisiert).
        # app.py hängt proxy_sync_camera(cam) ein (async callable).
        self.on_url_change = None
        self.recordings_dir = Path(recordings_dir)
        self.hls_dir = self.recordings_dir / "hls"
        self.max_width = max_width
        self.hls_dir.mkdir(parents=True, exist_ok=True)
        # Watchdog-Infrastruktur
        self._watchdogs: Dict[str, asyncio.Task] = {}
        self._watchdog_wanted: Dict[str, bool] = {}   # gewollt laufen?
        self._restart_counts: Dict[str, int] = {}
        # HLS-Watchdog (11.11.): getrennte Infrastruktur, weil HLS andere
        # Abbruch-Arten hat (Datei-Segmente statt Frames in einer Pipe) und
        # ein eigener „gewollt"-Zustand. Bewusst nicht mit MJPEG vereint:
 # der MJPEG-Watchdog hat seine Fallen (Idle vor Stall, eigener Task)
        # live gelernt — den würde ein gemeinsamer Loop sofort gefährden.
        self._hls_watchdogs: Dict[str, asyncio.Task] = {}
        self._hls_watchdog_wanted: Dict[str, bool] = {}
        self._hls_restart_counts: Dict[str, int] = {}
        # Start-Sperre pro Kamera: verhindert, dass zwei parallele
        # /mjpeg/start-Aufrufe (Doppelklick, oder Auto-Play + altes Grid-Raster)
        # sich gegenseitig killen und JEWEILS ihren eigenen ffmpeg starten.
        # Der überlebende Zweig überschrieb cam.mjpeg_process, der andere
        # Prozess lief als Waise weiter — genau diese Waisen haben die
        # Kamera-Verbindungen aufgefressen.
        self._start_locks: Dict[str, asyncio.Lock] = {}
        self.watchdog_max_restarts = watchdog_max_restarts   # 0 = unbegrenzt
        self.watchdog_backoff_max_s = watchdog_backoff_max_s
        # Stall-Schwelle: kommt in diesem Zeitraum kein Frame mehr, gilt der
        # Stream als hängend (Kamera schweigt / TCP halb offen) und wird
        # neu gestartet. Prozess-Tod hat der Watchdog schon immer erkannt —
        # dieser Fall blieb bisher liegen (wait() kehrt nie zurück).
        self.stall_timeout_s = max(5.0, float(stall_timeout_s))
        # Ohne Client wird der Stream nach dieser Zeit beendet: niemand liest
        # die stdout-Pipe, ffmpeg blockiert nach 64 KB und hält trotzdem die
        # Kamera-Verbindung. Genau dieses Muster war am 8.11. der Zombie.
        self.idle_no_client_s = max(10.0, float(idle_no_client_s))
        # No-Frame-Timeout beim Start (18.11., .61-Hang): Wenn ein Stream
        # innerhalb dieses Fensters nach dem Start KEINEN Frame liefert,
        # startet der Watchdog neu — unabhängig von Clients. Genau das
        # Muster, das die .61 am 18.11. hatte: ffmpeg "lief" formal, aber
        # die Kamera antwortete nicht (Flap) → stiller Hang bis zum Idle-
        # Timeout, solange kein Viewer da war.
        self.start_frame_timeout_s = max(15.0, float(start_frame_timeout_s))
        # HLS: Segmentlänge + DVR-Fenster (Segmente x Segmentlänge)
        self.hls_segment_time = max(1, int(hls_segment_time))
        self.hls_window_segments = max(3, int(hls_window_segments))

    @property
    def hls_window_seconds(self) -> int:
        """DVR-Fenster in Sekunden (Segmentlänge x Fenstersegmente)."""
        return self.hls_segment_time * self.hls_window_segments

    async def _stream_has_audio(self, rtsp_url: str) -> bool:
        """Schneller ffprobe-Check: liefert der Stream Audio?"""
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-rtsp_transport", "tcp",
                "-select_streams", "a", "-show_entries", "stream=index",
                "-of", "csv=p=0", "-timeout", "4000000",
                "-analyzeduration", "1000000", rtsp_url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=12)
            return bool(out.decode().strip())
        except Exception:
            return False

    def hls_info(self, cam_id: str) -> dict:
        """HLS-Zustand: Varianten (aus Master-Playlist) + DVR-Fenster."""
        cam_hls = self.hls_dir / cam_id
        master = cam_hls / "index.m3u8"
        variants = []
        if master.exists():
            try:
                lines = master.read_text(encoding="utf-8").splitlines()
                pending = None
                for line in lines:
                    if line.startswith("#EXT-X-STREAM-INF:"):
                        pending = line
                    elif pending and line.strip():
                        bw = re.search(r"BANDWIDTH=(\d+)", pending or "")
                        res = re.search(r"RESOLUTION=(\d+x\d+)", pending or "")
                        cdc = re.search(r'CODECS="([^"]+)"', pending or "")
                        codecs = cdc.group(1) if cdc else ""
                        variants.append({
                            "playlist": line.strip(),
                            "bandwidth_kbps": round(int(bw.group(1)) / 1000)
                            if bw else None,
                            "resolution": res.group(1) if res else None,
                            # 12.11. (UI-Audio): mp4a = AAC-Audiospur in
                            # DIESER Variante. Ohne das Feld würde die UI
                            # Audio bewerben, wo keins ist (kitest ist
                            # video-only) — und bei .61 hat nur Variante 0
                            # Ton, Variante 1 nicht.
                            "audio": "mp4a" in codecs.lower(),
                        })
                        pending = None
            except Exception:
                pass
        segs = len(list(cam_hls.glob("index_*_*.ts"))) if cam_hls.is_dir() else 0
        return {
            "cam_id": cam_id,
            "active": (cam := self.get_camera(cam_id)) is not None
                      and cam.hls_process is not None
                      and cam.hls_process.returncode is None,
            "variants": variants,
            # 12.11.: liefert IRGENDEINE Variante Ton? Die UI braucht das,
            # um die Audio-Buttons nur dann aktiv zu halten.
            "audio": any(v.get("audio") for v in variants),
            "segment_seconds": self.hls_segment_time,
            "window_segments": self.hls_window_segments,
            "window_seconds": self.hls_window_seconds,
            "segments_on_disk": segs,
        }

    def add_camera(self, cam_id: str, name: str, rtsp_url: str,
                   token_ip: Optional[str] = None, token_port: int = 8899,
                   token_cred_file: Optional[str] = None,
                   rtsp_transport: str = "tcp",
                   enabled: bool = True,
                   streams: Optional[List[dict]] = None,
                   cred_file: Optional[str] = None,
                   view_width: Optional[int] = None,
                   view_fps: Optional[float] = None,
                   onvif_port: Optional[int] = None,
                   background_stream_url: Optional[str] = None,
                   ki_conf: Optional[float] = None,
                   ki_classes: Optional[List[str]] = None,
                   ki_cooldown_s: Optional[float] = None,
                   ki_auto_record: Optional[bool] = None,
                   ki_trigger_classes: Optional[List[str]] = None,
                   ki_fps: Optional[float] = None,
                   ki_post_buffer_s: Optional[float] = None,
                   proxy_enabled: Optional[bool] = None) -> Camera:
        cam = Camera(id=cam_id, name=name, rtsp_url=rtsp_url,
                     token_ip=token_ip, token_port=token_port,
                     token_cred_file=token_cred_file,
                     rtsp_transport=(rtsp_transport or "tcp").lower(),
                     onvif_port=onvif_port,
                     enabled=enabled,
                     streams=list(streams or []),
                     cred_file=cred_file,
                     view_width=view_width,
                     view_fps=view_fps,
                     background_stream_url=background_stream_url,
                     ki_conf=ki_conf,
                     ki_classes=list(ki_classes) if ki_classes else None,
                     ki_cooldown_s=ki_cooldown_s,
                     ki_auto_record=ki_auto_record,
                     ki_trigger_classes=list(ki_trigger_classes) if ki_trigger_classes else None,
                     ki_fps=ki_fps,
                     ki_post_buffer_s=ki_post_buffer_s,
                     proxy_enabled=proxy_enabled)
        self.cameras[cam_id] = cam
        return cam

    async def _refresh_token(self, cam: "Camera") -> None:
        """Frische ONVIF-Stream-URI holen, wenn die Kamera befristete Token nutzt.

        Ruft vor jedem ffmpeg-Spawn auf (also auch bei jedem Watchdog-
        Neustart). Ohne token_ip ist es ein No-Op. Fehler sind nicht fatal:
        der Stream startet dann mit der vorhandenen URI (fail-open) — lieber
        ein degradierter Start als gar keiner.
        """
        if not cam.token_ip:
            return
        try:
            from camera.token_refresh import (
                log_refreshed,
                refresh_uri,
            )
            user, passwd = camera_credentials(cam)
            if not user or not passwd:
                logger.warning(
                    "Token-Refresh %s: keine Credentials in %s",
                    cam.name, cam.token_cred_file)
                return
            # refresh_uri (nicht roh fetch_uri): der Wrapper hat ein
            # Gesamt-Timeout. Ohne das würde ein haengendes ONVIF-Geraet den
            # Stream-Start beliebig lange blockieren — genau dieses Muster
            # hat dieses Projekt schon mehrfach gebissen (30-s-POST-Hang,
            # wait()-Hang im Stop-Pfad). Fehler sind nicht fatal: der Start
            # laeuft dann mit der vorhandenen URI weiter (fail-open).
            fresh = await refresh_uri(
                cam.token_ip, cam.token_port, user, passwd)
            if fresh and fresh != cam.rtsp_url:
                cam.rtsp_url = fresh
                log_refreshed(cam.id, fresh)
                # Stufe 2: MediaMTX zieht sonst mit der alten Token-URI
                # weiter (bzw. bis zum nächsten Consumer-Restart).
                cb = getattr(self, "on_url_change", None)
                if cb:
                    import asyncio as _a
                    _a.create_task(cb(cam.id))
        except Exception as exc:
            # Nie den Stream-Start killen — nur protokollieren.
            logger.warning("Token-Refresh %s fehlgeschlagen: %s",
                           cam.name, exc)

    def get_camera(self, cam_id: str) -> Optional[Camera]:
        return self.cameras.get(cam_id)

    def list_cameras(self) -> List[Camera]:
        return list(self.cameras.values())

    def _lock_for(self, cam_id: str) -> asyncio.Lock:
        """Sperre je Kamera lazy anlegen (ein Lock je Kamera, nicht global)."""
        lk = self._start_locks.get(cam_id)
        if lk is None:
            lk = asyncio.Lock()
            self._start_locks[cam_id] = lk
        return lk

    async def start_mjpeg(self, cam_id: str) -> bool:
        """MJPEG-Stream über ffmpeg pipe starten (Browser-kompatibel).

        Startet zusätzlich den Watchdog-Task für Auto-Restart.
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        # Nur EIN Start zur Zeit pro Kamera. Zwei parallele Starts waren
        # intermittierend tödlich: beide killten und spawnten, ein Prozess
        # überlebte als Waise und die Kamera meldete irgendwann "voll".
        async with self._lock_for(cam_id):
            await self.stop_mjpeg(cam_id)
            ok = await self._spawn_mjpeg(cam_id)
            # Auch bei ok=False den Watchdog starten (11.12.): Der Grund ist
            # in der Regel eine gerade nicht erreichbare Kamera. Der Watchdog
            # versucht es mit Backoff erneut — sonst bliebe die Kamera bis zum
            # nächsten manuellen Start 'connecting', obwohl sie längst wieder
            # online ist. Der Watchdog beendet sich selbst bei Stop/Idle.
            self._watchdog_wanted[cam_id] = True
            if ok:
                self._restart_counts[cam_id] = 0
            self._watchdogs[cam_id] = asyncio.create_task(
                self._watchdog(cam_id))
            return ok

    async def _spawn_mjpeg(self, cam_id: str) -> bool:
        """Einzelner ffmpeg-Start (ohne Watchdog-Verwaltung)."""
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        cam.state = StreamState.CONNECTING
        cam.error = None
        # Token-Refresh (11.11.): bei Kameras mit befristeter ONVIF-URI
        # VOR dem Spawn eine frische holen. Schlägt das fehl, läuft der
        # Start mit der vorhandenen URL weiter (fail-open).
        await self._refresh_token(cam)
        # Stufe 2 (11.12.): MediaMTX legt den Pfad an, ist aber erst Sekunden
        # später ready. Ohne Warten startet ffmpeg auf den Pfad und bekommt
        # 404 — der Watchdog würde bei ständigem Flap den Restart-Zähler
        # hochziehen. Kurz warten (max 8s), dann trotzdem starten.
        if _proxy_configured(cam_id):
            try:
                from camera import proxy as _proxy_mod
                ready = await _proxy_mod.wait_ready(
                    cam_id, timeout=8.0, cam=cam)
                if not ready:
                    # Kamera nicht erreichbar: KEINEN ffmpeg starten. Der
                    # Strom an 404-Restarts (alle 1–8 s) plus die Reconnects
                    # des MediaMTX-Pulls sind reines Rauschen und kosten CPU.
                    # Zustand 'connecting' + Fehlertext sind ehrlich; der
                    # Watchdog versucht es mit Backoff erneut.
                    cam.state = StreamState.CONNECTING
                    cam.error = ("Proxy-Pfad nicht bereit — Kamera offline "
                                 "oder liefert keinen Stream")
                    logger.info(
                        "MJPEG-Start %s: Proxy-Pfad nicht bereit — ffmpeg "
                        "nicht gestartet (Watchdog versucht es erneut)",
                        cam_id)
                    return False
            except Exception:
                pass
        try:
            # Transport + Credentials je Kamera (11.11., GLY/NAV-Fund):
            # die .61 liefert über GetStreamUri eine URI mit Token, aber OHNE
            # Credentials. Ohne user:pw@ lehnt sie den Stream ab (rc=145),
            # mit user:pw@ liefert sie 2304x1296 — über TCP *und* UDP
            # (beides live gegeneinander bewiesen, 11.11.). rtsp_args() und
            # rtsp_url_with_creds() bauen das pro Kamera. Default TCP, .59 und
            # mediamtx laufen damit unverändert weiter.
            cmd = [
                _ffmpeg_path(),
                "-hide_banner",
                "-loglevel", "error",
            ] + consumer_args(cam) + [
                "-i", consumer_url(cam),
                # View-Filterkette (16.11.): fps zuerst (weniger Frames
                # dekodieren heißt weniger Arbeit GANZ vorne), dann scale.
                # cam.view_width None = Global-Default max_width.
                "-vf", (f"fps={cam.view_fps}," if cam.view_fps else "")
                       + f"scale={cam.view_width or self.max_width}:-2",
                "-q:v", "5",
                "-f", "mpjpeg",
                "-",
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            cam.mjpeg_process = proc
            cam.state = StreamState.RUNNING
            cam.started_at = time.time()
            # Stall/Idle-Buchhaltung zurücksetzen (nur beim ERSTEN Start).
            # Wichtig: _spawn_mjpeg läuft NICHT nur beim ersten Start, sondern
            # auch bei jedem Watchdog-Neustart. Würde client_seen_at hier
            # bedingungslos auf "jetzt" gesetzt, startete die Idle-Uhr bei
            # JEDEM Neustart von vorne — ein dauerhaft defekter Stream (tote
            # Quelle) restarte endlos und würde nie freigegeben. Genau dieses
            # Zombie-Muster sollte die Idle-Logik ja verhindern.
            #   last_frame_at=None: "noch kein Frame" — Stall zählt erst ab
            #                        dem ersten echten Frame.
            #   client_seen_at: nur initialisieren wenn None (erster Start
            #                   dieser Kamera); bei Restarts erhalten.
            cam.last_frame_at = None
            if cam.client_seen_at is None:
                cam.client_seen_at = time.time()
            # stderr MUSS gelesen werden: wird die Pipe nicht geleert, vollläuft
            # der 64-KB-Puffer, ffmpeg blockiert auf write() und proc.wait()
            # kehrt nie zurück. Das war am 8.11. die Ursache dafür, dass POST
            # /mjpeg/start intermittierend >30s hing ("manchmal geht es,
            # manchmal nicht") — health blieb schnell, weil der Loop lebte.
            await self._start_drain(cam, "mjpeg_drain", "mjpeg_stderr_tail", proc)
            # Fan-out-Reader starten (einmalig). Alten zuerst beenden — ein
            # Prozess-Neustart (Watchdog) erzeugt ein neues stdout, der alte
            # Reader würde sonst weiter die tote Pipe lesen.
            await self._start_reader(cam_id, proc)
            logger.info("MJPEG gestartet: %s (Kamera %s, Quelle %s)",
                        cam.name, cam.rtsp_url, _proxy_rtsp(cam.id)
                        if _proxy_configured(cam.id) else "direkt")
            return True
        except Exception as exc:
            cam.state = StreamState.ERROR
            cam.error = str(exc)
            logger.error("MJPEG-Start fehlgeschlagen %s: %s", cam.name, exc)
            return False

    @staticmethod
    async def _drain_stderr(cam: "Camera", tail_attr: str, proc) -> None:
        """stderr eines FFMPEG-Prozesses endlos abgraben (bis EOF).

        WARUM: Wird die stderr-Pipe nicht kontinuierlich gelesen, vollläuft
        ihr Puffer (typisch 64 KB). Danach blockiert FFMPEG bei write() ->
        proc.wait() kehrt nie zurück -> jeder await im Handler hängt für immer.
        Symptom am 8.11.: POST /mjpeg/start zeitweise >30s aus ("manchmal
        geht es, manchmal nicht"), während /health schnell blieb.
        """
        if not proc or not proc.stderr:
            return
        chunks: List[str] = []
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                chunks.append(line)
                if len(chunks) > 10:
                    chunks.pop(0)
                setattr(cam, tail_attr, "\n".join(chunks))
                logger.warning("ffmpeg stderr (%s): %s", cam.name, line)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Drain %s (stderr): %s", cam.name, exc)

    async def _start_drain(self, cam: "Camera", drain_attr: str,
                           tail_attr: str, proc) -> None:
        """Drain-Task starten (pro Kamera höchstens einer je Kanal)."""
        old = getattr(cam, drain_attr)
        if old and not old.done():
            old.cancel()
            try:
                await old
            except asyncio.CancelledError:
                pass
        task = asyncio.create_task(self._drain_stderr(cam, tail_attr, proc))
        setattr(cam, drain_attr, task)
        return task

    # --- MJPEG-Fan-out: EIN Reader, viele Zuschauer -------------------

    def mjpeg_queue(self, cam_id: str):
        """Neue Empfänger-Queue für einen Client registrieren.

        Nicht-blockierend: wird der Client zu langsam, landen Frames in
        der Queue (maxsize), älteste werden verworfen. Lieber ein ruckelnder
        Stream als ein Reader, der auf ALLE Clients blockiert.
        """
        cam = self.get_camera(cam_id)
        q = asyncio.Queue(maxsize=4)
        if cam:
            cam.mjpeg_queues.append(q)
        return q

    def mjpeg_unqueue(self, cam_id: str, q) -> None:
        """Client-Queue abmelden (Client getrennt)."""
        cam = self.get_camera(cam_id)
        if cam and q in cam.mjpeg_queues:
            cam.mjpeg_queues.remove(q)

    async def _mjpeg_fanout(self, cam_id: str, proc) -> None:
        """stdout-Pipe EINMAL lesen, Frames an alle Clients verteilen.

        WARUM: Vorher las jeder MJPEG-Client selbst aus proc.stdout.
        Byte-Stream-Pipes erlauben nur EINEN gleichzeitigen Leser — der
        zweite bekam sofort
        "read() called while another coroutine is already waiting for
        incoming data" und NULL Frames (Log 8.11. ~00:00: Test-curl lief
        mit 8,2MB, der Browser danach mit 0 Bytes).

        Ein Reader pro Kamera löst das: die Pipe wird genau einmal gelesen,
        die JPEG-Frames gehen per Queue an alle Zuschauer. Kommt keiner
        mehr, beendet sich der Reader von selbst (Idle verwaltet den Rest).
        """
        buffer = b""
        try:
            while proc.returncode is None:
                self.note_frame(cam_id)
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while True:
                    start = buffer.find(b"\xff\xd8")
                    end = (buffer.find(b"\xff\xd9", start + 2)
                           if start >= 0 else -1)
                    if start < 0 or end < 0:
                        break
                    frame = buffer[start:end + 2]
                    buffer = buffer[end + 2:]
                    if len(frame) < 100:
                        continue
                    cam = self.get_camera(cam_id)
                    if not cam:
                        return
                    for q in list(cam.mjpeg_queues):
                        if q.full():
                            try:
                                q.get_nowait()   # ältesten verwerfen
                            except asyncio.QueueEmpty:
                                pass
                        try:
                            q.put_nowait(frame)
                        except asyncio.QueueFull:
                            pass
                if len(buffer) > 2_000_000:
                    buffer = b""
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("MJPEG-Fanout %s: %s", cam_id, exc)
        finally:
            # Clients signalisieren: Stream zu Ende. Sonst hängen Browser
            # ewig in einem leeren Poll.
            cam = self.get_camera(cam_id)
            if cam:
                for q in list(cam.mjpeg_queues):
                    try:
                        q.put_nowait(None)
                    except asyncio.QueueFull:
                        pass

    async def _start_reader(self, cam_id: str, proc) -> None:
        """Fan-out-Reader starten (pro Kamera genau einer)."""
        cam = self.get_camera(cam_id)
        if cam:
            old = cam.mjpeg_reader
            if old and not old.done():
                old.cancel()
                try:
                    await old
                except asyncio.CancelledError:
                    pass
            cam.mjpeg_reader = asyncio.create_task(
                self._mjpeg_fanout(cam_id, proc))

    async def stop_reader(self, cam_id: str) -> None:
        """Fan-out-Reader beenden (Kamera gestoppt/aufgeräumt)."""
        cam = self.get_camera(cam_id)
        if cam and cam.mjpeg_reader and not cam.mjpeg_reader.done():
            cam.mjpeg_reader.cancel()
            try:
                await cam.mjpeg_reader
            except asyncio.CancelledError:
                pass
        if cam:
            cam.mjpeg_reader = None
            cam.mjpeg_queues = []

    async def _watchdog(self, cam_id: str) -> None:
        """Überwacht den MJPEG-Prozess und startet ihn bei Abbruch neu.

        Backoff: restart_count 0 -> 1s, 1 -> 2s, 2 -> 4s, … max
        watchdog_backoff_max_s. Zähler resets nach 60s stabilem Lauf
        (nur dauerhafte Störungen eskalieren).

        Drei Abbruch-Arten (Polling statt blockierendem wait()):
          1. Prozess tot        → returncode gesetzt
          2. Stream hängt       → kein Frame seit stall_timeout_s
                                   (Kamera schweigt, TCP halb offen)
          3. Niemand schaut zu  → kein Client seit idle_no_client_s
                                   → Stream wird beendet, nicht neu gestartet
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return
        stable_since = time.time()
        try:
            while self._watchdog_wanted.get(cam_id, False):
                proc = cam.mjpeg_process
                if proc is None:
                    # Prozess fehlt (sollte nicht passieren) -> neu starten
                    logger.warning("Watchdog %s: Prozess fehlt, starte neu", cam_id)
                    await self._spawn_mjpeg(cam_id)
                    await asyncio.sleep(1)
                    continue
                # Warten auf Abbruch — aber NICHT blockierend.
                # await proc.wait() erkennt nur den Tod: eine hängende Kamera
                # (schweigt, TCP halb offen) lässt den Prozess leben, wait()
                # kehrt nie zurück, das Bild steht für immer. Deshalb pollen.
                #
                # Reihenfolge der Prüfungen ist wichtig ( Bug aus dem Live-
                # Test vom 8.11.): Idle ZUERST und UNABHÄNGIG vom Frame-Status.
                # Zuvor war die Idle-Prüfung im Stall-Zweig verschachtelt — ein
                # Stream, der noch NIE ein Frame geliefert hat (last_frame_at
                # bleibt für immer None), hat sie nie erreicht und wäre nie
                # freigegeben worden. Beweis: restart_count=7, wanted=True,
                # sec_since_client=28 — der Timer lief, die Prüfung nicht.
                abbruch = None                      # None | tod | stall | idle | noframe
                while True:
                    if proc.returncode is not None:
                        abbruch = "tod"
                        break
                    jetzt = time.time()
                    # Fall 3 (Idle): kein Client seit idle_no_client_s.
                    # Kamera freigeben, egal ob Frames kamen oder nicht.
                    if (cam.client_seen_at is not None and
                            jetzt - cam.client_seen_at > self.idle_no_client_s):
                        abbruch = "idle"
                        break
                    # Fall 4 (No-Frame-Start, 18.11.): noch NIE ein Frame
                    # seit dem Start + Fenster abgelaufen → Kamera hängt
                    # vermutlich (Flap), Neustart — OHNE Client-Abhängigkeit.
                    # Der Stall-Fall (unten) braucht active_clients>0 und
                    # greift damit nie, wenn keiner zusieht; dieser Fall
                    # schließt genau diese Lücke für den STREAM-START.
                    if (cam.last_frame_at is None
                            and cam.started_at is not None
                            and jetzt - cam.started_at > self.start_frame_timeout_s):
                        abbruch = "noframe"
                        break
                    # Fall 2 (Stall): kein Frame seit stall_timeout_s.
                    # Bezugszeit ist das letzte Frame ODER der Prozessstart —
                    # sonst würde ein Stream, der von Anfang an hängt
                    # (verbunden, aber kein Frame), nie als Stall erkannt.
                    stall_ref = cam.last_frame_at or cam.started_at
                    if (stall_ref is not None
                            and jetzt - stall_ref > self.stall_timeout_s
                            and cam.active_clients > 0):
                        abbruch = "stall"
                        break
                    await asyncio.sleep(2.0)

                # Fall 4-Behandlung VOR dem Idle-Return: hier WIRD neu
                # gestartet (die Kamera soll ja wiederkehren), der Idle-Fall
                # gibt dagegen frei. Deshalb eigener Zweig vor "idle"-Return
                # — kein Durchfallen in die normale Restart-Logik nötig, die
                # Backoff-Zählung gilt genauso (ein dauerhaft toter Stream
                # eskaliert über watchdog_max_restarts).
                if abbruch == "noframe":
                    logger.warning(
                        "Watchdog %s: kein Frame %.0fs nach Start — "
                        "Kamera hängt vermutlich (Flap), Neustart",
                        cam_id, time.time() - (cam.started_at or 0))
                # Fall 3: niemand schaut zu → Kamera freigeben, kein Restart.
                # Der ffmpeg würde sonst bei voller stdout-Pipe (64 KB, keiner
                # liest) blockieren und die Verbindung trotzdem halten — genau
                # dieses Zombie-Muster lag am 8.11. drei Tage lang an der .59.
                if abbruch == "idle":
                    logger.info("Watchdog %s: kein Client seit %.0fs — "
                                "Stream beendet, Kamera freigegeben",
                                cam_id, time.time() - cam.client_seen_at)
                    # NICHT stop_mjpeg() aufrufen: das macht cancel()+await
                    # auf DIESEN Task → RuntimeError ("Task cannot await on
                    # itself"), Kill und Drain dahinter würden nie laufen und
                    # der ffmpeg bliebe als Zombie hängen. Genau das soll die
                    # Idle-Freigabe ja verhindern. Direkt freigeben statt.
                    self._watchdog_wanted[cam_id] = False
                    await self._cleanup_mjpeg(cam_id)
                    return
                # Gewollt gestoppt? -> Schleife beenden
                if not self._watchdog_wanted.get(cam_id, False):
                    logger.info("Watchdog %s: Stopp gewollt, beendet", cam_id)
                    return
                # Stabiler Lauf > 60s? -> Zähler reset
                if time.time() - stable_since > 60:
                    self._restart_counts[cam_id] = 0
                    stable_since = time.time()
                count = self._restart_counts.get(cam_id, 0) + 1
                self._restart_counts[cam_id] = count
                if (self.watchdog_max_restarts
                        and count > self.watchdog_max_restarts):
                    cam.state = StreamState.ERROR
                    cam.error = (f"Stream brach {count}x ab — "
                                 f"Auto-Restart aufgegeben")
                    cam.mjpeg_process = None
                    logger.error("Watchdog %s: %s", cam_id, cam.error)
                    self._watchdog_wanted[cam_id] = False
                    return
                # Diagnose: den Tail lesen, den _drain_stderr ständig pflegt.
                # NICHT selbst proc.stderr.read() — das konkurriert mit dem
                # Drain-Task um dieselbe Pipe und beide stehlen sich Zeilen.
                err_txt = (cam.mjpeg_stderr_tail or "").strip()
                delay = min(2 ** (count - 1), int(self.watchdog_backoff_max_s))
                cam.state = StreamState.CONNECTING
                cam.error = f"Stream abgebrochen (rc={proc.returncode}), Neustart in {delay}s"
                logger.warning(
                    "Watchdog %s: ffmpeg beendet rc=%s%s — Neustart #%d in %ds",
                    cam_id, proc.returncode,
                    f" ({err_txt})" if err_txt else "", count, delay)
                # Stall: der Prozess lebt, liefert aber nichts. Er MUSS
                # weg, sonst belegt weiter die Kamera-Verbindung. Kill ohne
                # Watchdog-Abschaltung (_kill_mjpeg_process, nicht stop_mjpeg).
                if abbruch == "stall":
                    logger.warning("Watchdog %s: kein Frame seit %.0fs "
                                   "(Schwelle %.0fs) — kill + Neustart",
                                   cam_id,
                                   time.time() - cam.last_frame_at,
                                   self.stall_timeout_s)
                    await self._kill_mjpeg_process(cam_id)
                await asyncio.sleep(delay)
                ok = await self._spawn_mjpeg(cam_id)
                if ok:
                    stable_since = time.time()
        except asyncio.CancelledError:
            logger.info("Watchdog %s: beendet", cam_id)
        except Exception as exc:
            logger.warning("Watchdog-Fehler %s: %s", cam_id, exc)

    async def stop_mjpeg(self, cam_id: str) -> None:
        cam = self.get_camera(cam_id)
        # Watchdog zuerst beenden (sonst startet er sofort neu)
        self._watchdog_wanted[cam_id] = False
        wd = self._watchdogs.pop(cam_id, None)
        if wd and not wd.done():
            wd.cancel()
            try:
                await wd
            except asyncio.CancelledError:
                pass
        await self._cleanup_mjpeg(cam_id)

    async def _cleanup_mjpeg(self, cam_id: str) -> None:
        """Prozess killen + Drain beenden — OHNE den Watchdog anzufassen.

        Bewusst aufgeteilt von stop_mjpeg(): der Watchdog selbst ruft das im
        Idle-Pfad auf. stop_mjpeg() würde cancel()+await auf den EIGENEN
        Task machen → RuntimeError, und Kill/Drain dahinter würden nie
        laufen (Zombie-ffmpeg bleibt hängen).

        Wichtig Reihenfolge: Kill VOR dem Drain-Abräumen, sonst endet der
        Drain erst wenn die Pipe zufällt (was bei hängendem ffmpeg nie
        passiert).
        """
        cam = self.get_camera(cam_id)
        if cam and cam.mjpeg_process and cam.mjpeg_process.returncode is None:
            try:
                pid = cam.mjpeg_process.pid
                cam.mjpeg_process.kill()
                # KEIN wait() hier. Begründung (Forensics 8.11.):
                # 1) asyncio's Child-Watcher reapt den Prozess von sich aus —
                #    wait() liefert nur den Returncode, ist aber nicht nötig
                #    um Zombies zu vermeiden.
                # 2) Genau dieses wait() hing reproduzierbar 5s (Forensics:
                #    PID existierte nicht mehr, wait() kehrte trotzdem nicht
                #    zurück). Ein blockierendes wait() im Handler = der
                #    POST dauert 5s = für den Nutzer "kaputt".
                logger.info("Cleanup-MJPEG %s: PID %s gekillt", cam.name, pid)
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Cleanup-MJPEG %s: %s", cam.name, exc)
        if cam:
            cam.mjpeg_process = None
            # Buchhaltung für den NÄCHSTEN Start zurücksetzen. Ohne das würde
            # der alte client_seen_at erhalten bleiben und ein frischer
            # Play-Klick binnen einer Sekunde wieder als "idle" gelten.
            # _spawn_mjpeg initialisiert client_seen_at dann korrekt neu
            # (dort: nur wenn None).
            cam.client_seen_at = None
            cam.last_frame_at = None
            # Drain-Task explizit beenden (er würde auf EOF alleine enden,
            # aber so ist der Zeitpunkt definiert statt irgendwann später)
            drain = cam.mjpeg_drain
            cam.mjpeg_drain = None
            if drain and not drain.done():
                drain.cancel()
                try:
                    await drain
                except asyncio.CancelledError:
                    pass
            # Fan-out-Reader beenden. Nach dem Kill endet er von selbst per
            # EOF — das await kann also nicht hängen. Ohne das läuft der Task
            # weiter und liest eine tote Pipe (Leck).
            await self.stop_reader(cam_id)
            cam.mjpeg_stderr_tail = None
            if cam.hls_process is None:
                cam.state = StreamState.STOPPED

    async def _kill_mjpeg_process(self, cam_id: str) -> None:
        """NUR den Prozess töten, Watchdog-Logik bleibt intakt.

        Anders als stop_mjpeg(): _watchdog_wanted bleibt True und der
        Watchdog-Task läuft weiter. Genau das braucht der Stall-Pfad — der
        hängende Prozess muss weg, der Neustart soll aber der laufende
        Watchdog erledigen (nicht ein zweiter, konkurrierender Start).
        """
        cam = self.get_camera(cam_id)
        if cam and cam.mjpeg_process:
            proc = cam.mjpeg_process
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Kill-MJPEG %s: %s", cam.name, exc)
            cam.mjpeg_process = None
            cam.last_frame_at = None
            # stderr-Drain beenden (Prozess ist tot, Pipe kommt auf EOF)
            drain = cam.mjpeg_drain
            cam.mjpeg_drain = None
            if drain and not drain.done():
                drain.cancel()
                try:
                    await drain
                except asyncio.CancelledError:
                    pass

    def note_client_seen(self, cam_id: str) -> None:
        """Client hat sich gemeldet — hält den Stream am Leben (Idle-Schutz)."""
        cam = self.get_camera(cam_id)
        if cam:
            cam.client_seen_at = time.time()

    def client_connect(self, cam_id: str) -> None:
        """MJPEG-Verbindung geöffnet. Zähler hoch + Idle-Schutz starten."""
        cam = self.get_camera(cam_id)
        if cam:
            cam.active_clients += 1
            cam.client_seen_at = time.time()

    def client_disconnect(self, cam_id: str) -> None:
        """MJPEG-Verbindung geschlossen. Zähler runter (nie negativ)."""
        cam = self.get_camera(cam_id)
        if cam and cam.active_clients > 0:
            cam.active_clients -= 1
            # Wichtig: client_seen_at auf JETZT setzen. Sonst könnte der
            # Watchdog den Stream als idle halten obwohl gerade eben noch j
            # und zuguckt hat. „Losgelassen“ heißt: Frist beginnt ab jetzt.
            cam.client_seen_at = time.time()

    def mjpeg_wanted(self, cam_id: str) -> bool:
        """Ist der Stream SOLL-Zustand? (Gewollt, nicht nur zufällig lebendig.)

        Der MJPEG-Generator braucht das: Wenn der Watchdog den Stream wegen
        Idle beendet hat oder jemand Stop gedrückt hat, soll die Verbindung
        schließen statt endlos auf einen Neustart zu warten.
        """
        return bool(self._watchdog_wanted.get(cam_id, False))

    def note_frame(self, cam_id: str) -> None:
        """Ein Frame wurde ausgeliefert — reset des Stall-Timers."""
        cam = self.get_camera(cam_id)
        if cam:
            cam.last_frame_at = time.time()

    def watchdog_status(self, cam_id: str) -> dict:
        """Status für API/UI: läuft, Restarts, letzter Fehler.

        Erweitert um die Felder der Stall-/Idle-Erkennung (8.11.):
        active_clients, Sekunden seit letztem Frame/Client, sowie die
        konfigurierten Schwellen. Ohne die ist die neue Logik im Betrieb
        blind — ein Beweis braucht Sichtbarkeit, nicht nur Logzeilen.

        HLS-Watchdog (11.11.): eigene Felder statt `watchdog_active` zu
        erweitern — sonst weiß die UI nicht, WELCHER Kanal neu startet.
        """
        cam = self.get_camera(cam_id)
        wd = self._watchdogs.get(cam_id)
        hwd = self._hls_watchdogs.get(cam_id)
        jetzt = time.time()
        return {
            "cam_id": cam_id,
            "watchdog_active": bool(wd and not wd.done()),
            "wanted": self._watchdog_wanted.get(cam_id, False),
            "restart_count": self._restart_counts.get(cam_id, 0),
            "mjpeg_alive": bool(cam and cam.mjpeg_process
                                and cam.mjpeg_process.returncode is None),
            "hls_watchdog_active": bool(hwd and not hwd.done()),
            "hls_wanted": self._hls_watchdog_wanted.get(cam_id, False),
            "hls_restart_count": self._hls_restart_counts.get(cam_id, 0),
            "hls_alive": bool(cam and cam.hls_process
                              and cam.hls_process.returncode is None),
            "hls_sec_since_client": (round(jetzt - cam.hls_client_seen_at, 1)
                                     if cam and cam.hls_client_seen_at
                                     else None),
            "hls_sec_since_segment": (round(jetzt - cam.hls_last_segment_at, 1)
                                      if cam and cam.hls_last_segment_at
                                      else None),
            "hls_error": cam.hls_error if cam else None,
            "state": cam.state.value if cam else None,
            "error": cam.error if cam else None,
            "active_clients": cam.active_clients if cam else 0,
            "sec_since_frame": (round(jetzt - cam.last_frame_at, 1)
                                if cam and cam.last_frame_at else None),
            "sec_since_client": (round(jetzt - cam.client_seen_at, 1)
                                  if cam and cam.client_seen_at else None),
            "stall_timeout_s": self.stall_timeout_s,
            "idle_no_client_s": self.idle_no_client_s,
        }

    async def start_hls(self, cam_id: str) -> bool:
        """Multi-Variant-HLS (480p + 720p) mit DVR-Fenster erzeugen.

        Nutzt den split-Filter: ein Input-Stream wird auf zwei Skalierungen
        verteilt, ffmpeg schreibt zwei Sub-Playlists + Master-Playlist.
        Audio wird bei Bedarf mitkodiert (wird vorher per ffprobe geprüft).

        Startet zusätzlich den HLS-Watchdog für Auto-Restart (11.11.).
        **Achtung Falle (dieselbe wie bei MJPEG):** der Watchdog selbst
        darf nur `_spawn_hls` rufen, NIE `start_hls` — start_hls ruft
        stop_hls, und das würde den eigenen Watchdog-Task canceln
        ("Task cannot await on itself"), bevor der neue ffmpeg steht.
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        async with self._lock_for(cam_id):
            await self.stop_hls(cam_id)
            ok = await self._spawn_hls(cam_id)
            if ok:
                self._hls_watchdog_wanted[cam_id] = True
                self._hls_restart_counts[cam_id] = 0
                self._hls_watchdogs[cam_id] = asyncio.create_task(
                    self._hls_watchdog(cam_id))
            return ok

    async def _spawn_hls(self, cam_id: str) -> bool:
        """Einzelner HLS-Start (ohne Watchdog-Verwaltung).

        Trennung von start_hls(): der Watchdog ruft genau das hier, damit
        stop_hls (und damit der eigene Task-Cancel) außen vor bleibt.
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return False
        await self._cleanup_hls(cam_id)
        cam_hls = self.hls_dir / cam_id
        cam_hls.mkdir(parents=True, exist_ok=True)
        # Alte Segmente/Playlists entfernen (DVR-Fenster startet sauber)
        for old in cam_hls.iterdir():
            if old.suffix in (".ts", ".m3u8"):
                old.unlink(missing_ok=True)

        has_audio = await self._stream_has_audio(consumer_url(cam))
        w = self.max_width                       # 1280 (oder kleiner)
        maps = ["[v1out]", "[v2out]"]
        if has_audio:
            # 12.11. (UI-Audio): Die Audiospur per asplit in ZWEI
            # eigenstaendige Streams teilen und je Variante einen davon
            # mappen. Vorher lag Ton nur in Variante 0 — schaltete hls.js
            # auf 720p hoch, war der Stream still. ffmpeg lehnt dieselbe
            # Spur in zwei Varianten ab ("Same elementary stream found more
            # than once", rc=234), deshalb asplit statt Zweifach-Map.
            # Deterministisch bewiesen (testsrc+sine): alt → nur Variante 0
            # mit Ton, neu → beide Varianten mit Ton, video-only laeuft
            # unveraendert weiter.
            filter_c = (
                "[0:v]split=2[v1][v2];[0:a]asplit=2[a1][a2];"
                f"[v1]scale=854:480[v1out];"
                f"[v2]scale={w}:{w * 9 // 16}[v2out]"
            )
            maps += ["[a1]", "[a2]"]
        else:
            filter_c = (
                "[0:v]split=2[v1][v2];"
                f"[v1]scale=854:480[v1out];"
                f"[v2]scale={w}:{w * 9 // 16}[v2out]"
            )
        cmd = [
            _ffmpeg_path(),
            "-hide_banner", "-loglevel", "error",
        ] + consumer_args(cam) + [
            "-i", consumer_url(cam),
            "-filter_complex", filter_c,
        ]
        for m in maps:
            cmd += ["-map", m]
        if has_audio:
            cmd += ["-c:a", "aac", "-b:a", "128k"]
        cmd += [
            "-c:v", "libx264",
            "-preset", "ultrafast", "-tune", "zerolatency",
            "-b:v:0", "800k",
            "-b:v:1", str(max(1200, w * 2)) + "k",
            "-g", "48", "-sc_threshold", "0",
            # Audio in BEIDEN Varianten (12.11.): v:0,a:0 v:1,a:1 — je
            # Variante ein eigener Audio-Strom aus dem asplit oben. Alt war
            # "v:0,a:0 v:1" (Ton nur in Variante 0). Video-only (mediamtx,
            # .59) bleibt bei "v:0 v:1".
            "-var_stream_map",
            "v:0,a:0 v:1,a:1" if has_audio else "v:0 v:1",
            "-master_pl_name", "index.m3u8",
            "-f", "hls",
            "-hls_time", str(self.hls_segment_time),
            "-hls_list_size", str(self.hls_window_segments),
            "-hls_flags", "delete_segments",
            "-hls_segment_filename", str(cam_hls / "index_%v_%d.ts"),
            str(cam_hls / "index_%v.m3u8"),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            cam.hls_process = proc
            # Watchdog-Bezugszeiten (11.11.): ohne die kann der HLS-Watchdog
            # weder Stall (kein neues Segment) noch Startverzug erkennen.
            #
            # hls_client_seen_at MUSS mit zurückgesetzt werden — das war ein
            # echter Bug, den der Audio-Test am 12.11. aufgedeckt hat: ohne
            # das Reset erbte ein frisch gestarteter Stream den STALE
            # Client-Zeitstempel der Vorsitzung, und der Watchdog schoss ihn
            # 3 s nach dem Start ab. Beleg aus dem App-Log:
            #   02:02:05  Multi-Variant-HLS gestartet: .59
            #   02:02:08  HLS-Watchdog: kein Client seit 358s
            # Der Idle-Check fällt danach auf hls_started_at zurück (frisch),
            # und ein NIEMALS gesehener Stream wird nach idle_no_client_s
            # korrekt freigegeben statt sofort gekillt.
            cam.hls_started_at = time.time()
            cam.hls_last_segment_at = None
            cam.hls_client_seen_at = None
            cam.hls_error = None
            logger.info(
                "Multi-Variant-HLS gestartet: %s (480p+%dp, %ds Fenster"
                " = %d Segmente%s, Quelle %s)",
                cam.name, w, self.hls_window_seconds,
                self.hls_window_segments, ", Audio" if has_audio else "",
                _proxy_rtsp(cam.id) if _proxy_configured(cam.id)
                else "direkt")
            # Gleiche Schutz wie beim MJPEG: stderr wird gelesen, sonst
            # vollläuft der Puffer und FFMPEG blockiert auf write().
            await self._start_drain(cam, "hls_drain", "hls_stderr_tail", proc)
            # Race-Condition-Fix: FFmpeg braucht einige Sekunden, bis die
            # erste Master-Playlist auf der Platte liegt. Ohne dieses Warten
            # liefert ein sofortiger hls.js-Request einen 404 (manifestLoadError).
            playlist = cam_hls / "index.m3u8"
            for _ in range(40):  # bis 20s (40 x 0.5s)
                if playlist.exists() and playlist.stat().st_size > 0:
                    cam.hls_started_at = time.time()
                    # State ehrlich setzen: vorher blieb er "stopped",
                    # während HLS aktiv streamte — das UI zeigte dem Nutzer
                    # eine stehende Kamera mit laufendem 📺-Badge.
                    cam.state = StreamState.RUNNING
                    return True
                if proc.returncode is not None:
                    cam.hls_error = "FFmpeg beendet sich vor dem Schreiben der Playlist"
                    cam.error = cam.hls_error
                    logger.error("HLS %s: %s", cam.name, cam.hls_error)
                    return False
                await asyncio.sleep(0.5)
            cam.hls_error = "HLS-Playlist wurde nicht rechtzeitig erzeugt"
            cam.error = cam.hls_error
            logger.error("HLS %s: %s", cam.name, cam.hls_error)
            return False
        except Exception as exc:
            cam.hls_error = str(exc)
            cam.error = cam.hls_error
            logger.error("HLS-Start fehlgeschlagen %s: %s", cam.name, exc)
            return False

    async def stop_hls(self, cam_id: str) -> None:
        """HLS stoppen: erst den Watchdog beenden, dann aufräumen.

        Reihenfolge wie bei stop_mjpeg(): Watchdog ZUERST abschalten, sonst
        startet er den gerade gekillten ffmpeg sofort neu und der Stop
        wirkt nie. Der Watchdog selbst darf nur _cleanup_hls() rufen —
        stop_hls() würde cancel()+await auf den EIGENEN Task machen
        ("Task cannot await on itself"), Kill und Drain dahinter würden
        nie laufen.
        """
        self._hls_watchdog_wanted[cam_id] = False
        wd = self._hls_watchdogs.pop(cam_id, None)
        if wd and not wd.done():
            wd.cancel()
            try:
                await wd
            except asyncio.CancelledError:
                pass
        await self._cleanup_hls(cam_id)

    async def _cleanup_hls(self, cam_id: str) -> None:
        """HLS-Prozess killen + Drain beenden — OHNE den Watchdog anzufassen.

        Aufgeteilt von stop_hls(), weil der Idle-Pfad des HLS-Watchdogs das
        selbst ruft (siehe _cleanup_mjpeg für dieselbe Begründung).
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return
        if cam.hls_process and cam.hls_process.returncode is None:
            try:
                pid = cam.hls_process.pid
                cam.hls_process.kill()
                # KEIN wait() — asyncios Child-Watcher reapt von allein,
                # und genau dieses wait() hing am 8.11. reproduzierbar 5s.
                logger.info("Stop-HLS %s: PID %s gekillt", cam.name, pid)
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("Stop-HLS %s: %s", cam.name, exc)
        cam.hls_process = None
        cam.hls_stderr_tail = None
        drain = cam.hls_drain
        cam.hls_drain = None
        if drain and not drain.done():
            drain.cancel()
            try:
                await drain
            except asyncio.CancelledError:
                pass
        cam.hls_error = None
        if cam.mjpeg_process is None:
            cam.state = StreamState.STOPPED

    # --- HLS-Watchdog (11.11.) ------------------------------------------
    # Getrennt vom MJPEG-Watchdog, mit denselben Fallen-Sicherungen:
    # Idle ZUERST und unabhängig von der Segmentlage, Abbruch per Polling
    # statt blockierendem wait(), Neustart nur über _spawn_hls() (nie
    # start_hls(), siehe oben), Kill ohne Watchdog-Abschaltung.

    def _hls_newest_segment_mtime(self, cam_id: str) -> Optional[float]:
        """Neuestes Segment-Mtime im HLS-Verzeichnis der Kamera.

        Liefert None wenn keine Segmente liegen. Das ist das Pendant zum
        Frame-Intervall beim MJPEG: schreibt ffmpeg keine neuen Segmente,
        hängt die Pipeline — auch wenn der Prozess selbst fröhlich lebt.
        """
        cam_dir = self.hls_dir / cam_id
        if not cam_dir.is_dir():
            return None
        try:
            return max((p.stat().st_mtime for p in cam_dir.glob("index_*.ts")),
                       default=None)
        except OSError:
            return None

    def note_hls_client_seen(self, cam_id: str) -> None:
        """Ein HLS-Client hat Playlist/Segment geholt — Idle-Timer refreshen."""
        cam = self.get_camera(cam_id)
        if cam:
            cam.hls_client_seen_at = time.time()

    async def _hls_watchdog(self, cam_id: str) -> None:
        """Überwacht den HLS-Prozess und startet ihn bei Abbruch neu.

        Drei Abbruch-Arten (Polling statt wait(), gleiche Begründung wie
        beim MJPEG-Watchdog):
          1. Prozess tot        → returncode gesetzt
          2. Stream hängt       → kein neues Segment seit stall_timeout_s
          3. Niemand schaut zu  → kein Client seit idle_no_client_s
                                   → HLS beendet, nicht neu gestartet
        """
        cam = self.get_camera(cam_id)
        if not cam:
            return
        stable_since = time.time()
        try:
            while self._hls_watchdog_wanted.get(cam_id, False):
                proc = cam.hls_process
                if proc is None:
                    logger.warning("HLS-Watchdog %s: Prozess fehlt, "
                                   "starte neu", cam_id)
                    await self._spawn_hls(cam_id)
                    await asyncio.sleep(1)
                    continue
                abbruch = None
                while True:
                    if proc.returncode is not None:
                        abbruch = "tod"
                        break
                    jetzt = time.time()
                    # Segment-Uhr bei JEDEM Poll auffrischen. Steht sie nur
                    # außen vor der Schleife, würde ein Stream, der brav
                    # Segmente schreibt, als Stall erkannt: die innere
                    # Schleife läuft bis zu stall_timeout_s, ohne die Uhr
                    # zu aktualisieren — das war der Fehler im ersten
                    # Entwurf und hätte kill+restart-Churn erzeugt.
                    newest = self._hls_newest_segment_mtime(cam_id)
                    if newest is not None and (cam.hls_last_segment_at is None
                                               or newest > cam.hls_last_segment_at):
                        cam.hls_last_segment_at = newest
                    # Fall 3 (Idle): kein Client seit idle_no_client_s. Bezug
                    # ist die letzte Client-Sichtung ODER der HLS-Start —
                    # sonst würde ein Stream, den nie jemand angesehen hat,
                    # ewig im Stall-Churn kreisen statt freizugeben werden.
                    idle_ref = cam.hls_client_seen_at or cam.hls_started_at
                    if (idle_ref is not None
                            and jetzt - idle_ref > self.idle_no_client_s):
                        abbruch = "idle"
                        break
                    # Fall 2 (Stall): kein neues Segment — aber NUR wenn
                    # jemand zusieht. Ohne Client ist das Churn (kill +
                    # restart in Endlosschleife), genau wie beim MJPEG die
                    # Bedingung active_clients > 0 verlangt.
                    stall_ref = cam.hls_last_segment_at or cam.hls_started_at
                    if (cam.hls_client_seen_at is not None
                            and stall_ref is not None
                            and jetzt - stall_ref > self.stall_timeout_s):
                        abbruch = "stall"
                        break
                    await asyncio.sleep(2.0)
                # Fall 3: niemand schaut zu → HLS beenden, kein Restart.
                if abbruch == "idle":
                    idle_ref = cam.hls_client_seen_at or cam.hls_started_at
                    logger.info("HLS-Watchdog %s: kein Client seit %.0fs — "
                                "HLS beendet, Kamera freigegeben", cam_id,
                                time.time() - (idle_ref or time.time()))
                    # NICHT stop_hls() rufen: cancel()+await auf DIESEN Task.
                    self._hls_watchdog_wanted[cam_id] = False
                    await self._cleanup_hls(cam_id)
                    if cam.mjpeg_process is None:
                        cam.state = StreamState.STOPPED
                    return
                if not self._hls_watchdog_wanted.get(cam_id, False):
                    logger.info("HLS-Watchdog %s: Stopp gewollt, beendet",
                                cam_id)
                    return
                # Stabiler Lauf > 60s? -> Zähler reset
                if time.time() - stable_since > 60:
                    self._hls_restart_counts[cam_id] = 0
                    stable_since = time.time()
                count = self._hls_restart_counts.get(cam_id, 0) + 1
                self._hls_restart_counts[cam_id] = count
                if (self.watchdog_max_restarts
                        and count > self.watchdog_max_restarts):
                    cam.hls_error = (f"HLS brach {count}x ab — "
                                     f"Auto-Restart aufgegeben")
                    cam.error = cam.hls_error
                    logger.error("HLS-Watchdog %s: %s", cam_id, cam.hls_error)
                    self._hls_watchdog_wanted[cam_id] = False
                    return
                # Diagnose-Tail aus dem Drain-Task (nicht selbst lesen, das
                # konkurriert mit dem Drain um dieselbe Pipe).
                err_txt = (cam.hls_stderr_tail or "").strip()
                delay = min(2 ** (count - 1), int(self.watchdog_backoff_max_s))
                if abbruch == "stall":
                    logger.warning("HLS-Watchdog %s: kein neues Segment seit "
                                   "%.0fs (Schwelle %.0fs)%s — kill + "
                                   "Neustart #%d in %ds", cam_id,
                                   time.time() - (cam.hls_last_segment_at
                                                  or cam.hls_started_at
                                                  or time.time()),
                                   self.stall_timeout_s,
                                   f" ({err_txt})" if err_txt else "",
                                   count, delay)
                    # Stall: Prozess lebt, liefert aber nichts — er muss weg,
                    # sonst hält er die Kamera-Verbindung weiter.
                    if cam.hls_process and cam.hls_process.returncode is None:
                        try:
                            cam.hls_process.kill()
                        except Exception as exc:
                            logger.warning("HLS-Kill %s: %s", cam_id, exc)
                    cam.hls_process = None
                else:
                    logger.warning("HLS-Watchdog %s: ffmpeg beendet rc=%s%s — "
                                   "Neustart #%d in %ds", cam_id,
                                   proc.returncode,
                                   f" ({err_txt})" if err_txt else "",
                                   count, delay)
                await asyncio.sleep(delay)
                ok = await self._spawn_hls(cam_id)
                if ok:
                    stable_since = time.time()
        except asyncio.CancelledError:
            logger.info("HLS-Watchdog %s: beendet", cam_id)
        except Exception as exc:
            logger.warning("HLS-Watchdog-Fehler %s: %s", cam_id, exc)

    async def stop_all(self) -> None:
        # Watchdogs zuerst beenden (sonst startet stop_mjpeg-Neustart-Kaskaden)
        for cam_id in list(self.cameras.keys()):
            self._watchdog_wanted[cam_id] = False
            self._hls_watchdog_wanted[cam_id] = False
        for cam_id, wd in list(self._watchdogs.items()):
            if wd and not wd.done():
                wd.cancel()
                try:
                    await wd
                except asyncio.CancelledError:
                    pass
        self._watchdogs.clear()
        # HLS-Watchdogs ebenso — sonst würde ein stop_hls weiter unten den
        # Prozess killen und der Watchdog ihn sofort neu starten.
        for cam_id, wd in list(self._hls_watchdogs.items()):
            if wd and not wd.done():
                wd.cancel()
                try:
                    await wd
                except asyncio.CancelledError:
                    pass
        self._hls_watchdogs.clear()
        for cam_id in list(self.cameras.keys()):
            await self.stop_mjpeg(cam_id)
            await self.stop_hls(cam_id)

    def remove_camera(self, cam_id: str) -> None:
        """Kamera inkl. Watchdog entfernen (für DELETE-Route)."""
        self._watchdog_wanted[cam_id] = False
        wd = self._watchdogs.pop(cam_id, None)
        if wd and not wd.done():
            wd.cancel()
        self._restart_counts.pop(cam_id, None)
        # HLS-Watchdog mitentsorgen — sonst läuft der Task weiter gegen
        # eine Kamera, die es nicht mehr gibt (Leck).
        self._hls_watchdog_wanted[cam_id] = False
        hwd = self._hls_watchdogs.pop(cam_id, None)
        if hwd and not hwd.done():
            hwd.cancel()
        self._hls_restart_counts.pop(cam_id, None)
        self.cameras.pop(cam_id, None)

    def health_snapshot(self) -> List[dict]:
        snap = []
        for cam in self.cameras.values():
            alive_mjpeg = bool(cam.mjpeg_process and cam.mjpeg_process.returncode is None)
            alive_hls = bool(cam.hls_process and cam.hls_process.returncode is None)
            snap.append({
                "id": cam.id,
                "name": cam.name,
                "state": cam.state.value,
                "alive_mjpeg": alive_mjpeg,
                "alive_hls": alive_hls,
                "watchdog_active": bool(self._watchdogs.get(cam.id)
                                        and not self._watchdogs[cam.id].done()),
                "restart_count": self._restart_counts.get(cam.id, 0),
                "hls_watchdog_active": bool(self._hls_watchdogs.get(cam.id)
                                            and not self._hls_watchdogs[cam.id].done()),
                "hls_restart_count": self._hls_restart_counts.get(cam.id, 0),
                "hls_error": cam.hls_error,
                "error": cam.error,
                "enabled": cam.enabled,
                "reachable": cam.reachable,
                "last_probe_at": cam.last_probe_at,
                "info": {
                    "codec": cam.info.codec,
                    "resolution": f"{cam.info.width}x{cam.info.height}" if cam.info.width else "unbekannt",
                    "fps": cam.info.fps,
                    "has_audio": cam.info.has_audio,
                },
            })
        return snap
