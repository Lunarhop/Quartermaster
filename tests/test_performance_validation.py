"""Saved optional measurements must not make a drive's detail screen fail."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import stat
import threading

import pytest

from quartermaster.system import performance
from quartermaster.ui.screens.performance import DrivePerformance, drive_rows


def save_report(tmp_path, found):
    log = tmp_path / "quartermaster_20261215-000000.wigle.csv"
    performance.path_for(log).write_text(json.dumps(found), encoding="utf-8")
    return log


def assert_unavailable(log):
    assert performance.read(log) is None
    assert "No performance report" in DrivePerformance(log).rows(None)[0][1]


@pytest.mark.parametrize("found", [
    {"schema": True},
    {"schema": 1, "radios": None},
    {"schema": 1, "radios": [None]},
    {"schema": 1, "radios": [{}] * (performance.MAX_RADIOS + 2)},
    {"schema": 1, "radios": [{"name": []}]},
    {"schema": 1, "radios": [{"driver": {}}]},
    {"schema": 1, "radios": [{"usb_id": []}]},
    {"schema": 1, "radios": [{"bands": "6"}]},
    {"schema": 1, "radios": [{"bands": [None]}]},
    {"schema": 1, "radios": [{"external": 1}]},
    {"schema": 1, "complete": "yes"},
    {"schema": 1, "monitor_enabled": 1},
    {"schema": 1, "version": []},
    {"schema": 1, "monitor": 1},
    {"schema": 1, "monitor": []},
    {"schema": 1, "monitor": {"coverage": {}}},
    {"schema": 1, "monitor": {"coverage": [None]}},
    {"schema": 1, "monitor": {"coverage": [{}] * (performance.MAX_RADIOS + 1)}},
    {"schema": 1, "monitor": {"coverage": [{"bands": None}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"6": []}}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"unknown": {}}}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"6": {"frequencies": None}}}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"6": {"frequencies": [True]}}}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"6": {"frequencies": ["5955"]}}}]}},
    {"schema": 1, "monitor": {"coverage": [{"bands": {"6": {
        "frequencies": [5955] * (performance.MAX_FREQUENCIES + 1)}}}]}},
])
def test_invalid_shapes_show_the_unavailable_message(tmp_path, found):
    assert_unavailable(save_report(tmp_path, found))


@pytest.mark.parametrize("value", [None, True, "1", [], -1, float("nan"), float("inf"), -float("inf"), 10 ** 400])
def test_invalid_measurements_are_rejected_at_every_level(tmp_path, value):
    for fields in ({"seconds": value}, {"gps_losses": value}, {"radios": [{"sweeps": value}]},
                   {"radios": [{"sweep_seconds": value}]}, {"monitor": {"queue_dropped": value}},
                   {"monitor": {"coverage": [{"received": value}]}},
                   {"monitor": {"coverage": [{"bands": {"6": {"visits": value}}}]}}):
        assert_unavailable(save_report(tmp_path, dict(schema=1, **fields)))


@pytest.mark.parametrize("value", [True, "1", [], -1, float("nan"), float("inf"), 10 ** 400])
def test_optional_monitor_measurements_still_validate_values(tmp_path, value):
    for monitor in ({"cpu": value}, {"coverage_age": value},
                    {"coverage": [{"bands": {"6": {"oldest_seconds": value}}}]}):
        assert_unavailable(save_report(tmp_path, {"schema": 1, "monitor": monitor}))


def test_fractional_counts_cannot_create_invalid_sweep_averages(tmp_path):
    assert_unavailable(save_report(tmp_path, {"schema": 1, "radios": [{"sweeps": 0.5}]}))


def test_current_complete_report_round_trips_without_losing_measurements(tmp_path):
    stats = performance.DrivePerformance(clock=lambda: 10.0)
    stats.gps(False)
    adapter = {"interface": "wlan1", "driver": "mt7921u", "usb_id": "0e8d:7961", "external": True,
               "bands": ["2.4", "5", "6"]}
    stats.batch(adapter, {"observations": 4, "with_fix": 4, "new": 3}, .03)
    stats.sweep(adapter, .25, True)
    stats.sync(.01)
    stats.finish()
    found = stats.snapshot()
    found.update(save_seconds=.15, rows=3, parts=1, skipped_no_fix=0, monitor_enabled=True,
                 monitor={"cpu": 4.2, "parse_us": 1.2, "switch_gap_ms": None, "coverage_age": None,
                          "queue_dropped": 0, "coverage": [{"received": 10, "dropped": 0, "lost_batches": 0,
                              "tune_failures": 0, "bands": {"6": {"frequencies": [5955, 5975], "visits": 2,
                                                                   "oldest_seconds": .5},
                                                           "5": {"frequencies": [], "visits": 0,
                                                                 "oldest_seconds": None}}}]})
    restored = performance.read(save_report(tmp_path, found))
    assert restored == found
    assert drive_rows(restored)


@pytest.mark.parametrize("found", [{"schema": 1}, {"schema": 1, "radios": [{}]},
                                   {"schema": 1, "monitor": {}},
                                   {"schema": 1, "monitor": {"coverage": [{"bands": {"6": {}}}]}}])
def test_missing_optional_fields_remain_readable(tmp_path, found):
    restored = performance.read(save_report(tmp_path, found))
    assert restored == found
    assert drive_rows(restored)


def test_unknown_fields_and_monitor_interface_names_are_not_carried_forward(tmp_path):
    found = {"schema": 1, "ssid": "private-network", "radios": [{"serial": "private-serial"}],
             "monitor": {"error": "private-error", "coverage": [{"interface": "wlx001122334455",
                 "mac": "00:11:22:33:44:55", "bands": {"6": {"coordinates": [10, 20]}}}]}}
    restored = performance.read(save_report(tmp_path, found))
    assert restored == {"schema": 1, "radios": [{}], "monitor": {"coverage": [{"bands": {"6": {}}}]}}


def test_oversize_and_deep_json_are_unavailable_even_in_unknown_fields(tmp_path):
    log = tmp_path / "sample.wigle.csv"
    for raw in (b" " * (performance.MAX_BYTES + 1),
                b'{"schema":1,"unused":' + b"[" * 1000 + b"0" + b"]" * 1000 + b"}"):
        performance.path_for(log).write_bytes(raw)
        assert_unavailable(log)


def test_depth_check_ignores_escaped_quotes_braces_and_backslashes_in_strings(tmp_path):
    found = {"schema": 1, "unused": '["\\' * 100}
    assert performance.read(save_report(tmp_path, found)) == {"schema": 1}


def test_parser_recursion_failure_is_an_unavailable_report(tmp_path, monkeypatch):
    log = save_report(tmp_path, {"schema": 1})
    def refuse(*args, **kwargs):
        raise RecursionError("decoder nesting limit")
    monkeypatch.setattr(performance.json, "loads", refuse)
    assert_unavailable(log)


def test_concurrent_exports_use_private_independent_temporary_files(tmp_path, monkeypatch):
    target = tmp_path / "diagnostics.json"
    reports = [{"schema": 1, "value": "a" * 5000}, {"schema": 1, "value": "b" * 7000}]
    performance.write(target, {"schema": 1, "value": "before"})
    ready = threading.Barrier(2)
    observed = []
    replace = performance.os.replace

    def replace_together(source, destination):
        if Path(destination) == target:
            source = Path(source)
            observed.append((source, json.loads(source.read_text()), stat.S_IMODE(source.stat().st_mode)))
            ready.wait(timeout=5)
        return replace(source, destination)

    monkeypatch.setattr(performance.os, "replace", replace_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = [pool.submit(performance.write, target, report) for report in reports]
        for write in writes:
            write.result(timeout=10)
    assert len({source for source, _, _ in observed}) == 2
    assert all(source.parent == tmp_path and mode == 0o600 for source, _, mode in observed)
    assert sorted(report["value"] for _, report, _ in observed) == sorted(report["value"] for report in reports)
    assert json.loads(target.read_text()) in reports
    assert list(tmp_path.iterdir()) == [target]


def test_failed_replace_cleans_its_unique_temporary_file(tmp_path, monkeypatch):
    target = tmp_path / "diagnostics.json"
    performance.write(target, {"schema": 1, "value": "before"})

    def refuse(*args):
        raise OSError("storage unavailable")

    monkeypatch.setattr(performance.os, "replace", refuse)
    with pytest.raises(OSError):
        performance.write(target, {"schema": 1, "value": "after"})
    assert json.loads(target.read_text())["value"] == "before"
    assert list(tmp_path.iterdir()) == [target]


def test_monitor_snapshot_excludes_identifiers_and_does_not_retain_mutable_input():
    status = {"error": "private error", "vif": "private interface", "stats": {
        "cpu": 2.5, "parse_us": 3.0, "switch_gap_ms": 4, "ssid": "private SSID"},
        "coverage": [{"interface": "wlx001122334455", "serial": "private USB serial", "tune_failures": 1,
                      "received": 7, "dropped": 2, "lost_batches": 1,
                      "bands": {"6": {"frequencies": [5955], "visits": 2, "oldest_seconds": .5,
                                      "coordinates": [10, 20]}}}], "coverage_age": 1.0, "queue_dropped": 3}
    found = performance.monitor_snapshot(status)
    assert found == {"cpu": 2.5, "parse_us": 3.0, "switch_gap_ms": 4, "coverage_age": 1.0, "queue_dropped": 3,
                     "coverage": [{"tune_failures": 1, "received": 7, "dropped": 2, "lost_batches": 1,
                                   "bands": {"6": {"frequencies": [5955], "visits": 2, "oldest_seconds": .5}}}]}
    status["coverage"][0]["bands"]["6"]["frequencies"].append(5975)
    assert found["coverage"][0]["bands"]["6"]["frequencies"] == [5955]


@pytest.mark.parametrize("status", [None, [], {"stats": 1}, {"stats": {"cpu": "private error"}},
                                    {"coverage": [None]}, {"coverage_age": float("nan")},
                                    {"queue_dropped": 10 ** 400}])
def test_invalid_optional_monitor_snapshot_is_omitted(status):
    assert performance.monitor_snapshot(status) is None
