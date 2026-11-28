"""Verwaltungsbereich (/admin): Konten, Liegenschaften, Aufgaben, Zähler, Einsätze, Exporte.

Wer welche Seite aufrufen darf, regelt admin_allowed(); die Middleware in main.py prüft das vor jeder
Anfrage. Deutsch, unabhängig von der Sprachwahl der MitarbeiterInnen-Oberfläche."""
from __future__ import annotations

import io
import logging
import re
from datetime import date
from pathlib import Path

import qrcode
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from sqlalchemy import func, select

from . import auth, backup, config, nextcloud, photos, services, util
from .mailer import send_mail
from .models import AuditLog, MailLog, Meter, MeterReading, Property, Segment, Staff, Task, Visit, utcnow
from .schedule import next_occurrence
from .web import User, get_db, get_visit, redir, render

log = logging.getLogger("hm")
router = APIRouter()


_PROP_RE = re.compile(r"^/admin/l/\d+$")
_TASK_RE = re.compile(r"^/admin/(l/\d+/segment|segment/\d+|l/\d+/task|task/\d+)$")
_METER_RE = re.compile(r"^/admin/(l/\d+/meter|meter/\d+)$")


def admin_allowed(user: User, path: str, method: str) -> bool:
    """Wer darf welche Verwaltungsseite? Was hier nicht freigegeben ist, darf nur der Admin."""
    if user.is_admin:
        return True
    if not user.is_office:
        return False
    if path in ("/admin", "/admin/"):
        return True
    if path == "/admin/mails" or path.startswith(("/admin/e/", "/admin/pdf/", "/admin/csv")):
        return method == "GET" and user.can("reports")   # Abbrechen / Upload wiederholen: nur Admin
    if _PROP_RE.match(path):
        return method == "GET" and (user.can("tasks") or user.can("meters"))   # Stammdaten speichern: nur Admin
    if _TASK_RE.match(path):
        return user.can("tasks")
    if _METER_RE.match(path):
        return user.can("meters")
    return False


@router.get("/admin", response_class=HTMLResponse)
def admin_index(request: Request, pw: str = "", db=Depends(get_db)):
    props = db.scalars(select(Property).order_by(Property.name)).all()
    staff = db.scalars(select(Staff).where(func.lower(Staff.username) != auth.ADMIN_USER)
                       .order_by(Staff.is_admin.desc(), Staff.name)).all()
    visits = db.scalars(select(Visit).order_by(Visit.started_at.desc()).limit(50)).all()
    return render("admin/index.html", request, props=props, staff=staff, visits=visits, can_manage=can_manage,
                  smtp_on=config.smtp_enabled(), nc_on=config.nextcloud_enabled(),
                  pw_suggest=auth.suggest_password, pw_changed=bool(pw),
                  backup_on=backup.enabled(), backup_state=backup.load_state(), backup_next=backup.next_slot(),
                  backup_started=request.query_params.get("backup") == "gestartet",
                  backup_busy=request.query_params.get("backup") == "laeuft")


def _credentials_page(request: Request, title: str, s: Staff, pw: str) -> HTMLResponse:
    return render("message.html", request, admin=True, title=title, back="/admin#staff",
                  text=f"Name:          {s.name}\nBenutzername:  {s.username}\nStartpasswort: {pw}\n\n"
                       f"Bitte persönlich weitergeben. Beim ersten Anmelden muss {s.name} ein eigenes Passwort festlegen.\n"
                       f"Das Startpasswort wird hier nur jetzt angezeigt.")


@router.post("/admin/staff", response_class=HTMLResponse)
def admin_staff_add(request: Request, first_name: str = Form(""), last_name: str = Form(""),
                    password: str = Form(""), role: str = Form("worker"), db=Depends(get_db)):
    name = " ".join(f"{first_name} {last_name}".split())
    if not first_name.strip() or not last_name.strip():
        return render("message.html", request, admin=True, title="Nicht angelegt", back="/admin#staff",
                      text="Bitte Vor- und Nachname angeben.")
    if auth.password_problem(password):
        return render("message.html", request, admin=True, title="Nicht angelegt", back="/admin#staff",
                      text=f"Das Startpasswort muss mindestens {auth.MIN_PASSWORD} Zeichen haben.")
    office = role == "office"
    s = Staff(name=name, username=auth.make_username(db, name), password_hash=auth.hash_password(password),
              must_change_pw=True, is_office=office,
              perms=auth.format_perms(auth.DEFAULT_OFFICE_PERMS) if office else "")
    db.add(s)
    db.commit()
    log.info("Konto angelegt: %s", s.username)
    return _credentials_page(request, "Konto angelegt", s, password)


def can_manage(actor: User, target: Staff | None) -> bool:
    """Darf actor das Konto target verwalten (Startpasswort, deaktivieren, löschen)?
    „admin“ selbst ist unantastbar; persönliche Admin-Konten verwaltet nur „admin“; sich selbst niemand."""
    if not target or not actor.is_admin or target.id == actor.id:
        return False
    if (target.username or "").lower() == auth.ADMIN_USER:
        return False
    if target.is_admin:
        return actor.username.lower() == auth.ADMIN_USER
    return True


@router.post("/admin/staff/{sid}/password", response_class=HTMLResponse)
def admin_staff_password(sid: int, request: Request, password: str = Form(""), db=Depends(get_db)):
    s = db.get(Staff, sid)
    if not can_manage(request.state.user, s):
        raise HTTPException(403, "Keine Berechtigung")
    if auth.password_problem(password):
        return render("message.html", request, admin=True, title="Nicht geändert", back="/admin#staff",
                      text=f"Das Startpasswort muss mindestens {auth.MIN_PASSWORD} Zeichen haben.")
    auth.set_password(db, s, password, must_change=True)
    auth.end_other_sessions(db, s.id)   # alle Geräte abmelden
    log.info("Startpasswort neu gesetzt: %s", s.username)
    return _credentials_page(request, "Startpasswort gesetzt", s, password)


@router.post("/admin/staff/{sid}/role")
async def admin_staff_role(sid: int, request: Request, db=Depends(get_db)):
    """Rolle (MitarbeiterIn / Objektleitung) und Rechte der Objektleitung setzen."""
    s = db.get(Staff, sid)
    if not s or s.is_admin or not request.state.user.is_admin:
        raise HTTPException(403, "Keine Berechtigung")
    form = await request.form()
    office = form.get("role") == "office"
    if office and not s.is_office:   # gerade zur Objektleitung gemacht → Standardrechte
        perms = auth.DEFAULT_OFFICE_PERMS
    else:
        perms = [p for p in auth.PERMS if form.get(f"perm_{p}") == "on"]
    s.is_office, s.perms = office, auth.format_perms(perms) if office else ""
    db.commit()
    log.info("Rolle/Rechte: %s → %s %s", s.username, "Objektleitung" if office else "MitarbeiterIn", s.perms)
    return redir("/admin#staff")


@router.post("/admin/staff/{sid}/toggle")
def admin_staff_toggle(sid: int, request: Request, db=Depends(get_db)):
    s = db.get(Staff, sid)
    if not can_manage(request.state.user, s):
        raise HTTPException(403, "Keine Berechtigung")
    s.active = not s.active
    db.commit()
    if not s.active:
        auth.end_other_sessions(db, s.id)
    return redir("/admin#staff")


@router.post("/admin/staff/{sid}/delete", response_class=HTMLResponse)
def admin_staff_delete(sid: int, request: Request, db=Depends(get_db)):
    """Konto löschen. Einsätze bleiben erhalten (Name steht im Einsatz, PDF und CSV), nur die Verknüpfung entfällt."""
    s = db.get(Staff, sid)
    if not can_manage(request.state.user, s):
        raise HTTPException(403, "Keine Berechtigung")
    running = db.scalar(select(func.count(Visit.id)).where(Visit.staff_id == sid, Visit.status.in_(["open", "locked"])))
    if running:
        return render("message.html", request, admin=True, title="Nicht gelöscht", back="/admin#staff",
                      text=f"{s.name} hat noch {running} offene(n) Einsatz/Einsätze.\n"
                           "Bitte erst abschließen lassen oder im Admin-Bereich abbrechen. Alternativ das Konto deaktivieren.")
    name, username = s.name, s.username
    db.execute(Visit.__table__.update().where(Visit.staff_id == sid).values(staff_id=None))
    auth.end_other_sessions(db, sid)
    photos.delete_staff(s.photo)
    db.delete(s)
    db.commit()
    log.info("Konto gelöscht: %s (durch %s)", username, request.state.user.username)
    return render("message.html", request, admin=True, title="Konto gelöscht", back="/admin#staff",
                  text=f"{name} ({username}) wurde gelöscht.\nBisherige Einsätze und Protokolle bleiben erhalten.")


@router.post("/admin/nextcloud-test")
def admin_nextcloud_test(request: Request):
    return render("message.html", request, admin=True, title="Nextcloud-Test",
                  text=f"{config.NEXTCLOUD_URL or '–'} · Benutzer {config.NEXTCLOUD_USER or '–'}\n"
                       f"→ {nextcloud.check()}\n\nAblage-Struktur: {config.NEXTCLOUD_FOLDER}/Protokolle/<Liegenschaft> (L<Nr.>)/ "
                       f"und {config.NEXTCLOUD_FOLDER}/Arbeitszeiten_Liegenschaften/", back="/admin")


@router.post("/admin/mail-test")
def admin_mail_test(request: Request, db=Depends(get_db)):
    e = send_mail(db, "Testmail Hausmeister-App", "Wenn du das liest, funktioniert der Mailversand.")
    return render("message.html", request, admin=True, title="Mail-Test", text=f"Status: {e.status} {e.error}", back="/admin")


@router.post("/admin/backup")
def admin_backup_now(request: Request):
    if not backup.enabled():
        return render("message.html", request, admin=True, title="Datensicherung", back="/admin#sicherung",
                      text="Datensicherung ist aus (Nextcloud nicht konfiguriert oder BACKUP_ENABLED=false).")
    return redir("/admin?backup=" + ("gestartet" if backup.run_in_background() else "laeuft") + "#sicherung")


@router.get("/admin/mails", response_class=HTMLResponse)
def admin_mails(request: Request, db=Depends(get_db)):
    mails = db.scalars(select(MailLog).order_by(MailLog.created_at.desc()).limit(100)).all()
    return render("admin/mails.html", request, mails=mails)


@router.get("/admin/l/new", response_class=HTMLResponse)
def admin_property_new(request: Request):
    return render("admin/property.html", request, p=None)


def _apply_property_form(p: Property, form) -> None:
    p.name = form.get("name", "").strip() or "Ohne Namen"
    p.address = form.get("address", "").strip()
    p.free_mode = form.get("free_mode", "none") if form.get("free_mode") in util.FREE_MODES else "none"
    p.free_minutes = int(form.get("free_minutes") or 0)
    p.free_note = form.get("free_note", "").strip()
    p.active = form.get("active") == "on"


@router.post("/admin/l/new")
async def admin_property_create(request: Request, db=Depends(get_db)):
    form = await request.form()
    p = Property()
    _apply_property_form(p, form)
    db.add(p)
    db.commit()
    await _maybe_title(p, form.get("title_image"), db)
    return redir(f"/admin/l/{p.id}")


async def _maybe_title(p: Property, upload, db) -> None:
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read()
        if data:
            p.title_image = photos.store_title(p.id, data)
            db.commit()


@router.get("/admin/l/{pid}", response_class=HTMLResponse)
def admin_property(pid: int, request: Request, db=Depends(get_db)):
    p = db.get(Property, pid)
    if not p:
        raise HTTPException(404)
    today = util.today_local()
    due = {d.task_id: d for d in services.compute_due(db, p)}
    nxt = {t.id: next_occurrence(t, today) for t in p.tasks}
    return render("admin/property.html", request, p=p, due=due, nxt=nxt,
                  qr_url=f"{config.BASE_URL}/l/{p.id}", free_text=util.free_text(p),
                  task_kept=bool(request.query_params.get("aufgabe_behalten")))


@router.post("/admin/l/{pid}")
async def admin_property_save(pid: int, request: Request, db=Depends(get_db)):
    p = db.get(Property, pid)
    form = await request.form()
    _apply_property_form(p, form)
    db.commit()
    await _maybe_title(p, form.get("title_image"), db)
    return redir(f"/admin/l/{pid}")


@router.get("/admin/l/{pid}/qr.png")
def admin_qr(pid: int):
    img = qrcode.make(f"{config.BASE_URL}/l/{pid}", box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@router.get("/admin/l/{pid}/qr", response_class=HTMLResponse)
def admin_qr_page(pid: int, request: Request, db=Depends(get_db)):
    return render("admin/qr.html", request, p=db.get(Property, pid), url=f"{config.BASE_URL}/l/{pid}")


# Segmente
@router.post("/admin/l/{pid}/segment")
def admin_segment_add(pid: int, name: str = Form(...), db=Depends(get_db)):
    n = db.scalar(select(func.coalesce(func.max(Segment.sort), 0)).where(Segment.property_id == pid))
    db.add(Segment(property_id=pid, name=name.strip(), sort=n + 1))
    db.commit()
    return redir(f"/admin/l/{pid}#segmente")


@router.post("/admin/segment/{sid}")
def admin_segment_edit(sid: int, request: Request, name: str = Form(""), action: str = Form("save"),
                       db=Depends(get_db)):
    s = db.get(Segment, sid)
    pid = s.property_id
    if action == "delete":
        _require(request, "delete")
        db.delete(s)
    elif action in ("up", "down"):
        _move(db, Segment, s, action, Segment.property_id == pid)
    else:
        s.name = name.strip() or s.name
    db.commit()
    return redir(f"/admin/l/{pid}#segmente")


def _require(request: Request, perm: str) -> None:
    if not request.state.user.can(perm):
        raise HTTPException(403, "Keine Berechtigung")


def _move(db, model, obj, direction: str, scope) -> None:
    items = db.scalars(select(model).where(scope).order_by(model.sort, model.id)).all()
    for i, it in enumerate(items):
        it.sort = i
    idx = items.index(obj)
    j = idx - 1 if direction == "up" else idx + 1
    if 0 <= j < len(items):
        items[idx].sort, items[j].sort = items[j].sort, items[idx].sort


# Aufgaben
def _apply_task_form(t: Task, form) -> None:
    t.title = form.get("title", "").strip() or "Aufgabe"
    t.description = form.get("description", "").strip()
    seg = form.get("segment_id")
    t.segment_id = int(seg) if seg and seg.isdigit() else None
    kind, _, n = (form.get("recurrence") or "weeks:1").partition(":")
    t.rec_kind, t.rec_interval = kind, int(n or 0)
    t.start_date = date.fromisoformat(form.get("start_date")) if form.get("start_date") else util.today_local()
    sf, st = form.get("season_from"), form.get("season_to")
    t.season_from = int(sf) if sf and sf.isdigit() and int(sf) else None
    t.season_to = int(st) if st and st.isdigit() and int(st) else None
    t.photo_required = form.get("photo_required") == "on"
    t.active = form.get("active", "on") == "on"


@router.post("/admin/l/{pid}/task")
async def admin_task_add(pid: int, request: Request, db=Depends(get_db)):
    form = await request.form()
    n = db.scalar(select(func.coalesce(func.max(Task.sort), 0)).where(Task.property_id == pid))
    t = Task(property_id=pid, sort=n + 1, created_on=util.today_local())
    _apply_task_form(t, form)
    db.add(t)
    db.commit()
    return redir(f"/admin/l/{pid}#aufgaben")


@router.get("/admin/task/{tid}", response_class=HTMLResponse)
def admin_task_edit_page(tid: int, request: Request, db=Depends(get_db)):
    t = db.get(Task, tid)
    return render("admin/task.html", request, task=t, p=t.property)


@router.post("/admin/task/{tid}")
async def admin_task_edit(tid: int, request: Request, db=Depends(get_db)):
    t = db.get(Task, tid)
    pid = t.property_id
    form = await request.form()
    action = form.get("action", "save")
    kept = False
    if action == "delete":
        _require(request, "delete")
        if services.task_in_use(db, t.id):
            t.active = False  # Historie behalten: Ergebnisse alter Einsätze verweisen auf die Aufgabe
            kept = True
        else:
            db.delete(t)
    elif action in ("up", "down"):
        _move(db, Task, t, action, Task.property_id == pid)
    else:
        _apply_task_form(t, form)
    db.commit()
    return redir(f"/admin/l/{pid}" + ("?aufgabe_behalten=1" if kept else "") + "#aufgaben")


# Zähler
@router.post("/admin/l/{pid}/meter")
def admin_meter_add(pid: int, name: str = Form(...), number: str = Form(""), db=Depends(get_db)):
    n = db.scalar(select(func.coalesce(func.max(Meter.sort), 0)).where(Meter.property_id == pid))
    db.add(Meter(property_id=pid, name=name.strip(), number=number.strip(), sort=n + 1))
    db.commit()
    return redir(f"/admin/l/{pid}#zaehler")


@router.post("/admin/meter/{mid}")
def admin_meter_edit(mid: int, request: Request, name: str = Form(""), number: str = Form(""),
                     action: str = Form("save"), db=Depends(get_db)):
    m = db.get(Meter, mid)
    pid = m.property_id
    if action == "delete":
        _require(request, "delete")
        used = db.scalar(select(func.count(MeterReading.id)).where(MeterReading.meter_id == mid))
        if used:
            m.active = False  # Historie behalten
        else:
            db.delete(m)
    elif action == "toggle":
        m.active = not m.active
    else:
        m.name, m.number = name.strip() or m.name, number.strip()
    db.commit()
    return redir(f"/admin/l/{pid}#zaehler")


# Einsätze
@router.get("/admin/e/{vid}", response_class=HTMLResponse)
def admin_visit(vid: str, request: Request, db=Depends(get_db)):
    v = get_visit(db, vid)
    logs = db.scalars(select(AuditLog).where(AuditLog.visit_id == vid).order_by(AuditLog.server_time)).all()
    s = services.summary(db, v)
    return render("admin/visit.html", request, v=v, p=v.property, logs=logs, s=s)


@router.post("/admin/e/{vid}/abort")
def admin_visit_abort(vid: str, db=Depends(get_db)):
    v = get_visit(db, vid)
    if v.status == "open":
        v.status = "aborted"
        v.ended_at = utcnow()
        services.audit(db, v, "abgebrochen", "durch Admin", commit=True)
    return redir(f"/admin/e/{vid}")


@router.post("/admin/e/{vid}/upload-retry")
def admin_visit_upload_retry(vid: str, db=Depends(get_db)):
    v = get_visit(db, vid)
    if v.pdf_filename:
        services.upload_pdf(db, v)
    return redir(f"/admin/e/{vid}")


@router.get("/admin/pdf/{name}")
def admin_pdf(name: str):
    path = config.EXPORT_PDF_DIR / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.get("/admin/csv")
def admin_csv_list(request: Request):
    files = sorted(config.EXPORT_CSV_DIR.glob("*.csv"), reverse=True)
    return render("admin/csv.html", request, files=files)


@router.get("/admin/csv/{name}")
def admin_csv(name: str):
    path = config.EXPORT_CSV_DIR / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="text/csv", filename=path.name)
