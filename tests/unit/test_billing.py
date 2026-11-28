"""Freikontingent Kleinreparaturen (util.compute_billing)."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from hm.models import MaterialEntry, Property, Visit, new_id
from hm.util import compute_billing

BERLIN = ZoneInfo("Europe/Berlin")


def utc(local_iso: str) -> datetime:
    """Ortszeit (Berlin) → UTC, so wie die App Zeitpunkte speichert."""
    return datetime.fromisoformat(local_iso).replace(tzinfo=BERLIN).astimezone(timezone.utc)


def prop(db, mode="none", minutes=0) -> Property:
    p = Property(name="Musterstraße 12", free_mode=mode, free_minutes=minutes)
    db.add(p)
    db.commit()
    return p


def visit(db, p, started: str, repair: list[int] = (), status="locked") -> Visit:
    v = Visit(id=new_id(), property_id=p.id, staff_name="Alex Beispiel", status=status, started_at=utc(started))
    db.add(v)
    db.add_all(MaterialEntry(id=new_id(), visit_id=v.id, repair_minutes=m) for m in repair)
    db.commit()
    return v


def test_without_free_quota_everything_is_billable(db):
    p = prop(db)
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [20, 25], status="open"))
    assert (b.repair_minutes, b.free_available, b.free_used, b.billable) == (45, 0, 0, 45)


def test_per_visit_quota(db):
    p = prop(db, "per_visit", 30)
    visit(db, p, "2026-11-03 09:00", [30])   # frühere Einsätze spielen keine Rolle
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [45], status="open"))
    assert (b.free_total, b.used_before, b.free_available, b.free_used, b.billable) == (30, 0, 30, 30, 15)


def test_per_visit_quota_not_exhausted(db):
    p = prop(db, "per_visit", 30)
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [10], status="open"))
    assert (b.free_used, b.billable) == (10, 0)


def test_per_month_subtracts_earlier_visits_of_same_month(db):
    p = prop(db, "per_month", 30)
    visit(db, p, "2026-11-03 09:00", [12, 8])
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [15], status="open"))
    assert (b.free_total, b.used_before, b.free_available, b.free_used, b.billable) == (30, 20, 10, 10, 5)


def test_per_month_counts_only_locked_and_done(db):
    p = prop(db, "per_month", 30)
    visit(db, p, "2026-11-02 09:00", [10], status="done")
    visit(db, p, "2026-11-03 09:00", [10], status="locked")
    visit(db, p, "2026-11-04 09:00", [10], status="open")      # läuft noch
    visit(db, p, "2026-11-05 09:00", [10], status="aborted")   # abgebrochen
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [0], status="open"))
    assert b.used_before == 20


def test_per_month_ignores_later_visits(db):
    """Ein PDF darf sich nicht ändern, weil später im Monat noch ein Einsatz kam."""
    p = prop(db, "per_month", 30)
    v = visit(db, p, "2026-11-10 09:00", [15])
    visit(db, p, "2026-11-20 09:00", [25])
    assert compute_billing(db, v).used_before == 0


def test_per_month_ignores_other_properties(db):
    p, other = prop(db, "per_month", 30), prop(db, "per_month", 30)
    visit(db, other, "2026-11-03 09:00", [30])
    assert compute_billing(db, visit(db, p, "2026-11-10 09:00", [10], status="open")).used_before == 0


def test_per_month_boundary_is_local_midnight(db):
    """Monatsgrenze in Ortszeit: 01.11. 00:30 Uhr Berlin ist in UTC noch der 31.10. – zählt aber zum November."""
    p = prop(db, "per_month", 30)
    visit(db, p, "2026-10-31 23:30", [7])    # Oktober
    visit(db, p, "2026-11-01 00:30", [11])   # November (UTC: 31.10. 23:30)
    assert compute_billing(db, visit(db, p, "2026-11-10 09:00", [0], status="open")).used_before == 11


def test_per_month_boundary_in_summer_time(db):
    p = prop(db, "per_month", 30)
    visit(db, p, "2026-06-30 23:59", [7])
    visit(db, p, "2026-07-01 01:00", [11])   # UTC: 30.06. 23:00
    assert compute_billing(db, visit(db, p, "2026-07-15 09:00", [0], status="open")).used_before == 11


def test_per_month_quota_used_up(db):
    p = prop(db, "per_month", 30)
    visit(db, p, "2026-11-03 09:00", [50])
    b = compute_billing(db, visit(db, p, "2026-11-10 09:00", [20], status="open"))
    assert (b.used_before, b.free_available, b.free_used, b.billable) == (50, 0, 0, 20)


def test_text_uses_custom_note(db):
    p = prop(db, "per_month", 30)
    p.free_note = "laut Vertrag vom 01.01.2026"
    db.commit()
    assert compute_billing(db, visit(db, p, "2026-11-10 09:00", status="open")).text == "laut Vertrag vom 01.01.2026"
