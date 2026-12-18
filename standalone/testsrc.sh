#!/bin/sh
# testsrc.sh — Test-Quellen für die Fixture-Kameras im Standalone-Container
# (24.11.: MediaMTX + Publisher vom A0-Container hierher geholt, weil beim
# Cutover nur 8091 gemappt wurde — die fuzo-Kameras sahen auf ein
# localhost:8554, das leer war).
#
# Verantwortlich:
#   * MediaMTX (RTSP-Server :8554) — Binary per Bind-Mount (/data/mediamtx),
#     Config aus dem Quellbaum (/app/mediamtx.yml, COPY im Image).
#   * 3 FFmpeg-Publisher (kitest, kitest169, fuzo) — Quellen per Bind-Mount
#     aus /data/testsrc/ (Host: docker/schorschisdvr/testsrc/).
#   * Watchdog: stellt beides alle 30 s wieder her (ersetzt den alten
#     Supervisor-Eintrag im A0-Container).
#
# Aufruf:
#   testsrc.sh start     # mediamtx + Publisher + Watchdog (vom Entry-Point)
#   testsrc.sh status    # was läuft?
#   testsrc.sh stop      # alles beenden
#   testsrc.sh <cam>     # nur einen Publisher (kitest|kitest169|fuzo)

TESTSRC_DIR=/data/testsrc
MEDIAMTX_BIN=/data/mediamtx
MEDIAMTX_YML=/app/mediamtx.yml
MEDIAMTX_LOG=/tmp/mediamtx.log
RTSP_PORT="${DVR_MMTX_RTSP_PORT:-8554}"
# go2rtc — Quell-Adapter (19.12., Mikes GO "Option B"): liest Kamera-
# Quellen, die der MediaMTX-Stack nicht kann (WebRTC/WHEP, USB/V4L2,
# HTTP-JPEG, RTMP, Datei, private Protokolle) und stellt sie als RTSP
# bereit. Bewusst NICHT als MediaMTX-Ersatz — die 6 produktiven Kameras
# liefern alle RTSP/ONVIF. Läuft als eigener Prozess im selben Container.
# Binary + Config per Bind-Mount (siehe Dockerfile/Compose), wie MediaMTX.
GO2RTC_BIN=/data/go2rtc
GO2RTC_YML=/app/go2rtc.yml
GO2RTC_LOG=/tmp/go2rtc.log
GO2RTC_API_PORT="${DVR_GO2RTC_API_PORT:-1984}"
GO2RTC_RTSP_PORT="${DVR_GO2RTC_RTSP_PORT:-8556}"
# Ports per MTX_*-Env (12.12.): MediaMTX überschreibt damit die Werte aus
# der yml. Nötig für eine zweite Instanz auf derselben Box — die yml bleibt
# eine Datei für alle Instanzen.
# 15.12. (Aufräumen): RTMP/HLS/WebRTC-Overrides sind WEG — die Protokolle
# sind in der yml komplett deaktiviert (rtmp/hls/webrtc: false) und ein
# abgeschalteter Server kommt durch Env-Overrides NICHT wieder an
# (verifiziert, v1.12.3). Lauschen tut der Prozess nur noch: RTSP, SRT,
# API (loopback).
export MTX_RTSPADDRESS=":${RTSP_PORT}"
export MTX_APIADDRESS="127.0.0.1:${DVR_MMTX_API_PORT:-9997}"
export MTX_SRTADDRESS=":${DVR_MMTX_SRT_PORT:-8890}"

# --- /proc-Scan ohne pgrep (slim-Image hat kein procps) -------------------
# Liefert PIDs, deren cmdline $1 enthält. Ausschließlich nach DER QUELLE
# matchen (wie im A0-Skript): die RTSP-Ziel-URL taucht bei den LESERN der
# App als -i-Eingang auf und darf nie mitgekickt werden.
pids_matching() {
  for d in /proc/[0-9]*; do
    [ -r "$d/cmdline" ] || continue
    cmd=$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null)
    case "$cmd" in
      *"$1"*) echo "${d#/proc/}" ;;
    esac
  done
}

pub_log() { echo "/tmp/testsrc-$1.log"; }

# Quelle pro Kamera (Dateiname = Prozess-Markierung, eindeutig pro Kamera —
# kitest_img.jpg ist kein Teilstring von kitest169_img.jpg, 12.11.-Regel).
src_file() {
  case "$1" in
    kitest)    echo "$TESTSRC_DIR/kitest_img.jpg" ;;
    kitest169) echo "$TESTSRC_DIR/kitest169_img.jpg" ;;
    fuzo)      echo "$TESTSRC_DIR/fuzo_video.mp4" ;;
  esac
}

pub_args() {
  case "$1" in
    kitest)    echo "-re -loop 1 -i $(src_file kitest)" ;;
    kitest169) echo "-re -loop 1 -i $(src_file kitest169)" ;;
    fuzo)      echo "-re -stream_loop -1 -i $(src_file fuzo)" ;;
  esac
}

start_mediamtx() {
  [ -x "$MEDIAMTX_BIN" ] || { echo "  mediamtx: BINARY FEHLT ($MEDIAMTX_BIN)"; return 1; }
  [ -f "$MEDIAMTX_YML" ] || { echo "  mediamtx: CONFIG FEHLT ($MEDIAMTX_YML)"; return 1; }
  if [ -n "$(pids_matching "$MEDIAMTX_YML")" ]; then
    echo "  mediamtx: läuft schon"
    return 0
  fi
  setsid nohup "$MEDIAMTX_BIN" "$MEDIAMTX_YML" >> "$MEDIAMTX_LOG" 2>&1 < /dev/null &
  # warten, bis :8554 lauscht (max 6 s)
  i=0
  while [ $i -lt 12 ]; do
    if (exec 3<>/dev/tcp/127.0.0.1/$RTSP_PORT) 2>/dev/null; then
      exec 3>&- 2>/dev/null
      echo "  mediamtx: läuft (:$RTSP_PORT)"
      return 0
    fi
    i=$((i + 1)); sleep 0.5
  done
  echo "  mediamtx: START FEHLSCHLAGEN — Log:"
  tail -5 "$MEDIAMTX_LOG"
  return 1
}

# go2rtc — schlafender Quell-Adapter (19.12., Option B). Ohne konfigurierte
# Quellen läuft go2rtc nur als leerer RTSP-Server auf :8556 — das ist der
# gewollte Zustand. Fehlt das Binary/ die Config, bleibt der Adapter einfach
# aus, ohne den DVR-Kern zu stören (Test-/Sonderfixture, kein Live-Pfad).
start_go2rtc() {
  [ -x "$GO2RTC_BIN" ] || { echo "  go2rtc: BINARY FEHLT ($GO2RTC_BIN) — Adapter übersprungen"; return 1; }
  [ -f "$GO2RTC_YML" ] || { echo "  go2rtc: CONFIG FEHLT ($GO2RTC_YML) — Adapter übersprungen"; return 1; }
  if [ -n "$(pids_matching "$GO2RTC_YML")" ]; then
    echo "  go2rtc: läuft schon"
    return 0
  fi
  # v1.11.0: keine GO2RTC_*-Env-Overrides (anders als MediaMTX MTX_*).
  # Ports stehen in der yml (API :1984, RTSP-Output :8556, WebRTC/RTMP
  # aus). WICHTIG: go2rtc braucht das -c-Flag für die Config-Datei —
  # ohne -c (nur Positional-Arg) parst go2rtc die Datei NICHT richtig
  # und lauscht auf die Defaults :8554/:8555 (Konflikt mit MediaMTX).
  # Verifiziert am laufenden Container: mit -c lauscht rtsp :8556.
  setsid nohup "$GO2RTC_BIN" -c "$GO2RTC_YML" >> "$GO2RTC_LOG" 2>&1 < /dev/null &
  # warten, bis :8556 lauscht (max 6 s)
  i=0
  while [ $i -lt 12 ]; do
    if (exec 3<>/dev/tcp/127.0.0.1/$GO2RTC_RTSP_PORT) 2>/dev/null; then
      exec 3>&- 2>/dev/null
      echo "  go2rtc: läuft (:$GO2RTC_RTSP_PORT, API :${GO2RTC_API_PORT})"
      return 0
    fi
    i=$((i + 1)); sleep 0.5
  done
  echo "  go2rtc: START FEHLSCHLAGEN — Log:"
  tail -5 "$GO2RTC_LOG"
  return 1
}

start_publisher() {
  cam="$1"
  file=$(src_file "$cam")
  [ -n "$file" ] || return 1
  if [ ! -f "$file" ]; then
    echo "  $cam: QUELLE FEHLT ($file) — Publisher übersprungen"
    return 1
  fi
  mark=${file##*/}
  if [ -n "$(pids_matching "$mark")" ]; then
    echo "  $cam: läuft schon"
    return 0
  fi
  setsid nohup ffmpeg -hide_banner -loglevel error \
    $(pub_args "$cam") \
    -c:v libx264 -preset ultrafast -tune zerolatency \
    -threads 2 -g 15 -keyint_min 15 -sc_threshold 0 \
    -pix_fmt yuv420p -r 15 \
    -f rtsp -rtsp_transport tcp \
    "rtsp://127.0.0.1:$RTSP_PORT/$cam" \
    >> "$(pub_log "$cam")" 2>&1 < /dev/null &
  sleep 3
  if [ -n "$(pids_matching "$mark")" ]; then
    echo "  $cam: läuft (rtsp://127.0.0.1:$RTSP_PORT/$cam)"
  else
    echo "  $cam: START FEHLSCHLAGEN — Log:"
    tail -5 "$(pub_log "$cam")"
    return 1
  fi
}

status() {
  echo "MediaMTX:"
  [ -n "$(pids_matching "$MEDIAMTX_YML")" ] \
    && echo "  läuft (PID $(pids_matching "$MEDIAMTX_YML" | tr '\n' ','))" \
    || echo "  NICHT LÄUFT"
  echo "go2rtc:"
  [ -n "$(pids_matching "$GO2RTC_YML")" ] \
    && echo "  läuft (PID $(pids_matching "$GO2RTC_YML" | tr '\n' ','))" \
    || echo "  NICHT LÄUFT (Adapter)"
  for cam in kitest kitest169 fuzo; do
    file=$(src_file "$cam")
    [ -n "$file" ] || continue
    [ -n "$(pids_matching "${file##*/}")" ] \
      && echo "  $cam: läuft (PID $(pids_matching "${file##*/}" | tr '\n' ','))" \
      || echo "  $cam: NICHT LÄUFT"
  done
}

stop_all() {
  for cam in kitest kitest169 fuzo; do
    file=$(src_file "$cam")
    [ -n "$file" ] || continue
    for p in $(pids_matching "${file##*/}"); do kill "$p" 2>/dev/null; done
  done
  for p in $(pids_matching "$GO2RTC_YML"); do kill "$p" 2>/dev/null; done
  for p in $(pids_matching "$MEDIAMTX_YML"); do kill "$p" 2>/dev/null; done
  echo "gestoppt"
}

# Watchdog: alle 30 s fehlende Prozesse wiederherstellen (ersetzt den
# A0-Supervisor-Eintrag). Läuft im Hintergrund, wird vom Entry-Point
# mitbekillt.
watchdog() {
  while :; do
    sleep 30
    start_mediamtx >/dev/null 2>&1
    start_go2rtc >/dev/null 2>&1
    start_publisher kitest >/dev/null 2>&1
    start_publisher kitest169 >/dev/null 2>&1
    start_publisher fuzo >/dev/null 2>&1
  done
}

case "${1:-start}" in
  start)
    start_mediamtx
    start_go2rtc
    for cam in kitest kitest169 fuzo; do start_publisher "$cam"; done
    watchdog &
    echo "  watchdog: aktiv (30 s)"
    ;;
  status)
    status
    ;;
  stop)
    stop_all
    ;;
  kitest|kitest169|fuzo)
    start_publisher "$1"
    ;;
  *)
    echo "Aufruf: testsrc.sh [start|status|stop|kitest|kitest169|fuzo]"
    exit 2
    ;;
esac
