# syntax=docker/dockerfile:1
# SchorschisDVR — eigener Container (22.11., Mikes GO).
#
# Design:
#   * Code wird bei Build kopiert (versioniert im Image) — deploy = rebuild + up.
#   * Daten kommen als Bind-Mounts (recordings/config/creds/models) und
#     überleben damit jeden Rebuild/Recreate (dieselbe Lektion wie 15.11.).
#   * Unabhängig vom AgentZero-Container: Updates/Recreates von AgentZero
#     haben keine Auswirkung mehr auf die DVR.
#
# Base: python:3.12-slim (Debian Bookworm) + ffmpeg + libglib (OpenCV).
# Pakete sind an die laufende, E2E-bewiesene Version im AgentZero-Container
# gepinnt (22.11. gemessen) — keine Überraschungen beim Cutover.

FROM python:3.12-slim

# App-Version als Build-Arg (6.12., Mikes Auftrag): das Badge in der UI
# zeigte ein DATUM, weil die alte Quelle (/tmp/schorschisdvr-version aus
# dem inzwischen privaten deploy.sh) im Standalone-Deploy fehlt. Jetzt
# backt der Build den Commit mit rein — überlebt jeden Recreate.
# Default "dev", Compose/CLI überschreibt mit dem echten kurzen Hash.
ARG APP_VERSION=dev

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_VERSION=${APP_VERSION}

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# 31.12. (Mikes GO: NPU auf dem Rock 3C): RKNN-Libraries für ARM64
# (nur wenn verfügbar — auf x86 gibt es diese Pakete nicht, der Build
# läuft trotzdem, weil das apt-Install nur bei Erfolg abbricht).
# rknnlite (Python-Bindings) + librknnrt (Runtime) — die NPU selbst
# läuft über den Host-rknn_server (devfreq fde40000.npu), das Image
# braucht nur die Bibliotheken. Die Pakete kommen aus dem Radxa-Repo
# (rk3566-bookworm), nicht aus Debian — Signing-Key + Repo einbinden.
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL https://radxa-repo.github.io/rk3566-bookworm/radxa-archive-keyring.gpg \
        -o /usr/share/keyrings/radxa-archive-keyring.gpg 2>/dev/null || true \
    && echo "deb [signed-by=/usr/share/keyrings/radxa-archive-keyring.gpg] https://radxa-repo.github.io/rk3566-bookworm rk3566-bookworm main" \
        > /etc/apt/sources.list.d/radxa-rk3566.list \
    && apt-get update \
    && (apt-get install -y --no-install-recommends python3-rknnlite2 rknpu2-rk356x 2>/dev/null || true) \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv --system-site-packages && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip

WORKDIR /app

COPY standalone/requirements.txt /tmp/requirements.txt
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# Code (Rein: nur camera/ + web/ — config/recordings/creds/models kommen
# per Bind-Mount, damit der Container austauschbar bleibt).
COPY app/camera/ /app/camera/
COPY app/web/ /app/web/

# Daten-Verzeichnis (wird per Bind-Mount gefüllt):
RUN mkdir -p /data/recordings && chmod 0777 /data

# 23.11.: Log-Tee-Entry-Point (uvicorn-Log zusätzlich nach
# /tmp/schorschisdvr-app.log für das UI-Log-Panel; docker logs bleibt
# Primärquelle). Ohne die Datei zeigte das Panel "kein Log existiert".
COPY standalone/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# MediaMTX-Test-Setup (24.11.): Cutover-Nachklang — MediaMTX und die
# Publisher liefen noch im A0-Container, 8554 war nicht gemappt und die
# fuzo-Kameras sahen auf ein leeres localhost:8554. Jetzt: Config +
# Setup-Skript ins Image; Binary und Quellen per Bind-Mount (Binary ist
# 33 MB — nicht in den Image-Layer, die Quellen werden unabhängig
# gepflegt). testsrc.sh startet MediaMTX, die 3 FFmpeg-Publisher und
# einen 30-s-Watchdog (ersetzt den A0-Supervisor-Eintrag).
COPY app/mediamtx.yml /app/mediamtx.yml
# go2rtc (19.12., Mikes GO "Option B"): Quell-Adapter für Camera-Quellen,
# die der MediaMTX-Stack nicht lesen kann (WebRTC/WHEP, USB/V4L2,
# HTTP-JPEG, RTMP, Datei, private Protokolle). Binary + Daten wie
# MediaMTX: Binary per Bind-Mount (/data/go2rtc, nicht im Image —
# vendor-built, 6 MB, unabhängig aktualisiert), Config als Image-Layer
# (/app/go2rtc.yml). Läuft als eigener Prozess im selben Container
# (testsrc.sh startet ihn mit), eigene Ports 1984/8556.
COPY app/go2rtc.yml /app/go2rtc.yml
COPY standalone/testsrc.sh /usr/local/bin/testsrc.sh
RUN chmod +x /usr/local/bin/testsrc.sh

EXPOSE 8091 8554

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8091/api/health', timeout=3); sys.exit(0 if r.status==200 else 1)"

CMD ["/usr/local/bin/docker-entrypoint.sh"]
