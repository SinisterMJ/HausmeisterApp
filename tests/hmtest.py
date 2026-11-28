"""Hilfen für die Tests: Anmelden mit den Demo-Konten (Startpasswort wird beim ersten Mal ersetzt)."""
import os
import re

DEMO_PW = "demo1234"                                  # Startpasswort der Demo-Konten (main.DEMO_PASSWORD)
TEST_PW = os.getenv("TEST_PASSWORD", "test-passwort-1")  # eigenes Passwort nach dem ersten Login
ADMIN_PW = os.getenv("ADMIN_PASSWORD", "admin-test-1")   # muss zum ADMIN_PASSWORD des Testservers passen


def login(page, base, user, admin=False):
    """Browser: anmelden; beim ersten Mal das Startpasswort durch TEST_PW ersetzen."""
    for pw in ((ADMIN_PW,) if admin else (DEMO_PW, TEST_PW)):
        page.goto(base + "/login")
        page.fill("#username", user)
        page.fill("#password", pw)
        page.click("form button[type=submit]")
        page.wait_for_load_state()
        if "/login" in page.url:
            continue
        if "/passwort" in page.url:
            page.fill("#new", TEST_PW)
            page.fill("#confirm", TEST_PW)
            page.click("form button[type=submit]")
            page.wait_for_load_state()
        return
    raise AssertionError(f"Login {user} fehlgeschlagen")


def login_http(client, user):
    """httpx-Client (follow_redirects=True): anmelden; beim ersten Mal Passwort ändern."""
    for pw in (DEMO_PW, TEST_PW):
        r = client.post("/login", data={"username": user, "password": pw})
        if r.status_code == 401:
            continue
        if "/passwort" in str(r.url):
            client.post("/passwort", data={"new": TEST_PW, "confirm": TEST_PW}).raise_for_status()
        return
    raise AssertionError(f"Login {user} fehlgeschlagen")


def admin_client(base):
    """httpx-Client, als „admin“ angemeldet."""
    import httpx
    c = httpx.Client(base_url=base, follow_redirects=True, timeout=60)
    r = c.post("/login", data={"username": "admin", "password": ADMIN_PW})
    assert "/admin" in str(r.url), f"Admin-Login fehlgeschlagen: {r.url}"
    return c
