#!/bin/sh
# docker-entrypoint.sh — Startet uvicorn und spiegelt sein Log zusätzlich
# nach /tmp/schorschisdvr-app.log (23.11., Cutover-Nacharbeiten).
#
# WARUM: Das Log-Panel (9.11.) liest LOG_PATH (Default
# /tmp/schorschisdvr-app.log). Im alten A0-Container pflegte Supervisor
# diese Datei; im eigenständigen Container loggt uvicorn nur nach
# stdout (docker logs). Ohne diesen Tee zeigte das Panel
# "(kein Log: ... existiert nicht)".
#
# docker logs bleibt die Primärquelle (json-file, rotiert via Compose);
# die Datei ist das Pendant fürs UI-Panel. Größen-Cap (20 MB), damit der
# Writable-Layer des Images nicht wuchs — der 22.11.-Kamera-Ausfall-Tag
# hätte sie sonst ohne Cap in Stunden vollschreiben können.

LOG=/tmp/schorschisdvr-app.log
CAP_BYTES=$((20 * 1024 * 1024))

# Frischer Start: leere Datei (kein Anhang an alte Inhalte aus einem
# Container-Restart, der /tmp behalten kann).
: > "$LOG"

# Capper-Loop: alle 5 min prüfen, bei > CAP die letzten 5 MB behalten.
(
  while :; do
    sleep 300
    sz=$(wc -c < "$LOG" 2>/dev/null || echo 0)
    if [ "$sz" -gt "$CAP_BYTES" ]; then
      tail -c $((5 * 1024 * 1024)) "$LOG" > "$LOG.tmp" 2>/dev/null \
        && cat /dev/null > "$LOG" && cat "$LOG.tmp" >> "$LOG" && rm -f "$LOG.tmp"
    fi
  done
) &
CAPPER=$!

# sauberes SIGTERM-Handling (docker stop → SIGTERM an PID 1 = dieses sh)
TS=""
trap 'kill $CAPPER $TS 2>/dev/null; kill $UV 2>/dev/null; exit 0' TERM INT

# MediaMTX + Test-Publisher (24.11., Cutover-Nachklang): 8554 war nicht
# gemappt und die fuzo-Kameras sahen auf ein leeres localhost:8554.
# testsrc.sh startet MediaMTX, die 3 Publisher und einen 30-s-Watchdog.
# Fehlende Quellen/Binary melden sich nur — der DVR-Kern darf daran
# nicht scheitern (Testfixture, kein Live-Pfad).
/usr/local/bin/testsrc.sh start & TS=$!

# -u: uvicorn loggt hier in eine PIPE (tee) — ohne -u wäre stdout
# block-buffered und Log-Zeilen würden stückweise verzögert auftauchen.
python -u -m uvicorn web.app:app --host 0.0.0.0 --port "${DVR_APP_PORT:-8091}" 2>&1 | tee -a "$LOG" &
UV=$!
wait $UV
RC=$?
kill $CAPPER $TS 2>/dev/null
exit $RC
