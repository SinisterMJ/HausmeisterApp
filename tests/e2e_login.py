"""Anmeldung im Browser: QR-Einstieg mit Startpasswort, Profil (Foto, Passwort), Abmelden-Sperre bei
wartenden Daten, abgelaufene Anmeldung ohne Datenverlust.

Voraussetzung: frische Datenbank mit SEED_DEMO=true, Testserver mit ADMIN_PASSWORD (siehe hmtest.py).
    BASE_URL=http://127.0.0.1:8000 ADMIN_PASSWORD=… python tests/e2e_login.py
"""
import os
import re
import sys
import tempfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from hmtest import DEMO_PW, TEST_PW, admin_client

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
SHOTS = os.getenv("SHOTS_DIR", "shots")
Path(SHOTS).mkdir(exist_ok=True)
NEW_PW = "noch-ein-pw-9"


def step(msg):
    print("→", msg, flush=True)


def fill_login(page, user, pw):
    page.fill("#username", user)
    page.fill("#password", pw)
    page.click("form button[type=submit]")


photo = os.path.join(tempfile.mkdtemp(), "ich.jpg")
Image.new("RGB", (900, 600), (200, 120, 60)).save(photo)

with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, locale="de-DE", timezone_id="Europe/Berlin",
                              is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

    step("QR-Code ohne Anmeldung → Login-Seite, Ziel bleibt erhalten")
    page.goto(BASE + "/l/1?src=qr")
    expect(page.locator("h1")).to_have_text("Anmelden")
    page.screenshot(path=f"{SHOTS}/login_01_login.png")
    fill_login(page, "alex.beispiel", "falsch")
    expect(page.locator("[role=alert]")).to_contain_text("falsch")

    step("Startpasswort → Pflicht: eigenes Passwort festlegen → weiter zur Liegenschaft")
    fill_login(page, "alex.beispiel", DEMO_PW)
    page.wait_for_url(re.compile(r"/passwort"))
    expect(page.locator("#current")).to_have_count(0)     # Startpasswort nicht nochmal abfragen
    r = page.request.get(BASE + "/", max_redirects=0)     # ohne neues Passwort geht nichts
    assert r.status == 303 and r.headers["location"].endswith("/passwort"), (r.status, r.headers)
    page.fill("#new", "kurz")
    page.fill("#confirm", "kurz")
    page.locator("#new").evaluate("el => el.removeAttribute('minlength')")
    page.locator("#confirm").evaluate("el => el.removeAttribute('minlength')")
    page.click("form button[type=submit]")
    expect(page.locator("[role=alert]")).to_contain_text("mindestens 8")
    page.screenshot(path=f"{SHOTS}/login_02_passwort.png")
    page.fill("#new", TEST_PW)
    page.fill("#confirm", TEST_PW)
    page.click("form button[type=submit]")
    page.wait_for_load_state()
    assert "/l/1" in page.url, page.url
    expect(page.locator("header .me-name")).to_have_text("Alex Beispiel")

    step("Profil: Foto hochladen → erscheint im Kopf")
    page.click("header .me")
    expect(page.locator("h1")).to_have_text("Mein Profil")
    expect(page.locator(".profile code")).to_have_text("Alex.Beispiel")
    page.set_input_files("#photoInput", photo)
    page.click("#photoForm button[type=submit]")
    expect(page.locator("[role=status]")).to_contain_text("Foto gespeichert")
    expect(page.locator("header img.avatar")).to_be_visible()
    size = page.evaluate("fetch(document.querySelector('header img.avatar').src).then(r => r.blob()).then(b => createImageBitmap(b)).then(i => [i.width, i.height])")
    assert size == [400, 400], size
    page.screenshot(path=f"{SHOTS}/login_03_profil.png")

    step("Profil: Passwort ändern (falsches aktuelles Passwort wird abgelehnt)")
    page.click("text=Passwort ändern")
    page.fill("#current", "falsch-falsch")
    page.fill("#new", NEW_PW)
    page.fill("#confirm", NEW_PW)
    page.click("form button[type=submit]")
    expect(page.locator("[role=alert]")).to_contain_text("aktuelle Passwort ist falsch")
    page.fill("#current", TEST_PW)
    page.fill("#new", NEW_PW)
    page.fill("#confirm", NEW_PW)
    page.click("form button[type=submit]")
    expect(page.locator("[role=status]")).to_contain_text("Passwort geändert")

    step("Einsatz starten, Service Worker aktiv")
    page.goto(BASE + "/")
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()
    page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)
    page.goto(BASE + "/l/1")
    page.click("#startForm button")
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    visit_url = page.url

    step("Offline eine Änderung; „Abmelden“ ohne Netz → Hinweis, Seite bleibt")
    ctx.set_offline(True)
    page.locator(".task").first.locator("text=✓ Erledigt").click()
    expect(page.locator(".sync")).to_contain_text("warten")
    msgs = []
    page.once("dialog", lambda d: msgs.append(d.message))
    page.click("header a[href$='/logout']")
    assert msgs and "Netz" in msgs[0], msgs
    assert page.url == visit_url

    step("Netz da, Server aber nicht erreichbar → Abmelden gesperrt, solange Daten warten")
    page.route("**/api/**", lambda route: route.abort())
    ctx.set_offline(False)
    page.goto(BASE + "/logout")
    expect(page.locator("#logoutState")).to_contain_text("warten noch 1 Änderung")
    expect(page.locator("#logoutForm")).to_be_hidden()
    page.screenshot(path=f"{SHOTS}/login_04_abmelden_gesperrt.png")

    step("Server wieder erreichbar → Änderung wird übertragen → Abmelden möglich")
    page.unroute("**/api/**")
    page.evaluate("Outbox.flush()")
    expect(page.locator("#logoutForm")).to_be_visible(timeout=15000)
    page.click("#logoutForm button")
    page.wait_for_url(re.compile(r"/login"))

    step("Nach dem Abmelden: offline keine gespeicherten Seiten mit Daten mehr")
    ctx.set_offline(True)
    page.goto(BASE + "/l/1")
    expect(page.locator("body")).not_to_contain_text("Musterstraße")
    ctx.set_offline(False)

    step("Wieder anmelden (neues Passwort), offline ändern, dann läuft die Anmeldung ab")
    page.goto(BASE + "/login")
    fill_login(page, "Alex.Beispiel", NEW_PW)
    page.goto(visit_url)
    expect(page.locator(".sync")).to_contain_text("Alles übertragen")
    ctx.set_offline(True)
    page.locator(".task").nth(1).locator("text=✓ Erledigt").click()
    expect(page.locator(".sync")).to_contain_text("warten")
    ctx.clear_cookies()                                    # Sitzung weg (z. B. abgelaufen)
    ctx.set_offline(False)
    page.evaluate("Outbox.flush()")
    expect(page.locator(".sync")).to_contain_text("Anmeldung abgelaufen", timeout=15000)
    page.screenshot(path=f"{SHOTS}/login_05_abgelaufen.png")

    step("Neu anmelden über den Link → zurück zum Einsatz, Daten werden nachgeliefert")
    page.click(".sync a")
    fill_login(page, "Alex.Beispiel", NEW_PW)
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    expect(page.locator(".sync")).to_contain_text("Alles übertragen", timeout=15000)
    vid = visit_url.rstrip("/").split("/")[-1]
    state = page.evaluate(f"fetch('{BASE}/api/e/{vid}/state').then(r => r.json())")
    done = [i for g in state["groups"] for i in g["items"] if i["status"] == "done"]
    assert len(done) == 2, f"erwartet 2 erledigte Aufgaben, Server hat {len(done)}"

    step("Admin: Startpasswort zurücksetzen → Gerät wird abgemeldet")
    adm = admin_client(BASE)
    sid = re.search(r'/admin/staff/(\d+)/password[^>]*>\s*<input[^>]*>\s*<button[^>]*>setzen</button>\s*</form>\s*'
                    r'<p class="small muted">Meldet Alex Beispiel', adm.get("/admin").text)
    assert sid, "Reset-Formular für Alex nicht gefunden"
    adm.post(f"/admin/staff/{sid.group(1)}/password", data={"password": "reset-pw-1"})
    page.goto(BASE + "/")
    expect(page.locator("h1")).to_have_text("Anmelden")

    errors = [e for e in errors if "ERR_INTERNET_DISCONNECTED" not in e]
    print("\nJS-Fehler (unerwartet):", errors or "keine")
    browser.close()
    sys.exit(1 if errors else 0)
