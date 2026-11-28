"""Ablage in einer Nextcloud per WebDAV.

Konfiguration (.env):
  NEXTCLOUD_URL=https://mydomain.example/nextcloud
  NEXTCLOUD_USER=hausmeister-app           # Login-Name (am besten eigener Benutzer)
  NEXTCLOUD_APP_PASSWORD=xxxxx-xxxxx-…     # App-Passwort aus Einstellungen → Sicherheit
  NEXTCLOUD_FOLDER=Hausmeister-App

Struktur: <NEXTCLOUD_FOLDER>/Protokolle/<Liegenschaft> (L<id>)/<pdf> und
          <NEXTCLOUD_FOLDER>/Arbeitszeiten_Liegenschaften/<csv> (wird bei jedem Einsatzende ersetzt).
Ordner werden bei Bedarf per MKCOL angelegt.

Vor jedem Upload holt upload_stamped() einen RFC-3161-Zeitstempel (timestamping.py) und lädt
<datei>.tsr in denselben Ordner.
"""
from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx

from . import config, timestamping

log = logging.getLogger("hm.nextcloud")
_known_dirs: set[str] = set()


class NextcloudError(RuntimeError):
    pass


def client() -> httpx.Client:
    return httpx.Client(auth=(config.NEXTCLOUD_USER, config.NEXTCLOUD_APP_PASSWORD),
                        verify=config.NEXTCLOUD_VERIFY_TLS, timeout=60,
                        headers={"OCS-APIRequest": "true", "User-Agent": "Hausmeister-App"})


def _url(*parts: str) -> str:
    base = f"{config.NEXTCLOUD_URL}/remote.php/dav/files/{quote(config.NEXTCLOUD_USER)}"
    return base + "".join("/" + quote(p, safe="") for p in parts)


def _raise(r: httpx.Response, what: str) -> None:
    hint = {401: "Benutzer oder App-Passwort falsch", 403: "keine Schreibrechte",
            404: "Benutzer/Pfad nicht gefunden – NEXTCLOUD_URL und NEXTCLOUD_USER prüfen",
            507: "Speicherplatz in der Nextcloud voll"}.get(r.status_code, "")
    raise NextcloudError(f"{what}: HTTP {r.status_code}{' – ' + hint if hint else ''}")


def _ensure_dirs(c: httpx.Client, parts: tuple[str, ...]) -> None:
    for i in range(1, len(parts) + 1):
        url = _url(*parts[:i])
        if url in _known_dirs:
            continue
        r = c.request("MKCOL", url)
        # 201 = angelegt, 405 = existiert bereits
        if r.status_code not in (201, 405):
            _raise(r, f"Ordner „{'/'.join(parts[:i])}“ anlegen")
        _known_dirs.add(url)


def _chunks(path: Path, size: int = 1 << 20):
    with path.open("rb") as f:
        while chunk := f.read(size):
            yield chunk


def put_file(c: httpx.Client, path: Path, parts: tuple[str, ...], name: str | None = None) -> str:
    """Lädt `path` nach <parts…>/<name> (Pfad ab dem Nutzerverzeichnis) und legt fehlende Ordner an.
    Gestreamt mit fester Länge, damit auch große Sicherungen nicht im Speicher landen."""
    name = name or path.name
    _ensure_dirs(c, parts)
    r = c.put(_url(*parts, name), content=_chunks(path), headers={"Content-Length": str(path.stat().st_size)})
    if r.status_code not in (200, 201, 204):
        _raise(r, f"Hochladen „{name}“")
    return "/".join((*parts, name))


def upload(path: Path, *folder: str) -> str:
    """Lädt die Datei nach <NEXTCLOUD_FOLDER>/<folder…>/<name> hoch (überschreibt gleichnamige)."""
    if not config.nextcloud_enabled():
        raise NextcloudError("Nextcloud ist nicht konfiguriert")
    with client() as c:
        return put_file(c, path, (config.NEXTCLOUD_FOLDER, *folder))


def list_names(c: httpx.Client, parts: tuple[str, ...]) -> list[str]:
    """Namen der Einträge direkt in <parts…> (leer, wenn der Ordner nicht existiert)."""
    r = c.request("PROPFIND", _url(*parts), headers={"Depth": "1"},
                  content=b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
    if r.status_code == 404:
        return []
    if r.status_code != 207:
        _raise(r, f"Ordner „{'/'.join(parts)}“ lesen")
    own = urlsplit(_url(*parts)).path.rstrip("/")
    names = []
    for el in ElementTree.fromstring(r.content).iter("{DAV:}href"):
        href = unquote(urlsplit(el.text or "").path).rstrip("/")
        if href != unquote(own):
            names.append(href.rsplit("/", 1)[-1])
    return names


def delete(c: httpx.Client, parts: tuple[str, ...]) -> None:
    r = c.request("DELETE", _url(*parts))
    if r.status_code not in (200, 204, 404):
        _raise(r, f"Löschen „{'/'.join(parts)}“")


def upload_stamped(path: Path, *folder: str) -> tuple[str, "timestamping.TimestampResult | None"]:
    """Holt einen geprüften RFC-3161-Zeitstempel für `path`, lädt dann das Original und
    `<name>.tsr` (ggf. `<name>.tsr.json`) in denselben Ordner. Die .tsr bleibt lokal neben der
    Datei liegen, damit ein gescheiterter .tsr-Upload ohne neuen Stempel wiederholt werden kann.
    Mit TSA_REQUIRED=true wird ohne gültigen Zeitstempel nichts hochgeladen."""
    try:
        ts = timestamping.get_or_create_timestamp(path)
    except timestamping.TimestampError as e:
        if config.TSA_REQUIRED:
            log.error("Kein Upload von %s, Zeitstempel fehlt: %s", path.name, e)
            raise NextcloudError(f"kein Upload von „{path.name}“, Zeitstempel fehlt: {e}") from e
        log.warning("Upload von %s ohne Zeitstempel: %s", path.name, e)
        ts = None

    where = upload(path, *folder)
    if ts is not None:
        try:
            upload(ts.tsr_path, *folder)
            if config.TSA_WRITE_JSON and ts.json_path.is_file():
                upload(ts.json_path, *folder)
        except (NextcloudError, httpx.HTTPError) as e:
            raise NextcloudError(f"„{path.name}“ hochgeladen, aber {ts.tsr_path.name} nicht: {e}") from e
    return where, ts


def reachable() -> bool:
    """Schneller Verbindungstest (ohne Ordner anzulegen) – für die automatische Wiederholung."""
    if not config.nextcloud_enabled():
        return False
    try:
        with httpx.Client(auth=(config.NEXTCLOUD_USER, config.NEXTCLOUD_APP_PASSWORD),
                          verify=config.NEXTCLOUD_VERIFY_TLS, timeout=15) as c:
            return c.request("PROPFIND", _url(), headers={"Depth": "0"}).status_code == 207
    except httpx.HTTPError:
        return False


def check() -> str:
    """Verbindungstest für den Admin-Bereich."""
    if not config.nextcloud_enabled():
        return "Nicht konfiguriert (NEXTCLOUD_URL / NEXTCLOUD_USER / NEXTCLOUD_APP_PASSWORD)"
    try:
        with client() as c:
            _known_dirs.clear()
            _ensure_dirs(c, (config.NEXTCLOUD_FOLDER,))
            r = c.request("PROPFIND", _url(config.NEXTCLOUD_FOLDER), headers={"Depth": "0"})
            if r.status_code != 207:
                _raise(r, "Ordner prüfen")
        return f"OK – Ordner „{config.NEXTCLOUD_FOLDER}“ bei {config.NEXTCLOUD_USER} beschreibbar"
    except httpx.HTTPError as e:
        return f"Fehler: keine Verbindung zu {config.NEXTCLOUD_URL} ({e.__class__.__name__}: {e})"
    except NextcloudError as e:
        return f"Fehler: {e}"
