#!/bin/bash
# teststream.sh — RTSP-Testquelle für kamera 'kitest' (im AgentZero-Container).
#
# WARUM DAS EXISTIERT: Der Testpfad braucht einen Publisher, sonst liefert
# mediamtx für 'kitest' keinen Stream — jede Kamera-Prüfung scheitert dann mit
# "Stream abgebrochen (rc=8)" und man sucht den Fehler im App-Code, wo keiner
# ist. Genau das ist am 8. Nov um ~02:25 passiert: Publisher tot (vermutlich
# beim Aufräumen einer docker-exec-Session mitgerissen), Auto-Play-Test rot,
# Ursache lag aber in der Fixture, nicht im Code.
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
#   /a0/usr/workdir/schorschisdvr/teststream.sh           # starten
#   /a0/usr/workdir/schorschisdvr/teststream.sh stop      # beenden
#   /a0/usr/workdir/schorschisdvr/teststream.sh status    # prüfen
#
# Hinweis: läuft im AgentZero-Container, nicht auf dem Host.

set -u

IMG=/tmp/kitest_img.jpg
# Persistenten Ort bevorzugen (10.11.): /tmp überlebt einen Container-Restart,
# aber keinen Recreate. lag das Bild nur in /tmp, stieg der Publisher nach
# jedem Recreate mit "FEHLER: Testbild fehlt" aus — der Autostart wäre dann
# wirkungslos. Workdir-Pfad zuerst, /tmp als Fallback für Alt-Bestände.
if [ -f /a0/usr/workdir/schorschisdvr/kitest_img.jpg ]; then
  IMG=/a0/usr/workdir/schorschisdvr/kitest_img.jpg
fi
LOG=/tmp/kitest_pub.log
RTSP=rtsp://localhost:8554/kitest

# Publisher-Prozess sicher erkennen: NUR echte ffmpeg-Prozesse, deren
# Kommandozeile unser Testbild enthält. pgrep -x ffmpeg (nicht -f!) — ein
# -f mit eigenem String hat schon mal die eigene Shell gekillt (Code 143).
find_publishers() {
  local pids="" p cmd
  for p in $(pgrep -x ffmpeg 2>/dev/null); do
    [ "$p" = "$$" ] && continue
    cmd=$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null) || continue
    case "$cmd" in *kitest_img.jpg*) pids="$pids $p" ;; esac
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
  echo "  Quelle : $IMG (25 fps Standbild, geloopt)"
  echo "  Ziel   : $RTSP"
  echo "  GOP    : IDR jede 1 s (-g 15 -keyint_min 15 -sc_threshold 0)"
  echo "  Log    : $LOG"
}

stop() {
  local pids; pids=$(find_publishers)
  if [ -z "$pids" ]; then
    echo "kein Publisher läuft"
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
  echo "Publisher beendet"
}

status() {
  local pids; pids=$(find_publishers)
  if [ -n "$pids" ]; then
    echo "Publisher läuft:$pids"
    exit 0
  fi
  echo "Publisher läuft NICHT — 'teststream.sh' startet ihn"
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
    -g 15 -keyint_min 15 -sc_threshold 0 \
    -pix_fmt yuv420p -r 15 \
    -f rtsp -rtsp_transport tcp \
    "$RTSP"
}

case "${1:-start}" in
  start)  start ;;
  stop)   stop ;;
  status) status ;;
  # Vordergrund-Modus für supervisord (10.11.). start() nutzt setsid+nohup —
  # ein Daemon-Muster. Supervisor würde den Wrapper als "sofort beendet"
  # werten und mit autorestart=true endlos neue Publisher spawnen. exec
  # ersetzt die Shell durch ffmpeg: Supervisor sieht den echten Prozess,
  # stopasgroup/killasgroup greifen sauber.
  supervise) supervise ;;
  *) echo "Aufruf: $0 [start|stop|status|supervise]"; exit 2 ;;
esac
