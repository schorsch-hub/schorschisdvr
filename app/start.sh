#!/bin/bash
# SchorschisDVR App starten/neustarten — einzige Instanz, sauberer Stopp.
#
# TIPP-FEHLER der Vergangenheit: alter Code matchte per pgrep "[w]eb[.]app:app"
# und killte NUR den ersten Treffer; alte Instanzen (und ihre ffmpeg-Kinder)
# überlebten und schrieben in dieselben HLS-Verzeichnisse.
# Dieser Code: alle Instanzen beenden (inkl. KINDER), dann frisch starten.

PORT="${PORT:-8091}"
LOG=/tmp/schorschisdvr-app.log

# Supervisor-bewusst (10.11.): Läuft die App unter supervisord, darf dieses
# Script sie NICHT selbst killen und als Daemon neu starten — es würde den
# beaufsichtigten Prozess töten (Supervisor startet sofort neu), danach aber
# einen zweiten, unbetreuten Daemon starten → Port-Konflikt. Stattdessen an
# Supervisor delegieren: der verwaltet Prozess UND ffmpeg-Kinder (stopasgroup).
# Kontext: Vor dem 10.11. gab es keinen Autostart — beim Container-Neustart
# (01:38) war die App sang- und klanglos weg.
if supervisorctl status run_schorschisdvr 2>/dev/null | grep -qE '^run_schorschisdvr[[:space:]]'; then
  echo "App läuft unter Supervisor — delegiere an supervisorctl restart"
  supervisorctl restart run_schorschisdvr
  exit $?
fi

echo "=== alter Instanz(en) beenden ==="
MY_PID=$$
# Alle uvicorn-Prozesse dieser App finden (PID + Kinder)
PIDS=$(ps -eo pid,ppid,args | grep "[w]eb[.]app:app" | awk '{print $1}')
if [ -n "$PIDS" ]; then
  for pid in $PIDS; do
    kill "$pid" 2>/dev/null
  done
  sleep 2
  # Hart nachsetzen falls noch was läuft
  PIDS2=$(ps -eo pid,ppid,args | grep "[w]eb[.]app:app" | awk '{print $1}')
  for pid in $PIDS2; do
    kill -9 "$pid" 2>/dev/null
  done
  echo "gestoppt: $PIDS $PIDS2"
else
  echo "keine alte Instanz"
fi

# FFMPEG-Kinder der App aufräumen: MJPEG( -f mpjpeg ) + HLS( -f hls ) auf unseren Stream
# (Nur Prozesse DIE diese App gestartet hat — Mediamtx/Test-Publisher bleiben.)
for proc_name in "mpjpeg" "hls" "segment"; do
  PIDS=$(ps -eo pid,args | grep "[f]fmpeg" | grep -- "$proc_name" | awk '{print $1}')
  for pid in $PIDS; do kill "$pid" 2>/dev/null; done
done
sleep 1

# Startup
cd /a0/usr/workdir/schorschisdvr || exit 1
RECORDINGS_DIR=/a0/usr/workdir/schorschisdvr/recordings \
CONFIG_PATH=/a0/usr/workdir/schorschisdvr/config.json \
STREAM_MAX_WIDTH=1280 \
nohup /opt/venv-a0/bin/python -m uvicorn web.app:app --host 0.0.0.0 --port "$PORT" \
  >> "$LOG" 2>&1 &
NEW_PID=$!
disown 2>/dev/null

# Health-Check: läuft die NEUE Instanz?
for i in 1 2 3 4 5 6 7 8; do
  sleep 1
  if curl -s --max-time 3 "http://localhost:$PORT/api/health" > /dev/null 2>&1; then
    echo "started (PID $NEW_PID, health ok nach ${i}s)"
    exit 0
  fi
done
echo "ACHTUNG: App läuft, aber /api/health antwortet nicht (Log: $LOG)"
exit 1
