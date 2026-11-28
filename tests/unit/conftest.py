"""Gemeinsame Einrichtung der Unit-Tests.

Die Umgebung wird gesetzt, BEVOR ein hm-Modul importiert wird: config liest sie beim Import.
Statt PostgreSQL läuft eine SQLite-Datei in einem temporären Ordner, der auch als DATA_DIR dient."""
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="hm-unit-"))
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_TMP / 'test.db'}",
    "DATA_DIR": str(_TMP / "data"),
    "TZ_NAME": "Europe/Berlin",
    "BASE_PATH": "",
    "BASE_URL": "http://test.local",
    "SEED_DEMO": "false",
    "ADMIN_PASSWORD": "",
    # nichts nach außen: keine Mails, keine Nextcloud, keine Hintergrund-Jobs
    "SMTP_HOST": "", "NOTIFY_EMAIL": "",
    "NEXTCLOUD_URL": "", "NEXTCLOUD_USER": "", "NEXTCLOUD_APP_PASSWORD": "",
})

import pytest  # noqa: E402

from hm import config, models  # noqa: E402


@pytest.fixture
def db():
    """Frische, leere Datenbank je Test."""
    config.ensure_dirs()
    models.Base.metadata.drop_all(models.engine)
    models.Base.metadata.create_all(models.engine)
    with models.SessionLocal() as s:
        yield s
