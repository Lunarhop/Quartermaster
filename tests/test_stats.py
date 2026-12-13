"""Stats: what each site says about the user, when a site is asked, and what is kept on the device."""

import functools
import http.client
import http.server
import json
import os
import socket
import ssl
import threading
import time

import pytest

from quartermaster.online import accounts, sitelogos, stats, uploads
from tests.test_uploads import KEYS

NOW = 1795000000
WIGLE = {"success": True, "user": "blackbeard", "rank": 1520, "monthRank": 88, "statistics": {
    "discoveredWiFiGPS": 48211, "discoveredWiFi": 49002, "discoveredBtGPS": 9120, "discoveredCellGPS": 311,
    "eventMonthCount": 14, "eventPrevMonthCount": 22, "totalWiFiLocations": 402113, "prevRank": 1532,
    "prevMonthRank": 91, "first": "2021-04-02 10:11:12", "last": "2026-11-30 08:00:00"}}
WDGWARS = {"username": "blackbeard", "wifi": 30500, "ble": 7400, "aircraft": 1210, "mesh": 64, "total": 39174,
           "badges": ["first-blood", "night-owl", "sky-watcher"], "rank": 212,
           "gang": {"name": "Night Owls", "tag": "OWL"}, "new_ap_limit": {"used": 812, "limit": 5000}}
WARDRIFT = {"characters": [{"name": "Calico", "level": 17, "currency": 2290, "exp": 1860, "exp_to_next_level": 640,
                            "faction_id": 3, "class_name": "Ranger"}],
            "wardrive": {"lifetime": {"access_points_discovered": 41077, "routes_logged": 96, "threats_flagged": 12},
                         "streak_days": 5}}
SESSION = {"token": "tok-1", "expires": "2027-01-01T00:00:00Z", "username": "blackbeard"}
NUMBERS = {"wigle": stats.read_wigle(WIGLE), "wdgwars": stats.read_wdgwars(WDGWARS),
           "wardrift": stats.read_wardrift(WARDRIFT)}
OTHER = dict(KEYS, wigle_token="another0token", wdgwars_key="e" * 64)
WORKERS = tuple("stats-" + service for service in stats.SERVICES) + ("stats-signin",)


class Clock:
    """The time of day and the steady clock, moved together by the test."""

    def __init__(self):
        self.now, self.ticks = NOW, 5000.0

    def time(self):
        return self.now

    def mono(self):
        return self.ticks

    def move(self, seconds):
        self.now += seconds
        self.ticks += seconds


class Answers:
    """Stands in for the three sites: notes every question and answers it with what the test set."""

    def __init__(self):
        self.asked = []
        self.reply = {service: stats.Answer(stats.OK, "", dict(NUMBERS[service])) for service in stats.SERVICES}
        self.open = threading.Event()
        self.open.set()

    def fetch(self):
        return {service: functools.partial(self.ask, service) for service in stats.SERVICES}

    def ask(self, service, saved, base, session=None):
        self.asked.append((service, dict(saved), dict(session or {})))
        self.open.wait(5)
        reply = self.reply[service]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def names(self):
        asked = [service for service, _, _ in self.asked]
        del self.asked[:]
        return sorted(asked, key=stats.SERVICES.index)


class NoLogos:
    """No logo is looked for. How often one was wanted is counted, and of which sites the last time."""

    def __init__(self):
        self.wanted, self.sites, self.on_change = 0, None, lambda: None

    def want(self, sites=None):
        self.wanted, self.sites = self.wanted + 1, sorted(sites, key=stats.SERVICES.index)
        return []

    def picture(self, service):
        return None


def make(clock, sites, path=None, signed_in=True, showing=True):
    held = stats.Stats(path, clock=clock.time, mono=clock.mono, fetch=sites.fetch(), logos=NoLogos())
    if signed_in:
        held.data["wardrift_session"] = dict(SESSION)
    if showing:
        held.opened()
    return held


def finish():
    """Wait until every thread that asks a site or signs in has ended."""
    for thread in threading.enumerate():
        if thread.name in WORKERS:
            thread.join(5)
            assert not thread.is_alive()


def logos():
    """Wait until every reader of logos has ended, also one that a reader started when it was done."""
    while True:
        readers = [thread for thread in threading.enumerate() if thread.name == "stats-logos"]
        if not readers:
            return
        for thread in readers:
            thread.join(5)
            assert not thread.is_alive()


def settle(held):
    """Wait until every question in flight has its answer and the answer is kept."""
    finish()
    assert not held._asks and held._signing is None


def look(held, saved=KEYS, manual=False):
    """Refresh as the screens do, wait for the answers, and say which sites were asked."""
    started = held.refresh(saved, manual=manual)
    settle(held)
    return started


class Sites:
    """One local server standing in for the three sites. It answers each request with the next reply."""

    def __init__(self):
        self.requests, self.replies = [], []
        sites = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sites.requests.append({"method": self.command, "path": self.path,
                                       "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                status, payload = sites.replies.pop(0) if sites.replies else (500, b"")
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def sites():
    made = Sites()
    yield made
    made.close()


def test_what_wigle_says_is_read_as_counts_ranks_and_days():
    assert NUMBERS["wigle"] == {
        "user": "blackbeard", "wifi": 48211, "wifi_all": 49002, "bluetooth": 9120, "cell": 311, "locations": 402113,
        "month": 14, "last_month": 22, "rank": 1520, "month_rank": 88, "prev_rank": 1532, "prev_month_rank": 91,
        "first": "2021-04-02", "last": "2026-11-30"}
    older = stats.read_wigle({"userName": "anne", "statistics": {"discoveredWiFi": 7, "rank": 3, "monthRank": 2}})
    assert older == {"user": "anne", "wifi": 7, "wifi_all": 7, "rank": 3, "month_rank": 2}
    assert stats.read_wigle({"statistics": "none"}) == {} and stats.read_wigle({}) == {}


def test_what_wdgwars_says_is_read_with_its_gang_badges_and_daily_limit():
    assert NUMBERS["wdgwars"] == {
        "user": "blackbeard", "total": 39174, "wifi": 30500, "ble": 7400, "aircraft": 1210, "mesh": 64, "badges": 3,
        "gang": "Night Owls [OWL]", "rank": 212, "new_used": 812, "new_cap": 5000}
    nested = stats.read_wdgwars({"user": {"name": "anne", "wifi_count": 5, "ble_count": 2, "level": 4,
                                          "team": "Crows", "badges": 9, "created_at": "2024-03-09T10:00:00Z"}})
    assert nested == {"user": "anne", "total": 7, "wifi": 5, "ble": 2, "badges": 9, "gang": "Crows", "level": 4,
                      "since": "2024-03-09"}
    assert stats.read_wdgwars({"gang": {"tag": "OWL"}})["gang"] == "OWL"
    assert stats.read_wdgwars({}) == {} and stats.read_wdgwars({"user": 5, "badges": {}}) == {}


def test_what_wardrift_says_is_read_from_the_first_character_and_the_lifetime_counts():
    assert NUMBERS["wardrift"] == {
        "hero": "Calico", "class": "Ranger", "faction": "Technocracy", "level": 17, "coin": 2290, "to_next": 640,
        "networks": 41077, "routes": 96, "threats": 12, "streak": 5, "exp": 1860}
    wrapped = stats.read_wardrift({"data": {"user": {"username": "anne", "created_at": 1700000000},
                                            "characters": ["odd", {"name": "Bo", "faction": "Crusade", "xp": 4}],
                                            "wardrive": {"lifetime": {"access_points_discovered": 9}}}})
    assert wrapped == {"user": "anne", "hero": "Bo", "faction": "Crusade", "networks": 9, "exp": 4,
                       "since": time.strftime("%Y-%m-%d", time.localtime(1700000000))}
    assert stats.read_wardrift({"characters": [{"faction_id": 9}]}) == {}
    assert stats.read_wardrift({"characters": "none", "wardrive": []}) == {}


def test_only_whole_numbers_and_short_clean_words_come_out_of_an_answer():
    odd = stats.read_wigle({"user": "  black\x00beard\n" + "x" * 80, "statistics": {
        "discoveredWiFiGPS": "48211", "discoveredBtGPS": 91.9, "discoveredCellGPS": True, "eventMonthCount": "many",
        "eventPrevMonthCount": float("nan"), "totalWiFiLocations": 10 ** 15, "rank": float("inf"),
        "monthRank": "-3", "first": "yesterday", "last": 20261130}})
    assert odd == {"user": ("blackbeard" + "x" * 80)[:40], "wifi": 48211, "bluetooth": 91}
    assert stats.tidy({"wifi": [1], "user": 5, "rank": None, "gang": "", 7: 3, "coin": 2.0, "level": "12"}) == \
        {"coin": 2, "level": 12}
    assert stats.tidy("no") == {} and stats.tidy(None) == {}


def test_a_rank_of_zero_is_no_place_yet():
    read = stats.read_wigle({"rank": 1520, "monthRank": 0, "statistics": {
        "discoveredWiFi": 7, "prevRank": 0, "prevMonthRank": -1}})
    assert read == {"wifi": 7, "wifi_all": 7, "rank": 1520}
    assert "rank" not in stats.read_wdgwars({"wifi": 5, "rank": 0})
    assert stats.read_wdgwars({"wifi": 5, "rank": 0, "position": 12})["rank"] == 12


def test_wigle_days_given_as_the_names_of_uploads_are_read_too():
    read = stats.read_wigle({"statistics": {"discoveredWiFi": 7, "first": "20210402-00312",
                                            "last": "20261130-01220"}})
    assert (read["first"], read["last"]) == ("2021-04-02", "2026-11-30")
    for odd in ("Not a day at all", "2021-04-0x 10:00", "abcd-ef-gh", "20210402", "2021040-200312", "2021-4-2 10:11",
                "٢٠٢١-٠٤-٠٢ 10:11", "٢٠٢١٠٤٠٢-00312", "", 5.5, 20261130, -1700000000, float("nan"), 10 ** 400, None,
                True, ["2021-04-02"]):
        assert "first" not in stats.read_wigle({"statistics": {"discoveredWiFi": 7, "first": odd}}), odd
    for stamp in (1700000000, 1700000000.5, 1700000000000):
        read = stats.read_wigle({"statistics": {"discoveredWiFi": 7, "first": stamp}})
        assert read["first"] == time.strftime("%Y-%m-%d", time.localtime(1700000000)), stamp


def test_the_tag_of_a_gang_stays_whole_behind_a_long_name():
    long = stats.read_wdgwars({"gang": {"name": "Thirty-five characters long gang nm", "tag": "OWL"}})["gang"]
    assert long == "Thirty-five characters long gang n [OWL]" and len(long) == 40
    assert stats.read_wdgwars({"gang": {"name": "N" * 39, "tag": "LONGTAG8"}})["gang"] == "N" * 29 + " [LONGTAG8]"
    assert stats.read_wdgwars({"gang": {"name": "Night Owls", "tag": "OWL"}})["gang"] == "Night Owls [OWL]"


@pytest.mark.parametrize("value", ["--5", "-", "²", "٣", "5-", "+5", "1" * 19, "1 2", "0x10", "1e3", "", " "])
def test_words_that_only_look_like_a_number_are_left_out_and_break_nothing(tmp_path, value):
    assert stats.tidy({"wifi": value, "rank": " -7 "}) == {"rank": -7}
    assert stats.read_wigle({"statistics": {"discoveredWiFiGPS": value, "discoveredWiFi": 7}}) == \
        {"wifi": 7, "wifi_all": 7}
    path, key = tmp_path / "stats.json", stats.mark("wigle", KEYS)
    path.write_text(json.dumps({"services": {"wigle": {"state": "ok", "key": key, "owner": key, "time": NOW,
                                                       "numbers": {"wifi": value, "rank": "1520"}}}}))
    assert stats.Stats(path, logos=NoLogos()).view("wigle", KEYS)["numbers"] == {"rank": 1520}


def test_a_day_this_system_cannot_tell_is_left_out_and_breaks_nothing(monkeypatch):
    def refuse(when=None):
        raise OverflowError("timestamp out of range for platform time_t")
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    with monkeypatch.context() as patch:
        patch.setattr(stats.time, "localtime", refuse)
        read = stats.read_wigle({"statistics": {"discoveredWiFi": 7, "first": 99999999999,
                                                "last": "2026-11-30 08:00:00"}})
        for value in (5, 9):
            kept = held.record("wigle", stats.Answer(stats.OK, "", {"wifi": value}), key=stats.mark("wigle", KEYS))
            clock.move(3600)
    assert read == {"wifi": 7, "wifi_all": 7, "last": "2026-11-30"} and kept is True
    assert held.view("wigle", KEYS)["numbers"] == {"wifi": 9}


def test_wigle_is_asked_with_the_upload_key_and_wdgwars_with_its_own(sites):
    sites.replies += [(200, WIGLE), (200, WDGWARS)]
    answer = stats.fetch_wigle(KEYS, sites.url)
    assert (answer.state, answer.data, answer.reached, answer.wait) == (stats.OK, NUMBERS["wigle"], True, 0)
    answer = stats.fetch_wdgwars(KEYS, sites.url)
    assert (answer.state, answer.data) == (stats.OK, NUMBERS["wdgwars"])
    wigle, wdgwars = sites.requests
    assert (wigle["method"], wigle["path"]) == ("GET", "/api/v2/stats/user")
    assert wigle["headers"]["authorization"] == "Basic " + accounts.wigle_basic(KEYS)
    assert (wdgwars["method"], wdgwars["path"]) == ("GET", "/api/me")
    assert wdgwars["headers"]["x-api-key"] == KEYS["wdgwars_key"] and "authorization" not in wdgwars["headers"]
    for asked in sites.requests:
        assert asked["headers"]["user-agent"] == uploads.USER_AGENT and asked["body"] == b""
        assert asked["headers"]["accept"] == "application/json"


def test_a_site_without_its_key_is_not_asked_at_all(sites):
    none = accounts.load("/nonexistent/accounts.json")
    assert stats.fetch_wigle(none, sites.url).state == stats.NO_KEY
    assert stats.fetch_wigle(dict(none, wigle_name="AIDonly"), sites.url).state == stats.NO_KEY
    assert stats.fetch_wdgwars(none, sites.url).state == stats.NO_KEY
    for session in (None, {}, {"username": "blackbeard"}, "tok"):
        assert stats.fetch_wardrift(KEYS, sites.url, session=session).state == stats.SIGN_IN
    assert sites.requests == []


@pytest.mark.parametrize("status, payload, state, words, wait", [
    (401, {"message": "no"}, stats.AUTH, "WiGLE did not accept the key", 0),
    (403, b"<html>no</html>", stats.AUTH, "WiGLE did not accept the key", 0),
    (200, {"success": False, "message": "bad"}, stats.AUTH, "WiGLE did not accept the name and token", 0),
    (429, {}, stats.BUSY, "WiGLE asks to wait a while", 900),
    (503, b"<html>down</html>", stats.BUSY, "WiGLE is busy (503)", 300),
    (408, {}, stats.BUSY, "WiGLE is busy (408)", 300),
    (404, {"message": " gone "}, stats.ERROR, "WiGLE answered 404: gone", 0),
    (418, b"teapot", stats.ERROR, "WiGLE answered 418", 0),
    (200, b"<html>hello</html>", stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, {"unknown": 1}, stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, [1, 2], stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, b"[" * 100000, stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
])
def test_an_answer_that_is_not_the_numbers_says_what_it_is(sites, status, payload, state, words, wait):
    sites.replies.append((status, payload))
    answer = stats.fetch_wigle(KEYS, sites.url)
    assert (answer.state, answer.detail, answer.wait, answer.data, answer.reached) == (state, words, wait, None, True)


def test_wdgwars_and_wardrift_name_themselves_when_they_refuse(sites):
    sites.replies += [(401, {}), (200, b"nothing"), (500, {}), (429, {})]
    assert stats.fetch_wdgwars(KEYS, sites.url).detail == "WDGWars did not accept the key"
    assert stats.fetch_wdgwars(KEYS, sites.url).detail == "WDGWars sent an answer this version cannot read"
    assert stats.fetch_wardrift(KEYS, sites.url, session=SESSION).detail == "Wardrift is busy (500)"
    assert stats.fetch_wardrift(KEYS, sites.url, session=SESSION).detail == "Wardrift asks to wait a while"


def test_wardrift_is_asked_with_the_session_and_once_more_as_a_browser_when_a_page_turns_it_away(sites):
    sites.replies += [(403, b"<html>Just a moment</html>"), (200, {"data": WARDRIFT})]
    answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
    assert (answer.state, answer.data) == (stats.OK, NUMBERS["wardrift"])
    first, second = sites.requests
    assert (first["method"], first["path"]) == (second["method"], second["path"]) == ("GET", "/v1/dashboard")
    assert first["headers"]["authorization"] == second["headers"]["authorization"] == "Bearer tok-1"
    assert first["headers"]["user-agent"] == uploads.USER_AGENT
    assert second["headers"]["user-agent"] == uploads.BROWSER_AGENT
    sites.replies += [(403, b"<html>Just a moment</html>"), (403, b"<html>Just a moment</html>")]
    answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
    assert (answer.state, answer.detail, answer.wait) == (stats.BUSY, "Wardrift turned the question away", 300)
    assert len(sites.requests) == 4


def test_wardrift_says_when_the_sign_in_has_ended(sites):
    sites.replies += [(401, {"error": "expired"}), (403, {"error": "forbidden"})]
    for _ in range(2):
        answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
        assert (answer.state, answer.detail) == (stats.SIGN_IN, stats.ENDED)
    assert len(sites.requests) == 2


def test_the_wardrift_sign_in_sends_the_password_once_and_gives_back_only_a_session(sites):
    sites.replies.append((200, {"session": {"token": " tok-1\n", "expires_at": "2027-01-01T00:00:00Z"},
                                "user": {"username": "blackbeard"}}))
    answer, session = stats.sign_in_wardrift("  blackbeard ", " pass word ", sites.url)
    assert (answer.state, answer.detail) == (stats.OK, "Signed in to Wardrift as blackbeard")
    assert session == SESSION and "pass" not in repr(answer) + repr(session)
    sent = sites.requests[0]
    assert (sent["method"], sent["path"]) == ("POST", "/v1/auth/sign-in/username")
    assert json.loads(sent["body"]) == {"username": "blackbeard", "password": " pass word ", "remember_me": True}
    assert sent["headers"]["content-type"] == "application/json" and "authorization" not in sent["headers"]
    assert len(sites.requests) == 1


@pytest.mark.parametrize("replies, state, words", [
    ([(401, {"error": "bad"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(422, {"error": "short"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(403, {"error": "locked"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(403, b"<html>"), (403, b"<html>")], stats.BUSY, "Wardrift turned the sign-in away. Try again later"),
    ([(200, {"session": {"token": ""}})], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(200, {"session": {"token": 5}})], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(200, [])], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(502, b"")], stats.BUSY, "Wardrift is busy (502)"),
])
def test_a_sign_in_that_did_not_work_keeps_nothing(sites, replies, state, words):
    sites.replies += replies
    answer, session = stats.sign_in_wardrift("blackbeard", "wrong", sites.url)
    assert (answer.state, answer.detail, session) == (state, words, None)
    assert len(sites.requests) == len(replies)


def test_a_sign_in_without_a_name_or_a_password_asks_no_one(sites):
    for name, word in (("", "word"), ("   ", "word"), ("blackbeard", ""), (None, None)):
        answer, session = stats.sign_in_wardrift(name, word, sites.url)
        assert (answer.state, session) == (stats.SIGN_IN, None)
    assert sites.requests == []


def test_no_internet_is_told_apart_from_a_site_that_gives_no_answer(monkeypatch):
    answer = stats.fetch_wdgwars(KEYS, "http://127.0.0.1:9")
    assert answer.state == stats.BUSY and not answer.reached and answer.detail.startswith("Connection problem")
    assert "Will try again" not in answer.detail

    def fail(error):
        def request(*args, **kwargs):
            raise error
        monkeypatch.setattr(stats, "_request", request)
    fail(socket.gaierror(-3, "Temporary failure in name resolution"))
    answer = stats.fetch_wigle(KEYS, "https://api.wigle.net")
    assert (answer.state, answer.detail, answer.reached) == (stats.OFFLINE, "No internet connection", False)
    fail(socket.timeout())
    answer, session = stats.sign_in_wardrift("blackbeard", "word", "https://api.wardrift.net")
    assert (answer.state, answer.detail, answer.reached, session) == (stats.BUSY, "No answer in time", False, None)
    fail(ConnectionResetError(104, "Connection reset by peer"))
    answer = stats.fetch_wardrift({}, "https://api.wardrift.net", session=SESSION)
    assert (answer.state, answer.detail) == (stats.BUSY, "Connection problem: Connection reset by peer")


@pytest.mark.parametrize("error, words", [
    (ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1035)"), "Secure connection failed"),
    (ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol (_ssl.c:1035)"),
     "Secure connection failed"),
    (http.client.RemoteDisconnected("Remote end closed connection without response"),
     "Connection problem: the site closed the connection"),
    (http.client.IncompleteRead(b"half"), "Connection problem: the answer could not be read"),
    (http.client.BadStatusLine("HTTP/9"), "Connection problem: the answer could not be read"),
    (http.client.LineTooLong("header line"), "Connection problem: the answer could not be read"),
    (OSError(101, "Network is unreachable"), "Connection problem: Network is unreachable")])
def test_what_went_wrong_on_the_way_is_said_in_plain_words(monkeypatch, error, words):
    def request(*args, **kwargs):
        raise error
    monkeypatch.setattr(stats, "_request", request)
    answer = stats.fetch_wigle(KEYS, "https://api.wigle.net")
    assert (answer.state, answer.detail, answer.reached) == (stats.BUSY, words, False)
    assert "_ssl" not in answer.detail and "[" not in answer.detail and "Error" not in answer.detail


def test_a_long_answer_is_read_whole_and_one_far_too_long_is_not_read_at_all(sites, monkeypatch):
    padded = dict(WDGWARS, padding="x" * 100000)
    sites.replies = [(200, padded)]
    answer = stats.fetch_wdgwars(KEYS, sites.url)
    assert answer.state == stats.OK and answer.data == NUMBERS["wdgwars"], "a dashboard runs far past 64 KiB"
    assert stats.MAX_REPLY == 2 * 1024 * 1024
    monkeypatch.setattr(stats, "MAX_REPLY", 50000)
    parsed = []
    monkeypatch.setattr(stats.json, "loads", lambda text: parsed.append(len(text)) or {})
    sites.replies = [(200, padded)]
    answer = stats.fetch_wdgwars(KEYS, sites.url)
    assert (answer.state, answer.detail) == (stats.ERROR, "WDGWars sent an answer this version cannot read")
    assert parsed == [], "an answer that fills the limit was cut, and what is cut is not worth reading"


def test_the_mark_of_a_key_says_whose_numbers_they_are_without_the_key():
    assert stats.mark("wigle", KEYS) == stats.mark("wigle", dict(KEYS, wdgwars_key="x"))
    assert stats.mark("wigle", KEYS) != stats.mark("wigle", OTHER) and len(stats.mark("wigle", KEYS)) == 16
    assert KEYS["wigle_token"] not in stats.mark("wigle", KEYS)
    assert stats.mark("wigle", dict(KEYS, wigle_token="")) == "" == stats.mark("wdgwars", dict(KEYS, wdgwars_key=""))
    assert stats.mark("wardrift", KEYS, {"token": "t", "username": "BlackBeard"}) == "blackbeard"
    assert stats.mark("wardrift", KEYS, {"username": "blackbeard"}) == "" == stats.mark("wardrift", KEYS, None)


def test_the_first_look_asks_each_linked_site_once_and_then_only_as_often_as_the_site_allows():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    assert held.refresh(KEYS) == list(stats.SERVICES) and held.refresh(KEYS) == []
    assert all(held.busy(service) and held.view(service, KEYS)["busy"] for service in stats.SERVICES)
    sites.open.set()
    settle(held)
    assert sites.names() == list(stats.SERVICES) and not held.busy("wigle")
    for service in stats.SERVICES:
        view = held.view(service, KEYS)
        assert (view["state"], view["numbers"], view["time"], view["busy"]) == (stats.OK, NUMBERS[service], NOW, False)
        assert view["ready"] and view["detail"] == "" and view["growth"] is None and view["last_find"] == 0
    clock.move(29 * 60)
    assert look(held) == []
    clock.move(61)
    assert look(held) == ["wdgwars", "wardrift"]
    clock.move(2 * 3600 + 29 * 60)
    assert look(held) == ["wdgwars", "wardrift"]
    clock.move(60)
    assert look(held) == ["wigle"]
    assert sites.names() == ["wigle", "wdgwars", "wdgwars", "wardrift", "wardrift"]


def test_the_questions_carry_the_keys_and_the_session_of_the_moment():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    asked = {service: (saved, session) for service, saved, session in sites.asked}
    assert asked["wigle"][0] == KEYS and asked["wardrift"][1] == SESSION
    assert held.endpoints == stats.ENDPOINTS and held.endpoints is not stats.ENDPOINTS


def test_only_linked_sites_are_asked():
    clock, sites = Clock(), Answers()
    none = accounts.load("/nonexistent/accounts.json")
    held = make(clock, sites, signed_in=False)
    assert held.linked(none) == [] and look(held, none) == [] and look(held, none, manual=True) == []
    assert held.linked(KEYS) == ["wigle", "wdgwars"] and not held.ready("wardrift", KEYS)
    assert look(held, dict(none, wdgwars_key="f" * 64)) == ["wdgwars"]
    assert [held.view(service, none)["state"] for service in stats.SERVICES] == \
        [stats.NO_KEY, stats.NO_KEY, stats.SIGN_IN]
    assert held.view("wdgwars", none)["numbers"] == {} and not held.view("wdgwars", none)["ready"]


def test_refresh_by_hand_asks_again_but_not_within_a_minute():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    assert look(held) == list(stats.SERVICES)
    assert look(held, manual=True) == [] and held.wait("wigle") == 60
    clock.move(59)
    assert look(held, manual=True) == [] and held.wait("wigle") == 1
    clock.move(1)
    assert held.wait("wigle") == 0 and held.refresh(KEYS, manual=True, services=("wigle",)) == ["wigle"]
    settle(held)
    assert look(held, manual=True) == ["wdgwars", "wardrift"]


def test_a_site_that_asks_to_wait_is_left_alone_for_that_long_whatever_is_pressed():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=900)
    assert "wigle" in look(held)
    view = held.view("wigle", KEYS)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.BUSY, "WiGLE asks to wait a while",
                                                               NUMBERS["wigle"])
    assert view["time"] == NOW
    clock.move(600)
    assert "wigle" not in look(held, manual=True) and held.wait("wigle") == 300
    clock.move(301)
    assert held.wait("wigle") == 0 and "wigle" in look(held, manual=True)


@pytest.mark.parametrize("wait", [5 * 60, 15 * 60])
def test_a_site_that_asks_to_wait_is_asked_again_by_itself_when_the_wait_is_over_and_not_before(wait):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars is busy (503)", wait=wait)
    assert "wdgwars" in look(held)
    sites.reply["wdgwars"] = stats.Answer(stats.OK, "", dict(NUMBERS["wdgwars"]))
    clock.move(wait - 1)
    assert "wdgwars" not in look(held)
    clock.move(1)
    assert "wdgwars" in look(held), "not half an hour later, as after an answer with numbers"


@pytest.mark.parametrize("jump", [3600, -3600, 30 * 86400])
def test_a_wait_holds_for_refresh_when_the_clock_is_set_meanwhile(jump):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=900)
    assert "wigle" in look(held)
    clock.move(61)
    clock.now += jump
    assert held.wait("wigle") == 839 and "wigle" not in look(held, manual=True)
    clock.move(839)
    assert held.wait("wigle") == 0 and "wigle" in look(held, manual=True)


def test_a_wait_far_longer_than_any_site_asks_for_is_a_wrong_clock_and_is_not_kept(tmp_path):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, tmp_path / "stats.json")
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=900)
    look(held)
    clock.now -= 86400 * 300
    again = make(clock, sites, tmp_path / "stats.json")
    assert again.wait("wigle") == 0 and "wigle" in look(again)


def test_with_no_internet_a_site_is_asked_again_after_a_minute_and_the_saved_numbers_stay():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    for service in stats.SERVICES:
        sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert look(held) == list(stats.SERVICES)
    view = held.view("wdgwars", KEYS)
    assert (view["state"], view["detail"], view["numbers"], view["time"]) == \
        (stats.OFFLINE, "No internet connection", NUMBERS["wdgwars"], NOW)
    clock.move(59)
    assert look(held) == []
    clock.move(1)
    assert look(held) == list(stats.SERVICES)
    assert held.logos.wanted == 3, "a logo is looked for only after a site has answered"


def test_a_site_whose_key_is_removed_while_it_is_asked_says_no_key_and_not_that_it_is_busy():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    assert held.refresh(KEYS) == list(stats.SERVICES)
    assert held.view("wigle", KEYS)["busy"]
    without = {name: value for name, value in KEYS.items() if name not in accounts.SERVICES["wigle"]}
    view = held.view("wigle", without)
    assert (view["ready"], view["state"], view["busy"]) == (False, stats.NO_KEY, False)
    assert held.view("wdgwars", without)["busy"] and held.view("wardrift", without)["busy"]
    sites.open.set()
    settle(held)
    assert held.view("wigle", without)["state"] == stats.NO_KEY and not held.view("wigle", without)["numbers"]


def test_refresh_by_hand_asks_again_a_moment_after_a_try_that_never_left_the_device():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert "wigle" in look(held)
    assert held.wait("wigle") == stats.OFFLINE_GAP == 5 and held.wait("wdgwars") == 60
    clock.move(4)
    assert held.refresh(KEYS, manual=True, services=("wigle",)) == [] and held.wait("wigle") == 1
    assert held.refresh(KEYS, services=("wigle",)) == [], "by itself it waits its minute"
    clock.move(1)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    assert held.refresh(KEYS, manual=True, services=("wigle",)) == ["wigle"]
    settle(held)
    assert held.view("wigle", KEYS)["state"] == stats.OK and held.wait("wigle") == 60, "it was asked: a minute again"
    clock.move(5)
    assert held.refresh(KEYS, manual=True, services=("wigle",)) == []


def test_a_new_key_waits_only_for_the_rest_between_two_questions_and_not_for_what_the_old_key_was_told():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars is busy (429)", wait=15 * 60)
    assert look(held) == list(stats.SERVICES)
    assert (held.wait("wigle", OTHER), held.wait("wdgwars", OTHER)) == (5, 60)
    assert held.wait("wdgwars", KEYS) == held.wait("wdgwars") == 15 * 60
    clock.move(4)
    assert look(held, OTHER) == [] and held.wait("wigle", OTHER) == 1
    clock.move(1)
    assert look(held, OTHER) == ["wigle"], "the last try never left the device: the new key is asked after a moment"
    clock.move(54)
    assert look(held, OTHER) == [] and held.wait("wdgwars", OTHER) == 1
    clock.move(1)
    assert look(held, OTHER) == ["wdgwars"], "a site that was asked is asked with the new key a minute later"
    assert held.wait("wdgwars", OTHER) == 15 * 60, "and what it tells the new key holds for the new key"


def test_a_new_start_asks_at_once_when_the_numbers_are_old_however_lately_a_site_was_tried(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    clock.move(3 * 3600)
    for service in stats.SERVICES:
        sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert look(held) == list(stats.SERVICES)
    clock.move(120)
    again = make(clock, sites, path, signed_in=False)
    assert look(again) == list(stats.SERVICES), "the numbers are hours old: two minutes since the try do not count"


def test_two_looks_at_the_same_moment_ask_a_site_once(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    monkeypatch.setattr(held, "due", lambda service, saved, manual=False: service == "wigle")
    assert held.refresh(KEYS) == ["wigle"] and held.refresh(KEYS) == []
    sites.open.set()
    settle(held)
    assert sites.names() == ["wigle"]


def test_a_new_start_asks_at_once_unless_the_saved_answer_is_a_few_minutes_old(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "config" / "stats.json"
    look(make(clock, sites, path))
    sites.names()
    clock.move(9 * 60)
    again = make(clock, sites, path, signed_in=False)
    assert again.signed_in() == "blackbeard" and look(again) == []
    assert again.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]
    assert again.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]
    clock.move(61)
    later = make(clock, sites, path, signed_in=False)
    assert look(later) == list(stats.SERVICES)
    clock.now -= 3600
    early = make(clock, sites, path, signed_in=False)
    assert look(early) == list(stats.SERVICES), "an answer from the future is a clock that moved"


def test_a_new_key_hides_the_old_numbers_and_is_asked_once_even_when_the_site_refuses_it():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    sites.names()
    view = held.view("wigle", OTHER)
    assert (view["state"], view["numbers"], view["time"], view["detail"]) == ("", {}, 0, "")
    assert held.view("wardrift", OTHER)["numbers"] == NUMBERS["wardrift"]
    assert look(held, OTHER) == [], "the same site is not asked twice within a minute"
    clock.move(60)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the name and token")
    sites.reply["wdgwars"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert look(held, OTHER) == ["wigle", "wdgwars"]
    view = held.view("wigle", OTHER)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.AUTH, "WiGLE did not accept the name and token",
                                                               {})
    assert held.view("wdgwars", OTHER)["state"] == stats.OFFLINE and held.view("wdgwars", OTHER)["numbers"] == {}
    for _ in range(5):
        assert look(held, OTHER) == []
    clock.move(60)
    assert look(held, OTHER) == ["wdgwars"]
    clock.move(3600)
    assert "wigle" not in look(held, OTHER)
    view = held.view("wigle", KEYS)
    assert (view["state"], view["numbers"], view["detail"]) == ("", {}, ""), "what another key was told stays with it"


def test_the_old_key_brings_its_numbers_and_growth_back_and_another_account_starts_afresh():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=48300))
    look(held, manual=True)
    assert held.view("wigle", KEYS)["growth"] == (89, 86400)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the key")
    look(held, OTHER)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=48300))
    assert "wigle" in look(held)
    assert held.view("wigle", KEYS)["growth"] == (89, 86400 + 240)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", {"user": "anne", "wifi": 12})
    look(held, OTHER)
    view = held.view("wigle", OTHER)
    assert (view["numbers"], view["growth"], view["last_find"]) == ({"user": "anne", "wifi": 12}, None, 0)
    assert held.view("wigle", KEYS)["numbers"] == {}


def test_a_key_the_site_refuses_shows_no_numbers_until_it_is_accepted_again():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the key")
    look(held)
    view = held.view("wigle", KEYS)
    assert (view["state"], view["numbers"], view["time"], view["growth"]) == (stats.AUTH, {}, 0, None)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    look(held)
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_a_question_with_no_answer_is_given_up_and_its_late_answer_is_dropped():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    clock.move(stats.LOST_AFTER - 1)
    assert held.refresh(KEYS, services=("wigle",)) == [] and held.busy("wigle")
    clock.move(1)
    assert not held.busy("wigle")
    assert held.refresh(KEYS, services=("wigle",)) == []
    view = held.view("wigle", KEYS)
    assert (view["state"], view["detail"], view["busy"], view["numbers"]) == (stats.BUSY, "No answer in time", False,
                                                                             {})
    sites.open.set()
    finish()
    assert held.view("wigle", KEYS)["numbers"] == {}, "the late answer belongs to a question that was given up"
    clock.move(60)
    assert look(held) == list(stats.SERVICES) and held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_an_answer_for_a_question_nobody_holds_is_not_kept():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    assert held.record("wigle", stats.Answer(stats.OK, "", {"wifi": 1}), token=object()) is False
    assert held.view("wigle", KEYS)["numbers"] == {}
    assert held.record("wigle", stats.Answer(stats.OK, "", {"wifi": 1}), key=stats.mark("wigle", KEYS)) is True
    assert held.view("wigle", KEYS)["numbers"] == {"wifi": 1}


def test_a_reader_that_fails_is_noted_and_shown_as_an_answer_that_cannot_be_read(noted):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.reply["wdgwars"] = KeyError("total")
    look(held)
    view = held.view("wdgwars", KEYS)
    assert (view["state"], view["detail"]) == (stats.ERROR, "WDGWars sent an answer this version cannot read")
    assert "Stats from WDGWars" in noted.read_text() and "KeyError" in noted.read_text()
    assert held.view("wigle", KEYS)["state"] == stats.OK


def test_an_answer_that_cannot_be_kept_is_noted_and_the_site_is_not_asked_over_and_over(noted, monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)

    def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(held, "_grow", broken)
    assert look(held) == ["wigle", "wdgwars", "wardrift"]
    assert "Keeping the stats from WiGLE" in noted.read_text() and "RuntimeError" in noted.read_text()
    assert not any(held.busy(service) for service in stats.SERVICES)
    clock.move(120)
    assert look(held) == [] and sites.names() == ["wigle", "wdgwars", "wardrift"]


def test_one_point_a_day_is_kept_and_says_how_the_main_number_grew():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    for day, wifi in enumerate((100, 100, 130, 130, 130, 130, 130, 130, 130, 171)):
        sites.reply["wigle"] = stats.Answer(stats.OK, "", {"wifi": wifi})
        look(held, manual=True)
        clock.move(3600)
        sites.reply["wigle"] = stats.Answer(stats.OK, "", {"wifi": wifi})
        look(held, manual=True)
        clock.move(86400 - 3600)
    points = held.data["history"]["wigle"]
    assert len(points) == 10 and [value for _, value in points] == [100, 100, 130, 130, 130, 130, 130, 130, 130, 171]
    assert points[0][0] == NOW + 3600, "the newest answer of a day replaces the older one"
    view = held.view("wigle", KEYS)
    assert view["growth"] == (41, 6 * 86400) and view["last_find"] == points[-1][0]
    assert stats.growth(points[:1], clock.now) is None and stats.growth([], clock.now) is None
    assert stats.growth([[NOW, 5], [NOW + 600, 9]], NOW + 600) is None, "under an hour says nothing yet"
    assert stats.growth([[NOW - 30 * 86400, 5], [NOW, 9]], NOW) == (4, 30 * 86400)
    assert stats.last_find([[1, 5], [2, 5], [3, 4]]) == 0 and stats.last_find([[1, 5], [2, 6], [3, 6]]) == 2


def test_growth_is_never_told_for_numbers_older_than_a_week():
    days = 86400
    old = [[NOW - 400 * days, 100], [NOW - 30 * days, 4000], [NOW - 10 * days, 4100]]
    assert stats.growth(old, NOW) is None, "the growth of a year is not the growth of now"
    assert stats.growth(old, NOW - 3 * days) == (100, 20 * days), "a week from its newest point it still was"
    assert stats.growth(old + [[NOW, 4150]], NOW) == (50, 10 * days), "the time it took is given with it"
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(days)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=48300))
    look(held, manual=True)
    clock.move(8 * days)
    sites.reply["wigle"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    look(held)
    view = held.view("wigle", KEYS)
    assert view["numbers"]["wifi"] == 48300 and view["growth"] is None and view["last_find"] == NOW + days


def test_points_older_than_the_history_and_points_from_the_future_are_dropped():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    held.data["history"]["wigle"] = [[NOW - 401 * 86400, 1], [NOW - 399 * 86400, 2], [NOW + 86400, 99]]
    held.data["services"]["wigle"] = {"owner": stats.mark("wigle", KEYS), "key": stats.mark("wigle", KEYS)}
    look(held)
    assert [value for _, value in held.data["history"]["wigle"]] == [2, 48211]


def test_signing_in_keeps_the_session_reads_the_stats_and_never_keeps_the_password(tmp_path, monkeypatch):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path, signed_in=False)
    seen, said, changes = [], [], []
    held.on_change = lambda: changes.append(held.signing())

    def site(username, password, base):
        seen.append((username, password, base, held.signing(), held.view("wardrift", KEYS)["busy"]))
        return stats.Answer(stats.OK, "Signed in to Wardrift as blackbeard"), dict(SESSION)
    monkeypatch.setattr(stats, "sign_in_wardrift", site)
    held.sign_in("blackbeard", "s3cret pass", said.append)
    settle(held)
    assert seen == [("blackbeard", "s3cret pass", stats.ENDPOINTS["wardrift"], True, True)]
    assert [answer.detail for answer in said] == ["Signed in to Wardrift as blackbeard"]
    assert changes[0] is True and changes[-1] is False
    assert held.signed_in() == held.last_user() == "blackbeard" and held.ready("wardrift", KEYS)
    assert sites.names() == ["wardrift"] and held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]
    saved = path.read_text()
    assert "s3cret" not in saved and json.loads(saved)["wardrift_session"] == SESSION
    assert stats.Stats(path, logos=NoLogos()).signed_in() == "blackbeard"


def test_the_session_is_on_the_storage_as_soon_as_wardrift_gives_it(tmp_path, monkeypatch):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path, signed_in=False)
    sites.open.clear()
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(SESSION)))
    held.sign_in("blackbeard", "word")
    deadline = time.monotonic() + 5
    while not sites.asked and time.monotonic() < deadline:
        time.sleep(0.002)
    assert json.loads(path.read_text())["wardrift_session"] == SESSION, "before the first numbers are in"
    sites.open.set()
    settle(held)


def test_a_sign_in_that_comes_back_after_the_screens_were_closed_asks_nothing_until_the_next_look(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    sites.names()
    clock.move(120)
    wanted = held.logos.wanted
    held.close()
    again = dict(SESSION, token="tok-9")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(again)))
    said = []
    held.sign_in("blackbeard", "word", said.append)
    settle(held)
    assert [answer.state for answer in said] == [stats.OK] and held.signed_in() == "blackbeard"
    assert sites.names() == [] and held.logos.wanted == wanted, "nothing is read with the menu on the screen"
    held.opened()
    assert look(held) == ["wardrift"], "the next look asks with the new sign-in, however new the numbers are"
    assert sites.asked[-1][2]["token"] == "tok-9"
    clock.move(120)
    assert look(held) == []


def test_logos_are_looked_for_only_while_the_screens_are_open():
    clock, sites = Clock(), Answers()
    held = make(clock, sites, showing=False)
    assert held.logos.go() is False
    assert look(held) == list(stats.SERVICES) and held.logos.wanted == 0, "the answers came with the screens closed"
    held.opened()
    assert held.logos.wanted == 1 and held.logos.go() is True, "a site was reached, so the next look reads them"
    held.opened()
    assert held.logos.wanted == 1
    clock.move(3 * 3600)
    look(held)
    assert held.logos.wanted == 4
    held.close()
    assert held.logos.go() is False
    fresh = make(Clock(), Answers(), showing=False)
    fresh.opened()
    assert fresh.logos.wanted == 0, "no site was reached in this run yet"


def test_the_logo_of_a_site_is_looked_for_only_once_that_site_has_sent_stats():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.reply["wdgwars"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert held.refresh(KEYS, services=("wdgwars",)) == ["wdgwars"]
    settle(held)
    assert held.logos.wanted == 0, "a site that did not answer"
    assert held.refresh(KEYS, services=("wardrift",)) == ["wardrift"]
    settle(held)
    assert (held.logos.wanted, held.logos.sites) == (1, ["wardrift"])
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the key")
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    settle(held)
    clock.move(61)
    sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars asks to wait a while", wait=900)
    assert held.refresh(KEYS, services=("wdgwars",)) == ["wdgwars"]
    settle(held)
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE is busy (503)", wait=300)
    clock.move(61)
    assert held.refresh(KEYS, manual=True, services=("wigle",)) == ["wigle"]
    settle(held)
    assert (held.logos.wanted, held.logos.sites) == (1, ["wardrift"]), \
        "a site that refused the key or asked to be left alone is not asked for its logo"
    held.close()
    held.opened()
    assert (held.logos.wanted, held.logos.sites) == (2, ["wardrift"])
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    clock.move(301)
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    settle(held)
    assert (held.logos.wanted, held.logos.sites) == (3, ["wigle", "wardrift"])


def test_a_site_that_is_busy_now_is_not_asked_for_its_logo_though_it_sent_stats_before(tmp_path):
    asked = []

    def get(url):
        asked.append(url)
        raise OSError("the site did not answer")
    clock, sites = Clock(), Answers()
    homes = {service: "https://%s.example/" % service for service in stats.SERVICES}
    held = stats.Stats(None, clock=clock.time, mono=clock.mono, fetch=sites.fetch(),
                       logos=sitelogos.Logos(tmp_path / "logos", homes=homes, get=get, clock=clock.time,
                                             mono=clock.mono))
    held.data["wardrift_session"] = dict(SESSION)
    held.opened()
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    settle(held)
    logos()
    assert asked, "WiGLE sent stats, so its logo was looked for, and that read did not work"
    del asked[:]
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=15 * 60)
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    settle(held)
    held.close()
    held.opened()
    logos()
    assert asked == [], "WiGLE asked to be left alone"
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    clock.move(15 * 60)
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    settle(held)
    logos()
    assert asked, "it sent stats again, so its logo is looked for again"


def test_a_site_that_is_not_set_up_is_never_asked_for_its_logo(tmp_path):
    asked = []

    def get(url):
        asked.append(url)
        raise OSError("nothing is read in a test")
    clock, sites = Clock(), Answers()
    homes = {service: "https://%s.example/" % service for service in stats.SERVICES}
    held = stats.Stats(tmp_path / "stats.json", clock=clock.time, mono=clock.mono, fetch=sites.fetch(),
                       logos=sitelogos.Logos(tmp_path / "logos", homes, get, clock.time, clock.mono))
    held.data["wardrift_session"] = dict(SESSION)
    held.opened()
    assert look(held, {}) == ["wardrift"]
    logos()
    assert asked == [], "Wardrift's logo comes with the app, and the other two sites are not set up"
    assert look(held, {name: KEYS[name] for name in accounts.SERVICES["wigle"]}) == ["wigle"]
    logos()
    assert asked == ["https://wigle.example/", "https://wigle.example/favicon.ico"]
    del asked[:]
    assert look(held, KEYS) == ["wdgwars"]
    logos()
    assert asked == ["https://wdgwars.example/", "https://wdgwars.example/favicon.ico"], "WiGLE waits an hour"


def test_a_sign_in_that_fails_changes_nothing_and_one_that_breaks_is_noted(tmp_path, monkeypatch, noted):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, tmp_path / "stats.json")
    look(held)
    said = []
    refused = stats.Answer(stats.SIGN_IN, "Wardrift did not accept that username and password")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refused, None))
    held.sign_in("blackbeard", "wrong", said.append)
    settle(held)
    assert said == [refused] and held.signed_in() == "blackbeard"
    assert held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]

    def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(stats, "sign_in_wardrift", broken)
    held.sign_in("blackbeard", "word", said.append)
    settle(held)
    assert (said[-1].state, said[-1].detail) == (stats.ERROR, "The sign-in could not be finished")
    assert "Wardrift sign-in" in noted.read_text() and held.signed_in() == "blackbeard" and not held.signing()

    def deaf(answer):
        raise RuntimeError("nobody listens")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refused, None))
    held.sign_in("blackbeard", "word", deaf)
    settle(held)
    assert "nobody listens" in noted.read_text() and not held.signing()


def test_signing_in_as_someone_else_drops_the_numbers_of_the_first_account(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    look(held, manual=True)
    assert len(held.data["history"]["wardrift"]) == 2
    other = {"token": "tok-2", "expires": "", "username": "Anne"}
    sites.open.clear()
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(other)))
    held.sign_in("Anne", "word")
    deadline = time.monotonic() + 5
    while not sites.asked and time.monotonic() < deadline:
        time.sleep(0.002)
    view = held.view("wardrift", KEYS)
    assert (view["numbers"], view["busy"], held.signed_in()) == ({}, True, "Anne")
    assert "wardrift" not in held.data["history"]
    sites.open.set()
    settle(held)
    assert held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"] and sites.asked[-1][2] == other
    assert len(held.data["history"]["wardrift"]) == 1


def test_signing_in_again_as_the_same_user_keeps_the_numbers_and_ends_a_wait(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    sites.reply["wardrift"] = stats.Answer(stats.BUSY, "Wardrift turned the question away", wait=300)
    look(held)
    assert held.wait("wardrift") == 300
    sites.reply["wardrift"] = stats.Answer(stats.OK, "", dict(NUMBERS["wardrift"], networks=41100))
    again = dict(SESSION, token="tok-9", username="BLACKBEARD")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(again)))
    held.sign_in("BLACKBEARD", "word")
    settle(held)
    view = held.view("wardrift", KEYS)
    assert view["numbers"]["networks"] == 41100 and view["growth"] == (23, 86400)
    assert sites.asked[-1][2]["token"] == "tok-9"


def test_when_wardrift_ends_the_session_only_the_user_name_is_kept(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    clock.move(3600)
    sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    look(held)
    assert held.signed_in() == "" and held.last_user() == "blackbeard" and not held.ready("wardrift", KEYS)
    view = held.view("wardrift", KEYS)
    assert (view["state"], view["detail"], view["numbers"], view["ready"]) == (stats.SIGN_IN, stats.ENDED, {}, False)
    assert json.loads(path.read_text())["wardrift_session"] == {"username": "blackbeard"}
    assert "tok-1" not in path.read_text()
    clock.move(86400)
    assert look(held) == ["wigle", "wdgwars"]
    again = stats.Stats(path, logos=NoLogos())
    assert again.signed_in() == "" and again.last_user() == "blackbeard"
    assert again.view("wardrift", KEYS)["detail"] == stats.ENDED


def test_signing_out_erases_the_session_and_the_wardrift_numbers(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    changes = []
    held.on_change = lambda: changes.append(1)
    held.sign_out()
    assert changes == [1] and held.signed_in() == held.last_user() == ""
    view = held.view("wardrift", KEYS)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.SIGN_IN, "", {})
    saved = json.loads(path.read_text())
    assert saved["wardrift_session"] == {} and "wardrift" not in saved["services"]
    assert "wardrift" not in saved["history"] and "tok-1" not in path.read_text()
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_signing_out_on_storage_that_takes_no_new_file_still_takes_the_sign_in_off_it(tmp_path, monkeypatch, noted):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    assert "tok-1" in path.read_text()
    real = os.open

    def full(name, *args, **kwargs):
        if str(name).endswith(".stats.json"):
            raise OSError(28, "No space left on device")
        return real(name, *args, **kwargs)
    monkeypatch.setattr(os, "open", full)
    assert held.sign_out() is True and not path.exists(), "a file that cannot be written again is removed"
    assert held.signed_in() == "" and held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]
    assert "Saving the stats" in noted.read_text()
    monkeypatch.setattr(os, "open", real)
    clock.move(3 * 3600)
    look(held)
    saved = json.loads(path.read_text())
    assert saved["wardrift_session"] == {} and saved["services"]["wigle"]["numbers"] == NUMBERS["wigle"]


def test_a_sign_out_that_cannot_reach_the_storage_at_all_says_so(tmp_path, monkeypatch, noted):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)

    def read_only(*args, **kwargs):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(os, "open", read_only)
    monkeypatch.setattr(type(path), "unlink", read_only)
    assert held.sign_out() is False and held.signed_in() == "", "gone from this run, but not from the storage"
    assert "Erasing the stats" in noted.read_text() or "Saving the stats" in noted.read_text()
    monkeypatch.undo()
    assert "tok-1" in path.read_text()
    assert make(clock, sites, path, signed_in=False).sign_out() is True and "tok-1" not in path.read_text()


def test_a_save_that_fails_half_way_leaves_the_file_as_it_was(tmp_path, monkeypatch, noted):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    before = path.read_text()
    real = json.dump

    def half(data, out, **kwargs):
        out.write('{"services": {"wigle": {"numb')
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(stats.json, "dump", half)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=50000))
    look(held)
    assert path.read_text() == before and sorted(item.name for item in tmp_path.iterdir() if item != noted) == \
        ["stats.json"], "the old file is whole and no half file lies beside it"
    assert held.view("wigle", KEYS)["numbers"]["wifi"] == 50000
    monkeypatch.setattr(stats.json, "dump", real)
    assert stats.Stats(path, logos=NoLogos()).view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_a_sign_in_that_never_comes_back_stops_counting_as_one(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, signed_in=False)
    stuck = threading.Event()

    def site(username, password, base):
        stuck.wait(5)
        return stats.Answer(stats.BUSY, "No answer in time", reached=False), None
    monkeypatch.setattr(stats, "sign_in_wardrift", site)
    held.sign_in("blackbeard", "word")
    assert held.signing() and held.view("wardrift", KEYS)["busy"]
    clock.move(stats.LOST_AFTER - 1)
    assert held.signing()
    clock.move(1)
    assert not held.signing() and not held.view("wardrift", KEYS)["busy"]
    stuck.set()
    settle(held)


def test_wardrift_is_kept_until_nothing_of_the_account_is_left(tmp_path):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, tmp_path / "stats.json", signed_in=False)
    assert held.kept() is False
    held.data["wardrift_session"] = dict(SESSION)
    look(held)
    assert held.kept() is True
    clock.move(3600)
    sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    look(held)
    assert held.signed_in() == "" and held.kept() is True, "the name and the numbers are still on the device"
    assert held.sign_out() is True and held.kept() is False and held.last_user() == ""
    saved = json.loads((tmp_path / "stats.json").read_text())
    assert saved["wardrift_session"] == {} and "wardrift" not in saved["services"] and \
        "wardrift" not in saved["history"]


def test_signing_out_while_wardrift_is_being_asked_drops_that_answer():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    held.refresh(KEYS, services=("wardrift",))
    held.sign_out()
    sites.open.set()
    finish()
    assert "wardrift" not in held.data["services"] and held.view("wardrift", KEYS)["numbers"] == {}


def test_the_file_is_private_and_sits_beside_the_keys(tmp_path):
    clock, sites = Clock(), Answers()
    assert stats.path_for(tmp_path / "deep" / "accounts.json") == tmp_path / "deep" / "stats.json"
    assert stats.path_for().name == "stats.json" and stats.path_for().parent == accounts.PATH.parent
    path = stats.path_for(tmp_path / "deep" / "accounts.json")
    held = make(clock, sites, path)
    look(held)
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(item.name for item in path.parent.iterdir()) == ["stats.json"]
    saved = json.loads(path.read_text())
    assert sorted(saved) == ["history", "services", "wardrift_session"]
    entry = saved["services"]["wigle"]
    assert entry["numbers"] == NUMBERS["wigle"] and entry["key"] == entry["owner"] == stats.mark("wigle", KEYS)
    for secret in (KEYS["wigle_token"], KEYS["wdgwars_key"], KEYS["wardrift_key"], KEYS["wigle_name"]):
        assert secret not in path.read_text()


def test_a_file_that_cannot_be_written_is_noted_and_the_numbers_are_still_shown(tmp_path, noted):
    clock, sites = Clock(), Answers()
    (tmp_path / "file").write_text("in the way")
    held = make(clock, sites, tmp_path / "file" / "stats.json")
    look(held)
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"] and "Saving the stats" in noted.read_text()


@pytest.mark.parametrize("text", ["", "not json", "[1, 2]", "null", "7", '"words"', "[" * 100000,
                                  '{"services": 5, "history": "x", "wardrift_session": [1]}',
                                  '{"services": {"wigle": 5, "wdgwars": []}, "history": {"wigle": {"a": 1}}}'])
def test_a_damaged_file_starts_empty(tmp_path, text):
    path = tmp_path / "stats.json"
    path.write_text(text)
    held = stats.Stats(path, logos=NoLogos())
    assert held.data == {"services": {}, "history": {}, "wardrift_session": {}}
    assert held.view("wigle", KEYS)["numbers"] == {} and held.signed_in() == ""


def test_every_value_of_the_file_is_checked_before_a_screen_sees_it(tmp_path):
    path = tmp_path / "stats.json"
    key = stats.mark("wigle", KEYS)
    path.write_text(json.dumps({
        "services": {"wigle": {"state": "ok", "detail": ["x"], "key": key, "owner": key, "time": "soon",
                               "checked": True, "wait_until": 10 ** 400,
                               "numbers": {"wifi": "48211", "user": {"a": 1}, "rank": 1e400, "month": [3],
                                           "gang": "Owls\x1b[31m", "bluetooth": -5.5, "cell": 10 ** 20}},
                     "wdgwars": {"state": "dancing", "numbers": "many"}, "other": {"state": "ok"}},
        "history": {"wigle": [[NOW, 5], "x", [NOW + 5, "9"], [None, 3], [NOW + 9, 7.5], [NOW - 9, 4, 4],
                              [NOW + 3, True], [1e300, 8], [10 ** 400, 8], [NOW + 4, 10 ** 400],
                              [NOW - 86400, 2]], "wdgwars": 5},
        "wardrift_session": {"token": ["x"], "username": " black\nbeard ", "expires": 5}}))
    held = stats.Stats(path, clock=lambda: NOW, logos=NoLogos())
    entry = held.data["services"]["wigle"]
    assert entry == {"state": "ok", "detail": "", "key": key, "owner": key, "time": 0, "checked": 0, "wait_until": 0,
                     "numbers": {"wifi": 48211, "gang": "Owls[31m", "bluetooth": -5}}
    assert held.data["services"]["wdgwars"]["state"] == "" and held.data["services"]["wdgwars"]["numbers"] == {}
    assert sorted(held.data["services"]) == ["wdgwars", "wigle"]
    assert held.data["history"] == {"wigle": [[NOW - 86400, 2], [NOW, 5]]}
    assert held.data["wardrift_session"] == {"username": "blackbeard"} and held.signed_in() == ""
    view = held.view("wigle", KEYS)
    assert view["numbers"] == {"wifi": 48211, "gang": "Owls[31m", "bluetooth": -5} and view["growth"] == (3, 86400)
    assert held.view("wdgwars", KEYS)["state"] == ""


@pytest.mark.parametrize("field", ["time", "checked", "wait_until"])
def test_a_number_too_long_for_any_clock_in_the_file_breaks_nothing(tmp_path, field):
    path = tmp_path / "stats.json"
    key = stats.mark("wigle", KEYS)
    entry = {"state": "ok", "key": key, "owner": key, "time": NOW, "checked": NOW, "numbers": {"wifi": 48211}}
    path.write_text(json.dumps({"services": {"wigle": dict(entry, **{field: 10 ** 400})},
                                "history": {"wigle": [[10 ** 400, 5], [NOW, 10 ** 400], [NOW, 7]]}}))
    held = stats.Stats(path, clock=lambda: NOW, logos=NoLogos())
    assert held.data["services"]["wigle"][field] == 0 and held.data["history"]["wigle"] == [[NOW, 7]]
    assert held.view("wigle", KEYS)["state"] == stats.OK and held.wait("wigle") == 0
    assert held.due("wigle", KEYS) in (True, False)
    path = tmp_path / "stats.json"
    path.write_text(json.dumps({"wardrift_session": {"token": "t" * 9000, "username": "blackbeard",
                                                     "expires": "2027-01-01"}}))
    held = stats.Stats(path, logos=NoLogos())
    assert held.signed_in() == "blackbeard" and len(held.data["wardrift_session"]["token"]) == 4096
    assert held.data["wardrift_session"]["expires"] == "2027-01-01"
    path.write_text(json.dumps({"wardrift_session": {"token": "tok"}}))
    assert stats.Stats(path, logos=NoLogos()).data["wardrift_session"] == {}


def test_changes_are_told_to_the_screen_when_a_question_starts_and_when_its_answer_is_in():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    changes = []
    held.on_change = lambda: changes.append(sorted(held._asks))
    sites.open.clear()
    held.refresh(KEYS, services=("wigle",))
    assert changes == [["wigle"]]
    sites.open.set()
    settle(held)
    assert changes == [["wigle"], []]
    held.logos.on_change()
    assert len(changes) == 3, "a logo that arrives redraws the screen too"


def test_nothing_in_memory_is_written_anywhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    held.sign_out()
    assert list(tmp_path.iterdir()) == [] and held.path is None
    assert stats.Stats().logos.folder is None
