"""Termin- und Wiederholungslogik der Aufgaben (KW-Ansicht, Saison, Übertrag).

Regeln:
- Eine Aufgabe ist in der aktuellen KW (Mo–So) fällig, wenn eine Fälligkeit (occurrence)
  in diese Woche fällt und in der Saison liegt.
- Bei Intervall in Tagen zählt die letzte Fälligkeit bis einschließlich heute.
- Übertrag: Ist die letzte Fälligkeit VOR der aktuellen Woche noch offen (kein "done"
  mit occurrence >= dieser Fälligkeit), rutscht sie nach oben (carried_over=True).
  Gilt für einmalige Aufgaben und Intervalle ab 1 Woche – nicht für Tagesintervalle.
- Saisonfenster pausiert Fälligkeiten außerhalb (z. B. April–Oktober), auch über den
  Jahreswechsel (z. B. November–Februar).
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

RECURRENCE_CHOICES: list[tuple[str, str]] = (
    [("once:0", "Einmalig")]
    + [(f"days:{n}", "Täglich" if n == 1 else f"Alle {n} Tage") for n in range(1, 8)]
    + [(f"weeks:{n}", "Wöchentlich" if n == 1 else f"Alle {n} Wochen") for n in range(1, 5)]
    + [("months:1", "Monatlich"), ("months:2", "Alle 2 Monate"), ("months:3", "Alle 3 Monate"),
       ("months:4", "Alle 4 Monate"), ("months:6", "Halbjährlich"), ("months:12", "Jährlich")]
)
RECURRENCE_LABELS = dict(RECURRENCE_CHOICES)
MONTHS = ["", "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]


def recurrence_label(kind: str, interval: int) -> str:
    return RECURRENCE_LABELS.get(f"{kind}:{interval if kind != 'once' else 0}", f"{kind}/{interval}")


def week_bounds(d: date) -> tuple[date, date]:
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=6)


def in_season(task, d: date) -> bool:
    f, t = task.season_from, task.season_to
    if not f or not t:
        return True
    if f <= t:
        return f <= d.month <= t
    return d.month >= f or d.month <= t  # über Jahreswechsel


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def occurrences(task, lo: date, hi: date) -> list[date]:
    """Alle Fälligkeiten im Intervall [lo, hi] (inkl.), saisonbereinigt."""
    s = task.start_date
    out: list[date] = []
    if hi < s:
        return out
    kind, n = task.rec_kind, max(1, task.rec_interval or 1)
    if kind == "once":
        if lo <= s <= hi:
            out.append(s)
    elif kind in ("days", "weeks"):
        step = n if kind == "days" else 7 * n
        k = max(0, -(-((lo - s).days) // step))  # ceil
        d = s + timedelta(days=k * step)
        while d <= hi:
            out.append(d)
            d += timedelta(days=step)
    elif kind == "months":
        # grobe Startschätzung, dann vorwärts
        months_between = max(0, (lo.year - s.year) * 12 + lo.month - s.month - n)
        k = months_between // n
        while True:
            d = _add_months(s, k * n)
            if d > hi:
                break
            if d >= lo:
                out.append(d)
            k += 1
    return [d for d in out if in_season(task, d)]


def last_occurrence_before(task, before: date, lookback_days: int = 800) -> date | None:
    occ = occurrences(task, before - timedelta(days=lookback_days), before - timedelta(days=1))
    return occ[-1] if occ else None


def next_occurrence(task, on_or_after: date) -> date | None:
    occ = occurrences(task, on_or_after, on_or_after + timedelta(days=800))
    return occ[0] if occ else None


@dataclass
class DueTask:
    task_id: int
    occurrence: date
    carried_over: bool


def due_tasks(tasks, done_occurrences: dict[int, list[date]], today: date) -> list[DueTask]:
    """done_occurrences: task_id -> Liste der occurrence-Daten mit Status 'done'."""
    ws, we = week_bounds(today)
    result: list[DueTask] = []
    for t in tasks:
        if not t.active:
            continue
        done = done_occurrences.get(t.id, [])

        def is_done(occ: date) -> bool:
            return any(d >= occ for d in done)

        if t.rec_kind == "days":
            occ = [d for d in occurrences(t, ws, today)]
            if occ and not is_done(occ[-1]):
                result.append(DueTask(t.id, occ[-1], False))
            continue

        current = occurrences(t, ws, we)
        prev = last_occurrence_before(t, ws)
        if t.rec_kind == "once":
            if current and not is_done(current[0]):
                result.append(DueTask(t.id, current[0], False))
            elif prev and not is_done(prev):
                result.append(DueTask(t.id, prev, True))
            continue

        created = getattr(t, "created_on", None)
        if prev and created and prev < created:
            prev = None  # vor Anlage der Aufgabe gibt es nichts zu übertragen
        if prev and not is_done(prev):
            # Übertrag: eine Zeile, die Erledigung zählt für die aktuelle Fälligkeit mit
            result.append(DueTask(t.id, current[0] if current else prev, True))
        elif current and not is_done(current[0]):
            result.append(DueTask(t.id, current[0], False))
    return result
