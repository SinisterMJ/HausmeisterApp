"""Rollen: Admin (Ebene 1), Objektleitung mit einzeln vergebenen Rechten (Ebene 2), MitarbeiterIn (Ebene 3).

Voraussetzung: SEED_DEMO-Daten (Liegenschaft 1), Testserver mit ADMIN_PASSWORD (siehe hmtest.py).
    BASE_URL=http://127.0.0.1:8000 ADMIN_PASSWORD=… python tests/api_roles.py
"""
import os
import re

import httpx

from hmtest import TEST_PW, admin_client, login_http

B = os.getenv("BASE_URL", "http://127.0.0.1:8000")
fails = []


def check(label, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + label + (f"  [{detail}]" if not cond and detail else ""))
    if not cond:
        fails.append(label)


def client():
    return httpx.Client(base_url=B, follow_redirects=True, timeout=60)


def status(c, method, path, **kw):
    """Statuscode ohne Weiterleitung zu folgen (303 = Umleitung, z. B. nach dem Speichern)."""
    return c.request(method, path, follow_redirects=False, **kw).status_code


def location(c, path):
    return c.get(path, follow_redirects=False).headers.get("location", "")


adm = admin_client(B)

print("→ Admin legt Konto „Objektleitung“ an")
r = adm.post("/admin/staff", data={"first_name": "Olga", "last_name": "Leitung", "password": "start-olga-1",
                                   "role": "office"})
user = re.search(r"Benutzername:\s+(\S+)", r.text).group(1)
page = adm.get("/admin").text
sid = int(re.search(r'<td>Olga Leitung</td>.*?/admin/staff/(\d+)/role', page, re.S).group(1))
check("Standardrechte: Aufgaben, Zähler, Berichte – ohne Löschen",
      all(f'name="perm_{p}" checked' in page.split("Olga Leitung", 1)[1].split("</tr>", 1)[0]
          for p in ("tasks", "meters", "reports"))
      and 'name="perm_delete" checked' not in page.split("Olga Leitung", 1)[1].split("</tr>", 1)[0])

print("→ Objektleitung meldet sich an (Startpasswort ändern) → landet in der Verwaltung")
o = client()
r = o.post("/login", data={"username": user, "password": "start-olga-1"})
o.post("/passwort", data={"new": TEST_PW, "confirm": TEST_PW})
check("Startseite „/“ → /admin", location(o, "/").endswith("/admin"))
home = o.get("/admin").text
check("Verwaltung erreichbar", "Verwaltung" in home and "Objektleitung" in home)
check("keine Konten/Anbindungen sichtbar", "Konten" not in home and "Anbindungen" not in home)
check("kein „+ Liegenschaft“, kein QR-Code", "/admin/l/new" not in home and "/qr" not in home)
prop = o.get("/admin/l/1").text
check("Liegenschaft: Aufgaben + Zähler sichtbar, Stammdaten nicht",
      'id="aufgaben"' in prop and 'id="zaehler"' in prop and "Stammdaten" not in prop)
check("keine Löschknöpfe", 'value="delete"' not in prop)

print("→ erlaubt")
check("Aufgabe anlegen", status(o, "POST", "/admin/l/1/task", data={"title": "Von Olga", "recurrence": "weeks:1"}) == 303)
tid = int(re.findall(r"/admin/task/(\d+)\"", o.get("/admin/l/1").text)[-1])
check("Aufgabe bearbeiten", status(o, "POST", f"/admin/task/{tid}", data={"title": "Von Olga 2", "recurrence": "weeks:2"}) == 303)
check("Aufgabe sortieren", status(o, "POST", f"/admin/task/{tid}", data={"action": "up"}) == 303)
check("Bereich anlegen", status(o, "POST", "/admin/l/1/segment", data={"name": "Keller"}) == 303)
check("Zähler anlegen", status(o, "POST", "/admin/l/1/meter", data={"name": "Gas", "number": "G-1"}) == 303)
check("CSV-Auswertungen", status(o, "GET", "/admin/csv") == 200)
check("Mail-Log", status(o, "GET", "/admin/mails") == 200)

w = client()
login_http(w, "Alex.Beispiel")
vid = re.search(r"/e/([0-9a-f-]{36})", str(w.post("/l/1/start").url)).group(1)
check("Einsatz eines Mitarbeiters ansehen", status(o, "GET", f"/admin/e/{vid}") == 200)

print("→ verboten")
for label, method, path, data in [
    ("Stammdaten speichern", "POST", "/admin/l/1", {"name": "x"}),
    ("Liegenschaft anlegen", "GET", "/admin/l/new", None),
    ("QR-Code", "GET", "/admin/l/1/qr.png", None),
    ("Konto anlegen", "POST", "/admin/staff", {"first_name": "a", "last_name": "b", "password": "12345678"}),
    ("Rechte ändern", "POST", f"/admin/staff/{sid}/role", {"role": "office", "perm_delete": "on"}),
    ("Nextcloud-Test", "POST", "/admin/nextcloud-test", None),
    ("Aufgabe löschen", "POST", f"/admin/task/{tid}", {"action": "delete"}),
    ("Einsatz abbrechen", "POST", f"/admin/e/{vid}/abort", None),
    ("Einsatz starten", "POST", "/l/1/start", None),
    ("Einsatz-API", "GET", f"/api/e/{vid}/state", None),
]:
    s = status(o, method, path, data=data)
    # Verwaltung: 403; Einsatz-Seiten/API für Verwaltungskonten: 403 bzw. Umleitung in die Verwaltung
    ok = s == 403 or (s == 303 and not path.startswith("/admin") and location(o, path).endswith("/admin"))
    check(f"{label} → gesperrt", ok, str(s))
check("Aufgabe noch da", f"/admin/task/{tid}" in o.get("/admin/l/1").text)

print("→ Admin gibt Löschen frei, nimmt Berichte weg – wirkt sofort")
adm.post(f"/admin/staff/{sid}/role", data={"role": "office", "perm_tasks": "on", "perm_meters": "on", "perm_delete": "on"})
check("Aufgabe löschen jetzt erlaubt", status(o, "POST", f"/admin/task/{tid}", data={"action": "delete"}) == 303)
page = o.get("/admin/l/1?aufgabe_behalten=1").text
check("Aufgabe im offenen Einsatz nur deaktiviert", f"/admin/task/{tid}\"" in page
      and re.search(r"<strong>Von Olga 2</strong>[^<]*(<span[^>]*>[^<]*</span>)?\s*\(inaktiv\)", page) is not None)
check("Hinweis „nur deaktiviert“", "nur deaktiviert, nicht gelöscht" in page)
o.post("/admin/l/1/task", data={"title": "Unbenutzt", "recurrence": "weeks:1"})
tid2 = int(re.findall(r"/admin/task/(\d+)\"", o.get("/admin/l/1").text)[-1])
r = o.post(f"/admin/task/{tid2}", data={"action": "delete"}, follow_redirects=False)
check("Unbenutzte Aufgabe wirklich gelöscht", r.status_code == 303 and "aufgabe_behalten" not in r.headers["location"]
      and f"/admin/task/{tid2}\"" not in o.get("/admin/l/1").text)
check("CSV jetzt gesperrt", status(o, "GET", "/admin/csv") == 403)
check("Mail-Log-Link ausgeblendet", "/admin/mails" not in o.get("/admin").text)

print("→ Nur Berichte: Liegenschaftsseite gesperrt")
adm.post(f"/admin/staff/{sid}/role", data={"role": "office", "perm_reports": "on"})
check("Liegenschaft 403", status(o, "GET", "/admin/l/1") == 403)
check("Einsätze sichtbar", status(o, "GET", f"/admin/e/{vid}") == 200)

print("→ Zurück zur MitarbeiterIn → kein Verwaltungsbereich mehr")
adm.post(f"/admin/staff/{sid}/role", data={"role": "worker"})
check("/admin → Startseite", status(o, "GET", "/admin") == 303 and "/admin" not in location(o, "/admin"))
check("Einsatz starten möglich", status(o, "POST", "/l/1/start") == 303)

print("→ MitarbeiterIn hat keinen Zugang zur Verwaltung")
check("Alex: /admin → Startseite", status(w, "GET", "/admin") == 303 and "/admin" not in location(w, "/admin"))

print("→ Konten löschen")
r = adm.post("/admin/staff", data={"first_name": "Weg", "last_name": "Damit", "password": "start-weg-1"})
page = adm.get("/admin").text
wid = int(re.search(r'<td>Weg Damit</td>.*?/admin/staff/(\d+)/delete', page, re.S).group(1))
check("Löschknopf vorhanden", f"/admin/staff/{wid}/delete" in page)
wd = client()
wd.post("/login", data={"username": "Weg.Damit", "password": "start-weg-1"})
wd.post("/passwort", data={"new": "weg-eigenes-1", "confirm": "weg-eigenes-1"})
wvid = re.search(r"/e/([0-9a-f-]{36})", str(wd.post("/l/1/start").url)).group(1)
r = adm.post(f"/admin/staff/{wid}/delete")
check("mit offenem Einsatz → nicht gelöscht", "Nicht gelöscht" in r.text and "Weg Damit" in adm.get("/admin").text)
adm.post(f"/admin/e/{wvid}/abort")
r = adm.post(f"/admin/staff/{wid}/delete")
check("nach Abbruch → gelöscht", "Konto gelöscht" in r.text and "Weg Damit" not in adm.get("/admin").text.split('id="staff"')[1].split("Letzte Einsätze")[0])
check("Einsatz bleibt erhalten (Name sichtbar)", "Weg Damit" in adm.get(f"/admin/e/{wvid}").text)
check("Sitzung des gelöschten Kontos ungültig", status(wd, "GET", "/") == 303 and "/login" in location(wd, "/"))
check("Anmelden nicht mehr möglich", status(client(), "POST", "/login", data={"username": "Weg.Damit", "password": "weg-eigenes-1"}) == 401)
check("Nicht-Admin darf nicht löschen", status(o, "POST", f"/admin/staff/{sid}/delete") in (303, 403)
      and "Olga Leitung" in adm.get("/admin").text)
check("„admin“ steht nicht in der Liste (unantastbar)", "<code>admin</code>" not in adm.get("/admin").text)

print("\nFEHLER: " + ", ".join(fails) if fails else "\nOK")
raise SystemExit(1 if fails else 0)
