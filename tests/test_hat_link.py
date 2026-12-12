"""Exercise the same private socket as the Pi launcher, with no SPI or GPIO hardware."""

import os
import socket
from unittest.mock import Mock

from PIL import Image
import pytest

from quartermaster.ui import hat_link
from quartermaster.ui.keys import Key


@pytest.fixture(params=[("st7735-128", 128), ("st7789-240", 240)])
def linked(request, monkeypatch):
    profile, side = request.param
    host, child = socket.socketpair()
    host.settimeout(2)
    keyboard = Mock(devices={})
    monkeypatch.setattr(hat_link, "EvdevInput", lambda: keyboard)
    monkeypatch.setenv(hat_link.ENV, str(child.detach()))
    with host:
        display = hat_link.HatLink(profile)
        try:
            assert hat_link.ENV not in os.environ
            assert not display.link.get_inheritable()
            assert display.width == display.height == side
            yield host, display
        finally:
            display.close()
            keyboard.close.assert_called_once()


def test_link_only_writes_changed_native_rgb_frames(linked):
    from concurrent.futures import ThreadPoolExecutor
    host, display = linked
    side = display.width
    frame = Image.new("RGB", (side, side), (42, 18, 53))
    with ThreadPoolExecutor(1) as pool:
        for color in ("red", "blue"):
            frame.putpixel((0, 0), Image.new("RGB", (1, 1), color).getpixel((0, 0)))
            future = pool.submit(display.show, frame)
            # A socket with a timeout may return a partial frame even with
            # MSG_WAITALL. Exercise the same stream semantics as the launcher.
            expected = side * side * 3
            received = bytearray()
            while len(received) < expected:
                chunk = host.recv(min(8192, expected - len(received)))
                assert chunk, "HAT link closed mid-frame"
                received.extend(chunk)
            assert received == frame.tobytes()
            future.result()
            display.show(frame.convert("RGBA"))
            with pytest.raises(BlockingIOError):
                host.setblocking(False)
                try:
                    host.recv(1)
                finally:
                    host.settimeout(2)
    with pytest.raises(ValueError):
        display.show(Image.new("RGB", (320, 170)))


def test_link_buttons_repeat_flush_keyboard_and_disconnect(linked):
    host, display = linked
    host.sendall(bytes([0, 1, 2, 3, 4, 5, 6, 7, 128, 131, 132, 250]))
    keys = display.poll(1)
    assert [key.name for key in keys] == ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "ESC", "TAB", "HAT_HOME",
                                          "UP", "RIGHT"]
    assert [key.repeat for key in keys] == [False] * 8 + [True] * 2
    host.sendall(b"\x04")
    display.flush()
    display.keyboard.flush.assert_called_once()
    assert display.poll(0) == []
    read, write = socket.socketpair()
    with read, write:
        display.keyboard.devices = {read: False}
        display.keyboard.poll.side_effect = lambda _: [Key(read.recv(1).decode())]
        write.sendall(b"A")
        assert display.poll(1) == ["A"]
        display.keyboard.devices.clear()
    host.close()
    with pytest.raises(OSError, match="closed"):
        display.poll(1)


@pytest.mark.parametrize("value", ["garbage", "-1", "0", "1", "2"])
def test_link_rejects_broken_environment(monkeypatch, value):
    monkeypatch.setenv(hat_link.ENV, value)
    with pytest.raises(OSError, match="Invalid"):
        hat_link.HatLink("st7735-128")
