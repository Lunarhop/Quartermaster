"""Drive the Cardputer audio worker with a real pipe and a local reader, without a sound device."""

import os
import sys

import numpy as np
import pytest

from quartermaster.alerts import tone_stream, tones
from tests.fakes import Clock
from tests.test_drive_watch import Child

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux pipe sizing")


@pytest.fixture
def speaker(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    children = []

    def popen(argv, **kwargs):
        child = Child(argv)
        child.reader = None
        if "stdin" in kwargs:
            child.reader = os.fdopen(os.dup(kwargs["stdin"]), "rb", buffering=0)
            os.set_blocking(child.reader.fileno(), False)
        children.append(child)
        return child

    player = tones.Player(tmp_path, popen, Clock(), cardputer=True, gain=lambda: ("pw-play", 0.5))
    player._thread = object()
    try:
        yield player, children
    finally:
        player.hush()
        for child in children:
            if child.reader is not None:
                child.reader.close()


def drain(player, child):
    data = bytearray()
    for _ in range(500):
        chunk = child.reader.read(65536)
        if chunk == b"":
            child.code = 0
            player.step()
            if "--raw" in child.argv:
                tail = int(tones.RATE * 0.080) * 2
                assert len(data) > tail and not any(data[-tail:])
                del data[-tail:]
            return bytes(data)
        if chunk:
            data.extend(chunk)
        player.clock.advance(0.01)
        player.step()
    pytest.fail("the player did not release the pipe")


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("volume", ["high", "kinda"])
def test_a_burst_uses_one_stream_and_contains_every_sample(speaker, volume, plain):
    player, children = speaker
    if plain:
        player.gain = lambda: None
    else:
        player.gain = lambda: ("pw-play", 4.0)
    names = ["siren", "yelp", "siren"]
    for name in names:
        assert player.play(name, volume, each=True)
    assert player.step() == "siren"
    first = children[0]
    if plain:
        assert first.argv[0] == "aplay" and "raw" in first.argv
    else:
        assert "--raw" in first.argv and "--volume=1.000" in first.argv
    # A later route probe cannot change the WAV levels for an already-open stream.
    player._route = ("pw-play", 1.0) if plain else None
    sound = drain(player, first)
    assert len(children) == 1 and player.played == 3 and not first.ended
    assert player._child is None and player._stream is None
    expected = b"".join(tones.render(t, volume, cardputer=True, plain=plain).tobytes() for t in names)
    assert sound.endswith(expected) and not any(sound[:-len(expected)])


def test_browsing_back_to_the_active_preview_preserves_the_whole_sound(speaker):
    player, children = speaker
    assert player.play("siren", preview=True) and player.step() == "preview"
    player.clock.advance(0.1)
    assert player.play("siren", preview=True) and not player.queue.pending
    for i in range(8):
        player.clock.advance(0.1)
        assert player.play("siren" if i % 2 else "yelp", preview=True)
        assert player.step() is None
    assert not player.queue.pending
    assert drain(player, children[0]).endswith(tones.render("siren", cardputer=True).tobytes())
    assert len(children) == player.played == 1 and not children[0].ended


def test_switch_fades_out_then_plays_the_whole_new_preview(speaker):
    player, children = speaker
    assert player.play("siren", preview=True) and player.step() == "preview"
    child = children[0]
    prefix = child.reader.read(65536)
    assert player.play("yelp", preview=True)
    player.clock.advance(tones.PREVIEW_SETTLE + 0.01)
    assert player.step() == "preview"
    assert len(children) == 1 and not child.ended
    data = drain(player, child)
    next_tone = tones.render("yelp", cardputer=True).tobytes()
    assert data.endswith(next_tone)
    tail = np.frombuffer(data[:-len(next_tone)], dtype="<i2")
    begin = len(prefix) // 2
    original = tone_stream.startup_silence(tones.RATE) + tones.render("siren", cardputer=True).tobytes()
    expected = np.frombuffer(original, dtype="<i2")[begin:begin + len(tail)]
    assert len(tail) == int(tones.RATE * 0.012)
    np.testing.assert_allclose(tail, expected * np.linspace(1, 0, len(tail)), rtol=0, atol=1)


@pytest.mark.parametrize("muted", [0.050, 0.080, 0.100])
@pytest.mark.parametrize("tone", ["siren", "yelp"])
def test_new_stream_preserves_the_whole_burst_after_a_delayed_start_and_startup_mute(speaker, muted, tone):
    player, children = speaker
    following = "yelp" if tone == "siren" else "siren"
    assert player.play(tone, "high", each=True)
    assert player.play(following, "high", each=True)
    assert player.step() == tone
    child = children[0]
    # A delayed reader does not consume or skip PCM. It remains in the nonblocking pipe.
    for _ in range(20):
        player.clock.advance(0.01)
        player.step()
    recorded = drain(player, child)
    expected = b"".join(tones.render(name, "high", cardputer=True).tobytes() for name in (tone, following))
    guard = tone_stream.startup_silence(tones.RATE)
    assert recorded == guard + expected  # One startup guard, no padding or missing samples between tones.
    heard = recorded[int(tones.RATE * muted) * 2:]
    assert heard.endswith(expected) and not any(heard[:-len(expected)])
    assert len(children) == 1 and player.played == 2 and not child.ended


def test_selection_during_render_skips_the_obsolete_sound(speaker, monkeypatch):
    player, children = speaker
    path = player.path

    def render(*args, **kwargs):
        player.play("yelp", preview=True)
        return path(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(player, "path", render)
        assert player.play("siren", preview=True) and player.step() is None and not children
    assert player.step() == "preview"
    assert drain(player, children[0]).endswith(tones.render("yelp", cardputer=True).tobytes())


@pytest.mark.parametrize("tone,priority", [("battery", tones.BATTERY_PRIORITY), ("write_error", tones.WRITE_PRIORITY)])
def test_warning_preempts_a_full_stream_even_during_switch(speaker, tone, priority):
    player, children = speaker
    assert player.play("yelp", preview=True) and player.step() == "preview"
    assert player.play("siren", preview=True)
    assert player.play(tone, priority=priority) and player.step() == tone
    assert player._stream is None and children[0].ended and not children[1].ended
    assert children[1].argv[-1].endswith(tone + "-high.wav")
    player.hush()
    assert not children[1].ended and not player.queue.pending


@pytest.mark.parametrize("failure", ["exit", "broken", "stalled"])
def test_raw_failure_retires_child_then_retries_via_file(speaker, failure):
    player, children = speaker
    assert player.play("siren", each=True) and player.step() == "siren"
    first = children[0]
    if failure == "exit":
        first.code = 1
    elif failure == "broken":
        first.reader.close()
        assert player.step() is None
    else:
        player.clock.advance(tones.PLAY_TIMEOUT + 0.01)
    assert player.step() == "siren"
    assert first.code is not None and player._stream is None and not player._use_stream
    assert len(children) == 2 and children[1].argv[-1].endswith("siren-high.wav")
    assert not player.queue.pending


def test_raw_setup_error_falls_back_without_launching_an_orphan(speaker, monkeypatch):
    player, children = speaker

    def fail(fd, blocking):
        raise OSError("pipe configuration not available")

    monkeypatch.setattr(os, "set_blocking", fail)
    assert player.play("yelp") and player.step() == "yelp"
    assert len(children) == 1 and children[0].argv[-1].endswith("yelp-high.wav")
    assert not player._use_stream


def test_a_pipe_without_a_spare_page_falls_back_before_starting_a_raw_player(speaker, monkeypatch):
    import fcntl
    player, children = speaker
    original = fcntl.fcntl

    def limited(fd, operation, *args):
        if operation == fcntl.F_SETPIPE_SZ:
            raise OSError("pipe quota")
        if operation == fcntl.F_GETPIPE_SZ:
            return os.sysconf("SC_PAGESIZE")
        return original(fd, operation, *args)

    monkeypatch.setattr(fcntl, "fcntl", limited)
    assert player.play("yelp") and player.step() == "yelp"
    assert len(children) == 1 and children[0].argv[-1].endswith("yelp-high.wav")
    assert "--raw" not in children[0].argv and not player._use_stream


@pytest.mark.parametrize("frames", [220, 440, 470, 882, 1764])
def test_partial_period_reads_can_refill_before_the_pipe_empties(speaker, frames):
    player, children = speaker
    assert player.play("siren", preview=True)
    assert player.step() == "preview"
    reader = children[0].reader
    # Consume the first three seconds at the speaker rate, waking the writer every 10 ms.
    tick = 0.01
    data = bytearray()
    for consumed in range(0, 3 * tones.RATE, frames):
        while tick <= consumed / tones.RATE:
            player.clock.advance(0.01)
            player.step()
            tick += 0.01
        assert tone_stream.queued_bytes(player._stream.fd) <= 4096
        part = reader.read(frames * 2)
        assert part is not None and len(part) == frames * 2
        data.extend(part)
    lead = bytes(int(tones.RATE * tone_stream.LEAD_SECONDS) * 2)
    expected = lead + tones.render("siren", cardputer=True).tobytes()
    assert data == expected[:len(data)]


@pytest.mark.parametrize("slider", [0.20, 0.60, 0.80, 1.0])
def test_cardputer_stream_uses_unity_gain_at_every_system_slider_position(speaker, slider):
    player, children = speaker
    player.gain = lambda: ("pw-play", min(10, 0.5 / slider ** 3))
    assert player.play("siren", "high", preview=True) and player.step() == "preview"
    child = children[0]
    assert "--volume=1.000" in child.argv
    data = drain(player, child)
    assert data.endswith(tones.render("siren", "high", cardputer=True).tobytes())
