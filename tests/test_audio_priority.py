"""Playback must not inherit the detector's background scheduling priority."""

import os
import subprocess
import sys
import threading
import time

import pytest

from quartermaster.alerts import drive_watch, tones


def test_arming_playback_is_silent_and_reuses_one_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    calls = []
    player = tones.Player(tmp_path, popen=lambda *args, **kwargs: calls.append("play"), cardputer=True,
                          gain=lambda: calls.append("route"))
    try:
        assert player.start()
        first = player._thread
        assert first.is_alive() and player.start() and player._thread is first
        player.stop()
        assert not first.is_alive() and not calls
        assert player.start() and player._thread is not first
    finally:
        player.stop()
    assert not calls and not player.queue.pending


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux thread niceness")
@pytest.mark.parametrize("cardputer", [False, True])
def test_first_wardrive_sound_keeps_the_callers_priority(tmp_path, monkeypatch, cardputer):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    priorities, heard = {}, threading.Event()
    normal = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())

    class Child:
        def poll(self):
            return 0

    def play(argv, **kwargs):
        priorities["player"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
        # A real child process verifies the priority inherited by aplay/pw-play too.
        priorities["child"] = int(subprocess.check_output([
            sys.executable, "-c", "import os; print(os.getpriority(os.PRIO_PROCESS, 0))"], text=True))
        heard.set()
        return Child()

    player = tones.Player(tmp_path / "tones", popen=play, cardputer=cardputer,
                          gain=lambda: ("pw-play", 1.0) if cardputer else None)
    monkeypatch.setattr(player, "prepare", lambda wanted: None)
    watch = drive_watch.DriveWatch({}, None, tmp_path, player=player)

    def detect(item):
        priorities["detector"] = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
        player.play("ping", "high")

    monkeypatch.setattr(watch, "_process", detect)
    try:
        watch.start(time.time())
        watch._put(("test",), "test")
        assert heard.wait(5), "the first alert never reached the player"
        assert priorities["detector"] >= 10
        assert priorities["player"] == normal, priorities
        assert priorities["child"] == normal, priorities
    finally:
        watch.stop()
        player.stop()
