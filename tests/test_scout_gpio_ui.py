"""Scout GPIO status stays explicit, Cardputer-only and separate from GPS/nodes."""

import copy
import threading
import time
from types import SimpleNamespace

import pytest

from quartermaster.system import hardware
from quartermaster.ui import node_screen, scout_gpio as ui, screens
from quartermaster.ui.scout_usb import ScoutUSB
from tests.fakes import Boards, Display, FakeNode
from tests.test_nodes import NATIVE, ONE, Rig
from tests.test_ui import make_app, node_app, press, screen_text


@pytest.fixture(autouse=True)
def no_physical_gpio_checks(monkeypatch):
    calls = []

    def forbidden(**kwargs):
        calls.append(kwargs)
        raise AssertionError("UI tests must inject a Scout checker; never access host GPIO")

    monkeypatch.setattr(ui.scout_gpio, "check", forbidden)
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: False)
    yield calls
    hardware._held.clear()
    hardware._marks.clear()


def app_with_nodes(tmp_path):
    rig = Rig(tmp_path / "bus", {})
    app = make_app(tmp_path, manager=rig.manager, hw=Boards(), country="US", country_set=True,
                   gps_source="/dev/serial0", gps_baud=9600)
    return app, rig


def verified():
    return SimpleNamespace(version="1.1.0", transport="Top GPIO", quiet_confirmed=True,
                           quiet_release_byte=False)


def open_gpio(app, *, checker=None, clock=time.monotonic):
    screen = ui.ScoutGPIO(checker=checker, clock=clock)
    app.push(screen)
    return screen


def finish(app, screen):
    deadline = time.monotonic() + 3
    while screen.worker is not None and time.monotonic() < deadline:
        app.step(0)
        time.sleep(0.005)
    assert screen.worker is None, "Status worker did not finish"


def test_node_menu_and_both_transport_pages_are_passive(tmp_path, drawn, no_physical_gpio_checks):
    app, rig = app_with_nodes(tmp_path)
    before = copy.deepcopy(app.cfg)
    app.open("Node")
    assert ("S", "Scout Cap") in app.screen.hints(app)
    press(app, "S")
    assert isinstance(app.screen, ui.ScoutMenu)
    text = screen_text(app, drawn)
    assert "Top connector" in text and "USB connection" in text
    press(app, "ENTER")
    assert isinstance(app.screen, ui.ScoutGPIO)
    assert "Not checked" in screen_text(app, drawn)
    press(app, "ESC", "DOWN", "ENTER")
    assert isinstance(app.screen, ScoutUSB)
    assert not no_physical_gpio_checks and not rig.bus.ports and app.cfg == before


def test_settings_has_explicit_cardputer_only_status_action(tmp_path, drawn, no_physical_gpio_checks):
    assert "scout_status" not in {item[0] for item in screens.Settings().items}
    assert "scout_status" not in {item[0] for item in screens.Settings(cardputer="cardputer").items}
    assert "scout_status" not in {item[0] for item in screens.Settings(diy=True, cardputer=True).items}
    app, rig = app_with_nodes(tmp_path)
    before = copy.deepcopy(app.cfg)
    app.open("Settings")
    screen = app.screen
    screen.index = next(index for index, row in enumerate(screen.items) if row[0] == "scout_status")
    assert "Scout Cap status" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, ui.ScoutMenu)
    assert not no_physical_gpio_checks and not rig.bus.ports and app.cfg == before


def test_prepared_gpio_slot_appears_under_my_nodes_without_registering_a_node(tmp_path, drawn, monkeypatch,
                                                                           no_physical_gpio_checks):
    presence = []

    def configured(**kwargs):
        presence.append(kwargs)
        return True

    monkeypatch.setattr(ui.scout_gpio, "configured", configured)
    app, rig = app_with_nodes(tmp_path)
    before = copy.deepcopy(app.cfg)
    app.open("Node")
    assert "1 device" in screen_text(app, drawn)
    assert node_screen.tile(app)[0] == "Scout Cap"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Nodes)
    assert app.screen.rows(app) == [("scout-gpio", None)]
    text = screen_text(app, drawn)
    assert "Scout Cap" in text and "Factory GPIO" in text and "Check" in text
    assert "Ready" not in text and "Scanning" not in text and "No nodes yet" not in text
    assert presence == [{"cardputer": True}]
    assert app.cfg == before and not app.nodes.known() and not app.nodes.found()
    assert not rig.bus.ports and not no_physical_gpio_checks


def test_nodes_row_opens_details_and_retains_last_check_without_persisting_a_node(tmp_path, drawn, monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = app_with_nodes(tmp_path)
    app.save()
    before = copy.deepcopy(app.cfg)
    saved = (tmp_path / "config.json").read_bytes()
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    assert isinstance(page, ui.ScoutGPIO)
    assert "ESP32-C5" in screen_text(app, drawn)
    checks = []

    def checker(**kwargs):
        checks.append(kwargs)
        return verified()

    page.checker = checker
    press(app, "ENTER")
    finish(app, page)
    press(app, "ESC")
    assert isinstance(app.screen, screens.Nodes)
    text = screen_text(app, drawn)
    assert "Last verified" in text and "Factory GPIO" in text
    assert "Ready" not in text and "Scanning" not in text
    press(app, "ENTER")
    text = screen_text(app, drawn)
    assert "Pingequa 1.1.0" in text and "Verified at last check" in text
    assert len(checks) == 1 and app.cfg == before and not rig.bus.ports
    assert (tmp_path / "config.json").read_bytes() == saved
    assert not rig.manager.known() and not rig.manager.found()


def test_node_and_settings_shortcuts_focus_the_same_scout_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, _ = app_with_nodes(tmp_path)
    app.open("Node")
    press(app, "S")
    assert isinstance(app.screen, screens.Nodes)
    assert app.screen.rows(app)[app.screen.index][0] == "scout-gpio"
    app.open("Settings")
    app.screen.index = next(i for i, row in enumerate(app.screen.items) if row[0] == "scout_status")
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Nodes)
    assert app.screen.rows(app)[app.screen.index][0] == "scout-gpio"


def test_my_nodes_keeps_detached_usb_status_accessible(tmp_path, monkeypatch, no_physical_gpio_checks):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = app_with_nodes(tmp_path)
    app.open_nodes()
    assert ("U", "Scout USB") in app.screen.hints(app)
    press(app, "U")
    assert isinstance(app.screen, ScoutUSB)
    assert not no_physical_gpio_checks and not rig.bus.ports


def test_live_managed_usb_scout_has_one_row_and_keeps_normal_node_controls(tmp_path, monkeypatch, drawn):
    presence = []
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: presence.append(kwargs) or True)
    scout = FakeNode(ONE, board="scout-c5", firmware="1.3.1-scout.1", caps="wifi24+wifi5+ble+espnow")
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, scout)}, configured=(ONE,))
    app.open_nodes()
    rows = app.screen.rows(app)
    assert len(rows) == 1 and rows[0][0] == "known" and rows[0][1]["id"] == ONE
    assert not presence and "Factory GPIO" not in screen_text(app, drawn)
    assert node_screen.value(app, "nodes")[0] == "1 node"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.NodeDetail) and app.screen.node_id == ONE
    assert len(rig.manager.known()) == 1


def test_scout_inventory_does_not_change_ordinary_node_counts_or_details(tmp_path, monkeypatch, drawn):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE))}, configured=(ONE,))
    before = copy.deepcopy(app.cfg)
    entries = rig.manager.entries()
    app.open("Node")
    assert "2 devices" in screen_text(app, drawn)
    assert node_screen.tile(app)[0] == "2 devices"
    press(app, "ENTER")
    rows = app.screen.rows(app)
    assert [kind for kind, _ in rows] == ["scout-gpio", "known"]
    assert rows[1][1]["id"] == ONE
    press(app, "DOWN", "ENTER")
    assert isinstance(app.screen, screens.NodeDetail) and app.screen.node_id == ONE
    assert app.cfg == before and rig.manager.entries() == entries and len(rig.manager.known()) == 1


def test_passive_binding_is_cached_and_disappearance_removes_only_accessory_row(tmp_path, monkeypatch):
    ticks, presence = [10.0], []
    monkeypatch.setattr(ui, "time", SimpleNamespace(monotonic=lambda: ticks[0]))
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: presence.append(kwargs) or len(presence) == 1)
    app, _ = app_with_nodes(tmp_path)
    assert screens.Nodes.rows(app) == [("scout-gpio", None)]
    ticks[0] = 11.9
    assert screens.Nodes.rows(app) == [("scout-gpio", None)] and len(presence) == 1
    ticks[0] = 12.0
    assert screens.Nodes.rows(app) == [] and len(presence) == 2
    assert not app.cfg.get("nodes")


def test_failed_recheck_replaces_the_shared_verified_label(tmp_path, drawn, monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, _ = app_with_nodes(tmp_path)
    app._scout_gpio_last_check = ui.LastCheck(verified(), "", time.monotonic())

    def checker(**kwargs):
        raise ui.scout_gpio.CheckError("Could not verify factory firmware over GPIO.")

    page = open_gpio(app, checker=checker)
    assert "Verified at last check" in screen_text(app, drawn)
    press(app, "ENTER")
    finish(app, page)
    press(app, "ESC")
    app.open_nodes()
    text = screen_text(app, drawn)
    assert "Check again" in text and "Last verified" not in text
    assert app._scout_gpio_last_check.status is None and not app.nodes.known()


def test_check_requires_an_explicit_action_and_displays_only_factory_identity(tmp_path, drawn):
    app, _ = app_with_nodes(tmp_path)
    calls = []
    clock = [40.0]

    def checker(**kwargs):
        calls.append(kwargs)
        return verified()

    screen = open_gpio(app, checker=checker, clock=lambda: clock[0])
    for _ in range(3):
        text = screen_text(app, drawn)
        app.step(0)
    assert not calls and "Not checked" in text and "1.1.0" not in text
    assert ("OK", "Check") in screen.hints(app)
    press(app, "ENTER")
    finish(app, screen)
    text = screen_text(app, drawn)
    assert len(calls) == 1 and calls[0]["cardputer"] is True
    assert callable(calls[0]["cancelled"])
    assert "Verified at last check" in text and "Pingequa 1.1.0" in text
    assert "Host GPS" in text and "Locked" in text
    assert "Unavailable" in text and "Factory firmware has no cluster bridge." in text
    assert not app.nodes.known() and not app.nodes.found()
    clock[0] += 5
    assert "Last checked 5 s ago" in screen_text(app, drawn)
    assert len(calls) == 1
    press(app, "ENTER")
    finish(app, screen)
    assert len(calls) == 2


def test_check_preserves_gps_settings_saved_nodes_and_cluster_key(tmp_path, drawn):
    app, rig = app_with_nodes(tmp_path)
    app.cfg["nodes"] = [{"id": "b0b1c2d3e4f5", "name": "Saved node", "ble": True}]
    app.cfg["cluster_key"] = "12" * 16
    rig.manager.configure(app.cfg)
    app.save()
    before = copy.deepcopy(app.cfg)
    entries = rig.manager.entries()
    saved = (tmp_path / "config.json").read_bytes()
    gps, fix = app.gps, copy.deepcopy(app.gps.snapshot())
    marks, held = dict(hardware._marks), dict(hardware._held)
    screen = open_gpio(app, checker=lambda **kwargs: verified())
    press(app, "ENTER")
    finish(app, screen)
    screen_text(app, drawn)
    assert app.cfg == before and rig.manager.entries() == entries
    assert (tmp_path / "config.json").read_bytes() == saved
    assert app.gps is gps and app.gps.snapshot() == fix
    assert hardware._marks == marks and hardware._held == held
    assert not rig.bus.ports and app.flash_job is None


@pytest.mark.parametrize("fix, source, expected", [
    ({"valid": False, "source": "none"}, "auto", "Not detected"),
    ({"valid": False, "source": "Cap / Grove UART"}, "auto", "Acquiring"),
    ({"valid": True, "source": "USB GPS"}, "auto", "Locked"),
    ({"valid": True, "source": "Cap / Grove UART"}, "off", "Off in Settings"),
])
def test_host_gps_does_not_imply_c5_detection(tmp_path, drawn, fix, source, expected,
                                            no_physical_gpio_checks):
    app, _ = app_with_nodes(tmp_path)
    app.cfg["gps_source"] = source
    app.gps.fix = dict(app.gps.snapshot(), **fix)
    open_gpio(app)
    text = screen_text(app, drawn)
    assert "Host GPS" in text and expected in text and "Not checked" in text
    assert "Verified at last check" not in text and not no_physical_gpio_checks


@pytest.mark.parametrize("block", ["drive", "recon", "flash", "platform"])
def test_check_revalidates_current_app_availability(tmp_path, drawn, monkeypatch, block,
                                                   no_physical_gpio_checks):
    app, _ = app_with_nodes(tmp_path)
    screen = open_gpio(app)
    if block == "drive":
        monkeypatch.setattr(app, "flash_blocked", lambda: "Stop the wardrive first")
    elif block == "recon":
        monkeypatch.setattr(app, "flash_blocked", lambda: "Stop Recon first")
    elif block == "flash":
        monkeypatch.setattr(app, "flashing", lambda: True)
    else:
        app.nodes.scout_platform(False)
    press(app, "ENTER")
    assert screen.worker is None and not no_physical_gpio_checks
    assert ("OK", "Check") not in screen.hints(app)
    assert "Verified at last check" not in screen_text(app, drawn)


def test_duplicate_check_does_not_start_another_worker(tmp_path, drawn):
    app, _ = app_with_nodes(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def checker(**kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(2)
        return verified()

    screen = open_gpio(app, checker=checker)
    try:
        press(app, "ENTER")
        assert entered.wait(1)
        assert "Checking" in screen_text(app, drawn)
        press(app, "ENTER", "ENTER")
        assert len(calls) == 1 and screen.hints(app) == [("Esc", "Cancel")]
    finally:
        release.set()
        finish(app, screen)


def test_leaving_cancels_check_and_discards_late_result(tmp_path):
    app, _ = app_with_nodes(tmp_path)
    entered, cleaned = threading.Event(), threading.Event()

    def checker(*, cardputer, cancelled):
        entered.set()
        deadline = time.monotonic() + 2
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert cancelled()
        cleaned.set()
        return verified()

    prior = app.screen
    screen = open_gpio(app, checker=checker)
    press(app, "ENTER")
    assert entered.wait(1)
    press(app, "ESC")
    assert app.screen is prior and cleaned.wait(1)
    app.step(0)
    assert screen.status is None and screen.checked_at is None and screen.cancel.is_set()


def test_temporary_child_screen_does_not_discard_a_completed_check(tmp_path, drawn):
    app, _ = app_with_nodes(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def checker(**kwargs):
        entered.set()
        assert release.wait(2)
        return verified()

    screen = open_gpio(app, checker=checker)
    press(app, "ENTER")
    assert entered.wait(1)
    child = screens.Details("NOTICE")
    app.push(child)
    release.set()
    finish(app, screen)
    assert app.screen is child and screen.status is not None
    press(app, "ESC")
    assert app.screen is screen and "Verified at last check" in screen_text(app, drawn)


@pytest.mark.parametrize("popped", [False, True])
def test_app_shutdown_waits_for_gpio_cleanup_even_after_the_page_was_popped(tmp_path, monkeypatch, popped):
    app, _ = app_with_nodes(tmp_path)
    entered, cleaning, release, cleaned = (threading.Event() for _ in range(4))

    def checker(*, cardputer, cancelled):
        entered.set()
        deadline = time.monotonic() + 3
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert cancelled()
        cleaning.set()
        assert release.wait(3)
        cleaned.set()
        return verified()

    page = open_gpio(app, checker=checker)
    press(app, "ENTER")
    assert entered.wait(1)
    if popped:
        press(app, "ESC")
        assert cleaning.is_set() and not cleaned.is_set()
        assert ui.active_checks(app)  # Closing the page must not lose this owner.

    class AfterCleanup(Exception):
        pass

    def first_teardown(**kwargs):
        assert cleaned.is_set(), "Hardware teardown started before the GPIO cleanup finished"
        raise AfterCleanup  # Do not exercise unrelated hardware shutdown in this UI test.

    monkeypatch.setattr(app.biscuit, "stop", first_teardown)

    def allow_cleanup():
        assert cleaning.wait(2)
        time.sleep(0.45)  # Deliberately exceeds the page's 0.35 s close wait.
        release.set()

    releaser = threading.Thread(target=allow_cleanup, daemon=True)
    releaser.start()
    try:
        with pytest.raises(AfterCleanup):
            app._shutdown()
        assert cleaned.is_set() and not ui.active_checks(app)
    finally:
        release.set()
        releaser.join(2)
        page.worker.join(2)


def test_new_page_waits_for_cancelled_check_cleanup_before_another_check(tmp_path, drawn):
    app, _ = app_with_nodes(tmp_path)
    entered, cleaning, release = (threading.Event() for _ in range(3))

    def slow_cleanup(*, cardputer, cancelled):
        entered.set()
        deadline = time.monotonic() + 3
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert cancelled()
        cleaning.set()
        assert release.wait(3)
        return verified()

    old = open_gpio(app, checker=slow_cleanup)
    press(app, "ENTER")
    assert entered.wait(1)
    press(app, "ESC")
    assert cleaning.is_set()
    checks = []
    new = open_gpio(app, checker=lambda **kwargs: checks.append(kwargs) or verified())
    try:
        press(app, "ENTER")
        assert "Finishing the previous Scout check" in screen_text(app, drawn)
        assert not checks and new.worker is None
    finally:
        release.set()
        old.worker.join(2)
    press(app, "ENTER")
    finish(app, new)
    assert len(checks) == 1


@pytest.mark.parametrize("problem, expected", [
    ("safe", "GPIO connection is not configured"),
    ("raw", "Could not complete the Scout check"),
    ("quiet", "Could not complete the Scout check"),
    ("version", "Could not complete the Scout check"),
])
def test_failed_or_incomplete_check_never_claims_a_verified_link(tmp_path, drawn, problem, expected):
    app, _ = app_with_nodes(tmp_path)

    def checker(**kwargs):
        if problem == "safe":
            raise ui.scout_gpio.CheckError("GPIO connection is not configured")
        if problem == "raw":
            raise OSError("private device transcript and path")
        status = verified()
        if problem == "quiet":
            status.quiet_confirmed = False
        else:
            status.version = "1.1.0\nprivate transcript"
        return status

    screen = open_gpio(app, checker=checker)
    press(app, "ENTER")
    finish(app, screen)
    text = screen_text(app, drawn)
    assert "Not verified" in text and expected in text
    assert "Verified at last check" not in text and "private" not in text
    assert not app.nodes.known() and not app.nodes.found()


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max", "desktop", "hackberry", None])
def test_other_platforms_hide_settings_and_shortcut_and_reject_direct_view(tmp_path, monkeypatch, drawn,
                                                                         profile, no_physical_gpio_checks):
    if profile is None:
        monkeypatch.delattr(Display, "profile")
    else:
        monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", {"st7735-128": 128, "st7789-240": 240, "r36max": 720}.get(profile, 320),
                        raising=False)
    app, rig = app_with_nodes(tmp_path)
    presence = []
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: presence.append(kwargs) or True)
    app.open("Settings")
    assert "scout_status" not in {item[0] for item in app.screen.items}
    app.open("Node")
    menu = app.screen
    assert isinstance(menu, node_screen.NodeMenu)
    assert not any(key == "S" for key, _ in menu.hints(app))
    press(app, "S")
    assert app.screen is menu
    assert not any(kind == "scout-gpio" for kind, _ in screens.Nodes.rows(app))
    assert not any(key == "U" for key, _ in screens.Nodes().hints(app))
    for screen in (ui.ScoutMenu(), ui.ScoutGPIO()):
        app.push(screen)
        press(app, "ENTER")
        assert app.screen is screen
        assert "CardputerZero only" in screen_text(app, drawn)
        press(app, "ESC")
    assert not no_physical_gpio_checks and not rig.bus.ports and not presence
