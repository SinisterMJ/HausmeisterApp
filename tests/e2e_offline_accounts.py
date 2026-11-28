"""Offline nach Kontowechsel und nach Online-Start:

1. Einsatz MIT Netz starten, App „schließen“, OHNE Netz neu öffnen → Startseite zeigt den laufenden Einsatz,
   die Liegenschaft bietet „Einsatz fortsetzen“ an (die gespeicherten Seiten stammen nicht mehr von vor dem Start).
2. Abmelden, mit einem anderen Konto anmelden, Einsatz OHNE Netz starten → die Einsatz-Hülle ist da
   (Abmelden löscht sie; sie muss für das neue Konto wieder gespeichert werden).

Voraussetzung: App läuft unter BASE_URL (localhost/127.0.0.1 → Service Worker erlaubt), Demo-Daten.
    BASE_URL=http://127.0.0.1:8000 python tests/e2e_offline_accounts.py
"""
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

from hmtest import admin_client, login

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
NOT_SAVED = "noch nicht offline gespeichert"


def step(msg):
    print("→", msg, flush=True)


def wait_js(page, expr, timeout=15):
    """Bis der JS-Ausdruck (darf ein Promise sein) wahr ist. page.wait_for_function wartet NICHT auf Promises –
    ein Promise ist immer „wahr“, die Prüfung wäre also wirkungslos."""
    end = time.time() + timeout
    while not page.evaluate(expr):
        if time.time() > end:
            raise AssertionError(f"Zeitüberschreitung: {expr}")
        time.sleep(0.3)


def cached(page, path):
    """JS-Ausdruck: liegt BASE+path in einem der Caches?"""
    return (f"caches.keys().then(ks => Promise.all(ks.map(k => caches.open(k).then(c => c.match(location.origin + '{path}')))))"
            ".then(r => r.some(Boolean))")


def wait_controlled(page):
    page.evaluate("navigator.serviceWorker.ready")
    if not page.evaluate("navigator.serviceWorker.controller !== null"):
        page.reload()
    page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)


def cached_html(page, path, needle):
    """JS-Ausdruck: enthält die gespeicherte Fassung von path den Text needle?"""
    return (f"caches.keys().then(ks => Promise.all(ks.map(k => caches.open(k).then(c => c.match(location.origin + '{path}')))))"
            f".then(rs => rs.find(Boolean)).then(r => r ? r.text() : '').then(t => t.includes({needle!r}))")


with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--no-sandbox"])
    ctx = browser.new_context(viewport={"width": 412, "height": 915}, locale="de-DE", timezone_id="Europe/Berlin",
                              is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))
    root = re.sub(r"^https?://[^/]+", "", BASE).rstrip("/")   # Unterpfad, z. B. /hausmeister

    # ------------------------------------------------------------------ 1. Online gestartet, offline weiter
    step("Kim anmelden, Startseite öffnen → Service Worker + Liegenschaften speichern")
    login(page, BASE, "Kim.Muster")
    page.goto(BASE + "/")
    wait_controlled(page)
    href = page.locator("a[href*='/l/']").first.get_attribute("href")
    wait_js(page, cached(page, href), 15)

    step("Liegenschaft öffnen und Einsatz MIT Netz starten")
    page.goto(BASE + href.removeprefix(root))
    page.click("#startForm button")
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    vid = page.url.rstrip("/").split("/")[-1]
    # die Einsatz-Seite lässt Startseite und Liegenschaft neu speichern – jetzt mit dem laufenden Einsatz
    wait_js(page, cached_html(page, root + "/", vid), 15)
    wait_js(page, cached_html(page, href, vid), 15)

    step("App „schließen“, OFFLINE neu öffnen → Startseite zeigt den Einsatz")
    page.close()
    ctx.set_offline(True)
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))
    page.goto(BASE + "/")
    expect(page.locator("body")).not_to_contain_text(NOT_SAVED)
    expect(page.locator(f"a[href$='/e/{vid}']")).to_be_visible()

    step("Liegenschaft offline öffnen → „Einsatz fortsetzen“ statt „Einsatz starten“")
    page.goto(BASE + href.removeprefix(root))
    expect(page.locator(f"a[href$='/e/{vid}']")).to_contain_text("fortsetzen")
    expect(page.locator("#startForm")).to_have_count(0)
    page.click(f"a[href$='/e/{vid}']")
    page.wait_for_url(re.compile(vid + "$"))
    expect(page.locator("body")).not_to_contain_text(NOT_SAVED)
    expect(page.locator("#confirmBtn")).to_be_visible()

    step("wieder online, Einsatz serverseitig abbrechen (aufräumen)")
    ctx.set_offline(False)
    adm = admin_client(BASE)
    r = adm.post(f"/admin/e/{vid}/abort")
    step(f"   Abbrechen: HTTP {r.status_code}")

    # ------------------------------------------------------------------ 2. Kontowechsel, dann offline starten
    step("Kim abmelden (löscht gespeicherte Seiten inkl. Einsatz-Hülle)")
    page.goto(BASE + "/logout")
    page.wait_for_selector("#logoutForm:not([hidden])", timeout=15000)
    page.click("#logoutForm button")
    page.wait_for_url(re.compile(r"/login"))
    wait_js(page, f"{cached(page, root + '/offline/einsatz')}.then(x => !x)", 10)

    step("Alex anmelden, Startseite mit Netz öffnen → Hülle wird wieder gespeichert")
    login(page, BASE, "Alex.Beispiel")
    page.goto(BASE + "/")
    wait_controlled(page)
    href = page.locator("a[href*='/l/']").first.get_attribute("href")
    wait_js(page, cached(page, href), 15)
    wait_js(page, cached_html(page, root + "/offline/einsatz", "Alex Beispiel"), 15)

    step("OFFLINE: Liegenschaft öffnen, Einsatz starten → Hülle statt „nicht gespeichert“")
    ctx.set_offline(True)
    page.goto(BASE + href.removeprefix(root))
    page.click("#startForm button")
    page.wait_for_url(re.compile(r"/e/[0-9a-f-]{36}$"))
    vid2 = page.url.rstrip("/").split("/")[-1]
    expect(page.locator("body")).not_to_contain_text(NOT_SAVED)
    expect(page.locator(".offline-badge")).to_be_visible()
    expect(page.locator("#confirmBtn")).to_be_visible()

    step("wieder online → Start wird nachgeliefert, dann aufräumen")
    ctx.set_offline(False)
    page.evaluate("window.dispatchEvent(new Event('online'))")
    wait_js(page, f"Outbox.pending('{vid2}').then(p => p.total === 0)", 30)
    r = adm.post(f"/admin/e/{vid2}/abort")
    step(f"   Abbrechen: HTTP {r.status_code}")

    print("\nJS-Fehler:", errors or "keine")
    assert not errors
    browser.close()
print("OK")
