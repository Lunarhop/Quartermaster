"""Synthetic Bluetooth timing checks; no radio or over-air timing claims."""

from copy import deepcopy
import json
import threading
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine, recon_engine
from quartermaster.radio import ble
from tests.fakes import NoBle, QuietFleet
from tests.test_core import FIX
from tests.test_engine import FakeGPS, quiet_drive
from tests.test_recon import Sound, make


PLAIN = {"address": "12:34:56:78:90:01", "address_type": 1, "name": "", "rssi": -62,
         "manufacturer": {}, "service_data": {}, "uuids": []}
AXON = dict(PLAIN, manufacturer={0x034D: b"\x01\x02"}, uuids=["0000fe6b-0000-1000-8000-00805f9b34fb"])


@pytest.mark.parametrize("field,value", [
    ("name", "Quartermaster beacon"), ("manufacturer", {0x034D: b"\x01\x02"}),
    ("service_data", {"fef3": b"\x01"}), ("uuids", ["fe6b"]), ("raw_ad", b"\x02\xff\x4d"),
    ("address_type", 0), ("classic", True), ("tx_power", -8), ("appearance", 64),
])
def test_later_bluetooth_evidence_is_new_even_when_rssi_is_unchanged(field, value):
    previous = {}
    assert ble.fresh_observation(PLAIN, previous)
    assert not ble.fresh_observation(deepcopy(PLAIN), previous)
    changed = dict(PLAIN, **{field: value})
    assert ble.fresh_observation(changed, previous)
    assert not ble.fresh_observation(deepcopy(changed), previous)
    assert len(previous[PLAIN["address"]][1]) == 16


def test_bluetooth_snapshot_cache_is_bounded_and_payload_order_does_not_create_receptions(monkeypatch):
    monkeypatch.setattr(ble, "OBSERVATION_LIMIT", 4)
    previous = {}
    for index in range(30):
        ble.fresh_observation(dict(PLAIN, address="12:34:56:78:90:%02X" % index), previous)
    assert len(previous) == 4
    first = dict(PLAIN, manufacturer={77: b"b", 76: b"a"}, uuids=["bb", "aa"])
    assert ble.fresh_observation(first, previous)
    assert not ble.fresh_observation(dict(first, manufacturer={76: b"a", 77: b"b"}, uuids=["aa", "bb"]), previous)


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_bluetooth_poll_interval_includes_processing_time_and_still_yields_when_busy(tmp_path, monkeypatch, kind):
    clock, waits = [100.0], []
    stop = SimpleNamespace(is_set=lambda: bool(waits), wait=lambda seconds: waits.append(seconds))
    def scan():
        clock[0] += 0.3
        return []
    def process(*args):
        clock[0] += 0.2
    if kind == "wardrive":
        mode = engine.Wardrive({"ble_interval": 1.0}, FakeGPS(FIX), root=tmp_path, adapters=[],
                               ble=NoBle(), fleet=QuietFleet)
        mode.waiting = False
        mode._ble_sink = process
    else:
        mode = recon_engine.Recon({"ble_interval": 1.0}, FakeGPS(FIX), root=tmp_path, adapters=[],
                                 ble=NoBle(), fleet=QuietFleet)
        mode._ble_batch = process
    mode._stop, mode.ble = stop, SimpleNamespace(scan=scan)
    monkeypatch.setattr(ble.time, "monotonic", lambda: clock[0])
    mode._ble_loop()
    assert waits == pytest.approx([0.5])
    assert ble.poll_delay(1.0, 0.0, 2.0) == ble.MIN_POLL_IDLE


def test_wardrive_delivers_late_evidence_once_at_unchanged_rssi(tmp_path):
    drive = quiet_drive(tmp_path)
    original, offered, previous = drive.watch, [], {}
    drive.watch = SimpleNamespace(offer_ble=lambda item: offered.append(item))
    try:
        drive._ble_sink([PLAIN], previous)
        drive._ble_sink([AXON], previous)
        drive._ble_sink([deepcopy(AXON)], previous)
        assert offered == [PLAIN, AXON]
    finally:
        drive.watch = original
        drive.stop()


def test_recon_alerts_on_late_payload_at_unchanged_rssi_without_counting_cached_repeats(tmp_path):
    mode = make(tmp_path)
    mode.start()
    previous = {}
    try:
        mode._ble_batch([PLAIN], previous)
        assert Sound.played == 0
        mode._ble_batch([AXON], previous)
        assert Sound.played == 1 and mode.alerts[0]["category"] == "axon"
        mode._ble_batch([deepcopy(AXON)], previous)
        assert Sound.played == 1 and mode.counters["observations"] == 2
    finally:
        mode.stop()


def test_wardrive_admits_whole_bluetooth_batch_before_a_blocked_device_log(tmp_path, monkeypatch):
    drive = quiet_drive(tmp_path)
    original_watch, original_log = drive.watch, drive._log
    offered, entered, release = [], threading.Event(), threading.Event()
    drive.watch = SimpleNamespace(offer_ble=lambda item: offered.append(item["address"]))
    records = [dict(AXON, address="12:34:56:78:90:%02X" % index) for index in range(1, 7)]
    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original_log(*args)
    monkeypatch.setattr(drive, "_log", blocked)
    worker = threading.Thread(target=drive._ble_sink, args=(records, {}))
    try:
        worker.start()
        assert entered.wait(2)
        assert offered == [item["address"] for item in records]
    finally:
        release.set()
        worker.join(3)
        drive.watch = original_watch
        drive.stop()
    assert not worker.is_alive()


def test_recon_queues_whole_bluetooth_batch_before_a_blocked_record_write(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    entered, release = threading.Event(), threading.Event()
    original = mode._write
    records = [dict(AXON, address="12:34:56:78:90:%02X" % index) for index in range(1, 23)]
    def blocked(record):
        entered.set()
        assert release.wait(5)
        original(record)
    monkeypatch.setattr(mode, "_write", blocked)
    worker = threading.Thread(target=mode._ble_batch, args=(records, {}))
    try:
        worker.start()
        assert entered.wait(2)
        assert Sound.played == len(records) and mode.counters["alerts"] == len(records)
    finally:
        release.set()
        worker.join(3)
        mode.stop()
    assert not worker.is_alive() and mode.counters["logged"] == len(records)
    assert len(mode.log_path.read_text().splitlines()) == len(records)


def test_a_recon_write_does_not_hold_the_device_lock_or_delay_another_radio_alert(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    entered, release, second_sound = threading.Event(), threading.Event(), threading.Event()
    original = mode._write
    def blocked(record):
        entered.set()
        assert release.wait(5)
        original(record)
    def sound(*args):
        if entered.is_set():
            second_sound.set()
    monkeypatch.setattr(mode, "_write", blocked)
    monkeypatch.setattr(mode.sound, "play", sound)
    first = threading.Thread(target=mode.observe, args=("ble", AXON))
    second = threading.Thread(target=mode.observe, args=("ble", dict(AXON, address="12:34:56:78:90:02")))
    try:
        first.start()
        assert entered.wait(2)
        second.start()
        assert second_sound.wait(2)
        assert mode.counters["alerts"] == 2
    finally:
        release.set()
        first.join(3)
        second.join(3)
        mode.stop()
    assert mode.counters["logged"] == 2


def test_recon_write_errors_remain_visible_after_sound_is_queued(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    def failed(*args, **kwargs):
        raise OSError("storage stalled")
    monkeypatch.setattr(recon_engine.os, "open", failed)
    try:
        mode._ble_batch([AXON], {})
        assert Sound.played == 1
        assert mode.counters["log_errors"] == 1 and mode.errors["storage"] == "Recon log write failed"
    finally:
        mode.stop()


def test_wardrive_publishes_one_atomic_bluetooth_alert_batch(tmp_path):
    drive = quiet_drive(tmp_path)
    original, batches = drive.watch, []
    drive.watch = SimpleNamespace(offer_ble_batch=lambda items: batches.append(list(items)),
                                 offer_ble=lambda item: pytest.fail("batch must not wake per item"))
    try:
        records = [dict(AXON, address="12:34:56:78:90:%02X" % index) for index in range(1, 23)]
        drive._ble_sink(records, {})
        assert batches == [records]
    finally:
        drive.watch = original
        drive.stop()


def test_recon_flushes_records_after_at_most_32_processed_observations(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    original, writes_after = mode._write, []
    records = [None] + [dict(AXON, address="12:34:56:78:90:%02X" % index)
                        for index in range(1, recon_engine.WRITE_BATCH + 6)]

    def write(record):
        writes_after.append(Sound.played)
        original(record)

    monkeypatch.setattr(mode, "_write", write)
    try:
        mode._ble_batch(iter(records), {})
    finally:
        mode.stop()
    assert writes_after[0] == recon_engine.WRITE_BATCH - 1
    assert writes_after[-1] == len(records) - 1
    assert len(writes_after) == mode.counters["logged"] == len(records) - 1
    assert len(mode.log_path.read_text().splitlines()) == len(records) - 1


@pytest.mark.parametrize("batch", [False, True])
def test_recon_player_failure_still_records_its_detection(tmp_path, monkeypatch, batch):
    mode = make(tmp_path)
    mode.start()

    def broken(*args):
        raise RuntimeError("synthetic player error")

    monkeypatch.setattr(mode.sound, "play", broken)
    try:
        if batch:
            mode._ble_batch([AXON], {})
        else:
            with pytest.raises(RuntimeError, match="synthetic player error"):
                mode.observe("ble", AXON)
        assert mode.counters["logged"] == 1
        assert json.loads(mode.log_path.read_text())["address"] == AXON["address"]
    finally:
        mode.stop()


def test_recon_snapshot_iterator_error_flushes_already_admitted_records(tmp_path):
    mode = make(tmp_path)
    mode.start()

    def broken_snapshot():
        yield AXON
        raise ValueError("synthetic snapshot error")

    try:
        with pytest.raises(ValueError, match="synthetic snapshot error"):
            mode._ble_batch(broken_snapshot(), {})
        assert Sound.played == mode.counters["logged"] == 1
        assert json.loads(mode.log_path.read_text())["address"] == AXON["address"]
    finally:
        mode.stop()


def test_recon_stop_finishes_admitted_chunks_and_late_callbacks_cannot_reopen_log(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    entered, release, closing, stopped = [threading.Event() for _ in range(4)]
    original_write, original_close = mode._write, mode.ble.close
    records = [dict(AXON, address="12:34:56:78:90:%02X" % index)
               for index in range(1, recon_engine.WRITE_BATCH + 6)]

    def write(record):
        entered.set()
        assert release.wait(5)
        original_write(record)

    def close():
        closing.set()
        original_close()

    monkeypatch.setattr(mode, "_write", write)
    monkeypatch.setattr(mode.ble, "close", close)
    worker = threading.Thread(target=mode._ble_batch, args=(records, {}))
    ending = threading.Thread(target=lambda: (mode.stop(), stopped.set()))
    try:
        worker.start()
        assert entered.wait(2)
        assert Sound.played == recon_engine.WRITE_BATCH
        ending.start()
        assert closing.wait(2)  # Sources have stopped, but admitted durable writes are still in progress.
        assert not stopped.wait(0.05)
        release.set()
        assert stopped.wait(3)
        worker.join(3)
        assert mode.state == "idle" and mode._log is None
        assert mode.counters["logged"] == Sound.played == len(records)
        mode._ble_batch([dict(AXON, address="12:34:56:78:90:FE")], {})
        mode.observe("ble", dict(AXON, address="12:34:56:78:90:FF"))
        assert mode._log is None and mode.counters["logged"] == len(records)
        assert len(mode.log_path.read_text().splitlines()) == len(records)
        mode.start()
        mode.observe("ble", dict(AXON, address="12:34:56:78:90:FF"))
        assert mode.counters["logged"] == 1
    finally:
        release.set()
        worker.join(3)
        if ending.ident is not None:
            ending.join(3)
        mode.stop()


def test_recon_timed_out_stop_leaves_final_recording_close_to_active_observer(tmp_path, monkeypatch):
    mode = make(tmp_path)
    mode.start()
    entered, release = threading.Event(), threading.Event()
    original_write, original_open, opened = mode._write, recon_engine.os.open, []
    records = [dict(AXON, address="12:34:56:78:90:%02X" % index)
               for index in range(1, recon_engine.WRITE_BATCH + 6)]

    def write(record):
        original_write(record)
        entered.set()
        assert release.wait(5)

    def open_log(*args, **kwargs):
        opened.append(args[0])
        return original_open(*args, **kwargs)

    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.02)
    monkeypatch.setattr(recon_engine.os, "open", open_log)
    monkeypatch.setattr(mode, "_write", write)
    worker = threading.Thread(target=mode._ble_batch, args=(records, {}))
    try:
        worker.start()
        assert entered.wait(2)
        active_log = mode._log
        mode.stop()
        assert mode.state == "stopping" and mode._log is active_log and not active_log.closed
        with pytest.raises(RuntimeError, match="still finishing"):
            mode.start()
        mode._ble_batch([dict(AXON, address="12:34:56:78:90:FE")], {})
        assert Sound.played == recon_engine.WRITE_BATCH
        release.set()
        worker.join(3)
        assert not worker.is_alive()
        assert mode.state == "idle" and mode._log is None and active_log.closed
        assert mode.counters["logged"] == len(records) and len(opened) == 1
        assert len(mode.log_path.read_text().splitlines()) == len(records)
    finally:
        release.set()
        worker.join(3)
        mode.stop()
