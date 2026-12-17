"""The explicit Scout USB check is passive until confirmed and never changes saved settings."""

import copy
import sys
import threading
import time
import types

import pytest

from quartermaster.system import hardware
from quartermaster.nodes import scout_gpio
from quartermaster.ui import node_screen, screens
from quartermaster.ui.app import serial_ports
from quartermaster.ui.scout_gpio import ScoutMenu
from quartermaster.ui.scout_usb import ScoutUSB
from tests.fakes import Boards, Display, FakeNode, Talker
from tests.test_nodes import BRIDGE, GPS_LINK, NATIVE, ONE, Rig
from tests.test_ui import make_app, node_app, press, screen_text


PING = b"PONG scoutCapFw=1.1.0\r\n"
IDENT = (b"PINGEQUA|brand=PINGEQUA|device=scout-cap|product=Scout Cap|hw=ESP32-C5HF4-4MB|"
         b"hwRev=V1.7|fw=1.1.0|uartTxMode=QUIET_HIZ\r\n")
INFO = (b"=== Info ===\nbrand: PINGEQUA\nproduct: Scout Cap\ndeviceId: scout-cap\n"
        b"hardware: ESP32-C5HF4-4MB (V1.7)\nuptimeMs: 12345\nfreeHeap: 24680\n"
        b"scoutCapFw: 1.1.0\nuartTxMode: QUIET_HIZ\n")


@pytest.fixture(autouse=True)
def synthetic_serial_only(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("UI tests must use the selected Rig FakeBus, never physical serial")

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=forbidden))
    monkeypatch.setattr(scout_gpio, "configured", lambda **kwargs: False)
    yield
    hardware._held.clear()
    hardware._marks.clear()


class FactoryScout(Talker):
    """Public identification replies, emitted only in response to the corresponding command."""

    def __init__(self):
        super().__init__(b"")
        self.commands = []
        self.pending = b""

    def receive(self, data):
        super().receive(data)
        self.pending += data
        while b"\n" in self.pending:
            raw, self.pending = self.pending.split(b"\n", 1)
            command = raw.strip().decode("ascii")
            self.commands.append(command)
            reply = {"PING": PING, "IDENT": IDENT, "INFO": INFO}.get(command)
            if reply is None:
                raise AssertionError("Unexpected diagnostic command: %r" % command)
            self.out += reply


def factory_app(tmp_path, *, more_ports=False):
    scout = FactoryScout()
    ports = {"ttyACM0": ("303a:1001", NATIVE, scout)}
    if more_ports:
        ports.update({
            "ttyACM1": ("303a:1001", NATIVE.replace("E4:F5", "E4:F6"), Talker(b"")),
            "ttyUSB1": ("1a86:55d4", BRIDGE, Talker(b"")),
            "ttyUSB2": ("10c4:ea60", GPS_LINK, Talker()),
        })
    rig = Rig(tmp_path / "bus", ports)
    # No scan(): merely opening the diagnostic must not begin the normal node probe either.
    app = make_app(tmp_path, manager=rig.manager,
                   hw=Boards(serial_ports(rig.sys_tty, rig.dev, rig.by_id)),
                   country="US", country_set=True, gps_source="/dev/serial0", gps_baud=9600)
    return app, rig, scout


def open_check(app):
    app.open("Node")
    assert isinstance(app.screen, node_screen.NodeMenu)
    assert any(key == "S" for key, _ in app.screen.hints(app))
    press(app, "S")
    assert isinstance(app.screen, ScoutMenu)
    press(app, "DOWN", "ENTER")
    assert isinstance(app.screen, ScoutUSB)


def wait_for_result(app, rig, drawn):
    deadline = time.monotonic() + 5
    text = ""
    while time.monotonic() < deadline:
        app.step(0)
        text = screen_text(app, drawn)
        if ("Pingequa Scout Cap" in text and "1.1.0" in text and
                hardware.port_holder(rig.path("ttyACM0")) is None):
            return text
        time.sleep(0.005)
    pytest.fail("Scout identification did not finish: " + text)


def test_scout_check_lists_native_ports_without_opening_or_writing_and_cancel_is_default(tmp_path, drawn):
    app, rig, scout = factory_app(tmp_path, more_ports=True)
    before = copy.deepcopy(app.cfg)
    open_check(app)
    text = screen_text(app, drawn)
    assert "ttyACM0" in text and "ttyACM1" in text and "Check firmware" in text
    assert "ttyUSB1" not in text and "ttyUSB2" not in text
    assert rig.bus.ports == [] and scout.heard == b""
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    assert app.screen.title.startswith("Check") and app.screen.action == "Check"
    assert app.screen.choice == 0 and app.screen.labels[0] == "Cancel"
    assert rig.bus.ports == [] and scout.heard == b""
    press(app, "ENTER")
    assert isinstance(app.screen, ScoutUSB)
    assert rig.bus.ports == [] and all(device.heard == b"" for device in rig.devices.values())
    assert app.cfg == before


@pytest.mark.parametrize("valid, expected", [(True, "Locked"), (False, "No fix")])
def test_host_gps_does_not_identify_a_seated_scout(tmp_path, drawn, valid, expected):
    rig = Rig(tmp_path / "bus", {})
    app = make_app(tmp_path, manager=rig.manager, hw=Boards(), country="US", country_set=True)
    app.gps.fix = dict(app.gps.snapshot(), valid=valid)
    before = copy.deepcopy(app.cfg)
    open_check(app)
    text = screen_text(app, drawn)
    assert "Host GPS" in text and expected in text
    assert "No available USB port" in text and "Top connector in Scout Cap" in text
    assert "Power off and detach" in text and "Pingequa Scout Cap" not in text
    press(app, "ENTER")
    assert isinstance(app.screen, ScoutUSB) and app.cfg == before
    assert not rig.bus.ports and not app.nodes.detected()


def test_confirmed_scout_check_shows_factory_version_and_only_contacts_selected_port(tmp_path, drawn):
    app, rig, scout = factory_app(tmp_path, more_ports=True)
    open_check(app)
    press(app, "ENTER")
    assert scout.heard == b""
    press(app, "RIGHT", "ENTER")
    text = wait_for_result(app, rig, drawn)
    assert "Pingequa Scout Cap" in text and "1.1.0" in text
    assert scout.commands == ["PING", "IDENT", "INFO"]
    assert not scout.pending and not scout.taken
    assert all(not port.is_open for port in rig.bus.ports)
    assert all(device.heard == b"" for name, device in rig.devices.items() if name != "ttyACM0")


def test_scout_check_preserves_gps_configuration_and_saved_nodes(tmp_path, drawn):
    app, rig, _ = factory_app(tmp_path)
    app.cfg["nodes"] = [{"id": "b0b1c2d3e4f5", "name": "Saved node", "ble": True}]
    app.cfg["cluster_key"] = "12" * 16
    rig.manager.configure(app.cfg)
    app.save()
    before, entries = copy.deepcopy(app.cfg), rig.manager.entries()
    saved = (tmp_path / "config.json").read_bytes()
    gps, fix = app.gps, copy.deepcopy(app.gps.snapshot())
    marks = dict(hardware._marks)
    open_check(app)
    press(app, "ENTER", "RIGHT", "ENTER")
    wait_for_result(app, rig, drawn)
    assert app.cfg == before and rig.manager.entries() == entries
    assert (tmp_path / "config.json").read_bytes() == saved
    assert app.gps is gps and app.gps.snapshot() == fix
    assert hardware._marks == marks


def test_existing_quartermaster_scout_uses_cached_identification_without_factory_commands(tmp_path, drawn):
    scout = FakeNode(ONE, board="scout-c5", firmware="1.3.1-scout.1", caps="wifi24+wifi5+ble+espnow")
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, scout)}, configured=(ONE,))
    commands, ports, before = list(scout.commands), len(rig.bus.ports), copy.deepcopy(app.cfg)
    app.open("Node")
    press(app, "S")
    assert isinstance(app.screen, screens.Nodes)
    assert ("U", "Scout USB") in app.screen.hints(app)
    press(app, "U")
    assert isinstance(app.screen, ScoutUSB)
    text = screen_text(app, drawn)
    assert "Quartermaster" in text and "1.3.1-scout.1" in text
    press(app, "ENTER")
    assert not isinstance(app.screen, screens.Confirm)
    text = screen_text(app, drawn)
    assert "Quartermaster Node" in text and "1.3.1-scout.1" in text
    assert scout.commands == commands and len(rig.bus.ports) == ports
    assert app.cfg == before and app.flash_job is None


@pytest.mark.parametrize("block", ["drive", "flash"])
def test_check_blocked_after_opening_confirmation(tmp_path, monkeypatch, block, drawn):
    app, rig, scout = factory_app(tmp_path)
    open_check(app)
    press(app, "ENTER")
    if block == "drive":
        monkeypatch.setattr(app, "flash_blocked", lambda: "Stop the wardrive first")
    else:
        monkeypatch.setattr(app, "flashing", lambda: True)
    press(app, "RIGHT", "ENTER")
    assert "Check unavailable" in screen_text(app, drawn)
    assert not rig.bus.ports and not scout.heard


def test_usb_renumbering_during_confirmation_never_selects_another_board(tmp_path, drawn):
    app, rig, scout = factory_app(tmp_path, more_ports=True)
    open_check(app)
    press(app, "ENTER")
    (rig.dev / "ttyACM0").rename(rig.dev / "old")
    (rig.dev / "ttyACM0").touch()
    press(app, "RIGHT", "ENTER")
    if app.screen.worker:
        app.screen.worker.join(2)
    app.step(0)
    assert "USB device changed" in screen_text(app, drawn)
    assert not rig.bus.ports and not scout.heard


def test_leaving_mid_check_releases_the_port_and_discards_completion(tmp_path, monkeypatch):
    app, rig, scout = factory_app(tmp_path)
    open_check(app)
    screen = app.screen
    started = threading.Event()
    receive = scout.receive

    def pause(data):
        receive(data)
        started.set()
        screen.cancel.wait(2)

    monkeypatch.setattr(scout, "receive", pause)
    press(app, "ENTER", "RIGHT", "ENTER")
    assert started.wait(1)
    press(app, "ESC")
    assert isinstance(app.screen, ScoutMenu)
    assert screen.cancel.is_set() and screen.status is None and not screen.worker.is_alive()
    assert scout.commands == ["PING"] and not scout.taken
    assert hardware.port_holder(rig.path("ttyACM0")) is None


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max", "desktop", "hackberry", None])
def test_scout_check_shortcut_is_absent_on_other_platforms(tmp_path, monkeypatch, drawn, profile):
    if profile is None:
        monkeypatch.delattr(Display, "profile")
    else:
        monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", {"st7735-128": 128, "st7789-240": 240, "r36max": 720}.get(profile, 320),
                        raising=False)
    app, rig, scout = factory_app(tmp_path)
    assert not app.cardputer
    app.open("Node")
    menu = app.screen
    assert isinstance(menu, node_screen.NodeMenu)
    assert not any(key == "S" for key, _ in menu.hints(app))
    assert "Scout" not in screen_text(app, drawn)
    press(app, "S")
    assert app.screen is menu and rig.bus.ports == [] and scout.heard == b""
