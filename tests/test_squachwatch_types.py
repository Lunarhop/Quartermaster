"""The kinds of device in Recon and Drive Alerts are SquachWatch's detection types and Quartermaster's own adult
devices, and saved settings follow them."""

import json
import time

from quartermaster.alerts import dragon_link, drive_watch, recon, tones
from quartermaster.lora import lorawan, mesh, sx1262
from quartermaster.modes.engine import Wardrive
from quartermaster.system import config
from quartermaster.ui import recon_screens
from tests.fakes import ADAPTERS, FIX, FakeCap, Fleet, Gps, NoBle
from tests.test_core import NOW
from tests.test_drive_watch import watch, wifi

SQUACHWATCH = ("flock", "axon", "glasses", "skimmer", "raven", "airtag", "drone", "alpr", "camera", "samsung_tag",
               "google_tag", "tile", "ring", "deauth", "eviltwin", "ibeacon", "hacker", "lorawan", "mine", "listener")
OWN = ("adult", "karr")


def ble(manufacturer=None, uuids=(), service_data=None, name=None):
    return recon.classify_ble("C1:22:33:44:55:66", 1, recon.advertisement_from_properties(
        name, uuids, manufacturer, service_data))


def uuid16(short):
    return "0000%04x-0000-1000-8000-00805f9b34fb" % short


def test_the_kinds_are_squachwatchs_twenty_then_adult_devices_with_flock_axon_glasses_and_my_alerts_first():
    assert drive_watch.SQUACHWATCH_ORDER == SQUACHWATCH and len(set(SQUACHWATCH)) == 20
    assert drive_watch.OWN == OWN and drive_watch.KINDS == SQUACHWATCH + OWN
    assert drive_watch.TYPES == ("flock", "axon", "glasses", "mine") + tuple(
        k for k in SQUACHWATCH + OWN if k not in ("flock", "axon", "glasses", "mine"))
    for table in (drive_watch.LABELS, drive_watch.SHORT, drive_watch.NAMES, drive_watch.PRIORITY,
                  drive_watch.DEFAULT_TONES, recon_screens.CATEGORY_COLOR, drive_watch.FLOOD_NAMES):
        assert set(table) == set(SQUACHWATCH + OWN)
    assert recon.CATEGORIES == tuple(k for k in SQUACHWATCH + OWN
                                     if k not in ("deauth", "eviltwin", "lorawan", "mine"))
    assert (drive_watch.NAMES["adult"], drive_watch.SHORT["adult"], drive_watch.LABELS["adult"]) == (
        "Adult devices", "ADULT", "ADULT DEVICE")
    assert drive_watch.NAMES["glasses"] == drive_watch.LABELS["glasses"] == "Meta glasses"
    assert drive_watch.LABELS["hacker"] == "Hacker hardware" and drive_watch.LABELS["lorawan"] == "LoRaWAN network"
    assert drive_watch.SHORT["samsung_tag"] == "SMARTTAG" and drive_watch.SHORT["google_tag"] == "FIND HUB"
    assert drive_watch.DEFAULT_TYPES == ["flock", "axon", "glasses", "mine", "karr"]
    assert (drive_watch.NAMES["karr"], drive_watch.SHORT["karr"], drive_watch.LABELS["karr"]) == (
        "KARR car alarms", "KARR", "KARR car alarm")
    assert {k for k, v in drive_watch.DEFAULT_TONES.items() if v != "blip"} == {"axon", "flock", "glasses", "adult"}
    assert (drive_watch.DEFAULT_TONES["axon"], drive_watch.DEFAULT_TONES["flock"],
            drive_watch.DEFAULT_TONES["glasses"], drive_watch.DEFAULT_TONES["adult"]) == (
        "siren", "caw", "ping", "oolala")
    assert recon.OFF_BY_DEFAULT == ("ibeacon", "listener", "adult")
    labels = list(drive_watch.LABELS.values())
    assert len(labels) == len(set(labels)) and not any("Dragon" in label or "candidate" in label for label in labels)


def test_trackers_split_into_samsung_google_and_tile_as_squachwatch_does():
    assert ble(uuids=[uuid16(0xfd5a)])["category"] == "samsung_tag"
    assert ble(name="SmartTag2")["category"] == "samsung_tag"
    hub = ble(service_data={uuid16(0xfeaa): bytes([0x40]) + bytes(20)})
    assert (hub["category"], hub["confidence"]) == ("google_tag", recon.STRONG)
    assert ble(uuids=[uuid16(0xfeaa)])["category"] == "google_tag"
    assert ble({0x08C3: b"\x01"})["category"] == "google_tag"
    assert ble(uuids=[uuid16(0xfe33)])["category"] == "google_tag"
    dult = ble(uuids=[uuid16(0xfcb2)])
    assert (dult["category"], dult["evidence"]) == ("google_tag", "DULT tracker service; owner unknown")
    for short in (0xfeed, 0xfeec, 0xfd84):
        assert ble(uuids=[uuid16(short)])["category"] == "tile"
    assert ble({0x004C: bytes([0x12, 0x19]) + bytes(25)})["category"] == "airtag"
    # A pairing advert is AirPods, unless it carries the AirTag's model.
    assert ble({0x004C: bytes([0x07, 0x19]) + bytes(25)})["category"] is None
    assert ble({0x004C: bytes([0x07, 0x19, 0x01, 0x00, 0x55]) + bytes(22)})["category"] == "airtag"
    assert ble(name="AirTag")["category"] == "airtag"
    for short, kind in ((0xfd5a, "samsung_tag"), (0xfeed, "tile"), (0xfcb2, "google_tag"), (0xfeaa, "google_tag")):
        assert drive_watch.ble_hint({"uuids": [uuid16(short)]}) == kind


def test_an_ordinary_fleet_router_only_alerts_if_explicitly_watched(tmp_path):
    router = wifi("00:30:44:00:00:01", "IBR900-123")
    w = watch(tmp_path, drive_alert_types=["axon"], drive_alert_min="low")
    for _ in range(3):
        w.offer_wifi([router])
        w.drain()
    assert w.alert_list() == [] and w.player.calls == []
    w.stop()
    assert not w.log_path.exists() or not w.log_path.read_text().strip()
    w = watch(tmp_path, drive_alert_types=["axon", "mine"], drive_watch=["IBR900-123"])
    w.offer_wifi([router])
    w.drain()
    assert [row["category"] for row in w.alert_list()] == ["mine"]
    w.stop()


def test_sonos_ble_observations_show_the_vendor_in_recon(tmp_path):
    from types import SimpleNamespace
    from tests.test_recon import make

    r = make(tmp_path)
    r.start()
    try:
        for address, manufacturer, uuids in (
                ("C1:22:33:44:55:01", {0x05A7: b"\x01"}, []),
                ("C1:22:33:44:55:02", {}, [uuid16(0xfe07)])):
            r.observe("ble", {"address": address, "address_type": 1, "rssi": -50,
                              "manufacturer": manufacturer, "uuids": uuids})
            device = r.device("ble", address)
            assert device["category"] == "listener" and recon_screens.device_title(device) == "Sonos"
            assert ("Vendor", "Sonos") in recon_screens.ReconDetail("ble", address).rows(SimpleNamespace(recon=r))
    finally:
        r.stop()


def test_the_dragon_fox_is_a_hacker_entry_that_never_alerts_by_default(tmp_path):
    ad = bytes([0x16, 0x21]) + recon._FOX + bytes([1, 0, 0, 0, 0])
    fox = {"address": "C1:22:33:44:55:01", "address_type": 1, "rssi": -50, "name": "", "uuids": [],
           "manufacturer": {}, "service_data": {}}
    w = watch(tmp_path, drive_alert_types=["hacker"])
    w.offer_ble(dict(fox, raw_ad=ad))
    w.drain()
    w.offer_ble(dict(fox, raw_ad=ad))
    w.drain()
    assert w.alert_list() == []
    alert = dragon_link.parse("ALERT Dragon fox: FOX-1 / -60 dBm / anything")
    assert (alert["category"], alert["confidence"]) == ("hacker", recon.LOW)
    w.offer_external(alert)
    w.drain()
    assert w.alert_list() == []
    w.stop()
    rows = [json.loads(line) for line in w.log_path.read_text().splitlines()]
    assert {row["category"] for row in rows} == {"hacker"} and not any(row["alert"] for row in rows)


def test_dragon_detector_titles_land_on_squachwatch_types(tmp_path):
    assert set(dragon_link.TITLES.values()) <= set(SQUACHWATCH)
    assert dragon_link.parse("ALERT SmartTag: -60 dBm / x")["category"] == "samsung_tag"
    assert dragon_link.parse("ALERT Google Find Hub: -60 dBm / x")["category"] == "google_tag"
    assert dragon_link.parse("ALERT Tile: -60 dBm / x")["category"] == "tile"
    burst = dragon_link.parse("ALERT BLE advert burst: -60 dBm / 30 adverts")
    assert (burst["category"], burst["incident"]) == ("hacker", "burst")
    w = watch(tmp_path, drive_alert_types=["hacker"])
    w.offer_external(burst)
    w.offer_external(burst)
    w.drain()
    shown = w.alert_list()
    assert [(a["category"], a["incident"]) for a in shown] == [("hacker", "burst")]
    assert not recon_screens.DriveAlertDetail(shown[0]).silenceable()


def test_settings_saved_by_earlier_versions_take_the_new_kinds(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "drive_alert_types": ["flock", "tracker", "fleet", "burst", "fox", 7, "nonsense"],
        "drive_alert_mute": ["fleet", "tracker"],
        "recon_categories": ["axon", "tracker", "fox", "fleet"],
        "drive_alert_sounds": {"axon": "dd_axon", "flock": "yelp", "tracker": "ping", "fleet": "siren",
                               "burst": "dd_burst", "glasses": "dd_glasses", "fox": 3}}))
    cfg = config.load(path)
    assert cfg["drive_alert_types"] == ["flock", "samsung_tag", "google_tag", "tile", "hacker", "karr"]
    assert cfg["drive_alert_mute"] == ["samsung_tag", "google_tag", "tile"]
    assert cfg["recon_categories"] == ["axon", "samsung_tag", "google_tag", "tile", "hacker", "karr"]
    sounds = cfg["drive_alert_sounds"]
    assert (sounds["axon"], sounds["flock"], sounds["glasses"], sounds["hacker"]) == ("siren", "yelp", "ping", "blip")
    assert sounds["samsung_tag"] == sounds["google_tag"] == sounds["tile"] == "ping"
    assert set(sounds) == set(drive_watch.TYPES) and all(tone in tones.ORDER for tone in sounds.values())
    config.save(cfg, path)
    assert config.load(path) == cfg
    for broken in ([], "x", {"drive_alert_types": "tracker", "drive_alert_sounds": ["dd_fox"]}):
        path.with_name(path.name + ".bak").unlink(missing_ok=True)
        path.write_text(json.dumps(broken))
        assert config.load(path)["drive_alert_types"] == drive_watch.DEFAULT_TYPES
    fresh = config.load(tmp_path / "none.json")
    assert "ibeacon" not in fresh["recon_categories"] and "listener" not in fresh["recon_categories"]
    assert fresh["drive_alert_sounds"] == drive_watch.DEFAULT_TONES


def test_a_tone_from_an_earlier_version_plays_the_default_of_its_kind(tmp_path):
    from tests.test_ui import make_app
    app = make_app(tmp_path)
    app.cfg["drive_alert_sounds"] = dict(app.cfg["drive_alert_sounds"], axon="dd_axon", flock="dd_flock")
    assert recon_screens.tone_of(app, "axon") == "siren" and recon_screens.tone_of(app, "flock") == "caw"


def frame(mtype, address):
    return bytes([mtype << 5]) + address.to_bytes(4, "little") + bytes([0, 7, 0, 2]) + bytes(range(0xA0, 0xA4)) + \
        bytes(range(0xD0, 0xD4))


TTN, ORESUND = 0x26011B2C, 0xE0141234


def test_a_lorawan_address_names_its_operator_as_squachwatch_reads_it():
    assert lorawan.lookup(TTN) == (0x13, "The Things Network", True)
    assert lorawan.lookup(0x27FFFFFF)[1] == "The Things Network"
    assert lorawan.lookup(0x78000001)[1] == "Helium"
    assert lorawan.lookup(0xE05A0001) == (0x60002D, "Decentralized Wireless Foundation Inc", False)
    assert lorawan.lookup(0xFC014C01)[1] == "Decentralized Wireless Foundation Inc"
    assert lorawan.lookup(0xFC016001)[1] == "The Things Network Foundation"
    assert lorawan.lookup(0x74123456)[1] == "Minol ZENNER"
    assert "rivate" in lorawan.lookup(0x00000001)[1]
    assert lorawan.lookup(0x5E000000) is None
    assert lorawan.lookup(0x1E000001)[1] == "Orange"
    assert lorawan.lookup(0xFE002001) is not None
    assert lorawan.lookup(ORESUND) == (0x60000A, "Öresundskraft", False)
    assert len(lorawan.REGISTRY) == 143 and lorawan.address_for(0x13) == "02:4C:57:00:00:13"
    assert lorawan.dev_addr(frame(2, TTN)) == (2, TTN)
    for bad in (b"", frame(2, TTN)[:11], bytes([0x00]) + bytes(22), bytes([0x40 | 1]) + bytes(16),
                bytes([0xE0]) + bytes(16), bytes([0x40, 1, 2, 3, 4, 0x0F]) + bytes(10)):
        assert lorawan.dev_addr(bad) is None


def test_an_uplink_counts_at_once_and_a_downlink_needs_a_second():
    operators = lorawan.Operators()
    hit = operators.note(frame(lorawan.UNCONF_UP, TTN), -88.0, 1.0)
    assert hit == {"net_id": 0x13, "operator": "The Things Network", "address": "02:4C:57:00:00:13",
                   "rssi": -88.0, "exact": True}
    assert operators.note(frame(lorawan.UNCONF_DOWN, ORESUND), -101, 1.0) is None
    second = operators.note(frame(lorawan.UNCONF_DOWN, ORESUND + 0x10000), -97, 61.0)
    assert second["operator"] == "Öresundskraft" and not second["exact"]
    late = lorawan.Operators()
    late.note(frame(lorawan.UNCONF_DOWN, ORESUND), -101, 0.0)
    assert late.note(frame(lorawan.UNCONF_DOWN, ORESUND), -101, lorawan.CONFIRM_SECONDS + 1) is None
    assert late.note(frame(lorawan.CONF_DOWN, ORESUND), -101, lorawan.CONFIRM_SECONDS + 5) is not None
    nobody = lorawan.Operators()
    for address in (0x00000000, 0x03ABCDEF, 0x0A123456):
        assert nobody.note(frame(lorawan.UNCONF_UP, address), -60, 1.0) is None
    assert nobody.note(bytes(23), -60, 1.0) is None
    crowd = lorawan.Operators()
    named = sum(crowd.note(frame(lorawan.UNCONF_UP, nwk << 25 | 0x1234), -60, nwk) is not None for nwk in range(2, 64))
    assert named > lorawan.CAP and len(crowd.heard) == lorawan.CAP


def test_lorawan_uplinks_are_one_more_setting_to_listen_on():
    assert sx1262.plan("US") == sx1262.plan("US", lorawan_too=False) and len(sx1262.plan("US")) == 2
    us = sx1262.plan("US", lorawan_too=True)
    assert us[:2] == sx1262.plan("US") and (us[2].protocol, us[2].frequency_hz, us[2].bandwidth_hz,
                                            us[2].spreading_factor, us[2].sync_word) == ("lorawan", 903900000, 125000,
                                                                                          7, 0x34)
    assert sx1262.plan("GB", True)[-1].frequency_hz == 868100000
    assert sx1262.plan("AU", True)[-1].frequency_hz == 916800000
    assert sx1262.plan("JP", True) == [] and us[2].short == "LoRaWAN uplinks 903.900 MHz"


def wait_for(test, seconds=5):
    deadline = time.monotonic() + seconds
    while not test() and time.monotonic() < deadline:
        time.sleep(0.002)
    assert test()


def test_the_listener_hands_lorawan_operators_on_and_keeps_them_out_of_the_mesh_file(tmp_path):
    cap = FakeCap()
    heard = []
    plan = [sx1262.lorawan("US")]
    # Keep the dwell interval open while checking that replanning retains the current channel.
    listener = mesh.Listener(tmp_path, Gps(FIX), cap.radio, plan, clock=lambda: NOW, dwell=30)
    listener.lorawan_sink = heard.append
    listener.start(NOW)
    cap.the_radio.hear(frame(lorawan.UNCONF_UP, TTN), rssi=-90)
    cap.the_radio.hear(frame(lorawan.UNCONF_UP, TTN), rssi=-80, crc=False)
    cap.the_radio.hear(b"\x40" * 5)
    wait_for(lambda: not cap.the_radio.packets)
    wait_for(lambda: len(heard) == 1)
    us = sx1262.plan("US", lorawan_too=True)
    listener.replan(us)
    wait_for(lambda: listener.plan == us)
    listener.stop()
    assert heard[0]["operator"] == "The Things Network" and listener.packets == 0 and len(listener.mesh) == 0
    assert listener.profile == us[2]


def drive(tmp_path, **settings):
    cfg = dict(config.DEFAULTS, ble=False, **settings)
    return Wardrive(cfg, Gps(FIX), root=tmp_path, adapters=ADAPTERS, ble=NoBle(), fleet=Fleet, clock=lambda: NOW,
                    cap=FakeCap())


def test_a_wardrive_listens_for_lorawan_only_while_lorawan_networks_alert(tmp_path):
    off = drive(tmp_path / "off")
    off.start()
    assert off.mesh.plan == sx1262.plan("US")
    off.set_alerts({"drive_alert_types": ["flock", "lorawan"]})
    wait_for(lambda: off.mesh.plan == sx1262.plan("US", lorawan_too=True))
    off.set_alerts({"drive_alerts": False})
    wait_for(lambda: off.mesh.plan == sx1262.plan("US"))
    off.stop()
    on = drive(tmp_path / "on", drive_alert_types=["lorawan"])
    on.start()
    assert on.mesh.plan == sx1262.plan("US", lorawan_too=True)
    hit = lorawan.Operators().note(frame(lorawan.UNCONF_UP, TTN), -90, 1.0)
    for _ in range(3):
        on.mesh.lorawan_sink(dict(hit))
    assert on.watch.idle()
    on.stop()
    shown = on.watch.alert_list()
    assert len(shown) == 1 and shown[0]["category"] == "lorawan" and shown[0]["name"] == "The Things Network"
    assert shown[0]["label"] == "LoRaWAN network" and shown[0]["address"] == "02:4C:57:00:00:13"
    assert shown[0]["confidence"] == recon.STRONG and shown[0]["transport"] == "lora"
    assert not list((tmp_path / "on" / "logs").glob("*.mesh.*"))


def test_a_moving_fleet_router_or_fox_never_raises_following_in_recon(tmp_path):
    from quartermaster.modes.recon_engine import Recon
    from tests.fakes import QuietFleet

    class Moving(Gps):
        lat = 37.0

        def snapshot(self):
            return {"valid": True, "latitude": self.lat, "longitude": -122.0}

    cfg = config.load(tmp_path / "config.json")
    gps = Moving()
    r = Recon(cfg, gps, root=tmp_path, adapters=ADAPTERS, ble=NoBle(), fleet=QuietFleet, clock=lambda: 0)
    r.log_path = tmp_path / "recon.jsonl"
    fox = bytes([0x16, 0x21]) + recon._FOX + bytes([1, 0, 0, 0, 0])
    t = 1000.0
    for _ in range(15):
        r.observe("wifi", {"bssid": "00:30:44:AA:BB:01", "ssid": "IBR900-B01", "rssi": -50, "channel": 6}, now=t)
        r.observe("ble", {"address": "C1:22:33:44:55:01", "address_type": 1, "rssi": -50, "raw_ad": fox}, now=t)
        gps.lat += 0.002
        t += 70
    router = r.devices[("wifi", "00:30:44:AA:BB:01")]
    assert router["category"] is None and not router["follow"]
    assert r.devices[("ble", "C1:22:33:44:55:01")]["category"] == "hacker"
    assert list(r.alerts) == []


def test_the_fox_wins_over_a_camera_address_and_stays_a_weak_hint():
    ad = bytes([0x16, 0x21]) + recon._FOX + bytes([1, 0, 0, 0, 0])
    for address in ("B4:1E:52:00:00:01", "00:25:DF:00:00:01"):
        result = recon.classify_ble(address, 0, ad)
        assert (result["category"], result["confidence"]) == ("hacker", recon.LOW)
        assert result["vendor"] == "Dragon fox test beacon"


def test_hacker_hardware_sends_apple_adverts_to_the_slow_line(tmp_path):
    apple = {"address": "C1:22:33:44:55:02", "address_type": 1, "rssi": -50, "name": "", "uuids": [],
             "manufacturer": {0x004C: bytes([0x10, 5, 1, 2, 3, 4, 5])}, "service_data": {}}
    w = watch(tmp_path, drive_alert_types=["hacker"])
    w.offer_ble(apple)
    assert (len(w.urgent), len(w.rest)) == (0, 1)
    w.stop()
    w = watch(tmp_path, drive_alert_types=["flock"])
    w.offer_ble(apple)
    assert (len(w.urgent), len(w.rest)) == (0, 0)
    w.stop()
    w = watch(tmp_path, drive_alert_types=["axon"])
    w.offer_wifi([wifi("00:30:44:00:00:01", "IBR900-123")])
    assert [item[0] for item in w.urgent] == []
    w.stop()


def test_recon_lists_every_kind_with_four_wardrive_only(tmp_path, drawn):
    from tests.test_ui import make_app, press, screen_text
    app = make_app(tmp_path)
    press(app, "R")
    assert "15 of 18 kinds, 4 Wardrive only" in screen_text(app, drawn)
    press(app, "T")
    screen = app.screen
    assert isinstance(screen, recon_screens.Categories)
    seen = []
    for _ in SQUACHWATCH + OWN:
        seen.append(drive_watch.KINDS[screen.index])
        before = list(app.cfg["recon_categories"])
        if seen[-1] not in recon.CATEGORIES:
            assert "Wardrive only" in screen_text(app, drawn)
            press(app, "ENTER")
            assert app.cfg["recon_categories"] == before
        press(app, "DOWN")
    assert seen == list(SQUACHWATCH + OWN)
    assert "adult" not in app.cfg["recon_categories"]
    press(app, "UP", "UP")
    press(app, "ENTER")
    assert "adult" in app.cfg["recon_categories"]


def test_a_lorawan_alert_shows_its_netid(tmp_path, drawn):
    from tests.test_ui import make_app, screen_text
    app = make_app(tmp_path)
    shown = {"time": time.time(), "category": "lorawan", "label": "LoRaWAN network", "confidence": recon.STRONG,
             "address": lorawan.address_for(0x000013), "name": "The Things Network", "count": 1}
    app.push(recon_screens.DriveAlertDetail(shown))
    text = screen_text(app, drawn)
    assert "NetID" in text and "000013" in text and "02:4C:57" not in text


LOVENSE = "50300001-0024-4bd4-bbd5-a6920e4c5653"
NORDIC_UART = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"


def test_adult_devices_match_lovense_and_other_toys_by_exact_signatures_only():
    toy = ble(uuids=[LOVENSE])
    assert (toy["category"], toy["confidence"], toy["label"]) == ("adult", recon.STRONG, "ADULT DEVICE")
    for uuid in ("57300001-0023-4bd4-bbd5-a6920e4c5653", "53300031-0060-4bd4-bbd5-a6920e4c5653"):
        assert ble(uuids=[uuid])["category"] == "adult"
    for name in ("LVS-Lush07", "LVS-Edge36", "XXD-Lush1", "The Handy", "OHD_hw2_1a2b", "OhMiBod ESCA", "KEON",
                 "We-Vibe Rocketman", "Picobong Egg", "HISMITH S2", "MV Crescendo", "ZALO-Queen", "Sex toys"):
        got = ble(name=name)
        assert (got["category"], got["confidence"]) == ("adult", recon.MEDIUM), name
        assert drive_watch.ble_hint({"name": name}) == "?", name
    satisfyer = ble({0x005D: bytes([0, 0, 39])}, name="SF Curvy 2+")
    assert (satisfyer["category"], satisfyer["confidence"]) == ("adult", recon.MEDIUM)
    assert drive_watch.ble_hint({"uuids": [LOVENSE]}) == "adult"
    for name in ("LVS", "lvs-lush", "My LVS-Lush", "Keon", "Keon's AirPods", "The Handyman", "OHD_hw9_1", "SF Giants",
                 "Onyx", "Pearl", "Titan", "Launch", "Wand", "Melt", "Chorus", "LUNA fofo", "Boost", "M2", "S6", "BT05",
                 "Magic Wand", "PowerShot", "Lioness", "LOVE-Lush", "Lush", "Hush"):
        assert ble(name=name)["category"] is None, name
    for uuid in (NORDIC_UART, "49535343-fe7d-4ae5-8fa9-9fafd205e455", "0000fff0-0000-1000-8000-00805f9b34fb",
                 "50300001-0024-4bd4-bbd5-a6920e4c5654", "00001523-1212-efde-1523-785feabcd123"):
        assert ble(uuids=[uuid])["category"] is None, uuid
        assert drive_watch.ble_hint({"uuids": [uuid]}) is None, uuid
    assert ble({0x005D: bytes([0, 0, 39])}, name="JBL Flip")["category"] is None
    assert ble({0x005D: bytes([0, 0, 39])})["category"] is None


def test_adult_devices_are_off_until_chosen_and_then_alert_with_oo_la_la(tmp_path):
    toy = {"address": "D1:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "LVS-Lush07", "uuids": [LOVENSE],
           "manufacturer": {}, "service_data": {}}
    w = watch(tmp_path / "off")
    for _ in range(3):
        w.offer_ble(toy)
        w.drain()
        w.monotonic.advance(2)
    assert w.alert_list() == [] and w.player.calls == []
    w.stop()
    w = watch(tmp_path / "on", drive_alert_types=["flock", "adult"])
    w.offer_ble(toy)
    w.drain()
    assert w.alert_list() == []
    w.monotonic.advance(2)
    w.offer_ble(toy)
    w.drain()
    shown = w.alert_list()
    assert [(a["category"], a["label"], a["name"]) for a in shown] == [("adult", "ADULT DEVICE", "LVS-Lush07")]
    assert w.player.calls == [("oolala", "adult")]
    w.stop()
    cfg = config.load(tmp_path / "none.json")
    assert "adult" not in cfg["drive_alert_types"] and "adult" not in cfg["recon_categories"]
    assert cfg["drive_alert_sounds"]["adult"] == "oolala"


def test_adult_devices_show_in_recon_only_when_they_are_on_the_watch_list(tmp_path):
    from tests.test_recon import make
    item = {"address": "D1:22:33:44:55:66", "address_type": 1, "rssi": -60, "name": "LVS-Lush07", "uuids": [LOVENSE],
            "manufacturer": {}, "service_data": {}}
    r = make(tmp_path / "off", {"recon_categories": [c for c in recon.CATEGORIES if c not in recon.OFF_BY_DEFAULT]})
    r.start()
    r.observe("ble", item)
    assert r.device_list() == [] and len(r.alerts) == 0
    r.stop()
    r = make(tmp_path / "on")
    r.start()
    r.observe("ble", item)
    assert [d["category"] for d in r.device_list()] == ["adult"]
    r.stop()


LOVESPOUSE = bytes.fromhex("6db643ce97fe427c")
UART = "0000fff0-0000-1000-8000-00805f9b34fb"


def test_adult_devices_also_match_the_signals_from_dragon_detector_mayhem_and_buttplug():
    for mode in ("e49c6c", "a2ae4b", "e5157d", "a5113f"):
        remote = ble({0x00FF: LOVESPOUSE + bytes.fromhex(mode)}, uuids=[uuid16(0xae8f)])
        assert (remote["category"], remote["confidence"]) == ("adult", recon.STRONG), mode
        assert "LoveSpouse" in remote["evidence"] and remote["label"] == "ADULT DEVICE"
    assert ble({0x00FF: LOVESPOUSE + bytes(3)})["category"] == "adult"
    for manufacturer in ({0x00FF: bytes.fromhex("6db643ce97fe427d") + bytes(3)}, {0x00FF: bytes(11)},
                         {0x00FE: LOVESPOUSE + bytes(3)}, {0x00FF: LOVESPOUSE[:7]}):
        assert ble(manufacturer, uuids=[uuid16(0xae8f)])["category"] is None, manufacturer
    for uuid, brand in recon.TOY_SERVICES:
        toy = ble(uuids=[uuid])
        assert (toy["category"], toy["confidence"]) == ("adult", recon.MEDIUM) and brand in toy["evidence"], uuid
        assert drive_watch.ble_hint({"uuids": [uuid]}) == "adult", uuid
    lovense = ble({0x026C: bytes([0xFF, 0x21, 0x05, 0x10])})
    assert (lovense["category"], lovense["confidence"]) == ("adult", recon.MEDIUM)
    svakom = ble({0x0027: b"SVA" + bytes([1, 11, 18, 1, 51, 68, 85, 202, 8])})
    assert (svakom["category"], svakom["confidence"]) == ("adult", recon.MEDIUM)
    for manufacturer in ({0x026C: bytes([0xFF, 0x22])}, {0x026C: bytes([0xFF])}, {0x0027: b"SVB1"},
                         {0x0028: b"SVA1"}):
        assert ble(manufacturer)["category"] is None, manufacturer
    for name in ("LOVE-Lush", "LOVE-A1", "LOVE-Domi2"):
        for uuid in (UART, NORDIC_UART):
            got = ble(uuids=[uuid], name=name)
            assert (got["category"], got["confidence"]) == ("adult", recon.MEDIUM), (name, uuid)
        assert ble(name=name)["category"] is None and drive_watch.ble_hint({"name": name}) == "?", name
    for name in ("LOVE-", "LOVE-Lush 2", "LOVE-Lush!", "love-lush", "LOVE Lush", "LOVELY-1"):
        assert ble(uuids=[NORDIC_UART], name=name)["category"] is None, name
    for name in ("Cliona", "Pearl3", "Pearl 3", "Pulse Interactive", "Rey"):
        got = ble(uuids=[uuid16(0x1900)], name=name)
        assert (got["category"], got["confidence"]) == ("adult", recon.MEDIUM), name
        assert ble(name=name)["category"] is None and ble(uuids=[UART], name=name)["category"] is None, name
    assert ble(uuids=[uuid16(0x1900)])["category"] is None
    assert ble(uuids=[uuid16(0x1900)], name="Ray")["category"] is None
    for item in ({"manufacturer": {0x00FF: LOVESPOUSE + bytes(3)}}, {"manufacturer": {0x026C: b"\xff\x21"}},
                 {"manufacturer": {0x0027: b"SVA"}}, {"uuids": [uuid16(0x1900)]}, {"uuids": [uuid16(0xae8f)]}):
        assert drive_watch.ble_hint(item) == "adult", item


def test_a_lovespouse_remote_alerts_once_it_is_heard_twice(tmp_path):
    remote = {"address": "C3:44:55:66:77:88", "address_type": 1, "rssi": -62, "name": "",
              "uuids": [uuid16(0xae8f)], "manufacturer": {0x00FF: LOVESPOUSE + bytes.fromhex("e49c6c")},
              "service_data": {}}
    w = watch(tmp_path, drive_alert_types=["flock", "adult"])
    w.offer_ble(remote)
    w.drain()
    assert w.alert_list() == []
    w.monotonic.advance(2)
    w.offer_ble(remote)
    w.drain()
    shown = w.alert_list()
    assert [(a["category"], a["label"]) for a in shown] == [("adult", "ADULT DEVICE")]
    assert w.player.calls == [("oolala", "adult")]
    w.stop()


def test_an_adult_device_off_the_watch_list_is_listed_by_its_address_not_its_kind(tmp_path):
    from tests.test_recon import make
    remote = {"address": "C3:44:55:66:77:89", "address_type": 1, "rssi": -62, "name": "",
              "uuids": [uuid16(0xae8f)], "manufacturer": {0x00FF: LOVESPOUSE + bytes.fromhex("e49c6c")},
              "service_data": {}}
    for folder, settings, category, title in (
            ("off", {"recon_categories": [c for c in recon.CATEGORIES if c not in recon.OFF_BY_DEFAULT]}, None,
             remote["address"]),
            ("on", {}, "adult", "ADULT DEVICE")):
        r = make(tmp_path / folder, settings)
        r.start()
        try:
            r.observe("ble", remote)
            [device] = r.device_list(show_all=True)
            assert (device["category"], recon_screens.device_title(device)) == (category, title)
        finally:
            r.stop()


def test_an_upgrade_moves_the_old_default_wolf_whistle_of_adult_devices_to_oo_la_la_once(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"drive_alert_sounds": {"adult": "whistle", "flock": "yelp", "axon": "whistle"}}))
    cfg = config.load(path)
    sounds = cfg["drive_alert_sounds"]
    assert (sounds["adult"], sounds["flock"], sounds["axon"]) == ("oolala", "yelp", "whistle")
    config.save(cfg, path)
    assert json.loads(path.read_text())["sounds_version"] == config.SOUNDS_VERSION == 2
    cfg["drive_alert_sounds"]["adult"] = "whistle"
    config.save(cfg, path)
    assert config.load(path)["drive_alert_sounds"]["adult"] == "whistle"
    path.write_text(json.dumps({"drive_alert_sounds": {"adult": "powerup"}}))
    assert config.load(path)["drive_alert_sounds"]["adult"] == "powerup"
    path.write_text(json.dumps({"drive_alert_sounds": {"adult": "whistle"}, "sounds_version": "2"}))
    assert config.load(path)["drive_alert_sounds"]["adult"] == "oolala"
    path.write_text(json.dumps({"drive_alert_sounds": {"adult": "whistle"}, "sounds_version": 3}))
    assert config.load(path)["drive_alert_sounds"]["adult"] == "whistle"


def test_a_karr_car_alarm_is_known_by_the_name_of_its_module():
    for name in ("QT 12345678", "DR 12345678", "QT A1B2C3D4", "DR 0000000a"):
        got = ble(name=name)
        assert (got["category"], got["confidence"], got["label"]) == ("karr", recon.MEDIUM, "KARR car alarm"), name
        assert drive_watch.ble_hint({"name": name}) is not None, name
    for name in ("QT Keyboard", "QT 1234567", "QT 123456789", "QT12345678", "DRX 1234567", "qt 12345678",
                 "My QT 12345678", "DR 1234-678", ""):
        assert ble(name=name)["category"] != "karr", name
    assert recon.classify_wifi("C1:22:33:44:55:66", "QT 12345678")["category"] != "karr"      # Bluetooth only


def test_karr_car_alarms_alert_from_the_start_and_are_switched_on_once_in_saved_settings(tmp_path):
    fresh = config.load(tmp_path / "none.json")
    assert "karr" in fresh["drive_alert_types"] and "karr" in fresh["recon_categories"]
    assert fresh["drive_alert_sounds"]["karr"] == "blip"
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"drive_alert_types": ["flock", "axon"], "recon_categories": ["flock"]}))
    cfg = config.load(path)
    assert cfg["drive_alert_types"] == ["flock", "axon", "karr"] and cfg["recon_categories"] == ["flock", "karr"]
    cfg["drive_alert_types"] = ["flock"]                 # switched off by hand: it stays off
    cfg["recon_categories"] = ["flock"]
    config.save(cfg, path)
    again = config.load(path)
    assert again["drive_alert_types"] == ["flock"] and again["recon_categories"] == ["flock"]
    w = watch(tmp_path / "w")
    alarm = {"address": "C1:22:33:44:55:66", "address_type": 1, "name": "QT 12345678", "rssi": -60, "uuids": [],
             "manufacturer": {}, "service_data": {}}
    w.offer_ble(alarm)
    w.drain()
    w.monotonic.advance(2)
    w.offer_ble(alarm)
    w.drain()
    assert [(a["category"], a["label"]) for a in w.alert_list()] == [("karr", "KARR car alarm")]
    assert w.player.calls == [("blip", "karr")]
    w.stop()
