import bisect
import csv
from functools import reduce
import io
from operator import xor
import sys
import threading
import types

import pytest

from quartermaster.logbook import gnss, wigle
from quartermaster.logbook.gnss import GPS, nmea_fix
from quartermaster.logbook.tracker import BLE, BT, WIFI, Ends, Tracker
from quartermaster.radio import ble
from quartermaster.radio.wifi import parse_iw_scan
from quartermaster.system import hardware
from quartermaster.system.power import Rails
from tests.fakes import Clock

SCAN = """BSS aa:bb:cc:dd:ee:01(on wlan1)
\tlast seen: 120 ms ago
\tfreq: 2437.0
\tcapability: ESS Privacy ShortSlotTime (0x0411)
\tsignal: -61.00 dBm
\tSSID: Black Pearl, "Guest"
\tDS Parameter set: channel 6
\tRSN:\t * Version: 1
\t\t * Group cipher: CCMP
\t\t * Pairwise ciphers: CCMP
\t\t * Authentication suites: PSK SAE
\t\t * Capabilities: 16-PTKSA-RC 1-GTKSA-RC MFP-capable (0x008c)
\tWPS:\t * Version: 1.0
BSS aa:bb:cc:dd:ee:02(on wlan1)
\tlast seen: 90000 ms ago
\tfreq: 5180
\tcapability: ESS (0x0001)
\tsignal: -80.00 dBm
\tSSID: \\x00\\x00\\x00
BSS aa:bb:cc:dd:ee:03(on wlan1)
\tlast seen: 10 ms ago
\tfreq: 6135
\tcapability: ESS Privacy (0x0011)
\tsignal: -70.00 dBm
\tSSID: caf\\xc3\\xa9
\tRSN:\t * Version: 1
\t\t * Group cipher: CCMP
\t\t * Pairwise ciphers: CCMP
\t\t * Authentication suites: IEEE 802.1X
\tWPA:\t * Version: 1
\t\t * Group cipher: TKIP
\t\t * Pairwise ciphers: TKIP
\t\t * Authentication suites: PSK
"""

PHY = """Wiphy phy1
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (20.0 dBm)
\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (20.0 dBm)
\tBand 4:
\t\tFrequencies:
\t\t\t* 5955.0 MHz [1] (disabled)
\t\t\t* 6115.0 MHz [33] (12.0 dBm) (no IR)
\tSupported interface modes:
\t\t * managed
\t\t * monitor
\tsoftware interface modes (can always be added):
"""

FIX = {"valid": True, "latitude": 25.1234567, "longitude": -77.7654321, "altMSL": 101.26, "hdop": 0.9,
       "age_seconds": 0.4}
NOW = 1795000000


def test_iw_scan_capabilities_and_bands():
    a, b, c = parse_iw_scan(SCAN)
    assert a["ssid"] == 'Black Pearl, "Guest"' and a["channel"] == 6 and a["band"] == "2.4"
    assert a["capabilities"] == "[WPA2-PSK-CCMP][RSN-SAE-CCMP][WPS][ESS]" and a["security"] == "WPA2/3"
    assert b["hidden"] and b["ssid"] == "" and b["capabilities"] == "[ESS]" and b["channel"] == 36
    assert c["ssid"] == "café" and c["band"] == "6" and c["channel"] == 37
    assert c["capabilities"] == "[WPA-PSK-TKIP][WPA2-EAP-CCMP][ESS]"


def test_the_lines_about_rates_and_antennas_change_nothing_that_is_read():
    """An access point prints far more lines about its rates and antennas than about itself, and they are skipped
    unread. What is read must not depend on them."""
    extra = ["\tSupported rates: 6.0* 9.0 12.0* 18.0 24.0* 36.0 48.0 54.0 ", "\tHT capabilities:",
             "\t\tCapabilities: 0x9ef", "\t\t\tRX LDPC", "\t\t\tSM Power Save disabled", "\tHT operation:",
             "\t\t * secondary channel offset: above", "\t\t * Pairwise ciphers: TKIP", "\t\t * RIFS: 0",
             "\tBSS Load:", "\t\t * station count: 3", "\tWMM:\t * Parameter version 1", "\t\t * u-APSD",
             "freq: 2412", "signal: -1.00 dBm", "SSID: other", "capability: IBSS", "", "\t", " ", "\tsignalling: 5",
             "\tFreq: 5180", "\t\t\tfrequency: 2412", "\tRSNX: 1", "\tlast seen 5 ms ago"]
    padded = []
    for line in SCAN.split("\n"):
        padded.append(line)
        if line and not line.startswith(("\tRSN:", "\tWPA:", "\t\t")):
            padded.extend(extra)
    assert padded.count("\t\t\tRX LDPC") == 20 and parse_iw_scan("\n".join(padded)) == parse_iw_scan(SCAN)
    odd = parse_iw_scan("BSS aa:bb:cc:dd:ee:09(on wlan1)\n\t\xa0freq: 5180\n  signal: -50.00 dBm\n\t\x0cSSID: x\n"
                        "\t\x1fRSN:\t * Version: 1\n \t * Pairwise ciphers: GCMP-256\n\t\t * Authentication suites: SAE\n"
                        "\t\t\tRX LDPC\n\t\t * Pairwise ciphers: TKIP\n\xa0freq: 2412\n")
    assert len(odd) == 1 and (odd[0]["frequency"], odd[0]["rssi"], odd[0]["ssid"]) == (5180, -50.0, "x")
    assert odd[0]["capabilities"] == "[RSN-SAE-GCMP-256][ESS]"


def test_phy_bands():
    info = hardware.parse_iw_phy(PHY)
    assert info == {"bands": ["2.4", "5", "6"], "monitor": True, "freqs": [2412, 5180, 6115]}
    assert hardware.band_label(info["bands"]) == "tri-band"


def test_tracker_dedup_strongest_weakest():
    t = Tracker(relog_seconds=30, relog_meters=25, rssi_step=4)
    fix = dict(FIX)
    d, new, why = t.observe(WIFI, "AA", -70, NOW, fix, name="x", band="5", security="WPA2")
    assert new and why == "new"
    assert t.observe(WIFI, "AA", -69, NOW + 1, fix)[1:] == (False, None)
    assert t.observe(WIFI, "AA", -50, NOW + 2, fix)[2] == "stronger"
    far = dict(fix, latitude=25.1244567)
    assert t.observe(WIFI, "AA", -90, NOW + 3, far, name="")[2] == "weaker"
    assert t.observe(WIFI, "AA", -80, NOW + 40, fix)[2] == "moved"
    assert d.best[0] == -50 and d.worst[0] == -90 and d.worst[1] == far["latitude"] and d.name == "x"
    assert d.sightings == 5 and d.rows == 4
    assert t.summary()["wifi"] == 1 and t.summary()["bands"]["5"] == 1
    assert t.observe(WIFI, "BB", -60, NOW, {"valid": False})[2] is None


def test_slow_signal_changes_still_log_both_extremes():
    t = Tracker(relog_seconds=30, relog_meters=25, rssi_step=4)
    logged = []
    for i, rssi in enumerate(list(range(-80, -49)) + list(range(-51, -96, -1))):
        d, _, why = t.observe(WIFI, "AA", rssi, NOW + i, dict(FIX))
        if why:
            logged.append(rssi)
    assert logged[:4] == [-80, -76, -72, -68] and -52 in logged and -84 in logged
    assert d.best[0] == -50 and d.worst[0] == -95
    # Whatever the steps skipped is handed out exactly once, to be written at the end.
    extremes = [(point[0], point[3]) for _, point in t.take_extremes()]
    assert extremes == [(-50, NOW + 30), (-95, NOW + 75)]
    assert t.take_extremes() == []
    assert max(logged + [-50]) == d.best[0] and min(logged + [-95]) == d.worst[0]


class Walked(dict):
    """The devices of a tracker, counting how many a walk from the newest end looks at."""

    looked = 0

    def values(self):
        devices = self

        class Values:
            def __iter__(self):
                return iter(dict.values(devices))

            def __reversed__(self):
                for device in reversed(dict.values(devices)):
                    devices.looked += 1
                    yield device
        return Values()


def test_recent_devices_of_a_rare_or_missing_kind_are_found_without_walking_every_device():
    tracker = Tracker()
    rare = {5: BLE, 6: BT, 1500: BLE, 2990: BLE}
    for i in range(3000):
        tracker.observe(rare.get(i, WIFI), "AA:BB:CC:00:%02X:%02X" % (i >> 8, i & 255), -60, NOW + i // 4, FIX)
    assert sorted(d.kind for d in tracker.forget(2000, NOW + 2)) == [BLE, BT] + [WIFI] * 10

    def walked_all(limit, kinds):
        found = [d for d in tracker.found() if kinds is None or d.kind in kinds]
        return sorted(found, key=lambda d: (-d.last_seen, d.order))[:limit]
    tracker.devices = Walked(tracker.devices)
    for limit in (1, 2, 3, 4, 50):
        for kinds in (None, (WIFI,), (BLE, BT), (BLE,), (BT,)):
            assert tracker.recent(limit, kinds) == walked_all(limit, kinds), (limit, kinds)
    tracker.devices.looked = 0
    assert [d.mac for d in tracker.recent(50, (BLE, BT))] == ["AA:BB:CC:00:0B:AE", "AA:BB:CC:00:05:DC"]
    assert tracker.devices.looked == 1500
    tracker.devices.looked = 0
    assert tracker.recent(50, (BT,)) == [] and tracker.devices.looked == 0
    tracker.observe(BT, "AA:BB:CC:00:00:06", -60, NOW + 900, FIX)
    assert [d.mac for d in tracker.recent(50, (BT,))] == ["AA:BB:CC:00:00:06"] and tracker.devices.looked == 1


def test_extremes_wait_until_a_device_is_left_behind():
    t = Tracker(rssi_step=4)
    t.observe(WIFI, "AA", -70, NOW, dict(FIX))
    t.observe(WIFI, "AA", -68, NOW + 1, dict(FIX))
    t.observe(WIFI, "BB", -70, NOW + 100, dict(FIX))
    t.observe(WIFI, "BB", -73, NOW + 101, dict(FIX))
    assert [(d.mac, p[0]) for d, p in t.take_extremes(idle_before=NOW + 50)] == [("AA", -68)]
    assert [(d.mac, p[0]) for d, p in t.take_extremes()] == [("BB", -73)]


def test_recent_devices_come_newest_first_however_many_there_are():
    tracker = Tracker()
    macs = ["AA:BB:CC:00:%02X:%02X" % (i >> 8, i & 255) for i in range(1000)]
    for i, mac in enumerate(macs):
        tracker.observe(WIFI if i % 2 else BLE, mac, -60, NOW + i // 10, FIX)
    tracker.observe(WIFI, macs[3], -50, NOW + 500, FIX)
    assert [d.mac for d in tracker.recent(3)] == [macs[3], macs[990], macs[991]]
    assert [d.mac for d in tracker.recent(2, (BLE,))] == [macs[990], macs[992]]
    assert tracker.recent(0) == [] and tracker.recent(0, (BLE,)) == []
    assert [d.mac for d in tracker.found()] == macs
    assert tracker.forget(2000, NOW + 600) == [] and len(tracker.forget(900, NOW + 50)) == 280
    assert tracker.summary()["wifi"] == 500 and macs[3] in [d.mac for d in tracker.found()]


def test_ignored_devices_are_counted_but_never_logged():
    t = Tracker()
    d, new, why = t.observe(WIFI, "AA", -60, NOW, dict(FIX), name="Home", ignored=True)
    assert new and why is None and d.best is None and t.summary()["wifi"] == 1
    assert t.take_extremes() == []


def test_wigle_file_is_spec_exact(tmp_path):
    path = tmp_path / wigle.log_filename(NOW)
    w = wigle.WigleWriter(path, "13")
    net = parse_iw_scan(SCAN)[0]
    dev = {"mac": net["bssid"], "name": net["ssid"], "capabilities": net["capabilities"],
           "channel": net["channel"], "frequency": net["frequency"]}
    assert w.write("WIFI", dev, -61.0, FIX, NOW)
    assert w.write("BLE", {"mac": "11:22:33:44:55:66", "name": "bad\nname", "mfgr": 76}, -88, FIX, NOW)
    assert not w.write("WIFI", dev, -61, {"valid": False}, NOW)            # no fix
    assert not w.write("WIFI", dev, -61, FIX, 1000)                         # clock not set
    assert not w.write("WIFI", dev, -61, dict(FIX, latitude=0.0, longitude=0.0), NOW)
    w.close()
    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[0].startswith("WigleWifi-1.6,appRelease=Quartermaster ") and "device=Quartermaster" in lines[0]
    assert lines[1] == ",".join(wigle.COLUMNS)
    rows = list(csv.reader(io.StringIO("\n".join(lines[2:]))))
    assert rows[0] == ["aa:bb:cc:dd:ee:01", 'Black Pearl, "Guest"', "[WPA2-PSK-CCMP][RSN-SAE-CCMP][WPS][ESS]",
                       "2026-11-18 11:06:40", "6", "2437", "-61", "25.1234567", "-77.7654321", "101.3", "4.5",
                       "", "", "WIFI"]
    assert rows[1][1] == "bad name" and rows[1][12] == "76" and rows[1][13] == "BLE"
    assert len(rows) == 2 and all(len(r) == 14 for r in rows) and path.name.startswith("quartermaster_")


def test_gps_keeps_fix_and_hdop():
    gga = b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n"
    report = nmea_fix(gga)
    gps = GPS()
    gps.update(report, now=100)
    snap = gps.snapshot(now=101)
    assert snap["valid"] and snap["hdop"] == 0.9 and round(snap["latitude"], 3) == 48.117
    assert not gps.snapshot(now=200)["valid"]


def test_gps_remembers_the_time_it_told_after_the_fix_is_lost():
    gps = GPS()
    assert gps.told() is None
    gps.update({"class": "TPV", "mode": 3, "lat": 25.07, "lon": -77.34}, now=90)
    assert gps.told() is None and gps.snapshot(now=91)["valid"]
    gps.update({"class": "TPV", "mode": 3, "lat": 25.07, "lon": -77.34, "time": "2026-03-04T05:06:07.000Z"}, now=100)
    assert gps.snapshot(now=101)["utc"] == "2026-03-04T05:06:07.000Z"
    gps.update({"class": "TPV", "mode": 1, "time": "2026-03-04T05:06:09.000Z"}, now=102)
    assert "utc" not in gps.snapshot(now=103) and "utc" not in gps.snapshot(now=5000)
    assert gps.told() == ("2026-03-04T05:06:07.000Z", 100)
    gps.update({"class": "TPV", "mode": 2, "lat": 25.08, "lon": -77.35, "time": "2026-03-04T06:00:00.000Z"}, now=3333)
    assert gps.told() == ("2026-03-04T06:00:00.000Z", 3333)


def nmea(body):
    return b"$%s*%02X\r\n" % (body.encode(), reduce(xor, body.encode(), 0))


def rmc(hms, date="291126", lat="2504.68300"):
    return nmea_fix(nmea("GNRMC,%s.00,A,%s,N,07720.58720,W,38.88,0.0,%s,,,A" % (hms, lat, date)))


def gga(hms, alt="12.5", lat="2504.68300"):
    return nmea_fix(nmea("GNGGA,%s.00,%s,N,07720.58720,W,1,12,0.79,%s,M,-28.1,M,," % (hms, lat, alt)))


def test_a_gga_after_the_rmc_keeps_the_speed_of_that_same_second_only():
    gps = GPS()
    gps.update(rmc("210000"), now=100.1)
    gps.update(gga("210000"), now=100.2)
    assert round(gps.snapshot(now=100.3)["speed"], 1) == 20.0
    gps.update(gga("210001"), now=101.2)
    assert "speed" not in gps.snapshot(now=101.3)
    gps.update(rmc("210005"), now=105.1)
    gps.update(gga("210005"), now=107.0)
    assert "speed" not in gps.snapshot(now=107.1)


def test_a_beidou_only_receiver_gives_a_fix():
    for talker in ("BD", "GB", "GN", "GP"):
        report = nmea_fix(nmea("%sRMC,210000.00,A,2504.683,N,07720.5872,W,1.0,0.0,291126,,,A" % talker))
        assert report and report["mode"] == 2 and round(report["lat"], 2) == 25.08
    assert nmea_fix(nmea("BDGSV,1,1,00")) is None
    assert nmea_fix(nmea("XXRMC,210000.00,A,2504.683,N,07720.5872,W,1.0,0.0,291126,,,A")) is None


NO_RMC_FIX = nmea_fix(nmea("GNRMC,205959.00,V,,,,,,,,,,N"))


def test_a_fix_split_over_rmc_and_gga_keeps_the_gps_time_and_height_in_either_order():
    gps = GPS()
    gps.update(rmc("210000"), now=100.1)
    gps.update(gga("210000"), now=100.2)
    snap = gps.snapshot(now=100.5)
    assert (snap["utc"], snap["altMSL"], snap["hdop"], snap["satellites"]) == ("2026-11-29T21:00:00+00:00", 12.5, 0.79,
                                                                              12)
    assert round(snap["speed"], 1) == 20.0
    gps.update(gga("210001", alt="13.5"), now=101.1)
    assert gps.snapshot(now=101.2)["utc"] == "2026-11-29T21:00:01+00:00"
    gps.update(rmc("210001"), now=101.8)
    snap = gps.snapshot(now=101.9)
    assert (snap["utc"], snap["altMSL"], round(snap["speed"], 1)) == ("2026-11-29T21:00:01+00:00", 13.5, 20.0)
    gps.update(rmc("235959"), now=200.8)
    gps.update(gga("000000"), now=201.1)
    assert gps.snapshot(now=201.2)["utc"] == "2026-11-30T00:00:00+00:00"
    gps.update(gga("000001", alt=""), now=202.1)
    gps.update(rmc("000001", "301126"), now=202.2)
    assert "altMSL" not in gps.snapshot(now=202.3)
    gps.update(gga("000002"), now=202.9)
    gps.update(rmc("000003", "301126"), now=204.5)
    assert "altMSL" not in gps.snapshot(now=204.6)
    fresh = GPS()
    fresh.update(gga("210000"), now=100.0)
    assert "utc" not in fresh.snapshot(now=100.1) and fresh.snapshot(now=100.1)["altMSL"] == 12.5


def test_a_gga_long_after_the_last_dated_fix_still_gets_its_date():
    gps = GPS()
    gps.update(rmc("235000"), now=100.0)
    gps.update(gga("001000"), now=1300.0)
    assert gps.snapshot(now=1300.5)["utc"] == "2026-11-30T00:10:00+00:00"
    gps.update(gga("235000"), now=86500.0)
    assert gps.snapshot(now=86500.5)["utc"] == "2026-11-30T23:50:00+00:00"
    assert gps.told() == ("2026-11-30T23:50:00+00:00", 86500.0)


def test_the_first_fix_of_a_receiver_that_sends_gga_before_rmc_waits_for_its_date():
    gps = GPS()
    gps.update(NO_RMC_FIX, now=99.8)
    gps.update(gga("210000"), now=100.1)
    assert not gps.snapshot(now=100.2)["valid"]
    gps.update(rmc("210000"), now=100.8)
    snap = gps.snapshot(now=100.9)
    assert snap["valid"] and (snap["utc"], snap["altMSL"]) == ("2026-11-29T21:00:00+00:00", 12.5)
    gps.update(gga("210001"), now=101.1)
    assert gps.snapshot(now=101.2)["utc"] == "2026-11-29T21:00:01+00:00"
    stuck = GPS()
    stuck.update(NO_RMC_FIX, now=99.8)
    stuck.update(gga("210000"), now=100.1)
    stuck.update(NO_RMC_FIX, now=100.8)
    stuck.update(gga("210001"), now=101.1)
    assert not stuck.snapshot(now=101.2)["valid"]
    stuck.update(gga("210002"), now=102.1)
    assert stuck.snapshot(now=102.2)["valid"] and "utc" not in stuck.snapshot(now=102.2)


def test_gpsd_reports_are_taken_as_they_come():
    gps = GPS()
    gps.update({"class": "TPV", "mode": 3, "lat": 25.07, "lon": -77.34, "time": "2026-11-29T21:00:00.000Z",
                "altMSL": 12.5, "speed": 20.0}, now=100)
    gps.update({"class": "TPV", "mode": 2, "lat": 25.07, "lon": -77.34}, now=100.5)
    snap = gps.snapshot(now=100.6)
    assert snap["valid"] and not {"utc", "altMSL", "speed"} & snap.keys()


def test_gps_candidates_orders_usb_first(tmp_path):
    tty, dev = tmp_path / "tty", tmp_path / "dev"
    usb = tmp_path / "usb1"
    (usb / "1-1:1.0").mkdir(parents=True)
    (usb / "idVendor").write_text("1a86\n")
    (usb / "idProduct").write_text("7523\n")
    (tty / "ttyUSB0").mkdir(parents=True)
    (tty / "ttyUSB0" / "device").symlink_to(usb / "1-1:1.0")
    dev.mkdir()
    (dev / "ttyS0").write_text("")
    found = hardware.gps_candidates(tty, dev)
    assert [c["kind"] for c in found] == ["usb", "uart"] and found[0]["label"] == "CH340 USB GPS"
    assert found[1]["path"] == str(dev / "ttyS0")


def test_gps_candidates_never_include_the_bluetooth_uart(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "ttyS0").write_text("")
    (dev / "ttyAMA0").write_text("")
    (dev / "serial0").symlink_to(dev / "ttyAMA0")
    (dev / "serial1").symlink_to(dev / "ttyS0")
    assert [c["path"] for c in hardware.gps_candidates(tmp_path / "tty", dev)] == [str(dev / "ttyAMA0")]
    (dev / "serial0").unlink()
    assert hardware.gps_candidates(tmp_path / "tty", dev) == []


def test_rails_power_a_uart_gps_and_are_put_back(tmp_path):
    cap, grove, missing = tmp_path / "cap", tmp_path / "grove", tmp_path / "missing"
    cap.write_text("0\n")
    grove.write_text("1\n")
    rails = Rails([cap, grove, missing])
    assert rails.on() and not rails.on()
    assert cap.read_text() == "1" and grove.read_text() == "1\n"
    rails.restore()
    assert cap.read_text() == "0" and grove.read_text() == "1\n"


def test_the_top_5v_stays_on_while_the_top_port_is_a_usb_port(tmp_path):
    from quartermaster.system import power
    top, switch = tmp_path / "top", tmp_path / "usb"
    top.write_text("0\n")
    switch.write_text("255\n")
    rails = Rails([top], keep=lambda path: power.top_usb_keeps(path, switch) or True)
    assert rails.on() and top.read_text() == "1"
    rails.restore()
    assert top.read_text() == "1"                        # a USB board on the top port runs on it
    switch.write_text("0\n")
    assert not power.top_usb_keeps(power.RAILS[0], switch) and power.top_usb_keeps(power.RAILS[0], top)
    assert not power.top_usb_keeps(power.RAILS[1], top)
    plain = Rails([top], keep=lambda path: False)
    top.write_text("0\n")
    plain.on()
    plain.restore()
    assert top.read_text() == "0"


def test_gps_powers_rails_only_for_a_port_that_is_not_usb(tmp_path, monkeypatch):
    rail = tmp_path / "rail"
    rail.write_text("0")
    opened = []

    class Port:
        def __init__(self, path, baud, **_):
            opened.append((path, rail.read_text()))
            raise OSError("no such port")
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=Port))
    monkeypatch.setattr(gnss, "WAKE_SECONDS", 0)
    stopped = threading.Event()
    gps = GPS("auto", candidates=lambda: [{"path": "/dev/ttyUSB0"}, {"path": "/dev/ttyS0"}], rails=Rails([rail]))
    gps._serial(stopped)
    assert opened == [("/dev/ttyUSB0", "0"), ("/dev/ttyS0", "1")]
    gps.power = False
    stopped.set()
    gps.run(stopped)
    assert rail.read_text() == "0"
    gps._serial(threading.Event())
    assert rail.read_text() == "0"


def test_managed_sweep_waits_for_results(monkeypatch):
    from quartermaster.radio import wifi
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    now = [0.0]
    calls = []

    class Result:
        def __init__(self, code=0, out="", err=""):
            self.returncode, self.stdout, self.stderr = code, out, err

    def runner(args, **_):
        calls.append(list(args))
        if args[:1] == ["iw"] and args[-1] == "scan":
            return Result(255, "", "command failed: Operation not permitted (-1)")
        if args[0] == "nmcli":
            return Result()
        dumps = sum(1 for c in calls if c[-1] == "dump")
        # first poll: only stale cache; later polls: the fresh sweep
        return Result(0, (SCAN.replace("120 ms ago", "60000 ms ago").replace("10 ms ago", "70000 ms ago")
                          if dumps == 1 else SCAN).encode())

    scanner = wifi.AdapterScanner({"interface": "wlan1"}, runner=runner, clock=lambda: now[0])
    scanner.sleep = lambda s: now.__setitem__(0, now[0] + s)
    found = scanner.scan()
    assert [n["bssid"][-2:] for n in found] == ["01", "03"]      # the 90 s old entry is dropped
    assert [n["lag"] for n in found] == [0.12, 0.01]
    assert scanner.method == "nm+iw" and scanner.direct is False
    scanner.scan()
    assert sum(1 for c in calls if c[-1] == "scan") == 1          # direct trigger is not retried


def test_a_sweep_reads_the_whole_dump_once_and_counts_fresh_networks_by_their_last_seen_lines(monkeypatch):
    from quartermaster.radio import wifi
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    now, dumps, parsed = [0.0], [], []
    stale = SCAN.replace("120 ms ago", "60000 ms ago").replace("10 ms ago", "70000 ms ago")

    class Result:
        def __init__(self, code=0, out="", err=""):
            self.returncode, self.stdout, self.stderr = code, out, err

    def runner(args, **_):
        if args[:1] == ["iw"] and args[-1] == "scan":
            return Result(255, "", "command failed: Operation not permitted (-1)")
        if args[-1] != "dump":
            return Result()
        dumps.append(stale if not dumps else SCAN)
        return Result(0, dumps[-1].encode())

    parse = wifi.parse_iw_scan
    monkeypatch.setattr(wifi, "parse_iw_scan", lambda text: parsed.append(text) or parse(text))
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, runner=runner, clock=lambda: now[0])
    scanner.sleep = lambda s: now.__setitem__(0, now[0] + s)
    found = scanner.scan()
    assert [n["bssid"][-2:] for n in found] == ["01", "03"] and len(dumps) == 3 and len(parsed) == 1
    assert "ee:01(" in parsed[0] and "ee:03(" in parsed[0] and "ee:02(" not in parsed[0], "an old one is left unread"


def test_stopping_the_fleet_ends_the_sweep_in_progress_and_keeps_the_sweeps_already_heard(monkeypatch):
    import time
    from quartermaster.radio import wifi
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    dumps, sweeping = [], threading.Event()

    class Result:
        def __init__(self, code=0, out="", err=""):
            self.returncode, self.stdout, self.stderr = code, out, err

    def runner(args, **_):
        if args[:1] == ["iw"] and args[-1] == "scan":
            return Result(255, "", "command failed: Operation not permitted (-1)")
        if args[-1] != "dump":
            return Result()
        dumps.append(args)
        if len(dumps) > 2:
            sweeping.set()
        return Result(0, (SCAN if len(dumps) <= 2 else "").encode())

    class Scanner(wifi.AdapterScanner):
        def __init__(self, adapter):
            super().__init__(adapter, runner=runner)
            self.poll_seconds, self.sweep_timeout = 0.05, 5.0

    handed = []
    fleet = wifi.WifiFleet([{"interface": "wlan1"}], lambda found, adapter: handed.append(found), scanner=Scanner)
    fleet.start()
    assert sweeping.wait(3)
    began = time.monotonic()
    fleet.stop()
    assert time.monotonic() - began < 0.5
    assert [[n["bssid"][-2:] for n in found] for found in handed] == [["01", "03"]]


def test_closest_and_furthest_are_the_strongest_and_the_weakest_sighting_that_can_be_trusted():
    def ends(*points):
        found = Ends()
        for rssi, accuracy, time in points:
            found.add((rssi, 0, 0, time, None, accuracy))
        return [(p[0], p[5], p[3]) for p in found.chosen()]
    assert ends() == [] and ends((-60, 4.5, 1)) == [(-60, 4.5, 1)]
    assert ends((-60, 4.5, 1), (-80, 4.5, 2), (-70, 4.5, 3)) == [(-60, 4.5, 1), (-80, 4.5, 2)]
    assert ends((-60, 4.5, 1), (-93, 4.5, 2), (-92, 25, 3), (-85, 25.5, 4)) == [(-60, 4.5, 1), (-92, 25, 3)]
    assert ends((-60, 4.5, 1), (-95, 4.5, 2), (-80, 30, 3)) == [(-60, 4.5, 1)]
    assert ends((-60, 4.5, 1), (-80, "", 2), (-70, 15, 3)) == [(-60, 4.5, 1), (-70, 15, 3)]
    assert ends((-60, "", 1), (-80, "", 2), (-70, 15, 3)) == [(-60, "", 1), (-80, "", 2)]
    assert ends((-60, 15, 1), (-60, 4.5, 2), (-60, 4.5, 3)) == [(-60, 4.5, 2)]
    assert ends((-60, 4.5, 1), (-80, 15, 2), (-80, 4.5, 3), (-80, 4.5, 4)) == [(-60, 4.5, 1), (-80, 4.5, 3)]
    assert ends((-60, 30, 1), (-60, 4.5, 2)) == [(-60, 4.5, 2)]
    assert ends((-60, 30, 1), (-70, 30, 2)) == [(-60, 30, 1)]


def test_with_extremes_each_device_hands_out_its_closest_and_furthest_sighting_once():
    t = Tracker(relog_seconds=30, relog_meters=25, rssi_step=4, accuracy=wigle.accuracy_m, extremes=True)
    handed = []
    for i, rssi in enumerate([-70, -69, -50, -51, -95, -90, -80]):
        d, _, why = t.observe(WIFI, "AA", rssi, NOW + i, dict(FIX, latitude=25 + i / 1000))
        if why:
            handed.append((why, rssi))
    assert handed == [("new", -70), ("stronger", -50), ("weaker", -90)]
    assert t.observe(WIFI, "AA", -80, NOW + 40, dict(FIX, latitude=25.1))[2] is None
    assert (d.logged_best, d.logged_worst, t.kept) == (-50, -90, 2) and t.take_extremes() == []
    assert t.observe(WIFI, "AA", -91, NOW + 50, dict(FIX))[2] is None and t.forget(0, NOW + 100) == []
    assert [(p[0], p[3]) for _, p in t.take_extremes()] == [(-91, NOW + 50)] and t.take_extremes() == []
    assert not d.fresh and t.observe(WIFI, "AA", -70, NOW + 51, dict(FIX))[2] is None and not d.fresh
    assert t.log_rows(d) == 2 and t.kept == 2 and d.rows == 0
    t.new_part({(WIFI, "aa"): 2})
    assert t.kept == 0 and d.rows == 2 and t.log_rows(d) == 2
    assert t.observe(WIFI, "AA", -45, NOW + 60, dict(FIX))[2] == "stronger" and t.kept == 1 and t.log_rows(d) == 3
    t.observe(WIFI, "BB", -60, NOW, dict(FIX))
    t.observe(WIFI, "BB", -62, NOW + 1, dict(FIX))
    assert [d.mac for d in t.forget(0, NOW + 100)] == ["AA"]
    assert [(d.mac, p[0]) for d, p in t.take_extremes()] == [("BB", -62)]
    assert [d.mac for d in t.forget(0, NOW + 100)] == ["BB"] and t.kept == 3
    t.new_part({})
    assert t.kept == 0 and t.log_rows(d) == 2


def test_with_extremes_handing_out_the_ends_looks_only_at_devices_whose_ends_changed():
    t = Tracker(relog_seconds=30, relog_meters=25, rssi_step=4, accuracy=wigle.accuracy_m, extremes=True)
    for i in range(50):
        t.observe(WIFI, "%02X" % i, -60, NOW, dict(FIX))
    t.take_extremes()
    t.observe(WIFI, "07", -58, NOW + 1, dict(FIX))

    class Unwalked(dict):
        def values(self):
            raise AssertionError("every device was looked at")
    t.devices = Unwalked(t.devices)
    assert [(d.mac, p[0]) for d, p in t.take_extremes()] == [("07", -58)] and t.take_extremes() == []


def test_with_extremes_moving_or_a_sighting_too_weak_to_trust_does_not_hold_back_the_next_row():
    t = Tracker(relog_seconds=30, relog_meters=25, rssi_step=4, accuracy=wigle.accuracy_m, extremes=True)
    why = [t.observe(WIFI, "AA", rssi, NOW + 40 * i, dict(FIX, latitude=25 + i / 100))[2]
           for i, rssi in enumerate([-70, -67, -64, -61, -58])]
    assert why == ["new", None, "stronger", None, "stronger"]
    why = [t.observe(WIFI, "BB", rssi, NOW + i, dict(FIX))[2] for i, rssi in enumerate([-60, -99, -88, -86])]
    assert why == ["new", None, "weaker", None]
    far = dict(FIX, hdop=9)
    heard = [(-60, far), (-90, far), (-62, FIX)]
    why = [t.observe(WIFI, "CC", rssi, NOW + i, fix)[2] for i, (rssi, fix) in enumerate(heard)]
    assert why == ["new", None, "weaker"]


class ChattyPort:
    """A receiver that has a lot waiting, read the way a pyserial port is."""

    def __init__(self, data):
        self.data, self.reads = bytearray(data), []

    @property
    def in_waiting(self):
        return len(self.data)

    def read(self, size=1):
        part = bytes(self.data[:size])
        del self.data[:size]
        self.reads.append(size)
        return part


def test_gps_lines_are_read_in_one_go_not_one_byte_at_a_time():
    gga = b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n"
    gsv = b"$GPGSV,3,1,11,03,03,111,00,04,15,270,00,06,01,010,00,13,06,292,00*74\r\n"
    port = ChattyPort(gsv + gga + gsv + b"$GPRMC,1235")
    lines = gnss.LineReader(port)
    assert [lines.line() for _ in range(3)] == [gsv, gga, gsv]
    assert len(port.reads) == 1                      # everything that was waiting came in one read
    assert lines.line() == b""                       # a part line waits for the rest of it
    port.data += b"19,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A\r\n"
    assert lines.line().startswith(b"$GPRMC,123519,A") and lines.line() == b""


def test_gps_lines_never_grow_past_the_longest_nmea_sentence():
    port = ChattyPort(b"x" * 300 + b"\n")
    lines = gnss.LineReader(port)
    parts = [lines.line() for _ in range(3)]
    assert [len(p) for p in parts] == [gnss.LINE_MAX, gnss.LINE_MAX, 300 - 2 * gnss.LINE_MAX + 1]
    assert nmea_fix(parts[0]) is None


def test_satellite_lists_are_dropped_before_their_checksum_is_worked_out():
    gsv = b"$GPGSV,3,1,11,03,03,111,00,04,15,270,00,06,01,010,00,13,06,292,00*74\r\n"
    assert nmea_fix(gsv) is None
    assert nmea_fix(b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*48\r\n") is None
    assert nmea_fix(b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n") is not None


class Uart:
    """A receiver behind a UART, read the way pyserial reads with a timeout: byte i of data comes at at[i], on a
    clock that moves only while the reader waits for the port or sleeps."""

    def __init__(self, clock, data, at, timeout=0.5):
        self.clock, self.data, self.at, self.timeout = clock, data, at, timeout
        self.taken = self.reads = 0

    def _come(self):
        return bisect.bisect_right(self.at, self.clock.now)

    @property
    def in_waiting(self):
        return self._come() - self.taken

    def read(self, size=1):
        self.reads += 1
        wanted = self.taken + size
        if self._come() < wanted:
            due = self.at[wanted - 1] if wanted <= len(self.at) else float("inf")
            self.clock.now = min(due, self.clock.now + self.timeout)
        part = self.data[self.taken:min(wanted, self._come())]
        self.taken += len(part)
        return part


def uart_clock(monkeypatch):
    clock, slept = Clock(0.0), []

    def sleep(seconds):
        slept.append(seconds)
        clock.advance(seconds)
    monkeypatch.setattr(gnss, "time", types.SimpleNamespace(monotonic=clock, sleep=sleep))
    return clock, slept


GGA = b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n"
RMC = b"$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A\r\n"


def test_a_port_that_trickles_bytes_and_never_ends_a_line_gives_an_empty_line_within_a_second(monkeypatch):
    clock, _ = uart_clock(monkeypatch)
    port = Uart(clock, b"\xa5" * 400, [0.45 * (i + 1) for i in range(400)])
    lines, took = gnss.LineReader(port), []
    for _ in range(20):
        start = clock.now
        assert lines.line() == b""
        took.append(clock.now - start)
    assert max(took) < 1.05


def test_a_port_that_trickles_a_byte_every_30_ms_is_given_a_moment_once_a_call_not_once_a_byte(monkeypatch):
    clock, slept = uart_clock(monkeypatch)
    port = Uart(clock, b"\xa5" * 400, [0.03 * (i + 1) for i in range(400)])
    lines = gnss.LineReader(port)
    assert [lines.line() for _ in range(6)] == [b""] * 6
    assert len(slept) <= 6 and port.reads > 90


def test_a_port_that_trickles_bytes_is_left_for_the_next_speed_and_a_stop_is_seen_within_a_second(tmp_path,
                                                                                                   monkeypatch):
    clock, _ = uart_clock(monkeypatch)
    stopped, opened, stop_at = threading.Event(), [], []

    class Serial(Uart):
        def __init__(self, path, baud, timeout, exclusive):
            opened.append((clock.now, baud))
            super().__init__(clock, b"\xa5" * 1000, [clock.now + 0.45 * (i + 1) for i in range(1000)], timeout)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size=1):
            part = super().read(size)
            if clock.now >= 9 and not stopped.is_set():
                stop_at.append(clock.now)
                stopped.set()
            return part
    gps = GPS("auto", power=False)
    assert not gps._try(types.SimpleNamespace(Serial=Serial), {"path": str(tmp_path / "ttyS9")}, "auto", stopped)
    assert [baud for _, baud in opened] == list(gnss.UART_BAUDS[:3])
    assert max(later - earlier for (earlier, _), (later, _) in zip(opened, opened[1:])) < 4.1
    assert clock.now - stop_at[0] < 1.05


def test_a_serial_gps_pulled_out_or_gone_quiet_leaves_no_source_or_satellites_behind(tmp_path, monkeypatch):
    clock, _ = uart_clock(monkeypatch)
    monkeypatch.setattr(hardware, "_marks", {})
    path, heard = str(tmp_path / "ttyUSB0"), []
    for pulled in (True, False):
        class Serial(Uart):
            def __init__(self, path, baud, timeout, exclusive):
                data = (GGA + RMC) * 3
                super().__init__(clock, data, [clock.now + 0.1 + i / 960 for i in range(len(data))], timeout)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size=1):
                if self.taken == len(self.data) and pulled:
                    heard.append((gps.snapshot(), hardware.port_mark(path)))
                    raise OSError(5, "device reports readiness to read but returned no data")
                return super().read(size)
        gps = GPS("auto", power=False)
        assert gps._try(types.SimpleNamespace(Serial=Serial), {"path": path, "label": "USB GPS"}, "auto",
                        threading.Event()) is not pulled
        snap = gps.snapshot()
        assert (gps.port, snap["source"], hardware.port_mark(path)) == (None, "none", None)
        assert "satellites" not in snap and "hdop" not in snap
    fix, mark = heard[0]
    assert (fix["source"], fix["satellites"], fix["hdop"], mark) == ("USB GPS (%s)" % path, 8, 0.9, "gps")


def test_a_line_cut_off_by_a_silence_does_not_take_the_next_sentence_with_it(monkeypatch):
    clock, _ = uart_clock(monkeypatch)
    cut = b"$GPGSV,3,1,11,03,0"
    port = Uart(clock, cut + GGA, [0.001] * len(cut) + [0.8 + (i + 1) / 960 for i in range(len(GGA))])
    lines = gnss.LineReader(port)
    assert [line for line in (lines.line() for _ in range(4)) if line] == [GGA]


def test_a_9600_baud_receiver_is_read_a_few_bytes_at_a_time_and_each_line_comes_out_at_most_20_ms_late(monkeypatch):
    clock, _ = uart_clock(monkeypatch)
    at = [(i + 1) / 960 for i in range(len(RMC + GGA))]
    port = Uart(clock, RMC + GGA, at)
    lines = gnss.LineReader(port)
    assert lines.line() == RMC and clock.now - at[len(RMC) - 1] <= 0.02
    assert lines.line() == GGA and clock.now - at[-1] <= 0.02
    assert port.reads <= 12


def test_a_receiver_that_sends_whole_lines_is_read_twice_a_line_as_before_and_never_waited_for(monkeypatch):
    clock, slept = uart_clock(monkeypatch)
    burst = [(second + 0.1, RMC) for second in range(3)] + [(second + 0.2, GGA) for second in range(3)]
    burst.sort()
    port = Uart(clock, b"".join(line for _, line in burst), [when for when, line in burst for _ in line])
    lines = gnss.LineReader(port)
    assert [line for line in (lines.line() for _ in range(12)) if line] == [RMC, GGA] * 3
    assert port.reads == 2 * 6 + 6 and slept == []


NO_COUNTRY = PHY.replace("(12.0 dBm) (no IR)", "(disabled)")


def one_radio(tmp_path, monkeypatch):
    """wlan1 on phy4, and an iw that says said[0] about it, for hardware.wifi_adapters() as the app calls it."""
    base = tmp_path / "net" / "wlan1"
    (base / "phy80211").mkdir(parents=True)
    (base / "phy80211" / "name").write_text("phy4\n")
    asked, said = [], [PHY]

    def run(args, **_):
        asked.append(args)
        return types.SimpleNamespace(returncode=0, stdout=said[0])
    monkeypatch.setattr(hardware.subprocess, "run", run)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "/usr/sbin/" + name)
    monkeypatch.setattr(hardware.wifi_adapters, "__defaults__", (tmp_path / "net", run))
    return base, asked, said


def test_the_second_monitor_of_a_biscuit_node_is_not_listed_as_an_adapter(tmp_path, monkeypatch):
    base, _, _ = one_radio(tmp_path, monkeypatch)
    for name in ("qmmon0", "qmack0"):
        (base.parent / name / "phy80211").mkdir(parents=True)
        (base.parent / name / "phy80211" / "name").write_text("phy4\n")
    assert [a["interface"] for a in hardware.wifi_adapters()] == ["qmmon0", "wlan1"]


def test_what_iw_says_about_a_radio_is_kept_a_minute_while_it_stays_plugged_in(tmp_path, monkeypatch, later):
    base, asked, said = one_radio(tmp_path, monkeypatch)
    first = hardware.wifi_adapters()
    first[0]["bands"].append("60")                   # a caller changing its copy changes nothing kept
    second = hardware.wifi_adapters()
    assert len(asked) == 1 and second[0]["bands"] == ["2.4", "5", "6"] and second[0]["monitor"]
    (base / "phy80211" / "name").write_text("phy5\n")    # plugged in again: a new phy, asked again
    assert hardware.wifi_adapters()[0]["bands"] == ["2.4", "5", "6"]
    assert len(asked) == 2
    said[0] = NO_COUNTRY
    later(hardware.PHY_INFO_SECONDS - 1)
    assert hardware.wifi_adapters()[0]["bands"] == ["2.4", "5", "6"] and len(asked) == 2
    later(1)
    assert hardware.wifi_adapters()[0]["bands"] == ["2.4", "5"] and len(asked) == 3
    said[0] = PHY
    hardware.forget_radios()
    assert hardware.wifi_adapters()[0]["bands"] == ["2.4", "5", "6"] and len(asked) == 4
    other = []

    def test_runner(args, **_):
        other.append(args)
        return types.SimpleNamespace(returncode=0, stdout=PHY)
    hardware.wifi_adapters(tmp_path / "net", runner=test_runner)
    hardware.wifi_adapters(tmp_path / "net", runner=test_runner)
    assert len(other) == 2                           # a runner a caller passes in is always asked


def test_a_radio_keeps_what_iw_said_last_while_iw_cannot_answer(tmp_path, monkeypatch, later):
    _, asked, _ = one_radio(tmp_path, monkeypatch)
    assert hardware.wifi_adapters()[0]["bands"] == ["2.4", "5", "6"]
    for answer in (types.SimpleNamespace(returncode=1, stdout=""), hardware.subprocess.TimeoutExpired(["iw"], 5)):
        def run(args, answer=answer, **_):
            asked.append(args)
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(hardware.subprocess, "run", run)
        monkeypatch.setattr(hardware.wifi_adapters, "__defaults__", (tmp_path / "net", run))
        later(hardware.PHY_INFO_SECONDS)
        adapter = hardware.wifi_adapters()[0]
        assert adapter["bands"] == ["2.4", "5", "6"] and adapter["monitor"]
    assert len(asked) == 3


def test_a_signal_switches_the_gps_supplies_off_while_the_app_is_still_closing(tmp_path, monkeypatch):
    import signal
    import time
    from quartermaster import __main__ as entry
    from quartermaster.system import config, faults, power
    from quartermaster.logbook import gnss, wigle
    from quartermaster.ui import app as app_module, display, keys
    rails = [tmp_path / "ext_5v_out", tmp_path / "grove_5v_out"]
    for path in rails:
        path.write_text("0")
    handlers, seen = {}, {}

    class Gps:
        def __init__(self, source, candidates=None, rails=None, power=True):
            self.rails = rails

        def run(self, stopped):
            self.rails.on()
            stopped.wait()
            self.rails.restore("gps")

    class App:
        def __init__(self, *args, **kwargs):
            self.running, self.logs_dir = True, tmp_path

        def run(self):
            while rails[1].read_text() != "1":
                time.sleep(0.01)
            handlers[signal.SIGTERM]()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and any(p.read_text() != "0" for p in rails):
                time.sleep(0.01)
            seen["rails"] = [p.read_text() for p in rails]

    class Screen:
        def close(self):
            pass

    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(display, "FramebufferDisplay", Screen)
    monkeypatch.setattr(keys, "EvdevInput", Screen)
    real_rails = power.Rails
    monkeypatch.setattr(power, "Rails", lambda paths=None: real_rails(rails if paths is None else paths))
    monkeypatch.setattr(gnss, "GPS", Gps)
    monkeypatch.setattr(app_module, "App", App)
    monkeypatch.setattr(app_module, "HardwareWatch", lambda **kwargs: None)
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS))
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(wigle, "prune_empty", lambda logs: None)
    monkeypatch.setattr(signal, "signal", lambda sig, handler: handlers.__setitem__(sig, handler))
    assert entry.main(["--no-splash"]) == 0
    assert seen["rails"] == ["0", "0"]


def test_a_terminal_start_finds_the_radio_tools_in_sbin(monkeypatch):
    from quartermaster import __main__ as entry
    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin::/bin")
    assert entry.main(["--version"]) == 0
    assert entry.os.environ["PATH"] == "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    monkeypatch.setenv("PATH", "/usr/sbin:/usr/bin")
    entry.main(["--version"])
    assert entry.os.environ["PATH"] == "/usr/sbin:/usr/bin:/sbin"


def test_advertisement_bytes_are_asked_for_as_byte_arrays_and_read_the_same():
    asked = []
    device = {"Address": "c0:11:22:33:44:55", "AddressType": "random", "RSSI": -61,
              "ManufacturerData": {76: b"\x02\x15\x01"}, "ServiceData": {"0000fef3-0000-1000-8000-00805f9b34fb": b"\x09"}}

    class Manager:
        def GetManagedObjects(self, **kwargs):
            asked.append(kwargs)
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}},
                    "/org/bluez/hci0/dev_C0_11_22_33_44_55": {"org.bluez.Device1": device}}

    scanner = ble.BleScanner()
    scanner.started, scanner.manager, scanner.adapter_path = True, Manager(), "/org/bluez/hci0"
    scanner.dbus = types.SimpleNamespace(exceptions=types.SimpleNamespace(DBusException=RuntimeError))
    found = scanner.scan()
    assert asked == [{"byte_arrays": True}]
    as_lists = dict(device, ManufacturerData={76: [2, 21, 1]}, ServiceData={"0000fef3-0000-1000-8000-00805f9b34fb": [9]})
    assert found == [ble.BleScanner._record(as_lists)]
    assert found[0]["manufacturer"] == {76: b"\x02\x15\x01"}


def test_bluetooth_recovery_can_restart_a_stalled_discovery_bluez_still_reports_as_running():
    path = "/org/bluez/hci0"
    objects = {path: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}}}
    handled = []
    recovery = types.SimpleNamespace(
        check=lambda adapter, found: handled.append((adapter, found)) or True,
        in_progress=lambda: True,
    )
    scanner = ble.BleScanner(recovery=recovery)
    scanner.started = True
    scanner.adapter_path = path
    scanner.manager = types.SimpleNamespace(GetManagedObjects=lambda **kwargs: objects)
    scanner.dbus = types.SimpleNamespace(exceptions=types.SimpleNamespace(DBusException=RuntimeError))

    with pytest.raises(ble.ScanUnavailable, match="Reconnecting"):
        scanner.scan()
    assert handled == [(path, objects)]
    assert not scanner.started and scanner.manager is None
    with pytest.raises(ble.ScanUnavailable, match="Reconnecting"):
        scanner.scan()


def test_bluetooth_discovery_that_blue_z_dropped_is_started_again_without_spinning(monkeypatch):
    state = {"adapter": True, "discovering": True, "starts": 0}

    class DBusException(Exception):
        def get_dbus_name(self):
            return "org.bluez.Error.Failed"

    class Iface:
        def __init__(self, obj, name):
            pass

        def GetManagedObjects(self, byte_arrays=False):
            dev = {"Address": "AA:BB:CC:DD:EE:01", "AddressType": "random"}
            if state["discovering"]:
                dev["RSSI"] = -60
            adapter = {"Powered": True, "Discovering": state["discovering"]}
            objects = {"/org/bluez/hci0/dev_AA": {"org.bluez.Device1": dev}}
            if state["adapter"]:
                objects["/org/bluez/hci0"] = {"org.bluez.Adapter1": adapter}
            return objects

        def Get(self, *args):
            return True

        def Set(self, *args):
            pass

        def SetDiscoveryFilter(self, value):
            pass

        def StartDiscovery(self):
            state["starts"] += 1
            state["discovering"] = state["adapter"] and state.get("works", True)

        def StopDiscovery(self):
            state["discovering"] = False

    fake = types.ModuleType("dbus")
    fake.SystemBus = lambda: types.SimpleNamespace(get_object=lambda *args: object())
    fake.Interface, fake.Boolean, fake.String = Iface, bool, str
    fake.exceptions = types.SimpleNamespace(DBusException=DBusException)
    monkeypatch.setitem(sys.modules, "dbus", fake)
    clock = [1000.0]
    monkeypatch.setattr(ble.time, "monotonic", lambda: clock[0])
    scanner = ble.BleScanner()
    assert len(scanner.scan()) == 1 and state["starts"] == 1
    state["discovering"] = False
    scanner.scan()
    assert state["starts"] == 2 and len(scanner.scan()) == 1
    state.update(discovering=False, works=False)
    for _ in range(10):
        clock[0] += 0.5
        assert scanner.scan() == []
    assert state["starts"] == 3
    state.update(adapter=False, works=True)
    clock[0] += 5
    with pytest.raises(ble.ScanUnavailable):
        scanner.scan()
    with pytest.raises(ble.ScanUnavailable):
        scanner.scan()
    state["adapter"] = True
    assert len(scanner.scan()) == 1 and scanner.started
