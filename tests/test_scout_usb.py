"""USB lifetime, ownership and device replacement checks using a fake bus."""

import os
import select
import threading
import time

import pytest

from quartermaster.nodes import scout_usb
from quartermaster.system import hardware
from quartermaster.ui.app import serial_ports
from tests.fakes import Talker
from tests.test_nodes import BRIDGE, NATIVE, Rig
from tests.test_scout_status import IDENT, INFO, PONG


class Scout(Talker):
    def __init__(self):
        super().__init__(b"")
        self.resets = 0

    def reset(self):
        self.resets += 1

    def receive(self, data):
        super().receive(data)
        self.out += {b"PING\n": PONG, b"IDENT\n": IDENT, b"INFO\n": INFO}[data]


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, Scout()),
                         "ttyACM1": ("303a:1001", NATIVE.replace("F5", "F6"), Talker(b"")),
                         "ttyUSB0": ("1a86:55d4", BRIDGE, Talker())})
    rig.inventory = serial_ports(rig.sys_tty, rig.dev, rig.by_id)
    rig.target, rig.other = scout_usb.targets(rig.manager, rig.inventory)
    yield rig
    hardware.forget_ports([rig.target.real, rig.other.real])
    assert hardware.port_holder(rig.target.real) is None


def check(rig, cancelled=lambda: False):
    return scout_usb.check(rig.manager, rig.target, cancelled)


def test_only_selected_port_with_control_lines_safe(rig):
    assert not rig.bus.ports
    assert check(rig).version == "1.1.0"
    port, = rig.bus.ports
    assert port.port == rig.target.real and port.exclusive and port.baudrate == 115200
    assert not port.is_open and (False, True) not in port.events
    assert not port.device.resets and not port.device.taken
    assert port.device.heard == b"PING\nIDENT\nINFO\n"
    assert not rig.devices["ttyACM1"].heard and not rig.devices["ttyUSB0"].heard
    assert hardware.port_mark(rig.target.real) is None
    assert not rig.manager.links and not rig.manager.configured


@pytest.mark.parametrize("reason", ["platform", "gps", "node", "dragon", "lent", "drive", "uart", "mark",
                                    "unplug", "replug", "other-id", "renamed", "cancel"])
def test_selected_device_must_still_be_available_and_unchanged(rig, reason):
    m, t = rig.manager, rig.target
    if reason == "platform":
        m.scout_platform(False)
    elif reason == "gps":
        m.gps_source = t.path
    elif reason in ("node", "dragon", "mark"):
        hardware.mark_port(t.real, "gps" if reason == "mark" else reason)
    elif reason == "lent":
        m.lent[t.path] = True
    elif reason == "drive":
        m.owner = object()
    elif reason == "uart":
        m.top_real = t.real
    elif reason in ("unplug", "replug"):
        (rig.dev / t.name).rename(rig.dev / "previous")
        if reason == "replug":
            (rig.dev / t.name).touch()
    elif reason == "other-id":
        (rig.sys_tty.parent / "usb" / t.name / "idVendor").write_text("1a86\n")
    elif reason == "renamed":
        (rig.by_id / NATIVE).rename(rig.by_id / "changed")
    with pytest.raises(scout_usb.CheckError):
        check(rig, lambda: reason == "cancel")
    assert not rig.bus.ports


def test_prior_owner_keeps_the_lease(rig):
    assert hardware.hold_port(rig.target.real, "gps")
    try:
        with pytest.raises(scout_usb.CheckError, match="busy"):
            check(rig)
        assert not rig.bus.ports and hardware.port_holder(rig.target.real) == "gps"
    finally:
        hardware.let_go_port(rig.target.real, "gps")


def test_revalidate_after_open_before_any_request(rig):
    port = rig.bus.factory()
    original = port.open

    def swap():
        original()
        (rig.dev / rig.target.name).rename(rig.dev / "previous")
        (rig.dev / rig.target.name).touch()

    port.open = swap
    rig.manager.factory = lambda: port
    with pytest.raises(scout_usb.CheckError, match="changed"):
        check(rig)
    assert not port.device.heard and not port.is_open


def test_check_does_not_leak_os_errors(rig):
    rig.devices["ttyACM0"].plugged = False
    with pytest.raises(scout_usb.CheckError) as exc:
        check(rig)
    assert rig.target.real not in str(exc.value)
    assert not rig.bus.ports[0].is_open


def test_cancel_mid_request_closes_link_and_releases_lease(rig):
    scout = rig.devices["ttyACM0"]

    def cancel_after_ping():
        assert not hardware.hold_port(rig.target.real, "node")
        return bool(scout.heard)

    with pytest.raises(scout_usb.CheckError):
        check(rig, cancel_after_ping)
    assert scout.heard == b"PING\n" and not scout.taken
    assert check(rig).hardware == "ESP32-C5HF4-4MB"


def test_serial_backend_with_local_pseudoterminal(rig):
    """Exercise PySerial, OS descriptor validation and fragmented replies without a physical device."""
    serial = pytest.importorskip("serial")
    master, slave = os.openpty()
    try:
        path = rig.dev / rig.target.name
        path.unlink()
        path.symlink_to(os.ttyname(slave))
        rig.manager.clock = time.monotonic
        rig.manager.factory = serial.Serial
        inventory = serial_ports(rig.sys_tty, rig.dev, rig.by_id)
        rig.target = scout_usb.targets(rig.manager, inventory)[0]
        heard = []

        def emulate():
            line = bytearray()
            while len(heard) < 3 and select.select([master], [], [], 2)[0]:
                line.extend(os.read(master, 1))
                if line.endswith(b"\n"):
                    heard.append(bytes(line))
                    line.clear()
                    reply = (PONG, IDENT, INFO)[len(heard) - 1]
                    os.write(master, reply[:6])
                    os.write(master, reply[6:])

        peer = threading.Thread(target=emulate)
        peer.start()
        try:
            assert check(rig).revision == "V1.7"
        finally:
            peer.join(3)
        assert heard == [b"PING\n", b"IDENT\n", b"INFO\n"]
    finally:
        os.close(master)
        os.close(slave)
