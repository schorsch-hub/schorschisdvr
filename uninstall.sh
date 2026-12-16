#!/bin/bash
# uninstall.sh — SchorschisDVR deinstallieren (interaktiv ODER per Flags).
#
# Macht NATIV: systemd-Unit stoppen + deaktivieren, Unit + Env-Datei löschen,
# App-Verzeichnis (/opt/schorchisdvr) entfernen.
# Macht DOCKER: 'docker compose down' im standalone/-Verzeichnis (mit oder
# ohne -v für die Daten).
#
# Daten (/opt/schorschisdvr-data, DVR_DATA_DIR) bleiben PER DEFAULT ERHALTEN —
# Aufnahmen, config.json und Kamera-Creds sind wertvoll und gehören nicht
# zur App. Erst mit --purge werden sie mitgelöscht (mit Bestätigung).
#
# Aufruf:
#   ./uninstall.sh                        interaktiv (fragt Modus, Purge)
#   ./uninstall.sh --docker --purge       Docker + Daten, non-interaktiv
#   ./uninstall.sh --native --yes         nativ, ohne Rückfragen, Daten bleiben
#   ./uninstall.sh --dry-run              nur anzeigen, nichts ändern
#
# Flags gewinnen immer über den Dialog. Ohne TTY (CI/Pipe) greifen Defaults.

set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/installer/dialog.sh"

# ------------------------------------------------------------ Flag-Parsing
MODE=""                 # "" = noch nicht gewählt (dann Dialog)
PREFIX="${PREFIX:-/opt/schorschisdvr}"
DATA="${DATA:-/opt/schorschisdvr-data}"
DRY_RUN=0
PURGE=0
ASSUME_YES=0
FLAGS_GEGEBEN=0

# Nur INHALTLICHE Flags (Modus/Purge/Pfade) unterdrücken den Dialog.
# --dry-run (Vorschau) und --yes (Auto-Bestätigung) fragen weiter.
while [ $# -gt 0 ]; do
  case "$1" in
    --docker|--native) MODE="${1#--}"; FLAGS_GEGEBEN=1; shift ;;
    --purge)   PURGE=1; FLAGS_GEGEBEN=1; shift ;;
    --prefix)  [ -n "${2:-}" ] || { echo "FEHLER: --prefix braucht einen Wert" >&2; exit 2; }
               PREFIX="$2"; FLAGS_GEGEBEN=1; shift 2 ;;
    --data)    [ -n "${2:-}" ] || { echo "FEHLER: --data braucht einen Wert" >&2; exit 2; }
               DATA="$2"; FLAGS_GEGEBEN=1; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --yes|-y)  ASSUME_YES=1; shift ;;
    --help|-h)
      grep '^#' "$0" | sed 's/^# \{0,1\}//' | sed -n '2,22p'
      exit 0 ;;
    *) echo "Unbekanntes Argument: $1 (siehe --help)" >&2; exit 2 ;;
  esac
done

# ------------------------------------------------------------ Dialog
dlg_header "SchorschisDVR — Deinstallation"
dlg_note_noninteractive

if [ -z "$MODE" ] && interactive_ok "$FLAGS_GEGEBEN"; then
  ask_choice MODE "Was soll deinstalliert werden?" docker docker native
fi
MODE="${MODE:-docker}"

# Purge (Daten löschen) — immer fragen wenn interaktiv (zerstörerisch!).
if [ $PURGE -eq 0 ] && interactive_ok "$FLAGS_GEGEBEN"; then
  ask_yesno PURGE_ANSWER "Aufnahmen + Config + Creds MIT löschen?" no
  [ "$PURGE_ANSWER" = "yes" ] && PURGE=1
fi

# Zusammenfassung
DOCKER_DIR="$SCRIPT_DIR/standalone"
ZUSAMMENFASSUNG=("Modus:        $MODE")
if [ "$MODE" = "native" ]; then
  ZUSAMMENFASSUNG+=(
    "App:          $PREFIX"
    "Service:      systemd 'schorschisdvr'"
  )
else
  ZUSAMMENFASSUNG+=(
    "Verzeichnis:  $DOCKER_DIR"
    "Container:    schorschisdvr (compose down)"
  )
fi
[ $PURGE -eq 1 ] && ZUSAMMENFASSUNG+=("Daten:        $DATA (WIRD GELÖSCHT!)") \
                   || ZUSAMMENFASSUNG+=("Daten:        $DATA (bleiben erhalten)")
[ $DRY_RUN -eq 1 ] && ZUSAMMENFASSUNG+=("MODUS:        dry-run (nichts wird geändert)")

GO="yes"
if [ $ASSUME_YES -ne 1 ] && interactive_ok "$FLAGS_GEGEBEN"; then
  dlg_summary "Zusammenfassung" "${ZUSAMMENFASSUNG[@]}"
  ask_yesno GO "Wirklich deinstallieren?" no
  [ "$GO" = "yes" ] || { echo "  Abgebrochen — nichts geändert."; exit 0; }
else
  dlg_summary "Zusammenfassung" "${ZUSAMMENFASSUNG[@]}"
fi

fail() { echo "FEHLER: $*" >&2; exit 1; }
run()  { if [ $DRY_RUN -eq 1 ]; then echo "  [dry-run] $*"; else eval "$@"; fi; }

echo ""
echo "=== SchorschisDVR — Deinstallation ==="
[ $DRY_RUN -eq 1 ] && echo "  MODUS: dry-run"
echo ""

# ------------------------------------------------------------ Docker-Zweig
if [ "$MODE" = "docker" ]; then
  command -v docker >/dev/null 2>&1 || fail "docker fehlt"
  docker info >/dev/null 2>&1 || fail "Docker-Daemon nicht erreichbar (sudo ./uninstall.sh)"
  echo "  Stoppe + entferne Container in $DOCKER_DIR …"
  (
    cd "$DOCKER_DIR" || fail "Verzeichnis $DOCKER_DIR fehlt"
    if [ $DRY_RUN -eq 1 ]; then
      echo "  [dry-run] docker compose down $([ $PURGE -eq 1 ] && echo '-v')"
    else
      docker compose down $([ $PURGE -eq 1 ] && echo "-v") \
        || fail "docker compose down fehlgeschlagen"
    fi
  )
  if [ $PURGE -eq 1 ]; then
    echo "  Daten-Volumes mit entfernt (-v)."
  else
    echo "  Daten bleiben erhalten (DVR_DATA_DIR aus $DOCKER_DIR/.env)."
  fi
  echo ""
  echo "=== Fertig (Docker) ==="
  exit 0
fi

# ------------------------------------------------------------ Native-Zweig
[ "$MODE" = "native" ] || { echo "FEHLER: unbekannter Modus '$MODE'" >&2; exit 2; }

echo "  App:   $PREFIX"
echo "  Daten: $DATA  $([ $PURGE -eq 1 ] && echo '(WIRD GELÖSCHT)' || echo '(wird behalten)')"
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
    # Ohne TTY (CI/Pipe) gibt es keine Antwort-Moeglichkeit — lesen wuerde
    # endlos blocken (rc=124). Dann entscheidet --yes, sonst Abbruch.
    if [ ! -t 0 ]; then
      if [ $ASSUME_YES -eq 1 ]; then
        echo "  (kein TTY, --yes gesetzt) — loesche."
      else
        echo "  Abgebrochen — kein TTY für Rückfrage und kein --yes gesetzt."
        echo "  Daten bleiben erhalten."
        exit 0
      fi
    else
      printf "  Wirklich? Ja/Nein: "
      read -r ANS
      case "$ANS" in
        [yY]|[jJ]|[yY]a) : ;;
        *) echo "  Abgebrochen — Daten bleiben erhalten."; exit 0 ;;
      esac
    fi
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