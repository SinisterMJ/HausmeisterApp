"""Markenfarbe (BRAND_COLOR): Farbberechnung, Icons und Manifest."""
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from hm import config, icons, main


@pytest.mark.parametrize("raw, want", [("", "#1f6f5c"), ("#C0392B", "#c0392b"), ("fc0", "#ffcc00"),
                                       ("zzz", "#1f6f5c"), ("#12345", "#1f6f5c")])
def test_brand_parsing(raw, want):
    assert config._brand(raw) == want


def test_ink_contrasts_with_brand():
    assert config._ink_on("#1f6f5c") == "#ffffff"
    assert config._ink_on("#ffcc00") == "#1d2a26"


def test_icons_use_brand_color():
    assert config.BRAND_COLOR.encode() in icons.svg()
    im = Image.open(io.BytesIO(icons.png(192)))
    assert im.size == (192, 192)
    assert im.getpixel((96, 180))[:3] == tuple(int(config.BRAND_COLOR[i:i + 2], 16) for i in (1, 3, 5))
    assert im.getpixel((0, 0))[3] == 0  # abgerundete Ecke transparent


def test_icon_and_manifest_routes():
    c = TestClient(main.app, follow_redirects=False)
    for path in ("/static/icon.svg", f"/static/v/{main.ASSET_V}/icon-512.png"):
        r = c.get(path)
        assert r.status_code == 200 and r.content == icons.get(path.rsplit("/", 1)[1])[0]
    m = c.get("/manifest.webmanifest").json()
    assert m["theme_color"] == config.BRAND_COLOR
    assert all(i["src"].startswith(f"static/v/{main.ASSET_V}/") for i in m["icons"])
    assert c.get(f"/static/v/{main.ASSET_V}/app.css").status_code == 200
