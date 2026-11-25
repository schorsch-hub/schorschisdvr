#!/bin/bash
# install.sh — SchorschisDVR NATIV installieren (ohne Docker).
#
# Liefert: /opt/schorschisdvr (venv + App), /var/lib/schorschisdvr (Daten),
# systemd-Service "schorschisdvr" auf Port 8091 (config.json bleibt unberührt).
#
# Aufruf (als root, aus dem Repo-Root):
#   ./install.sh                          Defaults
#   ./install.sh --port 9000              anderen Port
#   ./install.sh --prefix /srv/dvr --data /srv/dvr-data
#   ./install.sh --dry-run                nur Checks, nichts installieren
#
# Docker bleibt der empfohlene Weg (docker compose up -d); dieses Skript ist
# für Hosts ohne Docker bzw. die öffentliche Verifizierung gedacht. Die
# App-Logik ist identisch — der Container ist nur ein anderes Gehäuse.

PREFIX="${PREFIX:-/opt/schorschisdvr}"
DATA="${DATA:-/var/lib/schorschisdvr}"
PORT="${PORT:-8091}"
DRY_RUN=0

while [ $# -gt 0 ]; do
  case "$1" in
    --port)    [ -n "${2:-}" ] || { echo "FEHLER: --port braucht einen Wert"; exit 2; }
               PORT="$2"; shift 2 ;;
    --prefix)  [ -n "${2:-}" ] || { echo "FEHLER: --prefix braucht einen Wert"; exit 2; }
               PREFIX="$2"; shift 2 ;;
    --data)    [ -n "${2:-}" ] || { echo "FEHLER: --data braucht einen Wert"; exit 2; }
               DATA="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --help|-h)
      grep '^#' "$0" | sed 's/^# \{0,1\}//' | sed -n '2,12p'
      exit 0 ;;
    *) echo "Unbekanntes Argument: $1"; exit 2 ;;
  esac
done

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fail() { echo "FEHLER: $*" >&2; exit 1; }
run()  { if [ $DRY_RUN -eq 1 ]; then echo "  [dry-run] $*"; else eval "$@"; fi; }

echo "=== SchorschisDVR — native Installation ==="
echo "  App:   $PREFIX"
echo "  Daten: $DATA"
echo "  Port:  $PORT"
[ $DRY_RUN -eq 1 ] && echo "  MODUS: dry-run (nichts wird geändert)"
echo ""

# ---------------------------------------------------------------- 1. Basis
[ "$(id -u)" = "0" ] || fail "als root ausführen (sudo ./install.sh)"

command -v python3 >/dev/null 2>&1 || fail "python3 fehlt (apt install python3 python3-venv)"
command -v ffmpeg  >/dev/null 2>&1 || fail "ffmpeg fehlt (apt install ffmpeg) — Pipeline braucht ihn"
command -v ffprobe >/dev/null 2>&1 || fail "ffprobe fehlt (Paket ffmpeg)"

PYVER=$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' \
  || fail "Python $PYVER zu alt — minimum 3.10 (empfohlen: 3.12)"
echo "  python3: $PYVER ✓   ffmpeg/ffprobe ✓"

# Port frei?
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  exec 3>&- 2>/dev/null
  fail "Port $PORT ist belegt — anderen Port wählen (--port)"
fi

# ---------------------------------------------------------------- 2. Layout
[ -e "$PREFIX" ] && [ -d "$PREFIX" ] && [ -f "$PREFIX/installed" ] \
  && fail "$PREFIX sieht nach einer Installation aus — zuerst ./uninstall.sh"
run "mkdir -p '$PREFIX/app' '$DATA/recordings' '$DATA/creds' '$DATA/models'"
run "chmod 0750 '$DATA'"   # Aufnahmen + Creds: nicht world-readable

# ---------------------------------------------------------------- 3. App + venv
# Code kopieren (Rein: nur app/ — dieselbe Trennung wie der Dockerfile).
run "cp -r '$PROJECT_DIR/app/camera' '$PROJECT_DIR/app/web' '$PREFIX/app/'"
# venv + dependencies (gepinnt, identisch zum Dockerfile).
run "python3 -m venv '$PREFIX/venv'"
run "'$PREFIX/venv/bin/pip' install --no-cache-dir --upgrade pip"
run "'$PREFIX/venv/bin/pip' install --no-cache-dir -r '$PROJECT_DIR/standalone/requirements.txt'"
[ $DRY_RUN -eq 0 ] && touch "$PREFIX/installed"

# ---------------------------------------------------------------- 4. Env
# Laufzeit-Env in /etc/schorschisdvr.env (600) — der Service lädt es.
# Kein Secret hier (Kamera-Creds gehören in $DATA/creds, pro Kamera).
ENVFILE=/etc/schorschisdvr.env
if [ $DRY_RUN -eq 0 ]; then
  cat > "$ENVFILE" <<EOF
# SchorschisDVR — Laufzeit-Umgebung (install.sh, $(date +%F))
CONFIG_PATH=$DATA/config.json
RECORDINGS_DIR=$DATA/recordings
CREDS_DIR=$DATA/creds
APP_LOG_PATH=$DATA/schorschisdvr-app.log
STREAM_MAX_WIDTH=1280
KI_CPU_BUDGET=2
KI_MAX_CONCURRENT=2
SCHORSCHISDVR_PORT=$PORT
EOF
  chmod 0600 "$ENVFILE"
  echo "  Env: $ENVFILE ✓"
fi

# ---------------------------------------------------------------- 5. systemd
UNIT=/etc/systemd/system/schorschisdvr.service
if [ $DRY_RUN -eq 0 ]; then
  cat > "$UNIT" <<EOF
# SchorschisDVR — nativer Service (install.sh)
[Unit]
Description=SchorschisDVR (Streaming, Motion, Aufnahme, Timeline, Zonen, KI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=$ENVFILE
WorkingDirectory=$PREFIX/app
ExecStart=$PREFIX/venv/bin/python -m uvicorn web.app:app --host 0.0.0.0 --port $PORT
Restart=on-failure
RestartSec=5
# Stream-Pipeline (ffmpeg pro Kamera) braucht Luft:
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  echo "  Unit: $UNIT ✓"
fi

# ---------------------------------------------------------------- 6. Start + Health
if [ $DRY_RUN -eq 0 ]; then
  echo "  Starte Service…"
  systemctl enable --now schorschisdvr.service
  # Health: bis zu 60 s warten (App-Start + ffmpeg-Priming).
  ok=""
  for _ in $(seq 1 30); do
    if curl -s -m 3 "http://127.0.0.1:$PORT/api/health" | grep -q '"status":"ok"'; then
      ok=1; break
    fi
    sleep 2
  done
  [ -n "$ok" ] || {
    echo ""
    echo "FEHLER: Health-Check fehlgeschlagen — letzte Logzeilen:"
    journalctl -u schorschisdvr -n 20 --no-pager
    exit 1
  }
  echo "  Health: ok ✓"
fi

echo ""
echo "=== Fertig ==="
echo "  UI:    http://<host>:$PORT/"
echo "  Daten: $DATA   (Aufnahmen, config.json, Creds)"
echo "  Log:   journalctl -u schorschisdvr -f"
echo "  Deinstallieren:  ./uninstall.sh   (--purge löscht auch die Daten)"
