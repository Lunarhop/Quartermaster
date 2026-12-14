from pathlib import Path
import stat
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quartermaster.logbook import gnss
from quartermaster.logbook.gnss import GPS
from quartermaster.system import config, hardware
from quartermaster.ui import screens
from quartermaster.ui.screens.topboard import TopBoardStatus
from tests.test_core import GGA, RMC
from tests.test_topboard import board_files
from tests.test_ui import make_app, screen_text


def gps_board(tmp_path, monkeypatch):
    board = board_files(tmp_path, "palpack")
    port = tmp_path / "ttyAMA0"
    board.uart = lambda: str(port)
    board.cmdline = tmp_path / "cmdline"
    board.cmdline.write_text("console=tty1")
    original = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, *a, **kw: SimpleNamespace(st_mode=stat.S_IFCHR)
                        if path == port else original(path, *a, **kw))
    return board, str(port)


def test_palpack_gpio_is_only_gps_and_requires_route_power_and_no_console(tmp_path, monkeypatch):
    board, port = gps_board(tmp_path, monkeypatch)
    assert board.gps_enabled and not board.node_enabled and board.node_port() is None
    assert board.gps_port() is None
    assert board.prepare() and board.gps_port() is None
    assert board.set_power(True) and board.gps_port() == port
    board.cmdline.write_text("console=serial0,115200")
    assert board.gps_port() is None and "console" in board.error
    board.cmdline.write_text("console=tty1")
    assert board.gps_port() == port
    board.switch.write_text("255")
    assert board.gps_port() is None
    board.switch.write_text("0")
    board.close()
    assert board.gps_port() is None and board.status()["power"] == "Off"


def test_palpack_keeps_saved_stamp_module_and_usb_choices_without_activating_them(tmp_path, drawn):
    app = make_app(tmp_path, top_board="palpack", top_module="c5-node", top_port="node", top_usb=True)
    assert app.top_board.gps_enabled and app.gps.allow_uart
    assert app.gps.uart_guard == app.top_board.gps_port
    assert not app.top_board.node_enabled and not app.nodes.top_on and app.nodes.top_reserved
    assert app.cap.reserved and app.top_usb.reserved
    app.change("gps_source", "/dev/ttyS0")
    assert app.gps.mode == "/dev/ttyS0"
    assert app.cfg["top_port"] == "node" and app.cfg["top_module"] == "c5-node" and app.cfg["top_usb"]
    assert screens.Settings.value(app, "gps_source") == "PALPack GPIO"
    assert screens.Settings.value(app, "top_module") == "USB scanner"
    app.change("top_module", "none")
    assert app.cfg["top_module"] == "c5-node"
    before = app.cfg["gps_power"]
    app.change("gps_power", not before)
    assert app.cfg["gps_power"] == before and not app.nodes.top_on
    app.push(TopBoardStatus())
    text = screen_text(app, drawn)
    assert "C5 via USB; GPS via GPIO UART" in text
    assert "USB may still supply power" in text


def test_palpack_saved_choice_applies_only_next_launch(tmp_path):
    app = make_app(tmp_path)
    app.change("top_board", "palpack")
    assert config.load(tmp_path / "config.json")["top_board"] == "palpack"
    assert not app.top_board.active and not app.top_usb.reserved


def test_guarded_gps_filters_explicit_ports_and_maps_the_connector_choice(monkeypatch):
    allowed = ["/dev/ttyAMA0"]
    guard = lambda: allowed[0]
    candidates = lambda: [{"path": p} for p in ("/dev/ttyAMA0", "/dev/ttyAMA1", "/dev/ttyACM0")]
    gps = GPS(candidates=candidates, uart_guard=guard)
    assert [item["path"] for item in gps._ports()] == ["/dev/ttyAMA0", "/dev/ttyACM0"]
    gps.mode = "/dev/ttyS0"
    assert gps._ports() == [{"path": "/dev/ttyAMA0", "kind": "uart", "label": "GPIO GPS"}]
    gps.mode = "/dev/ttyAMA1"
    assert gps._ports() == []
    allowed[0] = None
    gps.mode = "/dev/ttyS0"
    assert gps._ports() == []
    gps.mode = "auto"
    assert [item["path"] for item in gps._ports()] == ["/dev/ttyACM0"]
    gps.mode = "gpsd"
    gps._gpsd = lambda _: True
    assert gps._search(None)


def test_gpio_route_loss_closes_receiver_and_invalidates_fix_without_waiting_for_timeout(tmp_path, monkeypatch):
    path = str(tmp_path / "ttyAMA0")
    allowed = [path]
    gps = GPS(power=False, uart_guard=lambda: allowed[0])
    port = Mock()
    port.__enter__ = Mock(return_value=port)
    port.__exit__ = Mock(return_value=False)
    serial = SimpleNamespace(Serial=Mock(return_value=port))
    heard = []

    def line():
        if not heard:
            heard.append(True)
            return GGA
        assert gps.snapshot()["valid"]
        allowed[0] = None
        return RMC

    monkeypatch.setattr(gnss, "LineReader", lambda _: SimpleNamespace(line=line))
    monkeypatch.setattr(hardware, "_marks", {})
    assert gps._try(serial, {"path": path, "kind": "uart"}, "auto", threading.Event())
    port.__exit__.assert_called_once()
    assert not gps.snapshot()["valid"] and gps.port is None
    assert hardware.port_mark(path) is None


def test_power_off_cannot_open_uart_even_from_explicit_candidate():
    serial = SimpleNamespace(Serial=Mock(side_effect=AssertionError("UART opened")))
    gps = GPS(uart_guard=lambda: None)
    assert not gps._try(serial, {"path": "/dev/ttyS0"}, "auto", threading.Event())
    serial.Serial.assert_not_called()


def test_palpack_startup_uses_manual_power_and_gated_gpio_candidates(tmp_path, monkeypatch):
    from quartermaster import __main__
    from quartermaster.modes import engine
    from quartermaster.system import topboard
    from quartermaster.ui import app as app_module, display, keys

    board, port = gps_board(tmp_path, monkeypatch)
    monkeypatch.setattr(topboard, "TopBoard", lambda *a, **kw: board)
    monkeypatch.setattr(config, "load", lambda: {"top_board": "palpack"})
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    monkeypatch.setattr(__main__.signal, "signal", lambda *_: None)
    monkeypatch.setattr(display, "FramebufferDisplay", Mock)
    monkeypatch.setattr(keys, "EvdevInput", Mock)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(GPS, "run", lambda self, stopped: stopped.wait(5))
    usb = {"path": "/dev/ttyUSB0", "kind": "usb", "label": "USB GPS"}

    def candidates(*, cardputer):
        assert not cardputer
        return [usb.copy()]

    monkeypatch.setattr(hardware, "gps_candidates", candidates)

    def create(panel, keyboard, gps, cfg, **options):
        assert options["top_board"] is board and options["cap"].reserved
        assert not gps.rails.paths and gps.allow_uart and gps.uart_guard == board.gps_port
        assert gps._ports() == [usb]
        assert board.set_power(True)
        assert {entry["path"] for entry in gps._ports()} == {usb["path"], port}
        assert options["hw"]._gps_ports == gps.candidates
        return Mock(logs_dir=tmp_path)

    monkeypatch.setattr(app_module, "App", create)
    assert __main__.main(["--no-splash"]) == 0
    assert board.status()["power"] == "Off"


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max"])
def test_palpack_setting_on_a_diy_profile_cannot_enable_connector_access(tmp_path, monkeypatch, profile):
    from tests.fakes import Display
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path, top_board="palpack", top_module="c5-node")
    assert not app.top_board.active and not app.top_board.gps_enabled
    assert app.top_board.gps_port() is None and app.top_board.node_port() is None
