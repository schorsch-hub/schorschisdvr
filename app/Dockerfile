# syntax=docker/dockerfile:1
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Test-Kamera-Quelle für Demo-Betrieb (MediaMTX ersetzt RTSP-Kamera)
# -- ersetzt durch Usermount wenn echte Kamera verfügbar

WORKDIR /app

COPY requirements.txt ./
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

COPY camera/ ./camera/
COPY web/ ./web/
COPY config.json ./config.json

ENV PATH="/opt/venv/bin:$PATH" \
    STREAM_MAX_WIDTH=1280 \
    RECORDINGS_DIR=/data/recordings \
    CONFIG_PATH=/data/config.json

RUN mkdir -p /data/recordings /data/hls && \
    chmod -R 0777 /data

EXPOSE 8091

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8091/api/health || exit 1

CMD ["python", "-m", "uvicorn", "web.app:app", "--host", "0.0.0.0", "--port", "8091"]
