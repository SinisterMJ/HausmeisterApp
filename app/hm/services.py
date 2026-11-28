"""Fachlogik: Einsatz starten, Zustand, Zusammenfassung, Abschluss (PDF/Nextcloud/Mail/CSV)."""
from __future__ import annotations

import csv
import io
import json
import logging
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select

from . import config, i18n, nextcloud, photos, util
from .mailer import send_mail
from .models import (AuditLog, MaterialEntry, Message, Meter, MeterReading, PendingCsv, Photo, Property,
                     SessionLocal, Task, TaskResult, Visit, WinterEntry, utcnow)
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
                       date=util.fmt_date,
                       dtiso=lambda v: util.fmt_dt(datetime.fromisoformat(v)) if v else "")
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


def start_visit(db, prop: Property, staff_id: int | None, staff_name: str, *, visit_id: str | None = None,
                started_at: datetime | None = None, client_due: list[dict] | None = None,
                client_time: datetime | None = None) -> Visit:
    """Einsatz anlegen. Offline gestartete Einsätze bringen ihre ID, die Startzeit des Geräts und die
    Aufgabenliste mit, die auf dem Gerät angezeigt wurde (nur Aufgaben dieser Liegenschaft zählen)."""
    if client_due is not None:
        known = {t.id for t in prop.tasks if t.active}
        snap, seen = [], set()
        for d in client_due:
            try:
                tid, occ = int(d["task_id"]), date.fromisoformat(str(d["occurrence"]))
            except (KeyError, TypeError, ValueError):
                continue
            if tid in known and tid not in seen:
                seen.add(tid)
                snap.append({"task_id": tid, "occurrence": occ.isoformat(), "carried_over": bool(d.get("carried_over"))})
    else:
        on = util.local(started_at).date() if started_at else None
        snap = [{"task_id": d.task_id, "occurrence": d.occurrence.isoformat(), "carried_over": d.carried_over}
                for d in compute_due(db, prop, on)]
    v = Visit(property_id=prop.id, staff_id=staff_id, staff_name=staff_name, due_snapshot=json.dumps(snap))
    if visit_id:
        v.id = visit_id
    if started_at:
        v.started_at = started_at
    db.add(v)
    db.flush()
    v.property = prop
    audit(db, v, "einsatz_start", f"{len(snap)} fällige Aufgaben"
          + (f" (offline gestartet, Gerätezeit {util.fmt_dt(started_at, True)})" if client_due is not None else ""),
          client_time)
    db.commit()
    return v


def plausible_client_time(t: datetime | None, not_before: datetime | None = None,
                          max_age: timedelta = timedelta(days=7)) -> datetime | None:
    """Gerätezeit für Start/Ende nur übernehmen, wenn sie plausibel ist (nicht in der Zukunft,
    nicht vor `not_before`, nicht älter als `max_age`). Sonst None → Serverzeit."""
    if t is None:
        return None
    now = utcnow()
    if t > now + timedelta(minutes=2) or t < now - max_age:
        return None
    if abs(now - t) < timedelta(minutes=1):
        return None  # live übertragen → Serverzeit ist maßgeblich
    if not_before and t < not_before:
        return None
    return min(t, now)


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


def visit_state(db, visit: Visit, lang: str = "de") -> dict:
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
        "property": {"id": p.id, "name": p.name, "title_url": f"{config.BASE_PATH}/title/{p.id}" if p.title_image else ""},
        "staff_name": visit.staff_name, "started_at": int(visit.started_at.timestamp() * 1000),
        "confirmed": {str(i): bool(getattr(visit, f"tab{i}_at")) for i in range(1, 5)},
        "groups": groups, "winter": winter, "readings": readings, "materials": materials,
        "messages": messages, "meter_comment": visit.meter_comment,
        "meters": [{"id": m.id, "name": m.name, "number": m.number} for m in p.meters if m.active],
        "free_text": util.free_text(p, lang),
        "winter_activities": WINTER_ACTIVITIES, "material_choices": MATERIALS,
    }


def offline_template(db, prop: Property, lang: str = "de") -> dict:
    """Alles, was das Handy braucht, um an dieser Liegenschaft OFFLINE einen Einsatz zu starten
    (wird in die Liegenschafts-Seite eingebettet und vom Service Worker mit ihr gespeichert)."""
    due = compute_due(db, prop)
    tasks = {t.id: t for t in prop.tasks}
    carried = [d for d in due if d.carried_over]
    regular = sorted([d for d in due if not d.carried_over], key=lambda d: tasks[d.task_id].sort)

    def item(d):
        t = tasks[d.task_id]
        return {"task_id": t.id, "title": t.title, "description": t.description, "photo_required": t.photo_required,
                "occurrence": d.occurrence.isoformat(), "carried_over": d.carried_over, "status": None,
                "reason": "", "photos": []}
    groups = []
    if carried:
        groups.append({"segment": "Übertrag aus der Vorwoche", "carried": True,
                       "items": [item(d) for d in sorted(carried, key=lambda d: tasks[d.task_id].sort)]})
    by_seg: OrderedDict[str, list] = OrderedDict()
    for d in regular:
        t = tasks[d.task_id]
        by_seg.setdefault(t.segment.name if t.segment else "Allgemein", []).append(item(d))
    groups += [{"segment": k, "carried": False, "items": v} for k, v in by_seg.items()]
    return {
        "generated_on": util.today_local().isoformat(),
        "property": {"id": prop.id, "name": prop.name,
                     "title_url": f"{config.BASE_PATH}/title/{prop.id}" if prop.title_image else ""},
        "groups": groups,
        "meters": [{"id": m.id, "name": m.name, "number": m.number} for m in prop.meters if m.active],
        "free_text": util.free_text(prop, lang),
        "winter_activities": WINTER_ACTIVITIES, "material_choices": MATERIALS,
    }


def task_in_use(db, task_id: int) -> bool:
    """Hat die Aufgabe Ergebnisse oder steht sie in einem offenen Einsatz? Dann nur deaktivieren,
    nicht löschen – sonst fehlten die Ergebnisse in alten Einsätzen bzw. die Outbox liefe ins Leere."""
    if db.scalar(select(TaskResult.id).where(TaskResult.task_id == task_id).limit(1)):
        return True
    for snap in db.scalars(select(Visit.due_snapshot).where(Visit.status.in_(["open", "locked"]))):
        if any(s.get("task_id") == task_id for s in json.loads(snap or "[]")):
            return True
    return False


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


def blockers(db, visit: Visit, s: dict | None = None, lang: str = "de") -> list[str]:
    s = s or summary(db, visit)
    out = [i18n.text(lang, "blocker.tab", n=i, name=i18n.text(lang, f"js.tab{i}")) for i in range(1, 5)
           if not getattr(visit, f"tab{i}_at")]
    out += [i18n.text(lang, "blocker.no_status", title=i["task"].title) for i in s["open_tasks"]]
    out += [i18n.text(lang, "blocker.photo", title=i["task"].title) for i in s["missing_photos"]]
    return out


# ---------------------------------------------------------------- Abschluss

def _pdf_name(db, visit: Visit) -> str:
    base = util.file_base(visit.property, util.local(visit.started_at).date())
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


def finalize(db, visit: Visit, client_time: datetime | None = None, offline: bool = False,
             lang: str = "de") -> dict:
    """Schritt 2: Wahrheits-Check speichern, PDF erzeugen, sperren, Nextcloud, Mails."""
    if visit.status != "open":
        return {"ok": visit.status in ("locked", "done"), "already": True}
    s = summary(db, visit)
    problems = blockers(db, visit, s)
    if problems:
        if offline:
            audit(db, visit, "offline_abschluss_abgelehnt", "; ".join(problems), client_time, commit=True)
            send_mail(db, f"Offline-Abschluss abgelehnt: {visit.property.name}",
                      f"Liegenschaft: {visit.property.name}\nMitarbeiterIn: {visit.staff_name}\n"
                      f"Einsatz gestartet: {util.fmt_dt(visit.started_at)}\n\n"
                      "Der offline vorgemerkte Abschluss konnte nicht durchgeführt werden:\n"
                      + "\n".join(f"  – {x}" for x in problems)
                      + "\n\nDer Einsatz ist weiter offen und muss in der App abgeschlossen werden.", visit_id=visit.id)
        return {"ok": False, "problems": blockers(db, visit, s, lang) if lang != "de" else problems}
    visit.truth_at = utcnow()
    audit(db, visit, "wahrheitsbestaetigung", "Alle Angaben wurden wahrheitsgemäß vor Ort geprüft"
          + (" (offline bestätigt, nachgeliefert)" if offline else ""), client_time)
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
    results, ok, pending = [], False, False
    if config.nextcloud_enabled():
        try:
            where, ts = nextcloud.upload_stamped(path, "Protokolle", util.property_folder(visit.property))
            pending = ts is None
            if ts is not None:
                results.append(f"Nextcloud: hochgeladen nach {where} + .tsr "
                               f"(Zeitstempel {util.fmt_dt(ts.gen_time, True)}, Nr. {ts.serial_number})")
                audit(db, visit, "zeitstempel",
                      f"{ts.tsr_path.name} sha256={ts.sha256_hex} genTime={ts.gen_time.isoformat()} "
                      f"serial={ts.serial_number} tsa={ts.tsa_url}{' (vorhanden)' if ts.reused else ''}")
            else:
                results.append(f"Nextcloud: hochgeladen nach {where} – OHNE Zeitstempel (TSA-Fehler, "
                               f"wird automatisch nachgeholt)")
            ok = True
        except Exception as e:  # noqa: BLE001
            pending = True
            results.append(f"Nextcloud: FEHLER – {e} – wird automatisch wiederholt")
    if not results:
        results.append("nur lokal gespeichert (Nextcloud nicht konfiguriert)")
    visit.upload_pending = pending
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


def end_visit(db, visit: Visit, ended_at: datetime | None = None, client_time: datetime | None = None) -> None:
    """Schritt 3: Einsatz beenden → Zeitmessung stoppt, CSV schreiben. `ended_at` = plausible
    Gerätezeit, wenn das Ende offline erfasst und erst später übertragen wurde."""
    if visit.status != "locked":
        return
    visit.status, visit.ended_at = "done", ended_at or utcnow()
    audit(db, visit, "einsatz_ende", f"offline beendet, Gerätezeit {util.fmt_dt(ended_at, True)}" if ended_at else "",
          client_time)
    db.commit()
    write_csv(db, visit.property, util.local(visit.started_at).date())


def write_csv(db, prop: Property, day: date) -> Path:
    """Anonyme CSV (keine Namen/IDs) aller abgeschlossenen Einsätze eines Tages in einer Liegenschaft."""
    lo = datetime.combine(day, datetime.min.time(), config.TZ)
    hi = datetime.combine(day, datetime.max.time(), config.TZ)
    visits = db.scalars(select(Visit).where(Visit.property_id == prop.id, Visit.status == "done",
                                            Visit.started_at >= lo, Visit.started_at <= hi)
                        .order_by(Visit.started_at)).all()
    path = config.EXPORT_CSV_DIR / f"{util.file_base(prop, day)}.csv"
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
    pending = db.get(PendingCsv, (prop.id, day))
    if config.nextcloud_enabled():
        # Die CSV wird bei jedem Einsatzende neu geschrieben → Zeitstempel und Upload auf einer
        # privaten Kopie genau dieser Bytes, damit ein paralleler Abschluss sie nicht ändern kann.
        try:
            with tempfile.TemporaryDirectory() as tmp:
                snap = Path(tmp) / path.name
                snap.write_bytes(data)
                _, ts = nextcloud.upload_stamped(snap, "Arbeitszeiten_Liegenschaften")
            results.append("Nextcloud" + (" + .tsr" if ts else " (OHNE Zeitstempel)"))
            err = "" if ts else "ohne Zeitstempel"
        except Exception as e:  # noqa: BLE001
            results.append(f"Nextcloud-FEHLER: {e} – wird automatisch wiederholt")
            err = str(e)
        if err and not pending:
            db.add(PendingCsv(property_id=prop.id, day=day, last_error=err))
        elif err:
            pending.last_error, pending.updated_at = err, utcnow()
        elif pending:
            db.delete(pending)
    status = " + ".join(results)
    audit(db, None, "csv_export", f"{path.name}: {status}", commit=True)
    return path


# ---------------------------------------------------------------- Uploads automatisch nachholen

_retry_lock = threading.Lock()
_backoff: dict[str, tuple[int, float]] = {}  # Schlüssel → (Fehlversuche, frühester nächster Versuch)


def _due(key: str) -> bool:
    return _backoff.get(key, (0, 0.0))[1] <= time.monotonic()


def _note(key: str, ok: bool) -> None:
    if ok:
        _backoff.pop(key, None)
        return
    fails = _backoff.get(key, (0, 0.0))[0] + 1
    wait = min(config.UPLOAD_RETRY_SECONDS * 2 ** (fails - 1), 6 * 3600)
    _backoff[key] = (fails, time.monotonic() + wait)


def retry_pending_uploads(db) -> int:
    """Gescheiterte PDF-/CSV-Uploads erneut versuchen, sobald die Nextcloud erreichbar ist.
    Gibt die Zahl der erfolgreich nachgeholten Uploads zurück."""
    if not config.nextcloud_enabled() or not _retry_lock.acquire(blocking=False):
        return 0
    try:
        visits = [v for v in db.scalars(select(Visit).where(Visit.upload_pending, Visit.pdf_filename != ""))
                  if _due(f"pdf:{v.id}")]
        csvs = [c for c in db.scalars(select(PendingCsv)) if _due(f"csv:{c.property_id}:{c.day}")]
        if not visits and not csvs:
            return 0
        if not nextcloud.reachable():
            log.info("Nextcloud nicht erreichbar – %d PDF(s), %d CSV(s) warten", len(visits), len(csvs))
            return 0
        done = 0
        for v in visits:
            if not (config.EXPORT_PDF_DIR / v.pdf_filename).is_file():
                v.upload_pending = False
                audit(db, v, "ablage_upload", "PDF lokal nicht mehr vorhanden – keine Wiederholung", commit=True)
                continue
            upload_pdf(db, v)
            _note(f"pdf:{v.id}", not v.upload_pending)
            done += not v.upload_pending
            if not v.upload_pending:
                audit(db, v, "ablage_nachgeholt", v.upload_status, commit=True)
        for c in csvs:
            prop, key = db.get(Property, c.property_id), f"csv:{c.property_id}:{c.day}"
            if not prop:
                db.delete(c)
                db.commit()
                continue
            write_csv(db, prop, c.day)
            ok = db.get(PendingCsv, (c.property_id, c.day)) is None
            _note(key, ok)
            done += ok
        if done:
            log.info("%d Nextcloud-Upload(s) nachgeholt", done)
        return done
    finally:
        _retry_lock.release()


def start_upload_worker() -> None:
    """Hintergrund-Thread, der alle UPLOAD_RETRY_SECONDS ausstehende Uploads nachholt."""
    if config.UPLOAD_RETRY_SECONDS <= 0:
        return

    def loop():
        time.sleep(15)  # Start abwarten
        while True:
            try:
                with SessionLocal() as db:
                    retry_pending_uploads(db)
            except Exception:  # noqa: BLE001
                log.exception("Upload-Wiederholung fehlgeschlagen")
            time.sleep(config.UPLOAD_RETRY_SECONDS)

    threading.Thread(target=loop, name="upload-retry", daemon=True).start()
