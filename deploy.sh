#!/bin/bash
# deploy.sh — SchorschisDVR Deployment (Host-Source → AgentZero-Container)
#
# Pipeline (in dieser Reihenfolge, jede Stufe muss bestehen):
#   1. Prüfungen  : Python-Syntax, JS-Syntax (inline <script>), CSS-Klammern
#   2. Commit     : dirty Tree wird automatisch committet (oder --no-commit)
#   3. Backup     : deploybare Quelldateien aus dem Container sichern
#   4. Deploy     : docker cp der geänderten/neuen Dateien
#   5. Neustart   : supervisorctl restart (Fallback: start.sh)
#   6. Health     : /api/health im Container
#   7. Abgleich   : md5 lokal vs. Container (beweist, dass die Kopie ankam)
#   8. Rollback   : bei Health-Fehler → Backup zurück + Neustart + Re-Check
#
# Aufruf:
#   ./deploy.sh                     volle Pipeline (mit Auto-Commit)
#   ./deploy.sh -m "Nachricht"      eigenen Commit-Text verwenden
#   ./deploy.sh --dry-run           nur Prüfungen (1), nichts deployen
#   ./deploy.sh --no-commit         deployen ohne Commit (warnt bei dirty tree)
#   ./deploy.sh --help              diese Hilfe
#
# Warum dieses Skript: aus der Werkstatt heraus wurde immer wieder per
# docker cp deployed (py_compile von Hand, Neustart von Hand). Das ging gut,
# solange ich aufgepasst habe — genau dieses "solange" ist das Risiko.
# Hier läuft nichts durch, wenn eine Stufe scheitert.

# Kein set -e: ich will explizite Fehlerbehandlung + Rollback, nicht Abbruch
# an unerwarteter Stelle.
set -uo pipefail

# ---------------------------------------------------------------- Konfig
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR" || { echo "FEHLER: Projektverzeichnis nicht gefunden"; exit 1; }

CONTAINER="${CONTAINER:-agentzero}"
REMOTE_DIR="${REMOTE_DIR:-/a0/usr/workdir/schorschisdvr}"
APP_PORT="${APP_PORT:-8091}"
# Log-Datei im Container — wird für die Neustart-Bestätigung gebraucht (s.u.)
APP_LOG_CONTAINER="${APP_LOG_CONTAINER:-/tmp/schorschisdvr-app.log}"
BACKUP_BASE="${BACKUP_BASE:-/tmp/schorschisdvr-deploy-backup}"

export SUDO_ASKPASS="${SUDO_ASKPASS:-/home/tecci/.openclaw/scripts/sudo-askpass.sh}"

# Docker braucht auf diesem Host sudo (Socket gehört root). Als Funktion
# gekapselt, damit jeder docker-Aufruf unten (ps/cp/exec) automatisch sudo
# nutzt — sonst scheitert Stufe 3 mit "permission denied" auf dem Socket.
if [ -n "${SCHORSCHISDVR_DOCKER_SUDO:-1}" ]; then
  if ! docker ps >/dev/null 2>&1; then
    # ACHTUNG (aus dem Ernstfall gelernt, zwei Fehlversuche):
    #   1) 'sudo -A docker ...'      → Endlosrekursion: 'docker' zeigt in der
    #                                 Funktion wieder auf die Funktion.
    #   2) 'sudo -A command docker'  → 'command' ist ein SHELL-BUILTIN, das
    #                                 /usr/bin/sudo als externes Programm
    #                                 nicht kennt → "command not found".
    # Deshalb: absoluter Pfad zum Binary.
    docker() { sudo -A /usr/bin/docker "$@"; }
  fi
fi

DRY_RUN=0
NO_COMMIT=0
COMMIT_MSG=""

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; CYN=$'\033[36m'; RST=$'\033[0m'
say()  { echo "${CYN}==>${RST} $*"; }
ok()   { echo "${GRN}  ✅${RST} $*"; }
warn() { echo "${YEL}  ⚠️${RST} $*"; }
fail() { echo "${RED}  ❌${RST} $*"; }
die()  { echo "${RED}FEHLER:${RST} $*" >&2; exit 1; }

usage() {
  sed -n '2,25p' "$0" | sed 's/^# \?//'
  exit 0
}

# ------------------------------------------------------- Argument-Parsing
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)  DRY_RUN=1 ;;
    --no-commit) NO_COMMIT=1 ;;
    -m|--message)
      [ $# -ge 2 ] || die "-m braucht einen Text"
      COMMIT_MSG="$2"; shift ;;
    -h|--help) usage ;;
    *) die "Unbekannte Option: $1 (siehe --help)" ;;
  esac
  shift
done

# Host-Layout : app/camera/…, app/web/…, app/start.sh, app/Dockerfile …
# Container    : camera/…,  web/…,  start.sh, Dockerfile … (KEIN app/-Prefix!)
# Ohne dieses Mapping scheitert jeder docker cp mit "no such file or directory".
# Ernstfall-Fund: das Skript behauptete 19 fehlgeschlagene Kopien, weil es
# app/web/static/style.css im Container suchte — dort liegt web/static/style.css.
host_to_remote() {
  case "$1" in
    app/*) echo "$REMOTE_DIR/${1#app/}" ;;
    *)     echo "$REMOTE_DIR/$1" ;;
  esac
}

# --- App-Neustart: Supervisor-bewusst (10.11.) -----------------------
# Läuft die App unter supervisord (Autostart beim Container-Start, seit
# 10.11.), MUSS supervisorctl restart benutzt werden. Würde weiter
# ./start.sh gerufen, killte das jeden web.app:app-Prozess — inklusive den
# beaufsichtigten. Supervisor würde sofort neu starten, danach startete
# start.sh seinen eigenen Daemon → Port-Konflikt, und am Ende läge wieder
# eine unbetreute Instanz da. Der nächste Container-Neustart hätte die App
# dann erneut sang- und klanglos verloren — genau der Bug vom 10.11.
app_restart() {
  if docker exec "$CONTAINER" supervisorctl status run_schorschisdvr 2>/dev/null \
      | grep -qE '^run_schorschisdvr[[:space:]]'; then
    echo "Neustart via supervisorctl (App ist beaufsichtigt)"
    docker exec "$CONTAINER" supervisorctl restart run_schorschisdvr
  else
    echo "Neustart via start.sh (kein Supervisor-Eintrag)"
    docker exec "$CONTAINER" bash -c "cd '$REMOTE_DIR' && ./start.sh"
  fi
}

DEPLOY_START=$(date +%s)

# =====================================================================
# STUFE 1 — Prüfungen
# =====================================================================
say "Stufe 1/7: Prüfungen"

[ -d app ] || die "app/ nicht gefunden — laufe ich im Projektverzeichnis?"
[ -f app/web/app.py ] || die "app/web/app.py fehlt"

# --- deploybare Dateien bestimmen (dynamisch, damit Neues automatisch dabei) ---
mapfile -t DEPLOY_FILES < <(
  find app/camera app/web -type f \
    ! -path "*__pycache__*" ! -name "*.pyc" ! -name "config.json" 2>/dev/null
  echo "app/start.sh"
  echo "app/mediamtx.yml"
  echo "app/requirements.txt"
  echo "app/Dockerfile"
  # Läuft im Container (Test-Fixture für Kamera 'kitest')
  echo "teststream.sh"
)
# Duplikate entfernen + sortieren (find liefert app/start.sh doppelt, falls ...)
mapfile -t DEPLOY_FILES < <(printf '%s\n' "${DEPLOY_FILES[@]}" | sort -u)

[ "${#DEPLOY_FILES[@]}" -gt 0 ] || die "keine deploybaren Dateien gefunden"
ok "${#DEPLOY_FILES[@]} deploybare Dateien ermittelt"

# --- 1a) Python-Syntax ---
PY_BAD=0
while IFS= read -r f; do
  [ -f "$f" ] || continue
  if ! python3 -m py_compile "$f" 2>/tmp/deploy-pyerr.txt; then
    fail "Python-Syntax: $f"
    sed 's/^/       /' /tmp/deploy-pyerr.txt | head -5
    PY_BAD=1
  fi
done < <(find app -name "*.py" ! -path "*__pycache__*")
[ "$PY_BAD" -eq 0 ] && ok "Python-Syntax (alle Module)" || die "Python-Syntax fehlerhaft"

# --- 1b) JS-Syntax (inline <script>-Block aus index.html) ---
JS_FILE=app/web/templates/index.html
if [ -f "$JS_FILE" ]; then
  # Nur den INLINE-Block extrahieren: '<script>' allein startet,
  # '</script>' endet. Die externe Quelle (<script src=...>) bleibt außen vor.
  awk '/^<script>$/ {f=1; next} /^<\/script>$/ {f=0} f' "$JS_FILE" > /tmp/deploy-jscheck.js
  JS_LINES=$(wc -l < /tmp/deploy-jscheck.js)
  if [ "$JS_LINES" -lt 50 ]; then
    warn "nur $JS_LINES JS-Zeilen extrahiert — Block-Erkennung prüfen"
  fi
  if command -v node >/dev/null 2>&1; then
    if node --check /tmp/deploy-jscheck.js 2>/tmp/deploy-jserr.txt; then
      ok "JS-Syntax ($JS_LINES Zeilen inline)"
    else
      fail "JS-Syntax fehlerhaft:"
      sed 's/^/       /' /tmp/deploy-jserr.txt | head -8
      die "JS-Syntax fehlerhaft — Deployment abgebrochen"
    fi
  else
    warn "node nicht gefunden — JS-Prüfung übersprungen"
  fi
fi

# --- 1c) CSS-Klammer-Balance (fängt abgeschnittene Dateien) ---
CSS_FILE=app/web/static/style.css
if [ -f "$CSS_FILE" ]; then
  OPEN=$(tr -cd '{' < "$CSS_FILE" | wc -c)
  CLOSE=$(tr -cd '}' < "$CSS_FILE" | wc -c)
  if [ "$OPEN" -eq "$CLOSE" ]; then
    ok "CSS-Klammern balanciert ($OPEN Paare)"
  else
    fail "CSS-Klammern unausgewogen: $OPEN '{' vs $CLOSE '}'"
    die "CSS wirkt beschädigt — Deployment abgebrochen"
  fi
fi

if [ "$NO_COMMIT" -eq 1 ]; then
  if [ -n "$(git status --porcelain 2>/dev/null | grep -v '^!!')" ]; then
    warn "Arbeitsbaum ist dirty und --no-commit ist gesetzt"
    warn "es wird uncommitteter Stand deployet:"
    git status --short | grep -v '^!!' | head -10 | sed 's/^/       /'
  fi
fi

# =====================================================================
# STUFE 2 — Commit
# =====================================================================
say "Stufe 2/7: Commit"

if ! git rev-parse --git-dir >/dev/null 2>&1; then
  warn "kein Git-Repository — Stufe übersprungen"
else
  DIRTY=$(git status --porcelain | grep -v '^!!' || true)
  if [ -z "$DIRTY" ]; then
    ok "Arbeitsbaum clean, nichts zu committen"
  elif [ "$NO_COMMIT" -eq 1 ]; then
    warn "dirty Tree, Commit übersprungen (--no-commit)"
  else
    DEFAULT_MSG="Deploy $(date '+%d.%m.%Y %H:%M') — $(git diff --name-only; git ls-files --others --exclude-standard | grep -v '^!!' | head -20 | tr '\n' ' ')"
    git add -A
    git commit -q -m "${COMMIT_MSG:-$DEFAULT_MSG}"
    ok "Commit: $(git log --oneline -1)"
  fi
fi
DEPLOY_COMMIT=$(git rev-parse --short HEAD 2>/dev/null || echo "?")
# Version für die WebUI (21.11.): der Commit-Hash wandert in eine Datei
# im Container, die App liest sie beim Index-Aufruf und zeigt sie im
# Header — Mike sieht immer, WELCHE Version läuft.
echo -n "$DEPLOY_COMMIT $(date '+%d.%m.%y %H:%M')" > /tmp/.deploy-version-tmp
docker cp /tmp/.deploy-version-tmp "$CONTAINER:/tmp/schorschisdvr-version" >/dev/null 2>&1 \
  && rm -f /tmp/.deploy-version-tmp

if [ "$DRY_RUN" -eq 1 ]; then
  say "Dry-Run: Prüfungen bestanden, kein Deployment durchgeführt"
  say "Würde deployen: ${#DEPLOY_FILES[@]} Dateien (Commit ${DEPLOY_COMMIT})"
  exit 0
fi

# =====================================================================
# STUFE 3 — Backup aus dem Container
# =====================================================================
say "Stufe 3/7: Backup der laufenden Version"

if ! docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  die "Container '$CONTAINER' läuft nicht"
fi
ok "Container '$CONTAINER' läuft"

BACKUP_DIR="$BACKUP_BASE/$(date '+%Y%m%d_%H%M%S')"
mkdir -p "$BACKUP_DIR"
BACKED_UP=0
for f in "${DEPLOY_FILES[@]}"; do
  [ -f "$f" ] || continue
  mkdir -p "$BACKUP_DIR/$(dirname "$f")"
  if docker cp "$CONTAINER:$(host_to_remote "$f")" "$BACKUP_DIR/$f" >/dev/null 2>&1; then
    BACKED_UP=$((BACKED_UP+1))
  fi
done
if [ "$BACKED_UP" -gt 0 ]; then
  ok "$BACKED_UP Dateien gesichert → $BACKUP_DIR"
else
  warn "keine Backup-Dateien holbar (Erst-Deployment?) — Rollback nicht möglich"
fi

# =====================================================================
# STUFE 4 — Deploy
# =====================================================================
say "Stufe 4/7: Dateien übertragen"

# Nur kopieren, was sich geändert hat: lokale md5 vs. Container-md5.
COPIED=0; SKIPPED=0; FAILED=0
for f in "${DEPLOY_FILES[@]}"; do
  [ -f "$f" ] || continue
  LOCAL_MD5=$(md5sum "$f" | awk '{print $1}')
  REMOTE_MD5=$(docker exec "$CONTAINER" md5sum "$(host_to_remote "$f")" 2>/dev/null | awk '{print $1}')
  if [ "$LOCAL_MD5" = "$REMOTE_MD5" ]; then
    SKIPPED=$((SKIPPED+1))
    continue
  fi
  if docker cp "$f" "$CONTAINER:$(host_to_remote "$f")" >/dev/null 2>&1; then
    COPIED=$((COPIED+1))
  else
    fail "Kopie fehlgeschlagen: $f → $(host_to_remote "$f")"
    FAILED=$((FAILED+1))
  fi
done
[ "$FAILED" -eq 0 ] || die "$FAILED Datei(en) konnten nicht kopiert werden"
if [ "$COPIED" -eq 0 ]; then
  ok "keine Änderungen — alle $SKIPPED Dateien identisch"
else
  ok "$COPIED Datei(en) deployt, $SKIPPED unverändert"
fi

# =====================================================================
# STUFE 5 — Neustart
# =====================================================================
say "Stufe 5/7: Neustart"

# Zeilenzahl des App-Logs VOR dem Neustart. Danach zaehlen nur die NEUEN
# Zeilen — timezone-sicher, ohne Zeit-Strings zu parsen.
#
# Zwei Fallen steckten in diesem Check (beide vom 10.11., beide erst durch
# den Test gefunden):
#   1) Zeitmarken-Vergleich: date +%s ist UTC, das Log ist Lokalzeit
#      (UTC+1) — ein Deploy nahe Mitternacht haette frische Zeilen als
#      "alt" verworfen. Zeilenzaehlen kennt das Problem nicht.
#   2) Falsches Signal: gesucht wurde "started (PID …)" — das schreibt
#      start.sh aber auf seine STDOUT, nicht ins App-Log. Ein echter
#      Neustart wurde damit nie bestaetigt. Richtig ist uvicorns eigene
#      Zeile "Started server process", die wirklich im Log landet.
LOG_ZEILEN_VORHER=$(docker exec "$CONTAINER" bash -c "wc -l < '$APP_LOG_CONTAINER' 2>/dev/null || echo 0" | tr -dc '0-9')
LOG_ZEILEN_VORHER=${LOG_ZEILEN_VORHER:-0}

app_restart 2>&1 | sed 's/^/       /'
START_RC=${PIPESTATUS[0]}

if [ "$START_RC" -ne 0 ]; then
  fail "Neustart-Script scheiterte (rc=$START_RC) — neue Datei ist NICHT aktiv"
else
  # Kurz nachfassen: die neue Zeile kann einen Moment brauchen, bis sie
  # geschrieben ist (start.sh wartet zwar auf /api/health, aber der
  # Log-Eintrag kommt aus einem anderen Prozess).
  START_EVIDENZ=0
  for _ in 1 2 3 4 5 6; do
    CAND=$(docker exec "$CONTAINER" bash -c \
      "tail -n +$((LOG_ZEILEN_VORHER+1)) '$APP_LOG_CONTAINER' 2>/dev/null" \
      | grep -c 'Started server process' || true)
    if [ "${CAND:-0}" -ge 1 ]; then START_EVIDENZ=$CAND; break; fi
    sleep 1
  done
  if [ "${START_EVIDENZ:-0}" -ge 1 ]; then
    ok "Neustart bestaetigt ($START_EVIDENZ frische Server-Start-Zeile(n) im Log)"
  else
    fail "Kein frische Server-Start im Log ($APP_LOG_CONTAINER)"
    fail "start.sh hat nicht durchgeschaltet — neue Datei ist NICHT aktiv"
  fi
fi

# =====================================================================
# STUFE 6 — Health-Check
# =====================================================================
say "Stufe 6/7: Health-Check"

HEALTH=""
for i in $(seq 1 10); do
  HEALTH=$(docker exec "$CONTAINER" curl -s --max-time 5 \
    "http://localhost:$APP_PORT/api/health" 2>/dev/null || true)
  [ -n "$HEALTH" ] && echo "$HEALTH" | grep -q '"status"' && break
  [ "$i" -eq 1 ] && echo "       warte auf Health..."
  sleep 1
done

if echo "$HEALTH" | grep -q '"status"'; then
  CAMERAS=$(echo "$HEALTH" | grep -o '"cameras":[0-9]*' | cut -d: -f2)
  ok "App läuft: $HEALTH (Kameras: ${CAMERAS:-?})"
else
  fail "Health-Check fehlgeschlagen: ${HEALTH:-keine Antwort}"
fi

# =====================================================================
# STUFE 7 — Abgleich (md5 lokal vs. Container) + ggf. Rollback
# =====================================================================
say "Stufe 7/7: Abgleich"

MISMATCH=0
for f in "${DEPLOY_FILES[@]}"; do
  [ -f "$f" ] || continue
  L=$(md5sum "$f" | awk '{print $1}')
  R=$(docker exec "$CONTAINER" md5sum "$(host_to_remote "$f")" 2>/dev/null | awk '{print $1}')
  if [ -n "$R" ] && [ "$L" != "$R" ]; then
    fail "Abweichung: $f (lokal $L / container $R)"
    MISMATCH=$((MISMATCH+1))
  fi
done
[ "$MISMATCH" -eq 0 ] && ok "alle deployten Dateien stimmen überein"

DEPLOY_OK=1
if ! echo "$HEALTH" | grep -q '"status"'; then DEPLOY_OK=0; fi
if [ "$MISMATCH" -gt 0 ]; then DEPLOY_OK=0; fi
# Harte Bedingungen statt der toten Abfrage von vorher: Der Neustart MUSS
# geglückt sein (Exit-Code 0 UND ein "started (PID" im App-Log). Vorher
# prüfte das Script nur `START_RC != 0 && COPIED == 0` — im Normalfall
# (Dateien wurden kopiert) wurde ein gescheiterter Neustart komplett
# ignoriert und als Erfolg gemeldet, weil der Health-Check danach gegen
# die ALTE App prüfte und die antwortete.
if [ "$START_RC" -ne 0 ]; then DEPLOY_OK=0; fi
if [ "${START_EVIDENZ:-0}" -eq 0 ]; then DEPLOY_OK=0; fi

if [ "$DEPLOY_OK" -eq 1 ]; then
  ELAPSED=$(( $(date +%s) - DEPLOY_START ))
  echo
  say "Deployment erfolgreich (${ELAPSED}s)"
  echo "  Commit   : $DEPLOY_COMMIT"
  echo "  Dateien  : $COPIED deployt, $SKIPPED unverändert, ${#DEPLOY_FILES[@]} gesamt"
  echo "  Kameras  : ${CAMERAS:-?}"
  echo "  Backup   : $BACKUP_DIR"
  echo
  echo "Prüfen:  docker exec $CONTAINER curl -s localhost:$APP_PORT/api/health"
  exit 0
fi

# ------------------------------------------------------------ Rollback
echo
warn "Deployment fehlgeschlagen — Rollback aus $BACKUP_DIR"
if [ "$BACKED_UP" -eq 0 ]; then
  fail "kein Backup vorhanden — manueller Eingriff nötig"
  echo "  Log im Container: tail -50 /tmp/schorschisdvr-app.log"
  exit 1
fi

RESTORED=0
for f in "${DEPLOY_FILES[@]}"; do
  [ -f "$BACKUP_DIR/$f" ] || continue
  if docker cp "$BACKUP_DIR/$f" "$CONTAINER:$(host_to_remote "$f")" >/dev/null 2>&1; then
    RESTORED=$((RESTORED+1))
  else
    fail "Restore fehlgeschlagen: $f"
  fi
done
ok "$RESTORED Dateien zurückgespielt"

app_restart >/dev/null 2>&1
sleep 2
HEALTH2=$(docker exec "$CONTAINER" curl -s --max-time 5 \
  "http://localhost:$APP_PORT/api/health" 2>/dev/null || true)
if echo "$HEALTH2" | grep -q '"status"'; then
  ok "Rollback erfolgreich — App läuft wieder: $HEALTH2"
  echo "  Backup des Fehlversuchs bleibt unter: $BACKUP_DIR"
  exit 1
else
  fail "Rollback fehlgeschlagen — App läuft nicht"
  echo "  Log: docker exec $CONTAINER tail -50 /tmp/schorschisdvr-app.log"
  exit 1
fi
