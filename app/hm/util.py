"""Hilfsfunktionen: Zeitzonen, Dateinamen, Freikontingent."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select

from . import config
from .models import MaterialEntry, Property, Visit

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def slug(name: str) -> str:
    s = name.translate(_UMLAUTS)
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")
    return s or "Liegenschaft"


def property_tag(p: Property) -> str:
    """Eindeutige Kurzkennung einer Liegenschaft für Ordner- und Dateinamen, z. B. „L3“."""
    return f"L{p.id}"


def property_folder(p: Property) -> str:
    """Ordnername in der Nextcloud: lesbarer Name plus Kennung, z. B. „Musterstraße 12 (L3)“.
    Die Kennung macht ihn auch bei gleichnamigen Liegenschaften eindeutig. „/“ und „\\“ würden als
    Pfadtrenner gelesen bzw. von der Nextcloud abgelehnt und werden ersetzt."""
    name = re.sub(r"\s+", " ", re.sub(r"[/\\\x00-\x1f]+", "-", p.name)).strip(" .-")
    return f"{name or 'Liegenschaft'} ({property_tag(p)})"


def file_base(p: Property, day: date) -> str:
    """Dateinamen-Stamm für PDF und CSV: „JJJJMMTT_L3_Musterstrasse-12“."""
    return f"{day:%Y%m%d}_{property_tag(p)}_{slug(p.name)}"


def local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(config.TZ)


def fmt_dt(dt: datetime | None, with_seconds: bool = False) -> str:
    d = local(dt)
    if not d:
        return "–"
    return d.strftime("%d.%m.%Y %H:%M:%S" if with_seconds else "%d.%m.%Y %H:%M")


def fmt_time(dt: datetime | None) -> str:
    d = local(dt)
    return d.strftime("%H:%M") if d else "–"


def fmt_date(d: date | datetime | None) -> str:
    if d is None:
        return "–"
    if isinstance(d, datetime):
        d = local(d).date()
    return d.strftime("%d.%m.%Y")


def today_local() -> date:
    return datetime.now(config.TZ).date()


def parse_client_time(value: str | None) -> datetime | None:
    """Gerätezeit aus Header/Body (ms seit Epoch oder ISO)."""
    if not value:
        return None
    try:
        if str(value).isdigit():
            return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


FREE_MODES = {
    "none": "0 Min. – ab der 1. Minute kostenpflichtig",
    "per_visit": "Minuten pro Einsatz frei",
    "per_month": "Minuten pro Monat inkludiert",
}


def free_text(p: Property, lang: str = "de") -> str:
    from . import i18n
    if p.free_note:
        return p.free_note
    if p.free_mode in ("per_visit", "per_month"):
        return i18n.text(lang, f"free.{p.free_mode}", n=p.free_minutes)
    return i18n.text(lang, "free.none")


@dataclass
class Billing:
    repair_minutes: int
    free_total: int          # vertragliches Kontingent (Einsatz bzw. Monat)
    used_before: int         # im Monat bereits verbraucht (nur per_month)
    free_available: int      # für diesen Einsatz verfügbar
    free_used: int
    billable: int
    text: str


def compute_billing(db, visit: Visit) -> Billing:
    p = visit.property
    minutes = sum(m.repair_minutes or 0 for m in
                  db.scalars(select(MaterialEntry).where(MaterialEntry.visit_id == visit.id)))
    used_before = 0
    if p.free_mode == "per_month":
        start = local(visit.started_at)
        month_start = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        others = db.scalars(select(Visit).where(
            Visit.property_id == p.id, Visit.id != visit.id,
            Visit.status.in_(["locked", "done"]),
            Visit.started_at >= month_start.astimezone(timezone.utc),
            Visit.started_at < visit.started_at)).all()
        for o in others:
            used_before += sum(m.repair_minutes or 0 for m in
                               db.scalars(select(MaterialEntry).where(MaterialEntry.visit_id == o.id)))
        free_total = p.free_minutes
        available = max(0, free_total - used_before)
    elif p.free_mode == "per_visit":
        free_total = available = p.free_minutes
    else:
        free_total = available = 0
    free_used = min(minutes, available)
    return Billing(minutes, free_total, used_before, available, free_used,
                   max(0, minutes - available), free_text(p))
