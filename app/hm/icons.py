"""App-Icons (Favicon, Homescreen) in der Markenfarbe BRAND_COLOR – werden beim Start erzeugt und aus dem
Speicher ausgeliefert. Motiv wie static/icon.svg: abgerundetes Quadrat, Haus, Punkt (Raster 64×64)."""
import io
from functools import lru_cache

from PIL import Image, ImageDraw

from . import config

HOUSE = [(12, 32), (32, 14), (52, 32), (52, 50), (38, 50), (38, 38), (26, 38), (26, 50), (12, 50)]
DOT = (46, 18, 5)  # cx, cy, r


def svg() -> bytes:
    pts = " ".join(f"{x},{y}" for x, y in HOUSE)
    cx, cy, r = DOT
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            f'<rect width="64" height="64" rx="14" fill="{config.BRAND_COLOR}"/>'
            f'<polygon points="{pts}" fill="{config.BRAND_INK}"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{config.BRAND_ACCENT}"/></svg>').encode()


@lru_cache
def png(size: int) -> bytes:
    k = size * 4 / 64  # 4-fach überabgetastet, dann verkleinert → glatte Kanten
    im = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius=14 * k, fill=config.BRAND_COLOR)
    d.polygon([(x * k, y * k) for x, y in HOUSE], fill=config.BRAND_INK)
    cx, cy, r = DOT
    d.ellipse(((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k), fill=config.BRAND_ACCENT)
    buf = io.BytesIO()
    im.resize((size, size), Image.LANCZOS).save(buf, "PNG", optimize=True)
    return buf.getvalue()


FILES = {
    "icon.svg": ("image/svg+xml", svg),
    "icon-192.png": ("image/png", lambda: png(192)),
    "icon-512.png": ("image/png", lambda: png(512)),
}


def get(name: str) -> tuple[bytes, str] | None:
    """(Inhalt, Medientyp) für ein Icon, sonst None."""
    if name not in FILES:
        return None
    media, make = FILES[name]
    return make(), media
