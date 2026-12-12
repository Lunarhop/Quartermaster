"""Nested launches use the foreground task's session inhibitor without inheriting its shell descriptor."""

from queue import Queue
import threading

from quartermaster.system import launcher


class Session:
    def __init__(self, gh0st=True, owner=":1.17"):
        self.gh0st = gh0st
        self.owner = owner
        self.requested = threading.Event()
        self.reply = threading.Event()
        self.closed = threading.Event()
        self.holds = 0

    def call_blocking(self, owner, path, interface, method, signature, args, timeout):
        assert timeout == 1
        if method == "GetNameOwner":
            assert args[0] in (launcher.SCREENSAVER, "org.gh0st.Clipboard")
            return self.owner if self.gh0st or args == (launcher.SCREENSAVER,) else ":1.99"
        assert (owner, path, interface, method) == (
            self.owner, "/org/freedesktop/ScreenSaver", launcher.SCREENSAVER, "Inhibit")
        self.holds += 1
        self.requested.set()
        assert self.reply.wait(3)
        return 42

    def close(self):
        self.closed.set()


def nested(monkeypatch, connect):
    monkeypatch.setattr(launcher.os.path, "isfile", lambda path: path == "/usr/bin/gh0st")
    monkeypatch.setattr(launcher, "_session_bus", connect)
    return launcher.Awake({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test/user/bus"})


def test_nested_starts_and_releases_each_busy_interval_without_blocking_the_ui(monkeypatch):
    buses = Queue()
    first, second = Session(), Session()
    buses.put(first)
    buses.put(second)
    awake = nested(monkeypatch, lambda address: buses.get_nowait())
    awake.update(False)
    assert buses.qsize() == 2
    try:
        awake.update(True)
        assert first.requested.wait(3)
        for _ in range(10):
            awake.update(True)
        awake.update(False)
        first.reply.set()
        assert first.closed.wait(3) and first.holds == 1
        awake.update(True)
        assert second.requested.wait(3) and second.holds == 1
        awake.close()
        # A late answer cannot leave an inhibitor behind on return to the parent.
        second.reply.set()
        assert second.closed.wait(3)
    finally:
        first.reply.set()
        second.reply.set()
        awake.close()


def test_failed_start_is_retried_and_a_non_gh0st_screensaver_never_gets_a_hold(monkeypatch):
    other, actual = Session(gh0st=False), Session()
    actual.reply.set()
    attempts = iter([None, other, actual])

    def connect(address):
        assert address == "unix:path=/test/user/bus"
        bus = next(attempts)
        if bus is None:
            raise OSError("session daemon starting")
        return bus

    monkeypatch.setattr(launcher, "SESSION_RETRY", .01)
    awake = nested(monkeypatch, connect)
    try:
        awake.update(True)
        assert actual.requested.wait(3)
        assert other.closed.is_set() and not other.holds
    finally:
        awake.close()
    assert actual.closed.wait(3)


def test_stock_and_diy_launches_do_not_start_a_session_bus_client(monkeypatch):
    def forbidden(address):
        raise AssertionError("This launch has no Gh0st service")

    monkeypatch.setattr(launcher, "_session_bus", forbidden)
    monkeypatch.setattr(launcher.os.path, "isfile", lambda path: False)
    app = launcher.Awake({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/user/bus"})
    assert app.session is None
    app.update(True)
    app.close()


def test_restarted_session_gets_a_new_hold_before_the_shortest_idle_timeout(monkeypatch):
    # The shell drops the previous daemon's holds even though the bus connection still works.
    first, replacement = Session(), Session(owner=":1.18")
    first.reply.set()
    replacement.reply.set()
    buses = iter([first, replacement])

    awake = nested(monkeypatch, lambda address: next(buses))
    try:
        awake.update(True)
        assert first.requested.wait(3)
        first.owner = replacement.owner
        # No further UI update or input. Gh0st's shortest selectable timeout is 15 seconds.
        assert replacement.requested.wait(6)
        assert first.closed.is_set() and first.holds == replacement.holds == 1
        awake.update(False)
        assert replacement.closed.wait(3)
    finally:
        awake.close()


def test_temporary_worker_start_failure_retries_while_the_same_task_remains_active(monkeypatch):
    session = Session()
    session.reply.set()
    awake = nested(monkeypatch, lambda address: session)
    start = threading.Thread.start
    attempts = []
    now = [100.0]

    def busy_once(worker):
        attempts.append(worker)
        if len(attempts) == 1:
            raise RuntimeError("cannot start a thread")
        return start(worker)

    monkeypatch.setattr(launcher.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(threading.Thread, "start", busy_once)
    try:
        awake.update(True)
        for _ in range(4):
            awake.update(True)
        assert len(attempts) == 1 and not session.requested.is_set()
        now[0] += launcher.SESSION_RETRY
        awake.update(True)
        assert session.requested.wait(3) and len(attempts) == 2
    finally:
        awake.close()
    assert session.closed.wait(3)
