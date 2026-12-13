"""Device warnings survive Quiet, resource pressure and changes during sound preparation."""

import errno
import subprocess
import threading

import pytest

from quartermaster.alerts import tones
from tests.fakes import Clock
from tests.test_drive_watch import Child


def player_for(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, Child, Clock())
    player._thread = object()  # drive the worker synchronously
    return player


@pytest.mark.parametrize("tone", ["ping", "battery", "write_error", "space", "gps_lost", "gps_restored"])
def test_quiet_during_preparation_preserves_only_device_warnings(tmp_path, monkeypatch, tone):
    player = player_for(tmp_path, monkeypatch)

    def prepare(*args, **kwargs):
        player.hush()
        return tmp_path / "sound.wav"
    monkeypatch.setattr(player, "path", prepare)
    assert player.play(tone)
    result = player.step()
    if tone in tones.DEVICE_TONES:
        assert result == tone and player._child is not None
    else:
        assert result is None and player._child is None and player.played == 0


def test_stop_during_preparation_never_starts_a_late_sound(tmp_path, monkeypatch):
    player = player_for(tmp_path, monkeypatch)
    player._thread = threading.current_thread()

    def prepare(*args, **kwargs):
        player.stop()
        return tmp_path / "sound.wav"
    monkeypatch.setattr(player, "path", prepare)
    assert player.play("battery", priority=tones.BATTERY_PRIORITY)
    assert player.step() is None and player.played == 0
    assert player._child is None and not player.queue.pending


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EDQUOT, errno.EAGAIN])
def test_a_temporary_failure_retries_the_same_device_warning(tmp_path, monkeypatch, error):
    player = player_for(tmp_path, monkeypatch)
    path = player.path

    def full(*args, **kwargs):
        raise OSError(error, "temporarily unavailable")
    monkeypatch.setattr(player, "path", full)
    assert player.play("write_error", priority=tones.WRITE_PRIORITY)
    assert player.step() is None and not player.failed
    monkeypatch.setattr(player, "path", path)
    player.clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "write_error"


def test_a_retry_does_not_bring_back_a_warning_after_it_has_expired(tmp_path, monkeypatch):
    player = player_for(tmp_path, monkeypatch)

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "full")
    monkeypatch.setattr(player, "path", full)
    assert player.play("write_error", priority=tones.WRITE_PRIORITY)
    assert player.step() is None
    player.clock.advance(tones.EXPIRE_SECONDS + 1)
    assert player.step() is None and not player.queue.pending and not player.failed


def test_a_preempted_player_is_reaped_outside_the_lock_before_the_battery_sound(tmp_path, monkeypatch):
    player = player_for(tmp_path, monkeypatch)
    reaped = []

    class SlowChild(Child):
        def wait(self, timeout):
            assert player._lock.acquire(blocking=False)
            player._lock.release()
            if self.code is None:
                raise subprocess.TimeoutExpired(self.argv, timeout)
            reaped.append(self)

        def kill(self):
            self.code = -9

    def popen(argv, **kwargs):
        if player.played:
            assert len(reaped) == 1
        return SlowChild(argv)
    monkeypatch.setattr(player, "popen", popen)
    assert player.play("ping") and player.step() == "ping"
    assert player.play("battery", priority=tones.BATTERY_PRIORITY)
    assert player.step() == "battery" and player._retiring is None


def test_stop_keeps_a_busy_worker_owned_until_it_finishes(tmp_path, monkeypatch):
    player = player_for(tmp_path, monkeypatch)
    player._thread = None
    entered, release = threading.Event(), threading.Event()

    def prepare(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return tmp_path / "sound.wav"
    monkeypatch.setattr(player, "path", prepare)
    assert player.play("ping") and entered.wait(2)
    worker = player._thread
    try:
        with monkeypatch.context() as patch:
            patch.setattr(worker, "join", lambda timeout: None)  # simulate stop's bounded join timing out
            player.stop()
        assert player._thread is worker and not player.play("battery", priority=tones.BATTERY_PRIORITY)
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and player._thread is None and player.played == 0
    assert player.play("battery", priority=tones.BATTERY_PRIORITY)
    player.stop()
