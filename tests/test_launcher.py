"""Gh0st's real packet transport, including blocked writes, shutdown and an update's exec boundary."""

import errno
import os
import socket
from types import SimpleNamespace

import pytest

from quartermaster.system import launcher, selfupdate
from quartermaster.ui.app import App
from tests.test_ui import make_app, press


@pytest.fixture
def link():
    peer, app = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    peer.setblocking(False)
    env = {launcher.ENV: str(app.detach())}
    awake = launcher.Awake(env)
    try:
        yield awake, peer, env
    finally:
        awake.close()
        if launcher.ENV in env:
            os.close(int(env.pop(launcher.ENV)))
        peer.close()


def packets(peer):
    found = []
    while True:
        try:
            packet = peer.recv(8193)
        except BlockingIOError:
            return found
        if not packet:
            return found
        found.append(packet)


def test_the_app_sends_state_changes_without_claiming_cooperative_pause_support(link):
    awake, peer, env = link
    assert launcher.ENV not in env
    assert not os.get_inheritable(awake.sock.fileno())
    peer.send(b"hello\t2")
    peer.send(b"future-message\tignored")
    awake.update(False)
    for _ in range(20):
        awake.update(False)
    awake.update(True)
    for _ in range(20):
        awake.update(True)
    awake.update(False)
    assert packets(peer) == [b"awake\t0", b"awake\t1", b"awake\t0"]


@pytest.mark.parametrize("value", [None, "", "bad", "-1", "0", "1", "2", "3.5", "999999999999999999"])
def test_a_missing_or_malformed_descriptor_never_opens_a_socket(value, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("There is no launcher socket")
    monkeypatch.setattr(launcher.socket, "socket", forbidden)
    awake = launcher.Awake({} if value is None else {launcher.ENV: value})
    awake.update(True)
    awake.close()
    assert awake.sock is None


def test_an_unrelated_file_descriptor_is_neither_written_nor_closed(tmp_path):
    path = tmp_path / "unrelated"
    with path.open("w+b") as stream:
        stream.write(b"keep this")
        stream.flush()
        fd = stream.fileno()
        before = os.get_inheritable(fd)
        awake = launcher.Awake({launcher.ENV: str(fd)})
        awake.update(True)
        awake.close()
        assert os.get_inheritable(fd) == before
        stream.seek(0)
        assert stream.read() == b"keep this"


def test_an_unrelated_stream_socket_is_left_open():
    first, second = socket.socketpair()
    try:
        awake = launcher.Awake({launcher.ENV: str(first.fileno())})
        assert awake.sock is None
        first.send(b"unchanged")
        assert second.recv(20) == b"unchanged"
    finally:
        first.close()
        second.close()


def test_a_stale_descriptor_is_harmless():
    first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    fd = first.fileno()
    first.close()
    second.close()
    awake = launcher.Awake({launcher.ENV: str(fd)})
    awake.update(True)
    assert awake.sock is None


def test_a_full_socket_retries_the_hold_without_blocking_or_losing_the_new_state(link):
    awake, peer, _ = link
    awake.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
    for _ in range(1000):
        try:
            awake.sock.send(b"full", launcher.FLAGS)
        except BlockingIOError:
            break
    else:
        pytest.fail("The packet queue never filled")
    awake.update(True)
    assert awake.sent is None and awake.sock is not None
    assert packets(peer)
    awake.update(True)
    assert packets(peer) == [b"awake\t1"]
    assert awake.sent is True


def test_disconnect_does_not_interrupt_the_app_or_retry_a_reused_descriptor(link):
    awake, peer, _ = link
    fd = awake.sock.fileno()
    peer.close()
    awake.update(True)
    awake.update(False)
    assert awake.sock is None
    with pytest.raises(OSError):
        os.fstat(fd)


def test_close_releases_the_hold_and_closes_its_descriptor(link):
    awake, peer, _ = link
    fd = awake.sock.fileno()
    awake.update(True)
    awake.close()
    awake.close()
    assert packets(peer) == [b"awake\t1", b"awake\t0"]
    with pytest.raises(OSError):
        os.fstat(fd)


def test_self_update_preserves_only_its_launcher_descriptor_across_exec(link, monkeypatch):
    awake, peer, env = link
    fd = awake.sock.fileno()
    awake.update(True)
    awake.close(preserve=True)
    assert packets(peer) == [b"awake\t1", b"awake\t0"]
    assert env[launcher.ENV] == str(fd) and not os.get_inheritable(fd)
    monkeypatch.setenv(launcher.ENV, str(fd))
    monkeypatch.setattr(selfupdate.os, "chdir", lambda path: None)
    called = []

    def fail_exec(program, args):
        called.append((program, args))
        assert os.get_inheritable(fd)
        raise OSError(errno.ENOENT, "the new interpreter disappeared")
    monkeypatch.setattr(selfupdate.os, "execv", fail_exec)
    selfupdate.restart(["--no-splash"])
    assert len(called) == 1 and called[0][1][-1] == "--no-splash"
    assert not os.get_inheritable(fd)
    assert selfupdate.NOTICE not in os.environ
    replacement = launcher.Awake(env)
    replacement.update(True)
    assert packets(peer) == [b"awake\t1"]
    replacement.close()


def test_idle_can_sleep_but_wardriving_keeps_the_hold_on_every_screen(tmp_path, link, monkeypatch):
    awake, peer, _ = link
    monkeypatch.setattr(launcher, "Awake", lambda: awake)
    app = make_app(tmp_path)
    try:
        app.step(0)
        assert packets(peer) == [b"awake\t0"]
        press(app, "W")
        assert app.wardriving and packets(peer) == [b"awake\t1"]
        press(app, "ESC")
        assert app.wardriving and packets(peer) == []
        app.stop_wardrive(show=False, upload=False)
        app.step(0)
        assert packets(peer) == [b"awake\t0"]
    finally:
        app.shutdown()


def test_low_battery_finishes_the_recording_before_releasing_the_gh0st_hold(tmp_path, link, monkeypatch):
    from tests.test_battery import discharge, rows_of_logs
    from tests.test_ui import KEYS
    awake, peer, _ = link
    monkeypatch.setattr(launcher, "Awake", lambda: awake)
    app = make_app(tmp_path, keys=KEYS)
    try:
        app.step(0)
        assert packets(peer) == [b"awake\t0"]
        press(app, "W", "ESC")
        assert packets(peer) == [b"awake\t1"]
        stop = app.drive.stop

        def finish():
            assert awake.sent is True and packets(peer) == []
            stop()
        monkeypatch.setattr(app.drive, "stop", finish)
        discharge(app, 5)
        assert not app.wardriving and app._battery_notice
        assert len({row[0] for row in rows_of_logs(app)}) == 412
        assert packets(peer) == [b"awake\t0"]
    finally:
        app.shutdown()


@pytest.mark.parametrize("field,value", [
    ("recon", SimpleNamespace(state="running")),
    ("fox", SimpleNamespace(running=True)),
    ("flash_job", SimpleNamespace(state="writing")),
    ("biscuit", SimpleNamespace(running=True)),
    ("jcmk", SimpleNamespace(running=True)),
    ("lora", object()),
    ("sky", object()),
    ("sticks", SimpleNamespace(holder="listen")),
])
def test_other_active_radio_work_also_holds_the_launcher(field, value, link):
    awake, peer, _ = link
    app = App.__new__(App)
    app.drive = app.fox = app.flash_job = app.lora = app.sky = app.sticks = None
    app.recon = SimpleNamespace(state="idle")
    app.biscuit = SimpleNamespace(running=False)
    app.jcmk = SimpleNamespace(running=False)
    app.launcher = awake
    idle = getattr(app, field)
    setattr(app, field, value)
    app.keep_awake()
    setattr(app, field, idle)
    app.keep_awake()
    assert packets(peer) == [b"awake\t1", b"awake\t0"]


def test_shutdown_releases_the_launcher_even_when_another_cleanup_fails(tmp_path, link, monkeypatch):
    awake, peer, _ = link
    monkeypatch.setattr(launcher, "Awake", lambda: awake)
    app = make_app(tmp_path)
    awake.update(True)

    def fail_stop(**kwargs):
        raise RuntimeError("node stop failed")
    with monkeypatch.context() as patch:
        patch.setattr(app.biscuit, "stop", fail_stop)
        with pytest.raises(RuntimeError, match="node stop failed"):
            app.shutdown()
    assert packets(peer) == [b"awake\t1", b"awake\t0"]
    assert awake.sock is None
    app.shutdown()
