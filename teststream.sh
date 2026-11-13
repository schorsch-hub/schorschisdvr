#!/bin/bash
# teststream.sh — RTSP-Testquelle für die Testkameras (im AgentZero-Container).
#
# WARUM DAS EXISTIERT: Der Testpfad braucht einen Publisher, sonst liefert
# mediamtx für die Kamera keinen Stream — jede Kamera-Prüfung scheitert dann mit
# "Stream abgebrochen (rc=8)" und man sucht den Fehler im App-Code, wo keiner
# ist. Genau das ist am 8. Nov um ~02:25 passiert: Publisher tot (vermutlich
# beim Aufräumen einer docker-exec-Session mitgerissen), Auto-Play-Test rot,
# Ursache lag aber in der Fixture, nicht im Code.
#
# GENERALISIERT (12.11.): Vorher hardcoded auf 'kitest'. Wer eine 16:9-Quelle
# für 'kitest169' brauchte, startete den Publisher von Hand — und genau das
# ist mehrfach passiert (u. a. beim Multi-KI-Test), weil es keinen Supervisor-
# Eintrag dafür gab. Jetzt: Kamera-ID als Parameter, EIN Skript für alle
# Fixture-Kameras, je Kamera ein eigener Supervisor-Eintrag.
#
# Abbild Kamera → Testbild (die Größe ist absichtlich unterschiedlich):
#   kitest      512×512   quadratisch — der Normalfall
#   kitest169   960×540   echt 16:9 — der Letterbox-Fall; nur mit echter
#                         Nicht-Quadrat-Quelle ist die Overlay-Skalierung
#                         messbar (s. BOX-BUG-NOTIZ.md „Verifikation 2")
#
# Zwei Dinge, die diesmal anders sind als beim Ad-hoc-Start:
#  1. setsid + nohup + vollständig losgelöst — überlebt das Ende der Shell,
#     die es gestartet hat (der alte Start hing an einem docker-exec).
#  2. Kurzes GOP (-g 15 -keyint_min 15 -sc_threshold 0): Keyframe JEDE SEKUNDE.
#     Der frühere Publisher (ohne -g) sendete nur alle ~16,7 s ein IDR. Jeder
#     frisch gestartete Leser mit -t 10 verpasste das Fenster → 0 Frames,
#     292-Byte-MP4 (nur Header), rc=0, stillschweigend. Echte Kameras haben
#     ein kurzes GOP; die Fixture bildet das jetzt nach.
#
# Aufruf (im Container):
#   teststream.sh [kitest|kitest169] [start|stop|status|supervise]
#   teststream.sh                    == teststream.sh kitest start
#   teststream.sh kitest169 start    # 16:9-Quelle starten
#   teststream.sh kitest169 status   # prüfen
#   teststream.sh kitest169 supervise  # Vordergrund-Modus für supervisord
#
# Hinweis: läuft im AgentZero-Container, nicht auf dem Host.

set -u

# ---------------------------------------------------------------- Parameter
# Modus und Kamera in beliebiger Reihenfolge akzeptieren; Default ist
# start + kitest (rückwärtskompatibel zum alten Ein-Kamera-Skript, dessen
# Aufruf ohne Argument weiterhin genau das tut, was er immer tat).
MODE=""
CAM=""
for a in "$@"; do
  case "$a" in
    start|stop|status|supervise) MODE="$a" ;;
    kitest|kitest169)           CAM="$a" ;;
    *) echo "Unbekanntes Argument: $a"
       echo "Aufruf: $0 [kitest|kitest169] [start|stop|status|supervise]"
       exit 2 ;;
  esac
done
[ -n "$MODE" ] || MODE="start"
[ -n "$CAM" ]  || CAM="kitest"

WORKDIR=/a0/usr/workdir/schorschisdvr

# Kamera → Testbild. Die Dateinamen sind absichtlich eindeutig pro Kamera:
# die Prozess-Erkennung matcht weiter unten darauf, und "kitest_img.jpg" ist
# NICHT Teilstring von "kitest169_img.jpg" (bei kitest169_ steht die '1'
# dazwischen) — ein kitest-Publisher wird also nie mit dem 169-Muster
# gefunden und umgekehrt.
case "$CAM" in
  kitest)    IMG_NAME="kitest_img.jpg" ;;
  kitest169) IMG_NAME="kitest169_img.jpg" ;;
esac

# Persistenten Ort bevorzugen (10.11.): /tmp überlebt einen Container-Restart,
# aber keinen Recreate. Lag das Bild nur in /tmp, stieg der Publisher nach
# jedem Recreate mit "FEHLER: Testbild fehlt" aus — der Autostart wäre dann
# wirkungslos. Workdir-Pfad zuerst, /tmp als Fallback für Alt-Bestände.
if [ -f "$WORKDIR/$IMG_NAME" ]; then
  IMG="$WORKDIR/$IMG_NAME"
elif [ -f "/tmp/$IMG_NAME" ]; then
  IMG="/tmp/$IMG_NAME"
else
  IMG="$WORKDIR/$IMG_NAME"   # nur für die Fehlermeldung unten
fi

LOG="/tmp/${CAM}_pub.log"
RTSP="rtsp://localhost:8554/$CAM"

# Publisher-Prozess sicher erkennen: NUR echte ffmpeg-Prozesse, deren
# Kommandozeile unser Testbild enthält. pgrep -x ffmpeg (nicht -f!) — ein
# -f mit eigenem String hat schon mal die eigene Shell gekillt (Code 143).
# Gematcht wird das Testbild (nur der PUBLISHER hat es als Eingang), NICHT
# die RTSP-Ziel-URL: die taucht bei den Lesern der App als -i-Eingang auf,
# und die dürfen nicht gekillt werden.
find_publishers() {
  local pids="" p cmd
  for p in $(pgrep -x ffmpeg 2>/dev/null); do
    [ "$p" = "$$" ] && continue
    cmd=$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null) || continue
    case "$cmd" in *"$IMG_NAME"*) pids="$pids $p" ;; esac
  done
  echo "$pids"
}

start() {
  if [ ! -f "$IMG" ]; then
    echo "FEHLER: Testbild fehlt: $IMG"
    exit 1
  fi

  local pids; pids=$(find_publishers)
  if [ -n "$pids" ]; then
    echo "läuft schon (PID$(echo $pids | tr ' ' ',')), nichts zu tun"
    exit 0
  fi

  setsid nohup ffmpeg -hide_banner -loglevel error \
    -re -loop 1 -i "$IMG" \
    -c:v libx264 -preset ultrafast -tune zerolatency \
    -threads 2 \
    -g 15 -keyint_min 15 -sc_threshold 0 \
    -pix_fmt yuv420p -r 15 \
    -f rtsp -rtsp_transport tcp \
    "$RTSP" > "$LOG" 2>&1 < /dev/null &

  sleep 4
  pids=$(find_publishers)
  if [ -z "$pids" ]; then
    echo "FEHLER: Publisher sofort beendet. Log:"
    cat "$LOG"
    exit 1
  fi
  echo "Publisher läuft:$pids"
  echo "  Kamera : $CAM"
  echo "  Quelle : $IMG (geloopt)"
  echo "  Ziel   : $RTSP"
  echo "  GOP    : IDR jede 1 s (-g 15 -keyint_min 15 -sc_threshold 0)"
  echo "  Threads: 2 (13.11.: ein statisches Testbild braucht keinen
           Default-Thread-Pool; 24 Threads kosteten ~20% CPU last)"
  echo "  Log    : $LOG"
}

stop() {
  local pids; pids=$(find_publishers)
  if [ -z "$pids" ]; then
    echo "kein Publisher läuft ($CAM)"
    exit 0
  fi
  # shellcheck disable=SC2086
  kill $pids 2>/dev/null
  sleep 1
  pids=$(find_publishers)
  if [ -n "$pids" ]; then
    # shellcheck disable=SC2086
    kill -9 $pids 2>/dev/null
  fi
  echo "Publisher beendet ($CAM)"
}

status() {
  local pids; pids=$(find_publishers)
  if [ -n "$pids" ]; then
    echo "Publisher läuft:$pids ($CAM)"
    exit 0
  fi
  echo "Publisher läuft NICHT ($CAM) — 'teststream.sh $CAM' startet ihn"
  exit 1
}

# Vordergrund-Modus für supervisord: ffmpeg wird per exec zum Shell-
# Prozess. Kein setsid/nohup — das wäre wieder ein Daemon-Muster, bei dem
# Supervisor den Wrapper als sofort beendet wertet.
supervise() {
  if [ ! -f "$IMG" ]; then
    echo "FEHLER: Testbild fehlt: $IMG"
    exit 1
  fi
  local pids; pids=$(find_publishers)
  if [ -n "$pids" ]; then
    echo "läuft schon:$pids — übernehme bestehenden Prozess nicht"
    # Im supervise-Modus trotzdem "laufend" bleiben: sonst restartet
    # Supervisor endlos. Ein Sheriff schläft, solange der Job läuft.
    while :; do sleep 30; done
  fi
  exec ffmpeg -hide_banner -loglevel error \
    -re -loop 1 -i "$IMG" \
    -c:v libx264 -preset ultrafast -tune zerolatency \
    -threads 2 \
    -g 15 -keyint_min 15 -sc_threshold 0 \
    -pix_fmt yuv420p -r 15 \
    -f rtsp -rtsp_transport tcp \
    "$RTSP"
}

case "$MODE" in
  start)     start ;;
  stop)      stop ;;
  status)    status ;;
  supervise) supervise ;;
esac
