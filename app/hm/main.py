"""Hausmeister-App – Einsatz-Dokumentation (Prototyp).

Start: uvicorn hm.main:root

Hier: App, Zugangsschutz (Middleware), Anmeldung/Profil und der MitarbeiterInnen-Bereich mit Einsatz-API.
Der Verwaltungsbereich (/admin) steht in admin.py, gemeinsame Helfer in web.py.
"""
from __future__ import annotations

import io
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from . import admin, auth, backup, config, i18n, icons, photos, services, util
from .mailer import send_mail
from .models import (MaterialEntry, Message, Meter, MeterReading, Photo, Property, SessionLocal, Segment, Staff,
                     Task, TaskResult, Visit, WinterEntry, init_db, utcnow)
from .schedule import week_bounds
from .web import (APP_DIR, ASSET_V, STATIC_DIR, User, env, err, get_db, get_visit, lang_of, redir, render)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("hm")


@asynccontextmanager
async def lifespan(_app):
    on_startup()
    yield


app = FastAPI(title="Hausmeister-App", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=None if config.BASE_PATH else lifespan)


@app.get("/static/v/{ver}/{path:path}")
def static_versioned(ver: str, path: str):
    """Statische Dateien unter versioniertem Pfad (/static/v/<hash>/pwa.js). Neue Version = neue Adresse,
    damit weder Browser- noch Service-Worker-Cache nach einem Update alte Skripte unterschieben."""
    if icon := icons.get(path):  # Icons in der Markenfarbe
        return Response(icon[0], media_type=icon[1], headers={
            "Cache-Control": "public, max-age=31536000, immutable" if ver == ASSET_V else "no-cache"})
    f = (STATIC_DIR / path).resolve()
    if not f.is_file() or not f.is_relative_to(STATIC_DIR.resolve()) or f.name == "sw.js":
        raise HTTPException(404)
    cache = "public, max-age=31536000, immutable" if ver == ASSET_V else "no-cache"
    return FileResponse(f, headers={"Cache-Control": cache})


def _icon_route(name: str):
    def handler():
        body, media = icons.get(name)
        return Response(body, media_type=media, headers={"Cache-Control": "no-cache"})
    return handler


for _name in icons.FILES:  # unversionierte Icon-Adressen (ältere Manifeste, Lesezeichen) ebenfalls in Markenfarbe
    app.add_api_route(f"/static/{_name}", _icon_route(_name), methods=["GET"], include_in_schema=False)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------- Zugangsschutz (Anmeldung)

COOKIE_PATH = config.BASE_PATH or "/"
# ohne Anmeldung erreichbar: Dateien, Login, Offline-Hülle (enthält keine Daten – die kommen vom Gerät)
PUBLIC_PATHS = {"/sw.js", "/manifest.webmanifest", "/healthz", "/login", "/offline/einsatz"}
MUST_CHANGE_OK = {"/passwort", "/logout"}
WORKER_ONLY = ("/l/", "/e/", "/api/")   # Admin-Konto startet keine Einsätze


def _resolve_user(token: str) -> User | None:
    with SessionLocal() as db:
        s = auth.session_staff(db, token)
        if not s:
            return None
        return User(s.id, s.name, s.username or "", s.is_admin, s.must_change_pw, s.photo,
                    s.is_office, auth.parse_perms(s.perms) if s.is_office else frozenset())


def _safe_next(nxt: str | None) -> str:
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else "/"


@app.middleware("http")
async def auth_mw(request: Request, call_next):
    path = request.url.path
    if config.BASE_PATH and path.startswith(config.BASE_PATH):
        path = path[len(config.BASE_PATH):] or "/"
    token = request.cookies.get(auth.COOKIE)
    user = await run_in_threadpool(_resolve_user, token) if token else None
    request.state.user = user
    if path.startswith("/static/") or path in PUBLIC_PATHS:
        return await call_next(request)
    api = path.startswith("/api/")
    lang = i18n.request_lang(request)
    if not user:
        if api:   # Outbox hält die Übertragung zurück und versucht es nach dem Anmelden erneut
            return JSONResponse({"detail": i18n.text(lang, "err.login_required")}, 401)
        nxt = path + (f"?{request.url.query}" if request.url.query else "")
        return redir("/login" + ("" if nxt == "/" else "?next=" + quote(nxt, safe="")))
    if user.must_change_pw and path not in MUST_CHANGE_OK:
        if api:
            return JSONResponse({"detail": i18n.text(lang, "err.password_change_required")}, 401)
        return redir("/passwort")
    if path.startswith("/admin") and not admin.admin_allowed(user, path, request.method):
        if not user.backoffice:
            return redir("/")
        return HTMLResponse(env.get_template("message.html").render(
            **i18n.context("de"), admin=True, user=user, title="Keine Berechtigung", back="/admin",
            text="Für diese Funktion fehlt die Berechtigung. Bitte beim Admin melden."), status_code=403)
    if user.backoffice and (path == "/" or path.startswith(WORKER_ONLY)):
        return JSONResponse({"detail": "Verwaltungskonto"}, 403) if api else redir("/admin")
    return await call_next(request)


# ---------------------------------------------------------------- Start & Demo-Daten

def on_startup() -> None:
    config.ensure_dirs()
    init_db()
    with SessionLocal() as db:
        if config.SEED_DEMO and not db.scalar(select(func.count(Property.id))):
            seed_demo(db)
        auth.ensure_accounts(db)
    log.info("Ablage: %s | SMTP: %s", "Nextcloud" if config.nextcloud_enabled() else "nur lokal",
             "an" if config.smtp_enabled() else "aus (nur Log)")
    if config.nextcloud_enabled():
        services.start_upload_worker()
        backup.start_worker()


DEMO_PASSWORD = "demo1234"


def seed_demo(db) -> None:
    from PIL import Image, ImageDraw

    today = util.today_local()
    monday, _ = week_bounds(today)
    # Demo-Konten: Alex.Beispiel / Kim.Muster, Startpasswort DEMO_PASSWORD (muss beim 1. Login geändert werden)
    db.add_all([Staff(name=n, username=n.replace(" ", "."), password_hash=auth.hash_password(DEMO_PASSWORD))
                for n in ("Alex Beispiel", "Kim Muster")])
    p = Property(name="Musterstraße 12", address="Musterstraße 12, 86899 Musterstadt",
                 free_mode="per_month", free_minutes=30)
    db.add(p)
    db.flush()
    segs = {n: Segment(property_id=p.id, name=n, sort=i) for i, n in
            enumerate(["Haus A", "Haus B", "Tiefgarage", "Außenanlage"])}
    db.add_all(segs.values())
    db.flush()
    T = lambda **kw: Task(property_id=p.id, created_on=today, **kw)  # noqa: E731
    db.add_all([
        T(title="Treppenhaus wischen", segment_id=segs["Haus A"].id, sort=1, rec_kind="weeks",
          rec_interval=1, start_date=monday),
        T(title="Lichtcheck Treppenhaus", segment_id=segs["Haus A"].id, sort=2, rec_kind="weeks",
          rec_interval=1, start_date=monday, description="Alle Etagen, Defekte im Reiter 4 erfassen"),
        T(title="Heizungskeller Sichtkontrolle", segment_id=segs["Haus B"].id, sort=3, rec_kind="weeks",
          rec_interval=2, start_date=monday, photo_required=True, description="Druckanzeige fotografieren"),
        T(title="Kehrrunde Tiefgarage", segment_id=segs["Tiefgarage"].id, sort=4, rec_kind="months",
          rec_interval=1, start_date=today),
        T(title="Biomülltonne reinigen", segment_id=segs["Außenanlage"].id, sort=5, rec_kind="weeks",
          rec_interval=2, start_date=monday, season_from=4, season_to=10),
        T(title="Briefkastenanlage reinigen", segment_id=segs["Haus B"].id, sort=6, rec_kind="weeks",
          rec_interval=1, start_date=monday - timedelta(days=21)),
        T(title="Wand im Kellerabgang streichen", segment_id=segs["Haus A"].id, sort=7, rec_kind="once",
          rec_interval=0, start_date=monday - timedelta(days=5)),
    ])
    # eine Aufgabe „schon länger angelegt“ → Übertrag aus der Vorwoche sichtbar
    db.flush()
    t = db.scalar(select(Task).where(Task.title == "Briefkastenanlage reinigen"))
    t.created_on = today - timedelta(days=30)
    db.add_all([Meter(property_id=p.id, name="Allgemeinstrom Treppenhaus Nord", number="1ESY1160012345", sort=1),
                Meter(property_id=p.id, name="Wasser Hauptzähler Keller", number="23-445566", sort=2)])
    # Platzhalter-Titelbild
    img = Image.new("RGB", (1200, 600), (214, 226, 233))
    d = ImageDraw.Draw(img)
    d.rectangle([250, 180, 950, 600], fill=(176, 141, 112))
    d.polygon([(220, 190), (600, 40), (980, 190)], fill=(120, 72, 52))
    for r in range(3):
        for c in range(5):
            x, y = 300 + c * 130, 230 + r * 110
            d.rectangle([x, y, x + 70, y + 70], fill=(236, 240, 242))
    d.rectangle([560, 480, 640, 600], fill=(80, 60, 45))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    p.title_image = photos.store_title(p.id, buf.getvalue())
    db.commit()
    log.info("Demo-Daten angelegt")


@app.get("/healthz")
def healthz():
    return {"ok": True, "base_path": config.BASE_PATH}


@app.get("/sw.js")
def service_worker():
    # Version einsetzen: neuer Hash → neuer Service Worker mit eigenem Cache
    js = (STATIC_DIR / "sw.js").read_text("utf-8").replace("__ASSET_V__", ASSET_V)
    return Response(js, media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    data = json.loads((APP_DIR / "static" / "manifest.webmanifest").read_text("utf-8"))
    data["name"] = config.APP_TITLE
    data["theme_color"] = config.BRAND_COLOR
    for icon in data.get("icons", []):  # versionierte Adresse → neue Farbe = neue Icons auf dem Handy
        icon["src"] = icon["src"].replace("static/", f"static/v/{ASSET_V}/", 1)
    return Response(json.dumps(data, ensure_ascii=False), media_type="application/manifest+json")


# ---------------------------------------------------------------- Anmelden, Passwort, Profil

def current_staff(request: Request, db) -> Staff | None:
    user = request.state.user
    return db.get(Staff, user.id) if user else None


def _home(user) -> str:
    return "/admin" if user.is_admin or user.is_office else "/"


def _set_session_cookie(request: Request, resp: Response, token: str) -> None:
    resp.set_cookie(auth.COOKIE, token, max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                    secure=request.url.scheme == "https", path=COOKIE_PATH)
    for old in ("hm_staff", "hm_staff_name"):   # Cookies der früheren Namensauswahl
        resp.delete_cookie(old, path=COOKIE_PATH)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = ""):
    if request.state.user:
        return redir(_safe_next(next) if next else _home(request.state.user))
    return render("login.html", request, next_url=_safe_next(next) if next else "", error=None, username="")


@app.post("/login", response_class=HTMLResponse)
def login_submit(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form(""),
                 db=Depends(get_db)):
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    staff = None if auth.locked(username, ip) else auth.login(db, username, password, ip)
    if not staff:
        key = "login.locked" if auth.locked(username, ip) else "login.failed"
        log.info("Login fehlgeschlagen: %r von %s", username[:80], ip)
        return render("login.html", request, status_code=401, next_url=_safe_next(next) if next else "",
                      error=key, username=username)
    token = auth.create_session(db, staff)
    log.info("Login: %s", staff.username)
    nxt = _safe_next(next) if next else ""
    target = ("/passwort" + (f"?next={quote(nxt, safe='')}" if nxt else "")) if staff.must_change_pw else (
        _safe_next(next) if next and ((staff.is_admin or staff.is_office) == _safe_next(next).startswith("/admin")) else _home(staff))
    resp = redir(target)
    _set_session_cookie(request, resp, token)
    return resp


@app.get("/logout", response_class=HTMLResponse)
def logout_page(request: Request):
    """Vor dem Abmelden prüft die Seite, ob auf dem Gerät noch Daten auf die Übertragung warten."""
    return render("logout.html", request, admin=request.state.user.backoffice)


@app.post("/logout")
def logout(request: Request, db=Depends(get_db)):
    auth.end_session(db, request.cookies.get(auth.COOKIE))
    resp = redir("/login")
    resp.delete_cookie(auth.COOKIE, path=COOKIE_PATH)
    return resp


def _env_admin_page(request: Request) -> HTMLResponse:
    return render("message.html", request, admin=True, title="Passwort von „admin“", back="/admin",
                  text="Das Passwort des Kontos „admin“ wird ausschließlich über ADMIN_PASSWORD in der .env festgelegt\n"
                       "(Container danach neu starten). In der App lässt es sich nicht ändern.")


@app.get("/passwort", response_class=HTMLResponse)
def password_page(request: Request, next: str = ""):
    u = request.state.user
    if u.username.lower() == auth.ADMIN_USER:
        return _env_admin_page(request)
    return render("password.html", request, admin=u.backoffice, first=u.must_change_pw, error=None,
                  next_url=_safe_next(next) if next else "")


@app.post("/passwort", response_class=HTMLResponse)
def password_submit(request: Request, current: str = Form(""), new: str = Form(""), confirm: str = Form(""),
                    next: str = Form(""), db=Depends(get_db)):
    u = request.state.user
    if u.username.lower() == auth.ADMIN_USER:
        return _env_admin_page(request)
    staff = db.get(Staff, u.id)
    error = None
    # beim Pflichtwechsel wurde das (Start-)Passwort gerade eingegeben – keine zweite Abfrage
    if not u.must_change_pw and not auth.verify_password(current, staff.password_hash):
        error = "pw.wrong_current"
    elif new != confirm:
        error = "pw.mismatch"
    elif auth.verify_password(new, staff.password_hash):
        error = "pw.same_as_old"
    else:
        error = auth.password_problem(new)
    if error:
        return render("password.html", request, status_code=400, admin=u.backoffice, first=u.must_change_pw,
                      error=error, next_url=_safe_next(next) if next else "")
    auth.set_password(db, staff, new, must_change=False)
    auth.end_other_sessions(db, staff.id, keep_token=request.cookies.get(auth.COOKIE))
    log.info("Passwort geändert: %s", staff.username)
    if u.must_change_pw:   # erster Login: dorthin, wohin es eigentlich gehen sollte (z. B. QR-Code)
        return redir(_safe_next(next) if next and not u.backoffice else _home(u))
    return redir("/admin?pw=1" if u.backoffice else "/profil?ok=pw")


@app.get("/profil", response_class=HTMLResponse)
def profile_page(request: Request, ok: str = ""):
    u = request.state.user
    return render("profile.html", request, admin=u.backoffice, ok=ok, error=None)


@app.post("/profil/foto", response_class=HTMLResponse)
async def profile_photo(request: Request, photo: UploadFile = File(...), db=Depends(get_db)):
    u = request.state.user
    data = await photo.read()
    try:
        if not data or len(data) > config.PHOTO_MAX_BYTES:
            raise ValueError("Größe")
        name = photos.store_staff(u.id, data)
    except Exception:  # noqa: BLE001
        return render("profile.html", request, status_code=400, admin=u.backoffice, ok="", error="err.photo_invalid")
    staff = db.get(Staff, u.id)
    photos.delete_staff(staff.photo)
    staff.photo = name
    db.commit()
    return redir("/profil?ok=photo")


@app.post("/profil/foto/loeschen")
def profile_photo_delete(request: Request, db=Depends(get_db)):
    staff = db.get(Staff, request.state.user.id)
    photos.delete_staff(staff.photo)
    staff.photo = ""
    db.commit()
    return redir("/profil?ok=photo_deleted")


@app.get("/staff-photo/{sid}")
def staff_photo(sid: int, db=Depends(get_db)):
    s = db.get(Staff, sid)
    path = config.STAFF_DIR / s.photo if s and s.photo else None
    if not path or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# ---------------------------------------------------------------- MitarbeiterInnen-Bereich

@app.get("/", response_class=HTMLResponse)
def start(request: Request, db=Depends(get_db)):
    staff = current_staff(request, db)
    props = db.scalars(select(Property).where(Property.active).order_by(Property.name)).all()
    open_visits = db.scalars(select(Visit).where(Visit.staff_id == staff.id, Visit.status.in_(["open", "locked"]))
                             .order_by(Visit.started_at.desc())).all()
    return render("start.html", request, staff=staff, props=props, open_visits=open_visits)


def _inactive_page(request: Request, p: Property) -> HTMLResponse:
    """Deaktivierte Liegenschaft (z. B. alter QR-Aushang): kein neuer Einsatz. 404, damit der
    Service Worker eine früher gespeicherte Fassung der Seite verwirft."""
    return render("message.html", request, status_code=404, title=p.name,
                  text=i18n.text(lang_of(request), "err.property_inactive"))


@app.get("/l/{pid}", response_class=HTMLResponse)
def property_page(pid: int, request: Request, db=Depends(get_db)):
    p = db.get(Property, pid)
    if not p:
        raise err(request, 404, "property_not_found")
    staff = current_staff(request, db)
    open_visit = db.scalar(select(Visit).where(Visit.property_id == pid, Visit.staff_id == staff.id,
                                               Visit.status.in_(["open", "locked"])))
    if not p.active and not open_visit:   # ein schon laufender Einsatz bleibt erreichbar
        return _inactive_page(request, p)
    due = services.compute_due(db, p)
    tasks = {t.id: t for t in p.tasks}
    preview = [(tasks[d.task_id], d) for d in due]
    offline = services.offline_template(db, p, lang_of(request))
    offline["staff"] = {"id": staff.id, "name": staff.name}
    return render("property.html", request, p=p, staff=staff, open_visit=open_visit, preview=preview,
                  free_text=util.free_text(p, lang_of(request)), kw=util.today_local().isocalendar().week,
                  offline_json=json.dumps(offline, ensure_ascii=False).replace("</", "<\\/"))


@app.post("/l/{pid}/start")
def start_visit(pid: int, request: Request, db=Depends(get_db)):
    p = db.get(Property, pid)
    staff = current_staff(request, db)
    if not p or not staff:
        return redir(f"/l/{pid}")
    existing = db.scalar(select(Visit).where(Visit.property_id == pid, Visit.staff_id == staff.id,
                                             Visit.status == "open"))
    if not existing and not p.active:
        return _inactive_page(request, p)
    v = existing or services.start_visit(db, p, staff.id, staff.name)
    return redir(f"/e/{v.id}")


UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@app.put("/api/l/{pid}/start/{vid}")
async def api_start_visit(pid: int, vid: str, request: Request, db=Depends(get_db)):
    """Offline gestarteter Einsatz (Outbox): ID, Startzeit und Aufgabenliste kommen vom Gerät."""
    if not UUID_RE.match(vid):
        raise err(request, 400, "invalid_visit_id")
    existing = db.get(Visit, vid)
    if existing:
        if existing.property_id != pid:
            raise err(request, 400, "visit_other_property")
        return {"ok": True, "duplicate": True}
    p = db.get(Property, pid)
    if not p:
        raise err(request, 400, "property_unknown")
    b = await request.json()
    staff = current_staff(request, db)   # immer das angemeldete Konto – nie eine ID vom Gerät
    if not staff:
        raise err(request, 400, "staff_unknown")
    ct = ctime(request)
    started = services.plausible_client_time(util.parse_client_time(str(b.get("started_at") or "")) or ct)
    v = services.start_visit(db, p, staff.id, staff.name, visit_id=vid, started_at=started,
                             client_due=b.get("tasks") or [], client_time=ct)
    if not p.active:   # vor Ort schon erledigt – annehmen statt die Outbox festzufahren, aber vermerken
        services.audit(db, v, "hinweis", "Liegenschaft war bei der Übertragung deaktiviert", ct, commit=True)
    return {"ok": True}


@app.get("/offline/einsatz", response_class=HTMLResponse)
def offline_visit_shell(request: Request):
    """Hülle der Einsatz-Seite für offline gestartete Einsätze – der Service Worker liefert sie für
    /e/<id> aus, solange der Server den Einsatz noch nicht kennt. Der Zustand kommt aus IndexedDB."""
    return render("visit.html", request, v=None, p=None, state_json="null")


@app.get("/e/{vid}", response_class=HTMLResponse)
def visit_page(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid, request)
    if v.status in ("locked", "done"):
        return redir(f"/e/{vid}/fertig")
    if v.status == "aborted":
        lang = lang_of(request)
        return render("message.html", request, title=i18n.text(lang, "msg.aborted_title"),
                      text=i18n.text(lang, "msg.aborted_text"))
    state = services.visit_state(db, v, lang_of(request))
    return render("visit.html", request, v=v, p=v.property, state_json=json.dumps(state, ensure_ascii=False).replace("</", "<\\/"))


@app.get("/api/e/{vid}/state")
def visit_state(vid: str, request: Request, db=Depends(get_db)):
    return services.visit_state(db, get_visit(db, vid, request), lang_of(request))


@app.get("/e/{vid}/abschluss", response_class=HTMLResponse)
def summary_page(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid, request)
    if v.status != "open":
        return redir(f"/e/{vid}/fertig")
    s = services.summary(db, v)
    lang = lang_of(request)
    return render("summary.html", request, **s, problems=services.blockers(db, v, s, lang),
                  free_text=util.free_text(v.property, lang),
                  tab_at=[getattr(v, f"tab{i}_at") for i in range(1, 5)])


@app.post("/api/e/{vid}/finalize")
async def finalize(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid, request)
    body = await request.json()
    if not body.get("truth"):
        return JSONResponse({"ok": False, "problems": [i18n.text(lang_of(request), "err.truth")]}, 400)
    res = services.finalize(db, v, ctime(request), offline=bool(body.get("offline")), lang=lang_of(request))
    return JSONResponse(res, 200 if res.get("ok") else 400)


@app.post("/api/e/{vid}/end")
def api_end_visit(vid: str, request: Request, db=Depends(get_db)):
    """Einsatz beenden über die Outbox – die Endzeit ist die (plausible) Gerätezeit des Klicks."""
    v = get_visit(db, vid, request)
    if v.status == "done":
        return {"ok": True, "already": True}
    if v.status != "locked":
        raise err(request, 409, "no_protocol")
    ct = ctime(request)
    services.end_visit(db, v, services.plausible_client_time(ct, not_before=v.started_at), ct)
    return {"ok": True}


@app.get("/e/{vid}/fertig", response_class=HTMLResponse)
def done_page(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid, request)
    if v.status == "open":
        return redir(f"/e/{vid}")
    return render("done.html", request, v=v, p=v.property)


@app.post("/e/{vid}/ende")
def end_visit(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid, request)
    services.end_visit(db, v)
    return redir(f"/e/{vid}/fertig")


@app.get("/photo/{vid}/{phid}")
def get_photo(vid: str, phid: str, request: Request, variant: str = "", db=Depends(get_db)):
    get_visit(db, vid, request)   # nur eigene Einsätze (Admin: alle)
    path = photos.path(vid, phid, variant)
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/title/{pid}")
def title_image(pid: int, db=Depends(get_db)):
    p = db.get(Property, pid)
    if not p or not p.title_image or not (config.TITLE_DIR / p.title_image).is_file():
        raise HTTPException(404)
    return FileResponse(config.TITLE_DIR / p.title_image, media_type="image/jpeg")


# ---------------------------------------------------------------- Einsatz-API (idempotent, Outbox-tauglich)

def open_visit(db, vid: str, request: Request) -> Visit:
    v = get_visit(db, vid, request)
    if v.status != "open":
        raise err(request, 409, "locked")
    return v


def ctime(request: Request) -> datetime | None:
    return util.parse_client_time(request.headers.get("x-client-time"))


@app.put("/api/e/{vid}/task/{tid}")
async def api_task(vid: str, tid: int, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    b = await request.json()
    snap = {s["task_id"]: s for s in json.loads(v.due_snapshot)}
    if tid not in snap:
        raise err(request, 400, "task_not_in_visit")
    status = b.get("status")
    r = db.scalar(select(TaskResult).where(TaskResult.visit_id == vid, TaskResult.task_id == tid))
    if status not in ("done", "not_done"):
        if r:
            db.delete(r)
        services.audit(db, v, "aufgabe_zurueckgesetzt", f"task={tid}", ctime(request), commit=True)
        return {"ok": True}
    if status == "not_done" and not (b.get("reason") or "").strip():
        raise err(request, 400, "reason_missing")
    if not r:
        r = TaskResult(visit_id=vid, task_id=tid, occurrence=date.fromisoformat(snap[tid]["occurrence"]),
                       carried_over=snap[tid]["carried_over"], status=status)
        db.add(r)
    r.status, r.reason = status, (b.get("reason") or "").strip() if status == "not_done" else ""
    r.recorded_at, r.client_time = utcnow(), ctime(request)
    services.audit(db, v, "aufgabe", f"task={tid} status={status}", ctime(request), commit=True)
    return {"ok": True}


async def _upsert(db, model, vid: str, eid: str, request: Request, fields: dict):
    obj = db.get(model, eid)
    if obj and obj.visit_id != vid:
        raise HTTPException(400)
    if not obj:
        obj = model(id=eid, visit_id=vid)
        db.add(obj)
    for k, val in fields.items():
        setattr(obj, k, val)
    obj.client_time = ctime(request)
    return obj


@app.put("/api/e/{vid}/winter/{eid}")
async def api_winter(vid: str, eid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    b = await request.json()
    acts = [a for a in b.get("activities", []) if a in services.WINTER_ACTIVITIES]
    await _upsert(db, WinterEntry, vid, eid, request, {"activities": " | ".join(acts), "note": b.get("note", "")})
    services.audit(db, v, "winterdienst", f"{eid}: {', '.join(acts)}", ctime(request), commit=True)
    return {"ok": True}


@app.put("/api/e/{vid}/reading/{eid}")
async def api_reading(vid: str, eid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    b = await request.json()
    meter = db.get(Meter, int(b.get("meter_id") or 0))
    if not meter or meter.property_id != v.property_id:
        raise err(request, 400, "meter_unknown")
    await _upsert(db, MeterReading, vid, eid, request, {"meter_id": meter.id, "value": str(b.get("value", ""))[:50]})
    services.audit(db, v, "zaehlerstand", f"{meter.name}: {b.get('value', '')}", ctime(request), commit=True)
    return {"ok": True}


@app.put("/api/e/{vid}/meter-comment")
async def api_meter_comment(vid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    v.meter_comment = (await request.json()).get("text", "")
    services.audit(db, v, "zaehler_kommentar", v.meter_comment[:200], ctime(request), commit=True)
    return {"ok": True}


@app.put("/api/e/{vid}/material/{eid}")
async def api_material(vid: str, eid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    b = await request.json()
    try:
        minutes = max(0, int(b.get("repair_minutes") or 0))
    except ValueError:
        raise err(request, 400, "minutes_invalid") from None
    await _upsert(db, MaterialEntry, vid, eid, request, {
        "material": b.get("material", "")[:200], "quantity": b.get("quantity", "")[:100],
        "repair_minutes": minutes, "repair_description": b.get("repair_description", "")})
    services.audit(db, v, "material", f"{b.get('material', '')} / {minutes} Min.", ctime(request), commit=True)
    return {"ok": True}


ENTRY_MODELS = {"winter": WinterEntry, "reading": MeterReading, "material": MaterialEntry}


@app.delete("/api/e/{vid}/{kind}/{eid}")
def api_delete_entry(vid: str, kind: str, eid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    model = ENTRY_MODELS.get(kind)
    if not model:
        raise HTTPException(404)
    obj = db.get(model, eid)
    if obj and obj.visit_id == vid:
        for ph in db.scalars(select(Photo).where(Photo.visit_id == vid, Photo.ref == eid)):
            photos.delete(vid, ph.id)
            db.delete(ph)
        db.delete(obj)
        services.audit(db, v, f"{kind}_geloescht", eid, ctime(request))
    db.commit()
    return {"ok": True}


@app.put("/api/e/{vid}/message/{mid}")
async def api_message(vid: str, mid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    text = ((await request.json()).get("text") or "").strip()
    if not text:
        raise err(request, 400, "empty_comment")
    if db.get(Message, mid):
        return {"ok": True, "duplicate": True}  # Outbox-Wiederholung → nicht doppelt mailen
    m = Message(id=mid, visit_id=vid, text=text, client_time=ctime(request))
    db.add(m)
    services.audit(db, v, "kommentar", text[:200], ctime(request))
    db.commit()
    when = util.fmt_dt(m.client_time or m.recorded_at)
    send_mail(db, f"Kommentar aus Einsatz: {v.property.name}",
              f"Liegenschaft: {v.property.name}\nMitarbeiterIn: {v.staff_name}\nZeitpunkt: {when}"
              f"\n(Server-Eingang: {util.fmt_dt(m.recorded_at, True)})\n\n{text}", visit_id=vid)
    return {"ok": True}


@app.put("/api/e/{vid}/photo/{phid}")
async def api_photo(vid: str, phid: str, request: Request, tab: int, ref: str, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    if db.get(Photo, phid):
        return {"ok": True, "duplicate": True}
    data = await request.body()
    if not data or len(data) > config.PHOTO_MAX_BYTES:
        raise err(request, 413, "photo_size")
    client_sha = request.headers.get("x-sha256", "")
    if client_sha and client_sha != photos.sha256(data):
        raise err(request, 422, "photo_checksum")
    try:
        fname, sha, w, h = photos.store(vid, phid, data)
    except Exception:  # noqa: BLE001
        raise err(request, 415, "photo_invalid") from None
    db.add(Photo(id=phid, visit_id=vid, tab=tab, ref=ref[:60], filename=fname, sha256=sha, size=len(data),
                 width=w, height=h, taken_at=ctime(request)))
    services.audit(db, v, "foto", f"tab={tab} ref={ref} sha256={sha[:16]}", ctime(request), commit=True)
    return {"ok": True}


@app.delete("/api/e/{vid}/photo/{phid}")
def api_photo_delete(vid: str, phid: str, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    ph = db.get(Photo, phid)
    if ph and ph.visit_id == vid:
        photos.delete(vid, phid)
        db.delete(ph)
        services.audit(db, v, "foto_geloescht", phid, ctime(request))
    db.commit()
    return {"ok": True}


@app.put("/api/e/{vid}/confirm/{tab}")
def api_confirm(vid: str, tab: int, request: Request, db=Depends(get_db)):
    v = open_visit(db, vid, request)
    if tab not in (1, 2, 3, 4):
        raise HTTPException(400)
    if not getattr(v, f"tab{tab}_at"):
        setattr(v, f"tab{tab}_at", utcnow())
        services.audit(db, v, "reiter_bestaetigt", f"{tab}/4 {services.TAB_NAMES[tab]}", ctime(request))
    db.commit()
    return {"ok": True}


app.include_router(admin.router)


# ---------------------------------------------------------------- Einstiegspunkt (uvicorn hm.main:root)

if config.BASE_PATH:
    root = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    root.mount(config.BASE_PATH, app)

    @root.get("/", include_in_schema=False)
    def _to_base():
        return RedirectResponse(config.BASE_PATH + "/", 307)

    @root.get("/healthz", include_in_schema=False)
    def _root_healthz():  # Docker-HEALTHCHECK fragt ohne Präfix
        return {"ok": True, "base_path": config.BASE_PATH}
else:
    root = app
