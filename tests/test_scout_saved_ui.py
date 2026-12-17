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


def test_quarantined_saved_scout_offers_explicit_recovery_without_render_io(tmp_path, monkeypatch, drawn):
    app, _ = disconnected(tmp_path)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Quarantined port must not reconnect"))
    before, gps = copy.deepcopy(app.cfg), app.gps.snapshot()
    app.open_nodes()
    text = screen_text(app, drawn)
    assert "Interrupted" in text and "Recovery required" in text
    assert "Not plugged in" in text  # ordinary disconnected USB node is unchanged
    press(app, "ENTER")
    text = screen_text(app, drawn)
    assert "Interrupted" in text and "Recovery required" in text and "Connection status" in text
    assert "Disconnected" not in text and "Connect C5" not in text
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    text = screen_text(app, drawn)
    assert "recover the C5 connection" in " ".join(text.split()) and "Interrupted" in text
    assert "Not connected" not in text and "Host GPS" in text
    assert ("OK", "Connect C5") not in app.screen.hints(app)
    assert ("OK", "Recover C5") in app.screen.hints(app)
    assert app.screen.worker is None and hardware.port_mark(scout_gpio.scout_gpio.PORT) == RECOVERY_MARK
    assert app.cfg == before and app.gps.snapshot() == gps


def test_recovery_status_only_applies_to_the_bound_gpio_scout(tmp_path):
    app, _ = disconnected(tmp_path, second_scout=True)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    one, two = app.nodes.node(ONE), app.nodes.node(TWO)
    assert scout_gpio.recovery_required(app, one)
    assert not scout_gpio.recovery_required(app, two)
    one.update(connected=True, transport="")  # the same board connected by USB
    assert not scout_gpio.recovery_required(app, one)
    one.update(connected=False, wireless=True)
    assert not scout_gpio.recovery_required(app, one)
    app.cardputer = False
    assert not scout_gpio.recovery_required(app) and not scout_gpio.recovery_required(app, two)


def test_recovery_without_bound_identity_needs_actual_gpio_provenance(tmp_path):
    app, _ = disconnected(tmp_path, second_scout=True)
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.2", accepted=True,
                                         clock_rate_error_ppm=10000)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    node = app.nodes.node(ONE)
    assert not scout_gpio.recovery_required(app, node)
    node["transport"] = "scout-gpio-poll-v2"
    assert scout_gpio.recovery_required(app, node)


def test_interrupted_hub_note_does_not_claim_physical_unplug(tmp_path, monkeypatch):
    from quartermaster.ui.screens.nodes import hub_note
    app, _ = disconnected(tmp_path)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    hub = app.nodes.node(ONE)
    hub["hub"] = True
    monkeypatch.setattr(app.nodes, "hub", lambda: hub)
    assert hub_note(app)[0] == "Scout hub link interrupted. Recovery required."
    hub["id"] = TWO
    assert hub_note(app)[0] == "The hub is unplugged. Wireless nodes wait for it."


def test_saved_scout_connection_action_is_cardputer_only(tmp_path):
    app, _ = disconnected(tmp_path)
    app.cardputer = False
    node = app.nodes.node(ONE)
    assert not scout_gpio.reconnect_available(app, node)
    assert "connect" not in {key for key, _, _ in screens.NodeDetail.actions(node, app)}
    assert all(kind != "scout-gpio" for kind, _ in screens.Nodes.rows(app))
