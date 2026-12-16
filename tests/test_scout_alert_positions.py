"""Untimed scan batches still alert, but never acquire the arrival GPS fix."""

import json

import pytest

from tests.fakes import Clock
from tests.test_core import FIX
from tests.test_drive_watch import watch, wifi
from tests.test_timed_positions import history, observation
from tests.test_core import NOW


def records(watcher):
    watcher.stop()
    return [json.loads(line) for line in watcher.log_path.read_text().splitlines()]


@pytest.mark.parametrize("unknown", [False, True])
def test_detection_and_tones_survive_without_inventing_a_factory_batch_location(tmp_path, unknown):
    w = watch(tmp_path, drive_alert_types=["flock"])
    before = w.gps.snapshot()
    w.offer_wifi([dict(wifi("B4:1E:52:00:00:01", "cam"), position_unknown=unknown)])
    w.drain()
    assert w.player.calls == [("caw", "flock")]
    alert = w.alert_list()[0]
    row = records(w)[0]
    assert alert["category"] == row["category"] == "flock"
    if unknown:
        assert "receiver" not in row and alert["receiver"] is None
        assert row["position_unknown"] is alert["position_unknown"] is True
    else:
        assert alert["receiver"] == row["receiver"] == {"latitude": FIX["latitude"], "longitude": FIX["longitude"]}
        assert "position_unknown" not in row and "position_unknown" not in alert
    assert w.gps.snapshot() == before


def test_an_untimed_repeat_does_not_reuse_an_earlier_position(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["flock"])
    net = wifi("B4:1E:52:00:00:01", "cam", rssi=-70)
    w.offer_wifi([net])
    w.drain()
    clock.advance(60)
    w.offer_wifi([dict(net, rssi=-30, position_unknown=True)])
    w.drain()
    rows = records(w)
    assert len(rows) == 2 and "receiver" in rows[0]
    assert "receiver" not in rows[1] and rows[1]["position_unknown"] is True


@pytest.mark.parametrize("unknown_side", ["open", "protected", "both"])
@pytest.mark.parametrize("separate", [False, True])
def test_ssid_conflict_retains_unknown_position_across_sources_and_cached_sweeps(tmp_path, unknown_side, separate):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["eviltwin"])
    protected = dict(wifi("10:00:00:00:00:01", "Cafe"), position_unknown=unknown_side in ("protected", "both"))
    opened = dict(wifi("20:00:00:00:00:02", "Cafe", security="OPEN"),
                  position_unknown=unknown_side in ("open", "both"))
    for _ in range(3):
        w.offer_wifi([protected] if separate else [protected, opened])
        w.drain()
        clock.advance(2)
    if separate:
        # Only the open AP is in these later batches. The protected AP remains
        # eligible in the recent conflict cache and must retain its timing flag.
        for _ in range(3):
            w.offer_wifi([opened])
            w.drain()
            clock.advance(2)
    shown = [item for item in w.alert_list() if item.get("incident") == "eviltwin"]
    rows = [row for row in records(w) if row.get("incident") == "eviltwin"]
    assert len(shown) == len(rows) == 1 and w.player.calls
    assert shown[0]["receiver"] is None and shown[0]["position_unknown"] is True
    assert "receiver" not in rows[0] and rows[0]["position_unknown"] is True


def test_an_unrelated_untimed_network_does_not_remove_a_normal_conflict_location(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["eviltwin"])
    for _ in range(3):
        w.offer_wifi([wifi("10:00:00:00:00:01", "Cafe"),
                      wifi("20:00:00:00:00:02", "Cafe", security="OPEN"),
                      dict(wifi("30:00:00:00:00:03", "Other"), position_unknown=True)])
        w.drain()
        clock.advance(2)
    rows = [row for row in records(w) if row.get("incident") == "eviltwin"]
    assert len(rows) == 1 and rows[0]["receiver"] == {"latitude": FIX["latitude"], "longitude": FIX["longitude"]}
    assert "position_unknown" not in rows[0]


def test_buffered_alert_retains_observation_position_after_queue_delay(tmp_path):
    w = watch(tmp_path, drive_alert_types=["flock"])
    positions = history()
    w.positioner = lambda item: positions.place(item, 115)
    w.offer_wifi([dict(wifi("B4:1E:52:00:00:01", "cam"), **observation())])
    w.drain()
    row = records(w)[0]
    assert row["receiver"]["longitude"] == pytest.approx(FIX["longitude"] + .002)
    assert row["observed_time"] == pytest.approx(NOW + 2)
    assert row["observation_uncertainty_ms"] == pytest.approx(400)
    assert w.player.calls == [("caw", "flock")]


def test_timed_alert_without_history_never_inherits_arrival_gps(tmp_path):
    w = watch(tmp_path, drive_alert_types=["flock"])
    w.offer_wifi([dict(wifi("B4:1E:52:00:00:01", "cam"), **observation())])
    w.drain()
    row = records(w)[0]
    assert row["position_unknown"] and "receiver" not in row
    assert w.player.calls == [("caw", "flock")]


def test_compound_alert_does_not_collapse_distinct_observation_times_to_arrival(tmp_path):
    clock = Clock()
    w = watch(tmp_path, clock, drive_alert_types=["eviltwin"])
    for _ in range(3):
        w.offer_wifi([dict(wifi("10:00:00:00:00:01", "Cafe"), **observation()),
                      wifi("20:00:00:00:00:02", "Cafe", security="OPEN")])
        w.drain()
        clock.advance(2)
    row = next(row for row in records(w) if row.get("incident") == "eviltwin")
    assert row["position_unknown"] and "receiver" not in row
