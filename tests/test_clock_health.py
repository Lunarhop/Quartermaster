from dataclasses import FrozenInstanceError
import subprocess
import threading
from unittest.mock import Mock

import pytest

from quartermaster.system.clock_health import ClockHealth, ClockStatus, fresh_gps_epoch, gps_discrepancy

READ = ["timedatectl", "show", "--property=NTP", "--property=NTPSynchronized"]
ENABLE = ["timedatectl", "--no-ask-password", "set-ntp", "true"]
FIX = {"valid": True, "status": "fix", "utc": "2026-01-01T00:00:00Z", "age_seconds": 0}
EPOCH = 1767225600


def reply(text="", code=0):
    return subprocess.CompletedProcess([], code, text)


def finished(clock):
    clock._worker.join(2)
    state = clock.status()
    assert not state.busy and not state.repairing
    return state


def test_reads_are_cached_off_the_ui_thread_and_old_results_expire():
    now, gate = [0], threading.Event()

    def run(*args, **kwargs):
        gate.wait(2)
        return reply("NTPSynchronized=yes\nNTP=yes\n")

    runner = Mock(side_effect=run)
    clock = ClockHealth(run=runner, monotonic=lambda: now[0])
    assert not runner.called
    try:
        for _ in range(100):
            assert clock.status() == ClockStatus(busy=True)
        assert clock.status(refresh=True) == ClockStatus(busy=True)
        assert not clock.enable_network_time(confirmed=True)
    finally:
        gate.set()
    state = finished(clock)
    assert state == ClockStatus(True, True, checked=0)
    with pytest.raises(FrozenInstanceError):
        state.synced = False
    now[0] = 29.9
    assert clock.status() == state
    assert runner.call_count == 1 and runner.call_args.args == (READ,)
    now[0] = 30
    assert clock.status() == ClockStatus(True, True, busy=True, checked=0)
    assert finished(clock).checked == 30
    now[0] = 91
    assert clock.status() == ClockStatus(busy=True)
    assert finished(clock).checked == 91
    assert runner.call_count == 3


def test_manual_recheck_bypasses_cache_and_never_changes_network_time():
    runner = Mock(side_effect=[reply("NTP=no"), reply("NTP=yes")])
    clock = ClockHealth(run=runner, monotonic=lambda: 0)
    clock.status()
    assert finished(clock).ntp is False
    assert clock.status(refresh=True).busy
    assert finished(clock).ntp is True
    assert [call.args[0] for call in runner.call_args_list] == [READ, READ]


def test_cached_diagnostics_read_never_starts_a_poll_and_expires_old_values():
    now = [0]
    runner = Mock(return_value=reply("NTP=yes\nNTPSynchronized=yes\n"))
    clock = ClockHealth(run=runner, monotonic=lambda: now[0])
    assert clock.cached_status() == ClockStatus() and not runner.called
    clock.status()
    state = finished(clock)
    assert state.ntp is True and clock.cached_status() == state
    calls = runner.call_count
    now[0] = 1000
    assert clock.cached_status().ntp is None and clock.cached_status().synced is None
    assert runner.call_count == calls
    from quartermaster.system import diagnostics
    assert diagnostics.collect({}, [], clock=clock)["clock"] == {"ntp": None, "synced": None}
    assert runner.call_count == calls
    assert [call.args[0] for call in runner.call_args_list] == [READ]


@pytest.mark.parametrize("output,ntp,synced", [
    (reply("NTP=no\nNTPSynchronized=no"), False, False),
    (reply("NTP=no\nNTPSynchronized=yes"), False, True),
    (reply("NTP=yes\nNTPSynchronized=bad"), True, None),
    (reply("NTP=yes\nNTPSynchronized=yes", code=1), None, None),
    (reply("not supported"), None, None),
    (FileNotFoundError(), None, None),
    (subprocess.TimeoutExpired(READ, 2), None, None),
    (RuntimeError("worker error"), None, None),
])
def test_failed_and_partial_reads_do_not_invent_status_or_spin(output, ntp, synced):
    runner = Mock(side_effect=[output])
    clock = ClockHealth(run=runner, monotonic=lambda: 0)
    clock.status()
    assert finished(clock) == ClockStatus(ntp, synced, checked=0)
    for _ in range(100):
        assert not clock.status().busy
    assert runner.call_count == 1


def test_repair_requires_confirmation_and_sync_is_checked_separately():
    now, gate = [0], threading.Event()

    def run(args, **kwargs):
        if args == ENABLE:
            gate.wait(2)
            return reply()
        return reply("NTP=yes\nNTPSynchronized=" + ("yes" if now[0] >= 5 else "no"))

    runner = Mock(side_effect=run)
    clock = ClockHealth(run=runner, monotonic=lambda: now[0])
    assert not clock.enable_network_time()
    assert not clock.enable_network_time(confirmed="yes")
    assert not runner.called
    try:
        assert clock.enable_network_time(confirmed=True)
        assert clock.status() == ClockStatus(busy=True, repairing=True)
        assert not clock.enable_network_time(confirmed=True)
    finally:
        gate.set()
    assert finished(clock) == ClockStatus(True, False, result="requested", checked=0)
    now[0] = 4.9
    assert not clock.status().busy
    now[0] = 5
    assert clock.status().busy
    assert finished(clock).synced
    now[0] = 10
    assert not clock.status().busy
    now[0] = 60
    assert clock.status().busy
    assert finished(clock) == ClockStatus(True, True, checked=60)
    assert [call.args[0] for call in runner.call_args_list] == [ENABLE, READ, READ, READ]
    for call in runner.call_args_list:
        assert call.kwargs["stdin"] == subprocess.DEVNULL
        assert 0 < call.kwargs["timeout"] <= 20
        assert not call.kwargs.get("shell")


@pytest.mark.parametrize("outcome,result", [
    (reply(code=1), "failed"),
    (FileNotFoundError(), "unavailable"),
    (subprocess.TimeoutExpired(ENABLE, 20), "timeout"),
])
def test_failed_repair_still_reads_actual_status_without_retrying_the_change(outcome, result):
    runner = Mock(side_effect=[outcome, reply("NTP=no\nNTPSynchronized=no")])
    clock = ClockHealth(run=runner, monotonic=lambda: 0)
    assert clock.enable_network_time(confirmed=True)
    assert finished(clock) == ClockStatus(False, False, result=result, checked=0)
    assert [call.args[0] for call in runner.call_args_list] == [ENABLE, READ]


def test_worker_start_failure_does_not_leave_clock_busy_or_spawn_repeatedly(monkeypatch):
    start = Mock(side_effect=RuntimeError("thread limit"))
    monkeypatch.setattr(threading.Thread, "start", start)
    runner = Mock()
    clock = ClockHealth(run=runner, monotonic=lambda: 0)
    for _ in range(20):
        assert clock.status() == ClockStatus(checked=0)
    assert start.call_count == 1
    assert not clock.enable_network_time(confirmed=True)
    assert clock.status() == ClockStatus(result="unavailable", checked=0)
    assert not runner.called


def test_skew_compensates_for_age_and_reports_system_direction_only_beyond_two_minutes():
    fix = dict(FIX, age_seconds=5)
    assert fresh_gps_epoch(fix) == EPOCH + 5
    assert gps_discrepancy(fix, EPOCH + 125) is None
    assert gps_discrepancy(fix, EPOCH - 115) is None
    assert gps_discrepancy(fix, EPOCH + 126) == 121
    assert gps_discrepancy(fix, EPOCH - 116) == -121
    assert gps_discrepancy(dict(FIX, utc="2026-01-01T00:00:00+00:00"), EPOCH + 180) == 180
    assert gps_discrepancy(FIX, 0) == -EPOCH


@pytest.mark.parametrize("change", [
    {"valid": False}, {"status": "stale"}, {"age_seconds": -1}, {"age_seconds": 5.1}, {"age_seconds": None},
    {"age_seconds": float("nan")}, {"age_seconds": "0"}, {"utc": None}, {"utc": 123}, {"utc": "bad"},
    {"utc": "2026-01-01T00:00:00"}, {"utc": "2000-01-01T00:00:00Z"}, {"utc": "9999-01-01T00:00:00Z"},
])
def test_stale_unset_or_malformed_samples_cannot_trigger_clock_warnings(change):
    assert fresh_gps_epoch(dict(FIX, **change)) is None
    assert gps_discrepancy(dict(FIX, **change), EPOCH + 3600) is None
