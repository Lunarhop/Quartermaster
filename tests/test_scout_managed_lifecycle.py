"""Priority native ordering and recording ownership on the gated Scout route."""

import threading

from quartermaster.nodes import esp32
from tests.test_nodes import ONE, node_cfg, two_nodes
from tests.test_scout_poll_host import native


def test_priority_window_preserves_delayed_records_duplicates_and_wrap():
    tracker = esp32._ScoutSequences()
    assert tracker.take(0xfffffffe) == (True, 0, False)
    assert tracker.take(1) == (True, 0, False)
    assert tracker.take(0) == (True, 0, False)
    assert tracker.take(0xffffffff) == (True, 0, False)
    assert tracker.take(0) == (False, 0, False)
    assert tracker.high == 1 and tracker.seen == 15


def test_priority_window_reports_loss_only_after_missing_sequence_expires():
    tracker = esp32._ScoutSequences()
    tracker.take(10)
    assert tracker.take(12) == (True, 0, False)
    for sequence in range(13, 2059):
        assert tracker.take(sequence) == (True, 0, False)
    assert tracker.take(2059) == (True, 1, False)  # Missing native sequence 11.
    assert tracker.seen.bit_length() <= tracker.WIDTH
    assert tracker.take(1) == (False, 0, True)  # Ambiguity never becomes a guessed restart.


def test_priority_window_bounds_large_forward_jump_without_large_allocation():
    tracker = esp32._ScoutSequences()
    tracker.take(1)
    assert tracker.take(1000000) == (True, 999999 - tracker.WIDTH, False)
    assert tracker.seen == 1 and tracker.span == tracker.WIDTH


def test_priority_metadata_is_scoped_to_the_verified_matching_route():
    class Listener:
        def __init__(self):
            self.restarts = 0
        def restarted(self, link):
            self.restarts += 1

    metadata = {"transport": "scout-gpio-poll-v2", "native_priority_order": True}
    for transport, expected in (("", 1), ("scout-gpio-poll-v1", 1), ("scout-gpio-poll-v2", 0)):
        listener = Listener()
        link = esp32.NodeLink("fake", None, listener)
        link.ready, link.transport = True, transport
        link._fields(["L", "10", "first"], 1, metadata)
        link._fields(["L", "12", "priority"], 2, metadata)
        link._fields(["L", "11", "delayed"], 3, metadata)
        assert listener.restarts == expected
        if not expected:
            assert link.lost == 0 and link.seq == 12
            before = len(link.notes)
            link._fields(["L", "11", "duplicate"], 4, metadata)
            assert len(link.notes) == before


def test_prioritized_stop_ack_cannot_be_undone_by_older_status_or_ack():
    class Listener:
        def __init__(self):
            self.answers, self.states = [], []
        def answered(self, link, name, ok, detail):
            self.answers.append((name, ok, detail))
        def heard(self, link, plan, state):
            self.states.append((plan, state))
        def restarted(self, link):
            raise AssertionError("Priority reorder is not a restart")
    listener = Listener()
    link = esp32.NodeLink("fake", None, listener)
    link.ready, link.transport = True, "scout-gpio-poll-v2"
    metadata = {"transport": link.transport, "native_priority_order": True, "native_serialized_uptime_ms": 2000}
    link._fields(["A", "20", "STOP", "ok", ""], 2, metadata)
    link._fields(["S", "19", "1000", "1", "1200", "4", "0", "0", "1", "20000", "run"], 3, metadata)
    link._fields(["A", "18", "STOP", "err", "old"], 4, metadata)
    assert listener.answers == [("STOP", True, "")] and listener.states == [] and link.status is None


def test_outside_priority_window_closes_only_experimental_route_without_guessing_restart():
    class Port:
        closed = False
        def close(self):
            self.closed = True
    class Listener:
        def closed(self, link):
            pass
        def restarted(self, link):
            raise AssertionError("Ambiguous order cannot identify a reboot")
    port = Port()
    link = esp32.NodeLink("fake", port, Listener())
    link.ready, link.transport = True, "scout-gpio-poll-v2"
    metadata = {"transport": link.transport, "native_priority_order": True}
    link._fields(["L", "10000", "priority"], 1, metadata)
    link._fields(["L", "1", "too old or rebooted"], 2, metadata)
    assert link.closed and port.closed and "ambiguous" in link.error
    assert list(link.notes) == [(1, "priority")]


def test_detach_waits_for_current_sink_and_fences_old_generation(tmp_path):
    rig = two_nodes(tmp_path, cfg=node_cfg(ONE))
    rig.manager.scan()
    entered, release, detached = threading.Event(), threading.Event(), threading.Event()
    owner, seen = object(), []
    def sink(records, adapter):
        entered.set()
        assert release.wait(2)
        seen.extend(records)
    rig.manager.attach(owner, sink)
    generation = rig.manager.recording_generation
    link = rig.manager.links[ONE]
    worker = threading.Thread(target=lambda: rig.manager.sightings(link, [{"ssid": "old"}], [], generation))
    worker.start()
    assert entered.wait(2)
    stopping = threading.Thread(target=lambda: (rig.manager.detach(owner), detached.set()))
    stopping.start()
    assert not detached.wait(.02)
    release.set()
    worker.join(2)
    stopping.join(2)
    assert detached.is_set() and seen == [{"ssid": "old"}]
    newer = []
    rig.manager.attach(object(), lambda records, adapter: newer.extend(records))
    rig.manager.sightings(link, [{"ssid": "late old callback"}], [], generation)
    assert newer == []


def test_buffered_node_batch_cannot_enter_next_recording(tmp_path):
    rig = two_nodes(tmp_path, cfg=node_cfg(ONE))
    rig.manager.scan()
    owner, first, second = object(), [], []
    rig.manager.attach(owner, lambda records, adapter: first.extend(records))
    link = rig.manager.links[ONE]
    link.ready = True
    line = native(b"W,90,1,A4:2B:B0:11:22:33,-61,6,2437,3,4,4,1c,486f6d65", b"@")
    link._line(line.rstrip(b"\n"), rig.clock())
    assert len(link._wifi) == 1
    rig.manager.detach(owner)
    rig.manager.attach(object(), lambda records, adapter: second.extend(records))
    link._flush()
    assert first == second == []


def test_stale_scout_observation_before_current_recording_is_not_delivered(tmp_path):
    rig = two_nodes(tmp_path, cfg=node_cfg(ONE))
    rig.manager.scan()
    seen = []
    rig.manager.attach(object(), lambda records, adapter: seen.extend(records))
    link = rig.manager.links[ONE]
    link.additive = True
    old = {"observation_latest_monotonic": rig.clock() - 1}
    current = {"observation_latest_monotonic": rig.clock()}
    rig.manager.sightings(link, [old, current], [], rig.manager.recording_generation)
    assert seen == [current]


def test_read_crossing_stop_and_restart_cannot_enter_new_recording(tmp_path):
    rig = two_nodes(tmp_path, cfg=node_cfg(ONE))
    rig.manager.scan()
    owner, seen = object(), []
    rig.manager.attach(owner, lambda records, adapter: None)
    link = rig.manager.links[ONE]
    def delayed_read():
        rig.manager.detach(owner)
        rig.manager.attach(object(), lambda records, adapter: seen.extend(records))
        return native(b"W,90,1,A4:2B:B0:11:22:33,-61,6,2437,3,4,4,1c,486f6d65", b"@"), None
    link.port.read_node_record = delayed_read
    link.pump()
    link._flush()
    assert seen == [] and link._wifi == []
