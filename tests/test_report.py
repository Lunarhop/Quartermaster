"""The report on a saved log counts each device once and reads the drive from the rows."""

import pytest

from quartermaster.logbook import wigle
from quartermaster.logbook.tracker import distance_m
from quartermaster.modes import report

HEAD = ",".join(wigle.pre_header("13")) + "\n" + ",".join(wigle.COLUMNS) + "\n"
WPA2 = "[WPA2-PSK-CCMP][ESS]"


def row(mac, ssid="Net", auth=WPA2, at="18:00:00", channel=6, freq=2437, rssi=-60, lat=36.0, lon=-115.0, kind="WIFI"):
    return ",".join([mac, ssid, auth, "2026-12-06 " + at, str(channel), str(freq or ""), str(rssi), "%.7f" % lat,
                     "%.7f" % lon, "600.0", "4.0", "", "", kind]) + "\n"


def mac(n, kind="aa"):
    return "%s:bb:cc:00:00:%02x" % (kind, n)


DRIVE = [
    row(mac(1), "Cafe", "[ESS]", "18:00:00", 6, 2437, -45, 36.000),
    row(mac(2), "Old", "[WEP][ESS]", "18:00:00", 1, 2412, -55, 36.000),
    row(mac(3), "Home", WPA2, "18:00:10", 36, 5180, -65, 36.001),
    row(mac(4), "Router", "[WPA2-PSK-CCMP][WPS][ESS]", "18:00:10", 6, 2437, -75, 36.001),
    row(mac(5), "", "[RSN-SAE-CCMP][ESS]", "18:00:20", 5, 5975, -85, 36.002),
    # A fix a degree away one second later is the GPS jumping, not driving.
    row(mac(6), "Both", "[WPA2-PSK-CCMP][RSN-SAE-CCMP][ESS]", "18:00:21", 11, 2462, -95, 37.000),
    row(mac(7), "Tkip", "[WPA2-PSK-TKIP][ESS]", "18:00:31", 44, 5220, -65, 37.001),
    row(mac(8, "c0"), "Tag", "Misc [LE]", "18:00:31", 0, 0, -70, 37.001, kind="BLE"),
    # Standing still for a minute and a half is neither distance nor moving time.
    row(mac(9, "c0"), "Car", "Misc [BT]", "18:02:00", 0, 0, -70, 37.001, kind="BT"),
    row(mac(3), "Home", WPA2, "18:02:10", 36, 5180, -50, 37.002),
]


def log(tmp_path, rows, head=HEAD):
    path = tmp_path / "quartermaster_20261206-180000.wigle.csv"
    path.write_text(head + "".join(rows), encoding="utf-8")
    return path


def test_each_device_counts_once_with_its_security_band_and_best_signal(tmp_path):
    found = report.analyze(log(tmp_path, DRIVE))
    assert (found["rows"], found["skipped"], found["truncated"]) == (10, 0, False)
    assert (found["wifi"], found["bluetooth"], found["ble"], found["classic"], found["found"]) == (7, 2, 1, 1, 9)
    assert found["security"] == {"OPEN": 1, "WEP": 1, "WPA": 0, "WPA2": 3, "WPA2/3": 1, "WPA3": 1, "OWE": 0, "EAP": 0}
    assert (found["open"], found["weak"], found["modern"]) == (1, 1, 2)
    assert (found["wps"], found["tkip"], found["hidden"]) == (1, 1, 1)
    assert found["bands"] == {"2.4": 4, "5": 2, "6": 1, "": 0}
    assert found["channels"] == {"2.4": [(6, 2), (1, 1), (11, 1)], "5": [(36, 1), (44, 1)], "6": [(5, 1)]}
    # Home was heard twice: only its best signal, -50, is counted.
    assert found["signal"] == [2, 1, 1, 1, 1, 1] and sum(found["signal"]) == found["wifi"]


def test_the_grade_is_the_average_worth_of_the_networks_less_for_wps_and_tkip(tmp_path):
    found = report.analyze(log(tmp_path, DRIVE))
    assert found["score"] == round((0 + 5 + 70 + (70 - 10) + 100 + 88 + (70 - 15)) / 7) == 54
    assert found["grade"] == ("D", "Weak: many networks are open, outdated or leaking WPS.")
    assert [report.grade(score)[0] for score in (100, 85, 84, 72, 58, 42, 41, 0)] == list("AABBCDFF")
    only_bluetooth = report.analyze(log(tmp_path, DRIVE[7:9]))
    assert only_bluetooth["score"] is None and only_bluetooth["grade"] is None and only_bluetooth["bluetooth"] == 2


def test_the_drive_is_read_from_the_fixes_without_jumps_or_standing_still(tmp_path):
    found = report.analyze(log(tmp_path, DRIVE))
    step = distance_m((36.0, -115.0), (36.001, -115.0))
    assert found["duration"] == 130 and found["ended"] - found["started"] == 130
    assert found["distance_m"] == pytest.approx(4 * step, rel=1e-3) and found["moving_s"] == 40
    assert found["avg_kmh"] == pytest.approx(step / 10 * 3.6, rel=1e-3)
    assert found["top_kmh"] == pytest.approx(step / 10 * 3.6, rel=1e-3)
    assert found["per_km"] == pytest.approx(9 / (4 * step / 1000), rel=1e-3)
    assert found["per_minute"] == pytest.approx(9 / (130 / 60))
    still = report.analyze(log(tmp_path, [row(mac(1)), row(mac(2), at="18:00:05")]))
    assert still["distance_m"] == 0 and still["avg_kmh"] == 0 and still["top_kmh"] == 0
    assert still["per_km"] is None and still["per_minute"] is None and still["busiest"] == (still["started"], 2)


def test_what_stands_out_is_said_in_plain_sentences_the_worst_first(tmp_path):
    found = report.analyze(log(tmp_path, DRIVE))
    said = report.findings(found)
    assert [level for level, _ in said] == [report.BAD, report.WARN, report.WARN, report.WARN, report.GOOD,
                                            report.INFO, report.INFO, report.INFO]
    words = [text for _, text in said]
    assert words[:7] == [
        "1 network still uses WEP or first-generation WPA, which can be broken.",
        "1 of 7 networks (14%) has no password.",
        "1 network advertises WPS, which is often left open to PIN guessing.",
        "1 network still offers only the old TKIP cipher.",
        "29% of networks offer WPA3 or Enhanced Open.",
        "1 hidden network (no name broadcast).",
        "1 network on 6 GHz (Wi-Fi 6E or 7).",
    ]
    assert words[7].startswith("Busiest minute: 8 new devices at ")
    several = report.analyze(log(tmp_path, [row(mac(n), auth="[ESS]") for n in range(3)]
                                 + [row(mac(9), auth="[WEP][ESS]"), row(mac(10), auth="[WPA-PSK-TKIP][ESS]")]))
    assert [text for _, text in report.findings(several)][:2] == [
        "2 networks still use WEP or first-generation WPA, which can be broken.",
        "3 of 5 networks (60%) have no password."]
    assert report.findings(report.analyze(log(tmp_path, []))) == []
    big = dict(found, wifi=1500, open=1200, weak=0, wps=1001, tkip=0, hidden=0, busiest=None,
               bands=dict(found["bands"], **{"6": 0}))
    assert [text for _, text in report.findings(big)][:2] == [
        "1,200 of 1,500 networks (80%) have no password.",
        "1,001 networks advertise WPS, which is often left open to PIN guessing."], "counts read as on every page"


def test_damaged_rows_are_counted_and_left_out(tmp_path):
    rows = [row(mac(1)), "not,a,row\n", row(mac(2)), row(mac(3))[:-20]]
    path = log(tmp_path, rows)
    assert [found and found[0] for found in wigle.rows(path)] == [mac(1), None, mac(2), None]
    found = report.analyze(path)
    assert (found["rows"], found["skipped"], found["wifi"]) == (2, 2, 2)


def test_a_log_saved_with_windows_line_ends_reads_the_same(tmp_path):
    path = log(tmp_path, DRIVE)
    same = report.analyze(path)
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert report.analyze(path) == same and same["wifi"] == 7


def test_a_file_that_is_not_a_log_has_an_empty_report(tmp_path):
    path = log(tmp_path, [row(mac(1))], head="MAC,SSID\n")
    assert list(wigle.rows(path)) == []
    found = report.analyze(path)
    assert (found["rows"], found["wifi"], found["found"], found["grade"], found["started"]) == (0, 0, 0, None, None)
    assert found["duration"] == 0 and found["busiest"] is None
    with pytest.raises(OSError):
        report.analyze(tmp_path / "missing.wigle.csv")


def test_a_long_read_stops_when_it_is_no_longer_wanted(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "CHECK_ROWS", 2)
    asked = []
    path = log(tmp_path, [row(mac(n)) for n in range(10)])
    with pytest.raises(report.Cancelled):
        report.analyze(path, cancelled=lambda: asked.append(1) or len(asked) == 2)
    assert len(asked) == 2
    assert report.analyze(path, cancelled=lambda: False)["wifi"] == 10


def test_a_file_with_more_devices_than_a_log_can_hold_is_cut_off_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "MAX_DEVICES", 3)
    found = report.analyze(log(tmp_path, [row(mac(n)) for n in range(5)] + [row(mac(0), rssi=-40)]))
    assert found["wifi"] == 3 and found["truncated"] and found["signal"][0] == 1
    assert report.findings(found)[-1] == (
        report.WARN, "This file holds more devices than a log can. The rest was left out.")


def test_the_same_address_on_wifi_and_bluetooth_is_two_devices(tmp_path):
    found = report.analyze(log(tmp_path, [row(mac(1)), row(mac(1), kind="BLE", auth="Misc [LE]", channel=0, freq=0),
                                          row(mac(1), kind="BT", auth="Misc [BT]", channel=0, freq=0)]))
    assert (found["wifi"], found["ble"], found["classic"]) == (1, 1, 1) and sum(found["signal"]) == 1
