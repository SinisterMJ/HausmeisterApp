"""Datensicherung in die Nextcloud: Admin-Knopf, Inhalt der Sicherung, Fotos inkrementell, alte Stände rotieren.

Braucht einen Testserver mit Nextcloud-Anbindung und Zugriff des Tests auf dieselbe WebDAV-Ablage:
    BASE_URL=http://127.0.0.1:8000 NC_URL=https://cloud.example NC_USER=… NC_APP_PASSWORD=… \\
    BACKUP_KEEP=2 python tests/nextcloud_backup.py
BACKUP_KEEP muss zum Wert des Servers passen. Achtung: legt im Sicherungsordner alte Test-Stände (2020…) an
und erwartet, dass die Sicherung sie wegrotiert – nicht gegen eine echte Sicherung laufen lassen.
"""
import hashlib
import io
import os
import re
import tarfile
import time
import uuid
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx
from PIL import Image

from hmtest import admin_client, login_http

B = os.getenv("BASE_URL", "http://127.0.0.1:8000")
NC = httpx.Client(auth=(os.environ["NC_USER"], os.environ["NC_APP_PASSWORD"]), timeout=60)
DAV = f"{os.environ['NC_URL'].rstrip('/')}/remote.php/dav/files/{quote(os.environ['NC_USER'])}"
FOLDER = os.getenv("BACKUP_FOLDER", "Hausmeister-App-Backup")
KEEP = int(os.getenv("BACKUP_KEEP", "8"))
fails = []


def check(label, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + label + (f"  [{detail}]" if not cond and detail else ""))
    if not cond:
        fails.append(label)


def url(*parts):
    return DAV + "".join("/" + quote(p, safe="") for p in parts)


def ls(*parts):
    r = NC.request("PROPFIND", url(*parts), headers={"Depth": "1"})
    if r.status_code == 404:
        return []
    own = unquote(urlsplit(url(*parts)).path).rstrip("/")
    return [h.rsplit("/", 1)[-1] for el in ElementTree.fromstring(r.content).iter("{DAV:}href")
            if (h := unquote(urlsplit(el.text).path).rstrip("/")) != own]


def run_backup(adm):
    r = adm.post("/admin/backup", follow_redirects=False)
    check("Knopf „Jetzt sichern“ startet", r.status_code == 303 and "backup=gestartet" in r.headers["location"],
          f"{r.status_code} {r.headers.get('location')}")
    for _ in range(120):
        page = adm.get("/admin").text
        card = page.split('id="sicherung"', 1)[1].split('id="staff"', 1)[0]
        if "läuft gerade" not in card:
            return card
        time.sleep(1)
    raise AssertionError("Sicherung läuft nach 120 s noch")


adm = admin_client(B)

print("→ Einsatz mit Foto anlegen")
c = httpx.Client(base_url=B, follow_redirects=True, timeout=60)
login_http(c, "Kim.Muster")
vid = re.search(r"/e/([0-9a-f-]{36})", str(c.post("/l/1/start").url)).group(1)
mid, pid = str(uuid.uuid4()), str(uuid.uuid4())
c.put(f"/api/e/{vid}/material/{mid}", json={"material": "Schrauben", "quantity": "4", "repair_minutes": 0,
                                            "repair_description": ""}).raise_for_status()
buf = io.BytesIO()
Image.new("RGB", (800, 600), (40, 90, 160)).save(buf, "JPEG")
data = buf.getvalue()
c.put(f"/api/e/{vid}/photo/{pid}?tab=4&ref={mid}", content=data,
      headers={"Content-Type": "image/jpeg", "X-Sha256": hashlib.sha256(data).hexdigest()}).raise_for_status()

print(f"→ {KEEP} alte Stände von 2020 vorlegen (sollen bis auf {KEEP - 1} wegrotiert werden)")
NC.request("MKCOL", url(FOLDER))
old = [f"202001{d:02d}_0300" for d in range(1, KEEP + 1)]
for s in old:
    for kind in ("datenbank.dump", "bilder.tar.gz"):
        NC.put(url(FOLDER, f"{s}_{kind}"), content=b"alt").raise_for_status()

print("→ 1. Sicherung")
card = run_backup(adm)
check("Admin: keine Fehlermeldung", "fehlgeschlagen" not in card, re.sub(r"\s+", " ", card)[:300])
check("Admin: letzte erfolgreiche Sicherung steht da", "noch keine" not in card and "1 neue Fotos" not in card
      and "neue Fotos" in card)
names = ls(FOLDER)
sets = sorted({n.split("_datenbank")[0] for n in names if n.endswith("_datenbank.dump")})
new = [s for s in sets if not s.startswith("2020")]
check("neuer Stand hochgeladen (Datenbank + Bilder)", len(new) == 1 and f"{new[0]}_bilder.tar.gz" in names, str(names))
check(f"genau {KEEP} Stände übrig, die ältesten gelöscht",
      len(sets) == KEEP and old[0] not in sets and old[-1] in sets, str(sets))
check("LIESMICH.txt", "LIESMICH.txt" in names)
dump = NC.get(url(FOLDER, f"{new[0]}_datenbank.dump")).content
check("Datenbank ist ein pg_dump (Custom-Format)", dump[:5] == b"PGDMP", repr(dump[:8]))
tar = tarfile.open(fileobj=io.BytesIO(NC.get(url(FOLDER, f"{new[0]}_bilder.tar.gz")).content))
check("Bilder-Archiv lesbar", all(n.split("/")[0] in ("titles", "staff") for n in tar.getnames()), str(tar.getnames()))
photos = ls(FOLDER, "Fotos", vid)
check("Einsatz-Foto gesichert (Original + PDF-Variante)",
      f"{pid}.jpg" in photos and f"{pid}_pdf.jpg" in photos, str(photos))
check("Foto bytegleich", NC.get(url(FOLDER, "Fotos", vid, f"{pid}.jpg")).content == data)

print("→ 2. Sicherung: Fotos nicht erneut hochladen")
NC.delete(url(FOLDER, "Fotos", vid, f"{pid}_pdf.jpg"))   # wäre nach einem erneuten Upload wieder da
card = run_backup(adm)
check("0 neue Fotos", "0 neue Fotos" in card, re.sub(r"\s+", " ", card)[:300])
check("bereits gesicherte Fotos nicht erneut hochgeladen", f"{pid}_pdf.jpg" not in ls(FOLDER, "Fotos", vid))

print("\nOK" if not fails else f"\nFEHLER: {', '.join(fails)}")
raise SystemExit(1 if fails else 0)
