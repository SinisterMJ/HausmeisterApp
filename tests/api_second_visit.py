"""Nach e2e_browser.py ausführen. Zweiter Einsatz am selben Tag über die API: Freikontingent pro Monat ist verbraucht,
PDF bekommt _2, CSV enthält beide Einsätze, Foto-Prüfsumme wird geprüft."""
import hashlib
import io
import os
import re
import uuid

import httpx
from PIL import Image

from hmtest import admin_client, login_http

B = os.getenv("BASE_URL", "http://127.0.0.1:8000")
c = httpx.Client(base_url=B, follow_redirects=True, timeout=60)
login_http(c, "Kim.Muster")
r = c.post("/l/1/start")
vid = re.search(r"/e/([0-9a-f-]{36})", str(r.url)).group(1)
state = c.get(f"/api/e/{vid}/state").json()
H = {"X-Client-Time": "1764300000000"}
items = [i for g in state["groups"] for i in g["items"]]
print("fällige Aufgaben im 2. Einsatz:", [i["title"] for i in items])
for i in items:
    c.put(f"/api/e/{vid}/task/{i['task_id']}", json={"status": "not_done", "reason": "Test"}, headers=H).raise_for_status()

mid = str(uuid.uuid4())
c.put(f"/api/e/{vid}/material/{mid}", json={"material": "Streusalz", "quantity": "1 Sack",
                                            "repair_minutes": 30, "repair_description": "Tür nachgestellt"}, headers=H).raise_for_status()
buf = io.BytesIO()
Image.new("RGB", (1600, 1200), (90, 140, 90)).save(buf, "JPEG")
data = buf.getvalue()
pid = str(uuid.uuid4())
bad = c.put(f"/api/e/{vid}/photo/{pid}?tab=4&ref={mid}", content=data,
            headers={**H, "Content-Type": "image/jpeg", "X-Sha256": "0" * 64})
print("falsche Prüfsumme →", bad.status_code)
ok = c.put(f"/api/e/{vid}/photo/{pid}?tab=4&ref={mid}", content=data,
           headers={**H, "Content-Type": "image/jpeg", "X-Sha256": hashlib.sha256(data).hexdigest()})
dup = c.put(f"/api/e/{vid}/photo/{pid}?tab=4&ref={mid}", content=data, headers={**H, "Content-Type": "image/jpeg"})
print("Foto →", ok.status_code, "| Wiederholung (Outbox-Retry) →", dup.json())
early = c.post(f"/api/e/{vid}/finalize", json={"truth": True})
print("Abschluss vor 4/4 →", early.status_code, early.json()["problems"][:2])
for t in range(1, 5):
    c.put(f"/api/e/{vid}/confirm/{t}", headers=H).raise_for_status()
fin = c.post(f"/api/e/{vid}/finalize", json={"truth": True})
print("Abschluss →", fin.json())
c.post(f"/e/{vid}/ende")
mail = admin_client(B).get("/admin/mails").text
m = re.search(r"Vertragsrahmen:.*?WEITERBERECHENBAR AN KUNDiNNEN: (\d+) Min\.", mail, re.S)
print("Mail-Auszug:", re.sub(r"\s+", " ", m.group(0)) if m else "nicht gefunden")
