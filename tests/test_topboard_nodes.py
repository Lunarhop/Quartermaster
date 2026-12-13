"""A powered, explicitly selected C5 uses the existing observation protocol over hardware UART."""

import os
from types import SimpleNamespace

import pytest

from quartermaster.nodes import esp32
from quartermaster.system import hardware
from tests.fakes import Clock, FakeBus, FakeNode, Talker

NODE_ID = "a0b1c2d3e4f5"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    clock = Clock()
    bus = FakeBus(clock)
    path = os.path.realpath(tmp_path / "ttyS0")
    powered = [False]
    board = SimpleNamespace(node_enabled=True, node_port=lambda: path if powered[0] else None)
    rails = SimpleNamespace(on=lambda *_: pytest.fail("automatic top power"),
                            restore=lambda *_: pytest.fail("automatic top power restoration"))
    manager = esp32.NodeManager({"country": "US"}, bus.factory, clock=clock, threads=False, rails=rails)
    manager.use_adapter(board)
    monkeypatch.setattr(manager, "_present", lambda: {})
    yield SimpleNamespace(clock=clock, bus=bus, path=path, powered=powered, board=board, manager=manager)
    manager.stop()
    manager._top_off()
    hardware.forget_ports([path])


def test_c5_uart_discovery_waits_for_power_and_does_not_touch_modem_lines(rig):
    c5 = rig.bus.add(rig.path, FakeNode(NODE_ID, clock=rig.clock))
    rig.manager.scan()
    assert not rig.bus.ports and not rig.manager.found()
    rig.powered[0] = True
    rig.manager.scan()
    assert rig.manager.node(NODE_ID)["top_port"] and rig.manager.node(NODE_ID)["connected"]
    port = rig.bus.ports[0]
    assert port.baudrate == 921600 and port.exclusive
    assert port.events == [("open", 921600), (True, True)]
    assert c5.resets == 0 and "HELLO" in c5.commands
    assert not rig.manager.top_error
    rig.powered[0] = False
    rig.manager.scan()
    assert port.is_open is False and not rig.manager.found()
    rig.powered[0] = True
    rig.manager.scan()
    assert rig.manager.node(NODE_ID)["connected"]


def test_uart_c5_wifi_and_bluetooth_reach_the_existing_sinks(rig):
    c5 = rig.bus.add(rig.path, FakeNode(NODE_ID, clock=rig.clock))
    rig.powered[0] = True
    rig.manager.scan()
    rig.manager.add(NODE_ID, "BabelFin C5")
    rig.manager.configured[0]["ble"] = True
    wifi, ble = [], []
    rig.manager.attach("bench", lambda rows, adapter: wifi.extend(rows), ble.extend, ble=True)
    for _ in range(20):
        rig.manager.pump()
        rig.clock.advance(0.2)
    assert c5.running
    assert c5.wifi("AA:BB:CC:DD:EE:01", channel=6, ssid=b"Bench network")
    assert c5.ble("AA:BB:CC:DD:EE:02", name=b"Bench beacon")
    for _ in range(20):
        rig.manager.pump()
        rig.clock.advance(0.2)
    assert wifi and ble
    assert wifi[0]["ssid"] == "Bench network"


@pytest.mark.parametrize("device,error", [("marauder", "No Quartermaster Node reply"),
                                         ("newer", "Unsupported Node protocol")])
def test_wrong_protocol_does_not_become_an_active_node(rig, device, error):
    radio = Talker(b"Marauder ready\n") if device == "marauder" else FakeNode(NODE_ID, clock=rig.clock, protocol=9)
    rig.bus.add(rig.path, radio)
    rig.powered[0] = True
    rig.manager.scan()
    assert not rig.manager.found() and not rig.manager.dragons
    assert rig.manager.top_error == error
    assert not rig.bus.ports[0].is_open
    if device == "marauder":
        assert radio.heard == b"#HELLO*42\n"


def test_adapter_settings_keep_usb_node_discovery(rig, monkeypatch, tmp_path):
    usb_path = os.path.realpath(tmp_path / "ttyACM0")
    rig.bus.add(usb_path, FakeNode(NODE_ID, clock=rig.clock))
    monkeypatch.setattr(rig.manager, "_present", lambda: {usb_path: ("ttyACM0", usb_path)})
    monkeypatch.setattr(hardware, "usb_id_of", lambda *_: hardware.NODE_NATIVE)
    rig.manager.scan()
    assert rig.manager.node(NODE_ID)["connected"] and not rig.manager.node(NODE_ID)["top_port"]
