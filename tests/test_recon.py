import json
import struct

import pytest

from quartermaster.alerts import drive_watch, recon
from quartermaster.modes.engine import Wardrive
from quartermaster.modes.recon_engine import Recon
from quartermaster.system import ownership
from tests.fakes import NoBle, QuietFleet
from tests.test_core import FIX, NO_COUNTRY, NOW, PHY, one_radio
from tests.test_engine import ADAPTERS, FakeGPS


class Sound:
    played, volume = 0, None

    def play(self, volume="high", tone="beep", kind="recon"):
        Sound.played += 1
        Sound.volume = volume


def make(tmp_path, cfg=None, gps=None, clock=None):
    Sound.played = 0
    settings = {"recon_categories": list(recon.CATEGORIES), "recon_display_min": "low", "recon_alert_min": "medium",
                "recon_sound": True}
    settings.update(cfg or {})
    return Recon(settings, gps or FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, ble=NoBle(), fleet=QuietFleet,
                 sound=Sound(), clock=clock or (lambda: NOW))


def wifi(bssid, ssid="", rssi=-60):
    return {"bssid": bssid, "ssid": ssid, "rssi": rssi, "channel": 6, "frequency": 2437, "security": "WPA2",
            "band": "2.4"}


def test_classifier_grades_the_known_families():
    assert recon.classify_wifi("00:25:DF:11:22:33", "")["category"] == "axon"
    assert recon.classify_wifi("B4:1E:52:00:00:01", "Flock-1A2B")["category"] == "flock"
    ring = recon.classify_wifi("00:B4:63:00:00:01", "Ring Setup 1f")
    assert ring["category"] == "ring" and ring["confidence"] == recon.STRONG
    assert recon.classify_wifi("AA:BB:CC:00:00:01", "My Home WiFi")["category"] is None
    # A locally administered (randomised) address never supplies vendor evidence.
    assert recon.classify_wifi("02:25:DF:11:22:33", "")["category"] is None
    axon = recon.advertisement_from_properties(manufacturer={0x034D: b"\x01\x02"},
                                               uuids=["0000fe6b-0000-1000-8000-00805f9b34fb"])
    graded = recon.classify_ble("11:22:33:44:55:66", 1, axon)
    assert graded["category"] == "axon" and graded["confidence"] == recon.STRONG
    airtag = recon.advertisement_from_properties(manufacturer={0x004C: bytes([0x12, 0x19]) + bytes(25)})
    assert recon.classify_ble("C1:22:33:44:55:66", 1, airtag)["category"] == "airtag"
    ibeacon = bytes([2, 0x15]) + bytes(16) + struct.pack(">HHb", 1, 2, -59)
    beacon = recon.advertisement_from_properties(manufacturer={0x004C: ibeacon})
    assert recon.classify_ble("C1:22:33:44:55:66", 1, beacon)["beacon"]["minor"] == 2
    assert len(recon.VENDOR_PREFIXES) > 150 and set(recon.CATEGORY_LABELS) == set(recon.CATEGORIES)


@pytest.mark.parametrize("name,category", [
    ("Saxon Speaker", None), ("Interflock Headphones", None), ("Lab-AXON", "axon"), ("Flock-1", "flock"),
])
def test_camera_name_hints_respect_word_starts(name, category):
    ad = recon.advertisement_from_properties(name=name)
    result = recon.classify_ble("02:00:00:00:00:01", 1, ad)
    assert result["category"] == category
    assert result["confidence"] == (recon.LOW if category else recon.NONE)


def test_recon_flags_alerts_and_logs_only_flagged_devices(tmp_path):
    r = make(tmp_path)
    r.start()
    r.observe("wifi", wifi("00:25:DF:11:22:33", "", -48))
    r.observe("wifi", wifi("AA:BB:CC:00:00:01", "Coffee Shop"))
    r.observe("ble", {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "",
                      "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "uuids": [], "service_data": {}})
    summary = r.summary()
    assert (summary["wifi"], summary["ble"], summary["flagged"]) == (2, 1, 2)
    assert [d["category"] for d in r.device_list()] == ["axon", "airtag"]
    assert len(r.device_list(show_all=True)) == 3
    assert len(r.alerts) == 2 and r.alerts[-1]["category"] == "axon" and Sound.played == 2
    r.observe("wifi", wifi("00:25:DF:11:22:33", "", -40))
    assert len(r.alerts) == 2 and Sound.volume == "medium"
    assert r.device("wifi", "00:25:DF:11:22:33")["best_rssi"] == -40
    r.stop()
    lines = [json.loads(line) for line in r.log_path.read_text().splitlines()]
    assert {line["address"] for line in lines} == {"00:25:DF:11:22:33", "11:22:33:44:55:66"}
    assert lines[0]["confidence"] == "high" and lines[0]["receiver"]["latitude"] == FIX["latitude"]
    assert r.log_path.stat().st_mode & 0o777 == 0o600 and r.log_path.parent.name == "recon"


def test_recon_respects_the_watch_list_and_evidence_level(tmp_path):
    r = make(tmp_path, {"recon_categories": ["flock"], "recon_display_min": "medium", "recon_sound": False})
    r.start()
    r.observe("wifi", wifi("00:25:DF:11:22:33"))                     # axon: not on the watch list
    r.observe("wifi", wifi("AA:BB:CC:00:00:02", "Flock-test"))       # flock by name only: weak
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "x"))                # flock OUI: medium
    assert [d["address"] for d in r.device_list()] == ["B4:1E:52:00:00:01"] and Sound.played == 0
    r.stop()


def test_recon_alert_sounds_follow_the_saved_choices_from_the_home_screen(tmp_path, monkeypatch):
    from unittest.mock import Mock, call
    from quartermaster.modes.recon_engine import AlertSound
    from quartermaster.ui.screens import Home
    from tests.test_ui import make_app, press

    app = make_app(tmp_path, drive_alert_volume="low", drive_alert_tones=False)
    player = Mock()
    app.recon.sound = AlertSound(player)
    monkeypatch.setattr(app.recon, "classify", lambda transport, item:
                        {"category": item["ssid"], "confidence": recon.STRONG})

    def observe(number, category):
        app.recon.observe("wifi", wifi("02:00:00:00:00:%02X" % number, category))

    press(app, "R", "SPACE", "ESC")
    try:
        assert app.recon_running and isinstance(app.screen, Home)
        observe(1, "flock")
        observe(2, "axon")
        observe(3, "ring")
        app.change("drive_alert_sounds", {"flock": "chirp", "axon": "silent"})
        observe(4, "flock")
        observe(5, "axon")
        app.change("drive_alert_mute", ["flock"])
        observe(6, "flock")
        observe(8, "adult")
        app.change("recon_categories", list(recon.CATEGORIES))
        observe(9, "adult")
        app.change("recon_sound", False)
        observe(7, "ring")
        assert len(app.recon.alerts) == 8
        assert player.play.call_args_list == [call("caw", "low", kind="recon-flock"),
                                             call("siren", "low", kind="recon-axon"),
                                             call("blip", "low", kind="recon-ring"),
                                             call("chirp", "low", kind="recon-flock"),
                                             call("oolala", "low", kind="recon-adult")]
    finally:
        app.stop_recon()


def test_recon_makes_its_tones_ahead_when_it_starts(tmp_path):
    from unittest.mock import Mock
    from quartermaster.modes.recon_engine import AlertSound

    player = Mock()
    sound = AlertSound(player)
    sound.prepare({"drive_alert_volume": "low", "drive_alert_sounds": {"drone": "hilo"}, "drive_alert_mute": ["ring"]})
    wanted = player.prepare.call_args[0][0]
    assert ("beep", "low") in wanted and ("hilo", "low") in wanted and ("caw", "low") in wanted
    assert len(wanted) == len(drive_watch.DEFAULT_TONES)            # every kind but the muted one, and the beep
    player.reset_mock()
    sound.prepare({"recon_sound": False})
    sound.prepare({"drive_alert_volume": "off"})
    assert not player.prepare.called
    r = Recon({"drive_alert_volume": "low"}, FakeGPS(FIX), root=tmp_path, ble=NoBle(), fleet=QuietFleet, sound=sound,
              clock=lambda: NOW)
    r.start()
    try:
        assert player.prepare.call_count == 1
    finally:
        r.stop()


def test_recon_notices_a_device_that_travels_with_you(tmp_path):
    clock = [NOW]
    gps = FakeGPS(dict(FIX))
    r = make(tmp_path, gps=gps, clock=lambda: clock[0])
    r.start()
    tag = {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "", "uuids": [],
           "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {}}
    for minute in range(14):
        clock[0] = NOW + minute * 60
        gps.fix["latitude"] = FIX["latitude"] + minute * 0.001      # about 110 m further each minute
        r.observe("ble", dict(tag, rssi=-70 - minute % 3))
    device = r.device("ble", "11:22:33:44:55:66")
    assert device["follow"] and r.summary()["following"] == 1 and r.alerts[0]["follow"]
    r.stop()


def test_recon_alerts_once_about_devices_that_stay_and_again_when_they_come_back(tmp_path):
    clock = [NOW]
    gps = FakeGPS(dict(FIX))
    r = make(tmp_path, {"drive_alert_volume": "low"}, gps=gps, clock=lambda: clock[0])
    r.start()
    for second in range(0, 3600, 10):
        clock[0] = NOW + second
        r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
        r.observe("wifi", wifi("00:25:DF:11:22:33"))
    assert len(r.alerts) == 2 and Sound.played == 2 and Sound.volume == "low"
    clock[0] += 899
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
    assert len(r.alerts) == 2
    clock[0] += 901
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
    assert len(r.alerts) == 3
    tag = {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "", "uuids": [],
           "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {}}
    start = clock[0]
    for minute in range(14):
        clock[0] = start + minute * 60
        gps.fix["latitude"] = FIX["latitude"] + minute * 0.001
        r.observe("ble", tag)
    assert [a["follow"] for a in r.alerts if a["address"] == tag["address"]] == [True, False]
    r.stop()


def test_every_recon_start_asks_iw_again_so_a_wifi_country_set_since_counts(tmp_path, monkeypatch):
    _, asked, said = one_radio(tmp_path, monkeypatch)
    said[0] = NO_COUNTRY
    r = Recon({}, FakeGPS(FIX), root=tmp_path, ble=NoBle(), fleet=QuietFleet, sound=Sound(), clock=lambda: NOW)
    r.start()
    assert [a["bands"] for a in r.adapters] == [a["bands"] for a in r.fleet.adapters] == [["2.4", "5"]]
    r.stop()
    said[0] = PHY
    r.start()
    assert [a["bands"] for a in r.adapters] == [a["bands"] for a in r.fleet.adapters] == [["2.4", "5", "6"]]
    assert len(asked) == 2
    r.stop()


def test_wardrive_and_recon_never_run_together(tmp_path):
    drive = Wardrive({"ble": False}, FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet,
                     clock=lambda: NOW)
    r = make(tmp_path)
    drive.start()
    with pytest.raises(ownership.Busy, match="Stop the wardrive first"):
        r.start()
    assert r.state == "idle" and ownership.owner() == "wardrive"
    drive.stop()
    r.start()
    with pytest.raises(ownership.Busy, match="Stop Recon first"):
        Wardrive({"ble": False}, FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet).start()
    r.stop()
    assert ownership.owner() is None


BASIC_ID = bytes([0x02, 0x12]) + b"1581F5FKD229N00A".ljust(20, b"\0") + bytes(3)
LOCATION = bytes([0x12, 0x20, 0, 20, 0]) + struct.pack("<ii", 407000000, -740000000) + \
    struct.pack("<HHH", 2200, 2200, 2100) + bytes(6)
PACK = bytes([0xF2, 25, 2]) + BASIC_ID + LOCATION


def remote_id_beacon(oui, address="60601f000001", extra=b""):
    body = oui + bytes([0x0D, 7]) + PACK
    mac = bytes.fromhex(address)
    return b"\x80\x00\x00\x00" + b"\xff" * 6 + mac + mac + b"\x00\x00" + bytes(12) + bytes([0, 0]) + extra + \
        bytes([221, len(body)]) + body


def remote_id_nan(address="60601f000002"):
    """A Remote ID message pack in a Wi-Fi NaN service discovery frame."""
    info = bytes([7]) + PACK
    data = bytes((0x88, 0x69, 0x19, 0x9d, 0x92, 9)) + bytes([1, 0, 0x10, len(info)]) + info
    mac = bytes.fromhex(address)
    return b"\xd0\x00\x00\x00" + bytes.fromhex("516f9a010000") + mac + bytes.fromhex("506f9a010000") + \
        b"\x00\x00" + bytes((4, 9, 0x50, 0x6f, 0x9a, 0x13)) + bytes([3]) + struct.pack("<H", len(data)) + data


def remote_id_advert(message, counter=1):
    """One Remote ID message in a Bluetooth 4 legacy advert, service data of FFFA."""
    data = bytes([0x16, 0xFA, 0xFF, 0x0D, counter]) + message
    return bytes([len(data)]) + data


@pytest.mark.parametrize("oui", [b"\xfa\x0b\xbc", b"\x90\x3a\xe6"])
def test_a_drone_remote_id_beacon_decodes_under_both_vendor_ids(oui):
    result = recon.classify_wifi("60:60:1F:00:00:01", frame=remote_id_beacon(oui))
    assert (result["category"], result["confidence"]) == ("drone", recon.STRONG)
    assert result["remote_id"]["id"] == "1581F5FKD229N00A"
    assert round(result["remote_id"]["latitude"], 3) == 40.7


def test_an_unknown_vendor_element_is_not_a_drone():
    result = recon.classify_wifi("AA:BB:CC:00:00:01", frame=remote_id_beacon(b"\x00\x11\x22", "aabbcc000001"))
    assert result["category"] is None
    for oui in (b"\xfa\x0b\xbc", b"\x90\x3a\xe6"):
        result = recon.classify_wifi("AA:BB:CC:00:00:01", frame=remote_id_beacon(oui, "aabbcc000001"))
        assert result["category"] == "drone" and result["remote_id"]["has_location"]


def test_a_nan_frame_with_a_remote_id_pack_is_a_drone():
    result = recon.classify_wifi("60:60:1F:00:00:02", frame=remote_id_nan())
    assert (result["category"], result["confidence"]) == ("drone", recon.STRONG)
    assert result["remote_id"]["id"] == "1581F5FKD229N00A" and result["remote_id"]["has_location"]


def test_a_drone_s_beacons_as_a_network_do_not_undo_its_remote_id(tmp_path):
    r = make(tmp_path)
    r.start()
    frame = {"bssid": "60:60:1F:00:00:01", "ssid": "", "rssi": -60, "channel": 6, "frequency": 2437,
             "frame": remote_id_beacon(b"\xfa\x0b\xbc"), "hopping": False}
    for _ in range(3):
        r.observe("wifi", frame)
        r.observe("wifi", wifi("60:60:1F:00:00:01", "DJI-Mini-1A", -61))
    device = r.device("wifi", "60:60:1F:00:00:01")
    assert (device["category"], device["confidence"]) == ("drone", recon.STRONG)
    assert device["remote_id"]["id"] == "1581F5FKD229N00A" and device["name"] == "DJI-Mini-1A"
    assert len(r.alerts) == 1
    r.stop()
    lines = [json.loads(line) for line in r.log_path.read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["remote_id"]["id"] == "1581F5FKD229N00A"


def test_a_bluetooth_drone_keeps_its_id_and_position_as_its_messages_take_turns(tmp_path):
    from types import SimpleNamespace
    from quartermaster.ui.recon_screens import ReconDetail
    clock = [NOW]
    r = make(tmp_path, clock=lambda: clock[0])
    r.start()
    address = "D4:11:22:33:44:55"
    for second, message in enumerate((BASIC_ID, LOCATION, BASIC_ID, LOCATION)):
        clock[0] = NOW + second * 20
        r.observe("ble", {"address": address, "address_type": 1, "rssi": -60, "raw_ad": remote_id_advert(message)})
        rid = r.device("ble", address)["remote_id"]
        assert rid["id"] == "1581F5FKD229N00A" and (second == 0 or rid["has_location"])
    rows = ReconDetail("ble", address).rows(SimpleNamespace(recon=r, gps=FakeGPS(FIX)))
    labels = [row[0] for row in rows]
    assert "Drone ID" in labels and "Aircraft" in labels
    r.stop()
    lines = [json.loads(line) for line in r.log_path.read_text().splitlines()]
    assert len(lines) == 2 and lines[-1]["remote_id"]["id"] == "1581F5FKD229N00A"
    assert round(lines[-1]["remote_id"]["latitude"], 3) == 40.7


def test_recon_s_classify_cache_and_count_of_devices_heard_stay_bounded(tmp_path):
    r = make(tmp_path)
    for i in range(8100):
        r.classify("wifi", wifi("AC:84:C6:%02X:%02X:%02X" % (i >> 16, i >> 8 & 255, i & 255)))
    assert len(r._cache) <= 8001
    r._seen = set(range(50000))
    r.observe("wifi", wifi("AC:84:C6:FF:FF:FF"))
    assert len(r._seen) == 50000 and r.totals["wifi"] == 0
    r._seen = set()
    r.observe("wifi", wifi("AC:84:C6:FF:FF:FF"))
    r.observe("wifi", wifi("AC:84:C6:FF:FF:FF"))
    assert r.totals["wifi"] == 1 and all(isinstance(key, int) for key in r._seen)


def test_the_device_list_shares_the_signal_history_and_one_device_copies_it(tmp_path):
    r = make(tmp_path)
    r.start()
    r.observe("wifi", wifi("00:25:DF:11:22:33", "", -48))
    held = r.devices[("wifi", "00:25:DF:11:22:33")]["rssi_history"]
    assert r.device_list()[0]["rssi_history"] is held
    copied = r.device("wifi", "00:25:DF:11:22:33")["rssi_history"]
    assert copied == list(held) and copied is not held
    r.stop()


@pytest.mark.parametrize("address,category", [
    ("82:6B:F2:00:00:01", "flock"), ("02:C0:CA:00:00:01", "hacker"), ("02:13:37:40:E9:B5", "hacker"),
    ("00:13:37:40:E9:B5", None), ("02:13:38:00:00:01", None), ("83:6B:F2:00:00:01", None),
])
def test_the_local_address_research_patterns_are_weak_hints(address, category):
    result = recon.classify_wifi(address, "")
    assert (result["category"], result["confidence"]) == (category, recon.LOW if category else recon.NONE)
    assert recon.classify_ble(address, 1, recon.advertisement_from_properties(name="x"))["category"] is None


def test_randomized_addresses_are_never_flagged_by_their_local_bit():
    import random
    rnd = random.Random(3)
    flagged = []
    for _ in range(20000):
        octets = [rnd.randrange(256) for _ in range(6)]
        octets[0] = octets[0] & 0xFC | 2
        address = ":".join("%02X" % o for o in octets)
        if recon.classify_wifi(address, "")["category"] is not None:
            flagged.append(address)
    assert flagged == []


def test_the_signal_history_keeps_its_last_minute_in_little_memory(tmp_path):
    import sys
    clock = [NOW]
    r = make(tmp_path, clock=lambda: clock[0])
    r.start()
    for i in range(90):
        clock[0] += 1
        r.observe("wifi", wifi("00:25:DF:11:22:33", "", -40 - i % 30 if i != 50 else None))
    history = r.devices[("wifi", "00:25:DF:11:22:33")]["rssi_history"]
    points = list(history)
    assert len(history) == len(points) == 60 and points[-1] == (clock[0], -40 - 89 % 30)
    assert all(v is not None for _, v in points) and points == sorted(points)
    assert sys.getsizeof(history) + sys.getsizeof(history.points) < 1500
    assert r.device("wifi", "00:25:DF:11:22:33")["rssi_history"] == points
    r.stop()


def test_an_airtag_with_its_owner_is_listed_and_logged_without_an_alert(tmp_path):
    r = make(tmp_path)
    r.start()
    near = {"address": "5A:11:22:33:44:56", "address_type": 1, "rssi": -60, "name": "", "uuids": [],
            "manufacturer": {0x004C: bytes([0x12, 0x02, 0x24, 0x01])}, "service_data": {}}
    away = dict(near, address="5A:11:22:33:44:57", manufacturer={0x004C: bytes([0x12, 0x19]) + bytes(27)})
    r.observe("ble", near)
    assert [d["address"] for d in r.device_list()] == ["5A:11:22:33:44:56"] and not r.alerts
    assert r.device_list()[0]["confidence"] == recon.LOW
    r.observe("ble", away)
    assert [a["address"] for a in r.alerts] == ["5A:11:22:33:44:57"]
    r.stop()
    rows = [json.loads(line) for line in r.log_path.read_text().splitlines()]
    assert [(row["address"], row["confidence"]) for row in rows] == [("5A:11:22:33:44:56", "low"),
                                                                    ("5A:11:22:33:44:57", "medium")]


def test_deep_scan_settings_wait_for_recon_to_stop(tmp_path, drawn):
    from tests.test_ui import make_app, press, screen_text

    app = make_app(tmp_path)
    press(app, "R", "SPACE", "ESC", "S")
    try:
        assert app.recon_running
        settings = app.screen
        for key in ("deep_scan", "deep_scan_plan", "direct_scan"):
            settings.index = next(i for i, item in enumerate(settings.items) if item[0] == key)
            before = app.cfg[key]
            press(app, "RIGHT")
            assert app.cfg[key] == before and app.toast_text == "Stop Recon to change this"
            assert "Stop Recon to change this setting." in screen_text(app, drawn)
        settings.index = next(i for i, item in enumerate(settings.items) if item[0] == "ble")
        before = app.cfg["ble"]
        press(app, "RIGHT")
        assert app.cfg["ble"] != before
    finally:
        app.stop_recon()
    settings.index = next(i for i, item in enumerate(settings.items) if item[0] == "deep_scan")
    before = app.cfg["deep_scan"]
    press(app, "RIGHT")
    assert app.cfg["deep_scan"] != before
