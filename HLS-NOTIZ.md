# hls.js-Integration in SchorschisDVR — Status: FERTIG (7. Nov 2026)

## Multi-Variant-HLS + DVR-Fenster (7. Nov 2026, ~01:25 Uhr)

### Was implementiert wurde (`camera/rtsp.py: start_hls`)
- **split-Filter statt scale**: `-filter_complex "[0:v]split=2[v1][v2];[v1]scale=854:480[v1out];[v2]scale=1280:720[v2out]"`
  mit `-var_stream_map "v:0 v:1"` → zwei Sub-Playlists + Master-Playlist.
  (Ohne `split` gibt es keine zweite Variante — `-var_stream_map` referenziert
  dann einen nicht existenten Stream und ffmpeg bricht ab mit
  "Unable to map stream at v:1". Getestet.)
- **Zwei Qualitätsstufen**: 480p @ 800 kbps und 720p @ 2560 kbps
  (720p-Höhe je Kamera über `max_width`).
- **Audio wird erkannt**: `_stream_has_audio()` per ffprobe — hat der Stream
  Audio, wird AAC 128 kbps mitkodiert und `-var_stream_map` nutzt
  "v:0,a:0 v:1,a:0". (Test-Stream kitest ist video-only, echte Kameras
  haben Audio.)
- **DVR-Fenster**: `-hls_list_size 30` × `-hls_time 2` = **60 s** Fenster,
  konfigurierbar über Constructor-Args `hls_segment_time` /
  `hls_window_segments` (Property `hls_window_seconds`).
  `-hls_flags delete_segments` hält die Platte sauber.
- **Alte Playlists werden geleert** beim Start — sonst schreiben mehrere
  ffmpeg-Instanzen in dasselbe Verzeichnis (passierte beim Neustart
  wegen verwaister App-Instanzen).
- **API**: `GET /api/cameras/{id}/hls/info` → Varianten (Bandwidth,
  Resolution), DVR-Fenster, Segmentzahl.

### Verifikation (Browser + Playwright)
| Prüfung | Ergebnis |
|---------|----------|
| hls.js `MANIFEST_PARSED` | ✅ `levels=2` |
| `LEVEL_SWITCHED -> 0` | ✅ Auto-Auswahl startet 480p |
| Level-Details | ✅ 854x480@880k + 1280x720@2816k |
| Master + Sub-Playlists | ✅ HTTP 200, `application/vnd.apple.mpegurl` |
| Segmente | ✅ HTTP 200, `video/mp2t`, ~350 KB (480p) / ~660 KB (720p) |
| Segment-Resolutionen | ✅ ffprobe: 854,480 bzw. 1280,720 |
| Video spielt | ✅ `readyState 4`, `currentTime 114.7s` |
| DVR `seekable` | ✅ 129,6s — Scrubbing möglich |
| Segmentzahl stabil | ✅ [10,12,12,12,14,14] über 12s — Fenster rollt |
| JS-Fehler | ✅ keine |

### Nebenbei behoben: Mehrfach-App-Instanzen
`start.sh` killte per `pgrep -f "web[.]app:app"` nicht zuverlässig alle
Instanzen — es hatten sich **8 verwaiste uvicorn-Prozesse** angesammelt,
deren ffmpeg-Kinder in dieselben HLS-Verzeichnisse schrieben (Master-
Playlist zeigte Mischinhalte). Neues `start.sh`: killt **alle** Instanzen +
ffmpeg-Kinder (mpjpeg/hls/segment), startet eine, **Health-Check** als
Erfolgskriterium. Danach: exakt 1 Instanz.

## Was hls.js ist
JavaScript-Bibliothek, die Browsern ohne natives HLS (Chrome, Firefox, Edge)
HLS-Wiedergabe beibringt: holt die `.m3u8`-Playlist und die `.ts`-Segmente
und füttert sie via Media Source Extensions in ein `<video>`-Element.
Safari/iOS können HLS nativ.

## Integriert (7. Nov 2026)

### 1. Bibliothek lokal eingebunden
`web/static/hls.min.js` — **623.915 Bytes**, hls.js **v1.7.4** von jsdelivr.
Lokal (nicht CDN), damit die UI offline im Docker-Netz läuft.
Eingebunden in `web/templates/index.html` Zeile 9:
```html
<script src="/static/hls.min.js"></script>
```

### 2. UI-Logik (`playHls()` in index.html)
Drei Zweige:
1. **Safari/iOS** (`canPlayType("application/vnd.apple.mpegurl")` wahr)
   → `vid.src = playlist` direkt — nativ
2. **Chrome/Firefox/Edge** (`Hls.isSupported()`) → hls.js-Instanz mit
   **Low-Latency-Modus**, Worker, 20 s Buffer. Fehlerbehandlung:
   - `NETWORK_ERROR` → `hls.startLoad()` (Segment nachladen)
   - `MEDIA_ERROR` → `hls.recoverMediaError()` (Codec-Recovery)
   - fatal/other → Instanz zerstören, Fehler im Placeholder
3. **Keins von beiden** → verständliche Meldung

### 3. Leak-Fix in `stopView()`
Vorher: `vid.src = ""` cleared nicht zuverlässig, und beim Kamerawechsel
blieb eine alte hls.js-Instanz am Leben → streamte weiter.
Jetzt: `window._hls.destroy()` + `removeAttribute("src")` + `vid.load()`.
Damann ist Wechsel MJPEG↔HLS, Stop und Kamerawechsel sauber.

### 4. Serverseite (war aus Baustein 1 schon da)
`POST /api/cameras/{id}/hls/start` — ffmpeg `-f hls -hls_time 2
-hls_list_size 5 -hls_flags delete_segments`, Segmente nach
`/recordings/hls/{cam_id}/`. Ausgeliefert über `/hls/index.m3u8` und
`/hls/{segment}`.

## Verifikation (Playwright im Container)

| Test | Ergebnis |
|------|----------|
| `Hls.isSupported()` | ✅ True |
| Version | ✅ 1.7.4 |
| Instanz attached | ✅ `!!hls.media` true |
| URL geladen | ✅ `/api/cameras/kitest/hls/index.m3u8?t=…` |
| Video-State | ✅ `readyState 4`, `videoWidth 1280` |
| Wiedergabe | ✅ `currentTime 9,1 s` (spielt wirklich) |
| Level | ✅ 0 von 1 |
| Playlist server-seitig | ✅ HTTP 200, `#EXTINF:4.8`, Segmente `index0.ts`/`index1.ts` |
| Segment-Größen | ✅ 804 KB / 546 KB |
| JS-Fehler | ✅ keine |
| Modus-Wechsel MJPEG→HLS | ✅ readyState 4, MJPEG versteckt |
| Stop-Button | ✅ Instanz weg, Placeholder zurück |
| HLS-Restart | ✅ readyState 4 erneut |
| Kamerawechsel | ✅ Instanz weg, kein Leak |

**Hinweis zum Test:** Playwright/Chromium-in-Docker kann HLS *nativ*
(`canPlayType` → true), daher nahm der Button im Test-Cookie den
Safari-Zweig. Der hls.js-Zweig wurde separat **erzwungen** und
verifiziert (siehe Tabelle oben) — am echten Desktop-Chrome greift er
ohnehin automatisch.

## Beteiligte Dateien
- `web/static/hls.min.js` — Bibliothek (lokal, v1.7.4)
- `web/templates/index.html` — Script-Tag, `playHls()`, `stopView()`
- `camera/rtsp.py` — `start_hls` (unverändert, Baustein 1)
- Test-Scripts: `/tmp/hls_forced.py`, `/tmp/hls_modes_test.py`
  (Container), Screenshots `/shots/hls-*.png`

## Mögliche nächste Schritte
- **Qualitätsstufen (Multi-Variant-HLS):** ~~ffmpeg mit mehreren `-var_stream_map`-Renditions (360p/720p) → hls.js wählt automatisch nach Bandbreite. Aktuell nur eine Stufe.~~ ✅ **erledigt** — siehe Abschnitt oben.
- **DVR-Fenster:** ~~`-hls_list_size` hochsetzen + `delete_segments` teilweise → Timeline-Scrubbing im HLS-Player.~~ ✅ **erledigt** — Scrubbing inkl. UI-Toggle, siehe unten.

## DVR-Scrubbing-UI (7. Nov 2026, ~23:19 Uhr)

### Was gebaut wurde
- **Timeline-Player hat jetzt zwei Modi**, umschaltbar per Button in der
  Viewer-Bar (`tl-dvr-toggle`):
  1. **Clip-Modus** (vorheriges Verhalten): einzelne Event-MP4s abspielen.
  2. **DVR-Modus**: den laufenden Multi-Variant-HLS-Stream laden → das
     `<video>`-Element wird über das 60-s-Roll-Fenster seekable
     (hin- und herspulen), statt nur fertige Clips.
- Hls-Config im DVR-Modus bewusst schlank: `new Hls({ lowLatencyMode: false })`
  (Buffer statt niedriger Latenz; Defaults für den Rest).
- Zurück zu Clip-Modus räumt auf: `hls.destroy()`, `window._hls = null`,
  `removeAttribute("src")` + `load()`, danach Clip-Liste neu laden.

### Zwei Root-Cause-Fixes (der harte Teil)
1. **Race Condition im Backend** — `POST /hls/start` kehrte sofort zurück,
   ffmpeg braucht aber ~5–10 s bis die erste Master-`index.m3u8` auf der
   Platte liegt. Der sofortige Browser-Request bekam einen **404
   `manifestLoadError`**. Fix in `camera/rtsp.py: start_hls()`: wartet bis zu
   20 s (40 × 0,5 s) bis die Playlist existiert und > 0 Bytes ist; bricht ab,
   wenn der ffmpeg-Prozess vorher stirbt.
2. **`canPlayType('maybe')`-Falle** — Chromium liefert für
   `application/vnd.apple.mpegurl` den String `'maybe'` (truthy!) zurück,\  
   kann natives HLS aber nicht wirklich. Der alte Code prüfte canPlayType
   zuerst und landete im kaputten nativen Zweig (`vid.src = …`). Fix: in
   **beiden** HLS-Pfaden (`playHls()` und DVR-Modus) hat jetzt
   `Hls.isSupported()` Vorrang; `canPlayType` nur noch als echter-Safari-
   Fallback, wenn hls.js fehlt.

### Verifikation (Playwright, echter Toggle-Klick)
| Prüfung | Ergebnis |
|---------|----------|
| DVR-Toggle geklickt | ✅ `readyState 4`, `videoWidth 854` |
| Video spielt | ✅ `paused: false`, Buffer 3,2 s |
| HLS-Ressourcen | ✅ Master + beide Sub-Playlists + Segmente (HTTP 200) |
| Scrubbing | ✅ `seekable_end 9,6 s`; Sprung zu 0 s → `currentTime 1,5 s` |
| Zurück zu Clip-Modus | ✅ hls-Instanz weg, Clip-Liste bereit |
| JS-Fehler | ✅ keine |

### Beteiligte Dateien
- `web/templates/index.html` — Viewer-Bar mit `tl-dvr-toggle`,
  `tlDvrStart()` / `tlDvrStop()`; canPlayType-Reihenfolge in `playHls()` fixiert
- `camera/rtsp.py` — `start_hls()` mit Playlist-Wartelogik (Race-Condition-Fix)
- `web/static/style.css` — `.tl-viewer-bar` Styling
- Test-Scripts: `/tmp/dvr_test.py`, `/tmp/dvr_trace2.py` (Container),
  Screenshot `/shots/dvr-scrubbing.png`
