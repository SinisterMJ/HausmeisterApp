"""Mehrsprachigkeit: Browsersprache, Umschalten per Flagge, Offline nach dem Umschalten, Werte bleiben deutsch.

Voraussetzung: frische Datenbank mit SEED_DEMO=true, App läuft unter BASE_URL.
    BASE_URL=http://127.0.0.1:8000 python tests/e2e_language.py
"""
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from hmtest import login

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
I18N = Path(__file__).resolve().parent.parent / "app" / "hm" / "i18n"
SHOTS = os.getenv("SHOTS_DIR", "shots")
Path(SHOTS).mkdir(exist_ok=True)


def step(msg):
    print("→", msg, flush=True)


step("Sprachdateien: alle Schlüssel aus de.xml in jeder Sprache vorhanden")
keys = {p.stem: {t.get("key") for t in ET.parse(p).getroot().iter("t")} for p in I18N.glob("*.xml")}
assert {"de", "en", "ro"} <= set(keys), keys.keys()
for code, ks in keys.items():
    missing, extra = keys["de"] - ks, ks - keys["de"]
    assert not missing and not extra, f"{code}: fehlt {sorted(missing)} / zu viel {sorted(extra)}"

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=os.getenv("HEADLESS", "1") == "1", executable_path=os.getenv("CHROME_PATH") or None,
                                 args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, locale="ro-RO", timezone_id="Europe/Berlin",
                              is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

    step("Browsersprache Rumänisch → Oberfläche rumänisch")
    page.goto(BASE + "/")
    expect(page.locator("h1")).to_have_text("Autentificare")
    assert page.get_attribute("html", "lang") == "ro"
    login(page, BASE, "Alex.Beispiel")
    page.goto(BASE + "/")
    expect(page.locator("h1")).to_contain_text("Bună, Alex Beispiel")
    page.evaluate("navigator.serviceWorker.ready")
    page.goto(BASE + "/")   # Seite jetzt vom Service Worker kontrolliert
    page.wait_for_function("navigator.serviceWorker.controller !== null")

    step("Flagge → Englisch")
    page.click("#langMenu summary")
    expect(page.locator("#langMenu [data-lang=en]")).to_be_visible()
    with page.expect_navigation():
        page.click("#langMenu [data-lang=en]")
    expect(page.locator("h1")).to_contain_text("Hello Alex Beispiel")
    assert page.get_attribute("html", "lang") == "en"
    expect(page.locator("#langMenu summary img")).to_have_attribute("src", re.compile(r"/static/v/[0-9a-f]+/flags/gb\.svg$"))

    step("OFFLINE: vorher (rumänisch) gespeicherte Liegenschafts-Seite kommt jetzt englisch aus dem Cache")
    ctx.set_offline(True)
    page.goto(BASE + "/l/1")
    expect(page.locator("h2").first).to_contain_text("Due in week")
    ctx.set_offline(False)
    page.screenshot(path=f"{SHOTS}/lang_property_en.png")
    page.goto(BASE + "/")
    page.click("#langMenu summary")
    page.screenshot(path=f"{SHOTS}/lang_menu.png")
    page.click("#langMenu summary")

    step("Liegenschaft + Einsatz auf Englisch")
    page.click("text=Musterstraße 12")
    expect(page.locator("h2").first).to_contain_text("Due in week")
    page.click("text=Start job")
    page.wait_for_url("**/e/*")
    expect(page.locator("#tab1 > h2").first).to_have_text("1. Caretaker tasks")
    expect(page.locator("#confirmBtn")).to_contain_text("Confirm & continue")
    vid = page.url.rstrip("/").split("/")[-1]

    step("Winterdienst: Anzeige englisch, gespeichert deutsch")
    page.click(".tabs [data-tab='2']")
    page.click("text=Add winter service / special job")
    page.locator("#tab2 label.check", has_text="Grit/salt spread").locator("input").check()
    page.wait_for_function("document.getElementById('sync').textContent.includes('Everything sent')")
    page.screenshot(path=f"{SHOTS}/lang_winter_en.png")
    state = page.evaluate(f"fetch('{BASE}/api/e/{vid}/state').then(r => r.json())")
    assert state["winter"][0]["activities"] == ["Splitt/Salz gestreut"], state["winter"]

    step("Fehlermeldung vom Server in der gewählten Sprache")
    r = page.evaluate(f"""fetch('{BASE}/api/e/{vid}/reading/x', {{method:'PUT', headers:{{'Content-Type':'application/json'}},
        body: JSON.stringify({{meter_id: 999999}})}}).then(r => r.json())""")
    assert r["detail"] == "Unknown meter", r

    step("OFFLINE: Startseite aus dem Cache – ebenfalls englisch")
    page.goto(BASE + "/")
    ctx.set_offline(True)
    page.reload()
    expect(page.locator("h1")).to_contain_text("Hello Alex Beispiel")

    step("OFFLINE: Umschalten wird abgelehnt, Sprache bleibt")
    page.click("#langMenu summary")
    page.click("#langMenu [data-lang=de]")
    page.wait_for_timeout(500)
    expect(page.locator("h1")).to_contain_text("Hello")
    ctx.set_offline(False)

    step("Zurück auf Deutsch")
    page.goto(BASE + "/")
    page.click("#langMenu summary")
    with page.expect_navigation():
        page.click("#langMenu [data-lang=de]")
    expect(page.locator("h1")).to_contain_text("Hallo Alex Beispiel")

    step("Admin bleibt deutsch und ohne Flagge, auch mit englischem Cookie")
    ctx.clear_cookies()
    login(page, BASE, "admin", admin=True)
    ctx.add_cookies([{"name": "hm_lang", "value": "en", "url": BASE}])
    page.goto(BASE + "/admin")
    assert page.get_attribute("html", "lang") == "de"
    expect(page.locator("#langMenu")).to_have_count(0)

    # 400/404: absichtliche Fehlversuche; 401: Login-Hilfe probiert erst das Startpasswort
    errors = [e for e in errors if "ERR_INTERNET_DISCONNECTED" not in e and not re.search(r"status of 40[014]", e)]
    print("\nJS-Fehler (unerwartet):", errors or "keine")
    browser.close()
    sys.exit(1 if errors else 0)
print("OK")
