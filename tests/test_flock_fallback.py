import pytest

from quartermaster.alerts import recon
from quartermaster.alerts.drive_watch import ble_hint, wifi_hint
from tests.fakes import Clock
from tests.test_drive_watch import watch, wifi

XUNTONG, APPLE, OTHER = 0x09C8, 0x004C, 0x01F5
STATIC, RESOLVABLE, PUBLIC = "C2:45:00:00:00:01", "72:29:00:00:00:02", "CF:3F:00:00:00:03"


def ble(address, name="", manufacturer=None, address_type=1, rssi=-88):
    return {"address": address, "address_type": address_type, "rssi": rssi, "name": name, "uuids": [],
            "manufacturer": manufacturer or {}, "service_data": {}}


def grade(item):
    ad = recon.advertisement_from_properties(item["name"], item["uuids"], item["manufacturer"], item["service_data"])
    result = recon.classify_ble(item["address"], item["address_type"], ad) if ad else {"category": None,
                                                                                         "confidence": recon.NONE}
    return result["category"], result["confidence"]


@pytest.mark.parametrize("item,expected", [
    (ble(STATIC, "3431000000"), ("flock", recon.MEDIUM)),
    (ble("F8:4A:00:00:00:04", "9405000000"), ("flock", recon.MEDIUM)),
    (ble(STATIC, "3431000000", {XUNTONG: b"TN7"}), ("flock", recon.MEDIUM)),
    (ble(STATIC, "", {XUNTONG: b"TN7"}), ("flock", recon.MEDIUM)),
    (ble(RESOLVABLE, "", {XUNTONG: b""}), ("flock", recon.MEDIUM)),
    (ble(STATIC, "Penguin-0012345678"), ("flock", recon.MEDIUM)),
    (ble(RESOLVABLE, "FS Ext Battery"), ("flock", recon.MEDIUM)),
    (ble(STATIC, "FS-1A2B3C", {XUNTONG: b"\x01"}), ("flock", recon.MEDIUM)),
    (ble(STATIC, "Flock-12", {XUNTONG: b"\x01"}), ("flock", recon.MEDIUM)),
])
def test_flock_batteries_are_medium_evidence_without_deep_scan(item, expected):
    assert grade(item) == expected
    assert ble_hint(item) is not None


@pytest.mark.parametrize("item,expected", [
    (ble(RESOLVABLE, "0102000000", {APPLE: bytes([0x10, 0x05, 0x01, 0x18, 0x00])}), (None, recon.NONE)),
    (ble(STATIC, "0102000000", {APPLE: bytes([0x10, 0x05, 0x01, 0x18, 0x00])}), (None, recon.NONE)),
    (ble(RESOLVABLE, "3431000000"), ("flock", recon.LOW)),
    (ble("1A:29:00:00:00:05", "3431000000"), ("flock", recon.LOW)),
    (ble(PUBLIC, "3431000000", address_type=0), ("flock", recon.LOW)),
    (ble(STATIC, "34310000001"), (None, recon.NONE)),
    (ble(STATIC, "343100000"), (None, recon.NONE)),
    (ble(STATIC, "34310A0000"), (None, recon.NONE)),
    (ble(PUBLIC, "FS-1A2B3C", {OTHER: b"\x01\x02"}, address_type=0), (None, recon.NONE)),
    (ble("E3:C9:00:00:00:06", "FS-4D5E6F", {0: b"\x00"}, address_type=0), (None, recon.NONE)),
    (ble(STATIC, "FS-1A2B3C"), ("flock", recon.LOW)),
    (ble(RESOLVABLE, "FLOCK VIN S1234567", {0x02E1: b"\x10"}), ("flock", recon.LOW)),
    (ble(STATIC, "Tracker 12", {XUNTONG: b"\x01"}), ("flock", recon.LOW)),
    (ble(STATIC, "Penguin"), ("flock", recon.LOW)),
    (ble(STATIC, "Penguin-12345"), ("flock", recon.LOW)),
    (ble("EC:1B:BD:00:00:07", "OOLER-9200000000", address_type=0), ("flock", recon.LOW)),
])
def test_lookalikes_from_real_drives_stay_below_medium(item, expected):
    assert grade(item) == expected


@pytest.mark.parametrize("bssid,ssid,confidence", [
    ("B4:1E:52:00:00:01", "anything", recon.STRONG),
    ("AA:BB:CC:A1:B2:C3", "Flock-A1B2C3", recon.MEDIUM),
    ("AA:BB:CC:A1:B2:C3", "Flock-a1b2c3", recon.MEDIUM),
    ("AA:BB:CC:A1:B2:C4", "Flock-A1B2C3", recon.LOW),
    ("AA:BB:CC:A1:B2:C3", "Flock-A1B2C3x", recon.LOW),
    ("3C:DC:75:00:00:08", "Flock", recon.LOW),
    ("3C:DC:75:00:00:08", "Flock-1", recon.LOW),
    ("E4:AA:EA:00:00:09", "Meeting Room", recon.LOW),
    ("58:00:E3:00:00:0A", "Fios-Ab1Cd-5G-ext", recon.LOW),
])
def test_wifi_flock_evidence_without_deep_scan(bssid, ssid, confidence):
    result = recon.classify_wifi(bssid, ssid)
    assert (result["category"], result["confidence"]) == ("flock", confidence)
    assert wifi_hint(bssid, ssid) is not None


@pytest.mark.parametrize("ssid", ["PenguinFans", "penguinhouse", "Interflock", "flocking"])
def test_home_networks_with_similar_names_are_not_flock(ssid):
    assert recon.classify_wifi("AA:BB:CC:00:00:01", ssid)["category"] is None


def test_a_beacon_frame_gets_the_same_setup_network_rule():
    def beacon(bssid, ssid):
        mac = bytes.fromhex(bssid.replace(":", ""))
        name = ssid.encode()
        return b"\x80\x00\x00\x00" + b"\xff" * 6 + mac + mac + b"\x00\x00" + bytes(12) + bytes([0, len(name)]) + name

    own = recon.classify_wifi("AA:BB:CC:A1:B2:C3", frame=beacon("AA:BB:CC:A1:B2:C3", "Flock-A1B2C3"))
    assert (own["category"], own["confidence"]) == ("flock", recon.MEDIUM)
    other = recon.classify_wifi("AA:BB:CC:A1:B2:C4", frame=beacon("AA:BB:CC:A1:B2:C4", "Flock-A1B2C3"))
    assert (other["category"], other["confidence"]) == ("flock", recon.LOW)


def test_a_battery_heard_by_name_only_alerts_on_a_default_wardrive(tmp_path):
    w = watch(tmp_path)
    w.offer_ble(ble(STATIC, "3431000000", rssi=-92))
    w.drain()
    assert [(a["category"], a["address"]) for a in w.alert_list()] == [("flock", STATIC)]
    assert w.player.calls == [("caw", "flock")]


def test_a_battery_alerts_once_when_its_company_id_arrives_later(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock)
    w.offer_ble(ble(RESOLVABLE, "3431000000"))
    w.drain()
    assert w.alert_list() == []
    clock.advance(3)
    w.offer_ble(ble(RESOLVABLE, "3431000000", {XUNTONG: b"TN7"}))
    w.drain()
    clock.advance(3)
    w.offer_ble(ble(RESOLVABLE, "3431000000", {XUNTONG: b"TN7"}))
    w.drain()
    assert [a["category"] for a in w.alert_list()] == ["flock"]
    assert w.player.calls == [("caw", "flock")]


def test_lookalikes_never_alert_on_a_default_wardrive(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock)
    for _ in range(3):
        w.offer_ble(ble(RESOLVABLE, "0102000000", {APPLE: bytes([0x10, 0x05, 0x01, 0x18, 0x00])}))
        w.offer_ble(ble(PUBLIC, "FS-1A2B3C", {OTHER: b"\x01\x02"}, address_type=0))
        w.offer_ble(ble(RESOLVABLE, "FLOCK VIN S1234567", {0x02E1: b"\x10"}))
        w.offer_ble(ble("EC:1B:BD:00:00:07", "OOLER-9200000000", address_type=0))
        w.offer_ble(ble(RESOLVABLE, "3431000000"))
        w.offer_wifi([wifi("3C:DC:75:00:00:08", "Flock", rssi=-20), wifi("AA:BB:CC:00:00:01", "PenguinFans"),
                      wifi("58:00:E3:00:00:0A", "Fios-Ab1Cd-5G-ext"), wifi("14:B5:CD:00:00:0B", "ClickShare-1000000000")])
        w.drain()
        clock.advance(5)
    assert w.alert_list() == [] and w.player.calls == []
