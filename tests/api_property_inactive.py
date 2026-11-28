"""Deaktivierte Liegenschaft: kein neuer Einsatz, ein laufender bleibt erreichbar, Offline-Start wird angenommen.

Voraussetzung: SEED_DEMO-Daten (Liegenschaft 1), Testserver mit ADMIN_PASSWORD (siehe hmtest.py).
    BASE_URL=http://127.0.0.1:8000 python tests/api_property_inactive.py
"""
import html
import os
import re
import uuid

import httpx

from hmtest import admin_client, login_http

B = os.getenv("BASE_URL", "http://127.0.0.1:8000")
fails = []


def check(label, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + label + (f"  [{detail}]" if not cond and detail else ""))
    if not cond:
        fails.append(label)


def worker(user):
    c = httpx.Client(base_url=B, follow_redirects=True, timeout=60)
    login_http(c, user)
    return c


def set_active(adm, on: bool):
    page = adm.get("/admin/l/1").text
    val = lambda n: html.unescape(re.search(rf'name="{n}"[^>]*value="([^"]*)"', page).group(1))
    data = {"name": val("name"), "address": val("address"), "free_mode": "per_month", "free_minutes": "30",
            "free_note": ""}
    if on:
        data["active"] = "on"
    r = adm.post("/admin/l/1", data=data)
    r.raise_for_status()


adm = admin_client(B)
kim, alex = worker("Kim.Muster"), worker("Alex.Beispiel")

print("→ Kim startet einen Einsatz, danach wird die Liegenschaft deaktiviert")
kim_vid = re.search(r"/e/([0-9a-f-]{36})", str(kim.post("/l/1/start").url)).group(1)
set_active(adm, False)
check("Admin sieht „(inaktiv)“", "(inaktiv)" in adm.get("/admin").text)

print("→ Neue Einsätze gesperrt")
r = alex.get("/l/1")
check("Liegenschaftsseite → 404 mit Hinweis", r.status_code == 404 and "deaktiviert" in r.text, str(r.status_code))
r = alex.post("/l/1/start", follow_redirects=False)
check("Einsatz starten → 404", r.status_code == 404, str(r.status_code))
check("nicht mehr auf der Startseite", 'href="/l/1"' not in alex.get("/").text and "/l/1\"" not in alex.get("/").text)
check("kein Einsatz für Alex angelegt", not re.search(r'href="[^"]*/e/[0-9a-f-]{36}"', alex.get("/").text))

print("→ Laufender Einsatz bleibt erreichbar")
check("Kim: Liegenschaftsseite 200", kim.get("/l/1").status_code == 200)
check("Kim: Einsatz-Seite 200", kim.get(f"/e/{kim_vid}").status_code == 200)
r = kim.post("/l/1/start", follow_redirects=False)
check("Kim: „Fortsetzen“ führt in den offenen Einsatz", r.status_code == 303 and kim_vid in r.headers["location"],
      f"{r.status_code} {r.headers.get('location')}")

print("→ Offline gestarteter Einsatz wird trotzdem angenommen und vermerkt")
vid = str(uuid.uuid4())
r = alex.put(f"/api/l/1/start/{vid}", json={"started_at": "", "tasks": []})
check("Offline-Start → 200", r.status_code == 200, f"{r.status_code} {r.text[:120]}")
check("Audit-Hinweis „deaktiviert“", "war bei der Übertragung deaktiviert" in adm.get(f"/admin/e/{vid}").text)

print("→ Wieder aktiv")
set_active(adm, True)
check("Liegenschaftsseite wieder 200", worker("Kim.Muster").get("/l/1").status_code == 200)
check("wieder auf der Startseite", "/l/1" in kim.get("/").text)

print("\nOK" if not fails else f"\nFEHLER: {', '.join(fails)}")
raise SystemExit(1 if fails else 0)
