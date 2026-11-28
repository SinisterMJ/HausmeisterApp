"""Wiederholungslogik (schedule.py): KW-Grenzen, Saison, Monatsenden, Übertrag."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from hm.schedule import (_add_months, due_tasks, in_season, last_occurrence_before, next_occurrence,
                         occurrences, week_bounds)

D = date.fromisoformat
# Referenzwoche für due_tasks: Do 26.11.2026, KW 48 = Mo 23.11. – So 29.11.
TODAY = D("2026-11-26")


def task(id=1, kind="weeks", n=1, start="2026-11-02", created="2026-11-01", season=(None, None), active=True):
    return SimpleNamespace(id=id, rec_kind=kind, rec_interval=n, start_date=D(start), created_on=D(created),
                           season_from=season[0], season_to=season[1], active=active)


def due(t, done=(), today=TODAY):
    """Ergebnis von due_tasks für eine einzelne Aufgabe: (Fälligkeit, Übertrag) oder None."""
    res = due_tasks([t], {t.id: [D(d) for d in done]}, today)
    assert len(res) <= 1
    return (res[0].occurrence.isoformat(), res[0].carried_over) if res else None


# ---------------------------------------------------------------- Kalender-Grundlagen

@pytest.mark.parametrize("day", ["2026-11-23", "2026-11-26", "2026-11-29"])
def test_week_bounds_monday_to_sunday(day):
    assert week_bounds(D(day)) == (D("2026-11-23"), D("2026-11-29"))


def test_week_bounds_across_year_end():
    assert week_bounds(D("2027-01-01")) == (D("2026-12-28"), D("2027-01-03"))


@pytest.mark.parametrize("start,months,expected", [
    ("2026-01-31", 1, "2026-02-28"),
    ("2028-01-31", 1, "2028-02-29"),   # Schaltjahr
    ("2026-01-31", 3, "2026-04-30"),
    ("2026-12-15", 1, "2027-01-15"),   # Jahreswechsel
    ("2026-08-31", 6, "2027-02-28"),
    ("2026-03-31", 12, "2027-03-31"),
])
def test_add_months_clamps_to_month_end(start, months, expected):
    assert _add_months(D(start), months) == D(expected)


# ---------------------------------------------------------------- Saison

@pytest.mark.parametrize("month,inside", [(3, False), (4, True), (7, True), (10, True), (11, False)])
def test_season_within_year(month, inside):
    assert in_season(task(season=(4, 10)), date(2026, month, 15)) is inside


@pytest.mark.parametrize("month,inside", [(10, False), (11, True), (12, True), (1, True), (2, True), (3, False)])
def test_season_across_year_end(month, inside):
    assert in_season(task(season=(11, 2)), date(2026, month, 15)) is inside


def test_no_season_means_all_year():
    assert all(in_season(task(), date(2026, m, 1)) for m in range(1, 13))


# ---------------------------------------------------------------- Fälligkeiten

def test_monthly_from_31st_does_not_drift():
    """Jeder Termin wird vom Starttag aus gerechnet: nach dem 28.02. kommt wieder der 31.03., nicht der 28.03."""
    t = task(kind="months", start="2026-01-31")
    assert occurrences(t, D("2026-01-01"), D("2026-07-31")) == [D(x) for x in (
        "2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31", "2026-06-30", "2026-07-31")]


@pytest.mark.parametrize("n", [1, 2, 3, 4, 6, 12])
@pytest.mark.parametrize("start_day", [1, 15, 28, 29, 30, 31])
def test_monthly_matches_brute_force(n, start_day):
    """Die Startschätzung in occurrences() darf keinen Termin überspringen – Vergleich mit stumpfem Durchzählen,
    auch für Fenster, die Jahre nach dem Start liegen."""
    start = date(2019, 1, start_day) if start_day <= 28 else date(2019, 3, start_day)
    t = task(kind="months", n=n, start=start.isoformat())
    reference = [_add_months(start, k * n) for k in range(0, 200)]
    for lo, hi in [(D("2019-01-01"), D("2019-12-31")), (D("2026-02-01"), D("2026-02-28")),
                   (D("2026-11-23"), D("2026-11-29")), (D("2026-07-15"), D("2027-08-14"))]:
        assert occurrences(t, lo, hi) == [d for d in reference if lo <= d <= hi], (lo, hi)


def test_weekly_interval_and_window_start():
    t = task(n=2, start="2026-11-02")
    assert occurrences(t, D("2026-11-01"), D("2026-12-31")) == [D(x) for x in (
        "2026-11-02", "2026-11-16", "2026-11-30", "2026-12-14", "2026-12-28")]
    assert occurrences(t, D("2026-11-03"), D("2026-11-20")) == [D("2026-11-16")]   # Fenster beginnt zwischen Terminen
    assert occurrences(t, D("2026-11-23"), D("2026-11-29")) == []                  # Woche ohne Termin
    assert occurrences(t, D("2026-10-01"), D("2026-10-31")) == []                  # vor dem Start


def test_days_interval():
    t = task(kind="days", n=3, start="2026-11-01")
    assert occurrences(t, D("2026-11-23"), D("2026-11-28")) == [D("2026-11-25"), D("2026-11-28")]


def test_once():
    t = task(kind="once", n=0, start="2026-11-25")
    assert occurrences(t, D("2026-11-23"), D("2026-11-29")) == [D("2026-11-25")]
    assert occurrences(t, D("2026-11-26"), D("2026-12-31")) == []


def test_occurrences_skip_paused_season():
    t = task(start="2026-01-05", season=(4, 10))
    assert occurrences(t, D("2026-11-01"), D("2026-11-30")) == []
    assert occurrences(t, D("2026-10-19"), D("2026-11-08")) == [D("2026-10-19"), D("2026-10-26")]


def test_occurrences_season_across_year_end():
    t = task(start="2026-11-02", season=(11, 2))
    assert occurrences(t, D("2027-01-11"), D("2027-01-17")) == [D("2027-01-11")]
    assert occurrences(t, D("2027-03-01"), D("2027-03-31")) == []


def test_last_and_next_occurrence():
    t = task(start="2026-11-02")
    assert last_occurrence_before(t, D("2026-11-23")) == D("2026-11-16")
    assert next_occurrence(t, D("2026-11-17")) == D("2026-11-23")
    assert next_occurrence(t, D("2026-11-23")) == D("2026-11-23")


def test_next_occurrence_jumps_over_paused_season():
    t = task(start="2026-01-05", season=(4, 10))
    assert next_occurrence(t, D("2026-11-01")) == D("2027-04-05")


# ---------------------------------------------------------------- KW-Ansicht und Übertrag (due_tasks)

def test_weekly_due_this_week():
    assert due(task(), done=["2026-11-16"]) == ("2026-11-23", False)


def test_weekly_done_this_week_is_gone():
    assert due(task(), done=["2026-11-23"]) is None


def test_weekly_missed_last_week_is_carried_over_once():
    """Übertrag: eine Zeile mit der aktuellen Fälligkeit, markiert als übertragen."""
    assert due(task()) == ("2026-11-23", True)


def test_no_carry_over_from_before_creation():
    assert due(task(created="2026-11-20")) == ("2026-11-23", False)


def test_biweekly_off_week():
    t = task(n=2, start="2026-11-02")   # Termine 02.11., 16.11., 30.11.
    assert due(t, done=["2026-11-16"]) is None
    assert due(t) == ("2026-11-16", True)   # in der Woche ohne Termin wird nur der verpasste übertragen


def test_monthly_missed_is_carried_into_next_month():
    t = task(kind="months", start="2026-10-31", created="2026-10-01")   # nächster Termin 30.11. = nächste KW
    assert due(t) == ("2026-10-31", True)
    assert due(t, done=["2026-10-31"]) is None


def test_monthly_31st_due_in_february_week():
    t = task(kind="months", start="2026-01-31", created="2026-01-01")
    assert due(t, done=["2026-01-31"], today=D("2026-02-25")) == ("2026-02-28", False)
    assert due(t, done=["2026-02-28"], today=D("2026-03-31")) == ("2026-03-31", False)


def test_once_due_and_carried_until_done():
    assert due(task(kind="once", n=0, start="2026-11-25")) == ("2026-11-25", False)
    assert due(task(kind="once", n=0, start="2026-11-10")) == ("2026-11-10", True)
    assert due(task(kind="once", n=0, start="2026-11-10"), done=["2026-11-10"]) is None
    assert due(task(kind="once", n=0, start="2026-12-10")) is None   # noch nicht dran


def test_daily_shows_latest_occurrence_without_carry_over():
    t = task(kind="days", n=1, start="2026-11-01")
    assert due(t) == ("2026-11-26", False)                    # nichts erledigt – trotzdem kein Übertrag
    assert due(t, done=["2026-11-25"]) == ("2026-11-26", False)
    assert due(t, done=["2026-11-26"]) is None


def test_every_three_days_looks_back_to_last_occurrence():
    t = task(kind="days", n=3, start="2026-11-01")   # … 22.11., 25.11., 28.11.
    assert due(t) == ("2026-11-25", False)
    assert due(t, done=["2026-11-25"]) is None


def test_daily_not_due_before_first_occurrence_this_week():
    t = task(kind="days", n=7, start="2026-11-27")
    assert due(t) is None


def test_inactive_task_is_never_due():
    assert due(task(active=False)) is None


def test_seasonal_task_paused_after_season_when_last_done():
    t = task(start="2026-01-05", created="2026-01-01", season=(4, 10))
    assert due(t, done=["2026-10-26"]) is None


def test_seasonal_task_across_year_end_is_due_in_january():
    t = task(start="2026-11-02", created="2026-11-01", season=(11, 2))
    assert due(t, done=["2027-01-04"], today=D("2027-01-13")) == ("2027-01-11", False)


def test_several_tasks_keep_order_and_independence():
    tasks = [task(id=1), task(id=2, n=2), task(id=3, active=False)]
    res = due_tasks(tasks, {1: [D("2026-11-16")], 2: [D("2026-11-16")]}, TODAY)
    assert [(r.task_id, r.occurrence, r.carried_over) for r in res] == [(1, D("2026-11-23"), False)]


def test_done_occurrences_of_other_tasks_do_not_count():
    res = due_tasks([task(id=1)], {2: [TODAY + timedelta(days=30)]}, TODAY)
    assert [(r.task_id, r.carried_over) for r in res] == [(1, True)]
