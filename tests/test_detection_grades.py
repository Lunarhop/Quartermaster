"""How sure each signature is: the maker prefixes and their registry grades, the camera makers' Bluetooth company
IDs, the grade of each signature, and the Wi-Fi client devices Deep scan hears. Where a lower grade is kept on
purpose, a test says why."""

import pytest

from quartermaster.alerts import drive_watch, recon
from quartermaster.radio.vendor_prefixes import VENDOR_PREFIXES
from quartermaster.radio import monitor
from tests.fakes import Clock
from tests.test_deepscan import header, on_air as on_air_bytes, probe
from tests.test_drive_watch import watch, wifi
from tests.test_squachwatch_types import ble, uuid16

GRADES = {row[0]: row[2] for row in VENDOR_PREFIXES}


@pytest.mark.parametrize("prefix,family,grade", [
    (0x08eded, "Camera", "Strong"),     # Dahua
    (0x202c05, "Camera", "Medium"),     # Dahua, a wider block
    (0x14ba88, "Camera", "Strong"),     # Uniview
    (0x3cda6d, "Camera", "Strong"),     # Tiandy
    (0x000918, "Camera", "Medium"),     # Hanwha
    (0x0ca64c, "Camera", "Medium"),     # EZVIZ
    (0xec71db, "Camera", "Strong"),     # Reolink
    (0x0002d1, "Camera", "Strong"),     # Vivotek
    (0x044169, "Camera", "Medium"),     # GoPro
    (0x18b430, "Camera", "Low"),        # Nest
    (0x6099d1, "Meta", "Low"),          # Vuzix
])
def test_camera_and_glasses_prefixes_are_known_with_their_grades(prefix, family, grade):
    row = next(row for row in VENDOR_PREFIXES if row[0] == prefix)
    assert row[1:3] == (family, grade)


@pytest.mark.parametrize("prefix,grade", [
    (0x0025df, "Strong"), (0xd411d6, "Strong"), (0xb41e52, "Strong"), (0x00047d, "Strong"), (0x00bf15, "Strong"),
    (0x2caa8e, "Strong"), (0xc056e3, "Strong"), (0xfc9c98, "Strong"), (0x187f88, "Strong"), (0xfc65de, "Medium"),
    (0x384712, "Medium"), (0x381d14, "Strong"), (0x9003b7, "Medium"), (0x00121c, "Low"), (0x001d96, "Medium"),
])
def test_a_block_registered_to_the_maker_is_strong(prefix, grade):
    assert GRADES[prefix] == grade


def test_every_evidence_text_has_one_grade_and_no_local_prefix_is_a_vendor():
    grades = {}
    for prefix, _, grade, evidence in VENDOR_PREFIXES:
        assert grades.setdefault(evidence, grade) == grade, evidence
        assert not prefix >> 16 & 3


def test_a_strong_block_alerts_and_a_random_address_in_it_never_does():
    assert recon.classify_wifi("08:ED:ED:00:00:01", "")["confidence"] == recon.STRONG
    assert recon.classify_wifi("0A:ED:ED:00:00:01", "")["category"] is None


@pytest.mark.parametrize("cid,maker", [(0x0C19, "Arlo"), (0x0E25, "Hikvision"), (0x05A1, "Yi"), (0x02F2, "GoPro")])
def test_camera_makers_company_ids_are_cameras(cid, maker):
    found = ble({cid: b"\x01\x02"})
    assert (found["category"], found["confidence"]) == ("camera", recon.STRONG) and maker in found["evidence"]
    assert drive_watch.ble_hint({"manufacturer": {cid: b"\x01"}}) == "camera"


def test_a_camera_company_after_another_company_is_still_named():
    found = ble({0x0006: b"\x01", 0x02F2: b"\x01"})
    assert found["category"] == "camera" and "GoPro" in found["evidence"]


def test_heycyan_glasses_are_medium():
    uuid = "7905fff0-b5ce-4e99-a40f-4b1e122d00d0"
    found = ble(uuids=[uuid])
    assert (found["category"], found["confidence"]) == ("glasses", recon.MEDIUM)
    assert drive_watch.ble_hint({"uuids": [uuid]}) == "glasses"


@pytest.mark.parametrize("frame,owner", [(0x41, "away from owner"), (0x40, "with owner")])
def test_a_find_hub_tag_says_whether_it_is_with_its_owner(frame, owner):
    found = ble(service_data={uuid16(0xfeaa): bytes([frame]) + bytes(20)})
    assert (found["category"], found["owner"]) == ("google_tag", owner)


def test_the_grade_of_each_signature():
    assert ble(name="BodyWorn 12")["confidence"] == recon.STRONG
    assert ble({0x034D: b"\x01"})["confidence"] == recon.STRONG
    assert ble(uuids=[uuid16(0xfe6b)])["confidence"] == recon.STRONG
    assert ble(uuids=[uuid16(0xfd5a)])["confidence"] == recon.STRONG
    assert ble(uuids=[uuid16(0xfeed)])["confidence"] == recon.STRONG
    assert ble(uuids=[uuid16(0xfe33)])["confidence"] == recon.MEDIUM
    assert ble(name="Flipper Mike")["confidence"] == recon.MEDIUM
    homepod = ble({0x004C: bytes([0x08, 0x07, 1, 2, 3, 4, 0x00, 0x07, 9])})
    assert (homepod["category"], homepod["confidence"]) == ("listener", recon.STRONG)
    for ssid in ("AB3-X1234", "AXON-1234", "ab4-77"):
        found = recon.classify_wifi("AA:BB:CC:00:00:01", ssid)
        assert (found["category"], found["confidence"]) == ("axon", recon.STRONG), ssid
    assert recon.classify_wifi("AA:BB:CC:00:00:01", "Pineapple_1A2B")["confidence"] == recon.MEDIUM
    assert recon.classify_wifi("AA:BB:CC:00:00:01", "pwned by me")["confidence"] == recon.MEDIUM
    assert recon.classify_wifi("AA:BB:CC:00:00:01", "Flock Camera")["confidence"] == recon.MEDIUM


def test_kept_lower_on_purpose():
    # A Bluetooth name of Axon alone, or an FS- name, is easily made up, and an FS- name without the Flock module
    # was heard on real drives; a network named just Flock was not a camera. An AirTag with its owner is not
    # following anyone.
    assert ble(name="Axon Speaker")["confidence"] == recon.LOW
    assert ble(name="FS-1A2B3C")["confidence"] == recon.LOW
    assert recon.classify_wifi("3C:DC:75:00:00:08", "Flock")["confidence"] == recon.LOW
    assert ble({0x004C: bytes([0x12, 0x02, 0x24, 0x01])})["confidence"] == recon.LOW
    # A Bluetooth address on its own is not the radio a Wi-Fi prefix names.
    assert ble(name="AB3-X1234")["confidence"] == recon.LOW


def test_an_evil_twin_is_high(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["eviltwin"])
    for _ in range(4):
        w.offer_wifi([wifi("10:00:00:00:00:01", "Cafe"), wifi("20:00:00:00:00:02", "Cafe", security="OPEN")])
        w.drain()
        clock.advance(4)
    assert [(a["category"], a["confidence"]) for a in w.alert_list()] == [("eviltwin", recon.STRONG)]


def on_air(frame, **kw):
    """A frame as the worker gets it from the radio helper: a view into the relayed batch, not bytes."""
    return memoryview(on_air_bytes(frame, **kw))


def data(to, sender):
    return header(0x08, to, sender, to) + bytes(8)


def test_deep_scan_hears_a_camera_that_is_a_wifi_client_every_two_seconds():
    worker = monitor.Worker()
    out = worker.feed(on_air(probe("08:ED:ED:00:00:01", b"")), 0.0)
    assert [(kind, event["rule"], event["address"]) for kind, event in out] == \
        [("frame", "client", "08:ED:ED:00:00:01")]
    assert worker.feed(on_air(probe("08:ED:ED:00:00:01", b"")), 1.5) == []
    assert worker.feed(on_air(probe("08:ED:ED:00:00:01", b"")), 2.5)[0][1]["rule"] == "client"
    both = worker.feed(on_air(data("2C:AA:8E:00:00:02", "C0:56:E3:00:00:03")), 70.0)
    assert sorted(event["address"] for _, event in both) == ["2C:AA:8E:00:00:02", "C0:56:E3:00:00:03"]
    # Random, local and group addresses, and makers nobody watches, are not looked up.
    for sender in ("0A:ED:ED:00:00:01", "11:22:33:44:55:66"):
        assert worker.feed(on_air(probe(sender, b"")), 200.0) == []
    assert worker.feed(on_air(data("09:ED:ED:00:00:01", "11:22:33:44:55:66")), 200.0) == []
    # A beacon is an access point, which the managed scans already look up.
    assert all(event["rule"] != "client" for _, event in
               worker.feed(on_air(header(0x80, "FF:FF:FF:FF:FF:FF", "08:ED:ED:00:00:09", "08:ED:ED:00:00:09")
                                  + bytes(12)), 300.0))


def test_a_client_camera_reaches_drive_alerts_by_its_address(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["camera"])
    event = {"rule": "client", "address": "08:ED:ED:00:00:01", "rssi": -60, "channel": 6, "frequency": 2437,
             "frame": b"", "hopping": False}
    for _ in range(2):
        w.offer_frames([event])
        w.drain()
        clock.advance(2)
    assert [(a["category"], a["address"]) for a in w.alert_list()] == [("camera", "08:ED:ED:00:00:01")]
    unknown = dict(event, address="11:22:33:44:55:66")
    w.offer_frames([unknown])
    w.drain()
    assert len(w.alert_list()) == 1


def test_a_pwnagotchi_beacon_goes_on_and_is_strong():
    payload = b'{"name":"crabby","pwnd_tot":12,"pwnd_run":2}'
    body = bytes(12) + bytes((0, 0)) + bytes((222, len(payload))) + payload
    frame = header(0x80, "FF:FF:FF:FF:FF:FF", "DE:AD:BE:EF:DE:AD", "DE:AD:BE:EF:DE:AD") + body
    out = monitor.Worker().feed(on_air(frame), 0.0)
    events = [event for kind, event in out if kind == "frame"]
    assert [event["rule"] for event in events] == ["pwnagotchi"]
    found = recon.classify_wifi("DE:AD:BE:EF:DE:AD", frame=events[0]["frame"])
    assert (found["category"], found["confidence"]) == ("hacker", recon.STRONG)
    other = header(0x80, "FF:FF:FF:FF:FF:FF", "12:34:56:78:9A:BC", "12:34:56:78:9A:BC") + body
    assert recon.classify_wifi("12:34:56:78:9A:BC", frame=other)["confidence"] == recon.STRONG
