"""Mehrsprachigkeit der MitarbeiterInnen-Oberfläche.

Je Sprache eine XML-Datei in hm/i18n/<code>.xml:

    <language code="en" name="English" locale="en-GB" flag="gb">
      <t key="start.hello">Hello {name}</t>
      <v de="Schnee geräumt">Snow cleared</v>
    </language>

* <t>  Oberflächentext. Platzhalter: {name}. Einfaches Markup (<strong>, <a>, <span>) ist erlaubt.
       Schlüssel mit „js.“ werden zusätzlich an das JavaScript der Seite ausgeliefert.
* <v>  Übersetzung eines gespeicherten (deutschen) Datenwerts, z. B. Winterdienst-Tätigkeiten.
       Gespeichert wird immer der deutsche Wert – PDF, Mails und CSV bleiben deutsch.

Fehlt ein Text in einer Sprache, wird der deutsche verwendet. Admin, PDF und Mails sind immer deutsch.
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from markupsafe import Markup

log = logging.getLogger("hm.i18n")
I18N_DIR = Path(__file__).parent / "i18n"
DEFAULT = "de"
COOKIE = "hm_lang"
OTHER = "Sonstiges"  # gespeicherter Wert für „Sonstiges“ bzw. Präfix „Sonstiges: …“


@dataclass
class Lang:
    code: str
    name: str
    locale: str
    flag: str
    html: dict[str, str] = field(default_factory=dict)   # Schlüssel → HTML (Text escaped, Markup erhalten)
    text: dict[str, str] = field(default_factory=dict)   # Schlüssel → reiner Text
    values: dict[str, str] = field(default_factory=dict)  # deutscher Datenwert → Anzeige


LANGS: dict[str, Lang] = {}


def _inner_html(el: ET.Element) -> str:
    out = escape(el.text or "", quote=False)
    for child in el:
        tail, child.tail = child.tail, None
        out += ET.tostring(child, encoding="unicode", short_empty_elements=False)
        out += escape(tail or "", quote=False)
        child.tail = tail
    return out


def _clean(s: str) -> str:
    return re.sub(r"[ \t]*\n[ \t]*", " ", s).strip()  # Zeilenumbrüche der XML-Datei → Leerzeichen


def load(directory: Path = I18N_DIR) -> dict[str, Lang]:
    LANGS.clear()
    files = sorted(directory.glob("*.xml"), key=lambda p: (p.stem != DEFAULT, p.stem))
    for path in files:
        root = ET.parse(path).getroot()
        lang = Lang(code=root.get("code") or path.stem, name=root.get("name") or path.stem,
                    locale=root.get("locale") or path.stem, flag=root.get("flag") or path.stem)
        for el in root.iter("t"):
            key = el.get("key")
            if not key:
                continue
            raw = el.get("raw") == "1"  # Zeilenumbrüche erhalten (z. B. für alert())
            html, text = _inner_html(el), "".join(el.itertext())
            lang.html[key] = html.strip() if raw else _clean(html)
            lang.text[key] = text.strip() if raw else _clean(text)
        for el in root.iter("v"):
            if el.get("de"):
                lang.values[el.get("de")] = _clean("".join(el.itertext()))
        LANGS[lang.code] = lang
    if DEFAULT not in LANGS:
        raise RuntimeError(f"i18n: {DEFAULT}.xml fehlt in {directory}")
    base = LANGS[DEFAULT]
    for lang in LANGS.values():
        missing = set(base.text) - set(lang.text)
        if missing and lang.code != DEFAULT:
            log.warning("i18n: %s – %d Texte fehlen (Fallback Deutsch): %s", lang.code, len(missing),
                        ", ".join(sorted(missing)[:10]))
    return LANGS


def _lookup(lang: str, key: str, kind: str) -> str:
    for code in (lang, DEFAULT):
        d = getattr(LANGS.get(code) or LANGS[DEFAULT], kind)
        if key in d:
            return d[key]
    log.warning("i18n: unbekannter Schlüssel %s", key)
    return key


def t(lang: str, key: str, **kw) -> Markup:
    """Für Templates: HTML-sicher, Platzhalter werden escaped."""
    s = Markup(_lookup(lang, key, "html"))
    return s.format(**kw) if kw else s


def text(lang: str, key: str, **kw) -> str:
    """Reiner Text (Server-Meldungen, JSON)."""
    s = _lookup(lang, key, "text")
    return s.format(**kw) if kw else s


def tv(lang: str, value: str | None) -> str:
    """Gespeicherten deutschen Datenwert für die Anzeige übersetzen (unbekannte Werte bleiben)."""
    if not value:
        return value or ""
    vals = (LANGS.get(lang) or LANGS[DEFAULT]).values
    if value in vals:
        return vals[value]
    if value.startswith(OTHER + ": "):
        return f"{vals.get(OTHER, OTHER)}: {value[len(OTHER) + 2:]}"
    return value


def pick(cookie: str | None, accept_language: str | None) -> str:
    if cookie in LANGS:
        return cookie
    best: list[tuple[float, int, str]] = []
    for i, part in enumerate((accept_language or "").split(",")):
        tag, _, params = part.strip().partition(";")
        code = tag.strip().lower().split("-")[0]
        if code not in LANGS:
            continue
        q = 1.0
        m = re.search(r"q=([0-9.]+)", params)
        if m:
            try:
                q = float(m.group(1))
            except ValueError:
                q = 0.0
        best.append((-q, i, code))
    return min(best)[2] if best else DEFAULT


def request_lang(request) -> str:
    return pick(request.cookies.get(COOKIE), request.headers.get("accept-language"))


def context(lang: str) -> dict:
    """Template-Kontext: t(), tv(), aktuelle Sprache und das JS-Paket."""
    L = LANGS.get(lang) or LANGS[DEFAULT]
    js = {k[3:]: _lookup(L.code, k, "text") for k in LANGS[DEFAULT].text if k.startswith("js.")}
    vals = dict(LANGS[DEFAULT].values)
    vals.update(L.values)
    return {
        "lang": L.code, "L": L, "LANGS": list(LANGS.values()),
        "t": lambda key, **kw: t(L.code, key, **kw),
        "tv": lambda value: tv(L.code, value),
        "i18n_js": {"lang": L.code, "locale": L.locale, "t": js, "v": vals},
    }


load()
