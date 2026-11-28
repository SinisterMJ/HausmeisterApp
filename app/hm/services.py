"""Fachlogik: Einsatz starten, Zustand, Zusammenfassung, Abschluss (PDF/Nextcloud/Mail/CSV)."""
from __future__ import annotations

import csv
import io
import json
import logging
import tempfile
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select

from . import config, nextcloud, photos, util
from .mailer import send_mail
from .models import (AuditLog, MaterialEntry, Message, Meter, MeterReading, Photo, Property, Task,
                     TaskResult, Visit, WinterEntry, utcnow)
from .schedule import due_tasks, recurrence_label

log = logging.getLogger("hm.services")
TEMPLATE_DIR = Path(__file__).parent / "templates"

TAB_NAMES = {1: "Hausmeister-Aufgaben", 2: "Winterdienst & Sondereinsätze", 3: "Zählerstände",
             4: "Material & Kleinreparaturen"}
WINTER_ACTIVITIES = ["Schnee geräumt", "Splitt/Salz gestreut", "Kontrollgang – alles frei", "Sonstiges"]
MATERIALS = ["Glühbirne / Leuchtmittel", "Filterkerze", "Streusalz", "Sonstiges"]


def jinja_env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=select_autoescape(["html"]))
    env.filters.update(dt=util.fmt_dt, dts=lambda d: util.fmt_dt(d, True), time=util.fmt_time,
                       date=util.fmt_date)
    env.globals.update(TAB_NAMES=TAB_NAMES, recurrence_label=recurrence_label, config=config)
    return env


def audit(db, visit: Visit | None, event: str, detail: str = "", client_time: datetime | None = None,
          commit: bool = False) -> None:
    db.add(AuditLog(visit_id=visit.id if visit else None, event=event, detail=detail,
                    staff_name=visit.staff_name if visit else "", client_time=client_time))
    if commit:
        db.commit()


# ---------------------------------------------------------------- Start

def done_occurrences(db, property_id: int) -> dict[int, list[date]]:
    rows = db.execute(
        select(TaskResult.task_id, TaskResult.occurrence)
        .join(Visit, Visit.id == TaskResult.visit_id)
        .where(Visit.property_id == property_id, Visit.status != "aborted", TaskResult.status == "done")
    ).all()
    out: dict[int, list[date]] = {}
    for tid, occ in rows:
        out.setdefault(tid, []).append(occ)
    return out


def compute_due(db, prop: Property, on: date | None = None):
    on = on or util.today_local()
    return due_tasks(prop.tasks, done_occurrences(db, prop.id), on)


def start_visit(db, prop: Property, staff_id: int | None, staff_name: str) -> Visit:
    due = compute_due(db, prop)
    v = Visit(property_id=prop.id, staff_id=staff_id, staff_name=staff_name,
              due_snapshot=json.dumps([{"task_id": d.task_id, "occurrence": d.occurrence.isoformat(),
                                        "carried_over": d.carried_over} for d in due]))
    db.add(v)
    db.flush()
    v.property = prop
    audit(db, v, "einsatz_start", f"{len(due)} fällige Aufgaben")
    db.commit()
    return v


# ---------------------------------------------------------------- Zustand / Zusammenfassung

def _photos_by_ref(db, visit_id: str) -> dict[str, list[Photo]]:
    out: dict[str, list[Photo]] = {}
    for p in db.scalars(select(Photo).where(Photo.visit_id == visit_id).order_by(Photo.received_at)):
        out.setdefault(p.ref, []).append(p)
    return out


def task_groups(db, visit: Visit) -> list[dict]:
    """Fällige Aufgaben in Laufweg-Reihenfolge, Überträge zuerst, gruppiert nach Segment."""
    snap = json.loads(visit.due_snapshot or "[]")
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_([s["task_id"] for s in snap])))}
    results = {r.task_id: r for r in db.scalars(select(TaskResult).where(TaskResult.visit_id == visit.id))}
    pics = _photos_by_ref(db, visit.id)
    items = []
    for s in snap:
        t = tasks.get(s["task_id"])
        if not t:
            continue
        r = results.get(t.id)
        items.append({"task": t, "occurrence": date.fromisoformat(s["occurrence"]),
                      "carried_over": s["carried_over"], "result": r,
                      "photos": pics.get(f"task:{t.id}", [])})
    carried = [i for i in items if i["carried_over"]]
    regular = sorted([i for i in items if not i["carried_over"]], key=lambda i: i["task"].sort)
    groups: list[dict] = []
    if carried:
        groups.append({"segment": "Übertrag aus der Vorwoche", "carried": True,
                       "items": sorted(carried, key=lambda i: i["task"].sort)})
    by_seg: OrderedDict[str, list] = OrderedDict()
    for i in regular:  # Gruppenreihenfolge = erste Aufgabe im Laufweg
        by_seg.setdefault(i["task"].segment.name if i["task"].segment else "Allgemein", []).append(i)
    groups += [{"segment": k, "carried": False, "items": v} for k, v in by_seg.items()]
    return groups


def visit_state(db, visit: Visit) -> dict:
    """JSON-Zustand für die Einsatz-Seite."""
    pics = _photos_by_ref(db, visit.id)

    def ph(ref):
        return [{"id": p.id, "url": f"{config.BASE_PATH}/photo/{visit.id}/{p.id}"} for p in pics.get(ref, [])]

    groups = []
    for g in task_groups(db, visit):
        groups.append({"segment": g["segment"], "carried": g["carried"], "items": [{
            "task_id": i["task"].id, "title": i["task"].title, "description": i["task"].description,
            "photo_required": i["task"].photo_required, "occurrence": i["occurrence"].isoformat(),
            "carried_over": i["carried_over"],
            "status": i["result"].status if i["result"] else None,
            "reason": i["result"].reason if i["result"] else "",
            "photos": ph(f"task:{i['task'].id}")} for i in g["items"]]})
    winter = [{"id": w.id, "activities": [a for a in w.activities.split(" | ") if a], "note": w.note,
               "photos": ph(w.id)} for w in
              db.scalars(select(WinterEntry).where(WinterEntry.visit_id == visit.id).order_by(WinterEntry.recorded_at))]
    readings = [{"id": r.id, "meter_id": r.meter_id, "value": r.value, "photos": ph(r.id)} for r in
                db.scalars(select(MeterReading).where(MeterReading.visit_id == visit.id).order_by(MeterReading.recorded_at))]
    materials = [{"id": m.id, "material": m.material, "quantity": m.quantity,
                  "repair_minutes": m.repair_minutes, "repair_description": m.repair_description,
                  "photos": ph(m.id)} for m in
                 db.scalars(select(MaterialEntry).where(MaterialEntry.visit_id == visit.id).order_by(MaterialEntry.recorded_at))]
    messages = [{"id": m.id, "text": m.text, "at": util.fmt_dt(m.recorded_at)} for m in
                db.scalars(select(Message).where(Message.visit_id == visit.id).order_by(Message.recorded_at))]
    p = visit.property
    return {
        "visit_id": visit.id, "status": visit.status, "server_time": int(utcnow().timestamp() * 1000),
        "confirmed": {str(i): bool(getattr(visit, f"tab{i}_at")) for i in range(1, 5)},
        "groups": groups, "winter": winter, "readings": readings, "materials": materials,
        "messages": messages, "meter_comment": visit.meter_comment,
        "meters": [{"id": m.id, "name": m.name, "number": m.number} for m in p.meters if m.active],
        "free_text": util.free_text(p),
        "winter_activities": WINTER_ACTIVITIES, "material_choices": MATERIALS,
    }


def summary(db, visit: Visit) -> dict:
    pics = _photos_by_ref(db, visit.id)
    winter = [{"entry": w, "photos": pics.get(w.id, [])} for w in
              db.scalars(select(WinterEntry).where(WinterEntry.visit_id == visit.id).order_by(WinterEntry.recorded_at))]
    readings = [{"entry": r, "meter": r.meter, "photos": pics.get(r.id, [])} for r in
                db.scalars(select(MeterReading).where(MeterReading.visit_id == visit.id).order_by(MeterReading.recorded_at))]
    materials = [{"entry": m, "photos": pics.get(m.id, [])} for m in
                 db.scalars(select(MaterialEntry).where(MaterialEntry.visit_id == visit.id).order_by(MaterialEntry.recorded_at))]
    messages = db.scalars(select(Message).where(Message.visit_id == visit.id).order_by(Message.recorded_at)).all()
    groups = task_groups(db, visit)
    return {
        "visit": visit, "property": visit.property, "groups": groups,
        "winter": winter, "readings": readings, "materials": materials, "messages": messages,
        "billing": util.compute_billing(db, visit),
        "photo_count": sum(len(v) for v in pics.values()),
        "open_tasks": [i for g in groups for i in g["items"] if not i["result"]],
        "missing_photos": [i for g in groups for i in g["items"]
                           if i["task"].photo_required and i["result"] and i["result"].status == "done"
                           and not i["photos"]],
    }


def blockers(db, visit: Visit, s: dict | None = None) -> list[str]:
    s = s or summary(db, visit)
    out = [f"Reiter {i} ({TAB_NAMES[i]}) ist noch nicht bestätigt" for i in range(1, 5)
           if not getattr(visit, f"tab{i}_at")]
    out += [f"Aufgabe „{i['task'].title}“ hat noch keinen Status" for i in s["open_tasks"]]
    out += [f"Aufgabe „{i['task'].title}“ braucht ein Foto" for i in s["missing_photos"]]
    return out


# ---------------------------------------------------------------- Abschluss

def _pdf_name(db, visit: Visit) -> str:
    base = f"{util.local(visit.started_at):%Y%m%d}_{util.slug(visit.property.name)}"
    taken = set(db.scalars(select(Visit.pdf_filename).where(Visit.pdf_filename.like(f"{base}%"),
                                                            Visit.id != visit.id)))
    name, n = f"{base}.pdf", 2
    while name in taken or (config.EXPORT_PDF_DIR / name).exists():
        name, n = f"{base}_{n}.pdf", n + 1
    return name


def render_pdf(db, visit: Visit, out: Path) -> None:
    from weasyprint import HTML

    s = summary(db, visit)
    title = config.TITLE_DIR / visit.property.title_image if visit.property.title_image else None
    html = jinja_env().get_template("pdf.html").render(
        **s, photo_path=lambda p: photos.path(visit.id, p.id, "pdf").as_uri(),
        title_uri=title.as_uri() if title and title.is_file() else None,
        generated_at=utcnow(), tab_at=[getattr(visit, f"tab{i}_at") for i in range(1, 5)])
    HTML(string=html, base_url=str(TEMPLATE_DIR)).write_pdf(out)


def finalize(db, visit: Visit) -> dict:
    """Schritt 2: Wahrheits-Check speichern, PDF erzeugen, sperren, Nextcloud, Mails."""
    if visit.status != "open":
        return {"ok": visit.status in ("locked", "done"), "already": True}
    s = summary(db, visit)
    problems = blockers(db, visit, s)
    if problems:
        return {"ok": False, "problems": problems}
    visit.truth_at = utcnow()
    audit(db, visit, "wahrheitsbestaetigung", "Alle Angaben wurden wahrheitsgemäß vor Ort geprüft")
    name = _pdf_name(db, visit)
    out = config.EXPORT_PDF_DIR / name
    visit.status = "locked"  # ab hier unveränderbar – zuerst sperren, dann rendern
    visit.locked_at = utcnow()
    db.commit()
    try:
        render_pdf(db, visit, out)
    except Exception as e:  # noqa: BLE001
        log.exception("PDF-Erzeugung fehlgeschlagen")
        visit.status, visit.locked_at, visit.truth_at = "open", None, None
        audit(db, visit, "pdf_fehler", repr(e), commit=True)
        return {"ok": False, "problems": [f"PDF-Erzeugung fehlgeschlagen: {e}"]}
    visit.pdf_filename = name
    visit.pdf_sha256 = photos.sha256(out.read_bytes())
    audit(db, visit, "pdf_erzeugt", f"{name} sha256={visit.pdf_sha256}")
    db.commit()

    upload_ok = upload_pdf(db, visit)
    send_summary_mail(db, visit, s, attach=config.MAIL_ATTACH_PDF or not upload_ok)
    return {"ok": True, "pdf": name, "upload": visit.upload_status}


def upload_pdf(db, visit: Visit) -> bool:
    """PDF samt Zeitstempel in die Nextcloud hochladen. True, wenn es geklappt hat."""
    path = config.EXPORT_PDF_DIR / visit.pdf_filename
    results, ok = [], False
    if config.nextcloud_enabled():
        try:
            where, ts = nextcloud.upload_stamped(path, "Protokolle", visit.property.name)
            if ts is not None:
                results.append(f"Nextcloud: hochgeladen nach {where} + .tsr "
                               f"(Zeitstempel {util.fmt_dt(ts.gen_time, True)}, Nr. {ts.serial_number})")
                audit(db, visit, "zeitstempel",
                      f"{ts.tsr_path.name} sha256={ts.sha256_hex} genTime={ts.gen_time.isoformat()} "
                      f"serial={ts.serial_number} tsa={ts.tsa_url}{' (vorhanden)' if ts.reused else ''}")
            else:
                results.append(f"Nextcloud: hochgeladen nach {where} – OHNE Zeitstempel (TSA-Fehler, "
                               f"„Upload wiederholen“ holt ihn nach)")
            ok = True
        except Exception as e:  # noqa: BLE001
            results.append(f"Nextcloud: FEHLER – {e}")
    if not results:
        results.append("nur lokal gespeichert (Nextcloud nicht konfiguriert)")
    visit.upload_status = " | ".join(results) + f" ({util.fmt_dt(utcnow())})"
    audit(db, visit, "ablage_upload", visit.upload_status)
    db.commit()
    return ok


def send_summary_mail(db, visit: Visit, s: dict, attach: bool) -> None:
    p, b = visit.property, s["billing"]
    lines = [f"Liegenschaft: {p.name}", f"MitarbeiterIn: {visit.staff_name}",
             f"Einsatz gestartet: {util.fmt_dt(visit.started_at)}",
             f"Protokoll: {visit.pdf_filename} (SHA-256 {visit.pdf_sha256[:16]}…)",
             f"Ablage: {visit.upload_status}", ""]
    not_done = [i for g in s["groups"] for i in g["items"] if i["result"] and i["result"].status == "not_done"]
    if not_done:
        lines.append("Nicht erledigte Aufgaben:")
        lines += [f"  – {i['task'].title}: {i['result'].reason}" for i in not_done]
        lines.append("")
    if s["winter"]:
        lines.append("Winterdienst:")
        lines += [f"  – {w['entry'].activities} {('– ' + w['entry'].note) if w['entry'].note else ''}" for w in s["winter"]]
        lines.append("")
    if s["readings"]:
        lines.append("Zählerstände:")
        lines += [f"  – {r['meter'].name} ({r['meter'].number}): {r['entry'].value or 'nur Foto'}" for r in s["readings"]]
        if visit.meter_comment:
            lines.append(f"  Kommentar: {visit.meter_comment}")
        lines.append("")
    lines.append("Material & Kleinreparaturen:")
    if s["materials"]:
        for m in s["materials"]:
            e = m["entry"]
            parts = [x for x in (f"{e.material} {e.quantity}".strip(),
                                 f"{e.repair_minutes} Min. {e.repair_description}".strip() if e.repair_minutes else "") if x]
            lines.append("  – " + " | ".join(parts))
    else:
        lines.append("  – nichts angefallen")
    lines += ["", f"Vertragsrahmen: {b.text}",
              f"Reparaturzeit gesamt: {b.repair_minutes} Min.",
              f"Davon im Freikontingent: {b.free_used} Min."
              + (f" (im Monat bereits verbraucht: {b.used_before} Min.)" if p.free_mode == "per_month" else ""),
              f"WEITERBERECHENBAR AN KUNDiNNEN: {b.billable} Min.", ""]
    if s["messages"]:
        lines.append("Kommentare aus dem Einsatz:")
        lines += [f"  – {util.fmt_time(m.recorded_at)}: {m.text}" for m in s["messages"]]
    subject = f"Einsatzprotokoll {p.name} – {util.fmt_date(visit.started_at)}"
    if b.billable:
        subject += f" – {b.billable} Min. berechenbar"
    send_mail(db, subject, "\n".join(lines),
              attachment=(config.EXPORT_PDF_DIR / visit.pdf_filename) if attach else None, visit_id=visit.id)


def end_visit(db, visit: Visit) -> None:
    """Schritt 3: Einsatz beenden → Zeitmessung stoppt, CSV schreiben."""
    if visit.status != "locked":
        return
    visit.status, visit.ended_at = "done", utcnow()
    audit(db, visit, "einsatz_ende", "")
    db.commit()
    write_csv(db, visit.property, util.local(visit.started_at).date())


def write_csv(db, prop: Property, day: date) -> Path:
    """Anonyme CSV (keine Namen/IDs) aller abgeschlossenen Einsätze eines Tages in einer Liegenschaft."""
    lo = datetime.combine(day, datetime.min.time(), config.TZ)
    hi = datetime.combine(day, datetime.max.time(), config.TZ)
    visits = db.scalars(select(Visit).where(Visit.property_id == prop.id, Visit.status == "done",
                                            Visit.started_at >= lo, Visit.started_at <= hi)
                        .order_by(Visit.started_at)).all()
    path = config.EXPORT_CSV_DIR / f"{day:%Y%m%d}_{util.slug(prop.name)}.csv"
    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Datum", "Liegenschaft", "Startzeit", "Endzeit", "Dauer_Minuten", "Status"])
    for v in visits:
        mins = round((v.ended_at - v.started_at).total_seconds() / 60)
        w.writerow([util.fmt_date(v.started_at), prop.name, util.fmt_time(v.started_at),
                    util.fmt_time(v.ended_at), mins, "abgeschlossen"])
    data = buf.getvalue().encode("utf-8-sig")
    path.write_bytes(data)
    results = ["lokal gespeichert"]
    if config.nextcloud_enabled():
        # Die CSV wird bei jedem Einsatzende neu geschrieben → Zeitstempel und Upload auf einer
        # privaten Kopie genau dieser Bytes, damit ein paralleler Abschluss sie nicht ändern kann.
        try:
            with tempfile.TemporaryDirectory() as tmp:
                snap = Path(tmp) / path.name
                snap.write_bytes(data)
                _, ts = nextcloud.upload_stamped(snap, "Arbeitszeiten_Liegenschaften")
            results.append("Nextcloud" + (" + .tsr" if ts else " (OHNE Zeitstempel)"))
        except Exception as e:  # noqa: BLE001
            results.append(f"Nextcloud-FEHLER: {e}")
    status = " + ".join(results)
    audit(db, None, "csv_export", f"{path.name}: {status}", commit=True)
    return path
