# Cutover-LOG: DVR von AgentZero-Container → eigener Container

_Durchgeführt 23.11.2026 ~01:00–01:45, Mikes GO um 01:03. E2E vorab auf 8092
bestanden (alle 3 echten Kameras). Dieser Log dokumentiert den IST-Ablauf —
der wich an einer Stelle vom geplanten Runbook ab (u. a. 8091 wurde von A0
gehalten, nicht von der alten DVR)._

## Ergebnis

| | Vorher | Nachher |
|---|---|---|
| Offizielle DVR | Supervisor-Programm `run_schorschisdvr` im `agentzero`-Container | **eigener Container `schorschisdvr`**, Port **8091** |
| Daten-Dir | `docker/agentzero/workdir/schorschisdvr/recordings` (im A0-Bind-Mount) | `docker/schorschisdvr/recordings` (eigenständig) |
| A0-Container | 11 Supervisor-Programme inkl. DVR | 10 Programme, **ohne** DVR (DVR entkoppelt) |
| Port 8091 | von A0-`docker-proxy` gehalten (Compose-Mapping) | vom `schorschisdvr`-Container gehalten |

## Tatsächlicher Ablauf

1. **Daten übernommen** (sicher, reversibel): `cp -an` der LIVE-Recordings
   (19 GB: buffer 15G, events 3.4G, hls 107M, motion 80M, …) von
   `docker/agentzero/workdir/schorschisdvr/recordings` →
   `docker/schorschisdvr/recordings`. **Kein `mv`** — das Original bleibt als
   Rollback-Sicherheitsnetz. File-Counts 1:1 verifiziert (NEUE ≥ ALTE).
2. **Alte DVR gestoppt** + `autostart=false`/`autorestart=false` in der
   A0-Supervisor-Config gesetzt.
3. **8091-Freigabe:** Entdeckt, dass 8091 nicht von der alten DVR, sondern vom
   **`agentzero`-Container** gehalten wird (Compose-Mapping `8091:8091`).
   → `8091:8091` aus `docker/agentzero/docker-compose.yml` entfernt, A0
   re-created.
4. **A0-Recreate-Nachwirkung:** Der Recreate erzeugte die
   `/etc/supervisor/conf.d/supervisord.conf` frisch aus dem Image → die
   Layer-zugefügten Projekt-Programme (mediamtx, kitest×2, fuzo,
   ensure_supervisor) + meine DVR-Edits waren weg.
   → Projekt-Programme aus der kanonischen Config im Bind-Mount wiederhergestellt
     (aus `supervisord.programs.conf`, **minus** `run_schorschisdvr`).
5. **DVR aus kanonischer Config entfernt:** `supervisord.programs.conf` (die
   Quelle, aus der der `ensure-supervisor`-Watchdog + der Host-Guard
   wiederherstellen) enthält nicht mehr `[program:run_schorschisdvr]`.
   → Wächter injiziert die DVR nicht mehr in A0.
6. **Marker umgestellt** (sonst kopierten die Wächter ewig die Config):
   - `ensure-supervisor.sh` (Repo + Bind-Mount): Marker
     `run_schorschisdvr` → `run_mediamtx`
   - `agentzero-dvr-supervisor-guard.sh` (Host-Cron): Marker → `run_mediamtx`
   - Guard-Cron **wieder aktiviert** (schützt jetzt die A0-Projekt-Programme).
7. **DVR auf 8091 umgezogen:** `.env` `DVR_HOST_PORT=8091`,
   `docker compose up -d` im `standalone/`-Ordner.
8. **Verifiziert:** 8091 = `schorschisdvr` healthy, health 4 Kameras,
   **live-Aufzeichnung** (frische HLS-Segmente 01:39 in der neuen Daten-Dir),
   8092 frei, A0-UI 60080 HTTP 200, A0 ohne DVR.

## Rollback (falls nötig, solange Sicherheitsnetz da ist)

Die **alte Daten-Dir ist noch an Ort und Stelle** (cp, kein mv) und die
`supervisord.programs.conf`-Backups liegen in `/tmp/*` (im A0-Container).
Rollback:
1. `docker compose down` im `standalone/`
2. `run_schorschisdvr` in A0s `supervisord.programs.conf` + Live-Config
   wieder eintragen (aus `/tmp/canon.pre-cutover.bak`), `autostart=true`
3. `8091:8091` in `docker/agentzero/docker-compose.yml` wieder an, A0 up
4. `supervisorctl start run_schorschisdvr`
5. Marker in `ensure-supervisor.sh` + Guard zurück auf `run_schorschisdvr`

## Nachsoak-Cleanup — ✅ AUF ANFORDERUNG VORGEZOGEN (23.11. ~03:00, Mikes GO)

Mike hat das Warten auf die Soak-Phase gestrichen. Cleanup wurde **selektiv**:

- **Weg (17 GB+):** `recordings/` (1:1 migriert, File-Counts mehrfach
  verifiziert NEUE ≥ ALTE), `models/`, `camera/`, `web/`, `__pycache__/`,
  `shots/`, `diagnostik/`, `config.json`, `creds/` aus
  `docker/agentzero/workdir/schorschisdvr/`.
- **Geblieben (wichtig!):** Der A0-Ordner ist NICHT reiner DVR-Ordner — die
  live laufenden A0-Test-Programme brauchen weiterhin:
  `mediamtx` (Binary, 33M), `mediamtx.yml`, `teststream.sh`,
  `fuzo_video.mp4`, `kitest_img.jpg`, `kitest169_img.jpg`,
  `ensure-supervisor.sh`, `supervisord.programs.conf` (Wächter-Quelle).
  A0-workdir: 55G → 38G.
- **/tmp-Rückstände im A0-Container:** 48× `supervisord.broken.*.conf`
  (ensure-supervisor hat in der Zwischenzeit im 60s-Rhythmus gebackuped,
  weil der alte Prozess den alten Marker prüfte) + Cutover-Backups → alle
  weg. `run_ensure_supervisor` neu gestartet → lädt fixiertes Script
  (Marker `run_mediamtx`), Loop beendet (verifiziert: keine neuen Backups).
- **Rollback-Sicherheitsnetz:** damit GEFALLEN — die alten Recordings sind
  weg. Rollback = nur noch Code/Config-Rollback, keine Daten-Rollback.
  DVR läuft seit Cutover stabil (healthy, live-Aufzeichnung).

## Offene Beobachtungen (kein Cutover-Bug)
- `.61` PTZ `home → ok:false` — identisch auf alter und neuer Instanz,
  kamera-spezifisch.
- `.61` `.glynav.env`-Pfad ist hartkodiert (`/a0/usr/workdir/...`), läuft über
  den Legacy-Mount. Läuft beidseitig, aber beim A0-Ordner-Räumen (Nachsoak)
  beachten: Mount bleibt, nur der Inhalt wird nicht gelöscht.
