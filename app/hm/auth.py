"""Anmeldung: Konten, Passwörter (scrypt), Sitzungen, Schutz gegen Durchprobieren.

* MitarbeiterInnen melden sich als „Vorname.Nachname“ an (Groß-/Kleinschreibung egal) – mit dem
  Startpasswort vom Admin, das beim ersten Login geändert werden muss.
* Das Konto „admin“: Passwort kommt bei jedem Start aus ADMIN_PASSWORD (.env) und lässt sich in der App
  nicht ändern. Leer = Anmelden als „admin“ nicht möglich.
* Sitzung = zufälliges Token im Cookie (HttpOnly), in der DB liegt nur dessen SHA-256. Gleitende
  Laufzeit SESSION_DAYS – lang, weil die App offline arbeitet und Übertragungen später nachholt.

Weitere Admin-Konten (persönlich, z. B. für die Geschäftsführung) = Konten mit is_admin. Das generische
Konto „admin“ bleibt davon unberührt.

Notfall (Passwort eines persönlichen Admin-Kontos vergessen – „admin“ selbst: ADMIN_PASSWORD in der .env):
    docker exec -it hausmeister-app python -m hm.auth reset-admin <benutzername>
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import sys
import time
import unicodedata
from datetime import timedelta

from sqlalchemy import delete, func, select

from . import config
from .models import AuthSession, Staff, utcnow

log = logging.getLogger("hm.auth")
COOKIE = "hm_session"
ADMIN_USER = "admin"
MIN_PASSWORD = 8

# Rechte der Objektleitung (Ebene 2) – vom Admin je Konto vergeben, gelten für alle Liegenschaften.
# Alles, was hier nicht steht, darf nur der Admin (Liegenschaften, QR-Codes, Konten, Anbindungen …).
PERMS = {
    "tasks": "Aufgaben, Intervalle & Bereiche anlegen, bearbeiten, sortieren",
    "meters": "Zähler pflegen",
    "reports": "Einsätze, Protokolle (PDF), CSV-Auswertungen & Mail-Log einsehen",
    "delete": "Löschen erlaubt (Aufgaben, Bereiche, Zähler – im Rahmen der übrigen Rechte)",
}
DEFAULT_OFFICE_PERMS = ("tasks", "meters", "reports")   # Löschen nur, wenn ausdrücklich freigegeben


def parse_perms(value: str) -> frozenset[str]:
    return frozenset(p for p in (value or "").split(",") if p in PERMS)


def format_perms(perms) -> str:
    return ",".join(p for p in PERMS if p in set(perms))

# ---------------------------------------------------------------- Passwörter

_N, _R, _P = 2 ** 14, 8, 1


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password(secrets.token_hex(8))  # gleiche Laufzeit, auch wenn es den Benutzer nicht gibt


def password_problem(pw: str, old: str = "") -> str | None:
    """Schlüssel der i18n-Fehlermeldung oder None."""
    if len(pw) < MIN_PASSWORD:
        return "pw.too_short"
    if old and pw == old:
        return "pw.same_as_old"
    return None


def suggest_password() -> str:
    """Startpasswort-Vorschlag für den Admin: gut vorlesbar, z. B. „hafo-kemi-4821“."""
    cons, vow = "bdfghkmnprstvz", "aeiou"
    syl = lambda: secrets.choice(cons) + secrets.choice(vow) + secrets.choice(cons) + secrets.choice(vow)  # noqa: E731
    return f"{syl()}-{syl()}-{secrets.randbelow(9000) + 1000}"


# ---------------------------------------------------------------- Benutzernamen

_TRANS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


def _part(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.translate(_TRANS)).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9-]", "", s)


def make_username(db, name: str, exclude_id: int | None = None) -> str:
    """„Anna Maria Müller-Lüdenscheidt“ → „AnnaMaria.Mueller-Luedenscheidt“ (eindeutig, ggf. mit Ziffer)."""
    words = [w for w in name.split() if _part(w)]
    if not words:
        base = "user"
    elif len(words) == 1:
        base = _part(words[0])
    else:
        base = "".join(_part(w) for w in words[:-1]) + "." + _part(words[-1])
    cand, n = base, 2
    while True:
        q = select(Staff.id).where(func.lower(Staff.username) == cand.lower())
        if exclude_id:
            q = q.where(Staff.id != exclude_id)
        if not db.scalar(q):
            return cand
        cand, n = f"{base}{n}", n + 1


def find_user(db, username: str) -> Staff | None:
    return db.scalar(select(Staff).where(func.lower(Staff.username) == username.strip().lower()))


def ensure_accounts(db) -> None:
    """Beim Start: Benutzernamen für alte Datensätze vergeben, Admin-Konto anlegen."""
    for s in db.scalars(select(Staff).where(Staff.username.is_(None))):
        s.username = make_username(db, s.name, s.id)
        db.flush()
        log.info("Benutzername vergeben: %s → %s (Startpasswort im Admin-Bereich setzen)", s.name, s.username)
    existing = find_user(db, ADMIN_USER)
    if existing and not existing.is_admin:
        raise RuntimeError("Es gibt schon ein Konto „admin“ ohne Admin-Rechte – bitte umbenennen.")
    if not existing:   # generisches Admin-Konto – unabhängig von persönlichen Admin-Konten
        existing = Staff(name="Admin", username=ADMIN_USER, password_hash="", is_admin=True)
        db.add(existing)
        log.info("Admin-Konto „admin“ angelegt")
    # Passwort von „admin“ kommt ausschließlich aus der .env – bei jedem Start abgleichen
    existing.must_change_pw = False
    changed = False
    if config.ADMIN_PASSWORD and not verify_password(config.ADMIN_PASSWORD, existing.password_hash):
        changed = bool(existing.password_hash)
        existing.password_hash = hash_password(config.ADMIN_PASSWORD)
    elif not config.ADMIN_PASSWORD:
        if existing.password_hash:
            changed = True
            log.warning("ADMIN_PASSWORD ist leer – Anmelden als „admin“ ist deaktiviert")
        else:
            log.warning("ADMIN_PASSWORD ist leer – Anmelden als „admin“ ist nicht möglich")
        existing.password_hash = ""
    db.commit()
    if changed:   # Passwort in der .env geändert → überall abmelden
        end_other_sessions(db, existing.id)
        log.info("Passwort von „admin“ aus ADMIN_PASSWORD übernommen – alle admin-Sitzungen beendet")


# ---------------------------------------------------------------- Sitzungen

def _token_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db, staff: Staff) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(id=_token_id(token), staff_id=staff.id))
    db.commit()
    return token


def session_staff(db, token: str | None) -> Staff | None:
    """Angemeldetes Konto zum Cookie – oder None (abgelaufen, abgemeldet, deaktiviert)."""
    if not token:
        return None
    s = db.get(AuthSession, _token_id(token))
    if not s:
        return None
    now = utcnow()
    if now - s.last_seen > timedelta(days=config.SESSION_DAYS):
        db.delete(s)
        db.commit()
        return None
    staff = db.get(Staff, s.staff_id)
    if not staff or not staff.active:
        return None
    if now - s.last_seen > timedelta(hours=12):   # gleitende Laufzeit, aber nicht bei jedem Request schreiben
        s.last_seen = now
        db.commit()
    return staff


def end_session(db, token: str | None) -> None:
    if token:
        db.execute(delete(AuthSession).where(AuthSession.id == _token_id(token)))
        db.commit()


def end_other_sessions(db, staff_id: int, keep_token: str | None = None) -> None:
    """Nach Passwortänderung/-reset bzw. Deaktivierung: alle (anderen) Geräte abmelden."""
    q = delete(AuthSession).where(AuthSession.staff_id == staff_id)
    if keep_token:
        q = q.where(AuthSession.id != _token_id(keep_token))
    db.execute(q)
    db.commit()


def set_password(db, staff: Staff, pw: str, *, must_change: bool) -> None:
    staff.password_hash = hash_password(pw)
    staff.must_change_pw = must_change
    db.commit()


# ---------------------------------------------------------------- Durchprobieren bremsen

_FAILS: dict[str, list[float]] = {}
MAX_FAILS, WINDOW_S = 5, 300


def _key(username: str, ip: str) -> str:
    return f"{username.strip().lower()}|{ip}"


def locked(username: str, ip: str) -> bool:
    now = time.monotonic()
    hits = [t for t in _FAILS.get(_key(username, ip), []) if now - t < WINDOW_S]
    _FAILS[_key(username, ip)] = hits
    return len(hits) >= MAX_FAILS


def login(db, username: str, password: str, ip: str) -> Staff | None:
    """Prüft Benutzer + Passwort. None bei Fehler (Grund wird bewusst nicht verraten)."""
    staff = find_user(db, username)
    ok = verify_password(password, staff.password_hash if staff and staff.password_hash else _DUMMY)
    if staff and ok and staff.active:
        _FAILS.pop(_key(username, ip), None)
        return staff
    _FAILS.setdefault(_key(username, ip), []).append(time.monotonic())
    if len(_FAILS) > 10000:   # Speicher begrenzen
        _FAILS.clear()
    return None


# ---------------------------------------------------------------- Notfall-Kommando

def _cli(argv: list[str]) -> int:
    from .models import SessionLocal, init_db
    if argv[:1] != ["reset-admin"]:
        print(__doc__)
        return 2
    init_db()
    with SessionLocal() as db:
        ensure_accounts(db)
        if len(argv) < 2 or argv[1].lower() == ADMIN_USER:
            print("Das Passwort von „admin“ kommt aus ADMIN_PASSWORD in der .env – dort ändern und Container neu starten.\n"
                  "Für persönliche Admin-Konten: reset-admin <benutzername>")
            return 2
        admin = find_user(db, argv[1])
        if not admin or not admin.is_admin:
            print("Kein Admin-Konto mit diesem Benutzernamen.")
            return 1
        pw = suggest_password()
        set_password(db, admin, pw, must_change=True)
        end_other_sessions(db, admin.id)
        print(f"Admin-Konto „{admin.username}“: neues Startpasswort {pw} (beim nächsten Login ändern)")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(_cli(sys.argv[1:]))
