#!/usr/bin/env python3
"""OpenAPI-Schema der laufenden DVR in API.md übersetzen (24.11., Mike).

Aufruf:
  python3 standalone/gen_api_docs.py \
      --base-url http://10.0.0.116:8091 \
      --out API.md

Basis: das OpenAPI-Schema, das FastAPI automatisch unter /openapi.json
ausliefert. So driftet die Doku nie vom Code ab — neu: einfach neu
generieren (im Deploy-Log vermerkt).
"""
import argparse
import json
import sys
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone


# Gruppen-Kennzeichnung: welcher "Baustein" gehört wohin. Reihenfolge
# bestimmt die Reihenfolge in der Doku.
GROUPS = [
    ("System & Status",        ["^/api/(health|version|status)", "^/$"]),
    ("Kameras",                ["^/api/cameras$", "^/api/cameras/[^/]+(/(probe|power|view-settings|watchdog|audio)|$)"]),
    ("Streaming & HLS",        ["/hls", "/stream", "/snapshot"]),
    ("MJPEG-Live",             ["/mjpeg"]),
    ("Motion-Erkennung",       ["/motion"]),
    ("KI-Erkennung",           ["/ki"]),
    ("Aufnahme & Events",      ["/record"]),
    ("Timeline & DVR",         ["/timeline", "/dvr", "/buffer", "/jump"]),
    ("Zeitraffer",             ["/timelapse"]),
    ("Historie",               ["/history"]),
    ("Zonen",                  ["/zones"]),
    ("Kontext-Regeln",         ["/rules"]),
    ("PTZ",                    ["/ptz"]),
    ("ONVIF / Discovery",      ["/onvif", "/discover"]),
    ("Speicherverwaltung",     ["/storage"]),
    ("Config & Backup",        ["/config/(export|import)"]),
    ("App-Log",                ["/log"]),

]


def group_for(path: str) -> str:
    import re
    for name, pats in GROUPS:
        for pat in pats:
            if re.search(pat, path):
                return name
    return "Sonstiges"


def fmt_type(schema) -> str:
    """Typ-Label aus einem JSON-Schema-Fragment."""
    if not isinstance(schema, dict):
        return "any"
    if "enum" in schema:
        return " | ".join(str(e) for e in schema["enum"])
    t = schema.get("type", "any")
    if t == "array" and isinstance(schema.get("items"), dict):
        it = schema["items"]
        if "enum" in it:
            return "[" + " | ".join(str(e) for e in it["enum"]) + "]"
        return f"[{it.get('type', 'any')}]"
    return t


def param_table(params: list, base: str) -> list:
    out = []
    if not params:
        return out
    out.append("| Parameter | Ort | Typ | Pflicht | Beschreibung |")
    out.append("|---|---|---|---|---|")
    for p in params:
        name = p.get("name")
        loc = p.get("in", "")
        req = "✅" if p.get("required") else ""
        schema = p.get("schema", {})
        t = fmt_type(schema)
        desc = (p.get("description") or "").replace("\n", " ").strip()
        default = schema.get("default")
        if default is not None:
            desc = f"{desc} · Default: `{default}`".strip(" ·")
        out.append(f"| `{name}` | {loc} | `{t}` | {req} | {desc or '–'} |")
    return out


def body_info(op: dict) -> list:
    out = []
    rb = op.get("requestBody")
    if not rb:
        return out
    content = (rb.get("content") or {})
    schema = next((c.get("schema", {}) for c in content.values()), {})
    props = schema.get("properties", {})
    if props:
        required = set(schema.get("required", []))
        out.append("**Body** (`application/json`):")
        out.append("")
        out.append("| Feld | Typ | Pflicht | Beschreibung |")
        out.append("|---|---|---|---|")
        for k, v in props.items():
            desc = (v.get("description") or "").replace("\n", " ").strip()
            d = v.get("default")
            if d is not None:
                desc = f"{desc} · Default: `{d}`".strip(" ·")
            out.append(f"| `{k}` | `{fmt_type(v)}` | {'✅' if k in required else ''} | {desc or '–'} |")
        out.append("")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    with urllib.request.urlopen(args.base_url + "/openapi.json", timeout=10) as r:
        spec = json.load(r)

    info = spec.get("info", {})
    paths = spec.get("paths", OrderedDict())
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    gen = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    L = []
    L.append("# SchorschisDVR — REST-API")
    L.append("")
    L.append(f"> **Version:** {info.get('version', '?')} · **Generiert:** {now} UTC  ")
    L.append(f"> **Grundlage:** Live-OpenAPI-Schema von `{args.base_url}/openapi.json` "
             f"({len(paths)} Endpoints, automatisch von FastAPI).  ")
    L.append("> **Neu generieren:** `python3 standalone/gen_api_docs.py --base-url "
             f"{args.base_url} --out API.md` — die Doku driftet nie vom Code ab, "
             "weil sie aus dem Schema gebaut wird.")
    L.append("")
    L.append("**Base-URL:** `" + args.base_url.rstrip("/") + "`  ")
    L.append("**Authentifizierung:** keine (LAN-Verbund, Port 8091 nicht an den "
             "Internet geroutet).  ")
    L.append("**Format:** JSON (außer ausdrücklich angegeben: `text/plain`, "
             "`image/jpeg`, `video/mp2t`, `.m3u8`). Fehler: HTTP-Status + "
             "`{\"detail\": \"...\"}`.")
    L.append("")
    L.append("**Konventionen:**")
    L.append("- Kamera-Identifikation: `cam_id` (z. B. `fuzo`, `onvif_192_168_178_61`). "
             "Auswahl in der UI = `state.selected`; in der API immer der erste "
             "Pfad-Parameter unter `/api/cameras/{cam_id}`. Die ID ist bei "
             "Hinzufügen frei wählbar (ONVIF-Discovery slugt die IP).")
    L.append("- Zeiten: **Epoche in Sekunden** (lokal, `time.time()`), außer "
             "angeschrieben. `meta.json`-Feld `started_at` = Epoche.")
    L.append("- Long-Running-Jobs (ONVIF-Scan, Zeitorf-Export) liefern sofort `job_id` "
             "zurück, Status über `GET .../status?job_id=...`.")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Beispielflüsse (curl)")
    L.append("")
    L.append(f"BASE={args.base_url.rstrip('/')}")
    L.append("")
    L.append("```bash")
    L.append("# Status & Kameras")
    L.append("curl $BASE/api/health")
    L.append("curl $BASE/api/cameras")
    L.append("")
    L.append("# Kamera hinzufügen (manuell)")
    L.append('curl -X POST $BASE/api/cameras -H \"Content-Type: application/json\" \\')
    L.append("""     -d '{"id": "neue", "name": "Neue Kamera", "rtsp_url": "rtsp://admin:pass@10.0.0.77:554/..."}'""")
    L.append("")
    L.append("# Probe: was liefert die Kamera? (Credentials/Streams erkennen)")
    L.append("curl -X POST $BASE/api/cameras/neue/probe")
    L.append("")
    L.append("# Aufnahme-Trigger + Event-Liste")
    L.append("curl -X POST $BASE/api/cameras/neue/record/trigger")
    L.append("curl \"$BASE/api/record/events/neue?limit=10\"")
    L.append("")
    L.append("# Timeline: Slots + Clips + Navigation")
    L.append("curl $BASE/api/cameras/neue/timeline")
    L.append("curl \"$BASE/api/cameras/neue/timeline/clips?page=1&per_page=20\"")
    L.append("curl \"$BASE/api/cameras/neue/timeline/nav?hour=14\"")
    L.append("")
    L.append("# DVR-Modus: VOD-Playlist über das Rolling-Buffer-Fenster")
    L.append("curl $BASE/api/cameras/neue/dvr")
    L.append("curl $BASE/api/cameras/neue/dvr/<job>.m3u8")
    L.append("")
    L.append("# Jump-to-Event: VOD um einen Zeitpunkt (Epoche)")
    L.append("curl \"$BASE/api/cameras/neue/jump?ts=<epoch>&before=10&after=10\"")
    L.append("")
    L.append("# Speicher: Usage, Policy, Aufräumen (Purge), Event-Lock")
    L.append("curl $BASE/api/storage/usage")
    L.append("curl -X POST $BASE/api/storage/cleanup")
    L.append("curl -X POST $BASE/api/storage/events/<cam>/<event_id>/lock")
    L.append("")
    L.append("# Live: HLS-Stream starten, Snapshot")
    L.append("curl -X POST $BASE/api/cameras/neue/hls/start")
    L.append("curl $BASE/api/cameras/neue/snapshot.jpg -o snap.jpg")
    L.append("")
    L.append("# Zeitraffer-Job (Hintergrund) anstoßen + Status")
    L.append("""curl -X POST $BASE/api/cameras/neue/timelapse -H "Content-Type: application/json" -d '{"source": "hls"}'""")
    L.append("curl \"$BASE/api/cameras/neue/timelapse/status?job_id=<job>\"")
    L.append("```")
    L.append("")
    L.append("---")
    L.append("")

    # Gruppe -> {path -> [(method, op)]}
    by_group = OrderedDict()
    for path, methods in paths.items():
        g = group_for(path)
        by_group.setdefault(g, OrderedDict()).setdefault(path, []).extend(
            (m.upper(), op) for m, op in methods.items())

    for g, entries in by_group.items():
        L.append(f"## {g}")
        L.append("")
        for path, ops in entries.items():
            for method, op in ops:
                summary = (op.get("summary") or op.get("description") or "").strip()
                desc = (op.get("description") or "").strip()
                # Kurzbeschreibung: erste Zeile der description
                first = (desc.split("\n")[0] if desc else summary)
                L.append(f"### `{method} {path}`")
                L.append("")
                if first:
                    L.append(first.replace("\n", " "))
                    L.append("")
                # Langbeschreibung (rest) nur wenn mehr als die erste Zeile
                if desc and "\n" in desc:
                    rest = "\n".join(desc.split("\n")[1:]).strip()
                    if rest:
                        L.append("<details><summary>Details</summary>")
                        L.append("")
                        L.append(rest)
                        L.append("")
                        L.append("</details>")
                        L.append("")
                ptab = param_table(op.get("parameters", []), args.base_url)
                if ptab:
                    L.extend(ptab)
                    L.append("")
                L.extend(body_info(op))
                # Response-Hinweis
                resp = op.get("responses", {})
                ok = resp.get("200") or resp.get("202") or resp.get("201")
                if ok and ok.get("description"):
                    d = ok["description"].strip().replace("\n", " ")
                    if d and d.lower() not in ("ok", "success", "successful response"):
                        L.append(f"**Response:** {d}")
                        L.append("")
        # leere Gruppe überspringen
    out = "\n".join(L)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(out)
    n = sum(len(v) for v in by_group.values())
    print(f"OK: {args.out} — {n} Endpoints, {len(by_group)} Gruppen")


if __name__ == "__main__":
    main()
