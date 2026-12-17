"""Exercise alert bursts without radios, a sound device or real audio commands."""

import os
import sys
import threading

import pytest

from quartermaster.alerts import tone_stream, tones
from tests.fakes import Clock
from tests.test_drive_watch import Child


def test_an_ordinary_kind_cannot_starve_behind_continuous_higher_priority_arrivals():
    queue = tones.ToneQueue()
    assert queue.request("frequent", ("ping", "high"), 99, 0, each=True)
    assert queue.request("other", ("chirp", "low"), 20, 0, each=True)
    assert queue.take(0)[0] == "frequent"
    assert queue.request("frequent", ("ping", "high"), 99, 0.1, each=True)
    assert queue.take(0.2)[0] == "other"
    assert queue.take(0.3)[0] == "frequent"
    assert queue.take(0.4) is None


def test_small_bursts_keep_each_tone_and_visit_each_kind_before_repeating():
    queue = tones.ToneQueue()
    for _ in range(tones.EACH_MAX):
        for kind, priority in (("first", 99), ("second", 90), ("third", 80)):
            assert queue.request(kind, ("ping", "medium"), priority, 0, each=True)
    assert queue.pending_count == 3 * tones.EACH_MAX
    assert [queue.take(i)[0] for i in range(3 * tones.EACH_MAX)] == ["first", "second", "third"] * tones.EACH_MAX
    assert queue.pending_count == queue.coalesced == queue.expired == 0


def test_device_notices_previews_and_warnings_keep_strict_priority_over_fairness():
    queue = tones.ToneQueue()
    for kind, priority in (("first", 99), ("notice", tones.NOTICE_PRIORITY), ("preview", tones.PREVIEW),
                           ("write", tones.WRITE_PRIORITY), ("battery", tones.BATTERY_PRIORITY)):
        assert queue.request(kind, ("ping", "high"), priority, 0, force=True)
    assert [queue.take(i)[0] for i in range(5)] == ["battery", "write", "preview", "notice", "first"]


def test_saturation_is_bounded_counted_and_not_reported_as_an_accepted_tone():
    queue = tones.ToneQueue()
    accepted = [queue.request("busy", ("ping", "high"), 99, i / 1000, each=True) for i in range(200)]
    assert sum(accepted) == tones.EACH_MAX
    assert queue.pending_count == tones.EACH_MAX
    assert queue.coalesced == 200 - tones.EACH_MAX
    assert queue.pending["busy"][1] == 0  # Overflow cannot keep an old burst alive.


def test_player_reports_bounded_pending_coalesced_and_expired_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    clock = Clock()
    player = tones.Player(tmp_path, Child, clock)
    player._thread = object()
    accepted = [player.play("ping", "high", kind="busy", each=True) for _ in range(200)]
    assert sum(accepted) == tones.EACH_MAX
    assert player.audio_status() == {"pending": tones.EACH_MAX, "coalesced": 200 - tones.EACH_MAX,
                                     "expired": 0, "played": 0, "failures": 0}
    clock.advance(tones.EACH_EXPIRE_SECONDS + 0.1)
    assert player.step() is None
    assert player.audio_status() == {"pending": 0, "coalesced": 200 - tones.EACH_MAX,
                                     "expired": tones.EACH_MAX, "played": 0, "failures": 0}


def test_retry_cannot_hide_overflow_when_new_detections_filled_the_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    clock = Clock()
    player = tones.Player(tmp_path, Child, clock)
    player._thread = object()
    for _ in range(tones.EACH_MAX):
        assert player.play("ping", "high", kind="busy", each=True)
    player._retry(("busy", 50, ("ping", "high"), clock(), True), clock())
    assert player.audio_status()["coalesced"] == 1
    assert player.audio_status()["pending"] == tones.EACH_MAX


@pytest.mark.parametrize("each", [False, True])
def test_expired_retries_and_slow_preparation_are_counted(tmp_path, monkeypatch, each):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    clock = Clock()
    player = tones.Player(tmp_path, Child, clock)
    player._thread = object()
    deadline = tones.EACH_EXPIRE_SECONDS if each else tones.EXPIRE_SECONDS
    old = clock() - deadline - 0.1
    player._retry(("old", 50, ("ping", "high"), old, each), clock())
    assert player.audio_status()["expired"] == 1

    def slow_prepare(*args, **kwargs):
        clock.advance(deadline + 0.1)
        return tmp_path / "synthetic.wav"

    monkeypatch.setattr(player, "path", slow_prepare)
    assert player.play("ping", "high", kind="late", each=each)
    assert player.step() is None
    assert player.audio_status()["expired"] == 2
    assert player.audio_status()["played"] == player.audio_status()["pending"] == 0


def test_playing_and_adding_repeats_never_renew_an_old_bursts_deadline():
    queue = tones.ToneQueue()
    for at in (0, 1, 2):
        assert queue.request("old", ("ping", "high"), 99, at, each=True)
    assert queue.take(20)[0] == "old"
    assert queue.request("old", ("ping", "high"), 99, 25, each=True)
    assert queue.pending["old"][1] == 0
    assert queue.take(tones.EACH_EXPIRE_SECONDS + 0.1) is None
    assert queue.pending_count == 0 and queue.expired == tones.EACH_MAX
    assert queue.request("fresh", ("chirp", "low"), 50, 31, each=True)
    assert queue.take(31)[0] == "fresh"


def test_event_submission_does_not_wait_for_a_slow_tone_preparation(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, Child, cardputer=False)
    entered, release, submitted = threading.Event(), threading.Event(), threading.Event()
    result = []

    def slow_prepare(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return tmp_path / "synthetic.wav"

    def submit():
        result.append(player.play("chirp", "low", kind="second", each=True))
        submitted.set()

    monkeypatch.setattr(player, "path", slow_prepare)
    callback = None
    try:
        assert player.play("ping", "high", kind="first", each=True)
        assert entered.wait(2)
        callback = threading.Thread(target=submit)
        callback.start()
        assert submitted.wait(1), "a detection callback waited behind audio preparation"
        assert result == [True]
    finally:
        release.set()
        if callback is not None:
            callback.join(2)
        player.stop()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux raw audio pipe")
@pytest.mark.parametrize("plain", [False, True], ids=["pipewire", "alsa"])
@pytest.mark.parametrize("volume", ["low", "medium", "kinda", "high"])
@pytest.mark.parametrize("jitter", [0.0, 0.10])
@pytest.mark.parametrize("names", [("ping", "chirp", "blip"), ("siren", "caw", "yelp")],
                         ids=["short", "long"])
def test_all_volume_bursts_deliver_complete_pcm_through_writer_scheduling_gaps(tmp_path, monkeypatch, plain,
                                                                           volume, jitter, names):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    children = []

    def popen(argv, **kwargs):
        child = Child(argv)
        child.reader = os.fdopen(os.dup(kwargs["stdin"]), "rb", buffering=0)
        os.set_blocking(child.reader.fileno(), False)
        children.append(child)
        return child

    clock = Clock()
    player = tones.Player(tmp_path, popen, clock, cardputer=True,
                          gain=lambda: None if plain else ("pw-play", 1.0))
    player._thread = object()  # This test controls every worker and reader tick.
    for name in names:
        player.path(name, volume, plain=plain)
    for _ in range(tones.EACH_MAX):
        for name, priority in zip(names, (99, 90, 80)):
            assert player.play(name, volume, priority=priority, each=True)
    assert player.step() == names[0]
    child = children[0]
    expected = bytes(int(tones.RATE * tone_stream.LEAD_SECONDS) * 2)
    expected += b"".join(tones.render(name, volume, cardputer=True, plain=plain).tobytes()
                         for name in names * tones.EACH_MAX)
    if not plain:
        expected += bytes(int(tones.RATE * 0.080) * 2)
    received = bytearray()
    try:
        # The simulated speaker consumes a real pipe every 20ms. Periodically withhold the writer for 100ms.
        # Any missing period is an underrun, even if later reads would recover every byte.
        frames = tones.RATE // 50
        ticks = int(len(expected) / (2 * tones.RATE) / 0.01) + 101
        for tick in range(1, ticks):
            clock.advance(0.01)
            phase = (tick % 50) * 0.01
            if not jitter or not 0.20 <= phase < 0.20 + jitter:
                player.step()
            if tick % 2:
                continue
            want = min(frames * 2, len(expected) - len(received))
            if want:
                part = child.reader.read(want)
                assert part is not None and len(part) == want, (volume, plain, jitter, tick, len(received))
                received.extend(part)
            else:
                assert child.reader.read(1) == b""
                child.code = 0
                player.step()
                break
        else:
            pytest.fail("the synthetic alert burst never finished")
        assert bytes(received) == expected
        assert len(children) == 1 and player.played == 3 * tones.EACH_MAX
        assert not child.ended and not player.queue.pending
        assert player.queue.coalesced == player.queue.expired == 0
    finally:
        player.hush()
        for child in children:
            child.reader.close()
