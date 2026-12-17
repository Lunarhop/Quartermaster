"""A discarded wardrive fences delayed alert writers before removing its bytes."""

import json
import threading

import pytest

from quartermaster.logbook import wigle
from quartermaster.system import ownership
from tests.test_core import FIX, NOW
from tests.test_bluetooth_latency import AXON
from tests.test_detection_latency import events, watcher
from tests.test_engine import closest_and_furthest, hear
from tests.test_recon import make
from tests.test_timed_positions import history, observation


@pytest.mark.parametrize("existing", [False, True])
def test_discard_before_delayed_first_open_cannot_recreate_or_append_log(tmp_path, monkeypatch, existing):
    watch, _ = watcher(tmp_path, threads=True)
    entered, release = threading.Event(), threading.Event()
    original = watch._process
    def delayed(item):
        entered.set()
        assert release.wait(5)
        original(item)
    monkeypatch.setattr(watch, "_process", delayed)
    watch.start(NOW)
    previous = b'{"alert":"previous drive"}\n'
    if existing:
        watch.log_path.parent.mkdir(parents=True, exist_ok=True)
        watch.log_path.write_bytes(previous)
    events(watch, 2)
    worker, join = watch._thread, watch._thread.join
    monkeypatch.setattr(worker, "join", lambda timeout=None: None)
    try:
        assert entered.wait(2)
        watch.stop()  # Simulate the bounded join expiring before the first open.
        assert watch.discard()
        release.set()
        join(3)
        assert not worker.is_alive() and watch._log is None
        watch._write({"alert": "late callback"})
        if existing:
            assert watch.log_path.read_bytes() == previous
        else:
            assert not watch.log_path.exists()
    finally:
        release.set()
        join(3)


def test_discard_waits_for_inflight_append_and_restores_shared_existing_bytes(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path, threads=True)
    watch.start(NOW)
    previous = b'{"alert":"previous drive"}\n'
    watch.log_path.parent.mkdir(parents=True, exist_ok=True)
    watch.log_path.write_bytes(previous)
    entered, release, discarded = threading.Event(), threading.Event(), threading.Event()
    original = wigle.fsync
    def delayed(fd):
        entered.set()
        assert release.wait(5)
        original(fd)
    monkeypatch.setattr(wigle, "fsync", delayed)
    events(watch, 40)  # More than one durable group.
    worker, join = watch._thread, watch._thread.join
    monkeypatch.setattr(worker, "join", lambda timeout=None: None)
    result = []
    ending = threading.Thread(target=lambda: (result.append(watch.discard()), discarded.set()))
    try:
        assert entered.wait(2)
        watch.stop()
        ending.start()
        assert watch._discarded.wait(2)
        assert not discarded.wait(.03)
        release.set()
        ending.join(3)
        join(3)
        assert discarded.is_set() and result == [True] and not worker.is_alive()
        assert watch._log is None and watch.log_path.read_bytes() == previous
        watch._write({"alert": "late callback"})
        assert watch.log_path.read_bytes() == previous
    finally:
        release.set()
        join(3)
        if ending.ident is not None:
            ending.join(3)


def test_wardrive_keeps_ownership_through_alert_discard_and_reports_failure(tmp_path, monkeypatch):
    drive, clock = closest_and_furthest(tmp_path)
    hear(drive, clock, -70)
    seen = []
    def discard():
        with pytest.raises(RuntimeError):
            ownership.claim("recon")
        seen.append(True)
        return False
    monkeypatch.setattr(drive.watch, "discard", discard)
    drive.discard()
    assert seen == [True] and drive.failed == "Some files of this wardrive could not be removed"
    ownership.claim("recon")
    ownership.release("recon")


@pytest.mark.parametrize("earlier", [False, True])
def test_discard_unwinds_multiple_alert_sessions_sharing_one_path_newest_first(tmp_path, earlier):
    drive, clock = closest_and_furthest(tmp_path)
    hear(drive, clock, -70)
    first = drive.watch
    previous = b'{"alert":"previous drive"}\n'
    if earlier:
        first.log_path.parent.mkdir(parents=True, exist_ok=True)
        first.log_path.write_bytes(previous)
    first._write({"alert": "first session"})
    drive.set_alerts({"drive_alerts": False})
    clock[0] = NOW  # Exercise the supported same-second append path.
    drive.set_alerts({"drive_alerts": True})
    second = drive.watch
    assert second is not first and second.log_path == first.log_path
    second._write({"alert": "second session"})
    drive.discard()
    assert not drive.failed
    if earlier:
        assert first.log_path.read_bytes() == previous
    else:
        assert not first.log_path.exists()


@pytest.mark.parametrize("unknown", [False, True])
def test_recon_node_bluetooth_batch_preserves_timing_before_deferred_write(tmp_path, unknown):
    mode = make(tmp_path, clock=lambda: NOW + 10)
    mode.node_clock = lambda: 110
    mode.start()
    try:
        mode._scout_positions = history()
        mode._node_ble([dict(AXON, **observation(), position_unknown=unknown)])
    finally:
        mode.stop()
    row = json.loads(mode.log_path.read_text())
    if unknown:
        assert "receiver" not in row and "observed_time" not in row
    else:
        assert row["receiver"]["longitude"] == pytest.approx(FIX["longitude"] + .002)
        assert row["observed_time"] == pytest.approx(NOW + 2)
        assert row["observation_uncertainty_ms"] == pytest.approx(400)
