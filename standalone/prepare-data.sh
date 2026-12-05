#!/bin/bash
# prepare-data.sh — füllt die Daten-Dir der eigenständigen DVR-Instanz aus
# der LIVE-Quelle (22.11.). Einmalig vor dem ersten `docker compose up`,
# danach nur bei Bedarf neu laufen lassen (z. B. nach Konfig-Änderungen).
#
# Was kopiert wird (VON der LIVE-Quelle IM AgentZero-Container):
#   config.json   — die 4 echten Kameras (im Repo sind 0!)
#   creds/        — pro-Kamera-/.env + .glynav.env (chmod 600, root)
#   models/       — yolo11n_opset21.onnx (10 MB, gitignored)
#
# Was NICHT kopiert wird:
#   recordings/   — startet leer (13 GB LIVE-Daten bleiben am alten Ort;
#                   die neue Instanz füllt im Testbetrieb eigene Aufnahmen).
#
# Idempotent: überschreibt config/creds/models, baut recordings/ neu auf.

set -euo pipefail

CONTAINER="${1:-agentzero}"   # LIVE-Quelle (Default: agentzero)
SRC_ROOT="/a0/usr/workdir/schorschisdvr"
DATA_DIR="${DVR_DATA_DIR:-/home/<user>/.openclaw/workspace/docker/schorschisdvr}"

log() { echo "[prepare-data] $*"; }

# Container muss laufen (Docker-Socket ist für root).
if ! docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  log "FEHLER: Container $CONTAINER läuft nicht."
  exit 1
fi

mkdir -p "$DATA_DIR/recordings" "$DATA_DIR/creds" "$DATA_DIR/models"

log "Kopiere config.json …"
docker exec "$CONTAINER" cat "$SRC_ROOT/config.json" > "$DATA_DIR/config.json"
log "  → $(python3 -c "import json;print(len(json.load(open('$DATA_DIR/config.json'))['cameras']),'Kameras')" 2>/dev/null || echo '?') Kameras"

log "Kopiere creds/ …"
# Dateiweise (dotfiles INKLUSIVE — `ls -1` zeigt sie NICHT, daher -1A),
# chmod 600 + root, wie in der Quelle.
while IFS= read -r f; do
  [ -z "$f" ] && continue
  docker exec "$CONTAINER" cat "$SRC_ROOT/creds/$f" > "$DATA_DIR/creds/$f"
  chmod 600 "$DATA_DIR/creds/$f"
  chown root:root "$DATA_DIR/creds/$f" 2>/dev/null || true
  log "  → creds/$f"
done < <(docker exec "$CONTAINER" sh -c 'ls -1A '"$SRC_ROOT"'/creds/ 2>/dev/null')

log "Kopiere models/ …"
docker cp "$CONTAINER:$SRC_ROOT/models/." "$DATA_DIR/models/"
chmod 644 "$DATA_DIR/models/"* 2>/dev/null || true
log "  → $(ls "$DATA_DIR/models" | tr '\n' ' ')"

log "Fertig. Daten-Dir: $DATA_DIR"
log "  Start: cd <proj>/standalone && docker compose up -d --build"
