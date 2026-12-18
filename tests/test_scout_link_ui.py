"""Managed Scout connection is explicit, cancellable and platform-scoped."""

import threading
import time

import pytest

from quartermaster.nodes.scout_managed import FirmwareProfile, RECOVERY_MARK
from quartermaster.system import hardware
from quartermaster.ui import scout_gpio, scout_link, screens
from tests.test_scout_gpio_ui import app_with_nodes
from tests.test_ui import press, screen_text


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = app_with_nodes(tmp_path)
    return app, rig


def enable(app):
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                        clock_rate_error_ppm=10000, allow_historical_placement=True)


def settle(app, screen):
    deadline = time.monotonic() + 3
    while screen.worker is not None and time.monotonic() < deadline:
        app.step(0)
        time.sleep(.005)
    assert screen.worker is None


def test_default_application_keeps_factory_page_and_never_opens_a_port(rig, monkeypatch):
    app, rig = rig
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Unexpected connect"))
    app.open_nodes()
    press(app, "ENTER")
    assert isinstance(app.screen, scout_gpio.ScoutGPIO)
    assert not rig.bus.ports and app._scout_profile is None


def test_reviewed_profile_offers_connect_without_communicating(rig, drawn, monkeypatch):
    app, rig = rig
    enable(app)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Render must be passive"))
    app.open_nodes()
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    assert ("OK", "Connect C5") in app.screen.hints(app)
    assert "Host GPS" in screen_text(app, drawn)
    assert not rig.bus.ports


@pytest.mark.parametrize("accepted,cardputer", [(False, True), (True, False)])
def test_profile_acceptance_cannot_override_platform_scope(rig, accepted, cardputer):
    app, _ = rig
    enable(app)
    if not accepted:
        app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1")
    app.cardputer = cardputer
    assert not scout_link.available(app)


@pytest.mark.parametrize("recovery", [False, True])
def test_connection_returns_to_managed_nodes_and_preserves_gps(rig, monkeypatch, recovery):
    app, _ = rig
    enable(app)
    if recovery:
        hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    before = app.gps.snapshot()
    calls = []
    monkeypatch.setattr(app.nodes, "connect_scout", lambda connector: calls.append(connector) or "112233445566")
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    press(app, "ENTER")
    settle(app, page)
    assert len(calls) == 1 and isinstance(app.screen, screens.Nodes)
    assert calls[0].rails is getattr(app.gps, "rails", None)
    assert calls[0].recovery is recovery
    assert "top connector" in app.toast_text
    assert app.gps.snapshot() == before


@pytest.mark.parametrize("recovery", [False, True])
def test_pending_connection_blocks_scan_and_flash_then_cancels(rig, monkeypatch, recovery):
    app, _ = rig
    enable(app)
    if recovery:
        hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    entered, release = threading.Event(), threading.Event()
    disconnects = []

    def connect(connector):
        entered.set()
        release.wait(2)
        raise ValueError("Cancelled")

    monkeypatch.setattr(app.nodes, "connect_scout", connect)
    monkeypatch.setattr(app.nodes, "disconnect_scout", lambda: disconnects.append(True))
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    press(app, "ENTER")
    try:
        assert entered.wait(1)
        assert "Scout connection" in app.flash_blocked()
        assert app.start_wardrive() is False
        app.start_recon()
        assert not app.wardriving and not app.recon_running
        press(app, "ESC")
        assert page.cancel.is_set() and scout_link.busy(app)
    finally:
        release.set()
        page.worker.join(2)
    app.step(0)
    assert disconnects and not scout_link.busy(app)
    assert isinstance(app.screen, screens.Nodes)


def test_failed_connection_does_not_claim_ready_or_change_settings(rig, monkeypatch, drawn):
    app, _ = rig
    enable(app)
    before = dict(app.cfg)

    def fail(connector):
        raise ValueError("Different firmware")

    monkeypatch.setattr(app.nodes, "connect_scout", fail)
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    press(app, "ENTER")
    settle(app, page)
    text = screen_text(app, drawn)
    assert "Not connected" in text and "Could not connect" in text
    assert "Scanning" not in text and app.cfg == before


def test_link_status_renders_cached_counters_without_requesting_io(rig, monkeypatch, drawn):
    app, _ = rig
    node = app.nodes.node("112233445566")
    node.update(connected=True, board="scout-c5", transport="scout-gpio-poll-v2",
                transport_status={"sampled_at": time.monotonic(), "queued": 3, "capacity_refusals": 8,
                                  "abandoned": 0, "invalid": 0, "unplaced": 2, "rejected": 1})
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Cached page cannot connect"))
    app.push(scout_link.ScoutLinkStatus(node["id"]))
    text = screen_text(app, drawn)
    assert "Top connector · Live" in text
    assert "Queue retries are not a lost-record count." in text
    assert "Unplaced · this connection" in text
    assert "Last boot" not in text
    node["transport_status"]["reset_reason"] = 9
    assert "Last boot · Brownout" in screen_text(app, drawn)
    node["transport_status"]["reset_reason"] = 255
    assert "Last boot · Unknown" in screen_text(app, drawn)
    node["transport_status"]["sampled_at"] -= 6
    assert "Last boot" not in screen_text(app, drawn)
    assert ("transport", "GPIO link", "Status") in screens.NodeDetail.actions(node)
    node["transport"] = ""
    assert "transport" not in {key for key, _, _ in screens.NodeDetail.actions(node)}


@pytest.mark.parametrize("sampled", [None, 0.0, "fresh"])
def test_terminal_link_status_never_claims_live_or_waiting(rig, monkeypatch, drawn, sampled):
    app, rig = rig
    node = app.nodes.node("112233445566")
    sampled = time.monotonic() if sampled == "fresh" else sampled
    node.update(connected=True, board="scout-c5", transport="scout-gpio-poll-v2",
                transport_status={"sampled_at": sampled, "queued": 3, "reset_reason": 1})
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    monkeypatch.setattr(hardware, "port_mark", lambda _: RECOVERY_MARK)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Render cannot retry"))
    app.push(scout_link.ScoutLinkStatus(node["id"]))
    before, gps, ports = dict(app.cfg), app.gps.snapshot(), len(rig.bus.ports)
    text = screen_text(app, drawn)
    assert "Connection interrupted" in text and "Recovery required. No automatic retry." in text
    assert "Live" not in text and "Waiting" not in text and "Last boot" not in text
    assert ("No cached status is available." if sampled is None else
            "Counters show the last verified status.") in text
    assert node["transport_status"]["queued"] == 3
    assert app.cfg == before and app.gps.snapshot() == gps and len(rig.bus.ports) == ports


def test_terminal_placeholder_offers_only_explicit_recovery_without_render_io(rig, monkeypatch, drawn):
    app, rig = rig
    enable(app)
    monkeypatch.setattr(hardware, "port_mark", lambda _: RECOVERY_MARK)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Must remain blocked"))
    app.open_nodes()
    assert scout_gpio.last_check_word(app)[0] == "Interrupted"
    assert "Recovery required" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    assert "Interrupted" in screen_text(app, drawn)
    assert ("OK", "Recover C5") in app.screen.hints(app)
    assert app.screen.worker is None and not rig.bus.ports


def test_recovery_remains_blocked_until_recording_and_other_work_finish(rig, monkeypatch, drawn):
    app, _ = rig
    enable(app)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    monkeypatch.setattr(app, "flash_blocked", lambda: "Stop + save first")
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Recording owns the radios"))
    app.push(scout_link.ScoutLink())
    assert ("OK", "Recover C5") not in app.screen.hints(app)
    assert "Stop + save first" in screen_text(app, drawn)
    press(app, "ENTER")
    assert app.screen.worker is None


def test_terminal_status_labels_fit_cardputer_screen():
    from quartermaster.ui.gfx import Canvas, W, font
    canvas = Canvas()
    for words in ("Recovery required. No automatic retry.", "Counters show the last verified status.",
                  "No cached status is available.", "Saved node settings are unchanged."):
        assert canvas.text_width(words, font("ui", 9)) <= W - 20
    assert canvas.text_width("Connection interrupted", font("bold", 11)) <= W - 20
    assert canvas.text_width("Interrupted", font("bold", 10)) <= W - 105
    assert len(canvas.wrap("Connection stopped after a transport error. Recovery is required.",
                           W - 20, font("ui", 10))) <= 3
    for label in scout_link._FAILURES.values():
        assert canvas.text_width("Last fault · " + label, font("ui", 9)) <= W - 20


@pytest.mark.parametrize("reason", ["write-timeout", "reply-timeout", "clock-timeout", "invalid-reply", "untrusted text"])
def test_cached_failure_displays_only_fixed_labels_without_io(rig, monkeypatch, drawn, reason):
    app, _ = rig
    node = app.nodes.node("112233445566")
    node.update(connected=False, board="scout-c5", transport="scout-gpio-poll-v2",
                transport_status={"failure_reason": reason})
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Cached status cannot open a port"))
    app.push(scout_link.ScoutLinkStatus(node["id"]))
    text = screen_text(app, drawn)
    assert "untrusted text" not in text
    if reason in scout_link._FAILURES:
        assert "Last fault · " + scout_link._FAILURES[reason] in text
    else:
        assert "No cached status is available." in text
