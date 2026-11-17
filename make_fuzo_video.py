"""Prozedurale Fuzo-Szene: Fußgängerzone mit Passanten (17.11.).

Erzeugt fuzo_video.mp4 — CCTV-artige Perspektive, Kopfsteinpflaster,
Läden im Hintergrund, Passanten die quer durchs Bild laufen. Komplett
offline (nur cv2/numpy), Endlos-loop-fähig, deterministisch per Seed.

Aufruf: python3 make_fuzo_video.py [frames] [fps]
Output: /a0/usr/workdir/schorschisdvr/fuzo_video.mp4 (per deploy.sh kopiert;
        lokal: projects/schorschisdvr/fuzo_video.mp4)
"""
import sys
from pathlib import Path

import cv2
import numpy as np

FRAMES = int(sys.argv[1]) if len(sys.argv) > 1 else 300   # 20s @ 15fps
FPS = int(sys.argv[2]) if len(sys.argv) > 2 else 15
W, H = 960, 540                                            # 16:9
OUT = Path(__file__).parent / "fuzo_video.mp4"

rng = np.random.default_rng(42)

# ---------------------------------------------------------------- Szene
# Horizont (Ladenfronten) oberes Drittel, Pflaster der Rest.
HORIZON = int(H * 0.38)

def draw_backdrop():
    """Statischer Hintergrund: Läden, Fenster, Pflaster. EINMAL berechnen."""
    img = np.zeros((H, W, 3), np.uint8)
    # Himmel/Oben
    img[:HORIZON] = (70, 82, 96)
    # Pflaster-Grundton (Stein)
    img[HORIZON:] = (96, 92, 86)
    # Kopfsteinpflaster: Raster leicht verrutscht + Tonvariation
    for row, y in enumerate(range(HORIZON, H, 22)):
        off = 18 if row % 2 else 0
        for x in range(-off, W, 36):
            x2 = min(x + 34, W)
            y2 = min(y + 20, H)
            tone = int(rng.integers(-10, 11))
            tile = np.clip(np.array([96, 92, 86], int) + tone, 0, 255).astype(np.uint8)
            img[y:y2, x:x2] = tile
    # Fugen andeuten (dunklere Linien)
    for row, y in enumerate(range(HORIZON, H, 22)):
        img[y:y+1] = (70, 68, 64)
    # Ladenfronten: 4 Läden über die Breite
    shop_w = W // 4
    shops = [
        ((180, 120, 60), "BÄCKEREI"),   # warm
        ((90, 110, 140), "MODE"),       # bläulich
        ((70, 130, 90), "APOTHEKE"),    # grünlich
        ((120, 90, 130), "CAFÉ"),       # violett
    ]
    font = cv2.FONT_HERSHEY_SIMPLEX
    for i, (farbe, name) in enumerate(shops):
        x0 = i * shop_w
        # Schaufenster (unten hell, Rahmen dunkel)
        cv2.rectangle(img, (x0 + 18, HORIZON - 120), (x0 + shop_w - 18, HORIZON - 8),
                      farbe, -1)
        cv2.rectangle(img, (x0 + 18, HORIZON - 120), (x0 + shop_w - 18, HORIZON - 8),
                      (40, 40, 40), 4)
        # Tür-Andeutung
        cv2.rectangle(img, (x0 + shop_w//2 - 22, HORIZON - 90),
                      (x0 + shop_w//2 + 22, HORIZON - 8), (50, 45, 42), -1)
        # Ladenschild
        cv2.rectangle(img, (x0 + 10, HORIZON - 158), (x0 + shop_w - 10, HORIZON - 126),
                      (30, 30, 34), -1)
        cv2.putText(img, name, (x0 + 26, HORIZON - 134), font, 0.7,
                    (230, 230, 230), 2, cv2.LINE_AA)
        # Oberlicht/Streifen über den Schildern
        cv2.rectangle(img, (x0, HORIZON - 170), (x0 + shop_w, HORIZON - 160),
                      (52, 54, 60), -1)
    # Gehweg-Kante (Bordstein) als Linie
    cv2.line(img, (0, HORIZON), (W, HORIZON), (60, 58, 55), 3)
    return img

BACKDROP = draw_backdrop()

# ---------------------------------------------------------------- Passanten
class Person:
    """Ein Passant: Position, Richtung, Geschwindigkeit, Farbe, Größe."""
    def __init__(self):
        self.respawn(first=True)

    def respawn(self, first=False):
        self.y = int(rng.integers(HORIZON + 40, H - 30))
        # Perspektive: weiter unten (näher) = größer
        depth = (self.y - HORIZON) / (H - HORIZON)          # 0..1
        self.h = int(70 + depth * 90)                        # Körpergröße px
        self.speed = float(rng.uniform(0.6, 1.6)) * (0.7 + depth)
        self.color = tuple(int(c) for c in rng.integers(40, 220, 3))
        self.dir = 1 if rng.random() > 0.5 else -1
        self.x = float(rng.integers(-80, 40)) if self.dir > 0 else float(rng.integers(W - 40, W + 80))
        if first:
            # Anfangsbelegung quer im Bild verteilen
            self.x = float(rng.integers(0, W))
        # leichte vertikale Drift
        self.vy = float(rng.uniform(-0.15, 0.15))
        self.phase = float(rng.uniform(0, 6.28))             # Gang-Schwingung

    def step(self, t):
        self.x += self.dir * self.speed
        self.y += self.vy
        self.y = min(max(self.y, HORIZON + 30), H - 20)
        #OutOfFrame → neu spawnen (setzen/verlassen, wie gefordert)
        if self.x < -90 or self.x > W + 90:
            self.respawn()

    def draw(self, img):
        x, y, h = int(self.x), int(self.y), self.h
        w = max(10, h // 4)                                   # Schulterbreite
        # Gang-Animation: leichtes Auf/Ab + Beinspreizen
        bob = int(2 * np.sin(self.phase + self.x * 0.15))
        top = y - h + bob
        # Beine (zwei Linien, Spreizung animiert)
        spread = int(w * 0.6 * abs(np.sin(self.phase + self.x * 0.3))) + 2
        cv2.line(img, (x - spread//2 - w//4, y), (x - 2, y - h//2 + bob), (35, 32, 40), 3)
        cv2.line(img, (x + spread//2 + w//4, y), (x + 2, y - h//2 + bob), (35, 32, 40), 3)
        # Körper (Torsion)
        cv2.rectangle(img, (x - w//2, top + h//3), (x + w//2, y - h//2 + bob),
                      self.color, -1)
        # Kopf
        r = max(5, h // 9)
        cv2.circle(img, (x, top + h//6), r, (150, 130, 120), -1)
        # leichte Verschattung unter Person (Verankerung im Bild)
        cv2.ellipse(img, (x, y + 2), (w, 4), 0, 0, 360, (60, 55, 50), -1)

persons = [Person() for _ in range(14)]

# ---------------------------------------------------------------- Render
writer = cv2.VideoWriter(str(OUT), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
for f in range(FRAMES):
    t = f / FPS
    frame = BACKDROP.copy()
    # Tageslicht-Vignette ganz leicht (CCTV-Look)
    for p in persons:
        p.step(t)
        p.draw(frame)
    # Zeitstempel-Overlay wie eine echte Kamera
    stamp = f"CAM FUZO-01  {int(t)//60:02d}:{int(t)%60:02d}:{int(t*FPS)%FPS:02d}  {f*100//FRAMES}%"
    cv2.putText(frame, stamp, (14, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (200, 255, 200), 1, cv2.LINE_AA)
    writer.write(frame)
writer.release()
size = OUT.stat().st_size
print(f"OK: {OUT} — {FRAMES} frames @ {FPS}fps = {FRAMES//FPS}s, {size/1e6:.1f} MB")
