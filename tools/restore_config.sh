#!/usr/bin/env bash
# SchorschisDVR — Config-Restore (Gegenstück zu backup_config.sh)
#
# Usage:
#   restore_config.sh                  # neuester Snapshot
#   restore_config.sh 20270102-031500  # bestimmter Snapshot
#   restore_config.sh --list           # verfügbare Snapshots
set -euo pipefail

DVR_DATA_DIR="${DVR_DATA_DIR:-/var/lib/schorschisdvr}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/schorschisdvr}"

if [ "${1:-}" = "--list" ]; then
    ls -1t "$BACKUP_DIR"/*.tar.gz 2>/dev/null || { echo "keine Snapshots"; exit 1; }
    exit 0
fi

if [ -n "${1:-}" ]; then
    SNAP="$BACKUP_DIR/$1.tar.gz"
else
    SNAP="$(ls -1t "$BACKUP_DIR"/*.tar.gz 2>/dev/null | head -1)"
fi

[ -f "$SNAP" ] || { echo "Snapshot nicht gefunden: $SNAP" >&2; exit 1; }

echo "Restore aus: $SNAP"
echo "Ziel:        $DVR_DATA_DIR"
read -r -p "Fortfahren? [j/N] " ANTWORT
[ "$ANTWORT" = "j" ] || { echo "abgebrochen"; exit 1; }

tar -xzf "$SNAP" -C "$DVR_DATA_DIR"
echo "Restore fertig. App neustarten: docker restart schorschisdvr"