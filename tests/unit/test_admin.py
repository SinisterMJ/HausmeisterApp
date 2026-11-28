"""Verwaltungsbereich: Zugriffsregeln (admin_allowed, can_manage) und ein Rundgang durch die Admin-Routen.

Für die HTTP-Tests wird nur das Auflösen des Session-Cookies ersetzt (main._resolve_user). Middleware,
Rechteprüfung, Routen und Templates laufen wie im Betrieb."""
import pytest
from fastapi.testclient import TestClient

from hm import auth, main
from hm.admin import admin_allowed, can_manage
from hm.models import Meter, Property, Segment, Staff, Task, Visit, new_id, utcnow
from hm.web import User


def office(*perms, id=20):
    return User(id, "Olga Leitung", "Olga.Leitung", False, False, "", True, frozenset(perms))


ADMIN = User(1, "Admin", "admin", True, False, "")
PERSONAL_ADMIN = User(2, "Gabi Chefin", "Gabi.Chefin", True, False, "")
WORKER = User(10, "Alex Beispiel", "Alex.Beispiel", False, False, "")


# ---------------------------------------------------------------- admin_allowed

@pytest.mark.parametrize("path,method", [("/admin", "GET"), ("/admin/staff", "POST"), ("/admin/backup", "POST"),
                                         ("/admin/l/new", "POST"), ("/admin/e/x/abort", "POST")])
def test_admin_may_do_everything(path, method):
    assert admin_allowed(ADMIN, path, method)


def test_worker_has_no_admin_access():
    assert not admin_allowed(WORKER, "/admin", "GET")


# (Pfad, Methode, Rechte der Objektleitung, erlaubt?)
OFFICE_CASES = [
    ("/admin", "GET", (), True),
    ("/admin/l/1", "GET", (), False),
    ("/admin/e/abc", "GET", (), False),
    # Berichte
    ("/admin/e/abc", "GET", ("reports",), True),
    ("/admin/mails", "GET", ("reports",), True),
    ("/admin/pdf/x.pdf", "GET", ("reports",), True),
    ("/admin/csv", "GET", ("reports",), True),
    ("/admin/csv/x.csv", "GET", ("reports",), True),
    ("/admin/e/abc/abort", "POST", ("reports",), False),          # Abbrechen: nur Admin
    ("/admin/e/abc/upload-retry", "POST", ("reports",), False),
    # Aufgaben & Bereiche
    ("/admin/l/1", "GET", ("tasks",), True),
    ("/admin/l/1", "POST", ("tasks", "meters", "reports", "delete"), False),   # Stammdaten: nur Admin
    ("/admin/l/1/task", "POST", ("tasks",), True),
    ("/admin/task/5", "GET", ("tasks",), True),
    ("/admin/task/5", "POST", ("tasks",), True),
    ("/admin/l/1/segment", "POST", ("tasks",), True),
    ("/admin/segment/2", "POST", ("tasks",), True),
    ("/admin/task/5", "POST", ("meters",), False),
    ("/admin/l/1/meter", "POST", ("tasks",), False),
    # Zähler
    ("/admin/l/1", "GET", ("meters",), True),
    ("/admin/l/1/meter", "POST", ("meters",), True),
    ("/admin/meter/3", "POST", ("meters",), True),
    # nie für die Objektleitung
    ("/admin/staff", "POST", ("tasks", "meters", "reports", "delete"), False),
    ("/admin/staff/3/role", "POST", ("tasks", "meters", "reports", "delete"), False),
    ("/admin/backup", "POST", ("tasks", "meters", "reports", "delete"), False),
    ("/admin/l/new", "GET", ("tasks", "meters", "reports", "delete"), False),
    ("/admin/l/1/qr", "GET", ("tasks", "meters", "reports", "delete"), False),
    ("/admin/l/1/task/../../staff", "POST", ("tasks",), False),
]


@pytest.mark.parametrize("path,method,perms,allowed", OFFICE_CASES)
def test_office_permissions(path, method, perms, allowed):
    assert admin_allowed(office(*perms), path, method) is allowed


# ---------------------------------------------------------------- can_manage

def staff(id, username, is_admin=False, is_office=False):
    return Staff(id=id, name=username, username=username, is_admin=is_admin, is_office=is_office)


def test_can_manage_rules():
    worker, boss, generic = staff(10, "Alex.Beispiel"), staff(2, "Gabi.Chefin", is_admin=True), staff(1, "admin", True)
    other_boss = User(3, "Max Chef", "Max.Chef", True, False, "")
    assert can_manage(ADMIN, worker) and can_manage(PERSONAL_ADMIN, worker)
    assert can_manage(ADMIN, boss)                    # persönliche Admin-Konten verwaltet nur „admin“
    assert not can_manage(other_boss, boss)
    assert not can_manage(ADMIN, generic)             # „admin“ ist unantastbar
    assert not can_manage(PERSONAL_ADMIN, boss)       # sich selbst nicht
    assert not can_manage(office("tasks", "meters", "reports", "delete"), worker)
    assert not can_manage(ADMIN, None)


# ---------------------------------------------------------------- HTTP-Rundgang

@pytest.fixture
def client(db, monkeypatch):
    users = {"admin": ADMIN, "worker": WORKER, "office": office("tasks", "meters", "reports"),
             "office-del": office("tasks", "delete"), "office-none": office()}
    monkeypatch.setattr(main, "_resolve_user", users.get)
    c = TestClient(main.app, follow_redirects=False)   # ohne „with“: kein Startup (keine Hintergrund-Jobs)

    def as_(who):
        c.cookies.set(auth.COOKIE, who)
        return c
    c.as_ = as_
    return c


def make_property(db) -> Property:
    p = Property(name="Musterstraße 12", address="Musterstraße 12, 86899 Musterstadt")
    db.add(p)
    db.flush()
    seg = Segment(property_id=p.id, name="Haus A", sort=1)
    db.add(seg)
    db.flush()
    db.add(Task(property_id=p.id, segment_id=seg.id, title="Treppenhaus wischen", sort=1, rec_kind="weeks",
                rec_interval=1, start_date=utcnow().date(), created_on=utcnow().date()))
    db.add(Meter(property_id=p.id, name="Wasser", number="23-445566", sort=1))
    db.commit()
    return p


def test_anonymous_is_sent_to_login(client):
    r = client.get("/admin")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fadmin"


def test_worker_is_sent_home(client):
    r = client.as_("worker").get("/admin")
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_backoffice_does_not_start_visits(client):
    r = client.as_("admin").get("/")
    assert r.status_code == 303 and r.headers["location"] == "/admin"


@pytest.mark.parametrize("path", ["/admin", "/admin/l/new", "/admin/l/{pid}", "/admin/l/{pid}/qr",
                                  "/admin/task/{tid}", "/admin/mails", "/admin/csv", "/admin/e/{vid}"])
def test_admin_pages_render(client, db, path):
    p = make_property(db)
    v = Visit(id=new_id(), property_id=p.id, staff_name="Alex Beispiel", status="open")
    db.add(v)
    db.commit()
    r = client.as_("admin").get(path.format(pid=p.id, tid=p.tasks[0].id, vid=v.id))
    assert r.status_code == 200, r.text[:500]
    assert "text/html" in r.headers["content-type"]


def test_task_edit_page_is_prefilled(client, db):
    """Die Aufgabe heißt im Template „task“: „t“ ist die Übersetzungsfunktion (früher HTTP 500)."""
    p = make_property(db)
    r = client.as_("admin").get(f"/admin/task/{p.tasks[0].id}")
    assert r.status_code == 200
    assert 'value="Treppenhaus wischen"' in r.text and 'action="/admin/task/' in r.text


def test_qr_png(client, db):
    p = make_property(db)
    r = client.as_("admin").get(f"/admin/l/{p.id}/qr.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"


def test_admin_creates_property_with_segment_task_and_meter(client, db):
    c = client.as_("admin")
    r = c.post("/admin/l/new", data={"name": "Neue Straße 1", "address": "", "free_mode": "per_visit",
                                     "free_minutes": "15", "active": "on"})
    assert r.status_code == 303
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    assert c.post(f"/admin/l/{pid}/segment", data={"name": "Keller"}).status_code == 303
    seg = db.query(Segment).filter_by(property_id=pid).one()
    assert c.post(f"/admin/l/{pid}/task", data={"title": "Licht prüfen", "segment_id": str(seg.id),
                                                "recurrence": "months:3", "start_date": "2026-11-02",
                                                "season_from": "0", "season_to": "0"}).status_code == 303
    assert c.post(f"/admin/l/{pid}/meter", data={"name": "Strom", "number": "1ESY"}).status_code == 303
    db.expire_all()
    p = db.get(Property, pid)
    assert (p.free_mode, p.free_minutes, p.active) == ("per_visit", 15, True)
    (t,) = p.tasks
    assert (t.title, t.rec_kind, t.rec_interval, t.segment_id, t.season_from) == ("Licht prüfen", "months", 3, seg.id, None)
    assert [m.name for m in p.meters] == ["Strom"]


def test_admin_aborts_open_visit(client, db):
    p = make_property(db)
    v = Visit(id=new_id(), property_id=p.id, staff_name="Alex Beispiel", status="open")
    db.add(v)
    db.commit()
    assert client.as_("admin").post(f"/admin/e/{v.id}/abort").status_code == 303
    db.expire_all()
    assert db.get(Visit, v.id).status == "aborted"


def test_office_edits_task_but_not_property(client, db):
    p = make_property(db)
    t = p.tasks[0]
    c = client.as_("office")
    assert c.post(f"/admin/task/{t.id}", data={"title": "Treppenhaus feucht wischen",
                                               "recurrence": "weeks:2"}).status_code == 303
    db.expire_all()
    assert (db.get(Task, t.id).title, db.get(Task, t.id).rec_interval) == ("Treppenhaus feucht wischen", 2)
    assert c.post(f"/admin/l/{p.id}", data={"name": "Umbenannt"}).status_code == 403
    assert c.get("/admin/l/new").status_code == 403
    db.expire_all()
    assert db.get(Property, p.id).name == "Musterstraße 12"


def test_office_without_delete_right_cannot_delete(client, db):
    p = make_property(db)
    t = p.tasks[0]
    assert client.as_("office").post(f"/admin/task/{t.id}", data={"action": "delete"}).status_code == 403
    db.expire_all()
    assert db.get(Task, t.id) is not None


def test_office_with_delete_right_deletes_unused_task(client, db):
    p = make_property(db)
    tid = p.tasks[0].id
    assert client.as_("office-del").post(f"/admin/task/{tid}", data={"action": "delete"}).status_code == 303
    db.expire_all()
    assert db.get(Task, tid) is None


def test_office_without_rights_sees_only_overview(client, db):
    p = make_property(db)
    c = client.as_("office-none")
    assert c.get("/admin").status_code == 200
    assert c.get(f"/admin/l/{p.id}").status_code == 403
