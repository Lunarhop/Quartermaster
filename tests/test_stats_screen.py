"""The Stats tile and its four pages, on the CardputerZero and on both HATs, and Keys under Settings."""

import json
import math
import re
import threading
import time

import pytest

from quartermaster.online import accounts, stats
from quartermaster.system import config
from quartermaster.ui import gfx, screens, stats_screen
from quartermaster.ui.keys import Key
from tests import test_pi_words
from tests.test_pi_words import act
from tests.test_stats import KEYS, NUMBERS, SESSION, Answers, Clock, NoLogos, finish
from tests.test_themes import SAME_IN_EVERY_THEME, Seen
from tests.test_ui import make_app, press, screen_text

device = test_pi_words.device

WEEK = {"wigle": 2607, "wdgwars": 1840, "wardrift": 1312}
BIG = {
    "wigle": {"user": "w" * 40, "wifi": 999999999999999, "wifi_all": 999999999999999, "bluetooth": 888888888888888,
              "cell": 777777777777777, "locations": 999999999999999, "month": 999999999999999,
              "last_month": 999999999999999, "rank": 999999999999999, "month_rank": 999999999999999,
              "prev_rank": 1, "prev_month_rank": 1, "first": "1999-01-01", "last": "2026-12-01"},
    "wdgwars": {"user": "W" * 40, "total": 999999999999999, "wifi": 999999999999999, "ble": 999999999999999,
                "aircraft": 999999999999999, "mesh": 999999999999999, "badges": 999999999999999,
                "gang": "G" * 40, "rank": 999999999999999, "level": 999999999999999, "new_used": 999999999999999,
                "new_cap": 999999999999999, "since": "1999-01-01"},
    "wardrift": {"user": "M" * 40, "hero": "H" * 40, "class": "C" * 40, "faction": "F" * 40,
                 "level": 999999999999999, "coin": 999999999999999, "to_next": 999999999999999,
                 "networks": 999999999999999, "routes": 999999999999999, "threats": 999999999999999,
                 "streak": 999999999999999, "exp": 999999999999999, "since": "1999-01-01"},
}
ODD = {
    "wigle": {"wifi": -5, "month": -3, "last_month": -9, "rank": 0, "prev_rank": -4, "locations": -1},
    "wdgwars": {"total": 0, "new_used": -4, "new_cap": 3, "badges": 0, "level": -1, "gang": "·"},
    "wardrift": {"networks": 0, "exp": -5, "to_next": 0, "level": -3, "streak": 1, "coin": -20},
}
ONLY = {"wigle": {"wifi": 7}, "wdgwars": {"total": 7}, "wardrift": {"networks": 7}}
NAMELESS = {"wigle": {"user": "blackbeard"}, "wdgwars": {"gang": "Night Owls"}, "wardrift": {"hero": "Calico"}}


KEYBOARD = re.compile(r"\b(?:Esc|Tab|Del|Z/C|F/X)\b|(?:^|· )[RDT] [A-Za-z]")


def linked(tmp_path, keys=KEYS, signed_in=True, path=None):
    """An app whose Stats ask stand-in sites, with a clock the test moves. Not signed in to Wardrift when
    signed_in is False."""
    app = make_app(tmp_path, keys=keys)
    app.clock, app.sites = Clock(), Answers()
    app.stats = stats.Stats(path, clock=app.clock.time, mono=app.clock.mono, fetch=app.sites.fetch(),
                            logos=NoLogos())
    if signed_in:
        app.stats.data["wardrift_session"] = dict(SESSION)
    app.stats.on_change = lambda: app.call_soon(lambda: None)
    return app


def answered(app):
    """Wait for the sites that were asked, and let the screen hear of it."""
    finish()
    app.step(0)
    return app.compose()


def opened(app, page=0):
    """Stats, on one of its pages, with the answers of the sites in."""
    app.open("Stats")
    app.screen.page = page
    app.compose()
    answered(app)
    return app.screen


def grown(app):
    """A week of history under each site's main number, as the sample pictures have it."""
    for service, gain in WEEK.items():
        if service in app.stats.data["history"]:
            app.stats.data["history"][service].insert(
                0, [app.clock.now - 7 * 86400 + 3600, NUMBERS[service][stats.HEADLINE[service]] - gain])


def said(app, drawn):
    return screen_text(app, drawn).split("\n")


def boxed(app, monkeypatch):
    """Each text that can be seen on the screen now with the box of its ink, as (text, left, top, right, bottom,
    color). A text that a filled box was drawn over afterwards is gone. No notice is up, because a notice is drawn
    over the page."""
    found, put, rect = [], gfx.Canvas.put, gfx.Canvas.rect
    size = (app.display.width, app.display.height) if app.square else (gfx.W, gfx.H)
    app.toast_until = 0

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        if canvas.image.size == size:
            x, y = xy
            stamp = gfx._stamp(f, gfx.one_line(text), anchor, math.modf(x)[0], math.modf(y)[0])
            left, top = (int(x) + stamp[1], int(y) + stamp[2]) if stamp else (x, y)
            width, height = stamp[0].size if stamp else (0, 0)
            found.append((text, left, top, left + width, top + height, fill))
        return put(canvas, xy, text, f, fill, anchor)

    def cover(canvas, box, fill=None, *args, **more):
        if canvas.image.size == size and fill is not None:
            found[:] = [item for item in found if not (box[0] <= item[1] and box[1] <= item[2]
                                                       and item[3] <= box[2] + 1 and item[4] <= box[3] + 1)]
        return rect(canvas, box, fill, *args, **more)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", record)
        patch.setattr(gfx.Canvas, "rect", cover)
        app.compose()
    return found


def clashes(app, found):
    """The texts of a frame that run into each other, and those of the page that reach into the bar under it. On a
    HAT a text of the page also keeps one empty row to the line under the title and to the line over the footer."""
    seen = [box for box in found if box[3] > box[1] and box[4] > box[2]]
    wrong = [(a[0], b[0]) for i, a in enumerate(seen) for b in seen[i + 1:]
             if a[1] < b[3] and b[1] < a[3] and a[2] < b[4] and b[2] < a[4]]
    if not app.square:
        return wrong + [(box[0], "below") for box in seen if box[2] <= gfx.CONTENT_BOTTOM < box[4] - 1]
    top, bottom = app.square.top, app.square.bottom
    page = [box for box in seen if top <= (box[2] + box[4]) / 2 < bottom]
    return wrong + [(box[0], "touches") for box in page if box[2] <= top or box[4] >= bottom]


def inked(app, monkeypatch):
    """Each text the screen draws now, as (text, left edge, right edge, color), with every edge on the screen and
    no text over another."""
    found = boxed(app, monkeypatch)
    width = app.display.width if app.square else gfx.W
    outside = [(text, left, right) for text, left, _, right, _, _ in found if left < 0 or right > width]
    assert not outside, outside
    assert not clashes(app, found), clashes(app, found)
    return [(text, left, right, color) for text, left, _, right, _, color in found]


def scrolled(app, drawn):
    """Everything a page says: on a HAT its list is scrolled to the end, on the CardputerZero it is one screen."""
    lines = said(app, drawn)
    if app.square:
        for _ in range(40):
            press(app, "DOWN")
            lines += said(app, drawn)
    return lines


def test_stats_is_on_the_menu_where_keys_was_and_counts_the_linked_sites(device, tmp_path, drawn):
    labels = [label for _, label, _ in screens.Home.TILES]
    assert labels == ["Wardrive", "Recon", "Logs", "Radio", "Hardware", "Settings", "Stats", "Node"]
    assert screens.Home.TILES[6] == ("T", "Stats", "podium")
    assert not {letter for letter, _, _ in screens.Home.TILES} & set("FXZC")
    for keys, signed_in, words in ((None, False, "0 of 3 linked"), (KEYS, False, "2 of 3 linked"),
                                   (KEYS, True, "3 of 3 linked"), (None, True, "1 of 3 linked")):
        app = linked(tmp_path / words[0] / str(signed_in), keys, signed_in)
        app.screen.index = 6
        lines = said(app, drawn)
        assert "Stats" in lines and words in lines and "Keys" not in lines
        assert app.sites.asked == [], "the menu asks no site"
        press(app, "ENTER")
        assert isinstance(app.screen, stats_screen.StatsPages) and len(app.stack) == 2
        press(app, "ESC")
        assert isinstance(app.screen, screens.Home)
    if device == "cardputer":
        press(app, "T")
        assert isinstance(app.screen, stats_screen.StatsPages)
        press(app, "ESC", "K")
        assert isinstance(app.screen, screens.Home) and len(app.stack) == 1


def test_keys_is_in_settings_directly_above_about_and_says_how_many_are_set(device, tmp_path, drawn):
    section, items = config.SECTIONS[-1]
    assert section == "KEYS AND ABOUT" and [item[0] for item in items] == ["check_updates", "keys", "about"]
    app = linked(tmp_path, dict(KEYS, wardrift_key=""))
    app.open("Settings")
    rows = [item[0] for item in app.screen.items]
    assert rows[-2:] == ["keys", "about"]
    press(app, "UP", "UP")
    assert app.screen.items[app.screen.index][0] == "keys" and app.screen.value(app, "keys") == "2 of 3 set"
    lines = said(app, drawn)
    assert "Keys" in lines and "2 of 3 set" in lines
    assert app.screen.hints(app) == [("OK", "Open"), ("F/X", "Move"), ("Esc", "Back")]
    assert device == "cardputer" or "↕ setting · OK open" in lines
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Keys) and app.screen.index == 0 and len(app.stack) == 3
    app.save_key("wardrift_key", "wdk_live_1234567890")
    press(app, "ESC")
    assert isinstance(app.screen, screens.Settings) and app.screen.items[app.screen.index][0] == "keys"
    assert "3 of 3 set" in said(app, drawn)
    press(app, "DOWN")
    assert app.screen.hints(app)[0] == ("OK", "Open")
    press(app, "ENTER")
    assert isinstance(app.screen, screens.About)
    press(app, "ESC", "DOWN")
    assert app.screen.items[app.screen.index][0] == "wifi_adapters"
    assert app.screen.hints(app) == [("OK", "Change"), ("Z/C", "Step"), ("F/X", "Move"), ("Esc", "Back")]
    assert device == "cardputer" or "↕ setting · OK change" in said(app, drawn)
    scanning = linked(tmp_path / "scanning")
    scanning.start_wardrive()
    scanning.open("Settings")
    press(scanning, "UP", "UP", "ENTER")
    assert isinstance(scanning.screen, screens.Keys), "keys can be added while a wardrive runs"
    scanning.stop_wardrive()


def test_the_first_page_shows_all_three_sites_with_their_main_number(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"] and screen.page == 0
    grown(app)
    lines = said(app, drawn)
    for name in ("WiGLE", "WDGWars", "Wardrift"):
        assert name in lines
    if device == "cardputer":
        assert [line for line in lines if line in stats_screen.TABS.values()] == ["ALL", "WiGLE", "WDGWars",
                                                                                 "Wardrift", "WiGLE", "WDGWars",
                                                                                 "Wardrift"]
        for words in ("48,211", "Wi-Fi networks", "39,174", "Total found", "41,077", "Networks",
                      "blackbeard · since 2021", "blackbeard", "Calico · blackbeard", "▲ 2,607 this week",
                      "▲ 1,840 this week", "▲ 1,312 this week"):
            assert words in lines, words
        assert screen.hints(app) == [("Z/C", "Page"), ("F/X", "Move"), ("OK", "Open"), ("R", "Refresh"),
                                     ("Esc", "Back")]
        assert not [line for line in lines if "LIVE" in line], "only a site that is not live says so here"
    else:
        assert "STATS" in lines and "↔ · OK open · K3 actions" in lines and lines.count("live") == 3
        for words in ("48,211", "Wi-Fi", "39,174", "found", "41,077", "networks"):
            assert words in lines, words
        if device == "st7789-240":
            assert "▲ 2,607 this week" in lines and "▲ 1,312 this week" in lines


def test_up_and_down_choose_a_site_on_the_first_page_and_ok_opens_its_page(device, tmp_path):
    app = linked(tmp_path)
    screen = opened(app)
    assert screen.row == 0
    press(app, "UP")
    assert screen.row == 2 and screen.page == 0
    press(app, "DOWN", "DOWN")
    assert screen.row == 1
    press(app, "ENTER")
    assert screen.page == 2 and screen.service == "wdgwars" and app.screen is screen
    press(app, "LEFT", "LEFT")
    assert screen.page == 0 and screen.row == 1
    screen.handle(Key("ENTER", repeat=True), app)
    assert screen.page == 0, "a held OK opens nothing"


def test_right_and_left_go_through_the_four_pages_and_round(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    seen = []
    for _ in range(5):
        press(app, "RIGHT")
        seen.append(screen.service)
    assert seen == ["wigle", "wdgwars", "wardrift", None, "wigle"]
    press(app, "LEFT", "LEFT")
    assert screen.service == "wardrift"
    screen.top = 3
    screen.handle(Key("RIGHT", repeat=True), app)
    assert screen.service == "wardrift" and screen.top == 3, "a held arrow does not run through the pages"
    press(app, "RIGHT")
    assert screen.page == 0 and screen.top == 0
    if device == "cardputer":
        for letter, page in (("C", 1), ("C", 2), ("Z", 1)):
            app.keyboard.type(letter.lower())
            press(app)
            assert screen.page == page
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


@pytest.mark.parametrize("service, words", [
    ("wigle", ["48,211", "Wi-Fi networks", "blackbeard · since 2021", "9,120", "311", "14", "22", "402.1K",
               "49,002", "▲ 2,607 this week"]),
    ("wdgwars", ["39,174", "Total found", "blackbeard", "30,500", "7,400", "1,210", "64", "3", "#212",
                 "812 / 5,000", "New APs today", "▲ 1,840 this week"]),
    ("wardrift", ["41,077", "Networks", "Calico · blackbeard", "96", "12", "5 days", "17", "2,290", "640",
                  "To level 18", "640 exp to go", "▲ 1,312 this week"])])
def test_the_page_of_a_site_shows_every_number_it_gave(device, tmp_path, drawn, service, words):
    app = linked(tmp_path)
    screen = opened(app, stats.SERVICES.index(service) + 1)
    grown(app)
    lines = scrolled(app, drawn)
    for expected in words:
        assert expected in lines, expected
    names = [name for name, _ in stats_screen.tiles(service, NUMBERS[service])]
    assert len(names) == 6 and all(name in lines for name in names)
    if device == "cardputer":
        assert "LIVE" in lines and "just now" in lines
        marks = {"wigle": ["World #1,520 ▲12", "Month #88 ▲3", "Month vs last", "14 / 22"],
                 "wdgwars": ["Night Owls [OWL]", "★ 3 badges"], "wardrift": ["Lv 17 Ranger", "Technocracy"]}
        assert all(mark in lines for mark in marks[service])
        assert screen.hints(app) == [("Z/C", "Page"), ("R", "Refresh")] + (
            [("D", "Sign out")] if service == "wardrift" else []) + [("Esc", "Back")]
    else:
        assert stats_screen.TABS[service] in lines and "live" in lines and "Read" in lines and "just now" in lines
        rows = {"wigle": ["World rank", "#1,520 ▲12", "Month rank", "#88 ▲3", "Month vs last"],
                "wdgwars": ["Gang", "Night Owls [OWL]"], "wardrift": ["Class", "Ranger", "Faction", "Technocracy"]}
        assert all(row in lines for row in rows[service])
        assert "↔ site · ↕ · K3 actions" in lines


def test_the_list_of_a_site_scrolls_on_a_hat_and_stops_at_both_ends(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    if device == "cardputer":
        press(app, "DOWN", "DOWN", "UP")
        assert screen.top == 0 and screen.page == 1, "one screen holds the whole page"
        return
    press(app, "UP")
    assert screen.top == 0
    press(app, *["DOWN"] * 60)
    app.compose()
    last = screen.top
    assert 0 < last < 30 and "Read" in said(app, drawn), "the last row is on the screen at the end"
    press(app, "DOWN", "DOWN")
    app.compose()
    assert screen.top == last
    press(app, "UP")
    app.compose()
    assert screen.top == last - 1
    press(app, "RIGHT")
    assert screen.top == 0 and screen.service == "wdgwars"


def test_a_site_without_its_key_says_so_and_ok_opens_its_row_of_keys(device, tmp_path, drawn):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app)
    assert app.sites.asked == []
    lines = said(app, drawn)
    if device == "cardputer":
        assert lines.count("NO KEY") == 2 and lines.count("SIGN IN") == 1 and lines.count("No key yet") == 2
        assert "Not signed in yet" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("F/X", "Move"), ("OK", "Open"), ("Esc", "Back")]
    else:
        assert lines.count("No key yet") == 2 and "Not signed in yet" in lines
        assert "↔ site · OK open" in lines, "K3 has nothing to offer before a site is linked"
    for page, row, field in ((1, 1, "WiGLE API name"), (2, 3, "WDGWars API key")):
        screen.page = page
        lines = scrolled(app, drawn)
        text = " ".join(lines).replace("\u00a0", " ")
        name = stats.NAMES[stats.SERVICES[page - 1]]
        if device == "cardputer":
            assert "%s is not linked" % name in lines and "NO KEY" in lines and "Press OK to add your key" in lines
            assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Add key"), ("Esc", "Back")]
        else:
            assert "No key" in lines and "↔ site · OK add key" in lines
        assert "under Settings > Keys." in text and "The same key sends your logs." in text
        press(app, "ENTER")
        assert isinstance(app.screen, screens.Keys) and app.screen.index == row
        assert accounts.FIELDS[row - 1][1] == field
        press(app, "ESC")
        assert app.screen is screen and screen.page == page, "back from Keys is back on the page"


def test_typing_a_key_links_the_site_and_its_page_reads_the_numbers(device, tmp_path, drawn):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app, 2)
    press(app, "ENTER", "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.title == "WDGWars API key"
    app.screen.value = "f" * 64
    app.screen.handle(Key("ENTER"), app)
    press(app, "ESC")
    assert app.screen is screen and app.stats.linked(app.accounts()) == ["wdgwars"]
    answered(app)
    assert app.sites.names() == ["wdgwars"]
    assert "39,174" in said(app, drawn)


def test_a_key_the_site_refuses_shows_no_numbers_and_ok_opens_keys(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    app.clock.move(4 * 3600)
    app.sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the name and token")
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    text = " ".join(lines).replace("\u00a0", " ")
    assert "48,211" not in lines and "Check the key under Settings > Keys." in text
    if device == "cardputer":
        assert "KEY REFUSED" in lines and "WiGLE did not accept the name and token" in lines
        assert "Press OK to open Keys" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Keys"), ("R", "Refresh"), ("Esc", "Back")]
    else:
        assert "Key refused" in lines and "WiGLE did not accept the name and token." in text
        assert ("↔ site · OK keys · K3 actions" if device == "st7789-240" else "↔ · OK keys · K3 actions") in lines, \
            "K3 still offers Refresh"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Keys) and app.screen.index == 1
    press(app, "ESC", "LEFT")
    lines = said(app, drawn)
    if device == "cardputer":
        assert "KEY REFUSED" in lines and "WiGLE did not accept the name and token" in lines
    else:
        assert "Check the key" in lines and "refused" in lines


def test_wardrift_asks_to_sign_in_and_the_password_goes_nowhere_but_to_wardrift(device, tmp_path, drawn,
                                                                                 monkeypatch):
    path = tmp_path / "stats.json"
    app = linked(tmp_path, signed_in=False, path=path)
    asked = []

    def sign_in(username, password, base):
        asked.append((username, password))
        return stats.Answer(stats.OK, "Signed in to Wardrift as %s" % username), dict(SESSION, username=username)
    monkeypatch.setattr(stats, "sign_in_wardrift", sign_in)
    screen = opened(app, 3)
    lines = scrolled(app, drawn)
    text = " ".join(lines)
    assert "Your password goes to Wardrift only and is never saved." in text and "41,077" not in lines
    if device == "cardputer":
        assert "Sign in with your Wardrift account to see your stats. The upload key cannot read them." in text
    else:
        assert "Sign in with your Wardrift account. The upload key cannot read stats." in text
        screen.top = 0
        assert "is never saved." in " ".join(said(app, drawn)), "all of it is on the first screen of both HATs"
    if device == "cardputer":
        assert "Sign in to Wardrift" in lines and "SIGN IN" in lines and "Press OK to sign in" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Sign in"), ("Esc", "Back")]
    else:
        assert "Sign in" in lines and "↔ site · OK sign in" in lines
    press(app, "ENTER")
    box = app.screen
    assert isinstance(box, screens.TextInput) and box.title == "Wardrift username" and box.limit == 80
    assert not box.secret and box.value == ""
    box.value = "  Blackbeard "
    box.handle(Key("ENTER"), app)
    box = app.screen
    assert isinstance(box, screens.TextInput) and box.title == "Wardrift password"
    assert box.secret and box.peek and not box.strip and box.limit == 128
    for letter in " pass word ":
        box.insert(letter)
    box.typed = None
    shown = " ".join(said(app, drawn))
    assert "•" * 11 in shown and "pass word" not in shown and "never saved" in shown
    box.handle(Key("ENTER"), app)
    assert app.screen is screen and app.toast_text == "Signing in to Wardrift…"
    finish()
    app.step(0)
    assert asked == [("Blackbeard", " pass word ")]
    assert app.toast_text == "Signed in to Wardrift as Blackbeard" and app.stats.signed_in() == "Blackbeard"
    answered(app)
    assert "41,077" in scrolled(app, drawn)
    kept = path.read_text()
    assert "pass word" not in kept and json.loads(kept)["wardrift_session"]["username"] == "Blackbeard"
    assert "pass word" not in json.dumps(app.cfg) and "pass word" not in (tmp_path / "accounts.json").read_text()
    act(app, "Sign out")
    press(app, "RIGHT", "ENTER")
    assert app.toast_text == "Signed out of Wardrift" and "Blackbeard" not in path.read_text()
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "", "the name went with the sign-out"


def test_the_newest_letter_of_the_password_shows_for_a_moment(device, tmp_path, drawn, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    opened(app, 3)
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    box = app.screen
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    for letter in "ab":
        box.insert(letter)
    assert box.display_value() == "•b"
    now[0] += box.PEEK - 0.01
    assert box.display_value() == "•b"
    now[0] += 0.02
    assert box.display_value() == "••"
    box.insert("c")
    box.handle(Key("BACKSPACE"), app)
    assert box.display_value() == "••" and box.value == "ab", "erasing shows no letter"
    plain = screens.TextInput("Wardrift username", lambda value: None)
    plain.insert("x")
    hidden = screens.TextInput("A key", lambda value: None, secret=True)
    hidden.insert("x")
    assert plain.display_value() == "x" and hidden.display_value() == "•"


def test_leaving_either_box_signs_in_nobody(device, tmp_path, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: pytest.fail("nobody asked to sign in"))
    screen = opened(app, 3)
    press(app, "ENTER", "ESC")
    assert app.screen is screen
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    assert app.screen.title == "Wardrift password"
    app.screen.handle(Key("ESC"), app)
    assert app.screen is screen and not app.stats.signing()
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "blackbeard", "the name is still there"
    app.screen.handle(Key("ENTER"), app)
    app.screen.value = "   "
    app.screen.handle(Key("ENTER"), app)
    assert app.screen is screen and not app.stats.signing(), "a password of spaces alone is no password"


def test_a_sign_in_wardrift_refuses_says_so_and_keeps_asking(device, tmp_path, drawn, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    refusal = stats.Answer(stats.SIGN_IN, "Wardrift did not accept that username and password")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refusal, None))
    screen = opened(app, 3)
    assert app.sites.names() == ["wigle", "wdgwars"]
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    app.screen.value = "wrong"
    app.screen.handle(Key("ENTER"), app)
    finish()
    app.step(0)
    assert app.toast_text == "Wardrift did not accept that username and password"
    assert app.toast_color == gfx.AMBER and app.stats.signed_in() == "" and app.sites.asked == []
    assert screen.action(app)[0] == "Sign in"
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "blackbeard", \
        "only the password is typed again"
    app.screen.handle(Key("ESC"), app)
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)
    opened(app, 3)
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "", "a typed name is not kept"


def test_when_wardrift_ends_the_sign_in_the_page_says_so_and_remembers_the_name(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 3)
    app.clock.move(3600)
    app.sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    assert "Wardrift ended the sign-in. Sign in again." in " ".join(lines) and "41,077" not in lines
    assert screen.action(app)[0] == "Sign in" and ("D", "Sign out") not in screen.hints(app)
    assert ("D", "Erase") in screen.hints(app), "the name and the numbers are still on the device"
    amber = [text for text, _, _, color in inked_now(app) if color == gfx.AMBER]
    assert amber and "Wardrift ended the sign-in." in " ".join(amber)
    screen.page = 0
    lines = said(app, drawn)
    assert "Sign in again" in lines and "Not signed in yet" not in lines
    screen.page = 3
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "blackbeard"


def inked_now(app):
    found, put = [], gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        found.append((text, 0, 0, fill))
        return put(canvas, xy, text, f, fill, anchor)
    gfx.Canvas.put = record
    try:
        app.compose()
    finally:
        gfx.Canvas.put = put
    return found


def test_signing_out_asks_first_and_erases_the_sign_in_and_the_wardrift_numbers(device, tmp_path, drawn):
    path = tmp_path / "stats.json"
    app = linked(tmp_path, path=path)
    screen = opened(app, 3)
    assert "tok-1" in path.read_text()
    act(app, "Sign out")
    ask = app.screen
    assert isinstance(ask, screens.Confirm) and ask.title == "Sign out of Wardrift?"
    press(app, "ESC")
    assert app.screen is screen and app.stats.signed_in() == "blackbeard"
    act(app, "Sign out")
    press(app, "ENTER")
    assert app.screen is screen and app.stats.signed_in() == "blackbeard", "Cancel is the choice it opens on"
    act(app, "Sign out")
    press(app, "RIGHT", "ENTER")
    assert app.screen is screen and app.stats.signed_in() == "" and app.toast_text == "Signed out of Wardrift"
    assert "tok-1" not in path.read_text() and "wardrift" not in json.loads(path.read_text())["services"]
    lines = scrolled(app, drawn)
    assert "41,077" not in lines and screen.action(app)[0] == "Sign in"
    assert "Sign out" not in [label for _, label in screen.hints(app)]
    for page in (0, 1, 2, 3):
        screen.page = page
        assert screen.handle(Key("D"), app) is False and app.screen is screen


def test_what_is_left_after_wardrift_ended_the_sign_in_can_be_erased(device, tmp_path, drawn):
    path = tmp_path / "stats.json"
    app = linked(tmp_path, path=path)
    screen = opened(app, 3)
    app.clock.move(3600)
    app.sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    answered(app)
    answered(app)
    saved = json.loads(path.read_text())
    assert saved["wardrift_session"] == {"username": "blackbeard"} and "41077" in path.read_text()
    act(app, "Erase")
    ask = app.screen
    assert isinstance(ask, screens.Confirm) and ask.title == "Erase Wardrift?"
    press(app, "ENTER")
    assert app.screen is screen and "41077" in path.read_text(), "Cancel is the choice it opens on"
    act(app, "Erase")
    press(app, "RIGHT", "ENTER")
    assert app.screen is screen and app.toast_text == "Wardrift erased from this device"
    saved = json.loads(path.read_text())
    assert saved["wardrift_session"] == {} and "41077" not in path.read_text()
    assert "wardrift" not in saved["services"] and "wardrift" not in saved["history"]
    assert [label for key, label in screen.hints(app) if key == "D"] == []
    assert screen.handle(Key("D"), app) is False
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == ""


def test_a_sign_out_that_cannot_reach_the_storage_says_so(device, tmp_path, monkeypatch):
    app = linked(tmp_path, path=tmp_path / "stats.json")
    screen = opened(app, 3)
    monkeypatch.setattr(app.stats, "sign_out", lambda: False)
    act(app, "Sign out")
    press(app, "RIGHT", "ENTER")
    assert app.screen is screen and app.toast_text == stats_screen.NOT_ERASED and app.toast_color == gfx.AMBER
    assert gfx.Canvas().text_width(stats_screen.NOT_ERASED, gfx.font("bold", 10)) <= gfx.W - 32, \
        "one line of a notice on the CardputerZero"


def test_growth_is_said_with_the_time_it_took_and_old_numbers_say_when_they_last_grew(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    held, day = app.stats, 86400
    points = held.data["history"]["wigle"]
    points.insert(0, [app.clock.now - 21 * day, 48211 - 2211])
    lines = scrolled(app, drawn)
    assert "▲ 2,211 in 21 days" in lines and not any("this week" in line for line in lines)
    assert app.stats.view("wigle", app.accounts())["growth"] == (2211, 21 * day)
    points[0][0] = app.clock.now - 6 * day
    screen.top = 0
    assert "▲ 2,211 this week" in scrolled(app, drawn)
    points[0][0] = app.clock.now - day
    screen.top = 0
    assert "▲ 2,211 in 1 day" in scrolled(app, drawn)
    points[0][0] = app.clock.now - 21 * day
    for service in stats.SERVICES:
        app.sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet", reached=False)
    app.clock.move(10 * day)
    answered(app)
    answered(app)
    screen.top = 0
    lines = scrolled(app, drawn)
    assert "Last new find 10 days ago" in lines and not any(line.startswith("▲ ") for line in lines)
    screen.page = 0
    lines = said(app, drawn)
    assert "48,211" in lines and not any(line.startswith("▲ ") for line in lines)


def test_growth_with_no_room_for_its_time_is_cut_to_the_number_alone(tmp_path, drawn):
    app = linked(tmp_path)
    opened(app)
    held = app.stats
    key = stats.mark("wigle", app.accounts())
    held.data["services"]["wigle"]["numbers"] = dict(NUMBERS["wigle"], wifi=888888888, user="w" * 40)
    held.data["history"]["wigle"] = [[app.clock.now - 3 * 86400, 888888888 - 123456], [app.clock.now, 888888888]]
    assert held.data["services"]["wigle"]["owner"] == key
    lines = said(app, drawn)
    assert "▲ 123,456" in lines and "▲ 123,456 in" not in lines and "▲ 123,456 in 3 days" not in lines


def test_account_replacement_on_the_same_clock_tick_refreshes_the_cached_settings(tmp_path):
    import os

    app = linked(tmp_path)
    path = tmp_path / "accounts.json"
    before = app.accounts()
    info = path.stat()
    accounts.save(dict(before, wigle_token="replacement"), path)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert path.stat().st_mtime_ns == info.st_mtime_ns
    assert app.accounts()["wigle_token"] == "replacement"


def test_a_new_key_typed_within_a_minute_says_the_site_is_asked_within_a_minute(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    app.clock.move(20)
    saved = dict(KEYS, wigle_token="another0token")
    accounts.save(saved, tmp_path / "accounts.json")
    lines = scrolled(app, drawn)
    assert "WiGLE is asked within a minute." in " ".join(lines) and "Asking WiGLE" not in " ".join(lines)
    assert ("Waiting to ask" if device == "cardputer" else "Waiting") in lines and "Reading your stats" not in lines
    assert "48,211" not in lines and app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    screen.page = 0
    assert "Waiting to ask" in said(app, drawn)
    screen.page = 1
    act(app, "Refresh")
    assert app.toast_text == "Just asked. Try again in a minute" and app.sites.asked == []
    app.clock.move(41)
    app.sites.open.clear()
    screen.top = 0
    lines = scrolled(app, drawn)
    assert "Asking WiGLE now." in " ".join(lines)
    app.sites.open.set()
    answered(app)
    assert app.sites.names() == ["wigle"]


def test_refresh_asks_again_but_not_twice_in_a_minute_and_says_why_not(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    act(app, "Refresh")
    assert app.toast_text == "Just asked. Try again in a minute" and app.sites.asked == []
    app.clock.move(61)
    app.sites.open.clear()
    act(app, "Refresh")
    assert sorted(screen.asked) == ["wardrift", "wdgwars", "wigle"]
    lines = said(app, drawn)
    if device == "cardputer":
        assert "Wi-Fi networks · reading" in lines and "48,211" in lines
    else:
        assert lines.count("reading") == 3 and "48,211" in lines
    act(app, "Refresh")
    assert app.toast_text == "Already reading"
    app.sites.open.set()
    answered(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"] and screen.asked == set()
    screen.page = 2
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    assert app.sites.names() == ["wdgwars"], "on the page of a site, only that site is asked"
    app.clock.move(61)
    app.sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars asks to wait a while", wait=15 * 60)
    act(app, "Refresh")
    answered(app)
    assert app.toast_text == "WDGWars asks to wait a while" and app.toast_color == gfx.AMBER
    app.clock.move(61)
    act(app, "Refresh")
    assert app.toast_text == "Try again in 14 min" and app.sites.names() == ["wdgwars"]
    app.clock.move(5 * 60)
    act(app, "Refresh")
    assert app.toast_text == "Try again in 9 min" and app.sites.asked == []


def test_r_says_just_asked_only_within_the_minute_after_a_question(device, tmp_path):
    app = linked(tmp_path)
    app.sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE is busy (503)", wait=5 * 60)
    opened(app, 1)
    said, at = [], 0
    for when in (30, 61, 150, 211, 260, 296):
        app.clock.move(when - at)
        at = when
        act(app, "Refresh")
        said.append((when, app.toast_text))
    assert said == [(30, "Try again in 5 min"), (61, "Try again in 4 min"), (150, "Try again in 3 min"),
                    (211, "Try again in a minute"), (260, "Try again in a minute"),
                    (296, "Try again in a moment")], "from 61 seconds on, WiGLE was not just asked"


def test_refresh_with_nothing_linked_says_what_to_do_first(device, tmp_path):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app)
    assert ("R", "Refresh") not in screen.hints(app)
    screen.handle(Key("R"), app)
    assert app.toast_text == "Add a key under Settings > Keys first"
    screen.page = 1
    screen.handle(Key("R"), app)
    assert app.toast_text == "Add a key under Settings > Keys first"
    screen.page = 3
    screen.handle(Key("R"), app)
    assert app.toast_text == "Sign in to Wardrift first" and app.sites.asked == []
    screen.handle(Key("R", repeat=True), app)
    assert app.sites.asked == []


def test_with_no_internet_the_saved_numbers_stay_and_the_page_says_how_old_they_are(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    app.clock.move(2 * 3600 + 120)
    for service in stats.SERVICES:
        app.sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet", reached=False)
    app.clock.move(3600)
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    assert "48,211" in lines and app.toast_text != "No internet", "only a refresh by hand ends in a notice"
    if device == "cardputer":
        assert "SAVED" in lines and "3 h ago · no internet" in lines
    else:
        assert "saved" in lines and "No internet" in lines and "3 h ago" in lines
    screen.page = 0
    lines = said(app, drawn)
    if device == "cardputer":
        assert "Wi-Fi networks · saved" in lines and "48,211" in lines
    else:
        assert "48,211" in lines
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    assert app.toast_text == "No internet" and app.toast_color == gfx.AMBER
    asked = len(app.sites.asked)
    app.clock.move(2)
    said(app, drawn)
    act(app, "Refresh")
    assert app.toast_text == "Just asked. Try again in a moment" and len(app.sites.asked) == asked
    for _ in range(4):
        app.clock.move(2)
        said(app, drawn)
    act(app, "Refresh")
    answered(app)
    assert app.toast_text == "No internet" and len(app.sites.asked) > asked, "asked again within the minute"


def test_a_site_asked_for_the_first_time_says_it_is_reading_and_then_what_went_wrong(device, tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.open.clear()
    app.open("Stats")
    screen = app.screen
    screen.page = 1
    lines = scrolled(app, drawn)
    assert "Asking WiGLE now." in " ".join(lines)
    if device == "cardputer":
        assert "Reading your stats" in lines and "READING" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("R", "Refresh"), ("Esc", "Back")]
    else:
        assert "Reading" in lines
    app.sites.reply["wigle"] = stats.Answer(stats.ERROR, stats.UNREADABLE % "WiGLE")
    app.sites.open.set()
    answered(app)
    screen.top = 0
    lines = scrolled(app, drawn)
    text = " ".join(lines).replace("\u00a0", " ")
    assert "WiGLE sent an answer this version cannot read" in text and "Nothing is saved from WiGLE yet." in text
    if device == "cardputer":
        assert "NO ANSWER" in lines and "Press R to ask again." in text
    else:
        assert "No answer" in lines and "K3 > Refresh asks again." in text


def every_case(app):
    """Each page in every state a site can be in, with ordinary, enormous, odd and nearly empty numbers."""
    held = app.stats
    for name, numbers in (("sample", NUMBERS), ("big", BIG), ("odd", ODD), ("only", ONLY), ("nameless", NAMELESS)):
        for state, detail in ((stats.OK, ""), (stats.OFFLINE, "No internet"), (stats.BUSY, "WiGLE is busy (503)"),
                              (stats.ERROR, "W" * 160), (stats.AUTH, "WiGLE did not accept the key")):
            for service in stats.SERVICES:
                key = stats.mark(service, app.accounts(), held.data["wardrift_session"])
                held.data["services"][service] = {
                    "state": state, "detail": detail, "key": key, "owner": key, "numbers": dict(numbers[service]),
                    "time": app.clock.now - 86400 * 3, "checked": app.clock.now, "wait_until": 0}
                held.data["history"][service] = [[app.clock.now - 86400 * 30, 5], [app.clock.now - 86400 * 3, 9],
                                                 [app.clock.now, 999999999999999]] if name == "big" else []
            yield "%s %s" % (name, state)
    for state, detail in ((stats.ERROR, ""), (stats.BUSY, "No answer in time"), (stats.SIGN_IN, stats.ENDED),
                          (stats.AUTH, "")):
        for service in stats.SERVICES:
            key = stats.mark(service, app.accounts(), held.data["wardrift_session"])
            held.data["services"][service] = {"state": state, "detail": detail, "key": key, "owner": "",
                                              "numbers": {}, "time": 0, "checked": app.clock.now, "wait_until": 0}
            held.data["history"].pop(service, None)
        yield "nothing %s" % state
    held.data["services"].clear()
    held.data["wardrift_session"] = {"username": "blackbeard"}
    yield "ended"
    held.data["wardrift_session"] = {}
    yield "signed out"


def test_no_page_ever_breaks_or_draws_past_the_screen_whatever_a_site_sends(device, tmp_path, monkeypatch):
    app = linked(tmp_path)
    screen = opened(app)
    quiet = app.stats.due
    monkeypatch.setattr(app.stats, "due", lambda *args, **kwargs: False)
    seen = 0
    for case in every_case(app):
        for page in range(4):
            screen.page, screen.top = page, 0
            for row in range(3 if not page else 1):
                screen.row = row
                found = inked(app, monkeypatch)
                assert found, (case, page)
                seen += 1
            if app.square and page:
                for _ in range(45):
                    press(app, "DOWN")
                    found += inked(app, monkeypatch)
            assert not [words for words, _, _, _ in found if "↔" in words and "…" in words], (case, page)
            assert isinstance(screen.hints(app), list)
            press(app, "TAB", "ESC") if app.square else None
    assert seen > 100 and quiet is not None
    app.stats.signing = lambda: True
    for page in range(4):
        screen.page = page
        assert inked(app, monkeypatch)


def test_on_a_hat_no_stats_page_names_a_key_that_only_the_cardputer_has(device, tmp_path, drawn, monkeypatch):
    texts = []

    def read(app):
        del drawn[:]
        test_pi_words.look(app)
        texts.extend(list(drawn) + scrolled(app, drawn) + [app.toast_text or ""])

    app = linked(tmp_path)
    screen = opened(app)
    with monkeypatch.context() as patch:
        patch.setattr(app.stats, "due", lambda *args, **kwargs: False)
        for case in every_case(app):
            for page in range(4):
                screen.page, screen.top = page, 0
                read(app)
                screen.ask(app)
                read(app)
    screen.page = 3
    app.stats.data["wardrift_session"] = dict(SESSION)
    act(app, "Sign out")
    read(app)
    press(app, "ESC")
    unlinked = linked(tmp_path / "unlinked", keys=None, signed_in=False)
    screen = opened(unlinked)
    for page in range(4):
        screen.page, screen.top = page, 0
        read(unlinked)
        screen.ask(unlinked)
        read(unlinked)
    press(unlinked, "ENTER")
    read(unlinked)
    press(unlinked, *"blackbeard", "ENTER")
    read(unlinked)
    press(unlinked, "ESC")
    test_pi_words.said(device, texts, [("Press R to ask again.", "K3 > Refresh asks again.")])
    named = [text for text in texts if KEYBOARD.search(text)]
    assert device == "cardputer" or not named, named
    text = " ".join(texts)
    for words in ("Sign out of Wardrift?", "Wardrift username", "Wardrift password", "Sign in to Wardrift first",
                  "Add a key under Settings > Keys first", "Just asked. Try again in a minute"):
        assert words in text, words


def test_every_color_of_the_pages_has_a_place_in_the_themes(device, tmp_path, monkeypatch):
    seen = Seen()
    monkeypatch.setitem(gfx.THEMES, "seen", seen)
    app = linked(tmp_path)
    screen = opened(app)
    gfx.set_theme("seen")
    monkeypatch.setattr(app.stats, "due", lambda *args, **kwargs: False)
    for case in every_case(app):
        for page in range(4):
            screen.page, screen.top = page, 0
            app.compose()
    colors = {color for color in seen.asked if isinstance(color, tuple)}
    assert {gfx.GOLD, gfx.CYAN, gfx.GREEN, gfx.VIOLET, gfx.AMBER} <= colors
    assert colors - set(gfx.LIGHT) <= SAME_IN_EVERY_THEME, sorted(colors - set(gfx.LIGHT) - SAME_IN_EVERY_THEME)


def pills(app, monkeypatch):
    """Each pill the screen draws now, as (text, fill, height, radius)."""
    found, pill = [], gfx.Canvas.pill

    def record(canvas, x, y, text, f, fg, bg, **more):
        found.append((text, bg, more.get("height"), more.get("radius")))
        return pill(canvas, x, y, text, f, fg, bg, **more)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "pill", record)
        app.compose()
    return found


def test_the_mark_of_the_chosen_row_stands_out_from_its_row(tmp_path, monkeypatch):
    app = linked(tmp_path, keys=None, signed_in=False)
    opened(app)
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.BG), ("NO KEY", gfx.SURFACE_2), ("SIGN IN", gfx.GOLD_DIM)]
    press(app, "DOWN")
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.SURFACE_2), ("NO KEY", gfx.BG), ("SIGN IN", gfx.GOLD_DIM)]
    press(app, "DOWN")
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.SURFACE_2), ("NO KEY", gfx.SURFACE_2), ("SIGN IN", gfx.GOLD_DIM)]


def test_every_pillow_version_draws_the_marks_and_the_stats_icon_the_same(tmp_path, monkeypatch):
    """The pictures in the docs are drawn once and compared on every Pillow version. Older versions round a pill
    with half its height as the radius, and a shape on part of a pixel, a pixel differently."""
    from PIL import Image, ImageDraw
    from quartermaster.ui import icons
    app = linked(tmp_path)
    screen = opened(app)
    grown(app)
    shapes = []
    for page in range(4):
        screen.page = page
        shapes += pills(app, monkeypatch)
    app.stats.record("wigle", stats.Answer(stats.AUTH, "WiGLE did not accept the name and token"))
    for page in (0, 1):
        screen.page = page
        shapes += pills(app, monkeypatch)
    assert {text for text, _, _, _ in shapes} >= {"LIVE", "KEY REFUSED", "World #1,520 ▲12"}
    assert {(height, radius) for _, _, height, radius in shapes} == {(13, 7)}

    class Whole(ImageDraw.ImageDraw):
        def rounded_rectangle(self, box, radius=0, **more):
            assert all(isinstance(value, int) for value in tuple(box) + (radius,)), (box, radius)
            return super().rounded_rectangle(box, radius=radius, **more)
    for size in (10, 12, 18, 26):
        mask = Image.new("L", (size * 4, size * 4), 0)
        icons.podium(Whole(mask), size * 4)
        left, top, right, bottom = mask.getbbox()
        assert 0 <= left < right <= size * 4 and 0 <= top < bottom <= size * 4
        bars = [bool(mask.getpixel((x, bottom - 2))) for x in range(size * 4)]
        assert sum(1 for before, after in zip([False] + bars, bars) if after and not before) == 3


def test_the_logo_of_a_site_is_drawn_once_it_is_there_and_a_lettered_badge_until_then(device, tmp_path, drawn):
    from PIL import Image
    app = linked(tmp_path)
    opened(app)
    lines = said(app, drawn)
    assert all(letters in lines for letters in ("WI", "WD", "WA"))
    blue = Image.new("RGBA", (64, 64), (0, 0, 255, 255))
    app.stats.logos.picture = lambda service: blue if service == "wigle" else None
    picture = app.compose()
    lines = said(app, drawn)
    assert "WI" not in lines and "WD" in lines and "WA" in lines
    colors = {color for count, color in picture.convert("RGB").getcolors(100000)}
    assert (0, 0, 255) in colors
    wide = Image.new("RGBA", (96, 40), (0, 0, 255, 255))
    tile = stats_screen.plate("wide", wide, 28)
    assert tile.size == (28, 28) and tile.getpixel((14, 2))[:3] == (255, 255, 255)
    assert tile.getpixel((14, 14))[:3] == (0, 0, 255) and tile.getpixel((0, 0))[3] == 0
    assert stats_screen.plate("wide", wide, 28) is tile
    newer = Image.new("RGBA", (96, 40), (255, 0, 0, 255))
    changed = stats_screen.plate("wide", newer, 28)
    assert changed is not tile and changed.getpixel((14, 14))[:3] == (255, 0, 0), "a logo read again is drawn again"
    nearly_square = Image.new("RGBA", (120, 96), (0, 0, 255, 255))
    filled = stats_screen.plate("nearly", nearly_square, 28)
    assert filled.getpixel((14, 2))[:3] == (0, 0, 255) and filled.getpixel((2, 14))[:3] == (0, 0, 255), \
        "a picture that is about square fills the plate"


def test_the_sites_are_asked_only_while_stats_is_open(device, tmp_path):
    app = linked(tmp_path)
    for name in ("Settings", "Radio", "Logs", "Hardware"):
        app.open(name)
        app.compose()
    app.home()
    app.compose()
    assert app.sites.asked == []
    opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    app.home()
    assert app.stats.open is False and app.stats.logos.go() is False
    app.clock.move(86400)
    app.compose()
    app.step(0)
    assert app.sites.asked == []
    wanted = app.stats.logos.wanted
    opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"] and app.stats.open is True
    assert app.stats.logos.wanted > wanted


def test_an_answer_that_comes_after_stats_was_left_is_kept_and_reads_no_logo(device, tmp_path):
    app = linked(tmp_path)
    app.sites.open.clear()
    app.open("Stats")
    app.compose()
    app.home()
    app.compose()
    app.sites.open.set()
    answered(app)
    assert app.stats.view("wigle", app.accounts())["numbers"] == NUMBERS["wigle"]
    assert app.stats.logos.wanted == 0, "with the menu showing nothing more is read"
    opened(app)
    assert app.stats.logos.wanted == 1 and app.sites.names() == ["wigle", "wdgwars", "wardrift"]


def test_an_answer_that_arrives_wakes_the_screen(tmp_path):
    app = linked(tmp_path)
    app.sites.open.clear()
    opened_at = time.monotonic()
    app.open("Stats")
    app.compose()
    app.step(0)
    app.dirty = False
    app.sites.open.set()
    finish()
    app.step(0)
    assert app.dirty and time.monotonic() - opened_at < 5


def test_the_real_app_keeps_its_stats_beside_the_keys(tmp_path):
    app = make_app(tmp_path, keys=KEYS)
    assert app.stats.path == tmp_path / "stats.json" and app.stats.logos.folder == tmp_path / "logos"
    assert app.stats.endpoints == {service: "http://127.0.0.1:9" for service in stats.SERVICES}
    looked = []
    app.stats.logos.get = lambda url: looked.append(url) or b""
    app.open("Stats")
    app.compose()
    finish()
    app.step(0)
    view = app.stats.view("wigle", app.accounts())
    assert view["state"] in (stats.OFFLINE, stats.BUSY) and view["numbers"] == {}
    for thread in threading.enumerate():
        if thread.name == "stats-logos":
            thread.join(10)
    assert looked == [] and not (tmp_path / "logos").exists(), "no logo is looked for before a site has sent stats"


def test_each_box_of_the_wardrift_sign_in_says_what_ok_does(device, tmp_path, drawn):
    app = linked(tmp_path, signed_in=False)
    opened(app, 3)
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.hints(app)[0] == ("OK", "Next")
    lines = said(app, drawn)
    assert device == "cardputer" or ("OK next · K3 keyboard" in lines and "OK save · K3 keyboard" not in lines)
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    assert app.screen.title == "Wardrift password" and app.screen.hints(app)[0] == ("OK", "Sign in")
    lines = said(app, drawn)
    assert device == "cardputer" or ("OK sign in · K3 keyboard" in lines and "OK save · K3 keyboard" not in lines)
    assert screens.TextInput("Node name", None).hints(app)[0] == ("OK", "Save"), "every other box saves"
    app.push(screens.TextInput("Node name", None))
    assert device == "cardputer" or "OK save · K3 keyboard" in said(app, drawn)


def test_refresh_during_a_sign_in_says_that_it_is_signing_in(tmp_path, monkeypatch):
    app = linked(tmp_path, keys=None, signed_in=False)
    gate = threading.Event()

    def sign_in(username, password, base):
        gate.wait(5)
        return stats.Answer(stats.OK, "Signed in to Wardrift as %s" % username), dict(SESSION, username=username)
    monkeypatch.setattr(stats, "sign_in_wardrift", sign_in)
    screen = opened(app, 3)
    app.stats.sign_in("blackbeard", "word")
    try:
        for page in (3, 0):
            screen.page = page
            screen.handle(Key("R"), app)
            assert app.toast_text == "Already signing in" and app.sites.asked == [], page
            app.toast_text = ""
    finally:
        gate.set()
        finish()
    app.step(0)
    assert app.stats.signed_in() == "blackbeard"


def test_a_site_that_asks_to_wait_says_when_it_is_asked_again(device, tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=15 * 60)
    opened(app, 1)
    text = " ".join(scrolled(app, drawn))
    assert "Nothing is saved from WiGLE yet. It is asked again in 15 min." in text
    assert "Press R to ask again." not in text and "K3 > Refresh asks again." not in text
    app.clock.move(61)
    act(app, "Refresh")
    assert app.toast_text == "Try again in 14 min" and app.sites.names() == ["wigle", "wdgwars", "wardrift"]


def test_a_new_key_does_not_wait_for_what_the_site_told_the_old_one(device, tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=15 * 60)
    opened(app, 1)
    app.clock.move(20)
    accounts.save(dict(KEYS, wigle_token="another0token"), tmp_path / "accounts.json")
    assert "WiGLE is asked within a minute." in " ".join(scrolled(app, drawn))
    act(app, "Refresh")
    assert app.toast_text == "Just asked. Try again in a minute"
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    app.clock.move(41)
    app.sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    answered(app)
    answered(app)
    assert app.sites.names() == ["wigle"] and "48,211" in scrolled(app, drawn)


def test_one_badge_is_one_badge(tmp_path, drawn):
    assert stats_screen.pills("wdgwars", {"badges": 1})[0][0] == "★ 1 badge"
    assert stats_screen.pills("wdgwars", {"badges": 2})[0][0] == "★ 2 badges"
    app = linked(tmp_path)
    app.sites.reply["wdgwars"] = stats.Answer(stats.OK, "", dict(NUMBERS["wdgwars"], badges=1))
    opened(app, 2)
    lines = said(app, drawn)
    assert "★ 1 badge" in lines and "★ 1 badges" not in lines


def test_a_level_on_wdgwars_shows_on_every_screen(device, tmp_path, drawn):
    assert stats_screen.facts("wdgwars", {"level": 7}) == [("Level", "7", stats_screen.GOLD)]
    assert stats_screen.facts("wdgwars", {"gang": "Night Owls", "level": 0}) == [
        ("Gang", "Night Owls", stats_screen.GREEN), ("Level", "0", stats_screen.GOLD)]
    assert stats_screen.facts("wdgwars", {"badges": 3}) == []
    app = linked(tmp_path)
    app.sites.reply["wdgwars"] = stats.Answer(stats.OK, "", dict(NUMBERS["wdgwars"], level=7))
    opened(app, 2)
    lines = scrolled(app, drawn)
    if device == "cardputer":
        assert "Level 7" in lines
    else:
        assert lines.index("Level") + 1 == lines.index("7"), "its own row, after the gang"
        assert lines.index("Gang") < lines.index("Level") < lines.index("New APs today")


def test_old_numbers_say_their_age_and_why_beside_the_name_of_the_site(tmp_path, drawn, monkeypatch):
    app = linked(tmp_path)
    screen = opened(app, 1)
    for service in stats.SERVICES:
        app.sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet", reached=False)
    app.clock.move(3 * 3600)
    answered(app)
    answered(app)
    assert "3 h ago · no internet" in said(app, drawn)
    for days in (200, 3800):
        app.clock.move(days * 86400)
        answered(app)
        answered(app)
        for page in (1, 2, 3):
            screen.page = page
            lines = said(app, drawn)
            age = "%d days ago · no internet" % (days if days == 200 else 4000)
            assert age in lines and "SAVED" in lines, (page, lines)
            found = {text: (left, right) for text, left, right, _ in inked(app, monkeypatch)}
            assert found[age][0] >= found[stats.NAMES[stats.SERVICES[page - 1]]][1] + 6, (page, found)


def test_the_age_and_the_reason_keep_clear_of_the_name_however_long_and_the_age_is_whole_without_it(
        tmp_path, drawn, monkeypatch):
    app = linked(tmp_path)
    opened(app, 2)
    app.sites.reply["wdgwars"] = stats.Answer(stats.OFFLINE, "No internet", reached=False)
    app.clock.move(3 * 3600)
    answered(app)
    answered(app)
    whole, alone = [], []
    for letters in range(11, 60):
        monkeypatch.setitem(stats_screen.WHY, stats.OFFLINE, "n" * letters)
        found = {text: (left, right) for text, left, right, _ in inked(app, monkeypatch)}
        age = "3 h ago · " + "n" * letters
        if age in found:
            whole.append(letters)
            assert found[age][0] >= found["WDGWars"][1] + 6, letters
        else:
            alone.append(letters)
            assert "3 h ago" in found and "SAVED" in found and not any("…" in line for line in found), letters
    assert whole and alone and max(whole) < min(alone)


def test_a_number_too_long_for_the_page_is_said_short_and_as_large_as_the_others(tmp_path, monkeypatch):
    app = linked(tmp_path)
    app.sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=999999999999999))
    opened(app, 1)
    sizes, put = {}, gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        sizes[text] = f.size
        return put(canvas, xy, text, f, fill, anchor)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    app.compose()
    assert sizes.get("1000T") == 27 and "999,999,999,999,999" not in sizes
    app.clock.move(4 * 3600)
    app.sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    answered(app)
    answered(app)
    assert sizes.get("48,211") == 27


def cut(app, drawn, screen):
    """The texts of the four pages that were cut short, at every step of the list on a HAT."""
    found = []
    for page in range(4):
        screen.page, screen.top = page, 0
        found += [line for line in scrolled(app, drawn) if "…" in line]
    return found


def test_the_sample_numbers_are_drawn_whole_while_live_saved_and_being_read(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    grown(app)
    assert cut(app, drawn, screen) == []
    for service in stats.SERVICES:
        app.sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    app.clock.move(3 * 3600 + 60)
    answered(app)
    answered(app)
    assert cut(app, drawn, screen) == []
    screen.page, screen.top = 1, 0
    lines = said(app, drawn)
    assert ("3 h ago · no internet" if device == "cardputer" else "3 h ago") in lines, \
        "the age of saved numbers is on the first screen"
    if device == "st7735-128":
        assert "Wi-Fi" in lines and "saved" in lines and "Wi-Fi networks" not in lines
    app.clock.move(61)
    app.sites.open.clear()
    screen.page = 0
    act(app, "Refresh")
    try:
        assert cut(app, drawn, screen) == []
    finally:
        app.sites.open.set()
        answered(app)


def test_on_the_first_page_a_number_is_written_short_only_when_it_does_not_fit(device, tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.reply["wardrift"] = stats.Answer(stats.OK, "", dict(NUMBERS["wardrift"], networks=141077))
    app.sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=14107700))
    app.sites.reply["wdgwars"] = stats.Answer(stats.OK, "", dict(NUMBERS["wdgwars"], total=999999999999))
    opened(app)
    lines = said(app, drawn)
    assert "141,077" in lines and "14,107,700" in lines
    assert ("1T" in lines) if device != "st7789-240" else ("999,999,999,999" in lines or "1T" in lines)


def test_on_a_hat_a_page_with_nothing_to_show_has_its_title_in_the_color_of_the_fault(device, tmp_path, monkeypatch):
    app = linked(tmp_path)
    app.sites.reply["wdgwars"] = stats.Answer(stats.AUTH, "WDGWars did not accept the key")
    app.sites.reply["wigle"] = stats.Answer(stats.ERROR, stats.UNREADABLE % "WiGLE")
    screen = opened(app, 2)
    colors = {text: color for text, _, _, color in inked(app, monkeypatch)}
    screen.page = 1
    colors.update({text: color for text, _, _, color in inked(app, monkeypatch)})
    if device == "cardputer":
        assert colors["KEY REFUSED"] == stats_screen.WHITE and colors["NO ANSWER"] == gfx.AMBER
    else:
        assert colors["Key refused"] == gfx.RED and colors["No answer"] == gfx.AMBER
    screen.page = 3
    app.stats.data["wardrift_session"] = {}
    title = "Sign in to Wardrift" if device == "cardputer" else "Sign in"
    assert {text: color for text, _, _, color in inked(app, monkeypatch)}[title] == stats_screen.COLORS["wardrift"]


def test_on_a_hat_a_path_through_the_menus_is_not_broken_at_its_arrow(device, tmp_path, drawn):
    if device == "cardputer":
        return
    app = linked(tmp_path / "new", keys=None, signed_in=False)
    screen = opened(app)
    for page in (1, 2):
        screen.page, screen.top = page, 0
        lines = scrolled(app, drawn)
        assert any("Settings\u00a0>\u00a0Keys." in line for line in lines), (page, lines)
    app = linked(tmp_path / "old")
    app.sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the name and token")
    app.sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars is busy (503)")
    screen = opened(app)
    for page, words in ((1, "Settings\u00a0>\u00a0Keys."), (2, "K3\u00a0>\u00a0Refresh")):
        screen.page, screen.top = page, 0
        lines = scrolled(app, drawn)
        assert any(words in line for line in lines), (page, lines)
        assert not [line for line in lines if line.startswith(">") or line.endswith(">")]


def test_on_a_hat_a_notice_keeps_a_path_through_the_menus_whole(device, tmp_path, drawn):
    if device == "cardputer":
        return
    app = linked(tmp_path, keys=None, signed_in=False)
    opened(app)
    for words in ("Add a key under Settings > Keys first", "Add your upload keys under Settings > Keys"):
        app.toast(words, gfx.AMBER)
        lines = said(app, drawn)
        assert any("Settings\u00a0>\u00a0Keys" in line for line in lines), lines
        assert not [line for line in lines if line.startswith(">") or line.endswith(">")], lines


def test_on_a_hat_a_page_starts_at_its_top_again_when_numbers_turn_into_words_or_words_into_numbers(
        device, tmp_path, drawn, monkeypatch):
    if device == "cardputer":
        return
    monkeypatch.setattr(stats_screen, "LINK_SQUARE", " ".join([stats_screen.LINK_SQUARE] * 3))
    app = linked(tmp_path / "out")
    screen = opened(app, 3)
    press(app, *["DOWN"] * 60)
    app.compose()
    assert screen.top > 0
    act(app, "Sign out")
    press(app, "RIGHT", "ENTER")
    lines = said(app, drawn)
    assert screen.top == 0 and any(line.startswith("Sign in with your") for line in lines), lines
    assert "↔ site · ↕ · OK sign in" in lines, "words that scroll, so the page could have stayed down"
    app = linked(tmp_path / "in")
    app.sites.reply["wigle"] = stats.Answer(stats.ERROR, "WiGLE said a great many words about what went wrong " * 3)
    screen = opened(app, 1)
    press(app, *["DOWN"] * 60)
    lines = said(app, drawn)
    if device == "st7789-240":
        assert screen.top == 0 and "↔ site · K3 actions" in lines, "the longest words a site can say fit here"
    else:
        assert screen.top > 0 and "↔ site · ↕ · K3 actions" in lines, "the footer says that the words scroll"
    app.sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    lines = said(app, drawn)
    assert screen.top == 0 and "48,211" in lines and "blackbeard · since 2021" in lines


def test_the_first_page_of_a_hat_says_why_a_site_gave_no_answer_once_and_in_amber_where_no_mark_fits(
        device, tmp_path, monkeypatch):
    if device == "cardputer":
        return
    app = linked(tmp_path)
    app.sites.reply["wardrift"] = stats.Answer(stats.BUSY, "Wardrift is busy (503)")
    app.sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars said more words than this narrow line can hold")
    opened(app)
    found = inked(app, monkeypatch)
    texts, colors = [words for words, _, _, _ in found], {words: color for words, _, _, color in found}
    if device == "st7789-240":
        assert texts.count("no answer") == 2 and texts.count("No answer") == 1, "said twice only when nothing else fits"
        assert colors["Wardrift is busy (503)"] == gfx.MUTED and colors["no answer"] == gfx.AMBER
    else:
        assert texts.count("No answer") == 2 and "no answer" not in texts and colors["No answer"] == gfx.AMBER
    app = linked(tmp_path / "other")
    app.sites.reply["wigle"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    app.sites.reply["wdgwars"] = stats.Answer(stats.ERROR, "WDGWars answered 404")
    opened(app)
    texts = [words for words, _, _, _ in inked(app, monkeypatch)]
    assert "No internet" in texts and "Site error" in texts, "only a second No answer gives way to the reason"
    assert "No internet connection" not in texts and "WDGWars answered 404" not in texts


def test_a_reason_too_long_for_its_row_on_the_first_page_is_said_short_and_whole(tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.reply["wigle"] = stats.Answer(stats.BUSY, "Connection problem: the answer could not be read",
                                            reached=False)
    app.sites.reply["wdgwars"] = stats.Answer(stats.ERROR, stats.UNREADABLE % "WDGWars")
    app.sites.reply["wardrift"] = stats.Answer(stats.ERROR, "Wardrift answered 418: " + "a reason " * 20)
    opened(app)
    lines = said(app, drawn)
    for words in ("Connection problem", "Site error", "Wardrift answered 418"):
        assert words in lines, (words, lines)
    assert not [line for line in lines if "…" in line], lines
    app.sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE is busy (503)", wait=5 * 60)
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    assert "WiGLE is busy (503)" in said(app, drawn), "a reason that fits is said whole"


def test_the_footer_of_a_hat_names_k3_only_when_k3_has_something_to_offer(device, tmp_path, drawn, monkeypatch):
    if device == "cardputer":
        return
    app = linked(tmp_path, keys=None, signed_in=False)
    gate = threading.Event()

    def sign_in(username, password, base):
        gate.wait(5)
        return stats.Answer(stats.OK, "Signed in to Wardrift as %s" % username), dict(SESSION, username=username)
    monkeypatch.setattr(stats, "sign_in_wardrift", sign_in)
    screen = opened(app, 3)
    assert "↔ site · OK sign in" in said(app, drawn)
    app.stats.sign_in("blackbeard", "word")
    try:
        lines = said(app, drawn)
        assert "↔ site" in lines and "Signing in" in lines and not any("K3" in line for line in lines)
        assert [label for label, _ in app.square.options(app)] == ["Pan details"]
    finally:
        gate.set()
        finish()
    answered(app)
    answered(app)
    assert any(line.endswith("K3 actions") for line in said(app, drawn))
    screen.page = 0
    assert "↔ · OK open · K3 actions" in said(app, drawn)
    screen.page = 3
    app.clock.move(3600)
    app.sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    act(app, "Refresh")
    answered(app)
    lines = said(app, drawn)
    assert [label for label, _ in app.square.options(app)] == ["Erase", "Pan details"]
    assert ("↔ site · OK sign in · K3 actions" if device == "st7789-240" else "↔ · OK sign in · K3 actions") in lines


def test_the_marks_of_the_pages_are_round_on_the_large_hat_and_square_on_the_small_one(device, tmp_path, monkeypatch):
    app = linked(tmp_path)
    opened(app)
    found, rect = [], gfx.Canvas.rect

    def record(canvas, box, fill=None, outline=None, radius=0, width=1):
        if box[2] - box[0] == box[3] - box[1] and box[2] - box[0] in (2, 3) and box[3] < 26:
            found.append((box[2] - box[0] + 1, radius, fill))
        return rect(canvas, box, fill, outline, radius, width)
    monkeypatch.setattr(gfx.Canvas, "rect", record)
    app.compose()
    if device == "cardputer":
        assert found == []
    else:
        side = 4 if device == "st7789-240" else 3
        assert found == [(side, 2 if side == 4 else 0, gfx.GOLD)] + [(side, 2 if side == 4 else 0, gfx.FAINT)] * 3
