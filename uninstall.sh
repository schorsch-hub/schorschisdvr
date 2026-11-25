#!/bin/bash
# uninstall.sh — SchorschisDVR NATIVE Installation sauber entfernen.
#
# Macht: systemd-Unit stoppen + deaktivieren, Unit + Env-Datei löschen,
# App-Verzeichnis (/opt/schorschisdvr) entfernen.
#
# Daten (/var/lib/schorschisdvr) bleiben PER DEFAULT ERHALTEN — Aufnahmen,
# config.json und Kamera-Creds sind wertvoll und gehören nicht zur App.
# Erst mit --purge werden sie mitgelöscht (mit Bestätigung).
#
# Aufruf (als root):
#   ./uninstall.sh             App + Service entfernen, Daten behalten
#   ./uninstall.sh --purge     App + Service + Daten entfernen (mit Promt)
#   ./uninstall.sh --dry-run   nur anzeigen, nichts ändern
#
# Hinweis: Docker-Installationen deinstallierst du NICHT mit diesem Skript —
# die laufen über 'docker compose down' + 'docker volume' (siehe README).

PREFIX="${PREFIX:-/opt/schorschisdvr}"
DATA="${DATA:-/var/lib/schorschisdvr}"
DRY_RUN=0
PURGE=0

for a in "$@"; do
  case "$a" in
    --purge)   PURGE=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --help|-h)
      grep '^#' "$0" | sed 's/^# \{0,1\}//' | sed -n '2,14p'
      exit 0 ;;
  esac
done

fail() { echo "FEHLER: $*" >&2; exit 1; }
run()  { if [ $DRY_RUN -eq 1 ]; then echo "  [dry-run] $*"; else eval "$@"; fi; }

echo "=== SchorschisDVR — Deinstallation ==="
echo "  App:   $PREFIX"
echo "  Daten: $DATA  $([ $PURGE -eq 1 ] && echo '(WIRD GELÖSCHT)' || echo '(wird behalten)')"
[ $DRY_RUN -eq 1 ] && echo "  MODUS: dry-run"
echo ""

[ "$(id -u)" = "0" ] || fail "als root ausführen (sudo ./uninstall.sh)"

if [ ! -e "$PREFIX" ] && ! systemctl list-unit-files 2>/dev/null | grep -q '^schorschisdvr'; then
  echo "  Keine Installation gefunden (kein $PREFIX, keine Unit) — nichts zu tun."
  exit 0
fi

# ---------------------------------------------------------------- 1. Service
echo "  Stoppe Service…"
run "systemctl disable --now schorschisdvr.service 2>/dev/null"
run "systemctl reset-failed schorschisdvr.service 2>/dev/null"

# ---------------------------------------------------------------- 2. Unit + Env
echo "  Lösche systemd-Unit + Env-Datei…"
run "rm -f /etc/systemd/system/schorschisdvr.service"
run "rm -f /etc/schorschisdvr.env"
run "systemctl daemon-reload 2>/dev/null"

# ---------------------------------------------------------------- 3. App
echo "  Entferne App-Verzeichnis…"
run "rm -rf '$PREFIX'"

# ---------------------------------------------------------------- 4. Daten
if [ $PURGE -eq 1 ]; then
  echo ""
  echo "  --purge: Daten unter $DATA werden gelöscht (Aufnahmen, config, Creds)."
  if [ $DRY_RUN -eq 0 ]; then
    printf "  Wirklich? Ja/Nein: "
    read -r ANS
    case "$ANS" in
      [yY]|[jJ]|[yY]a) : ;;
      *) echo "  Abgebrochen — Daten bleiben erhalten."; exit 0 ;;
    esac
  fi
  echo "  Lösche Daten…"
  run "rm -rf '$DATA'"
else
  echo "  Behalte Daten unter $DATA (mit --purge entfernen)."
fi

echo ""
echo "=== Deinstallation fertig ==="
echo "  Deinstalliert: Service, Unit, Env, App."
[ $PURGE -ne 1 ] && echo "  Daten übrig: $DATA"
echo "  Docker-Installation? Die läuft über 'docker compose down' — dieses"
echo "  Skript betrifft nur die native Installation."
