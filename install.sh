#!/bin/bash
# install.sh — SchorschisDVR installieren (interaktiv ODER per Flags).
#
# Liefert:
#   NATIV   /opt/schorschisdvr (venv + App), /opt/schorschisdvr-data (Daten),
#           systemd-Service "schorchisdvr" auf Port 8091.
#   DOCKER  docker compose up -d --build im standalone/-Verzeichnis
#           (empfohlener Weg — identische App, anderes Gehäuse).
#   KI      YOLO11n-ONNX-Modell in die models-Dir (Download + Konvertierung
#           auf Opset 21) — ohne das bleibt die Objekterkennung im UI tot.
#   PROXY   MediaMTX-Binary in die Daten-Dir (<data>/mediamtx, Datei!) —
#           ohne das bleibt der Zentral-Proxy aus (Kameras laufen direkt).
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
PREFIX="${PREFIX:-/opt/schorschisdvr}"
DATA="${DATA:-/opt/schorschisdvr-data}"
DATA_SET=0                # 1 wenn --data explizit übergeben wurde (16.12.)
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
               DATA="$2"; DATA_SET=1; FLAGS_GEGEBEN=1; shift 2 ;;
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

# KI-Modell (YOLO11n): ohne yolo11n_opset21.onnx ist die Objekterkennung
# im UI tot (503 "KI-Modell nicht vorhanden"). Frische Instanzen waren
# deshalb halb blind (4.12., Garten-PC) — Download + Konvertierung gehören
# in die Installation, nicht in den manuellen Aftercare.
KI_MODELL="yes"
if interactive_ok "$FLAGS_GEGEBEN"; then
  ask_yesno KI_MODELL "KI-Objekterkennung einrichten (YOLO11n-Modell, ~11 MB)?" yes
fi

# MediaMTX/Zentral-Proxy (11./12.12.): ohne das Binary bleibt der Proxy
# aus und jede Kamera läuft direkt (ein Stream je Verbraucher — bei
# Ein-Session-Kameras wie der Garten-.252 eng). Beim Fresh-Install also
# mitbeschaffen; nur wer bewusst Direktbetrieb will, schaltet hier ab.
PROXY_MODELL="yes"
if interactive_ok "$FLAGS_GEGEBEN"; then
  ask_yesno PROXY_MODELL "Zentral-Proxy (MediaMTX, ~33 MB) einrichten?" yes
fi

# go2rtc (19.12., Mikes GO "Option B"): Quell-Adapter für Camera-Quellen,
# die der MediaMTX-Stack nicht lesen kann (WebRTC/WHEP, USB/V4L2,
# HTTP-JPEG, RTMP, private Protokolle). Nur ~6 MB, schlafend bis eine
# Sonder-Kamera dazukommt — die 6 produktiven Kameras brauchen go2rtc NICHT.
# Default ja (wie MediaMTX), aber optional.
GO2RTC_OPTIONAL="yes"
if interactive_ok "$FLAGS_GEGEBEN"; then
  ask_yesno GO2RTC_OPTIONAL "go2rtc-Quell-Adapter (~6 MB, für WebRTC/USB/HTTP-JPEG/RTMP-Cams) einrichten?" yes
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
if [ "$KI_MODELL" = "yes" ]; then
  ZUSAMMENFASSUNG+=("KI-Modell:    YOLO11n in models/ (Download + Opset-21-Konvertierung)")
else
  ZUSAMMENFASSUNG+=("KI-Modell:    übersprungen (Objekterkennung bleibt aus)")
fi
if [ "$PROXY_MODELL" = "yes" ]; then
  ZUSAMMENFASSUNG+=("MediaMTX:     Zentral-Proxy (Binary nach DVR_DATA_DIR/mediamtx)")
else
  ZUSAMMENFASSUNG+=("MediaMTX:     übersprungen (Kameras laufen direkt)")
fi
if [ "$GO2RTC_OPTIONAL" = "yes" ]; then
  ZUSAMMENFASSUNG+=("go2rtc:       Quell-Adapter (Binary nach DVR_DATA_DIR/go2rtc)")
else
  ZUSAMMENFASSUNG+=("go2rtc:       übersprungen (Adapter bleibt aus)")
fi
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

# ------------------------------------------------------- System-Pakete
# 19.12. (Mikes VM-Test): Das nativ-Setup braucht ffmpeg/ffprobe UND
# python3-venv. Bisher brach das Script nur mit "apt install ..." ab,
# wenn eins fehlte — Mike musste es per Hand nachinstallieren. Jetzt:
# Fehlende Pakete werden selbst installiert (sofern ein bekannter
# Paketmanager da ist). Nur was fehlt, wird installiert; Vorhandenes
# wird nicht angefasst. Installiert wird via apt (Debian/Ubuntu —
# Hauptpfad) oder dnf/pacman/zypper (Defensiv für andere Distros).
#
# Pakete:
#   ffmpeg     → liefert ffmpeg + ffprobe (Pipeline-Kern)
#   python3-venv → liefert das venv-Modul (App-venv + KI-Opset-Konvertierung)
#
# Usage: ensure_packages   (ruft bei Bedarf apt-get/dnf/pacman/zypper auf)
ensure_packages() {
  # Was fehlt? (command -v für die Binaries; venv-Modul separat prüfen)
  local need_ffmpeg=0 need_venv=0
  command -v ffmpeg  >/dev/null 2>&1 || need_ffmpeg=1
  command -v ffprobe >/dev/null 2>&1 || need_ffmpeg=1
  # python3-venv: das Modul kann fehlen, auch wenn python3 da ist.
  python3 -c 'import venv' >/dev/null 2>&1 || need_venv=1

  if [ "$need_ffmpeg" = "0" ] && [ "$need_venv" = "0" ]; then
    echo "  System-Pakete: ffmpeg + python3-venv vorhanden ✓"
    return 0
  fi

  [ "$need_ffmpeg" = "1" ] && echo "  System-Pakete: ffmpeg/ffprobe FEHLT — wird installiert …"
  [ "$need_venv"   = "1" ] && echo "  System-Pakete: python3-venv FEHLT — wird installiert …"

  if [ $DRY_RUN -eq 1 ]; then
    echo "  [dry-run] würde ffmpeg/python3-venv installieren (apt/dnf/pacman/zypper)"
    return 0
  fi

  # Paketmanager bestimmen + Pakete installieren.
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    # 19.12. (Mikes VM-Test, Ubuntu 22.04): Das pauschale `python3-venv`
    # ist auf neueren Ubuntu-Releases nur ein Meta-Paket; die
    # versionsspezifische venv-Unterstützung liegt in `python3.X-venv`
    # (z. B. python3.10-venv). Ohne das richtige Paket fehlt das venv-
    # Modul trotz installiertem python3-venv. Deshalb: zuerst die
    # versionsspezifische Variante ermitteln und mitinstallieren, dann
    # das generische als Fallback.
    local pyver pyvenv_pkg
    pyver=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)
    pyvenv_pkg="python${pyver}-venv"
    apt-get update -qq || echo "  ${C_WARN}apt-get update fehlgeschlagen — versuche Installation trotzdem.${C_OFF}"
    # versionsspezifisch vs. generisch — beide versuchen, einer trifft's:
    apt-get install -y -qq ffmpeg "$pyvenv_pkg" 2>/dev/null \
      || apt-get install -y -qq ffmpeg python3-venv \
      || fail "ffmpeg/venv-Modul Installation fehlgeschlagen (apt). Manuell: apt install ffmpeg python${pyver}-venv (oder python3-venv)"
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q ffmpeg python3-venv \
      || fail "ffmpeg/python3-venv Installation fehlgeschlagen (dnf). Manuell: dnf install ffmpeg python3-venv"
  elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm --needed ffmpeg python \
      || fail "ffmpeg/python Installation fehlgeschlagen (pacman). Manuell: pacman -S ffmpeg python"
  elif command -v zypper >/dev/null 2>&1; then
    zypper --non-interactive install ffmpeg python3-venv \
      || fail "ffmpeg/python3-venv Installation fehlgeschlagen (zypper). Manuell: zypper install ffmpeg python3-venv"
  else
    fail "Kein bekannter Paketmanager (apt/dnf/pacman/zypper) — ffmpeg + python3-venv manuell installieren."
  fi

  # Verifikation: jetzt wirklich da?
  command -v ffmpeg  >/dev/null 2>&1 || fail "ffmpeg immer noch nicht nach Installation gefunden."
  command -v ffprobe >/dev/null 2>&1 || fail "ffprobe immer noch nicht nach Installation gefunden."
  python3 -c 'import venv' >/dev/null 2>&1 || fail "python3-venv-Modul immer noch nicht verfügbar."
  echo "  System-Pakete: installiert + verifiziert ✓"
}

# ---------------------------------------------------------------- KI-Modell
# YOLO11n als ONNX in die models-Dir der Installation bringen. Die App lädt
# IMMER models/yolo11n_opset21.onnx (YoloManager.model_path) — fehlt die
# Datei, sind alle /api/ki/*-Endpunkte 503 und das UI-Panel zeigt "Modell
# nicht verfügbar". Die Datei bleibt über Rebuilds/Recreates erhalten,
# weil models/ in beiden Modi ein Bind-Mount ist.
#
# Zwei Stolpersteine (beide 6.11. bezahlt):
#   1. Ultralytics exportiert YOLO11 in ONNX-Opset 22; onnxruntime 1.19
#      versteht nur bis Opset 21 → die rohe Datei ist ohne Konvertierung
#      (onnx.version_converter) unbrauchbar. Zum Konvertieren reicht das
#      reine `onnx`-Paket (~15 MB, kein Runtime-Download) — der Beweis,
#      dass die Datei in der APP-Runtime lädt, kommt später über
#      KI_RUNTIME_CHECK (Docker: /api/ki/status im Container, nativ:
#      InferenceSession in der frisch gebauten venv).
#   2. Die Download-URL liegt bei den ultralytics/ASSETS-Releases, nicht
#      bei ultralytics/ultralytics (die Repository-Releases sind 404 —
#      v8.3.0 ist die gepinnte Version, die das hier installierte
#      Runtime-Set bereits auf dem Homelab läuft, SHA daraus gemessen).
MODEL_SHA256="634279b40c07c6391472c51ad45b81ebc48706a9a1fe72dd3396322acd0c053b"
MODEL_URL="https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
MODEL_RAW="yolo11n.onnx"
MODEL_TARGET="yolo11n_opset21.onnx"

# usage: setup_ki_model <models_dir>
# Liefert die opset21-Datei nach <models_dir> (oder erklärt, warum nicht).
# Failt nicht hart: ein fehlendes Modell ist ein bekannter Zustand (UI zeigt
# "nicht verfügbar"), die restliche Installation darf trotzdem durchlaufen.
setup_ki_model() {
  local models_dir="$1"
  local target="$models_dir/$MODEL_TARGET"
  local raw="$models_dir/$MODEL_RAW"

  if [ "$KI_MODELL" != "yes" ]; then
    echo "  KI-Modell: übersprungen (Dialog-Auswahl)"
    return 0
  fi
  if [ -f "$target" ]; then
    echo "  KI-Modell: $MODEL_TARGET vorhanden — übersprungen ✓"
    return 0
  fi
  if [ $DRY_RUN -eq 1 ]; then
    echo "  [dry-run] KI-Modell: $MODEL_URL laden, SHA prüfen, Opset 22→21 konvertieren → $models_dir"
    return 0
  fi

  mkdir -p "$models_dir" || fail "models-Dir $models_dir nicht anlegbar"

  # 1) Roh-ONNX: lokal schon da (erneuter Lauf) oder frischer Download.
  if [ ! -f "$raw" ]; then
    echo "  KI-Modell: lade ~11 MB von $MODEL_URL …"
    if ! curl -fL --retry 2 --connect-timeout 15 -o "$raw" "$MODEL_URL"; then
      rm -f "$raw"
      echo "  ${C_WARN}KI-Modell: Download fehlgeschlagen — KI bleibt aus, der Rest läuft.${C_OFF}"
      echo "  ${C_WARN}Nachholen: Datei als $models_dir/$MODEL_RAW legen, $0 erneut ausführen.${C_OFF}"
      return 0
    fi
  fi

  # Integrität VOR der Konvertierung — ein halbes Modell wäre ein stummer
  # KI-Fehler, der erst Wochen später auffallen würde.
  local actual
  actual=$(sha256sum "$raw" | awk '{print $1}')
  if [ "$actual" != "$MODEL_SHA256" ]; then
    rm -f "$raw"
    echo "  ${C_WARN}KI-Modell: SHA-256 passt nicht (erwartet ${MODEL_SHA256:0:12}…, gefunden ${actual:0:12}…) — verworfen, KI bleibt aus.${C_OFF}"
    return 0
  fi
  echo "  KI-Modell: Download + SHA-256 ok ✓"

  # 2) Opset 22 → 21 in einer throwaway-venv mit NUR `onnx` (keine
  #    onnxruntime nötig — die Datei wird nicht hier, sondern später
  #    von der App-Runtime geöffnet). Pin ist BOUNDS statt exakt:
  #    `onnx==1.16.2` würde auf neueren Pythonen (z. B. 3.13/3.14)
  #    aus dem Quellcode kompiliert, weil es für diese kein Wheel gibt
  #    (4.12., ~30 Min Compilation-Endlosschleife beim E2E-Test). Mit
  #    `>=1.16,<2` wählt pip automatisch ein vorbauendes Wheel
  #    (cp312-abi3 deckt alle Python ≥3.12) und die
  #    version_converter-API ist seit 1.14 stabil. Zielsysteme, die
  #    älter sind (z. B. Python 3.10/3.11, Ubuntu 22.04), erhalten
  #    ebenfalls ein Wheel — kein Build-Pfad.
  echo "  KI-Modell: konvertiere Opset 22 → 21 (einmalig) …"
  local venv="$models_dir/.kiconv-venv"
  # 19.12. (Mikes VM-Test): Ein ABGEBROCHENER früherer Lauf (z. B. wegen
  # dpkg-Lock) kann einen HALBEN venv-Rest hinterlassen, dessen python3
  # nicht mehr funktioniert. `python3 -m venv` auf einen bestehenden
  # (kaputten) Ordner schlägt dann fehl — und der eigentliche Fehler
  # wurde mit 2>/dev/null verschluckt. Deshalb: erst RESTEN bereinigen,
  # dann creations-Fehler sichtbar machen (nicht mehr verschlucken).
  if [ -d "$venv" ]; then
    echo "  KI-Modell: found existing .kiconv-venv — cleaning up (possibly stale from aborted run) …"
    rm -rf "$venv"
  fi
  if ! python3 -m venv "$venv"; then
    rm -rf "$venv" 2>/dev/null
    echo "  ${C_WARN}KI-Modell: python3-venv-Modul nicht nutzbar — KI bleibt aus.${C_OFF}"
    echo "  ${C_WARN}  (eigentlich von ensure_packages gesichert; falls doch leer: apt install python3-venv)${C_OFF}"
    return 0
  fi
  if ! "$venv/bin/pip" install --quiet --no-cache-dir --only-binary :all: 'onnx>=1.16,<2'; then
    rm -rf "$venv"
    echo "  ${C_WARN}KI-Modell: onnx nicht installierbar — KI bleibt aus.${C_OFF}"
    return 0
  fi
  if ! "$venv/bin/python" - "$raw" "$target" <<'PY'
import sys
import onnx
from onnx import version_converter
m = onnx.load(sys.argv[1])
m21 = version_converter.convert_version(m, 21)
onnx.save(m21, sys.argv[2])
print("  KI-Modell: Konvertierung ok →", sys.argv[2])
PY
  then
    rm -rf "$venv"
    echo "  ${C_WARN}KI-Modell: Konvertierung fehlgeschlagen — KI bleibt aus (Details oben).${C_OFF}"
    return 0
  fi
  rm -rf "$venv" "$raw"
  echo "  KI-Modell: $MODEL_TARGET bereit ✓ (Runtime-Check folgt im Modus-Zweig)"
}

# ------------------------------------------------------------- MediaMTX-Binary
# Der Zentral-Proxy (ab Stufe 2, 11.12.) braucht MediaMTX als RTSP-Server.
# Das Binary ist ~33 MB, vendor-built und wird unabhängig vom Image
# aktualisiert — es liegt deshalb NICHT im Image, sondern wird von hier
# nach "$DVR_DATA_DIR/mediamtx" gelegt (Bind-Mount /data/mediamtx, ro).
#
# Ein Fallstrick im Standalone-Setup: das Feld hieß früher nur "testsrc-Datei",
# jetzt Binary. Ein leeres VERZEICHNIS an dieser Stelle bricht den
# Container-Start nicht, aber der Proxy bleibt stumm ("BINARY FEHLT") und
# jeder Consumer fällt auf Direkt-URL zurück. Also: bei Fresh-Install
# gleich mitbeschaffen — sonst hat der frische Stand keinen Proxy.
MEDIAMTX_VERSION="v1.12.3"
MEDIAMTX_ASSET="mediamtx_v1.12.3_linux_amd64.tar.gz"
MEDIAMTX_URL="https://github.com/bluenviron/mediamtx/releases/download/$MEDIAMTX_VERSION/$MEDIAMTX_ASSET"
# SHA-256 des amd64-Binaries aus dem offiziellen Release (12.12. gegen das
# Release-Asset gemessen, identisch mit dem laufenden Homelab-Binary).
MEDIAMTX_SHA256="1be3ec04ecb773ce2ae52c4dfa272746ac304a2156567954aec906b0650c5ed6"

# usage: setup_mediamtx <data_dir>
# Legt das Binary als DATEI "$data_dir/mediamtx" ab (nicht als Verzeichnis!).
setup_mediamtx() {
  local data_dir="$1"
  local target="$data_dir/mediamtx"

  if [ "$PROXY_MODELL" != "yes" ]; then
    echo "  MediaMTX: übersprungen (Dialog-Auswahl) — Proxy bleibt aus, Kameras laufen direkt."
    return 0
  fi
  if [ -f "$target" ] && [ -x "$target" ]; then
    local ist
    ist=$(sha256sum "$target" 2>/dev/null | awk '{print $1}')
    if [ "$ist" = "$MEDIAMTX_SHA256" ]; then
      echo "  MediaMTX: $MEDIAMTX_VERSION vorhanden — übersprungen ✓"
    else
      echo "  MediaMTX: vorhandenes Binary weicht ab (${ist:0:12}…) — wird ersetzt."
    fi
    [ "$ist" = "$MEDIAMTX_SHA256" ] && return 0
  fi
  if [ $DRY_RUN -eq 1 ]; then
    echo "  [dry-run] MediaMTX: $MEDIAMTX_ASSET laden, SHA prüfen, entpacken → $target"
    return 0
  fi
  # Ein VERZEICHNIS an dieser Stelle ist der Alt-Zustand (früheres Setup) —
  # sonst könnte `curl -o` nicht schreiben und der Mount bliebe leer.
  if [ -d "$target" ]; then
    rmdir "$target" 2>/dev/null || { echo "  ${C_WARN}MediaMTX: $target ist ein Verzeichnis und nicht leer — bitte manuell prüfen.${C_OFF}"; return 0; }
  fi
  mkdir -p "$data_dir"
  local tmp
  tmp=$(mktemp -d) || { echo "  ${C_WARN}MediaMTX: tmp-Dir nicht anlegbar.${C_OFF}"; return 0; }
  echo "  MediaMTX: lade ~17 MB (Release $MEDIAMTX_VERSION) …"
  if ! curl -fL --retry 2 --connect-timeout 15 -o "$tmp/$MEDIAMTX_ASSET" "$MEDIAMTX_URL"; then
    rm -rf "$tmp"
    echo "  ${C_WARN}MediaMTX: Download fehlgeschlagen — Proxy bleibt aus, Kameras laufen direkt.${C_OFF}"
    echo "  ${C_WARN}Nachholen: Binary als $target ablegen, Skript erneut ausführen.${C_OFF}"
    return 0
  fi
  tar xzf "$tmp/$MEDIAMTX_ASSET" -C "$tmp" mediamtx 2>/dev/null \
    || tar xzf "$tmp/$MEDIAMTX_ASSET" -C "$tmp" 2>/dev/null
  if [ ! -f "$tmp/mediamtx" ]; then
    rm -rf "$tmp"
    echo "  ${C_WARN}MediaMTX: Archiv enthält kein mediamtx-Binary.${C_OFF}"
    return 0
  fi
  local ist
  ist=$(sha256sum "$tmp/mediamtx" | awk '{print $1}')
  if [ "$ist" != "$MEDIAMTX_SHA256" ]; then
    rm -rf "$tmp"
    echo "  ${C_WARN}MediaMTX: SHA-256 passt nicht (erwartet ${MEDIAMTX_SHA256:0:12}…, gefunden ${ist:0:12}…) — verworfen.${C_OFF}"
    return 0
  fi
  install -m 0755 "$tmp/mediamtx" "$target" || {
    rm -rf "$tmp"
    echo "  ${C_WARN}MediaMTX: Binary nicht nach $target installierbar (Rechte?).${C_OFF}"
    return 0
  }
  rm -rf "$tmp"
  echo "  MediaMTX: $MEDIAMTX_VERSION bereit ✓ ($target)"
}

# ------------------------------------------------------------ go2rtc
# go2rtc (19.12., Mikes GO "Option B"): Quell-Adapter für Camera-Quellen,
# die der MediaMTX-Stack nicht lesen kann (WebRTC/WHEP, USB/V4L2,
# HTTP-JPEG, RTMP, Datei, private Protokolle). Läuft als schlafender
# Adapter im selben Container (testsrc.sh startet ihn), eigene Ports
# (1984 API / 8556 RTSP). NUR ein Zusatzbaustein — die 6 produktiven
# Kameras liefern RTSP/ONVIF, die brauchen go2rtc NICHT. Ohne Binary
# bleibt der Adapter einfach aus, der DVR-Kern läuft unverändert.
GO2RTC_VERSION="v1.11.0"
GO2RTC_ASSET="go2rtc_linux_amd64"
GO2RTC_URL="https://github.com/AlexxIT/go2rtc/releases/download/$GO2RTC_VERSION/$GO2RTC_ASSET"
# SHA-256 des amd64-Binaries aus dem offiziellen Release (19.12. gegen das
# Release-Asset gemessen).
GO2RTC_SHA256="1929e3f41bbb9dae76e0180a25271f019c66e291aef316e225fd044fbb51686c"

# usage: setup_go2rtc <data_dir>
# Legt das Binary als DATEI "$data_dir/go2rtc" ab (nicht als Verzeichnis!),
# analog zu setup_mediamtx. Fail-soft: ein Problem hier lässt die
# Installation NICHT scheitern — der Adapter ist optional.
setup_go2rtc() {
  local data_dir="$1"
  local target="$data_dir/go2rtc"

  if [ "$GO2RTC_OPTIONAL" != "yes" ]; then
    echo "  go2rtc: übersprungen (Dialog-Auswahl) — Adapter bleibt aus."
    return 0
  fi
  if [ -f "$target" ] && [ -x "$target" ]; then
    local ist
    ist=$(sha256sum "$target" 2>/dev/null | awk '{print $1}')
    if [ "$ist" = "$GO2RTC_SHA256" ]; then
      echo "  go2rtc: $GO2RTC_VERSION vorhanden — übersprungen ✓"
      return 0
    else
      echo "  go2rtc: vorhandenes Binary weicht ab (${ist:0:12}…) — wird ersetzt."
    fi
    [ "$ist" = "$GO2RTC_SHA256" ] && return 0
  fi
  if [ $DRY_RUN -eq 1 ]; then
    echo "  [dry-run] go2rtc: $GO2RTC_ASSET laden, SHA prüfen → $target"
    return 0
  fi
  if [ -d "$target" ]; then
    rmdir "$target" 2>/dev/null || { echo "  ${C_WARN}go2rtc: $target ist ein Verzeichnis und nicht leer — bitte manuell prüfen.${C_OFF}"; return 0; }
  fi
  mkdir -p "$data_dir"
  local tmp
  tmp=$(mktemp -d) || { echo "  ${C_WARN}go2rtc: tmp-Dir nicht anlegbar.${C_OFF}"; return 0; }
  echo "  go2rtc: lade ~6 MB (Release $GO2RTC_VERSION) …"
  if ! curl -fL --retry 2 --connect-timeout 15 -o "$tmp/$GO2RTC_ASSET" "$GO2RTC_URL"; then
    rm -rf "$tmp"
    echo "  ${C_WARN}go2rtc: Download fehlgeschlagen — Adapter bleibt aus, DVR läuft unverändert.${C_OFF}"
    echo "  ${C_WARN}Nachholen: Binary als $target ablegen, Skript erneut ausführen.${C_OFF}"
    return 0
  fi
  local ist
  ist=$(sha256sum "$tmp/$GO2RTC_ASSET" | awk '{print $1}')
  if [ "$ist" != "$GO2RTC_SHA256" ]; then
    rm -rf "$tmp"
    echo "  ${C_WARN}go2rtc: SHA-256 passt nicht (erwartet ${GO2RTC_SHA256:0:12}…, gefunden ${ist:0:12}…) — verworfen.${C_OFF}"
    return 0
  fi
  install -m 0755 "$tmp/$GO2RTC_ASSET" "$target" || {
    rm -rf "$tmp"
    echo "  ${C_WARN}go2rtc: Binary nicht nach $target installierbar (Rechte?).${C_OFF}"
    return 0
  }
  rm -rf "$tmp"
  echo "  go2rtc: $GO2RTC_VERSION bereit ✓ ($target)"
}

# ------------------------------------------------------------ Docker-Zweig
if [ "$MODE" = "docker" ]; then
  command -v docker >/dev/null 2>&1 || fail "docker fehlt (apt install docker.io docker-compose-plugin)"
  docker compose version >/dev/null 2>&1 || fail "'docker compose' (v2-Plugin) fehlt"
  # Docker-Socket ist root — ohne docker-Gruppe muss sudo her. Vorher
  # stand nur der Gruppen-Hinweis; Mike lief als tecci ohne Gruppe rein.
  docker info >/dev/null 2>&1 || fail "Docker-Daemon nicht erreichbar (User in der docker-Gruppe? sonst: sudo ./install.sh)"

  echo ""
  # .env-Bootstrap (4.12., Garten-PC): ohne .env ist DVR_DATA_DIR im
  # Compose leer → Mounts zeigen nach /recordings statt ins Daten-Dir und
  # die DATEI-Mounts (config.json, mediamtx.yml) fehlen, womit der
  # Container erst gar nicht startet. Vorhandene .env bleibt UNANGEFASST
  # (maschinen-spezifisch, enthält z. B. Kamera-Setups).
  if [ ! -f "$DOCKER_DIR/.env" ]; then
    run "cp '$DOCKER_DIR/.env.example' '$DOCKER_DIR/.env'"
    echo "  .env: aus .env.example erstellt ✓"
  fi
  ENV_DATA_DIR="$(grep -E '^DVR_DATA_DIR=' "$DOCKER_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2)"
  # 16.12. (Mikes VM-Test): explizites --data greift auch im Docker-Modus —
  # sonst muss man für einen anderen Daten-Pfad erst von Hand in die .env.
  if [ "$DATA_SET" = "1" ]; then
    ENV_DATA_DIR="$DATA"
    if grep -q '^DVR_DATA_DIR=' "$DOCKER_DIR/.env" 2>/dev/null; then
      run "sed -i 's|^DVR_DATA_DIR=.*|DVR_DATA_DIR=$ENV_DATA_DIR|' '$DOCKER_DIR/.env'"
    else
      run "echo DVR_DATA_DIR=$ENV_DATA_DIR >> '$DOCKER_DIR/.env'"
    fi
    echo "  Daten-Dir (per --data): $ENV_DATA_DIR (in .env persistiert)"
  fi
  ENV_DATA_DIR="${ENV_DATA_DIR:-/opt/schorschisdvr-data}"
  # Daten-Layout für die Mounts: Verzeichnisse + die beiden Datei-Mounts,
  # die Docker als Host-Datei braucht (fehlende Datei-Mount-Quellen
  # killen den Container-Start). Bestehendes wird nie überschrieben.
  # ACHTUNG: '$ENV_DATA_DIR/mediamtx' ist eine DATEI (Binary), kein
  # Verzeichnis — ein `mkdir -p` darauf würde den Mount-Block zerstören
  # und der Proxy bliebe stumm. Das Binary legt setup_mediamtx() an.
  # 16.12. (VM-Test, Mikes Befund): diese Schritte müssen FEHLERSAUBER
  # sein — sonst scheitert erst das spätere `compose up` mit der
  # kryptischen Daemon-Message "error while creating mount source path
  # /opt/schorschisdvr-data/creds: read-only file system" statt hier
  # mit einer verständlichen Ansage.
  run "mkdir -p '$ENV_DATA_DIR/recordings' '$ENV_DATA_DIR/creds' '$ENV_DATA_DIR/models' '$ENV_DATA_DIR/testsrc'" \
    || fail "Daten-Verzeichnis $ENV_DATA_DIR ist nicht anlegbar (keine Rechte oder Read-Only-FS).\n  -> mit sudo neu starten, oder in $DOCKER_DIR/.env DVR_DATA_DIR auf\n     ein beschreibbares Verzeichnis zeigen (z.B. /home/<user>/schorschisdvr-data)"
  run "[ -f '$ENV_DATA_DIR/config.json' ] || : > '$ENV_DATA_DIR/config.json'" \
    || fail "config.json lässt sich in $ENV_DATA_DIR nicht anlegen (Rechte?)"
  run "[ -f '$ENV_DATA_DIR/mediamtx.yml' ] || cp '$SCRIPT_DIR/app/mediamtx.yml' '$ENV_DATA_DIR/mediamtx.yml'" \
    || fail "mediamtx.yml lässt sich in $ENV_DATA_DIR nicht anlegen (Rechte?)"

  # KI-Modell VOR dem compose up — models/ ist ein Bind-Mount, der App-
  # Check (model_available) liest die Datei pro Request. Ein Start mit
  # Modell ist der saubere Zustand; ohne Modell bleibt die KI aus, der
  # Rest läuft trotzdem (fail-weiches Design, siehe oben).
  setup_ki_model "$ENV_DATA_DIR/models"
  # MediaMTX-Binary für den Zentral-Proxy (vor dem compose up — der
  # Entry-Point startet testsrc.sh sofort, und das braucht /data/mediamtx).
  setup_mediamtx "$ENV_DATA_DIR"
  # go2rtc (19.12., Option B): Adapter-Binary — vor dem compose up (der
  # Entry-Point startet den Adapter sofort mit). Fail-soft: bleibt der
  # Adapter aus, läuft der DVR unverändert.
  setup_go2rtc "$ENV_DATA_DIR"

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
      echo "  [dry-run] docker compose build"
      echo "  [dry-run] Mount-Probe $ENV_DATA_DIR (Kann der Daemon sie rw mounten?)"
      echo "  [dry-run] docker compose up -d"
      echo "  [dry-run] Health-Check auf :$PORT/api/health"
    else
      # Build zuerst: die Mount-Probe benutzt das fertige Image (kein
      # extra Pull) — und trennt einen Build-Fehler sauber vom Mount-Fehler.
      docker compose build || fail "Image-Build fehlgeschlagen"
      # 16.12. (Mikes VM-Test): Der Docker-Daemon kann das Daten-Verzeichnis
      # sehen, wo er es für read-only hält — obwohl es existiert (wir haben
      # es gerade angelegt) und /opt vom Shell-User aus normal schreibbar ist.
      # Ursache: der Daemon hat /opt in einem anderen Mount-Namespace
      # (VM, wo der Mount nach Daemon-Start kam). Ohne die Probe wirft
      # der Daemon nur 'creating mount source path: read-only file system'
      # ohne Ursache. Die Probe macht es konkret + gibt den Fix.
      # Mount-Probe: bindet das Daten-Verzeichnis in das fertige Image ein
      # und prüft von DRINNEN, ob es les- und schreibbar ist. Das Image hat
      # ENTRYPOINT docker-entrypoint.sh (startet die App) — deshalb
      # --entrypoint python. Scheitert die Probe, ist es der Daemon-Namespace-Fall
      # (VM: /opt im Daemon-Mount-Namespace nicht sichtbar) — statt der
      # kryptischen Daemon-Message gibt's jetzt die konkrete Diagnose.
      if ! docker run --rm --entrypoint python -v "$ENV_DATA_DIR:/mnt" schorschisdvr:local \
            -c "import os; exit(0 if os.path.isdir('/mnt') and os.access('/mnt', os.W_OK) else 1)" 2>/dev/null; then
        fail "Der Docker-Daemon kann $ENV_DATA_DIR nicht read-write mounten — der Pfad existiert, ist dem Daemon aber nicht (rw) sichtbar.\n  Ursache: VM — /opt ist im Mount-Namespace des Docker-Daemons nicht gemountet oder read-only.\n  Fix 1 (meist der: Daemon neu starten, dann Install neu ausführen):\n     systemctl restart docker\n  Fix 2 (Daten-Dir an einen Pfad, den Host UND Daemon sehen):\n     --data /home/\$USER/schorschisdvr-data"
      fi
      docker compose up -d || fail "docker compose up fehlgeschlagen"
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
    # KI-Proof über die eigene API: ist das Modell von der APP aus
    # sichtbar (Mounts + Dateiname + onnxruntime), nicht nur auf dem
    # Host? Der letzte Check, der den Garten-PC-Fall (leeres models/)
    # hätte fangen müssen.
    if curl -s -m 5 "http://127.0.0.1:$PORT/api/ki/status" 2>/dev/null | grep -q '"model_available":true'; then
      echo "  KI-Modell: von der App sichtbar ✓"
    elif [ "$KI_MODELL" = "yes" ]; then
      echo "  ${C_WARN}KI-Modell: App meldet 'model_available: false' — KI bleibt aus (siehe oben).${C_OFF}"
    fi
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

# 19.12. (Mikes VM-Test): Fehlende System-Pakete (ffmpeg/ffprobe,
# python3-venv) werden jetzt SELBST installiert statt nur mit
# "apt install …" abzubrechen. ensure_packages() installiert nur, was
# fehlt, und verifiziert danach, dass alles da ist.
ensure_packages

PYVER=$(python3 -c 'import sys; print("%d.%d" % (sys.version_info[0], sys.version_info[1]))')
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' \
  || fail "Python $PYVER zu alt — minimum 3.10 (empfohlen: 3.12)"
echo "  python3: $PYVER ✓   ffmpeg/ffprobe ✓   python3-venv ✓"

# Port frei?
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  exec 3>&- 2>/dev/null
  fail "Port $PORT ist belegt — anderen Port wählen (--port)"
fi

# ---------------------------------------------------------------- 2. Layout
[ -e "$PREFIX" ] && [ -d "$PREFIX" ] && [ -f "$PREFIX/installed" ] \
  && fail "$PREFIX sieht nach einer Installation aus — zuerst ./uninstall.sh"
run "mkdir -p '$PREFIX/app' '$DATA/recordings' '$DATA/creds'"
run "chmod 0750 '$DATA'"   # Aufnahmen + Creds: nicht world-readable

# ---------------------------------------------------------------- 3. App + venv
# Code kopieren (Rein: nur app/ — dieselbe Trennung wie der Dockerfile).
run "cp -r '$SCRIPT_DIR/app/camera' '$SCRIPT_DIR/app/web' '$PREFIX/app/'"
# venv + dependencies (gepinnt, identisch zum Dockerfile).
# 19.12. (Mikes VM-Test, 203/EXEC): venv/pip FEHLER wurden vorher
# übergangen (run() ist eval ohne Fehler-Abfang, kein set -e) — der
# Service wurde dann mit NICHT-vorhandenem venv/bin/python angelegt →
# systemd startete mit 203/EXEC. Jetzt: venv-Erstellung + pip werden
# VERIFIZIERT, und der Service-Block unten prüft das venv vorab.
if [ $DRY_RUN -eq 0 ]; then
  if ! python3 -m venv "$PREFIX/venv"; then
    fail "venv-Erstellung fehlgeschlagen ($PREFIX/venv).\n  → python3-venv fehlt vielleicht: sudo apt install python3.X-venv (X = deine Python-Version, z. B. 3.10)\n  → oder: python3 -m venv --help zeigt, ob das venv-Modul da ist."
  fi
  if ! "$PREFIX/venv/bin/pip" install --no-cache-dir --upgrade pip; then
    fail "pip-Upgrade in der venv fehlgeschlagen."
  fi
  if ! "$PREFIX/venv/bin/pip" install --no-cache-dir -r "$SCRIPT_DIR/standalone/requirements.txt"; then
    fail "requirements-Installation in der venv fehlgeschlagen."
  fi
  # Hier ist das venv wirklich COMPLETE — erst jetzt als installiert markieren.
  touch "$PREFIX/installed"
else
  run "python3 -m venv '$PREFIX/venv'"
  run "'$PREFIX/venv/bin/pip' install --no-cache-dir --upgrade pip"
  run "'$PREFIX/venv/bin/pip' install --no-cache-dir -r '$SCRIPT_DIR/standalone/requirements.txt'"
  [ $DRY_RUN -eq 0 ] && touch "$PREFIX/installed"
fi

# KI-Modell: nativ liest die App BASE_DIR.parent/models, und BASE_DIR ist
# $PREFIX/app/web (dort liegt app.py) → models-Dir ist $PREFIX/app/models.
# NACH dem venv: der Runtime-Check unten öffnet das Modell mit genau der
# onnxruntime-Version, die der Service nutzt.
if [ "$KI_MODELL" = "yes" ] && [ $DRY_RUN -eq 0 ] && [ ! -f "$PREFIX/app/models/$MODEL_TARGET" ]; then
  run "mkdir -p '$PREFIX/app/models'"
fi
setup_ki_model "$PREFIX/app/models"
# MediaMTX-Binary (Zentral-Proxy). Der native Modus startet MediaMTX NICHT
# selbst — dieses Setup (Entry-Point + testsrc.sh) gehört zum Container.
# Das Binary liegt trotzdem hier, damit ein späterer Wechsel auf Docker
# sofort einen Proxy hat; ohne laufendes MediaMTX auf :8554 fallen die
# Consumer weich auf die Direkt-URL zurück.
if [ $DRY_RUN -eq 0 ]; then
  run "mkdir -p '$DATA'"
fi
setup_mediamtx "$DATA"
# go2rtc (19.12., Option B): Adapter-Binary (nativ: testsrc.sh wird nicht
# gestartet, der Adapter läuft als eigener Prozess im Docker-Container —
# für nativ nur vorbereitet, falls später ein go2rtc-Prozess nötig wird).
setup_go2rtc "$DATA"
# Runtime-Proof: öffnet die Datei mit onnxruntime (Bounds statt exakt —
# exakt 1.19 hätte auf Python ≥3.13 kein Wheel, s. Konvertierung oben).
# opset-21-Dateien sind nach definiert abwärtskompatibel: was ein neueres
# onnxruntime öffnet, öffnet auch 1.19 (Opset-Bedienhaken ≤21).
if [ $DRY_RUN -eq 0 ] && [ -f "$PREFIX/app/models/$MODEL_TARGET" ]; then
  if "$PREFIX/venv/bin/python" -c "
import onnxruntime as ort
ort.InferenceSession('$PREFIX/app/models/$MODEL_TARGET', providers=['CPUExecutionProvider'])
" 2>/dev/null; then
    echo "  KI-Modell: Runtime-Check mit der App-venv ok ✓"
  else
    echo "  ${C_WARN}KI-Modell: App-venv kann die Datei NICHT laden — Datei entfernt, KI bleibt aus.${C_OFF}"
    rm -f "$PREFIX/app/models/$MODEL_TARGET"
  fi
fi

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
  # 19.12. (Mikes VM-Test, 203/EXEC): Der Service darf NUR angelegt werden,
  # wenn das venv + der Python-Binary wirklich existieren. Vorher wurde der
  # Service blind angelegt — fehlte das venv (übersehener Fehler), startete
  # systemd mit 203/EXEC in eine Endlosschleife (auto-restart).
  if [ ! -x "$PREFIX/venv/bin/python" ]; then
    fail "venv/bin/python fehlt ($PREFIX/venv) — Service würde mit 203/EXEC starten.\n  → venv-Erstellung ist oben fehlgeschlagen (siehe Fehlermeldung).\n  → Nachholen: sudo python3 -m venv $PREFIX/venv && sudo $PREFIX/venv/bin/pip install -r $SCRIPT_DIR/standalone/requirements.txt\n  → Dann install.sh erneut ausführen."
  fi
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