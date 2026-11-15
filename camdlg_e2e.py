"""E2E: Kamera-Dialog v2 (15.11.) — Klick öffnet Fenster, Toggle + Streams."""
import json
import sys
import time

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8091"
results = []


def check(name, ok, detail=""):
    results.append({"check": name, "ok": bool(ok), "detail": str(detail)[:120]})
    print(f"{'✅' if ok else '❌'} {name}: {str(detail)[:120]}")


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    js_errors = []
    page.on("pageerror", lambda e: js_errors.append(str(e)))

    page.goto(BASE, wait_until="networkidle", timeout=20000)
    page.wait_for_timeout(1500)

    # 1) Kamera-Liste ist da?
    rows = page.locator(".camera-row")
    n = rows.count()
    check("Kamera-Liste gerendert", n > 0, f"{n} rows")

    # 2) Erste Kamera anklicken → Dialog offen?
    rows.first.click()
    page.wait_for_timeout(600)
    dialog = page.locator(".cam-panel.panel-modal.open")
    check("Dialog offen nach Klick", dialog.count() == 1)

    # 3) Dialog-Inhalt: Name + State-Badge sichtbar?
    if dialog.count():
        name = dialog.locator("#camdlg-name").inner_text()
        state_badge = dialog.locator("#camdlg-state").inner_text()
        check("Dialog zeigt Kameraname", len(name) > 0, name)
        check("State-Badge vorhanden", len(state_badge) > 0, state_badge)

        # 4) Stream-Selectbox vorhanden und gefüllt?
        sel = dialog.locator("#camdlg-stream-select")
        check("Selectbox vorhanden", sel.count() == 1)
        opts = sel.locator("option")
        check("Selectbox hat Einträge", opts.count() >= 1,
              f"{opts.count()} options")

        # 5) Power-Button sichtbar + beschriftet?
        pbtn = dialog.locator("#camdlg-power-btn")
        check("Power-Button vorhanden", pbtn.count() == 1,
              pbtn.inner_text())

        # 6) Power-Toggle: Kamera ausschalten → Badge wechselt
        before = state_badge
        pbtn.click()
        page.wait_for_timeout(1500)
        after = dialog.locator("#camdlg-state").inner_text()
        check("Toggle ändert Zustand", before != after, f"{before} → {after}")

        # 7) UI nicht blockiert: andere Kamera anklickbar? (Dialog schließt
        #    und öffnet für die nächste Kamera)
        if n > 1:
            page.locator(".camera-row").nth(1).click()
            page.wait_for_timeout(600)
            name2 = page.locator("#camdlg-name").inner_text()
            check("UI nicht blockiert (2. Kamera klickbar)",
                  page.locator(".cam-panel.panel-modal.open").count() == 1,
                  name2)

        # 8) ESC schließt Dialog
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        check("ESC schließt Dialog",
              page.locator(".cam-panel.panel-modal.open").count() == 0)
    else:
        check("Dialog-Inhalt", False, "Dialog nicht offen — Skip Details")

    check("Keine JS-Fehler", len(js_errors) == 0, "; ".join(js_errors[:2]))

    page.screenshot(path="shots/camdlg-e2e.png", full_page=False)
    browser.close()

fails = [r for r in results if not r["ok"]]
print(json.dumps({"total": len(results), "failed": len(fails)}, indent=2))
sys.exit(1 if fails else 0)
