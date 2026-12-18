# Frigate → SchorschisDVR Feature-Recherche

**Quelle:** blakeblackshear/frigate (dev-Docs, 0.15+/0.16-Stand) — record, snapshots, zones, objects, review, object_detectors, masks, live, camera_specific
**Ziel-System:** SchorschisDVR — 6 Cams (exotisch: Token-Auth, Single-Session, AAC/G711, AnyPort), MediaMTX-Zentralproxy (RTSP TCP + SRT UDP), FFmpeg + Python/FastAPI, produktiv: MJPEG-Live, Motion, YOLO11n-ONNX (2.1 fps), Rolling-Buffer + Pre/Post-Roll + Merge, Timeline/Timelapse, Per-Cam-Audio, ONVIF, Storage-Mgmt
**Status:** Nur Recherche — kein Code

---

## 1) Event-/Klip-System (Pre/Post-Buffer, Retain)

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| Review-Item = Zeitfenster | Ab 0.14: Review-Item ist ein **Zeitraum** mit beliebig vielen Tracked Objects (kein 1:1 „Event“); Reviews einer Kamera überschneiden sich nie; „angesehen“-Markierung | Statt Einzel-Events ein **Clip-Objekt mit start/end** führen; mehrere KI-Treffer im Fenster mergen (Merge existiert bereits für Aufnahmen) | Mittel |
| Pre/Post-Capture | `record.alerts/detections.pre_capture` / `post_capture`, Default **5 s**, global oder per Kamera; nur Segmente im Retain-Modus werden behalten | Rolling-Buffer existiert → Pre-Roll aus Buffer, Post-Roll asynchron nachschreiben; **Sekunden-Werte konfigurierbar** pro Kamera machen | Gering |
| Retention-Modi | `mode: all` / **`motion` (Default)** / `active_objects`; Segmente ohne Motion im Fenster werden verworfen (auch im Pre/Post-Bereich) | Pro Clip ein **Retain-Modus-Feld** (all/motion/active_objects); bestehenden Segment-Schreiber um Modus-Prüfung erweitern | Mittel |
| Gestufte Retain-Tiers | `continuous` / `motion` / `alerts` / `detections`, je eigene `days` (z. B. 3/7/30); Segmente werden von **mehreren Tracked Objects referenziert** statt dupliziert | Storage-Mgmt existiert → **Retention-Policy-Tabelle** pro Kamera + Tier; Dedup über Segment-Referenzen spart Platz | Mittel |
| Notfall-Speicherräumung | Prüft **free space** (nicht Scandauer); bei < ca. 1 h Restlaufzeit (aus aktueller Bitrate geschätzt) löscht er die **ältesten Aufnahmen zuerst, unabhängig von Retention** | Storage-Mgmt: **Free-Space-Guard** mit geschätzter Restlaufzeit statt Prozent-Regel; Notfall-Löschung ältester Clips zuerst | Gering |

---

## 2) Camcorder / Aufnahme-Stack

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| Aufnahme-Arten | Continuous / Motion / Alerts / Detections getrennt; Default continuous aus | Rolling-Buffer existiert → **Aufnahme-Grund als Metadatum** (motion/ai/continuous) pro Segment | Gering |
| Segment-Format | H.264/H.265 über FFmpeg/Go2RTC, MP4-Segmente | FFmpeg/MediaMTX existiert → **Segmentgrenzen + Pre/Post-Fenster** abstimmen (Frigate nutzt seg. Aufnahmen als Retain-Einheit) | Gering |
| Substream-Qualität | Zweite, niedrige Qualität für lange Retention (z. B. 60 d low-quality vs. 7 d full); Playback fällt bei schlechter Bandbreite auf Low-Quality zurück | Zeitschaltuhr/Export existiert → **Substream-Mitschnitt** für Langzeit-Retention, reduziert Storage enorm | Mittel |
| Playback-Fallback | Asymmetrische Schwellen (1.1× runter, 1.5× rauf) verhindern Flackern | Timeline-Player: **Auto-Qualität** anhand gemessenem Durchsatz | Mittel |

---

## 3) Zone-Logik

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| Zonen-Definition | `friendly_name` + `coordinates` (norm. Polygone) + `objects`-Filter (nur person/car/…) | Zonen-Polygone **pro Kamera** speichern; mit vorhandenem Motion/YOLO-Frame-Pfad koppeln | Mittel |
| Loitering | `loitering_time` (Sek.); Person bleibt bis Verlassen der Zone „aktiv“, andere Objekte bis Zeit erfüllt + stationär | Alarm-Regeln existieren → **Verweildauer-Alarme** („steht länger als X im Hof“) | Mittel |
| Inertia | `inertia` (Default **3** Frames) — verlangt mehrere Frames im Zone, verhindert Bounding-Box-Flattern | YOLO-Tracker → **N-Frame-Bestätigung** vor Alarm/Zone-Enter | Gering |
| Zonen für Alerts/Detections | Review-Items nur bei Eintritt in ``required_zones``; Labels (`review.alerts/detections.labels`) steuern Alert vs. Detection | Alarm-Engine → **Zonen-Pflicht** pro Alarmregel + Alert/Detection-Klassifizierung (z. B. person/car = Alert) | Mittel |
| Speed-Schätzung | Zone `distances` (reale Meter zwischen Polygonpunkten) → Geschwindigkeit; `speed_threshold` (km/h) als Zone-Filter; per MQTT/DB | Nur sinnvoll bei Straßen-Cam → **optional** als experimentelle Zone; hoher Kalibrieraufwand, niedrige Priorität | Hoch |

---

## 4) Detect-Modelle / YOLO

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| ONNX-Detektor | Ein ONNX-Detector läuft auf CPU, **OpenVINO**, ROCm, TensorRT, Neural Engine; GPU wird Startup-automatisch erkannt | YOLO11n-ONNX existiert → **Backend-Auswahl** (CPU/OpenVINO) konfigurierbar; OpenVINO bringt auf Intel iGPU großen Speedup | Mittel |
| Modell-Schema | `model_type: yolo-generic`, `path`, `width`/`height` (z. B. 320) | Gleiche Felder in Kamera-/Modellconfig; **Auflösung 320** testen (aktuell evtl. höher, Senkung = FPS-Gewinn) | Gering |
| Devices-Multiplikation | `devices:` Liste (`openvino:GPU` mehrfach) → mehrere Inference-Prozesse pro Device für mehr Durchsatz; Coral/MemryX/Axelera nur einfach öffenbar | Bei 6 Cams + 2.1 fps: **Device-Pooling/mehrere Worker** pro GPU als Skalierungshebel | Mittel |
| Labelmap | COCO-Subset (**80 Klassen**) für yolov9-Beispielmodelle | YOLO11n liefert 80 COCO-Labels → **Label-Mapping** auf SchorschisDVR-Klassen (person/car/dog/…) pflegen | Gering |
| Tracked Objects | Default nur `person`; weitere via `track:` pro Cam/global | Produktiv bereits YOLO → **Objekt-Klassen-Freigabe** pro Kamera (z. B. car nur an der Straße) | Gering |
| Object-Filter | `filters.person.min_score` (0.5) / `threshold` (0.7) — unterdrückt False Positives via Score | YOLO-Confidence → **min_score/threshold pro Klasse** in Alarmregeln | Gering |
| Weitere Detector-Typen | Coral EdgeTPU (USB/PCIe,multi), Hailo, RKNN, TensorRT (Jetson) | Für 6 Cams evtl. **Coral/USB** als CPU-Entlastung prüfen; Hardware-Abhängigkeit klären vor Umsetzung | Hoch |

---

## 5) UI/UX (Snapshots, Timeline)

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| Clean-Snapshot | Immer **unannotiert** gespeichert (`<cam>-<id>-clean.webp`), ein Bild pro Tracked Object; Kamera ohne Objekt → kein Snaphot | Snapshot-Badges existieren → **Clean-Copy + Annotation on demand** via API-Parameter trennen | Gering |
| Snapshot-Rendering | `timestamp`, `bounding_box`, `crop`|`, `height: 175`, `required_zones` — API wendet Overrides on demand an; `/snapshot.jpg` vs. `/snapshot-clean.webp` | Snapshot-Route → **Query-Params** (timestamp/bbox/crop/height) statt fester Vorgaben; bestehende Thumbnail-Pipeline nutzen | Gering |
| Review-Timeline | Vertikale Timeline mit **Preview-Grid** (niedrige fps/Auflösung); Hover spielt Preview, Klick lädt Full-Rate-Aufnahme; Filter Datum/Objekt/Kamera; „reviewed“-Markierung | Timeline existiert → **Preview-Clip-Rendition** (z. B. 2 fps/mini-Mp4) zusätzlich zur Vollaufnahme; Reviewed-Flag pro Clip/Zeitraum | Mittel |
| Motion-Suche | „Motion Previews“ + **Motion Search** (Region zeichnen, findet Motion ohne Tracked Object) | Motion Detection existiert → **Motion-Recherche** über Timeline (überschaubar, da Motion-Masks ohnehin anfallen) | Mittel |

---

## 6) Alles für YOLO-Integration

| Feature | bei Frigate | bei SchorschisDVR adaptierbar | Aufwand |
|---|---|---|---|
| Tracking-Stabilität | Object-Tracker hält Box über Frames; Zone-Inertia (3 Frames Default) und Review-Fenster bauen darauf auf | YOLO11n-ONNX 2.1 fps → **leichtgewichtigen Tracker (z. B. IoU/ByteTrack-light)** vorschalten, sonst „flimmern“ Boxen | Hoch |
| Detect→Review-Kopplung | Detector liefert Tracked Objects; Review-Item entsteht aus Labels + required_zones; Alerts vs. Detections per Label-Liste | KI-Event existiert → **Label-basierte Klassifizierung** (person/car = Alert, sonst Detection) + Zone-Pflicht | Mittel |
| Konfig-Schema | YAML: global/per-camera Overrides für objects, record, review, zones, masks | Bestehende Kamera-Config → **pro Kamera** Klassen, Zonen, Retain, Pre/Post überschreibbar machen | Mittel |
| Motion-YOLO-Kaskade | Motion Detector läuft first, Object Detection nur auf Motion-Regions (CPU-Entlastung) | Motion existiert bereits → **Region-of-Interest an YOLO** übergeben statt Fullframe → FPS-Gewinn | Mittel |
| Performance-Hebel | Inference-Auflösung 320, Detector-Device-Pooling, Frame-Skip, Motion-Gating | 2.1 fps ist Flaschenhals → **Auflösung 320 + ROI + Frame-Skip 2-3** testen; als 6-Cam-Ziel realistisch 3-5 fps | Mittel |
| Test-/Probe-Strecke | Dokumentierte Model-Configs (yolo-generic) + UI-Editor für Zonen/Objekte | Bestehende Teststrecke (MediaMTX-Testsrc) → **YOLO-Config-Felder + Zonen-Editor** analog Frigate nachziehen | Mittel |

---

## Priorisierung (Sichtbarkeit × Aufwand)

1. **Clean-Snapshot + Annotation on demand** (Kap. 5): Geringer Aufwand, sofort sichtbar — bestehende Snapshot-Route trennt Store von Render.
2. **Gestufte Retain-Tiers + Dedup über Segment-Referenzen** (Kap. 1): Mittlerer Aufwand, direkt weniger Storage — greift auf vorhandenes Storage-Mgmt + Segment-Schreiber.
3. **Zonen-Pflicht + Inertia + Loitering** (Kap. 3): Mittlerer Aufwand, killt False-Alarms — koppelt an bestehende Motion/YOLO-Pipeline und Alarmregeln.
4. **Review-Timeline-Preview-Grid** (Kap. 5): Mittlerer Aufwand, starke UX — niedrig aufgelöste Preview-Clips statt Full-Rate-Streams.

---

## Quellen (Frigate Docs, raw GitHub dev)
- `docs/docs/configuration/record.md` — pre/post capture, retain modes/days, emergency cleanup
- `docs/docs/configuration/snapshots.md` — clean copy, retain, render on demand
- `docs/docs/configuration/zones.md` — inertia, loitering, distances/speed
- `docs/docs/configuration/objects.md` — track list, filters (min_score/threshold)
- `docs/docs/configuration/review.md` — review vs. events, alerts/detections, required zones, motion
- `docs/docs/configuration/object_detectors.md` — ONNX/OpenVINO/EdgeTPU/TensorRT, model_type yolo-generic, devices
- `docs/docs/configuration/masks.md`, `live.md`, `camera_specific.md` — Masken, Live-/UI-Verhalten, Per-Camera-Overrides
