#!/bin/bash
# deploy-test.sh — Testet die Fail-Safes von deploy.sh mit absichtlichen Fehlern.
#
# Jeder Test:
#   1. Fehler einbauen (Datei direkt patchen)
#   2. ./deploy.sh --no-commit --dry-run laufen lassen (muss ABBRECHEN)
#   3. Prüfen, ob abgebrochen wurde UND die richtige Ursache benannt ist
#   4. Fehler rückgängig machen (git checkout der Datei)
#
# WICHTIG — warum --no-commit: deploy.sh committet in Stufe 2 automatisch.
# Ohne diesen Schalter würden absichtlich kaputte Dateien in der Git-History
# landen (drei Commits mit Syntaxfehlern). Mit --no-commit bleibt die
# History sauber; der dirty Tree wird nur gewarnt, nicht committet.
#
# Testfälle:
#   T1 Python-Syntaxfehler    → muss abbrechen
#   T2 JS-Syntaxfehler        → muss abbrechen
#   T3 CSS-Klammern kaputt    → muss abbrechen
#   T4 Aufräumen              → keine Spuren im Arbeitsbaum
#
# Aufruf:  ./deploy-test.sh
# RC:      0 = alle Tests bestanden, sonst Anzahl Fehler

set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
DEPLOY="./deploy.sh"

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; CYN=$'\033[36m'; RST=$'\033[0m'
say()  { echo "${CYN}==>${RST} $*"; }
ok()   { echo "${GRN}  ✅${RST} $*"; }
warn() { echo "${YEL}  ⚠️ ${RST} $*"; }
fail() { echo "${RED}  ❌${RST} $*"; }

PASS=0
FAIL=0

# Sicherstellen, dass wir in einem Git-Repo sind (Tests brauchen checkout)
if ! git rev-parse --git-dir >/dev/null 2>&1; then
  echo "FEHLER: kein Git-Repository — Tests brauchen git checkout zum Aufräumen"
  exit 2
fi

# Ausgangsstand merken (für Notfall-Wiederherstellung am Ende)
START_COMMIT=$(git rev-parse HEAD)

cleanup_test_files() {
  # Temporäre Backups wegräumen (nur meine, nicht die vom deploy.sh)
  rm -f /tmp/motion_backup.py /tmp/index_backup.html /tmp/style_backup.css
}

trap cleanup_test_files EXIT

# ================================================================ T1: Python
say "T1: Python-Syntaxfehler einfangen"
cp app/camera/motion.py /tmp/motion_backup.py
printf 'def broken(:\n' >> app/camera/motion.py

OUT=$("$DEPLOY" --no-commit --dry-run 2>&1)
RC=$?

if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q "Python-Syntax fehlerhaft"; then
  ok "T1 bestanden: Abbruch (rc=$RC), Ursache korrekt benannt"
  PASS=$((PASS+1))
else
  fail "T1 FEHLGESCHLAGEN: rc=$RC"
  echo "$OUT" | tail -6 | sed 's/^/       /'
  FAIL=$((FAIL+1))
fi
git checkout -- app/camera/motion.py

# ================================================================ T2: JS
say "T2: JS-Syntaxfehler einfangen"
cp app/web/templates/index.html /tmp/index_backup.html
# Unbalancierte Funktion in den Inline-Block einfügen (vor </script>).
# deploy.sh extrahiert genau diesen Block mit awk — node --check muss meckern.
sed -i 's|^</script>$|function brokenSyntax( { }\n</script>|' app/web/templates/index.html

OUT=$("$DEPLOY" --no-commit --dry-run 2>&1)
RC=$?

if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q "JS-Syntax fehlerhaft"; then
  ok "T2 bestanden: Abbruch (rc=$RC), Ursache korrekt benannt"
  echo "$OUT" | grep -A2 "JS-Syntax fehlerhaft" | head -3 | sed 's/^/       /'
  PASS=$((PASS+1))
else
  fail "T2 FEHLGESCHLAGEN: rc=$RC"
  echo "$OUT" | tail -6 | sed 's/^/       /'
  FAIL=$((FAIL+1))
fi
git checkout -- app/web/templates/index.html

# ================================================================ T3: CSS
say "T3: CSS-Klammer-Unwucht einfangen"
cp app/web/static/style.css /tmp/style_backup.css
printf '.broken {\n' >> app/web/static/style.css

OUT=$("$DEPLOY" --no-commit --dry-run 2>&1)
RC=$?

if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q "CSS-Klammern unausgewogen"; then
  ok "T3 bestanden: Abbruch (rc=$RC), Ursache korrekt benannt"
  PASS=$((PASS+1))
else
  fail "T3 FEHLGESCHLAGEN: rc=$RC"
  echo "$OUT" | tail -6 | sed 's/^/       /'
  FAIL=$((FAIL+1))
fi
git checkout -- app/web/static/style.css

# ================================================================ T4: Sauber?
say "T4: Keine Spuren im Arbeitsbaum"

# Nur die Dateien prüfen, die diese Tests anfassen — nicht den ganzen Baum.
# (Ein pauschaler Tree-Check meldet auch eigene, noch uncommittete Neuzugänge
# wie dieses Skript hier — das ist ein Fehlalarm, keine Testspur.)
TEST_TARGETS=(app/camera/motion.py app/web/templates/index.html app/web/static/style.css)
SPUREN=0
for f in "${TEST_TARGETS[@]}"; do
  if ! git diff --quiet -- "$f" 2>/dev/null; then
    fail "Testspur: $f wurde nicht wiederhergestellt"
    git diff --stat -- "$f" | sed 's/^/       /'
    SPUREN=$((SPUREN+1))
  fi
done

if [ "$SPUREN" -eq 0 ]; then
  ok "T4 bestanden: alle ${#TEST_TARGETS[@]} Test-Zieldateien unverändert"
  PASS=$((PASS+1))
else
  fail "T4 FEHLGESCHLAGEN: $SPUREN Datei(en) tragen noch Testschäden"
  warn "zurücksetzen: git checkout -- ${TEST_TARGETS[*]}"
  FAIL=$((FAIL+1))
fi

# ================================================================ Auswertung
echo
if [ "$FAIL" -eq 0 ]; then
  say "Ergebnis: $PASS/$((PASS+FAIL)) Tests bestanden"
  echo "${GRN}Alle Fail-Safes greifen. deploy.sh schützt vor kaputtem Code.${RST}"
  exit 0
else
  say "Ergebnis: $PASS/$((PASS+FAIL)) Tests bestanden, $FAIL fehlgeschlagen"
  echo "${RED}Nicht alle Fail-Safes greifen — deploy.sh hat Lücken.${RST}"
  exit "$FAIL"
fi
