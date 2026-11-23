# Cutover-Runbook: DVR von AgentZero-Container → eigener Container

_Stand 22.11., Schritt 4 von 4. E2E auf 8092 bestanden (s. daily notes)._

## Ist-Zustand (Parallelbetrieb, läuft seit 22.11. 13:07)

| | LIVE (Alt) | NEU (Standalone) |
|---|---|---|
| Container | `agentzero` (Supervisor `run_schorschisdvr`) | `schorschisdvr` (eigene Compose) |
| Port | 8091 | **8092** |
| Daten | `/a0/usr/workdir/schorschisdvr` (im A0-Volume) | `/home/tecci/.openclaw/workspace/docker/schorschisdvr` |
| Image | Teil vom agent0ai-Image | `schorschisdvr:local` (eigenes, 1.34 GB) |

**Keine Überschneidung:** unterschiedliche Ports, unterschiedliche Daten-Direktories.
Beide dürfen gleichzeitig laufen. LIVE ist unangetastet.

## Wann Cutover?

- .61 wieder stabil online (kam 22.11. mehrfach hin und her — erst Cutover, wenn sie
  über Nacht steht, sonst trennen wir ein Hardware-Problem vom Migrations-Problem).
- Mike gibt explizit GO (das ist ein LIVE-System).

## Cutover-Schritte (in dieser Reihenfolge, ~5 Min. Downtime)

1. **Snapshot vorher** (sicherer ist sicherer):
   ```bash
   docker exec agentzero tar czf /a0/usr/workdir/schorschisdvr_backup_$(date +%F).tar.gz \
     -C /a0/usr/workdir schorschisdvr
   ```
   ~13 GB (Recordings) + Config + Creds. Im A0-Volume, also mit dessen Backup gesichert.

2. **LIVE-Daten in die neue Daten-Dir übernehmen** (Recordings nicht verlieren):
   ```bash
   cp -a /home/tecci/.openclaw/workspace/projects/schorschisdvr/... # nein —
   # LIVE-Daten leben im A0-Volume; via Docker rausholen:
   docker run --rm -v agentzero_workdir:/src -v /home/tecci/.openclaw/workspace/docker/schorschisdvr:/dst \
     alpine sh -c 'cp -a /src/schorschisdvr/recordings/. /dst/recordings/'
   ```
   (exakter Volume-Name per `docker inspect agentzero --format '{{json .Mounts}}'`)

3. **Config aufräumen** (Legacy-Mount entfernen):
   - `config.json`: `token_cred_file` von `/a0/usr/workdir/schorschisdvr/creds/.glynav.env`
     auf `$CREDS_DIR/.glynav.env` bzw. den relativen Pfad stellen (app nutzt CREDS_DIR-Env).
   - Compose: den zweiten creds-Mount (`/a0/usr/workdir/...`) raus.

4. **Port übergeben:** `.env`: `DVR_HOST_PORT=8091`.

5. **Altes aus:**
   ```bash
   docker exec agentzero supervisorctl stop run_schorschisdvr
   docker exec agentzero supervisorctl mask run_schorschisdvr   # Auto-Start verhindert
   ```

6. **Neues hoch auf 8091:**
   ```bash
   cd /home/tecci/.openclaw/workspace/projects/schorschisdvr/standalone
   sudo -A docker compose up -d
   ```

7. **Verifizieren:**
   - `curl http://192.168.178.116:8091/api/health` → 4 Kameras
   - 1 MJPEG-Frame pro Kamera holen
   - Timeline zeigt die übernommenen alten Aufnahmen
   - `docker stats` — CPU im Limit

## Danach: Guards vereinfachen (der eigentliche Gewinn)

Mit eigenem Container verschwindet der ganze AgentZero-Kopplungs-Apparat:

| Guard/Patch | Schicksal |
|---|---|
| `agentzero-dvr-supervisor-guard.sh` (host-cron, 2/min) | **retieren** — kein Supervisor mehr |
| `agentzero-weekly-update.sh` DVR-Patch (run_ui-Erstarktion) | **DVR-Teile raus** — A0-Update selbst bleibt |
| 50-GB-Backup-Fix im A0-Self-Update | **entfällt** — DVR-Daten nicht mehr im A0-Volume |
| Recreate-Guard im A0-Container | **unnötig** — A0-Recreate trifft nur noch A0 |

→ Das war der ganze Grund für diese Migration. Nach Cutover + 1 Woche Ruhe
die Guards nach und nach abschalten und in der ROADMAP + MEMORY abhaken.

## Rollback (falls Neues nicht zünde)

1. `.env` → `DVR_HOST_PORT=8092`, `docker compose up -d` (fährt parallel wieder)
2. `docker exec agentzero supervisorctl unmask run_schorschisdvr && supervisorctl start run_schorschisdvr`
3. `docker compose down` im standalone-Ordner
4. Fertig — LIVE ist in alten Konfig wieder allein auf 8091.
