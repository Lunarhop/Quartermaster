"""Adapter ownership must exclude other pin users without changing the default profile."""

import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from quartermaster.logbook.gnss import GPS
from quartermaster.lora import radios, sx1262, topusb, usbstick
from quartermaster.nodes.esp32 import NodeManager
from quartermaster.system import config, hardware
from quartermaster.system.topboard import BOARDS, TopBoard


def board_files(tmp_path, selected="babelfin"):
    switch, supply = tmp_path / "route", tmp_path / "power"
    switch.write_text("255")
    supply.write_text("255")
    return TopBoard(selected, switch=switch, supply=supply)


@pytest.mark.parametrize("selected,cardputer", [("standard", True), ("unknown", True), ("babelfin", False),
                                               ("cardconverter-v2", False)])
def test_normal_and_diy_profiles_never_touch_the_connector(tmp_path, selected, cardputer):
    board = TopBoard(selected, module="c5-node", cardputer=cardputer, switch=tmp_path / "route", supply=tmp_path / "power")
    assert not board.active
    assert not board.node_enabled and board.node_port() is None
    board.prepare()
    board.status()
    assert not board.set_power(True)
    board.close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("selected", ["babelfin", "cardconverter-v2"])
def test_adapter_takes_gpio_only_after_power_off_and_never_auto_powers(tmp_path, monkeypatch, selected):
    board = board_files(tmp_path, selected)
    routed = []
    original = hardware.set_top_usb

    def route(on, switch, supply):
        assert supply.read_text() == "0"
        routed.append(on)
        return original(on, switch, supply)
    monkeypatch.setattr(hardware, "set_top_usb", route)
    assert board.prepare()
    assert routed == [False]
    assert board.status() == {"route": "GPIO", "power": "Off", "ready": True, "error": ""}
    assert board.set_power(True)
    assert board.status()["power"] == "On"
    board.prepare()  # Background calls must not reset an explicitly powered board.
    assert board.status()["power"] == "On"
    board.close()
    assert board.supply.read_text() == "0"
    assert board.switch.read_text() == "0"


def test_power_off_failure_prevents_gpio_reroute(tmp_path, monkeypatch):
    board = board_files(tmp_path)
    board.supply.unlink()
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("must not change routing"))
    assert not board.prepare()
    assert not board.set_power(True)
    assert board.switch.read_text() == "255"
    assert not board.supply.exists()


@pytest.mark.parametrize("answer", [False, True])
def test_failed_or_unconfirmed_route_cannot_enable_power(tmp_path, monkeypatch, answer):
    board = board_files(tmp_path)
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: answer)
    assert not board.prepare()
    assert not board.set_power(True)
    assert board.supply.read_text() == "0"
    assert not board.ready


def test_unknown_route_cannot_be_created_or_used(tmp_path):
    board = board_files(tmp_path)
    board.switch.unlink()
    assert not board.prepare()
    assert not board.set_power(True)
    assert not board.switch.exists()
    assert board.supply.read_text() == "0"


def test_external_route_change_requires_explicit_retry_with_power_off(tmp_path):
    board = board_files(tmp_path)
    assert board.prepare()
    board.switch.write_text("255")
    assert not board.set_power(True)
    assert board.supply.read_text() == "0"
    board.prepare()
    assert board.switch.read_text() == "255"
    assert board.prepare(retry=True)
    assert board.status()["power"] == "Off"


def test_write_or_readback_error_is_not_reported_as_success(tmp_path, monkeypatch):
    board = board_files(tmp_path)
    assert board.prepare()
    original = Path.write_text

    def fail(path, data, *args, **kwargs):
        if path == board.supply and data == "1":
            raise PermissionError("read only")
        return original(path, data, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", fail)
    assert not board.set_power(True)
    assert board.status()["power"] == "Off"
    assert board.error


def test_reserved_cap_cannot_be_opened_through_any_discovery_or_fallback(tmp_path):
    spi = tmp_path / "spi"
    spi.touch()
    cap = sx1262.Cap(spi=spi, reserved=True, radio=lambda *_: pytest.fail("cap radio constructed"))
    for wanted in (True, False):
        cap.start(wanted)
        cap.look()
        assert not cap.look_again()
        assert cap.state == sx1262.ABSENT and not cap.found
    with pytest.raises(sx1262.RadioError):
        cap.radio()
    lora = radios.Lora(cap, find=lambda: [])
    with pytest.raises(sx1262.RadioError):
        lora.radio()
    usb = topusb.TopUsb(cap, switch=lambda *_: pytest.fail("USB route changed"), reserved=True)
    usb.set(True)
    cap.state = sx1262.OFF  # LoRa-off must not cause TopUsb's separate cap probe.
    usb.sync()
    assert usb._probe is None and not usb.on


def test_reserved_cap_keeps_usb_lora_available():
    stick = usbstick.Stick("1-1", 1, 5, "MESHSTICK 1262", "test", "meshstick")
    cap = sx1262.Cap(reserved=True)
    lora = radios.Lora(cap, find=lambda: [stick], radio_class=lambda item: SimpleNamespace(stick=item, open=lambda: None))
    assert lora.kind == "stick" and lora.cardputer
    radio = lora.radio()
    assert radio.stick == stick
    radio.open()
    assert lora.found


@pytest.mark.parametrize("source,expected", [("auto", ["/dev/ttyACM0", "/dev/ttyUSB0"]),
                                            ("/dev/ttyS0", []), ("/dev/ttyAMA0", []),
                                            ("/dev/serial0", []), ("/dev/ttyACM0", ["/dev/ttyACM0"])])
def test_adapter_gps_excludes_uart_even_when_selected_explicitly(source, expected):
    paths = ["/dev/ttyS0", "/dev/ttyACM0", "/dev/ttyUSB0", "/dev/ttyAMA0", "/dev/serial0"]
    gps = GPS(source, candidates=lambda: [{"path": path} for path in paths], allow_uart=False)
    assert [port["path"] for port in gps._ports()] == expected


def test_adapter_keeps_usb_symlinks_and_gpsd(monkeypatch):
    monkeypatch.setattr("quartermaster.logbook.gnss.os.path.realpath", lambda _: "/dev/ttyACM0")
    gps = GPS("/dev/serial/by-id/receiver", allow_uart=False)
    assert gps._ports()[0]["path"] == gps.mode
    gps.mode = "gpsd"
    gps._gpsd = lambda _: True
    gps._serial = lambda _: pytest.fail("gpsd should retain its own connection")
    assert gps._search(None)


def test_reserved_node_uart_cannot_be_reenabled():
    nodes = NodeManager({"top_port": "node"}, top_reserved=True,
                        top_port=lambda: pytest.fail("UART discovered"), threads=False)
    assert not nodes.top_on
    nodes.set_top_port(True)
    assert not nodes.top_on and nodes._top() is None
    nodes.top_on = True  # Even a stale preference cannot bypass the transport guard.
    assert nodes._top() is None


def test_board_setting_round_trip_keeps_existing_preferences(tmp_path):
    path = tmp_path / "settings.json"
    cfg = config.load(path)
    assert cfg["top_board"] == "standard"
    assert next(item[2] for item in config.SETTINGS if item[0] == "top_board") == list(BOARDS)
    cfg.update(top_board="babelfin", top_usb=True, top_port="node", gps_source="/dev/ttyS0")
    config.save(cfg, path)
    loaded = config.load(path)
    assert all(loaded[key] == cfg[key] for key in ("top_board", "top_usb", "top_port", "gps_source"))


def test_probe_respects_adapter_without_changing_hardware(monkeypatch, capsys):
    from quartermaster.__main__ import main
    monkeypatch.setattr(config, "load", lambda: {"top_board": "babelfin"})
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: [])
    requested = []
    monkeypatch.setattr(hardware, "gps_candidates", lambda **kw: requested.append(kw) or [])
    monkeypatch.setattr(usbstick, "find", lambda: [])
    monkeypatch.setattr(sx1262.Cap, "start", lambda *_: pytest.fail("cap probed"))
    monkeypatch.setattr(TopBoard, "prepare", lambda *_: pytest.fail("probe changed hardware"))
    previous_umask = os.umask(0o077)
    try:
        assert main(["--probe"]) == 0
    finally:
        os.umask(previous_umask)
    assert requested == [{"cardputer": False}]
    assert "BabelFin selected" in capsys.readouterr().out


def test_node_uart_requires_module_selection_power_and_gpio_route(tmp_path, monkeypatch):
    board = board_files(tmp_path)
    board.uart = lambda: pytest.fail("UART reached without explicit module and power")
    assert board.node_port() is None
    board.node_enabled = True
    assert board.node_port() is None
    assert board.prepare()
    assert board.node_port() is None
    assert board.set_power(True)
    board.switch.write_text("255")
    assert board.node_port() is None


@pytest.mark.parametrize("console,allowed", [("console=tty1", True), ("console=serial0,115200", False),
                                           ("console=ttyS0,115200", False), ("console=/dev/ttyS0,115200", False)])
def test_node_uart_excludes_kernel_console(tmp_path, monkeypatch, console, allowed):
    board = board_files(tmp_path)
    board.node_enabled = True
    port = tmp_path / "ttyS0"
    board.uart = lambda: str(port)
    board.cmdline = tmp_path / "cmdline"
    board.cmdline.write_text(console.replace("/dev/ttyS0", str(port)))
    assert board.prepare() and board.set_power(True)
    original = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, *a, **kw: SimpleNamespace(st_mode=stat.S_IFCHR)
                        if path == port else original(path, *a, **kw))
    assert bool(board.node_port()) == allowed
    if not allowed:
        assert board.error == "UART is a kernel console"


def test_node_uart_rejects_regular_files_and_unknown_console_state(tmp_path, monkeypatch):
    board = board_files(tmp_path)
    board.node_enabled = True
    port = tmp_path / "ttyS0"
    port.touch()
    board.uart = lambda: str(port)
    board.cmdline = tmp_path / "absent-cmdline"
    assert board.prepare() and board.set_power(True)
    assert board.node_port() is None
    original = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, *a, **kw: SimpleNamespace(st_mode=stat.S_IFCHR)
                        if path == port else original(path, *a, **kw))
    assert board.node_port() is None
    assert board.error == "Cannot verify UART availability"
