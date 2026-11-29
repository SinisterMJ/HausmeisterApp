"""Gemeinsame Bausteine der Web-Oberfläche (MitarbeiterInnen-Bereich in main.py, Verwaltung in admin.py):
Templates, Weiterleitungen, DB-Sitzung pro Anfrage, angemeldetes Konto."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import auth, config, i18n, services, util
from .models import SessionLocal, Visit
from .schedule import MONTHS, RECURRENCE_CHOICES

APP_DIR = Path(__file__).parent
STATIC_DIR = APP_DIR / "static"


def _asset_version() -> str:
    """Kurzer Hash über alle statischen Dateien – ändert sich bei jedem Update, das sie betrifft."""
    h = hashlib.sha256(config.BRAND_COLOR.encode())  # andere Farbe → neue Icons/Seiten im Offline-Cache
    for f in sorted(STATIC_DIR.rglob("*")):
        if f.is_file():
            h.update(f.relative_to(STATIC_DIR).as_posix().encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:10]


ASSET_V = _asset_version()

env = services.jinja_env()
env.globals.update(config=config, PERMS=auth.PERMS, B=config.BASE_PATH, S=f"{config.BASE_PATH}/static/v/{ASSET_V}", MONTHS=MONTHS, RECURRENCE_CHOICES=RECURRENCE_CHOICES,
                   FREE_MODES=util.FREE_MODES)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def redir(path: str, status_code: int = 303) -> RedirectResponse:
    """Redirect innerhalb der App – berücksichtigt BASE_PATH."""
    return RedirectResponse(config.BASE_PATH + path if path.startswith("/") else path, status_code)


def render(name: str, request: Request, status_code: int = 200, **ctx) -> HTMLResponse:
    user = getattr(request.state, "user", None)
    ctx.setdefault("user", user)
    ctx.setdefault("staff_name", user.name if user and not user.backoffice else "")
    # Admin bleibt deutsch; die MitarbeiterInnen-Oberfläche folgt Cookie bzw. Browsersprache
    admin = name.startswith("admin/") or ctx.get("admin", False)
    ctx = {**i18n.context("de" if admin else i18n.request_lang(request)), "admin": admin, **ctx}
    return HTMLResponse(env.get_template(name).render(request=request, **ctx), status_code=status_code)


def lang_of(request: Request) -> str:
    return i18n.request_lang(request)


def err(request: Request, status: int, key: str) -> HTTPException:
    """Fehlermeldung für die MitarbeiterInnen-Oberfläche in deren Sprache."""
    return HTTPException(status, i18n.text(lang_of(request), f"err.{key}"))


@dataclass(frozen=True)
class User:
    """Angemeldetes Konto (losgelöst von der DB-Sitzung, für Middleware und Templates)."""
    id: int
    name: str
    username: str
    is_admin: bool
    must_change_pw: bool
    photo: str
    is_office: bool = False
    perms: frozenset = frozenset()

    @property
    def backoffice(self) -> bool:
        """Admin oder Objektleitung: arbeitet im Verwaltungsbereich, startet keine Einsätze."""
        return self.is_admin or self.is_office

    def can(self, perm: str) -> bool:
        return self.is_admin or (self.is_office and perm in self.perms)


def get_visit(db, vid: str, request: Request | None = None) -> Visit:
    """Einsatz laden. Mit request: nur eigene Einsätze (Admin: alle). Fremde → 404 wie „gibt es nicht“."""
    v = db.get(Visit, vid)
    user = request.state.user if request else None
    if not v or (user and not user.backoffice and v.staff_id != user.id):
        raise err(request, 404, "visit_not_found") if request else HTTPException(404, "Einsatz nicht gefunden")
    return v
