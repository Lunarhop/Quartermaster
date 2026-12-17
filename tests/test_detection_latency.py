"""Synthetic detector events reach tone admission before optional synchronous storage stalls."""

import errno
import json
import threading

import pytest

from quartermaster.alerts import drive_watch, recon, tones
from quartermaster.logbook import wigle
from tests.fakes import Clock
from tests.test_core import FIX, NOW
from tests.test_drive_watch import AXON_BLE
from tests.test_engine import FakeGPS


class Sound:
    failed = False

    def __init__(self):
        self.calls = []
        self.stops = 0

    def play(self, tone, volume="high", kind=None, **kwargs):
        self.calls.append((kind, tone, volume))
        return True

    def available(self):
        return True

    def stop(self):
        self.stops += 1


def watcher(tmp_path, threads=False):
    sound = Sound()
    clock = Clock()
    watch = drive_watch.DriveWatch({"drive_alert_types": list(drive_watch.TYPES)}, FakeGPS(FIX), tmp_path,
                                  player=sound, clock=clock, monotonic=clock, threads=threads)
    return watch, sound


def events(watch, count=None):
    kinds = drive_watch.TYPES if count is None else ("mine",) * count
    for index, kind in enumerate(kinds):
        watch.offer_external({"category": kind, "name": "Synthetic %d %s" % (index, kind),
                              "confidence": recon.STRONG, "rssi": -50})


@pytest.mark.parametrize("category", ["mine", "deauth"])
def test_direct_notification_precedes_its_synchronous_record_write(tmp_path, monkeypatch, category):
    watch, sound = watcher(tmp_path)
    watch.start(NOW)
    original = watch._write_record
    written = []

    def write(record):
        assert sound.calls and sound.calls[-1][0] == category
        original(record)
        written.append(record)

    monkeypatch.setattr(watch, "_write_record", write)
    watch._external({"category": category, "name": "Synthetic direct", "confidence": recon.STRONG, "rssi": -50})
    assert len(written) == len(sound.calls) == 1
    assert json.loads(watch.log_path.read_text())["category"] == category
    watch.stop()


def test_all_default_categories_are_admitted_before_a_blocked_first_sync_then_new_work_continues(tmp_path,
                                                                                               monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    events(watch)
    entered, release = threading.Event(), threading.Event()
    original = wigle.fsync

    def blocked_sync(fd):
        entered.set()
        assert release.wait(5)
        original(fd)

    monkeypatch.setattr(wigle, "fsync", blocked_sync)
    watch.start(NOW)
    try:
        assert entered.wait(2)
        assert len(sound.calls) == len(drive_watch.TYPES) == 22
        assert {kind for kind, _, _ in sound.calls} == set(drive_watch.TYPES)
        assert not watch.idle(timeout=0)
        watch.offer_external({"category": "mine", "name": "Synthetic arrives during sync",
                              "confidence": recon.STRONG, "rssi": -50})
        release.set()
        assert watch.idle(timeout=3)
        assert len(sound.calls) == 23
    finally:
        release.set()
        watch.stop()
    rows = [json.loads(line) for line in watch.log_path.read_text().splitlines()]
    assert len(sound.calls) == len(rows) == 23
    assert rows[-1]["name"] == "Synthetic arrives during sync"
    assert not watch.errors and watch._thread is None


@pytest.mark.parametrize("category", ["mine", "deauth"])
def test_a_notification_error_does_not_lose_its_record(tmp_path, monkeypatch, category):
    watch, sound = watcher(tmp_path)
    watch.start(NOW)

    def broken_sound(*args, **kwargs):
        raise RuntimeError("synthetic player failure")

    monkeypatch.setattr(sound, "play", broken_sound)
    with pytest.raises(RuntimeError, match="synthetic player failure"):
        watch._external({"category": category, "name": "Synthetic error", "confidence": recon.STRONG, "rssi": -50})
    assert json.loads(watch.log_path.read_text())["category"] == category
    assert not watch.errors
    watch.stop()


def test_storage_batches_are_bounded_and_processing_errors_still_flush_accepted_records(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path)
    watch.start(NOW)
    events(watch, drive_watch.WRITE_BATCH + 5)
    original_write, original_process = watch._write_record, watch._process
    writes_after = []
    processed = [0]

    def process(item):
        processed[0] += 1
        if processed[0] == 2:
            raise ValueError("synthetic malformed record")
        original_process(item)

    def write(record):
        writes_after.append(len(sound.calls))
        original_write(record)

    monkeypatch.setattr(watch, "_process", process)
    monkeypatch.setattr(watch, "_write_record", write)
    watch.drain()
    watch.stop()
    assert writes_after[0] == drive_watch.WRITE_BATCH - 1
    assert len(writes_after) == len(sound.calls) == drive_watch.WRITE_BATCH + 4
    assert len(watch.log_path.read_text().splitlines()) == len(writes_after)
    assert not watch._busy


def test_bluetooth_batch_publishes_all_prepared_events_before_waking_the_detector(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    preparing, prepared, entered, release = [threading.Event() for _ in range(4)]
    original = wigle.fsync
    records = [{"category": kind, "name": "Synthetic batch " + kind, "confidence": recon.STRONG, "rssi": -50}
               for kind in drive_watch.TYPES]

    def prepare(item):
        if item is records[-1]:
            preparing.set()
            assert prepared.wait(5)
        # Isolate queue publication from radio classification; these are already classified test events.
        return (("external", item), item["category"])

    def blocked_sync(fd):
        entered.set()
        assert release.wait(5)
        original(fd)

    monkeypatch.setattr(watch, "_ble_entry", prepare)
    monkeypatch.setattr(wigle, "fsync", blocked_sync)
    watch.start(NOW)
    offering = threading.Thread(target=watch.offer_ble_batch, args=(records,))
    try:
        offering.start()
        assert preparing.wait(2)
        assert not entered.is_set() and not sound.calls and not watch.urgent and not watch.rest
        prepared.set()
        assert entered.wait(2)
        assert len(sound.calls) == len(drive_watch.TYPES)
        offering.join(2)
        assert not offering.is_alive()
    finally:
        prepared.set()
        release.set()
        offering.join(3)
        watch.stop()
    assert len(watch.log_path.read_text().splitlines()) == len(records)


def test_bluetooth_batch_preserves_single_sighting_filters_and_existing_queue_bound(tmp_path):
    one, _ = watcher(tmp_path / "one")
    batch, _ = watcher(tmp_path / "batch")
    plain = dict(AXON_BLE, manufacturer={}, uuids=[])
    for item in (plain, AXON_BLE):
        one.offer_ble(item)
    batch.offer_ble_batch((None, plain, AXON_BLE))
    assert list(batch.urgent) == list(one.urgent) and list(batch.rest) == list(one.rest)
    assert len(batch.urgent) == 1
    batch.offer_ble_batch([AXON_BLE] * (drive_watch.QUEUE_LIMIT + 4))
    assert len(batch.urgent) == drive_watch.QUEUE_LIMIT and batch.dropped == 5


def test_bluetooth_prepared_batch_is_bounded_before_publication_and_counts_every_omission(tmp_path, monkeypatch):
    watch, _ = watcher(tmp_path)
    original, published = watch._put_many, []

    def publish(entries, omitted=0):
        published.append((len(entries), omitted))
        original(entries, omitted)

    monkeypatch.setattr(watch, "_put_many", publish)
    watch.offer_ble_batch(AXON_BLE for _ in range(drive_watch.QUEUE_LIMIT * 4))
    assert published == [(drive_watch.QUEUE_LIMIT, drive_watch.QUEUE_LIMIT * 3)]
    assert len(watch.urgent) == drive_watch.QUEUE_LIMIT and watch.dropped == drive_watch.QUEUE_LIMIT * 3


def test_stop_waits_for_the_current_durable_batch_and_preserves_every_record(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    events(watch)
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    original = wigle.fsync

    def blocked_sync(fd):
        entered.set()
        assert release.wait(5)
        original(fd)

    def stop():
        try:
            watch.stop()
        finally:
            stopped.set()

    monkeypatch.setattr(wigle, "fsync", blocked_sync)
    watch.start(NOW)
    ending = None
    try:
        assert entered.wait(2)
        assert len(sound.calls) == len(drive_watch.TYPES)
        ending = threading.Thread(target=stop)
        ending.start()
        assert not stopped.wait(0.05)
        release.set()
        assert stopped.wait(3)
    finally:
        release.set()
        if ending is not None:
            ending.join(3)
        watch.stop()
    assert watch._thread is None and watch._log is None
    assert len(watch.log_path.read_text().splitlines()) == len(drive_watch.TYPES)
    assert not watch.errors


def test_stop_timeout_leaves_final_recording_close_to_the_worker_without_reopening(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path, threads=True)
    watch._owns_player = True
    events(watch)
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    original_sync, original_open = wigle.fsync, drive_watch.os.open
    opens, join_deadlines = [], []

    def opened(path, *args, **kwargs):
        if path == str(watch.log_path):
            opens.append(path)
        return original_open(path, *args, **kwargs)

    def blocked_sync(fd):
        entered.set()
        assert release.wait(5)
        original_sync(fd)

    def stop():
        try:
            watch.stop()
        finally:
            stopped.set()

    monkeypatch.setattr(wigle, "fsync", blocked_sync)
    monkeypatch.setattr(drive_watch.os, "open", opened)
    watch.start(NOW)
    worker = watch._thread
    join_worker = worker.join
    monkeypatch.setattr(worker, "join", lambda timeout=None: join_deadlines.append(timeout))
    ending = None
    try:
        assert entered.wait(2)
        original_log, original_path = watch._log, watch.log_path
        watch.offer_external({"category": "mine", "name": "Synthetic accepted before stop",
                              "confidence": recon.STRONG, "rssi": -50})
        ending = threading.Thread(target=stop)
        ending.start()
        assert stopped.wait(1) and join_deadlines == [5]
        assert worker.is_alive() and watch._thread is worker
        assert watch._log is original_log and not original_log.closed and not sound.stops
        with pytest.raises(RuntimeError, match="still finishing"):
            watch.start(NOW + 1)
        assert watch.log_path == original_path
        release.set()
        join_worker(3)
        assert not worker.is_alive() and watch._thread is None
        assert watch._log is None and original_log.closed and sound.stops == 1
        assert len(opens) == 1
        assert len(watch.log_path.read_text().splitlines()) == len(drive_watch.TYPES) + 1
        assert not watch.errors
    finally:
        release.set()
        join_worker(3)
        if ending is not None:
            ending.join(3)
        watch.stop()


def test_failed_durable_writes_still_report_errors_after_prompt_tone_admission(tmp_path, monkeypatch):
    watch, sound = watcher(tmp_path)
    watch.start(NOW)
    events(watch)

    def fail_sync(fd):
        assert len(sound.calls) == len(drive_watch.TYPES)
        raise OSError(errno.EIO, "synthetic storage failure")

    monkeypatch.setattr(wigle, "fsync", fail_sync)
    watch.drain()
    assert watch.errors == len(drive_watch.TYPES)
    assert len(sound.calls) == len(drive_watch.TYPES)
    assert watch.status()["errors"] == len(drive_watch.TYPES)
    watch.stop()


def test_one_default_tone_per_category_fits_the_bounded_playback_deadline():
    queue = tones.ToneQueue()
    for category in drive_watch.TYPES:
        priority = drive_watch.TONE_PRIORITY.get(category, min(drive_watch.PRIORITY.get(category, 50), 90))
        assert queue.request(category, (drive_watch.DEFAULT_TONES[category], "high"), priority, 0, each=True)
    elapsed, heard = 0.0, []
    while (job := queue.take(elapsed)) is not None:
        category, _, (tone, volume) = job
        heard.append(category)
        elapsed += len(tones.render(tone, volume, cardputer=True)) / tones.RATE
    assert set(heard) == set(drive_watch.TYPES) and len(heard) == len(drive_watch.TYPES)
    assert 8.0 < elapsed < 9.0 < tones.EACH_EXPIRE_SECONDS
    assert queue.pending_count == queue.coalesced == queue.expired == 0
