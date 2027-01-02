#!/usr/bin/env bash
# SchorschisDVR — Config-Backup (02.01.2027, nach Mount-Bug-Lektion)
#
# Sichert config.json, settings.json und creds/ in ein SEPARATES
# Backup-Verzeichnis (außerhalb DVR_DATA_DIR — damit ein defekter
# Bind-Mount die Backups nicht selbst zerfressen kann).
#
# Hintergrund (02.01.): Beim `docker compose up --force-recreate` hat
# Docker eine fehlende config.json als Bind-Mount-Source durch ein
# leeres VERZEICHNIS ersetzt — die Live-Config war weg. Backups in
# ein separates Verzeichnis überleben so einen Defekt.
#
# Cron (z. B. /etc/cron.d/schorschisdvr-backup):
#   */30 * * * * root /opt/schorschisdvr/tools/backup_config.sh >/dev/null 2>&1
#
# Restore:
#   Die Zip-Tarren liegen unter $BACKUP_DIR. Einzelne Datei:
#   tar -xzf $BACKUP_DIR/<timestamp>.tar.gz -C $DVR_DATA_DIR config.json
set -euo pipefail

DVR_DATA_DIR="${DVR_DATA_DIR:-/var/lib/schorschisdvr}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/schorschisdvr}"
KEEP="${BACKUP_KEEP:-48}"   # 48 × 30 min = 24 h retention ( Cron-Intervall )

TS="$(date +%Y%m%d-%H%M%S)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

# Zu sichernde Items (nur wenn vorhanden)
ITEMS=()
for f in config.json settings.json; do
    [ -f "$DVR_DATA_DIR/$f" ] && ITEMS+=("$f")
done
[ -d "$DVR_DATA_DIR/creds" ] && ITEMS+=("creds")

if [ ${#ITEMS[@]} -eq 0 ]; then
    echo "backup_config: nichts zu sichern in $DVR_DATA_DIR" >&2
    exit 1
fi

# Ins Stage-Verzeichnis kopieren (tar relativ zum Daten-Dir)
tar -czf "$STAGE/$TS.tar.gz" -C "$DVR_DATA_DIR" "${ITEMS[@]}"

mkdir -p "$BACKUP_DIR"
mv "$STAGE/$TS.tar.gz" "$BACKUP_DIR/$TS.tar.gz"
chmod 600 "$BACKUP_DIR/$TS.tar.gz"   # creds enthalten Secrets

# Retention: ältere Snapshots löschen
ls -1t "$BACKUP_DIR"/*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    rm -f "$old"
done

echo "backup_config: $BACKUP_DIR/$TS.tar.gz (${#ITEMS[@]} Items, KEEP=$KEEP)"