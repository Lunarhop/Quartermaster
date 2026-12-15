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


def test_standalone_watch_releases_its_idle_player_even_after_a_failed_start(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    watch = drive_watch.DriveWatch({"drive_alert_types": []}, None, tmp_path)
    start = threading.Thread.start

    def fail_watch(thread):
        if thread.name == "drive-alerts":
            raise RuntimeError("cannot start thread")
        start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail_watch)
        with pytest.raises(RuntimeError, match="cannot start thread"):
            watch.start(time.time())
    assert watch.player._thread is None
    try:
        watch.start(time.time())
        worker = watch.player._thread
        assert worker.is_alive()
    finally:
        watch.stop()
    assert not worker.is_alive() and watch.player._thread is None


@pytest.mark.parametrize("tone,priority", [("battery", tones.BATTERY_PRIORITY), ("write_error", tones.WRITE_PRIORITY)])
def test_stopping_a_watch_leaves_the_apps_warning_playing(tmp_path, monkeypatch, tone, priority):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    playing, ended = threading.Event(), threading.Event()

    class Warning:
        def __init__(self, argv, **kwargs):
            playing.set()

        def poll(self):
            return 0 if ended.is_set() else None

        def terminate(self):
            ended.set()

    player = tones.Player(tmp_path, popen=Warning)
    monkeypatch.setattr(player, "path", lambda *args, **kwargs: tmp_path / "warning.wav")
    watch = drive_watch.DriveWatch({"drive_alert_types": []}, None, tmp_path, player=player)
    try:
        watch.start(time.time())
        try:
            assert player.play(tone, priority=priority) and playing.wait(3)
        finally:
            watch.stop()
        assert not ended.is_set() and player._thread.is_alive()
    finally:
        player.stop()
    assert ended.is_set()


def test_failed_sound_workers_leave_alerts_running_and_playback_restartable(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    watch = drive_watch.DriveWatch({}, None, tmp_path)
    player = watch.player
    start = threading.Thread.start

    def no_audio_threads(thread):
        if thread.name in ("tones", "tones-ahead"):
            raise RuntimeError("cannot start thread")
        start(thread)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", no_audio_threads)
            watch.start(time.time())
            assert watch._thread.is_alive()
            assert not player.play("ping") and not player.queue.pending
            assert player._thread is None
            player.stop()
        assert player.start() and player._thread.is_alive()
    finally:
        watch.stop()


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
