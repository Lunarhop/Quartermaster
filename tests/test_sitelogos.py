"""The logos on the Stats screens: where a site's logo is looked for, what counts as one, and what is kept."""

import http.server
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import zlib

from PIL import Image, PngImagePlugin
import pytest

from quartermaster.online import sitelogos, uploads

BASE = "https://site.example/"
PAGE = """<html><head>
<link rel="icon" href="/small.png" sizes="32x32">
<link rel="apple-touch-icon" sizes="180x180" href="touch-180.png">
<link rel="apple-touch-icon" href='/touch.png'>
<link rel="mask-icon" href="/mask.png" color="#000">
<link rel="icon" type="image/svg+xml" href="/drawing">
<link rel="icon" href="/vector.SVG?v=2">
<link rel="shortcut icon" href=//cdn.example.net/fav.png sizes=64x64>
<link rel="stylesheet" href="/style.css">
<link data-rel="icon" rel="preload" href="/not-an-icon.png">
<link rel="icon" href="http://plain.example.net/plain.png" sizes="512x512">
<link rel="icon" href="/big.png?a=1&amp;b=2" sizes="192x192">
<link rel="icon" href="http://[broken" sizes="900x900">
<link rel="manifest" href="/app/site.webmanifest">
</head><body>
<img src="/img/site-logo.png"><img src="https://other.example/logo.png"><img src="/img/photo.png">
<img src="/img/Logo-dark.webp"><img src="/img/logo.svg"><img src="/a/logo1.png"><img src="/a/logo2.png">
</body></html>"""
ICONS = ["https://site.example/touch-180.png", "https://site.example/touch.png",
         "https://site.example/big.png?a=1&b=2", "https://cdn.example.net/fav.png", "https://site.example/small.png",
         "https://site.example/favicon.ico"]
MANIFEST = json.dumps({"icons": [
    {"src": "icons/192.png", "sizes": "192x192", "type": "image/png"},
    {"src": "/icons/512.png", "sizes": "512x512"},
    {"src": "icons/mono.png", "sizes": "1024x1024", "purpose": "monochrome"},
    {"src": "icons/logo.svg", "sizes": "any"},
    {"src": "icons/drawn", "sizes": "2048x2048", "type": "image/svg+xml"},
    {"src": 7}, "text", {"sizes": "64x64"},
    {"src": "http://plain.example/x.png", "sizes": "900x900"},
    {"src": "icons/any.png"}]})
LISTED = ["https://site.example/icons/512.png", "https://site.example/app/icons/192.png",
          "https://site.example/app/icons/any.png"]
LOGOS = ["https://site.example/img/site-logo.png", "https://site.example/img/Logo-dark.webp",
         "https://site.example/a/logo1.png"]
HOMES = {"wigle": "https://wigle.example/", "wdgwars": "https://wdgwars.example/",
         "wardrift": "https://wardrift.example/"}
REAL_HOMES = dict(sitelogos.HOMES)


def picture(size=(64, 64), color=(200, 30, 30, 255), kind="PNG"):
    out = io.BytesIO()
    image = Image.new("RGBA", size, color)
    (image.convert("RGB") if kind in ("JPEG", "BMP") else image).save(out, kind)
    return out.getvalue()


def drawn(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def chunk(name, body):
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def clear_png(width, height):
    """A whole PNG of a clear picture this large, in a few thousand bytes."""
    pack = zlib.compressobj(9)
    row = b"\x00" * (1 + width * 4)
    body = b"".join(pack.compress(row) for _ in range(height)) + pack.flush()
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", body) + chunk(b"IEND", b"")


def icon_file(frame, says=(64, 64)):
    """An .ico with one PNG frame, whose list of frames says what the test wants about its size."""
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", says[0] % 256, says[1] % 256, 0, 0, 1, 32,
                                                      len(frame), 22) + frame


class Clock:
    """The time of day and the steady clock, moved together by the test. It starts a little after the real time, so
    a picture written during a test is never dated after it."""

    def __init__(self):
        self.now, self.ticks = int(time.time()) + 10, 9000.0

    def time(self):
        return self.now

    def mono(self):
        return self.ticks

    def move(self, seconds):
        self.now += seconds
        self.ticks += seconds


class Web:
    """Stands in for the sites: what each address gives, and every address that was asked."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.asked = []
        self.open = threading.Event()
        self.open.set()

    def get(self, url):
        self.asked.append(url)
        self.open.wait(5)
        found = self.pages.get(url)
        if found is None:
            raise OSError("404")
        if isinstance(found, Exception):
            raise found
        return found


def simple():
    """Two sites that each name one icon."""
    web = Web()
    for site in ("wigle", "wdgwars"):
        web.pages[HOMES[site]] = b'<link rel="icon" href="/icon.png">'
        web.pages[HOMES[site] + "icon.png"] = picture()
    return web


def make(tmp_path, web, clock=None, **more):
    clock = clock or Clock()
    return sitelogos.Logos(tmp_path / "logos", homes=HOMES, get=web.get, clock=clock.time, mono=clock.mono, **more)


def read(logos, sites=None):
    """Want the missing logos and wait until they are in."""
    wanted = logos.want(sites)
    finish()
    return wanted


def finish():
    """Wait until every reader has ended, also one that a reader started when it was done."""
    while True:
        readers = [thread for thread in threading.enumerate() if thread.name == "stats-logos"]
        if not readers:
            return
        for thread in readers:
            thread.join(5)
            assert not thread.is_alive()


def test_the_icons_a_home_page_names_come_best_first_and_drawings_are_left_out():
    assert sitelogos.icon_links(PAGE, BASE) == ICONS
    assert sitelogos.icon_links("", BASE) == ["https://site.example/favicon.ico"]
    assert sitelogos.icon_links("<link rel=icon href=/a.png><link rel=icon href=/a.png>", BASE) == [
        "https://site.example/a.png", "https://site.example/favicon.ico"]
    late = "x" * 200000 + '<link rel="icon" href="/late.png">'
    assert sitelogos.icon_links(late, BASE) == ["https://site.example/favicon.ico"]
    sized = '<link rel=icon href=/a.png sizes="16x16 48x48"><link rel=icon href=/b.png sizes=any>' \
            '<link rel=icon href=/c.png sizes=999999x9><link rel=icon href=/d.png sizes=256X256>'
    assert sitelogos.icon_links(sized, BASE)[0] == "https://site.example/a.png", "only a size a screen could have counts"


def test_an_address_with_a_space_or_a_letter_of_another_alphabet_is_asked_as_a_browser_asks_it():
    page = '<link rel=icon href="/img/site logo.png" sizes=64x64>' \
           '<link rel=icon href="/img/ikona-g\u0142\u00f3wna.png" sizes=32x32>' \
           '<link rel=icon href="/img/kept%20as%20it%20is.png?a=1&amp;b=%C5%82" sizes=16x16>'
    assert sitelogos.icon_links(page, BASE)[:3] == [
        "https://site.example/img/site%20logo.png", "https://site.example/img/ikona-g%C5%82%C3%B3wna.png",
        "https://site.example/img/kept%20as%20it%20is.png?a=1&b=%C5%82"]
    listed = sitelogos.manifest_icons(json.dumps({"icons": [{"src": "big icon.png"}]}), BASE + "app/m.json")
    assert listed == ["https://site.example/app/big%20icon.png"]


def test_a_page_made_to_be_slow_to_search_is_searched_at_once():
    digits = "7" * 40000
    pages = ['<link rel=icon href=/a.png sizes="%s">' % digits, "<link " * 30000, "<img " * 30000,
             '<link rel=icon href=/a.png sizes="%sx">' % digits]
    listed = json.dumps({"icons": [{"src": "a.png", "sizes": digits}, {"src": "b.png", "sizes": "32x32"}]})
    started = time.monotonic()
    for page in pages:
        assert sitelogos.icon_links(page, BASE)[-1] == "https://site.example/favicon.ico"
        assert sitelogos.manifest_link(page, BASE) == "" and sitelogos.page_logos(page, BASE) == []
    assert sitelogos.manifest_icons(listed, BASE) == ["https://site.example/b.png", "https://site.example/a.png"]
    assert time.monotonic() - started < 2, "these took minutes, with the whole app waiting"


def test_the_manifest_of_a_page_is_found_and_its_icons_come_largest_first():
    link = sitelogos.manifest_link(PAGE, BASE)
    assert link == "https://site.example/app/site.webmanifest" and sitelogos.manifest_link("<p>none</p>", BASE) == ""
    assert sitelogos.manifest_icons(MANIFEST, link) == LISTED
    for text in ("not json", "[1, 2]", '{"icons": 5}', '{"icons": {"src": "a.png"}}', "[" * 100000, "", "null"):
        assert sitelogos.manifest_icons(text, link) == []
    many = json.dumps({"icons": [{"src": "%d.png" % number} for number in range(60)]})
    assert len(sitelogos.manifest_icons(many, link)) == 40


def test_pictures_of_the_page_count_only_from_the_site_itself_and_only_when_they_say_logo():
    assert sitelogos.page_logos(PAGE, BASE) == LOGOS
    assert sitelogos.page_logos('<img src="/logo.png">', "http://plain.example/") == []
    assert sitelogos.page_logos('<img alt="logo"><img src="http://[broken/logo.png">', BASE) == []


def test_a_logo_is_looked_for_in_the_order_the_desktop_app_uses_and_never_in_more_than_a_few_places():
    web = Web({"https://site.example/app/site.webmanifest": MANIFEST.encode()})
    found = sitelogos.candidates(PAGE, BASE, web.get)
    assert found == (LISTED[:1] + ICONS + LISTED[1:] + LOGOS)[:sitelogos.MOST] and len(found) == sitelogos.MOST
    assert web.asked == ["https://site.example/app/site.webmanifest"]
    assert sitelogos.candidates(PAGE, BASE, Web().get) == (ICONS + LOGOS)[:sitelogos.MOST]
    plain = Web()
    page = '<link rel="manifest" href="http://plain.example/m.json"><link rel="icon" href="/i.png">'
    assert sitelogos.candidates(page, BASE, plain.get) == ["https://site.example/i.png",
                                                           "https://site.example/favicon.ico"]
    assert plain.asked == [], "a manifest at an address that is not secure is not read"
    assert sitelogos.candidates("", BASE, plain.get) == ["https://site.example/favicon.ico"]


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "GIF", "ICO", "BMP", "WEBP"])
def test_every_common_kind_of_picture_is_a_logo(kind):
    Image.init()
    if kind not in Image.SAVE or kind not in Image.OPEN:
        pytest.skip("this Pillow cannot write %s" % kind)
    found = sitelogos.decode(picture((64, 64), kind=kind))
    assert found.mode == "RGBA" and found.size == (64, 64)
    assert found.getpixel((32, 32))[3] == 255 and found.getpixel((32, 32))[0] > 150


def test_a_new_start_reads_every_kind_without_loading_all_that_pillow_has(tmp_path):
    Image.init()
    kinds = [kind for kind in ("PNG", "JPEG", "GIF", "ICO", "BMP", "WEBP") if kind in Image.SAVE]
    for kind in kinds:
        (tmp_path / kind).write_bytes(picture((64, 64), kind=kind))
    code = ("import sys\n"
            "from pathlib import Path\n"
            "from quartermaster.online import sitelogos\n"
            "for kind in sys.argv[2:]:\n"
            "    assert sitelogos.decode((Path(sys.argv[1]) / kind).read_bytes()).size == (64, 64), kind\n"
            "loaded = [name for name in sys.modules if name.startswith('PIL.') and name.endswith('ImagePlugin')]\n"
            "assert len(loaded) < 12 and 'PIL.PsdImagePlugin' not in sys.modules, sorted(loaded)\n")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)] + kinds, capture_output=True, text=True,
                          cwd=sitelogos.SHIPPED.parents[2])
    assert done.returncode == 0, done.stderr
    assert "ICO" in kinds and sitelogos.FORMATS == ("PNG", "JPEG", "GIF", "BMP", "ICO", "WEBP")


def test_a_logo_is_made_small_and_what_is_not_a_logo_is_refused(monkeypatch):
    assert sitelogos.decode(picture((512, 512))).size == (sitelogos.SIDE, sitelogos.SIDE)
    assert sitelogos.decode(picture((300, 100))).size == (96, 32)
    assert sitelogos.decode(picture((16, 16))).size == (16, 16)
    for refused in (b"", None, b"not a picture", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
                    picture((8, 8)), picture((400, 100)), picture((20, 90)), picture()[:40]):
        assert sitelogos.decode(refused) is None
    monkeypatch.setattr(sitelogos, "MAX_PIXELS", 100 * 100)
    assert sitelogos.decode(picture((101, 100))) is None and sitelogos.decode(picture((100, 100))) is not None
    data = picture((90, 90))
    monkeypatch.setattr(sitelogos, "MAX_BYTES", len(data) - 1)
    assert sitelogos.decode(data) is None


def test_a_picture_that_claims_to_be_enormous_is_refused_before_it_is_read():
    huge = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 60000, 60000, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b"")
    assert sitelogos.decode(huge) is None


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_a_whole_picture_just_over_the_largest_is_refused_without_being_unpacked(monkeypatch):
    def unpack(self, *args, **kwargs):
        raise AssertionError("the picture was unpacked")
    data = clear_png(2100, 2100)
    assert 2100 * 2100 > sitelogos.MAX_PIXELS and len(data) < sitelogos.MAX_BYTES
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", unpack)
    assert sitelogos.decode(data) is None


def test_an_icon_file_that_hides_a_huge_frame_is_refused_before_the_frame_is_unpacked(monkeypatch):
    unpacked = []
    real = PngImagePlugin.PngImageFile.load

    def unpack(self, *args, **kwargs):
        unpacked.append(self.size)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", unpack)
    honest = icon_file(drawn(Image.new("RGBA", (64, 64), (200, 30, 30, 255))))
    assert sitelogos.decode(honest).size == (64, 64) and unpacked == [(64, 64)]
    hidden = icon_file(clear_png(3000, 3000))
    assert 3000 * 3000 > 2 * sitelogos.MAX_PIXELS and len(hidden) < sitelogos.MAX_BYTES
    assert Image.MAX_IMAGE_PIXELS == sitelogos.MAX_PIXELS == 2048 * 2048
    assert sitelogos.decode(hidden) is None and unpacked == [(64, 64)], "9 million pixels would be 36 MB at once"


def test_a_picture_nobody_could_see_on_the_white_plate_is_not_a_logo():
    clear = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    white_mark = Image.new("RGBA", (96, 96), (0, 0, 0, 0))
    white_mark.paste((255, 255, 255, 255), (20, 20, 76, 76))
    for unseen in (clear, white_mark, Image.new("RGBA", (64, 64), (255, 255, 255, 255)),
                   Image.new("RGBA", (64, 64), (250, 250, 240, 255))):
        assert sitelogos.decode(drawn(unseen)) is None
    dark_mark = Image.new("RGBA", (96, 96), (0, 0, 0, 0))
    dark_mark.paste((20, 20, 20, 255), (20, 20, 76, 76))
    yellow = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    yellow.paste((255, 221, 0, 255), (8, 8, 56, 56))
    ring = Image.new("RGBA", (96, 96), (255, 255, 255, 255))
    ring.paste((0, 90, 200, 255), (10, 10, 86, 86))
    ring.paste((255, 255, 255, 255), (12, 12, 84, 84))
    for seen in (dark_mark, yellow, ring, Image.new("RGBA", (64, 64), (0, 60, 160, 255))):
        assert sitelogos.decode(drawn(seen)) is not None
    assert sitelogos.Logos(None).picture("wardrift") is not None, "the shipped logo still counts"


def test_the_wardrift_logo_ships_and_the_other_two_do_not(monkeypatch):
    assert sorted(path.name for path in sitelogos.SHIPPED.iterdir()) == ["wardrift.png"]
    logos = sitelogos.Logos(None)
    reads, real = [], Path.read_bytes

    def read_bytes(path):
        reads.append(path.name)
        return real(path)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    shown = logos.picture("wardrift")
    assert shown.mode == "RGBA" and shown.size == (sitelogos.SIDE, sitelogos.SIDE)
    assert logos.picture("wardrift") is shown and reads == ["wardrift.png"], "read once, then kept in memory"
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is None
    assert REAL_HOMES == {"wigle": "https://wigle.net/", "wdgwars": "https://wdgwars.pl/",
                          "wardrift": "https://wardrift.net/"} and sorted(REAL_HOMES) == sorted(uploads.SERVICES)
    assert sitelogos.SAFE == ("https://",)


def test_the_limits_are_the_ones_the_guide_names():
    assert (sitelogos.KEEP, sitelogos.RETRY, sitelogos.TIMEOUT) == (14 * 86400, 3600, 20)
    assert (sitelogos.MAX_BYTES, sitelogos.MAX_PIXELS, sitelogos.MOST) == (2 * 1024 * 1024, 2048 * 2048, 8)


def test_without_a_folder_no_site_is_ever_read():
    web = Web()
    logos = sitelogos.Logos(None, homes=HOMES, get=web.get)
    assert logos.missing() == [] and read(logos) == [] and web.asked == []


def test_the_missing_logos_are_read_once_in_the_background_and_kept_on_the_device(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert logos.picture("wigle") is None and logos.missing() == ["wigle", "wdgwars"]
    assert read(logos) == ["wigle", "wdgwars"]
    assert web.asked == ["https://wigle.example/", "https://wigle.example/icon.png", "https://wdgwars.example/",
                         "https://wdgwars.example/icon.png"]
    assert changes == [1], "the screen is told once, when the new pictures are in"
    for site in ("wigle", "wdgwars"):
        assert logos.picture(site).size == (64, 64)
        with Image.open(tmp_path / "logos" / (site + ".png")) as kept:
            assert kept.format == "PNG" and kept.size == (64, 64)
    assert sorted(path.name for path in (tmp_path / "logos").iterdir()) == ["wdgwars.png", "wigle.png"]
    del web.asked[:]
    assert logos.missing() == [] and read(logos) == [] and web.asked == []
    again = make(tmp_path, web, clock)
    assert again.picture("wigle").size == (64, 64) and again.missing() == [] and web.asked == []


def test_a_kept_logo_is_read_again_after_two_weeks_and_stays_when_the_site_cannot_be_reached(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    for name in ("wigle.png", "wdgwars.png"):
        (tmp_path / "logos").mkdir(exist_ok=True)
        (tmp_path / "logos" / name).write_bytes(picture((40, 40)))
        os.utime(tmp_path / "logos" / name, (clock.now, clock.now))
    clock.move(14 * 86400 - 1)
    assert logos.missing() == [] and logos.picture("wigle").size == (40, 40)
    clock.move(1)
    assert logos.missing() == ["wigle", "wdgwars"]
    web.pages[HOMES["wigle"] + "icon.png"] = OSError("no route")
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle").size == (40, 40), "the old picture stays"
    assert logos.picture("wdgwars").size == (64, 64)
    os.utime(tmp_path / "logos" / "wdgwars.png", (clock.now, clock.now))
    assert logos.missing() == []
    os.utime(tmp_path / "logos" / "wdgwars.png", (clock.now + 3600, clock.now + 3600))
    assert logos.missing() == ["wdgwars"], "a picture dated after now is from a wrong clock and is read again"


def test_a_site_that_gives_no_logo_is_left_alone_for_an_hour(tmp_path):
    web, clock = Web({HOMES["wigle"]: b"<p>no icons</p>", HOMES["wigle"] + "favicon.ico": b"not a picture"}), Clock()
    logos = make(tmp_path, web, clock)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert read(logos) == ["wigle", "wdgwars"] and logos.picture("wigle") is None and changes == []
    assert web.asked == ["https://wigle.example/", "https://wigle.example/favicon.ico", "https://wdgwars.example/",
                         "https://wdgwars.example/favicon.ico"]
    assert not (tmp_path / "logos").exists() or list((tmp_path / "logos").iterdir()) == []
    clock.move(3600 - 1)
    assert logos.missing() == [] and read(logos) == []
    clock.move(1)
    web.pages[HOMES["wigle"] + "favicon.ico"] = picture((32, 32), kind="ICO")
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle").size == (32, 32) and logos.picture("wdgwars") is None and changes == [1]


def test_a_kept_logo_that_is_damaged_is_read_again_at_the_next_answer(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / "wigle.png").write_bytes(b"")
    (tmp_path / "logos" / "wdgwars.png").write_bytes(picture((40, 40))[:100])
    for name in ("wigle.png", "wdgwars.png"):
        os.utime(tmp_path / "logos" / name, (clock.now, clock.now))
    assert logos.missing() == [], "a young file is taken as good until it is looked at"
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is None
    assert logos.missing() == ["wigle", "wdgwars"] and read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle").size == (64, 64) and logos.picture("wdgwars").size == (64, 64)
    assert logos.missing() == []


def test_a_logo_is_whole_on_the_storage_before_it_takes_the_place_of_the_old_one(tmp_path, monkeypatch):
    web = simple()
    logos = make(tmp_path, web)
    synced, real = [], os.fsync

    def fsync(handle):
        synced.append(os.fstat(handle).st_size)
        return real(handle)
    monkeypatch.setattr(os, "fsync", fsync)
    assert read(logos) == ["wigle", "wdgwars"] and len(synced) == 2 and min(synced) > 60

    def full(handle):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", full)
    (tmp_path / "logos" / "wigle.png").unlink()
    again = make(tmp_path, web)
    assert read(again) == ["wigle"] and again.picture("wigle") is None
    assert sorted(path.name for path in (tmp_path / "logos").iterdir()) == ["wdgwars.png"], "no half file is left"


def test_nothing_more_is_asked_once_the_screens_are_closed(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    showing = [True]
    logos.go = lambda: showing[0]
    web.open.clear()
    assert logos.want() == ["wigle", "wdgwars"]
    showing[0] = False
    web.open.set()
    finish()
    assert web.asked == ["https://wigle.example/"], "the address on its way is the last one"
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is None
    showing[0] = True
    assert logos.missing() == ["wigle", "wdgwars"], "a read that was cut short is not a site that gave no logo"
    assert read(logos) == ["wigle", "wdgwars"] and logos.picture("wdgwars").size == (64, 64)


def test_the_first_place_that_holds_a_picture_is_the_logo(tmp_path):
    page = b'<link rel="apple-touch-icon" href="/touch.png"><link rel="icon" href="/small.png" sizes="32x32">'
    web = Web({HOMES["wigle"]: page, HOMES["wigle"] + "touch.png": picture((400, 100)),
               HOMES["wigle"] + "small.png": picture((32, 32), (10, 200, 10, 255)),
               HOMES["wigle"] + "favicon.ico": picture((16, 16))})
    logos = make(tmp_path, web)
    assert logos.find("wigle").size == (32, 32)
    assert web.asked == ["https://wigle.example/", "https://wigle.example/touch.png", "https://wigle.example/small.png"]
    assert logos.find("wdgwars") is None


def test_a_picture_shipped_under_the_name_of_a_site_wins_and_that_site_is_never_read(tmp_path):
    shipped = tmp_path / "shipped"
    shipped.mkdir()
    (shipped / "wigle.jpg").write_bytes(picture((50, 50), kind="JPEG"))
    (shipped / "notes.txt").write_text("not a logo")
    web = simple()
    logos = make(tmp_path, web, shipped=shipped)
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / "wigle.png").write_bytes(picture((40, 40)))
    assert logos.picture("wigle").size == (50, 50)
    assert logos.missing() == ["wdgwars", "wardrift"] and read(logos) == ["wdgwars", "wardrift"]
    assert not any(url.startswith(HOMES["wigle"]) for url in web.asked)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "wdgwars.png").write_bytes(b"not a picture")
    assert make(tmp_path, web, shipped=broken).picture("wdgwars").size == (64, 64), "the kept one shows instead"


def test_only_one_reader_runs_at_a_time(tmp_path):
    web = simple()
    logos = make(tmp_path, web)
    web.open.clear()
    assert logos.want() == ["wigle", "wdgwars"] and logos.want() == []
    web.open.set()
    finish()
    assert logos.picture("wigle") is not None and logos.want() == []


def test_only_the_sites_that_are_named_are_read(tmp_path):
    web = simple()
    logos = make(tmp_path, web)
    assert logos.missing(["wdgwars"]) == ["wdgwars"] and logos.missing([]) == []
    assert read(logos, []) == [] and read(logos, ["wardrift", "nowhere"]) == [] and web.asked == []
    assert read(logos, {"wdgwars"}) == ["wdgwars"]
    assert web.asked == ["https://wdgwars.example/", "https://wdgwars.example/icon.png"]
    assert logos.picture("wdgwars") is not None and logos.picture("wigle") is None
    assert logos.missing() == ["wigle"] and not (tmp_path / "logos" / "wigle.png").exists()


def test_a_site_wanted_while_another_is_read_is_read_when_that_read_ends(tmp_path):
    web = simple()
    logos = make(tmp_path, web)
    changes = []
    logos.on_change = lambda: changes.append(1)
    web.open.clear()
    assert logos.want(["wigle"]) == ["wigle"]
    assert logos.want(["wdgwars"]) == [], "one reader at a time"
    web.open.set()
    finish()
    assert web.asked == ["https://wigle.example/", "https://wigle.example/icon.png", "https://wdgwars.example/",
                         "https://wdgwars.example/icon.png"]
    assert logos.picture("wigle") is not None and logos.picture("wdgwars") is not None and changes == [1, 1]
    del web.asked[:]
    assert read(logos) == [] and web.asked == []


def test_a_site_wanted_while_another_is_read_is_left_alone_once_the_screens_are_closed(tmp_path):
    web = simple()
    logos = make(tmp_path, web)
    showing = [True]
    logos.go = lambda: showing[0]
    web.open.clear()
    assert logos.want(["wigle"]) == ["wigle"] and logos.want(["wdgwars"]) == []
    showing[0] = False
    web.open.set()
    finish()
    assert web.asked == ["https://wigle.example/"]
    showing[0] = True
    assert logos.missing() == ["wigle", "wdgwars"]
    assert read(logos, ["wdgwars"]) == ["wdgwars"] and logos.picture("wdgwars") is not None
    assert not any(url.startswith(HOMES["wigle"]) for url in web.asked[1:]), "what was wanted before is forgotten"


def test_a_reader_that_breaks_is_noted_and_the_next_site_is_still_read(tmp_path, monkeypatch, noted):
    web = simple()
    logos = make(tmp_path, web)
    real = logos.find

    def find(site):
        if site == "wigle":
            raise RuntimeError("an answer nobody expected")
        return real(site)
    monkeypatch.setattr(logos, "find", find)
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is not None
    assert "Logo of wigle" in noted.read_text() and "an answer nobody expected" in noted.read_text()
    assert logos.missing() == [] and logos.want() == []


def test_a_folder_that_cannot_be_written_shows_no_logo_and_breaks_nothing(tmp_path, noted):
    (tmp_path / "logos").write_text("a file where the folder should be")
    web = simple()
    logos = make(tmp_path, web)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle") is None and changes == [] and logos.missing() == []
    assert not noted.exists()


class Site:
    """A local web server that answers each path with what the test set: (status, headers, body)."""

    def __init__(self):
        self.paths, self.requests = {}, []
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
                status, headers, body = site.paths.get(self.path, (404, {}, b"nothing here"))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site(monkeypatch):
    held = Site()
    monkeypatch.setattr(sitelogos, "SAFE", ("https://", held.url + "/"))
    yield held
    held.close()


def test_a_page_is_asked_as_a_browser_and_a_moved_one_is_followed(site):
    site.paths["/"] = (200, {}, b"<p>home</p>")
    site.paths["/old.ico"] = (302, {"Location": "/new.png"}, b"")
    site.paths["/new.png"] = (200, {}, picture((48, 48)))
    assert sitelogos.get(site.url + "/") == b"<p>home</p>"
    path, headers = site.requests[0]
    assert path == "/" and headers["user-agent"] == uploads.BROWSER_AGENT and headers["accept"] == sitelogos.ACCEPT
    assert "authorization" not in headers and "cookie" not in headers
    assert sitelogos.decode(sitelogos.get(site.url + "/old.ico")).size == (48, 48)
    with pytest.raises(OSError):
        sitelogos.get(site.url + "/missing.png")


def test_an_address_that_is_not_secure_is_never_asked_even_when_a_site_sends_there(site, monkeypatch):
    site.paths["/moved"] = (302, {"Location": "/landed.png"}, b"")
    site.paths["/landed.png"] = (200, {}, picture())
    site.paths["/ftp"] = (302, {"Location": "ftp://127.0.0.1:9/x.png"}, b"")
    assert sitelogos.get(site.url + "/moved") == picture()
    monkeypatch.setattr(sitelogos, "SAFE", ("https://", site.url + "/moved", site.url + "/ftp"))
    del site.requests[:]
    for path in ("/moved", "/ftp"):
        with pytest.raises(OSError):
            sitelogos.get(site.url + path)
    assert [path for path, _ in site.requests] == ["/moved", "/ftp"], "the other address is not asked at all"
    assert sitelogos.SAFE != ("https://",) and sitelogos._safe(["http://127.0.0.1/x", "https://a/b", "ftp://a/b",
                                                                  "file:///etc/passwd", "https://a/b"]) == ["https://a/b"]


def test_no_more_of_an_answer_is_read_than_a_logo_may_weigh(site, monkeypatch):
    monkeypatch.setattr(sitelogos, "MAX_BYTES", 1000)
    site.paths["/heavy.png"] = (200, {}, b"x" * 5000)
    data = sitelogos.get(site.url + "/heavy.png")
    assert len(data) == 1001 and sitelogos.decode(data) is None


def test_only_a_plain_answer_counts(site):
    site.paths["/part.png"] = (206, {"Content-Range": "bytes 0-9/100"}, picture())
    site.paths["/none.png"] = (204, {}, b"")
    assert sitelogos.get(site.url + "/part.png") == b"" and sitelogos.get(site.url + "/none.png") == b""


def test_a_home_page_that_moved_names_its_icons_from_where_it_is_now(site, tmp_path):
    site.paths["/"] = (302, {"Location": "/en/"}, b"")
    site.paths["/en/"] = (200, {}, b'<link rel="manifest" href="site.webmanifest">'
                                   b'<link rel="apple-touch-icon" href="img/touch.png">')
    site.paths["/en/site.webmanifest"] = (302, {"Location": "/static/app/site.webmanifest"}, b"")
    site.paths["/static/app/site.webmanifest"] = (200, {}, json.dumps(
        {"icons": [{"src": "icons/512.png", "sizes": "512x512"}]}).encode())
    site.paths["/static/app/icons/512.png"] = (200, {}, picture((512, 512), (20, 40, 220, 255)))
    site.paths["/favicon.ico"] = (200, {}, picture((16, 16)))
    logos = sitelogos.Logos(tmp_path / "logos", homes={"wigle": site.url + "/"})
    found = logos.find("wigle")
    assert [path for path, _ in site.requests] == ["/", "/en/", "/en/site.webmanifest",
                                                   "/static/app/site.webmanifest", "/static/app/icons/512.png"]
    assert found.size == (96, 96) and found.getpixel((48, 48))[2] > 200


def test_the_whole_search_runs_against_a_real_page(site, tmp_path):
    site.paths["/"] = (200, {}, b'<link rel="manifest" href="/m.json"><link rel="icon" href="/drawn.svg">')
    site.paths["/m.json"] = (200, {}, json.dumps({"icons": [{"src": "/big.png", "sizes": "512x512"}]}).encode())
    site.paths["/big.png"] = (200, {}, picture((512, 512), (20, 40, 220, 255)))
    logos = sitelogos.Logos(tmp_path / "logos", homes={name: site.url + "/" for name in HOMES})
    assert read(logos) == ["wigle", "wdgwars"]
    assert [path for path, _ in site.requests] == ["/", "/m.json", "/big.png"] * 2
    assert logos.picture("wigle").size == (96, 96) and logos.picture("wigle").getpixel((48, 48))[2] > 200


def test_the_modules_that_reach_the_internet_are_loaded_only_when_a_logo_is_read():
    code = ("import sys, quartermaster.online.sitelogos as s\n"
            "assert 'urllib.request' not in sys.modules and 'html' not in sys.modules, sorted(sys.modules)\n"
            "s.icon_links('<link rel=icon href=/a.png>', 'https://a.example/')\n"
            "assert 'urllib.request' not in sys.modules\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=sitelogos.SHIPPED.parents[2])
    assert done.returncode == 0, done.stderr
