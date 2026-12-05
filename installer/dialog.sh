#!/bin/bash
# dialog.sh — gemeinsamer interaktiver Dialog-Kern für install/uninstall.
#
# Genau EINE Aufgabe: Werte abfragen, wenn keine Flags kamen. Kein einziges
# Kommando, das etwas installieren/löschen würde — das bleibt in den
# Aufrufern. So bleibt der Test-Zyklus kurz und die Nicht-Interaktivität
# (CI, Scripting) unberührt.
#
# Regeln, die dieses Modul einhält:
#   * Kein Dialog, wenn stdin kein TTY ist (CI/Pipe) → Defaults gelten.
#   * Kein Dialog, wenn der Aufrufer Flags geliefert hat (Flag gewinnt).
#   * Jeder abgefragte Wert hat einen Default (Enter = behalten).
#   * Abbruch (Ctrl-C/EOF) bricht mit Code 130/1 ab, ohne zu installieren.
#
# Benutzung (source, nicht ausführen):
#   source "$(dirname "$0")/installer/dialog.sh"
#   ask_port 8091            # fragt nur, wenn PORT leer
#   ask_choice "Modus" "docker" "docker" "nativ"
#   ask_yesno "Wirklich?" no
#
# ACHTUNG Dynamic Scoping: Jede Funktion benutzt eigene Präfixe für ihre
# locals (ai_/ac_/ayn_/ap_/_dr_). Niemals __val in zwei verschachtelten
# Funktionen — die innere überschreibt die äußere (hat 20 min Debugging
# gekostet, 3.12.).

# ---------------------------------------------------------------- Grundlage
# Farben nur wenn TTY — in Logs/Pipes sonst ESC-Müll.
if [ -t 1 ]; then
  C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'; C_OFF=$'\033[0m'
  C_ASK=$'\033[36m'; C_OK=$'\033[32m'; C_WARN=$'\033[33m'
else
  C_BOLD=""; C_DIM=""; C_OFF=""; C_ASK=""; C_OK=""; C_WARN=""
fi

DIALOG_ABORT=130

# Ein Tastendruck-Leser: Enter = Default. EOF (Ctrl-D) = Abbruch.
_dlg_read() {
  local _dr_var="$1" _dr_default="$2" _dr_ans
  if ! IFS= read -r _dr_ans; then
    echo "" >&2
    echo "  Eingabe abgebrochen." >&2
    return $DIALOG_ABORT
  fi
  [ -z "$_dr_ans" ] && _dr_ans="$_dr_default"
  printf -v "$_dr_var" '%s' "$_dr_ans"
}

# Text-Eingabe mit Default. $1=Variablenname $2=Prompt $3=Default
ask_input() {
  local ai_v="$1" ai_prompt="$2" ai_def="$3" ai_val
  printf "  %s%s%s %s[%s]%s: " "$C_ASK" "$ai_prompt" "$C_OFF" "$C_DIM" "$ai_def" "$C_OFF"
  _dlg_read ai_val "$ai_def" || return $DIALOG_ABORT
  printf -v "$ai_v" '%s' "$ai_val"
}

# Auswahl aus einer Liste. $1=Variablenname $2=Prompt $3=Default
# $4..=Optionen. Gibt den gewählten Wert in die Variable.
ask_choice() {
  local ac_v="$1" ac_prompt="$2" ac_def="$3"; shift 3
  local ac_opts=("$@") ac_i=1 ac_ans ac_o ac_mark
  echo "  $C_ASK$ac_prompt$C_OFF"
  for ac_o in "${ac_opts[@]}"; do
    ac_mark=" "
    [ "$ac_o" = "$ac_def" ] && ac_mark="›"   # Default markieren
    printf "    %s %d) %s\n" "$ac_mark" "$ac_i" "$ac_o"
    ac_i=$((ac_i+1))
  done
  printf "  Auswahl %s[%s]%s: " "$C_DIM" "$ac_def" "$C_OFF"
  _dlg_read ac_ans "$ac_def" || return $DIALOG_ABORT
  # Nummer akzeptieren (1-basiert) ODER exakten Options-Text.
  if [[ "$ac_ans" =~ ^[0-9]+$ ]] && [ "$ac_ans" -ge 1 ] && [ "$ac_ans" -le "${#ac_opts[@]}" ]; then
    ac_ans="${ac_opts[$((ac_ans-1))]}"
  fi
  local ac_found=0
  for ac_o in "${ac_opts[@]}"; do [ "$ac_o" = "$ac_ans" ] && ac_found=1; done
  if [ $ac_found -eq 0 ]; then
    echo "  '$ac_ans' ist keine der Optionen — nehme Default '$ac_def'." >&2
    ac_ans="$ac_def"
  fi
  printf -v "$ac_v" '%s' "$ac_ans"
}

# Ja/Nein-Frage. $1=Variablenname $2=Prompt $3=Default (yes|no)
ask_yesno() {
  local ayn_v="$1" ayn_prompt="$2" ayn_def="$3" ayn_ans
  local ayn_hint="j/n"
  [ "$ayn_def" = "yes" ] && ayn_hint="J/n"
  [ "$ayn_def" = "no" ] && ayn_hint="j/N"
  printf "  %s%s%s %s[%s]%s: " "$C_ASK" "$ayn_prompt" "$C_OFF" "$C_DIM" "$ayn_hint" "$C_OFF"
  _dlg_read ayn_ans "$ayn_def" || return $DIALOG_ABORT
  case "$ayn_ans" in
    [jJyY]|[yY]es|[jJ]a) ayn_ans="yes" ;;
    [nN]|[nN]o|[nN]ein) ayn_ans="no" ;;
    *) echo "  ('$ayn_ans' verstehe ich nicht — nehme '$ayn_def')" >&2; ayn_ans="$ayn_def" ;;
  esac
  printf -v "$ayn_v" '%s' "$ayn_ans"
}

# Port-Eingabe mit Plausibilitäts-Prüfung. $1=Var $2=Prompt $3=Default
# Erlaubt 1-65535, warnt bei <1024 (root-Port).
ask_port() {
  local ap_v="$1" ap_prompt="$2" ap_def="$3" ap_val
  while :; do
    ask_input ap_val "$ap_prompt" "$ap_def" || return $DIALOG_ABORT
    if [[ "$ap_val" =~ ^[0-9]+$ ]] && [ "$ap_val" -ge 1 ] && [ "$ap_val" -le 65535 ]; then
      if [ "$ap_val" -lt 1024 ]; then
        printf "  %sPort < 1024 braucht root-Rechte — im Dienst steht das schon.%s\n" "$C_WARN" "$C_OFF"
      fi
      break
    fi
    printf "  %s'%s' ist kein gültiger Port (1-65535).%s\n" "$C_WARN" "$ap_val" "$C_OFF"
  done
  printf -v "$ap_v" '%s' "$ap_val"
}

# Kopfzeile für Installer — gleicht Optik zwischen install/uninstall.
dlg_header() {
  echo ""
  echo "${C_BOLD}=== $1 ===${C_OFF}"
}

# Zusammenfassung vor der Ausführung — letzte Chance zum Abbruch.
# $1=Titel, rest = Label-Zeilen
dlg_summary() {
  local ds_title="$1"; shift
  echo ""
  echo "  ${C_BOLD}$ds_title${C_OFF}"
  local ds_line
  for ds_line in "$@"; do
    printf "    %s\n" "$ds_line"
  done
  echo ""
}

# Interaktiv möglich? (TTY + kein Flag-Set gesetzt)
# Aufrufer: if interactive_ok "$FLAGS_GEGEBEN"; then ... Dialog ... fi
interactive_ok() {
  local io_flags_given="${1:-0}"
  [ -t 0 ] || return 1        # kein TTY → still Defaults
  [ "$io_flags_given" = "1" ] && return 1   # Flags gewinnen immer
  return 0
}

# Interaktive Modi nicht möglich → kurze Notiz, Default wird genutzt.
dlg_note_noninteractive() {
  [ -t 0 ] && return 0
  echo "  ${C_DIM}(kein TTY — Standardwerte werden genutzt; Flags überschreiben immer)${C_OFF}"
}