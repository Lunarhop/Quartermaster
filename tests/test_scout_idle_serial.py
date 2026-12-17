"""Scout-only idle control, raw descriptor reads and incomplete replies."""

import os
import sys
from types import SimpleNamespace

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.nodes.scout_poll import Exchange, Frame, Kind, TransportError


@pytest.mark.skipif(sys.platform != "linux", reason="Linux TTY")
def test_fixed_reader_handles_raw_chunks_surplus_and_hangup():
    import termios
    import tty
    master, fd = os.openpty()
    try:
        tty.setraw(fd)
        os.set_blocking(fd, False)
        mode = termios.tcgetattr(fd)
        read = scout_managed._read_ready
        assert read(fd, 1, 0) == b""
        data = b"\r\n\x11\x13\x00\x80\xff" + bytes(range(24))
        os.write(master, data[:30])
        assert read(fd, 32, .5) == data[:30]
        os.write(master, data[30:] + b"!")
        assert read(fd, 2, .5) == data[30:] + b"!"
        assert read(fd, 1, .002) == b""
        assert termios.tcgetattr(fd) == mode
        os.close(master)
        master = None
        with pytest.raises((TransportError, OSError)):
            read(fd, 1, 0)
    finally:
        if master is not None:
            os.close(master)
        os.close(fd)


def test_partial_timeout_reports_burst_lengths_and_timing_without_retry():
    sent = []
    now = [0.]

    def write(data, timeout):
        sent.append(data)
        return len(data)

    def read(size, timeout):
        if now[0] == 0:
            now[0] = .05
            return b"private" + bytes(23)
        now[0] += timeout + .001
        return b""

    x = Exchange(write, read, lambda: now[0])
    for _ in range(2):
        with pytest.raises(TransportError) as error:
            x.transact(Frame(Kind.POLL, 23), {Kind.EMPTY})
        if _ == 0:
            assert "30/31 reply bytes) POLL [30B at 50ms]" in str(error.value)
            assert "private" not in str(error.value)
    assert len(sent) == 1 and x.failed


@pytest.mark.parametrize("state,empty,queued,expected", [
    ("idle", True, False, [.09]), ("idle", False, False, []),
    ("idle", True, True, []), ("run", True, False, []), ("", True, False, []),
])
def test_only_empty_idle_scout_polls_wait(state, empty, queued, expected):
    port = SimpleNamespace(empty_polls=0)
    link = esp32.NodeLink("/test", port)
    link.status = {"state": state}
    waits, pumps = [], []

    def pump():
        if pumps:
            return False
        pumps.append(True)
        if queued:
            link.send("HELLO")
        if empty:
            port.empty_polls += 1
        return True

    link.pump = pump
    link._run_scout(SimpleNamespace(clear=lambda: None, wait=waits.append))
    assert waits == expected


def test_scout_idle_wait_can_be_woken_by_command_and_stop():
    wakeups = []
    link = esp32.NodeLink("/test", SimpleNamespace(bounded_poll=True, close=lambda: None))
    link._idle_wake = SimpleNamespace(set=lambda: wakeups.append(True))
    assert link.send("HELLO")
    link.stop()
    assert len(wakeups) == 2 and link.closed


def test_an_ordinary_link_keeps_its_normal_read_loop():
    link = esp32.NodeLink("/test", object())
    calls = []

    def pump():
        calls.append(True)
        return len(calls) == 1

    link.pump = pump
    link._run()
    assert len(calls) == 2 and link._idle_wake is None and not link.closed
