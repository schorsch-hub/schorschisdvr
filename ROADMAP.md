# ROADMAP — SchorschisDVR

Stand: 9. November 2026, ~03:00

---

## 📌 Offen: Auto-Discovery beim Kamera-Hinzufügen

**Wunsch (Mike, 9.11.):** Beim Hinzufügen einer Kamera soll das System
selbstständig im Netz suchen, statt IP/URL/Pfad von Hand einzutippen.

### Stand — es existiert schon zu ~70 %, läuft aber nicht

Vorhanden (seit Baustein 1, `camera/onvif_scan.py` + API):

| Teil | Status |
|---|---|
| `onvif_scan.py` mit WS-Discovery (SOAP-Multicast) + Port-Scan | ✅ Code steht |
| `Nvt` dataclass inkl. `identify()` (GetDeviceInformation) | ✅ |
| `POST /api/onvif/scan` (Subnetz + Multicast-Flag) | ✅ Endpoint steht |
| `GET /api/onvif/devices` (gecachte Fundliste) | ✅ |
| `POST /api/onvif/adopt` (Kamera übernehmen, ID `onvif_<ip>`) | ✅ |
| UI: irgendein Einstieg dafür | ❌ **keiner** — Add-Formular ist komplett manuell |

**Der Befund, der die eigentliche Arbeit benennt** (live geprüft, 9.11. 02:57):

```
POST /api/onvif/scan  {}   →
  {"detail": "subnet fehlt und lokale Adresse nicht ermittelbar"}
```

Der Scan verlangt ein explizites Subnetz und kann die eigene Adresse im
Container nicht selbst ermitteln. Ohne Subnetz-Angabe geht **gar nichts** —
genau daran hängt „Auto"-Discovery. Das ist Bug #1 und keine kleine
Fehlanzeige, sondern der Kern.

### Was zu tun ist

1. **Subnetz selbst ermitteln** (Bug #1). Im Container ist das nicht
   trivial: Die üblichen Wege (`netifaces`, Routing-Tabelle parsen) stehen
   dort nicht bereit. Robustester Weg ohne Zusatz-Abhängigkeit:
   UDP-Socket zu einer beliebigen externen Adresse aufmachen und die lokal
   gewählte Quelle ablesen (`socket.connect(("8.8.8.8", 80))` →
   `getsockname()[0]`). Das funktioniert auch ohne echte Verbindung und
   ohne Root. *Risiko:* Im Docker-Netzwerk ist das die Bridge-IP
   (172.x.x.x), nicht das Host-Subnetz — damit würde der Multicast-Scan
  /images ins Nichts laufen. Braucht eine Entscheidung (siehe unten).
2. **Einstieg im UI.** Button „🔍 Kameras suchen" im Hinzufügen-Panel.
   Gleiches Muster wie bei den anderen Panels: Modal + Refresh nur solange
   offen (Selbstprüfung `classList.contains("open")`), sonst fragt ein
   geschlossenes Fenster endlos den Server.
3. **Ergebnisliste** mit dem was `identify()` liefert: Hersteller, Modell,
   IP, und die gefundene RTSP-URL. Auswählbar, dann „Übernehmen".
4. **RTSP-Verifikation VOR dem Übernehmen.** Das ist keine Kür, siehe
   Stolpersteine.
5. **Adopt-Feld anbinden** — Endpoint existiert, prüfen ob `identify()`
   die richtige Stream-URI liefert oder ob ein zweiter Aufruf nötig ist.

### Stolpersteine aus der Vergangenheit (nicht nochmal reinlaufen)

- **.61 (GLY/NAV, AltoBeam-P2P):** ONVIF meldete sich artig —
  WS-Security akzeptierte *jedes* Credential, `GetDeviceInformation`
  antwortete. Der RTSP-Port blieb trotzdem stumm. **Lektion: ein
  erfolgreicher ONVIF-Erfolg ist kein Beweis für einen nutzbaren Stream.**
  Jede Fundstelle braucht eine echte ffprobe-Prüfung der RTSP-URL, bevor
  die Kamera als „gefunden" gilt. Sonst bietet die UI Kameras an, die
  nach dem Übernehmen schwarz bleiben — genau der Bug, der Mike heute
  schon beim Stream-Abbruch getroffen hat.
- **QR-Code (Mike schickte ein Foto vom Kamerabildschirm):** ~15
  Dekodierverfahren (OpenCV, zbar, Warp, Otsu, adaptiv …) sind alle
  gescheitert — ein Foto vom Display killt die Modulgrenzen. Ehrliches
  Negativ statt Augenwischerei. Wer Auto-Discovery baut, sollte nicht
  versprechen, dass damit auch Kameras ohne ONVIF gefunden werden.
- **.59 (macro-video-soft, Seriennummer 123456789):** Wurde nur durch den
  ONVIF-Scan gefunden, RTSP mit *leerem* Passwort unter `admin:`.
  Beweis dass Discovery funktioniert — wenn das Subnetz stimmt.

### Vor dem Bauen zu klärende Entscheidungen

| Frage | Optionen | Tendenz |
|---|---|---|
| Multicast oder Subnetz-Sweep? | WS-Discovery (schnell, aber im Container-Netz oft blockiert) vs. Port-Scan auf 554/8899 pro IP (langsamer, aber zuverlässig) | **beides anbieten**, Multicast zuerst, Sweep als Fallback — `onvif_scan.py` kann schon beides |
| Woher kommt das Subnetz? | Auto (siehe Bug #1) vs. manuelles Feld im Panel | Auto mit manuellem Override — im Container ist Auto notorisch unzuverlässig |
| Credentials? | Behälter probieren vs. Feld im Panel | **Nicht probieren.** erscheint harmlos, ist es nicht. ONVIF beim Identifizieren ohne Auth versuchen, nur bei Bedarf nach Credentials fragen |
| Docker-Netzwerk | Bridge-IP taugt nicht fürs Host-Subnetz → Scan läuft ins Leere | Prüfen ob `network_mode: host` nötig ist, oder Subnetz-Feld als Default aus der Config |

### Test-Hinweis (Lektion aus dieser Woche)

Discovery lässt sich **nicht** gegen eine Fixture testen — das geht nur
gegen echte Hardware. Der ONVIF-Scan braucht antwortende Geräte; ein
`testsrc`-Stream taugt dafür nicht. Erste Abnahme daher gegen die echte
.59 laufen lassen, und die Negativfälle nicht vergessen: Kamera die ONVIF
antwortet aber RTSP sperrt (das .61-Muster), Kamera die offline ist, Kamera
die Auth verlangt.

---

## ✅ Erledigt (Überblick, Details in MEMORY.md + memory/)

- RTSP-Streaming · Bewegungserkennung · Alarm-Aufzeichnung · Timeline ·
  Zonen-Editor · Speicherverwaltung · ONVIF-Scanner (Backend)
- KI-Objekterkennung (YOLO11) · KI→Alarm-Kopplung · Auslöser-Dropdown
- MJPEG-Auto-Restart (Tod / Stall / Idle) — 62-Sekunden-Bug behoben
- Multi-KI mit fairer CPU-Aufteilung · MJPEG-Fan-out (2+ Clients)
- Auto-Probe + Auto-Play bei Kamerawechsel · Kamera-hinzufügen als Modal
- App-Log-Panel · Stream-Lebensdauer · Alarm-Checkbox-Fix
