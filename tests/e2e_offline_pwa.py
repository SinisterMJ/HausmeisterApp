"""Komplett-Offline-Durchlauf: Einsatz OHNE Netz starten, Foto aufnehmen, abschließen und beenden,
danach Verbindung herstellen → alles wird nachgeliefert, Protokoll erstellt, Endzeit = Gerätezeit.

Voraussetzung: App läuft unter BASE_URL (localhost/127.0.0.1 → Service Worker erlaubt), Demo-Daten.
    BASE_URL=http://127.0.0.1:8000 python tests/e2e_offline_pwa.py
"""
import os
import re
import tempfile
import time
from urllib.parse import urljoin

import httpx
from playwright.sync_api import expect, sync_playwright

from hmtest import admin_client, login

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")


def step(msg):
    print("→", msg, flush=True)


def make_image() -> str:
    from PIL import Image
    path = os.path.join(tempfile.mkdtemp(), "keller.jpg")
    Image.new("RGB", (1600, 1200), (90, 120, 150)).save(path, quality=90)
    return path


IMG = make_image()

with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, locale="de-DE", timezone_id="Europe/Berlin",
                              is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

    step("Online anmelden, Startseite öffnen → Service Worker + Liegenschafts-Seiten vorab speichern")
    login(page, BASE, "Kim.Muster")
    page.goto(BASE + "/")
    expect(page.locator("h1")).to_contain_text("Hallo")
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()   # ab jetzt kontrolliert der Service Worker die Seite (und speichert vorab)
    page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)
    href = page.locator("a[href*='/l/']").first.get_attribute("href")
    pid = int(href.rstrip("/").split("/")[-1])
    # warten, bis die Liegenschafts-Seite im Cache liegt
    # (page.wait_for_function wartet nicht auf Promises → selbst abfragen)
    for _ in range(50):
        if page.evaluate(f"caches.keys().then(ks => Promise.all(ks.map(k => caches.open(k).then(c => c.match(location.origin + '{href}'))))).then(r => r.some(Boolean))"):
            break
        time.sleep(0.3)
    else:
        raise AssertionError(f"{href} nicht im Cache")

    step("OFFLINE gehen und Liegenschaft aus dem Cache öffnen")
    ctx.set_offline(True)
    page.goto(urljoin(page.url, href))   # href enthält ggf. schon den Unterpfad
    expect(page.locator("#startForm button")).to_be_visible()

    step("Einsatz offline starten")
    t_start = time.time()
    page.click("#startForm button")
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    vid = page.url.rstrip("/").split("/")[-1]
    expect(page.locator(".offline-badge")).to_be_visible()
    expect(page.locator(".sync")).to_contain_text("warten")
    step(f"   Einsatz {vid} läuft in der Offline-Hülle")

    step("Foto zur ersten Aufgabe (offline), alle Reiter bestätigen")
    page.locator(".task").first.locator("input[type=file]").set_input_files(IMG)
    expect(page.locator(".task").first.locator(".ph")).to_have_count(1)
    page.click("#confirmBtn")                           # → Dialog „nicht abgehakt“
    page.fill("#reasonDlg textarea", "Kein Zugang, Schlüssel fehlte")
    page.click("#reasonDlg .ok")
    for _ in range(3):
        page.click("#confirmBtn")
    expect(page.locator("#finishBtn")).to_be_visible()

    step("Offline-Reload: Einsatz bleibt erhalten (Hülle + Snapshot)")
    # erst neu laden, wenn der lokale Stand (IndexedDB) alle 4 Bestätigungen enthält – sonst testet man nur,
    # ob ein Reload Millisekunden nach dem Klick die laufende Speicherung abbricht
    for _ in range(100):
        if page.evaluate(f"Outbox.loadSnapshot('{vid}').then(s => !!s && [1, 2, 3, 4].every(i => s.state.confirmed[i]))"):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("Snapshot ohne alle Bestätigungen")
    page.reload()
    expect(page.locator("#finishBtn")).to_be_visible()

    step("Abschluss ohne Verbindung")
    page.click("#finishBtn")
    expect(page.locator("#offlineDlg")).to_be_visible()
    page.check("#offlineDlg .truth")
    page.click("#offlineDlg .ok")
    expect(page.locator("#lockedView h1")).to_contain_text("Abschluss vorgemerkt")

    step("Einsatz offline beenden (Zeit = Handy-Uhr)")
    t_end = time.time()
    page.click("text=Einsatz beenden / Abschließen")
    expect(page.locator("#lockedView")).to_contain_text("Einsatz beendet um")
    pending = page.evaluate(f"Outbox.pending('{vid}')")
    step(f"   Warteschlange: {pending['total']} Einträge ({pending['kinds']})")
    assert pending["kinds"][0] == "start" and pending["kinds"][-2:] == ["finalize", "end"], pending

    step("60 s „im Keller“ warten, dann ONLINE")
    time.sleep(60)
    ctx.set_offline(False)
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.wait_for_url(re.compile(r"/fertig$"), timeout=60000)
    expect(page.locator("h1")).to_contain_text("Protokoll erfolgreich erstellt")
    expect(page.locator(".notice")).to_contain_text("Einsatz beendet um")
    step("   " + page.locator(".card").inner_text().replace("\n", " | "))

    step("Server prüfen: Startzeit und Endzeit = Gerätezeit, PDF vorhanden")
    adm = admin_client(BASE).get(f"/admin/e/{vid}").text
    assert "einsatz_ende" in adm and "offline beendet" in adm, "Ende nicht als offline markiert"
    assert "offline gestartet" in adm, "Start nicht als offline markiert"
    assert ".pdf" in adm
    mins = int(re.search(r"Dauer (\d+) Min", page.locator(".notice").inner_text()).group(1))
    assert mins == round((t_end - t_start) / 60), f"Dauer {mins} Min. enthält die Offline-Wartezeit"
    step(f"   Dauer laut Server: {mins} Min. (ohne die 60 s Wartezeit nach dem Ende)")

    print("\nJS-Fehler:", errors or "keine")
    assert not errors
    browser.close()
print("OK")
