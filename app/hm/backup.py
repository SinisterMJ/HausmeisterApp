"""Wöchentliche Datensicherung in die Nextcloud (gleicher Benutzer wie die Protokoll-Ablage).

Ablage in <BACKUP_FOLDER> (Standard „Hausmeister-App-Backup“), bewusst NICHT im geteilten NEXTCLOUD_FOLDER:
  JJJJMMTT_HHMM_datenbank.dump   pg_dump im Custom-Format (alle Tabellen inkl. Konten, Audit-Log)
  JJJJMMTT_HHMM_bilder.tar.gz    Titelbilder der Liegenschaften und Profilfotos
  Fotos/<einsatz-id>/…           Einsatz-Fotos, inkrementell: jede Datei wird nur einmal hochgeladen
  LIESMICH.txt                   Kurzanleitung zur Wiederherstellung
PDFs und CSVs liegen ohnehin unter NEXTCLOUD_FOLDER (Protokolle/, Arbeitszeiten_Liegenschaften/).

Zeitplan: BACKUP_WEEKDAY/BACKUP_HOUR (Standard Sonntag 3 Uhr). War der Container zur geplanten Zeit aus,
läuft die Sicherung beim nächsten Start nach. Scheitert sie, wird es stündlich erneut versucht und einmal je
Termin eine Mail an NOTIFY_EMAIL geschickt. Ältere Stände über BACKUP_KEEP hinaus werden gelöscht.

Von Hand:  docker compose exec app python -m hm.backup run
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy.engine import make_url

from . import config, nextcloud
from .models import SessionLocal, utcnow

log = logging.getLogger("hm.backup")
STATE = config.BACKUP_DIR / "status.json"
INDEX = config.BACKUP_DIR / "fotos_gesichert.txt"   # bereits hochgeladene Fotos (relativ zu PHOTO_DIR)
PHOTOS = "Fotos"
_SET_RE = re.compile(r"^(\d{8}_\d{4})_(datenbank\.dump|bilder\.tar\.gz)$")
LOCK = config.BACKUP_DIR / ".lock"   # Dateisperre: auch gegen einen parallelen Aufruf per Kommandozeile

README = """Hausmeister-App – Datensicherung
================================

Dieser Ordner enthält die wöchentliche Sicherung. NICHT teilen: die Datenbank enthält alle Konten
(Passwort-Hashes), Einsätze und das Audit-Log.

  JJJJMMTT_HHMM_datenbank.dump   Datenbank (pg_dump, Custom-Format)
  JJJJMMTT_HHMM_bilder.tar.gz    Titelbilder und Profilfotos
  Fotos/<einsatz-id>/            Einsatz-Fotos (werden laufend ergänzt, nie gelöscht)
PDFs und CSVs liegen im Protokoll-Ordner der App (Protokolle/, Arbeitszeiten_Liegenschaften/).

Wiederherstellen (im Ordner mit docker-compose.yml, App gestoppt, Datenbank läuft):
  docker compose stop app
  docker compose exec -T db pg_restore -U hausmeister -d hausmeister --clean --if-exists --no-owner < JJJJMMTT_HHMM_datenbank.dump
  Bilder und Fotos ins Volume „appdata“ kopieren:
    bilder.tar.gz entpacken  → /data/titles, /data/staff
    Ordner Fotos/            → /data/photos
    Protokolle/*/*.pdf (+ .tsr) → /data/exports/pdf   (optional, für die Downloads im Admin-Bereich)
  docker compose start app
Details: README.md der App, Abschnitt „Datensicherung“.
"""


# ---------------------------------------------------------------- Zustand

def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    tmp.replace(STATE)


def _parse(v: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(v) if v else None
    except ValueError:
        return None


def last_slot(now: datetime | None = None) -> datetime:
    """Letzter geplanter Termin (Ortszeit) bis einschließlich jetzt."""
    now = (now or utcnow()).astimezone(config.TZ)
    slot = now.replace(hour=config.BACKUP_HOUR, minute=0, second=0, microsecond=0)
    slot -= timedelta(days=(now.weekday() - config.BACKUP_WEEKDAY) % 7)
    if slot > now:
        slot -= timedelta(days=7)
    return slot


def next_slot(now: datetime | None = None) -> datetime:
    return last_slot(now) + timedelta(days=7)


def is_due(now: datetime | None = None) -> bool:
    now = now or utcnow()
    st = load_state()
    ok, tried = _parse(st.get("last_ok")), _parse(st.get("last_attempt"))
    if ok and ok >= last_slot(now):
        return False
    return not (tried and now - tried < timedelta(hours=1))   # nach Fehler stündlich


def enabled() -> bool:
    return config.BACKUP_ENABLED and config.nextcloud_enabled()


def _acquire():
    f = LOCK.open("w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


# ---------------------------------------------------------------- Bausteine

def _check_folder() -> None:
    nc, bk = config.NEXTCLOUD_FOLDER.strip("/"), config.BACKUP_FOLDER.strip("/")
    if bk == nc or bk.startswith(nc + "/"):
        raise RuntimeError(f"BACKUP_FOLDER „{bk}“ liegt im geteilten Ablage-Ordner „{nc}“ – bitte einen eigenen Ordner wählen")


def dump_db(out: Path) -> None:
    u = make_url(config.DATABASE_URL)
    env = {**os.environ, "PGHOST": u.host or "localhost", "PGPORT": str(u.port or 5432),
           "PGUSER": u.username or "", "PGPASSWORD": u.password or "", "PGDATABASE": u.database or ""}
    r = subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--file", str(out)],
                       env=env, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"pg_dump fehlgeschlagen: {(r.stderr or r.stdout).strip()[:500]}")


def pack_images(out: Path) -> None:
    with tarfile.open(out, "w:gz") as tar:
        for d in (config.TITLE_DIR, config.STAFF_DIR):
            if d.is_dir():
                tar.add(d, arcname=d.name)


def _mirror_photos(c: httpx.Client) -> tuple[int, int]:
    """Lädt Einsatz-Fotos hoch, die noch nicht gesichert sind. Rückgabe: (neu, gesamt)."""
    if PHOTOS not in nextcloud.list_names(c, (config.BACKUP_FOLDER,)):
        INDEX.unlink(missing_ok=True)   # Ordner fehlt (z. B. von Hand gelöscht) → alles neu hochladen
    done = set(INDEX.read_text().split()) if INDEX.is_file() else set()
    files = sorted(p for p in config.PHOTO_DIR.glob("*/*.jpg") if p.is_file())
    new = 0
    with INDEX.open("a") as idx:
        for p in files:
            rel = f"{p.parent.name}/{p.name}"
            if rel in done:
                continue
            nextcloud.put_file(c, p, (config.BACKUP_FOLDER, PHOTOS, p.parent.name))
            idx.write(rel + "\n")
            idx.flush()   # Abbruch mittendrin: Geschafftes bleibt vermerkt
            new += 1
    return new, len(files)


def _prune(c: httpx.Client) -> list[str]:
    """Behält die neuesten BACKUP_KEEP Stände (Datenbank + Bilder), löscht ältere."""
    names = nextcloud.list_names(c, (config.BACKUP_FOLDER,))
    stamps = sorted({m.group(1) for n in names if (m := _SET_RE.match(n))}, reverse=True)
    old = set(stamps[config.BACKUP_KEEP:])
    gone = [n for n in names if (m := _SET_RE.match(n)) and m.group(1) in old]
    for n in gone:
        nextcloud.delete(c, (config.BACKUP_FOLDER, n))
    return gone


# ---------------------------------------------------------------- Ablauf

def run() -> dict:
    """Eine Sicherung erstellen und hochladen. Wirft bei Fehlern; der Zustand steht in status.json."""
    if not config.nextcloud_enabled():
        raise RuntimeError("Nextcloud ist nicht konfiguriert")
    lock = _acquire()
    if not lock:
        raise RuntimeError("Es läuft bereits eine Sicherung")
    st = load_state()
    started = utcnow()
    st.update(last_attempt=started.isoformat(), running=True)
    _save_state(st)
    stamp = started.astimezone(config.TZ).strftime("%Y%m%d_%H%M")
    dump, images = config.BACKUP_DIR / f"{stamp}_datenbank.dump", config.BACKUP_DIR / f"{stamp}_bilder.tar.gz"
    try:
        _check_folder()
        dump_db(dump)
        pack_images(images)
        readme = config.BACKUP_DIR / "LIESMICH.txt"
        readme.write_text(README)
        with nextcloud.client() as c:
            for f in (dump, images, readme):
                nextcloud.put_file(c, f, (config.BACKUP_FOLDER,))
            new, total = _mirror_photos(c)
            pruned = _prune(c)
        info = {"files": [dump.name, images.name], "db_bytes": dump.stat().st_size,
                "images_bytes": images.stat().st_size, "photos_new": new, "photos_total": total,
                "pruned": pruned, "seconds": round((utcnow() - started).total_seconds())}
        st.update(last_ok=utcnow().isoformat(), last_error="", last_info=info)
        log.info("Sicherung %s hochgeladen nach %s: Datenbank %d KB, %d neue Fotos (%d gesamt), %d alte Dateien entfernt",
                 stamp, config.BACKUP_FOLDER, info["db_bytes"] // 1024, new, total, len(pruned))
        return info
    except Exception as e:
        st["last_error"] = f"{e.__class__.__name__}: {e}" if isinstance(e, httpx.HTTPError) else str(e)
        log.error("Sicherung fehlgeschlagen: %s", st["last_error"])
        raise
    finally:
        st["running"] = False
        _save_state(st)
        for f in (dump, images):
            f.unlink(missing_ok=True)
        lock.close()   # gibt die Sperre frei


def _notify_failure() -> None:
    """Einmal je Termin eine Mail an NOTIFY_EMAIL, wenn die Sicherung scheitert."""
    st = load_state()
    slot = last_slot().isoformat()
    if st.get("mailed_slot") == slot:
        return
    from .mailer import send_mail
    with SessionLocal() as db:
        send_mail(db, "Hausmeister-App: Datensicherung fehlgeschlagen",
                  f"Die wöchentliche Datensicherung in die Nextcloud ({config.BACKUP_FOLDER}) ist fehlgeschlagen.\n\n"
                  f"Fehler: {st.get('last_error', '?')}\n"
                  f"Letzte erfolgreiche Sicherung: {st.get('last_ok') or 'noch keine'}\n\n"
                  "Die App versucht es stündlich erneut. Status: Admin-Bereich → Datensicherung.")
    st["mailed_slot"] = slot
    _save_state(st)


def run_in_background() -> bool:
    """Für den Admin-Knopf. False, wenn schon eine Sicherung läuft."""
    probe = _acquire()
    if not probe:
        return False
    probe.close()

    def job():
        try:
            run()
        except Exception:  # noqa: BLE001 – steht in status.json und im Log
            pass

    threading.Thread(target=job, name="backup-manual", daemon=True).start()
    return True


def start_worker() -> None:
    """Prüft alle 10 Minuten, ob die wöchentliche Sicherung fällig ist."""
    if not enabled():
        return
    st = load_state()
    if st.get("running"):   # Container wurde während einer Sicherung beendet
        st["running"] = False
        _save_state(st)

    def loop():
        time.sleep(60)  # Start abwarten
        while True:
            try:
                if is_due():
                    try:
                        run()
                    except Exception:  # noqa: BLE001
                        _notify_failure()
            except Exception:  # noqa: BLE001
                log.exception("Sicherungs-Zeitplan fehlgeschlagen")
            time.sleep(600)

    threading.Thread(target=loop, name="backup", daemon=True).start()
    log.info("Datensicherung: wöchentlich, nächster Termin %s → Nextcloud/%s",
             next_slot().strftime("%a %d.%m. %H:%M"), config.BACKUP_FOLDER)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if sys.argv[1:] != ["run"]:
        print("Aufruf: python -m hm.backup run")
        sys.exit(2)
    try:
        print(json.dumps(run(), ensure_ascii=False, indent=1))
    except Exception as e:  # noqa: BLE001
        print(f"Fehler: {e}", file=sys.stderr)
        sys.exit(1)
