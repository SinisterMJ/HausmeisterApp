"""Foto-Ablage: Original (bereits clientseitig verkleinert) + PDF-Variante."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image, ImageOps

from . import config

PDF_EDGE = 800  # px lange Kante ≈ 8,5 cm bei ~200 DPI


def visit_dir(visit_id: str) -> Path:
    d = config.PHOTO_DIR / visit_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store(visit_id: str, photo_id: str, data: bytes) -> tuple[str, str, int, int]:
    """Speichert Foto, erzeugt PDF-Variante. Rückgabe: filename, sha256 (der gespeicherten
    Datei), width, height. Bereits clientseitig verkleinerte JPEGs bleiben bytegleich."""
    raw = Image.open(io.BytesIO(data))
    orientation = raw.getexif().get(0x0112, 1)
    img = ImageOps.exif_transpose(raw).convert("RGB")
    is_jpeg = data[:3] == b"\xff\xd8\xff"
    if not is_jpeg or orientation != 1 or max(img.size) > 2400:
        # Sicherheitsnetz, falls der Client nicht verkleinert hat
        img.thumbnail((2400, 2400))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        data = buf.getvalue()
    d = visit_dir(visit_id)
    fname = f"{photo_id}.jpg"
    (d / fname).write_bytes(data)
    sha = sha256(data)
    pdf = img.copy()
    pdf.thumbnail((PDF_EDGE, PDF_EDGE))
    pdf.save(d / f"{photo_id}_pdf.jpg", "JPEG", quality=80)
    return fname, sha, img.width, img.height


def path(visit_id: str, photo_id: str, variant: str = "") -> Path:
    suffix = "_pdf" if variant == "pdf" else ""
    return config.PHOTO_DIR / visit_id / f"{photo_id}{suffix}.jpg"


def delete(visit_id: str, photo_id: str) -> None:
    for v in ("", "pdf"):
        p = path(visit_id, photo_id, v)
        if p.exists():
            p.unlink()


def store_title(property_id: int, data: bytes) -> str:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((1600, 1600))
    fname = f"{property_id}.jpg"
    img.save(config.TITLE_DIR / fname, "JPEG", quality=85)
    return fname


STAFF_EDGE = 400  # Profilfoto: quadratisch, 400 × 400 px


def store_staff(staff_id: int, data: bytes) -> str:
    """Profilfoto quadratisch zuschneiden und speichern. Neuer Dateiname je Upload (kein veraltetes Bild im Cache)."""
    import secrets
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img = ImageOps.fit(img, (STAFF_EDGE, STAFF_EDGE), Image.Resampling.LANCZOS)
    fname = f"{staff_id}_{secrets.token_hex(4)}.jpg"
    config.STAFF_DIR.mkdir(parents=True, exist_ok=True)
    img.save(config.STAFF_DIR / fname, "JPEG", quality=85)
    return fname


def delete_staff(fname: str) -> None:
    if fname and "/" not in fname and "\\" not in fname:
        (config.STAFF_DIR / fname).unlink(missing_ok=True)
