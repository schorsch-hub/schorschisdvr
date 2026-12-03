#!/bin/bash
# install.sh — SchorschisDVR installieren (interaktiv ODER per Flags).
#
# Liefert:
#   NATIV   /opt/schorchisdvr (venv + App), /var/lib/schorchisdvr (Daten),
#           systemd-Service "schorchisdvr" auf Port 8091.
#   DOCKER  docker compose up -d --build im standalone/-Verzeichnis
#           (empfohlener Weg — identische App, anderes Gehäuse).
#
# Aufruf:
#   ./install.sh                          interaktiv (fragt Modus, Port, …)
#   ./install.sh --docker                 Docker-Modus, Rest interaktiv
#   ./install.sh --native --port 9000     nativ, non-interaktiv via Flags
#   ./install.sh --dry-run                nur Checks/Dialog, nichts wird gemacht
#   ./install.sh --yes                    ohne Rückfragen (Defaults aus Flags)
#
# Flags gewinnen immer über den Dialog. Ohne TTY (CI/Pipe) greifen Defaults.
# Abbruch (Ctrl-C) installiert nichts.

set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/installer/dialog.sh"

# ------------------------------------------------------------ Flag-Parsing
MODE=""                 # "" = noch nicht gewählt (dann Dialog)
PREFIX="${PREFIX:-/opt/schorchisdvr}"
DATA="${DATA:-/var/lib/schorchisdvr}"
PORT="${PORT:-8091}"
DRY_RUN=0
ASSUME_YES=0
FLAGS_GEGEBEN=0        # 1 sobald irgendein Flag kam

# Nur INHALTLICHE Flags (Modus/Pfade/Port) unterdruecken den Dialog.
# --dry-run (Vorschau-Modus) und --yes (Auto-Bestaetigung) allein sollen
# WEITER FRAGEN — ein dry-run ohne Dialog haette keinen Sinn.
while [ $# -gt 0 ]; do
  case "$1" in
    --docker|--native) MODE="${1#--}"; FLAGS_GEGEBEN=1; shift ;;
    --port)    [ -n "${2:-}" ] || { echo "FEHLER: --port braucht einen Wert" >&2; exit 2; }
               PORT="$2"; FLAGS_GEGEBEN=1; shift 2 ;;
    --prefix)  [ -n "${2:-}" ] || { echo "FEHLER: --prefix braucht einen Wert" >&2; exit 2; }
               PREFIX="$2"; FLAGS_GEGEBEN=1; shift 2 ;;
    --data)    [ -n "${2:-}" ] || { echo "FEHLER: --data braucht einen Wert" >&2; exit 2; }
               DATA="$2"; FLAGS_GEGEBEN=1; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --yes|-y)  ASSUME_YES=1; shift ;;
    --help|-h)
      grep '^#' "$0" | sed 's/^# \{0,1\}//' | sed -n '2,20p'
      exit 0 ;;
    *) echo "Unbekanntes Argument: $1 (siehe --help)" >&2; exit 2 ;;
  esac
done

# "docker compose up -d" im Docker-Modus: STREAM_MAX_WIDTH/KI-Budget sind
# Env-Sachen des Compose-Files (.env) — der interaktive Teil fragt nur,
# was das Skript selbst setzt (Prefix/Data/Port). Den Rest erklärt die
# Zusammenfassung.

# ------------------------------------------------------------ Dialog
dlg_header "SchorschisDVR — Installation"
dlg_note_noninteractive

if [ -z "$MODE" ] && interactive_ok "$FLAGS_GEGEBEN"; then
  ask_choice MODE "Wie soll installiert werden?" docker docker native
fi
MODE="${MODE:-docker}"

# Native fragt Pfade + Port; Docker nur den (Host-)Port für die Anzeige.
DOCKER_DIR="$SCRIPT_DIR/standalone"
PREFIX_GEWAEHLT="$PREFIX"
DATA_GEWAEHLT="$DATA"
PORT_GEWAEHLT="$PORT"

if [ "$MODE" = "native" ] && interactive_ok "$FLAGS_GEGEBEN"; then
  ask_input PREFIX_GEWAEHLT "App-Verzeichnis" "$PREFIX"
  ask_input DATA_GEWAEHLT "Datenverzeichnis (Aufnahmen, Config, Creds)" "$DATA"
fi
# Port brauchen BEIDE Modi (native: Service-Port; docker: Host→Container).
if interactive_ok "$FLAGS_GEGEBEN"; then
  ask_port PORT_GEWAEHLT "Port der Web-UI" "$PORT"
fi

# Auto-Bestätigung wenn --yes, sonst (interaktiv) eine Zusammenfassung.
ZUSAMMENFASSUNG=(
  "Modus:        $MODE"
)
if [ "$MODE" = "native" ]; then
  ZUSAMMENFASSUNG+=(
    "App:          $PREFIX_GEWAEHLT"
    "Daten:        $DATA_GEWAEHLT (bleiben bei DeinstallATION erhalten)"
    "Service:      systemd 'schorchisdvr'"
  )
else
  ZUSAMMENFASSUNG+=(
    "Verzeichnis:  $DOCKER_DIR"
    "Compose:      $DOCKER_DIR/docker-compose.yml"
    "Daten:        DVR_DATA_DIR aus $DOCKER_DIR/.env"
  )
fi
ZUSAMMENFASSUNG+=("Port:         $PORT_GEWAEHLT")
[ $DRY_RUN -eq 1 ] && ZUSAMMENFASSUNG+=("MODUS:        dry-run (nichts wird geändert)")

GO="yes"
if [ $ASSUME_YES -ne 1 ] && interactive_ok "$FLAGS_GEGEBEN"; then
  dlg_summary "Zusammenfassung" "${ZUSAMMENFASSUNG[@]}"
  ask_yesno GO "So installieren?" yes
  [ "$GO" = "yes" ] || { echo "  Abgebrochen — nichts installiert."; exit 0; }
else
  dlg_summary "Zusammenfassung" "${ZUSAMMENFASSUNG[@]}"
fi

# Ab hier: die gewählten Werte sind verbindlich.
MODE="${MODE:-docker}"
PREFIX="$PREFIX_GEWAEHLT"
DATA="$DATA_GEWAEHLT"
PORT="$PORT_GEWAEHLT"

fail() { echo "FEHLER: $*" >&2; exit 1; }
run()  { if [ $DRY_RUN -eq 1 ]; then echo "  [dry-run] $*"; else eval "$@"; fi; }
DRYRUN_PREFIX() { if [ $DRY_RUN -eq 1 ]; then echo "[dry-run] "; fi; }

# ------------------------------------------------------------ Docker-Zweig
if [ "$MODE" = "docker" ]; then
  command -v docker >/dev/null 2>&1 || fail "docker fehlt (apt install docker.io docker-compose-plugin)"
  docker compose version >/dev/null 2>&1 || fail "'docker compose' (v2-Plugin) fehlt"
  # Docker-Socket ist root — ohne docker-Gruppe muss sudo her. Vorher
  # stand nur der Gruppen-Hinweis; Mike lief als tecci ohne Gruppe rein.
  docker info >/dev/null 2>&1 || fail "Docker-Daemon nicht erreichbar (User in der docker-Gruppe? sonst: sudo ./install.sh)"

  echo ""
  echo "  Baue + starte Container in $DOCKER_DIR …"
  # Port-Check vs. .env: der Host-Port steht in DVR_HOST_PORT (.env) — wer
  # hier einen anderen Port will, MUSS die .env ändern (das Skript rührt
  # fremde Config nicht an). Hinweis, wenn der Wunschport abweicht.
  ENV_PORT=""
  if [ -f "$DOCKER_DIR/.env" ]; then
    ENV_PORT="$(grep -E '^DVR_HOST_PORT=' "$DOCKER_DIR/.env" | head -1 | cut -d= -f2 | sed 's/[^0-9]//g')"
  fi
  if [ -n "$ENV_PORT" ] && [ "$ENV_PORT" != "$PORT" ]; then
    echo ""
    printf "  %sHinweis: In $DOCKER_DIR/.env steht DVR_HOST_PORT=%s.%s\n" "$C_WARN" "$ENV_PORT" "$C_OFF"
    printf "  %sDer Host-Port kommt aus der .env — dieses Skript ändert sie nicht.%s\n" "$C_WARN" "$C_OFF"
    printf "  %sEffektiver UI-Port wird %s, nicht %s.%s\n" "$C_WARN" "$ENV_PORT" "$PORT" "$C_OFF"
    PORT="$ENV_PORT"
  elif [ -z "$ENV_PORT" ]; then
    printf "  %sKeine .env gefunden — Standard-Port aus der Compose-Datei gilt.%s\n" "$C_WARN" "$C_OFF"
  fi

  (
    cd "$DOCKER_DIR" || fail "Verzeichnis $DOCKER_DIR fehlt"
    if [ $DRY_RUN -eq 1 ]; then
      echo "  [dry-run] docker compose up -d --build"
      echo "  [dry-run] Health-Check auf :$PORT/api/health"
    else
      docker compose up -d --build || fail "docker compose up fehlgeschlagen"
    fi
  )

  # Health-Check (bis 90 s — Image-Build + App-Start + ffmpeg-Priming)
  if [ $DRY_RUN -eq 0 ]; then
    echo ""
    echo "  Warte auf Health-Check (max 90 s)…"
    ok=""
    for _ in $(seq 1 45); do
      if curl -s -m 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null | grep -q '"status":"ok"'; then
        ok=1; break
      fi
      sleep 2
    done
    [ -n "$ok" ] || fail "Health-Check fehlgeschlagen — 'docker compose logs' ansehen"
    echo "  Health: ok ✓"
  fi

  echo ""
  echo "=== Fertig (Docker) ==="
  echo "  UI:    http://<host>:$PORT/"
  echo "  Logs:  cd $DOCKER_DIR && docker compose logs -f"
  echo "  Stop:  cd $DOCKER_DIR && docker compose down"
  echo "  Deinstallieren: cd $DOCKER_DIR && docker compose down -v"
  exit 0
fi

# ------------------------------------------------------------ Native-Zweig
[ "$MODE" = "native" ] || { echo "FEHLER: unbekannter Modus '$MODE'" >&2; exit 2; }

echo ""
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

PYVER=$(python3 -c 'import sys; print("%d.%d" % (sys.version_info[0], sys.version_info[1]))')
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
run "cp -r '$SCRIPT_DIR/app/camera' '$SCRIPT_DIR/app/web' '$PREFIX/app/'"
# venv + dependencies (gepinnt, identisch zum Dockerfile).
run "python3 -m venv '$PREFIX/venv'"
run "'$PREFIX/venv/bin/pip' install --no-cache-dir --upgrade pip"
run "'$PREFIX/venv/bin/pip' install --no-cache-dir -r '$SCRIPT_DIR/standalone/requirements.txt'"
[ $DRY_RUN -eq 0 ] && touch "$PREFIX/installed"

# ---------------------------------------------------------------- 4. Env
# Laufzeit-Env in /etc/schorschisdvr.env (600) — der Service lädt sie.
# Kein Secret hier (Kamera-Creds gehören in $DATA/creds, pro Kamera).
ENVFILE=/etc/schorchisdvr.env
if [ $DRY_RUN -eq 0 ]; then
  cat > "$ENVFILE" <<EOF
# SchorschisDVR — Laufzeit-Umgebung (install.sh, $(date +%F))
CONFIG_PATH=$DATA/config.json
RECORDINGS_DIR=$DATA/recordings
CREDS_DIR=$DATA/creds
APP_LOG_PATH=$DATA/schorchisdvr-app.log
STREAM_MAX_WIDTH=1280
KI_CPU_BUDGET=2
KI_MAX_CONCURRENT=2
SCHORSCHISDVR_PORT=$PORT
EOF
  chmod 0600 "$ENVFILE"
  echo "  Env: $ENVFILE ✓"
fi

# ---------------------------------------------------------------- 5. systemd
UNIT=/etc/systemd/system/schorchisdvr.service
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
  systemctl enable --now schorchisdvr.service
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
    journalctl -u schorchisdvr -n 20 --no-pager
    exit 1
  }
  echo "  Health: ok ✓"
fi

echo ""
echo "=== Fertig (nativ) ==="
echo "  UI:    http://<host>:$PORT/"
echo "  Daten: $DATA   (Aufnahmen, config.json, Creds)"
echo "  Log:   journalctl -u schorchisdvr -f"
echo "  Deinstallieren:  sudo ./uninstall.sh   (--purge löscht auch die Daten)"