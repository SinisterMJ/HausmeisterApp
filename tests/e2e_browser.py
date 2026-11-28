"""End-to-End-Durchlauf mit echtem Chromium (Handy-Viewport), inkl. Offline-Phase.

Voraussetzung: frische Datenbank mit SEED_DEMO=true, App läuft unter BASE_URL.
    pip install playwright pillow && playwright install chromium
    BASE_URL=http://127.0.0.1:8000 python tests/e2e_browser.py
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from hmtest import login

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
IMG = tempfile.mkdtemp()
SHOTS = os.getenv("SHOTS_DIR", "shots")
Path(SHOTS).mkdir(exist_ok=True)


def make_images():
    from PIL import Image, ImageDraw
    for i, t in enumerate(["Heizung 1,8 bar", "Splitt gestreut", "Zaehler 012345,6", "E27 getauscht"]):
        img = Image.new("RGB", (3000, 2000), (60 + 40 * i, 120, 160))
        ImageDraw.Draw(img).text((300, 900), t, fill="white", font_size=180)
        img.save(f"{IMG}/photo{i}.jpg", quality=92)


make_images()
log = []


def step(msg):
    print("→", msg, flush=True)
    log.append(msg)


def task_card(page, title):
    return page.locator(".task", has=page.locator(".title", has_text=title))


with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=os.getenv("HEADLESS", "1") == "1", executable_path=os.getenv("CHROME_PATH") or None,
                                 args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, device_scale_factor=2, locale="de-DE",
                              timezone_id="Europe/Berlin", is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

    step("Anmelden als MitarbeiterIn")
    login(page, BASE, "Alex.Beispiel")
    page.goto(BASE + "/")
    expect(page.locator("h1")).to_contain_text("Hallo Alex Beispiel")

    step("QR-Einstieg Liegenschaft")
    page.goto(BASE + "/l/1")
    expect(page.locator("text=Übertrag").first).to_be_visible()
    page.screenshot(path=f"{SHOTS}/01_liegenschaft.png", full_page=True)
    page.click("text=Einsatz starten")
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    vid = page.url.rsplit("/", 1)[1]
    step(f"Einsatz {vid} gestartet")
    page.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null", timeout=10000) \
        if page.evaluate("'serviceWorker' in navigator") else None
    expect(page.locator(".sync")).to_contain_text("Alles übertragen")
    expect(page.locator("#finishBtn")).to_be_hidden()

    step("Reiter 1: Übertrag oben + grün")
    first = page.locator("#tab1 .task").first
    expect(first).to_have_class(re.compile("carried"))
    page.screenshot(path=f"{SHOTS}/02_reiter1.png", full_page=True)

    task_card(page, "Treppenhaus wischen").locator("text=✓ Erledigt").click()
    task_card(page, "Lichtcheck Treppenhaus").locator("text=✓ Erledigt").click()
    task_card(page, "Briefkastenanlage reinigen").locator("text=✓ Erledigt").click()
    task_card(page, "Wand im Kellerabgang streichen").locator("text=Nicht erledigt").click()
    task_card(page, "Wand im Kellerabgang streichen").locator("textarea").fill("Farbe noch nicht geliefert")
    task_card(page, "Wand im Kellerabgang streichen").locator("textarea").blur()

    step("OFFLINE gehen (Heizungskeller ohne Empfang)")
    ctx.set_offline(True)
    hk = task_card(page, "Heizungskeller Sichtkontrolle")
    hk.locator("text=✓ Erledigt").click()
    hk.locator("input[type=file]").set_input_files(f"{IMG}/photo0.jpg")
    page.wait_for_selector(f".task:has-text('Heizungskeller') .ph")
    page.fill("#msgText", "Heizungskeller: Tür klemmt, bitte Schlosser beauftragen.")
    page.click("text=Senden")
    time.sleep(1)
    expect(page.locator(".sync")).to_contain_text("warten")
    step("Sync-Anzeige offline: " + page.locator(".sync").inner_text())
    page.screenshot(path=f"{SHOTS}/03_offline_foto.png", full_page=True)

    step("Seite OFFLINE neu laden → Service-Worker-Cache + lokaler Snapshot")
    page.reload()
    expect(page.locator("#tab1 .task").first).to_be_visible()
    expect(task_card(page, "Heizungskeller Sichtkontrolle").locator(".ph")).to_have_count(1)
    expect(task_card(page, "Heizungskeller Sichtkontrolle")).to_have_class(re.compile("done"))
    step("nach Reload: " + page.locator(".sync").inner_text())

    step("Reiter 1 bestätigen → Dialog für nicht abgehakte Aufgabe")
    page.click("#confirmBtn")
    dlg = page.locator("#reasonDlg")
    expect(dlg).to_be_visible()
    expect(dlg).to_contain_text("Kehrrunde Tiefgarage")
    dlg.locator("textarea").fill("Tiefgarage wegen Reinigungsfirma gesperrt")
    page.screenshot(path=f"{SHOTS}/04_dialog.png")
    dlg.locator("text=Markieren & Weiter").click()

    step("Reiter 2: Winterdienst (noch offline)")
    expect(page.locator("#tab2")).to_be_visible()
    page.click("text=Winterdienst / Sondereinsatz erfassen")
    page.locator("#tab2 label.check", has_text="Splitt/Salz gestreut").locator("input").check()
    page.locator("#tab2 label.check", has_text="Kontrollgang").locator("input").check()
    page.locator("#tab2 textarea").fill("Gehweg vor Haus A und Zufahrt Tiefgarage, -3 °C, Reif")
    page.locator("#tab2 textarea").blur()
    page.locator("#tab2 input[type=file]").set_input_files(f"{IMG}/photo1.jpg")
    page.wait_for_selector("#tab2 .ph")
    page.click("#confirmBtn")

    step("Reiter 3: Zählerstand")
    expect(page.locator("#tab3")).to_be_visible()
    page.click("text=Zählerstand erfassen")
    page.locator("#tab3 input[inputmode=decimal]").fill("012345,6")
    page.locator("#tab3 input[inputmode=decimal]").blur()
    page.locator("#tab3 input[type=file]").set_input_files(f"{IMG}/photo2.jpg")
    page.wait_for_selector("#tab3 .ph")
    page.locator("#tab3 > textarea").fill("Plombe am Wasserzähler beschädigt")
    page.locator("#tab3 > textarea").blur()
    page.click("#confirmBtn")

    step("Reiter 4: Material & Kleinreparatur")
    expect(page.locator("#tab4")).to_be_visible()
    expect(page.locator("#tab4 .notice")).to_contain_text("30 Min./Monat")
    page.click("text=Material / Kleinreparatur erfassen")
    page.locator("#tab4 select").select_option("Glühbirne / Leuchtmittel")
    page.locator("#tab4 input[placeholder^='z. B. 2 Stück']").fill("2 Stück E27 LED")
    page.locator("#tab4 input[placeholder^='z. B. 2 Stück']").blur()
    page.locator("#tab4 button", has_text="45′").click()
    page.locator("#tab4 textarea").fill("Fassung im Keller repariert und Leuchtmittel getauscht")
    page.locator("#tab4 textarea").blur()
    page.locator("#tab4 input[type=file]").set_input_files(f"{IMG}/photo3.jpg")
    page.wait_for_selector("#tab4 .ph")
    page.screenshot(path=f"{SHOTS}/05_reiter4.png", full_page=True)
    page.click("#confirmBtn")
    expect(page.locator("#finishBtn")).to_be_visible()
    pending = page.evaluate(f"Outbox.pending('{vid}')")
    step(f"Offline-Warteschlange vor Reconnect: {pending['total']} Einträge, {pending['photos']} Fotos")
    assert pending["photos"] == 4, pending
    page.screenshot(path=f"{SHOTS}/06_alles_offline.png", full_page=True)

    step("Abschluss offline → Dialog „Abschluss ohne Verbindung“ (hier abbrechen, Online-Weg testen)")
    page.click("#finishBtn")
    expect(page.locator("#offlineDlg")).to_be_visible()
    assert "/abschluss" not in page.url
    page.click("#offlineDlg .cancel")

    step("ONLINE → Outbox wird automatisch geleert")
    ctx.set_offline(False)
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(page.locator(".sync")).to_contain_text("Alles übertragen", timeout=20000)
    page.click("#finishBtn")
    page.wait_for_url(re.compile("/abschluss$"))
    expect(page.locator(".notice.warn")).to_have_count(0)
    page.screenshot(path=f"{SHOTS}/07_zusammenfassung.png", full_page=True)
    expect(page.locator("text=Weiterberechenbar")).to_be_visible()

    step("Wahrheits-Check + Protokoll erstellen")
    page.check("#truth")
    page.click("#go")
    page.wait_for_url(re.compile("/fertig$"), timeout=30000)
    expect(page.locator("h1")).to_contain_text("Protokoll erfolgreich erstellt")
    page.screenshot(path=f"{SHOTS}/08_fertig.png", full_page=True)

    step("Einsatz beenden → Zeitmessung stoppt")
    page.click("text=Einsatz beenden")
    # erst die vom Server neu geladene Seite nennt die Dauer (der Zwischenstand „wird übertragen“ nicht)
    expect(page.locator(".notice", has_text="Dauer")).to_contain_text("Einsatz beendet")
    page.wait_for_load_state()

    step("Gesperrt? Schreibversuch muss 409 liefern")
    status = page.evaluate(f"""fetch('{BASE}/api/e/{vid}/meter-comment', {{method:'PUT', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{text:'nachträglich'}})}}).then(r => r.status)""")
    assert status == 409, status

    step("Admin-Ansicht")
    ctx.clear_cookies()
    login(page, BASE, "admin", admin=True)
    page.goto(BASE + f"/admin/e/{vid}")
    page.screenshot(path=f"{SHOTS}/09_admin_einsatz.png", full_page=True)
    page.goto(BASE + "/admin/mails")
    page.screenshot(path=f"{SHOTS}/10_mails.png", full_page=True)

    errors = [e for e in errors if "ERR_INTERNET_DISCONNECTED" not in e and "409" not in e]
    print("\nJS-Fehler (unerwartet):", errors or "keine")
    print("VISIT", vid)
    browser.close()
    sys.exit(1 if errors else 0)
