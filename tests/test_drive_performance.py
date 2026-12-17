import json
import random
import types

import pytest

from quartermaster.logbook.positions import FixIndex
from quartermaster.modes.engine import Wardrive
from quartermaster.radio.wifi import parse_iw_scan
from quartermaster.radio import deepscan, helper_client
from quartermaster.system import config, diagnostics, performance
from tests.fakes import Clock, QuietFleet
from tests.test_core import FIX, NOW, SCAN
from tests.test_engine import ADAPTERS, FakeGPS, TRACK, rows_of


def test_index_keeps_the_same_fix_for_unsorted_duplicate_and_tied_timestamps():
    rnd = random.Random(17)
    history = [(rnd.randrange(100), {"latitude": i}) for i in range(440)]
    index = FixIndex(history)
    for when in [i / 2 for i in range(-4, 205)] + [rnd.random() * 110 for _ in range(1000)]:
        original = min(((abs(epoch - when), fix) for epoch, fix in history), key=lambda row: row[0])
        assert index.nearest(when) == original
    assert FixIndex([]).nearest(0) is None
    assert FixIndex([(8, "first"), (8, "second")]).nearest(9) == (1, "first")
    assert FixIndex([(10, "first"), (8, "second")]).nearest(9) == (1, "first")


def test_gps_gap_time_is_monotonic_and_snapshot_does_not_double_count():
    clock = Clock()
    stats = performance.DrivePerformance(clock=clock)
    stats.gps(False)
    clock.now += 3
    assert stats.snapshot()["gps_missing_seconds"] == 3
    assert stats.snapshot()["gps_missing_seconds"] == 3
    stats.gps(True)
    clock.now += 10
    stats.gps(False)
    clock.now += 5
    stats.gps(False)
    clock.now += 2
    stats.finish()
    clock.now += 50
    found = stats.snapshot()
    assert found["gps_missing_seconds"] == 10 and found["gps_longest_gap_seconds"] == 7
    assert found["gps_losses"] == 1 and found["seconds"] == 20


def test_drive_counters_do_not_change_logging_and_reports_are_removed_with_discard(tmp_path):
    drive = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS,
                     fleet=QuietFleet, clock=lambda: NOW)
    drive.start()
    heard = parse_iw_scan(SCAN)
    drive._wifi_sink(heard, ADAPTERS[0])
    drive._wifi_sink(heard, ADAPTERS[1])
    drive.stop()
    assert len(rows_of(drive.log_path)) == 3
    found = performance.read(drive.log_path)
    assert found["complete"] and found["rows"] == 3
    assert [r["new"] for r in found["radios"]] == [3, 0]
    assert [r["observations"] for r in found["radios"]] == [3, 3]
    assert [r["with_fix"] for r in found["radios"]] == [3, 3]
    raw = performance.path_for(drive.log_path).read_text()
    for net in heard:
        assert net["bssid"] not in raw
        if net["ssid"]:
            assert net["ssid"] not in raw
    assert str(FIX["latitude"]) not in raw
    other = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path / "discard", adapters=ADAPTERS,
                     fleet=QuietFleet, clock=lambda: NOW)
    other.start()
    other._wifi_sink(heard, ADAPTERS[0])
    other.stop(save=False)
    assert not list(other.logs.glob("*.performance.json"))


def test_placement_accuracy_is_identical_with_the_batch_index(tmp_path):
    drive = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path, adapters=[], fleet=QuietFleet, clock=lambda: NOW)
    drive._fixes.extend((NOW - i / 10, dict(FIX, speed=i % 12, accuracy=3 + i / 10)) for i in range(440))
    index = drive._placement_index()
    for lag in [0, .05, .1, 3.18, 20.25, 44, 60]:
        for air in (True, False):
            record = {"lag": lag, "air": air}
            assert drive._placed(record, NOW, FIX, index) == drive._placed(record, NOW, FIX)


def test_counters_are_bounded_and_diagnostics_are_allowlisted():
    stats = performance.DrivePerformance()
    for i in range(1000):
        stats.batch({"interface": "wlxprivate%d" % i, "label": "private SSID", "serial": "secret"},
                    {"observations": 10, "new": 1}, .001)
    found = stats.snapshot()
    assert len(found["radios"]) == performance.MAX_RADIOS + 1
    assert sum(r["observations"] for r in found["radios"]) == 10000
    cfg = dict(config.DEFAULTS, wigle_token="secret-key", ignore=["secret-network"], wifi_adapters=["wlx001122334455"])
    drive = types.SimpleNamespace(performance=stats, state="stopped")
    output = json.dumps(diagnostics.collect(cfg, [{"mac": "00:11:22:33:44:55", "serial": "secret",
                                                 "interface": "wlx001122334455", "driver": "mt7921u",
                                                 "usb_id": "0e8d:7961", "bands": ["2.4", "6"]}], drive))
    for secret in ("secret", "private", "wlx", "00:11:22:33:44:55", "wigle_token", "ignore"):
        assert secret not in output
    assert "mt7921u" in output and "0e8d:7961" in output


def test_audio_diagnostics_export_only_nonnegative_integer_counters():
    player = types.SimpleNamespace(audio_status=lambda: {
        "pending": 3, "coalesced": 7, "expired": 2, "played": 11, "failures": 0,
        "tone": "private-custom-file", "error": "private error", "serial": "secret"})
    found = diagnostics.collect({}, [], player=player)
    assert found["audio"] == {"pending": 3, "coalesced": 7, "expired": 2, "played": 11, "failures": 0}
    assert "private" not in json.dumps(found) and "secret" not in json.dumps(found)
    player.audio_status = lambda: {"pending": True, "coalesced": -1, "expired": float("nan"),
                                   "played": "12", "failures": 0}
    assert diagnostics.collect({}, [], player=player)["audio"] == {"failures": 0}


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"schema": 2}', b"x" * (performance.MAX_BYTES + 1)])
def test_bad_or_oversized_reports_are_not_read(tmp_path, raw):
    log = tmp_path / "quartermaster_20261215-000000.wigle.csv"
    performance.path_for(log).write_bytes(raw)
    assert performance.read(log) is None


def test_report_write_failure_keeps_previous_copy(tmp_path, monkeypatch):
    target = tmp_path / "report.json"
    performance.write(target, {"schema": 1, "value": "before"})
    def refuse(*args):
        raise OSError("disk unavailable")
    monkeypatch.setattr(performance.os, "replace", refuse)
    with pytest.raises(OSError):
        performance.write(target, {"schema": 1, "value": "after"})
    assert json.loads(target.read_text())["value"] == "before"
    assert not target.with_name("." + target.name + ".tmp").exists()


def test_optional_measurement_failures_cannot_prevent_saving_a_drive(tmp_path, monkeypatch):
    drive = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS,
                     fleet=QuietFleet, clock=lambda: NOW)
    drive.start()
    drive._wifi_sink(parse_iw_scan(SCAN), ADAPTERS[0])
    class BrokenMetrics:
        def status(self):
            raise RuntimeError("optional metrics unavailable")
        def stop(self):
            pass
    drive.deep = BrokenMetrics()
    def cannot_save(*args):
        raise OSError("no room for a report")
    monkeypatch.setattr(performance, "write", cannot_save)
    drive.stop()
    assert drive.state == "stopped" and len(rows_of(drive.log_path)) == 3 and not drive.failed
    assert performance.read(drive.log_path) is None


def test_monitor_pool_is_not_attributed_to_the_first_usb_radio(tmp_path):
    drive = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet, clock=lambda: NOW)
    drive.start()
    drive.deep = types.SimpleNamespace(status=lambda: {}, stop=lambda: None)
    drive._wifi_sink(parse_iw_scan(SCAN), dict(ADAPTERS[0], interface="qmmon0", role="monitor"))
    drive.stop()
    radios = performance.read(drive.log_path)["radios"]
    assert len(radios) == 1 and radios[0]["name"] == "Monitor pool" and radios[0]["driver"] == ""


def test_older_helper_can_refuse_metrics_without_releasing_radios():
    asked = []
    class OldHelper:
        def request(self, command, **args):
            asked.append(command)
            raise helper_client.HelperError("unknown command")
    deep = deepscan.DeepScan({"deep_scan": True})
    deep.client = OldHelper()
    deep.listeners = {"qmmon0": {"original": "wlan1", "adapter": ADAPTERS[0]}}
    deep._measure()
    deep._measure()
    assert asked == ["monitor_status"] and not deep.error
    assert deep.status()["listeners"][0]["interface"] == "qmmon0"
    assert deep.status()["coverage"] == [] and deep.status()["coverage_age"] is None
