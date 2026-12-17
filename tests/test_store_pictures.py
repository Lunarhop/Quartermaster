import time

import pytest
from PIL import Image, ImageChops, ImageFilter, features

from quartermaster.ui import gfx
from tests.test_diy_pictures import FEW, MOST, SLIGHTLY, changed
from tools import render_screens

ROOT = render_screens.ROOT
STORE = ("home", "nodes")
README = ("home", "about", "nodes", "node-detail", "node-hub", "node-role", "flashing", "flashed", "pairing", "settings", "settings-theme", "node-menu",
          "biscuit", "biscuit-node", "jcmk", "jcmk-pairing", "jcmk-node", "stats", "stats-wigle", "stats-wdgwars",
          "stats-wardrift", "stats-sign-in", "settings-keys", "settings-alerts")


@pytest.fixture
def utc(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


def below_status(picture):
    picture = picture.convert("RGB").resize((gfx.W, gfx.H), Image.Resampling.NEAREST)
    return picture.crop((0, gfx.STATUS_H, gfx.W, gfx.H))


def redrawn(picture, saved):
    """As changed(), except that one pixel alone may be far off: older Pillow versions round the corners of the band
    counts a pixel differently. A changed word or color changes pixels that touch each other."""
    red, green, blue = ImageChops.difference(picture, saved.convert("RGB")).split()
    off = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    far = off.point(lambda value: 255 if value > MOST else 0)
    beside = far.filter(ImageFilter.Kernel((3, 3), (1, 1, 1, 1, 0, 1, 1, 1, 1), scale=1))
    return bool(ImageChops.darker(far, beside).getbbox()) or sum(off.histogram()[SLIGHTLY + 1:MOST + 1]) > FEW


@pytest.mark.skipif(not features.check("raqm"), reason=render_screens.NO_RAQM)
def test_the_store_screenshots_and_readme_pictures_show_what_the_screens_show_now(tmp_path, utc):
    shots = {}
    render_screens.old_logs(tmp_path)
    app = render_screens.build(tmp_path)
    try:
        render_screens.tour(app, tmp_path, lambda name: shots.__setitem__(name, render_screens.steady(app).copy()))
    finally:
        app.shutdown()
    for folder, names, scale in (("screenshots", STORE, 1), ("docs/screens", README, 2)):
        for name in names:
            with Image.open(ROOT / folder / (name + ".png")) as saved:
                assert not changed(below_status(shots[name]), below_status(saved)), (
                    "%s/%s.png is out of date. Draw it again with python3 tools/render_screens.py --out %s "
                    "--scale %d" % (folder, name, folder, scale))


def test_single_pixels_far_off_are_not_a_redrawn_picture_and_pixels_that_touch_are():
    saved = Image.new("RGB", (40, 20), gfx.BG)
    picture = saved.copy()
    for corner in ((3, 3), (9, 3), (3, 9), (30, 15)):
        picture.putpixel(corner, gfx.GOLD)
    assert changed(picture, saved) and not redrawn(picture, saved) and not redrawn(saved, saved)
    picture.putpixel((10, 4), gfx.GOLD)
    assert redrawn(picture, saved)
    assert redrawn(Image.new("RGB", (40, 20), gfx.LIGHT[gfx.BG]), saved)
    faint = saved.copy()
    faint.paste(tuple(part + SLIGHTLY + 1 for part in gfx.BG), (0, 0, FEW + 1, 1))
    assert redrawn(faint, saved)
    faint.paste(gfx.BG, (0, 0, 1, 1))
    assert not redrawn(faint, saved)


@pytest.mark.skipif(not features.check("raqm"), reason=render_screens.NO_RAQM)
def test_the_theme_pictures_show_a_wardrive_in_each_theme_as_it_looks_now(tmp_path, utc):
    pictures = render_screens.themes(tmp_path)
    assert sorted(pictures) == sorted(gfx.THEMES)
    grounds = set()
    for name, picture in pictures.items():
        with Image.open(ROOT / "docs" / "screens" / ("theme-%s.png" % name)) as saved:
            assert saved.size == (gfx.W * 2, gfx.H * 2)
            assert not redrawn(below_status(picture), below_status(saved)), (
                "docs/screens/theme-%s.png is out of date. Draw it again with python3 tools/render_screens.py "
                "--out docs/screens --scale 2" % name)
        grounds.add(picture.getpixel((gfx.W - 1, gfx.H // 2)))
    assert gfx.themed(gfx.BG) == gfx.BG
    assert len(grounds) >= 2
