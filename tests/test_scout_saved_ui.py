"""Saved Scout identities keep one explicit connection entry without auto-retry."""

import copy

import pytest

from quartermaster.nodes.scout_managed import FirmwareProfile, RECOVERY_MARK
from quartermaster.system import hardware
from quartermaster.ui import scout_gpio, scout_link, screens
from tests.fakes import FakeNode
from tests.test_nodes import BRIDGE, NATIVE, ONE, TWO
from tests.test_ui import node_app, press, screen_text


@pytest.fixture(autouse=True)
def passive_hardware(monkeypatch):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **kwargs: True)
    monkeypatch.setattr(scout_gpio.scout_gpio, "check", lambda **kwargs: pytest.fail("Unexpected GPIO check"))
    yield
    hardware._held.clear()
    hardware._marks.clear()


def disconnected(tmp_path, *, second_scout=False):
    ports = {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5")),
             "ttyUSB1": ("1a86:55d4", BRIDGE, FakeNode(TWO, board="scout-c5" if second_scout else "c5"))}
    app, rig = node_app(tmp_path, ports=ports, configured=(ONE, TWO))
    for device in rig.devices.values():
        device.unplug()
    rig.settle()
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                         clock_rate_error_ppm=10000, expected_factory_id=ONE)
    return app, rig


def test_disconnected_scout_reuses_saved_row_and_keeps_generic_c5(tmp_path, monkeypatch, drawn):
    app, rig = disconnected(tmp_path)
    before, entries, opened = copy.deepcopy(app.cfg), rig.manager.entries(), len(rig.bus.ports)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Navigation must not connect"))
    app.open_nodes()
    rows = app.screen.rows(app)
    assert [(kind, node["id"]) for kind, node in rows] == [("known", ONE), ("known", TWO)]
    assert not any(node["connected"] for _, node in rows)
    text = screen_text(app, drawn)
    assert "Disconnected" in text and "Not plugged in" in text
    assert "Connect C5" in text and "Top connector" in text
    press(app, "ENTER")
    assert isinstance(app.screen, screens.NodeDetail) and app.screen.node_id == ONE
    assert "Disconnected" in screen_text(app, drawn)
    assert app.screen.actions(app.screen.node(app), app)[0][0] == "connect"
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink) and app.screen.worker is None
    assert ("OK", "Connect C5") in app.screen.hints(app)
    assert app.cfg == before and rig.manager.entries() == entries and len(rig.bus.ports) == opened


def test_shortcut_focuses_saved_identity_without_duplicate_accessory(tmp_path):
    app, _ = disconnected(tmp_path)
    app.open("Node")
    press(app, "S")
    assert isinstance(app.screen, screens.Nodes)
    assert app.screen.rows(app)[app.screen.index][1]["id"] == ONE
    assert len(app.screen.rows(app)) == 2


def test_different_scout_identities_are_never_merged_or_misbound(tmp_path):
    app, _ = disconnected(tmp_path, second_scout=True)
    rows = screens.Nodes.rows(app)
    assert [node["id"] for _, node in rows] == [ONE, TWO]
    assert scout_gpio.reconnect_available(app, rows[0][1])
    assert not scout_gpio.reconnect_available(app, rows[1][1])
    assert len(app.nodes.entries()) == 2


def test_new_bound_scout_keeps_its_entry_when_only_a_different_scout_is_saved(tmp_path):
    ports = {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5"))}
    app, rig = node_app(tmp_path, ports=ports, configured=(ONE,))
    rig.devices["ttyACM0"].unplug()
    rig.settle()
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                         clock_rate_error_ppm=10000, expected_factory_id=TWO)
    before = copy.deepcopy(app.cfg)
    app.open("Node")
    press(app, "S")
    rows = app.screen.rows(app)
    assert [(kind, node and node["id"]) for kind, node in rows] == [("scout-gpio", None), ("known", ONE)]
    assert rows[app.screen.index][0] == "scout-gpio"
    assert not scout_gpio.saved_gpio_available(app, app.nodes.node(ONE))
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink) and app.screen.worker is None
    assert app.cfg == before and len(app.nodes.entries()) == 1


def test_saved_name_does_not_establish_scout_identity(tmp_path):
    app, rig = node_app(tmp_path, ports={}, configured=(ONE, TWO))
    rig.manager.rename(ONE, "Scout Cap")
    rows = screens.Nodes.rows(app)
    assert [kind for kind, _ in rows] == ["scout-gpio", "known", "known"]
    assert not scout_gpio.scout_nodes(app, [node for _, node in rows if node])


def test_profile_identity_can_focus_its_saved_row_after_app_restart(tmp_path):
    app, _ = node_app(tmp_path, ports={}, configured=(ONE, TWO))
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                         clock_rate_error_ppm=10000, expected_factory_id=ONE)
    assert [node["id"] for _, node in screens.Nodes.rows(app)] == [ONE, TWO]
    assert scout_gpio.reconnect_available(app, app.nodes.node(ONE))
    assert not scout_gpio.reconnect_available(app, app.nodes.node(TWO))


def test_factory_status_remains_reachable_on_saved_disconnected_scout(tmp_path):
    app, _ = disconnected(tmp_path)
    app._scout_profile = None
    app.open_nodes()
    assert len(app.screen.rows(app)) == 2
    press(app, "ENTER")
    assert app.screen.actions(app.screen.node(app), app)[0][0] == "scout-check"
    press(app, "ENTER")
    assert isinstance(app.screen, scout_gpio.ScoutGPIO) and app.screen.worker is None


def test_quarantined_scout_shows_recovery_without_connect_or_retry(tmp_path, monkeypatch, drawn):
    app, _ = disconnected(tmp_path)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Quarantined port must not reconnect"))
    app.open_nodes()
    press(app, "ENTER", "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    text = screen_text(app, drawn)
    assert "recovery before reconnecting" in text and "Not connected" in text
    assert ("OK", "Connect C5") not in app.screen.hints(app)
    press(app, "ENTER")
    assert app.screen.worker is None and hardware.port_mark(scout_gpio.scout_gpio.PORT) == RECOVERY_MARK


def test_saved_scout_connection_action_is_cardputer_only(tmp_path):
    app, _ = disconnected(tmp_path)
    app.cardputer = False
    node = app.nodes.node(ONE)
    assert not scout_gpio.reconnect_available(app, node)
    assert "connect" not in {key for key, _, _ in screens.NodeDetail.actions(node, app)}
    assert all(kind != "scout-gpio" for kind, _ in screens.Nodes.rows(app))
