#!/bin/bash
# ensure-supervisor.sh — hält die SchorschisDVR-Programme in der Supervisor-Config.
#
# WARUM (Fund 19.11.2026): Beim Container-RECREATE wird
# /etc/supervisor/conf.d/supervisord.conf aus dem Image neu erzeugt — die
# Datei ist NICHT gemountet. Danach fehlten alle Projekt-Programme
# (run_schorschisdvr, run_mediamtx, run_kitest*, run_fuzo*): die App lief
# nur noch als Handstart und wäre beim nächsten Recreate still gestorben.
# Der erste Recreate davor (15.11.) kostete schon die Credentials in
# /root/.glynav.env — dasselbe Muster, andere Datei.
#
# Dieser Wächter läuft unter Supervisor und prüft zyklisch, ob die
# Projekt-Programme vorhanden sind. Fehlen sie, wird die kanonische Config
# aus dem Bind-Mount zurückkopiert und per supervisorctl eingelesen.
# Idempotent, greift nicht ein, solange alles da ist.
#
# Die kanonische Quelle liegt bewusst im Bind-Mount (workdir), nicht im
# Image: nur so überlebt sie den Recreate.
set -u

CONF=/etc/supervisor/conf.d/supervisord.conf
CANON=/a0/usr/workdir/schorschisdvr/supervisord.programs.conf
LOG_TAG="ensure-supervisor"

log() { echo "[$(date '+%F %T')] $*"; }

if [ ! -f "$CANON" ]; then
  log "FEHLER: kanonische Config fehlt: $CANON"
  exit 1
fi

while :; do
  if ! grep -q '^\[program:run_schorschisdvr\]' "$CONF" 2>/dev/null; then
    log "Projekt-Programme fehlen in $CONF — stelle aus $CANON wieder her"
    # Sicherung des Ist-Stands, damit nichts verloren geht
    cp "$CONF" "/tmp/supervisord.broken.$(date +%s).conf" 2>/dev/null
    if cp "$CANON" "$CONF"; then
      supervisorctl -c "$CONF" reread 2>&1 | sed 's/^/  reread: /'
      supervisorctl -c "$CONF" update 2>&1 | sed 's/^/  update: /'
      log "Wiederherstellung abgeschlossen"
    else
      log "FEHLER: konnte $CONF nicht schreiben"
    fi
  fi
  sleep 60
done
