# Bounding-Box-Position — Status: KEIN BUG (6. Nov 2026, 21:30 Uhr)

## Mike's Beobachtung (Originalton)
> „jetzt müssen die bounding-boxen nur noch an der richtigen stelle im bild
>  erscheinen , also wo im bild etwas detektiert wird müsste auch die box
>  gezeichnet werden und in der richtigen grösse"

## Ergebnis: ✅ BOX STEHT AN DER RICHTIGEN STELLE — in BEIDEN getesteten Fällen

Der frühere „Bug"-Befund (heute ~04:45) war ein **Messartefakt meiner eigenen
Analyse**, nicht ein Code-Fehler. Die Screenshot-Forensik hatte eine
Amber/Cyan-Farbmaske über das **ganze Foto** gelegt — die traf auch Hauttöne
im Lena-Portrait, deshalb sah die Box „bildfüllend" aus.

### Verifikation 1: quadratisch (kitest, 1:1)

Gemessen direkt im Overlay-Canvas (`box_verdict2.py`) — kein Screenshot,
keine Farbmasken, reine Alpha-Pixel:

| | SOLL (Server-Box × Skalierung) | IST (Canvas-Pixel) |
|---|---|---|
| **Box** | [140, 104, 1048, 1274] | [138, 80, 1049, 1275] |

- Canvas 1280×1280, frame_w/h 640×640 → sx = sy = 2,0
- Abweichung: **2 px, 24 px, 1 px, 1 px** (Toleranz 77 px)
- Die 24 px sind exakt das Label-Rekt über der Box: 104 − 24 = 80 ✔
- 19.088 gezeichnete Pixel, `person 0.675`, Meta „299 ms · 1 Obj."
- **Urteil: korrekt** ✅

### Verifikation 2: echt 16:9 (kitest169, 960×540) — der Letterbox-Fall

Der einzige Fall, der wirklich brechen *könnte* (nicht-quadratisches Video
→ Padding im Detektor):

| | SOLL | IST |
|---|---|---|
| **Box** | [146, 58, 1038, 710] | [144, 34, 1039, 711] |

- Canvas 1280×720, Bild natural 1280×720
- **frame_w/h = 640/360** (Detektor hat 16:9 korrekt verarbeitet, kein
  640×640-Padding mehr) → sx = sy = 2,0
- Abweichung: **2 px, 24 px, 1 px, 1 px** — identisches Muster
- `person 0.851` (sogar sicherer erkannt als im quadratischen Fall)
- 14.816 Pixel, 0 JS-Fehler
- **Urteil: korrekt** ✅

### Erkenntnis zum Letterbox
`YoloDetector._preprocess()` puffert nur an der **kürzeren** Seite —
bei 16:9 also oben/unten mit 0 px Padding. `_postprocess()` rechnet das
korrekt zurück. `frame_w/frame_h` im Cache tragen die **echten**
Detektor-Frame-Dims (640×360), nicht quadratisch 640×640 — genau das
hatte ich in der 04:45-Notiz als Verdacht geäußert. Der Verdacht war falsch.

## Was NICHT repariert werden musste
- Kein Code-Change nötig — Overlay-Skalierung (`sx = canvas.width / frame_w`)
  ist korrekt
- `start_mjpeg` (`scale=1280:-2`) vs. Detektor (640) sind absichtlich
  verschiedene Auflösungen: Live-Ansicht scharf, Inferenz schnell. Das
  Skalierungssystem trägt das korrekt.

## Falls Mike doch noch etwas sieht
Der wahrscheinlichste verbleibende subjektive Punkt: **Label-Rekt-Mitmessung**.
Wer nur die Box-Linie erwartet, sieht 24 px „Abweichung" — das ist das
Label-Feld über der Box (by − 24). Falls das stört: Label-Position in
`kiDrawOverlay` auf by + 4 (unter die Oberkante) ändern, dann fällt die
Mitmessung weg und die Box-Linie ist exakt auf dem Pixel.

Zweitkandidat: **1 Frame Latenz** — Overlay zeigt die letzte Erkennung,
das Bild ist der aktuelle Frame. Bei langsamen KI-Loops (150–400 ms) kann
die Box also kurz „hinter" der Bewegung hängen. Das ist kein Bug, aber bei
schnellen Bewegungen sichtbar. Fix wäre nur mit synchronem Zeichnen
server-seitig (MJPEG mit eingebrannten Boxen) möglich — Performance-Teuer.

## Test-Scripts (in /a0/usr/workdir/schorschisdvr/ und /shots/)
- `box_verdict2.py` — Box-Verdikt quadratisch (Canvas-Pixel vs. Server)
- `box16x9_test2.py` — 16:9-Letterbox-Fall
- `shots/box_verdict2.png`, `shots/box16x9.png` — Screenshots
