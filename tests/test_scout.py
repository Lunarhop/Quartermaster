"""Scout USB profile, chip selection, and per-node band constraints."""

import copy
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quartermaster.nodes import flasher
from quartermaster.radio import planner
from quartermaster.system import config, hardware
from quartermaster.ui import gfx
from quartermaster.ui.app import FlashJob
from quartermaster.ui.screens import nodes as ui
from tests.fakes import FakeFlasher, FakeNode
from tests.test_nodes import AIR1, HUB, NATIVE, ONE, TWO, Rig, drive, hub_rig, node_cfg, two_nodes


@pytest.fixture(autouse=True)
def clean_ports():
    yield
    hardware._marks.clear()
    hardware._held.clear()


def test_per_node_5ghz_replans_live_and_persists_without_changing_other_settings(tmp_path):
    saved = []
    rig = two_nodes(tmp_path, on_change=saved.append)
    rig.manager.scan()
    running = drive(rig, tmp_path)
    running.start()
    try:
        rig.settle()
        rig.manager.set_wifi_band(ONE, "5")
        rig.settle()
        assert not rig.devices["ttyACM0"].scans(1)
        assert any(rig.devices["ttyACM0"].scans(c) for c in range(36, 178))
        assert rig.devices["ttyUSB1"].scans(1)
        assert all(band == "5" for band, _ in planner.share_of(rig.manager.plans[ONE]))
        assert {s for plan in rig.manager.plans.values() for s in planner.share_of(plan)} == set(planner.channels("US"))
        restored = config.node_entries(saved[-1])
        assert restored[0]["wifi_band"] == "5" and "wifi_band" not in restored[1]
        rig.manager.set_wifi_band(ONE, "auto")
        rig.settle()
        assert "wifi24" in rig.manager.scan_capabilities(ONE)
    finally:
        running.stop()


@pytest.mark.parametrize("chip", ["c3", "c6", "s3"])
def test_only_c5_can_select_5ghz_even_if_another_chip_claims_it(tmp_path, chip):
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE,
                                   FakeNode(ONE, board="esp32-" + chip, caps="wifi24+wifi5+ble"))}, node_cfg(ONE))
    rig.manager.scan()
    assert "wifi5" not in rig.manager.scan_capabilities(ONE)
    assert [choice[0] for choice in ui.band_choices(rig.manager.node(ONE))] == ["auto", "2.4"]
    with pytest.raises(ValueError, match="ESP32-C5"):
        rig.manager.set_wifi_band(ONE, "5")


def test_node_band_choice_intersects_the_wardrive_setting(tmp_path):
    rig = two_nodes(tmp_path)
    rig.manager.scan()
    rig.manager.set_wifi_band(ONE, "5")
    running = drive(rig, tmp_path, {"wifi_bands": "2.4"})
    running.start()
    try:
        rig.settle()
        assert planner.share_of(rig.manager.plans[ONE]) == []
        assert set(planner.share_of(rig.manager.plans[TWO])) == {s for s in planner.channels("US") if s[0] == "2.4"}
        _, words, tint, _ = ui.NodeDetail.summary(rig.manager.node(ONE))
        assert words == "No Wi-Fi channels in selected bands" and tint == ui.AMBER
    finally:
        running.stop()


def test_idle_node_with_no_plan_does_not_warn_about_selected_bands(tmp_path):
    rig = two_nodes(tmp_path)
    rig.manager.scan()
    rig.manager.set_wifi_band(ONE, "5")
    node = rig.manager.node(ONE)
    assert not node["in_use"]
    _, words, tint, _ = ui.NodeDetail.summary(node)
    assert words.startswith("ch ") and tint == ui.TEXT
    node["plan_channels"] = []
    _, words, tint, _ = ui.NodeDetail.summary(node)
    assert words == "Channels are shared out when a scan starts" and tint == ui.FAINT


def test_scout_hub_has_no_gpio_controls_and_relays_without_self_scanning(tmp_path):
    rig = hub_rig(tmp_path, airs=(AIR1,))
    rig.hub.board = "scout-c5"
    rig.manager.scan()
    rig.settle()
    before = copy.deepcopy(rig.manager.entries())
    hub = rig.manager.node(HUB)
    assert hub["board"] == "scout-c5" and hub["hub"]
    assert not {"light", "identify", "band"} & {a[0] for a in ui.NodeDetail.actions(hub)}
    with pytest.raises(ValueError, match="hub"):
        rig.manager.set_wifi_band(HUB, "auto")
    with pytest.raises(ValueError):
        rig.manager.set_led(HUB, "gpio,27,1")
    running = drive(rig, tmp_path)
    running.start()
    try:
        rig.settle(4)
        assert HUB not in rig.manager.plans and AIR1 in rig.manager.plans
        assert "PLAN" not in rig.hub.commands
        assert rig.manager.entries() == before
        assert rig.manager.hub()["ready"]
    finally:
        running.stop()


@pytest.mark.parametrize("selected,actual,profile,native,accepted", [
    ("auto", "esp32c3", "standard", False, True),
    ("esp32c3", "esp32c3", "standard", True, True),
    ("esp32c5", "esp32c3", "standard", True, False),
    ("auto", "esp32c3", "scout", True, False),
    ("esp32c5", "esp32c5", "scout", False, False),
    ("esp32c5", "esp32c5", "scout", True, True),
    ("auto", "esp32c3", "scout-gpio", True, False),
    ("esp32c5", "esp32c5", "scout-gpio", False, False),
    ("esp32c5", "esp32c5", "scout-gpio", True, True),
])
def test_chip_and_profile_selection_is_checked_before_any_install(tmp_path, selected, actual, profile, native, accepted):
    rig = Rig(tmp_path, {})
    log = []
    fake = FakeFlasher(log)
    fake.chip = flasher.chip_named(actual)
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=native, expected_chip=selected, profile=profile,
                  scout_detached=True)
    job = FlashJob(rig.manager, target, "first", fake, cardputer=True)
    job.run()
    assert (("install", "first") in log) is accepted
    assert job.state == ("done" if accepted else "failed")
    if profile in flasher.SCOUT_PROFILES:
        assert job.manifest == flasher.manifest_for(profile)
    assert hardware.port_holder(target["path"]) is None


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_gps_port_is_never_opened_by_the_flasher_even_when_marked_late(tmp_path, monkeypatch, when):
    rig = Rig(tmp_path, {})
    path = str(tmp_path / "ttyACM0")
    target = dict(node=None, path=path, native=True)
    if when == "before":
        hardware.mark_port(path, "gps")
    else:
        hold = hardware.hold_port

        def mark_during_hold(path, owner):
            result = hold(path, owner)
            hardware.mark_port(path, "gps")
            return result

        monkeypatch.setattr(hardware, "hold_port", mark_during_hold)
    log = []
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log))
    job.run()
    assert job.state == "failed" and job.error == flasher.GPS_PORT
    assert log == [] and hardware.port_holder(path) is None


def test_scout_image_is_separate_hash_checked_and_c5_only():
    index = json.loads(Path(flasher.SCOUT_MANIFEST).read_text())
    assert index["profile"] == "scout" and index["transport"] == "native-usb"
    assert set(index["chips"]) == {"esp32c5"}
    manifest, piece = flasher.load(flasher.SCOUT_MANIFEST)
    merged, offset = piece("merged")
    app, app_offset = piece("app")
    assert offset == 0 and merged[app_offset:] == app
    assert manifest["version"] == "1.3.1-scout.1" and manifest["flash_size"] == "4MB"
    standard = json.loads(Path(flasher.MANIFEST).read_text())
    assert set(standard["chips"]) == {"esp32c5", "esp32c3", "esp32c6", "esp32s3"}
    assert standard["version"] == "1.3.1"


@pytest.mark.parametrize("found,current,expected", [
    ("1.3.0-scout.2", "1.3.0-scout.1", True),
    ("1.3.0-scout.10", "1.3.0-scout.9", True),
    ("1.3.0-scout.1", "1.3.0-scout.2", False),
    ("1.3.0-scout.9", "1.3.0-scout.10", False),
    ("1.3.0-scout.1", "1.3.0-scout.1", False),
    ("1.4.0", "1.3.0-scout.1", True),
    ("1.3.0", "1.3.0-scout.1", True),
    ("1.3.0-scout.2", "1.3.0", False),
    ("1.2.0", "1.3.0-scout.1", False),
    ("1.4.0-scout.1", "1.3.0-scout.10", True),
    ("1.3.0-scout.1", "1.2.0", True),
    ("1.3.0-scout.bad", "1.3.0-scout.1", False),
    ("1.3.0-scout.2", "1.3.0-scout.bad", False),
    ("1.3.0-scout.2-extra", "1.3.0-scout.1", False),
    ("1.3.0-scout.-2", "1.3.0-scout.1", False),
    (None, "1.3.0-scout.1", False),
    ("1.3.0-scout.2", None, False),
])
def test_scout_update_detection_orders_its_builds_without_downgrades(monkeypatch, found, current, expected):
    profiles = []

    def bundled(profile="standard"):
        profiles.append(profile)
        return found

    monkeypatch.setattr(ui, "bundled_firmware", bundled)
    node = {"board": "scout-c5", "firmware": current, "error": ""}
    assert ui.old_firmware(node) is expected
    assert profiles == ["scout"]


@pytest.mark.parametrize("found,current,expected", [
    ("1.4.0", "1.3.0", True),
    ("1.3.0", "1.4.0", False),
    ("1.3.0", "1.3.0~rc1", True),
    ("1.4.0-scout.1", "1.3.0", False),
])
def test_standard_nodes_keep_the_existing_release_comparison(monkeypatch, found, current, expected):
    monkeypatch.setattr(ui, "bundled_firmware", lambda profile="standard": found)
    assert ui.old_firmware({"board": "stamp-c5", "firmware": current, "error": ""}) is expected


@pytest.mark.parametrize("scout", [True, False])
def test_packager_refuses_the_wrong_profile_before_creating_output(tmp_path, scout):
    packager = Path(__file__).resolve().parents[1] / "firmware" / "quartermaster-node" / "package.py"
    build = tmp_path / "build-esp32c5"
    build.mkdir()
    (build / "sdkconfig").write_text("" if scout else "CONFIG_QM_SCOUT_USB=y\n")
    out = tmp_path / "out"
    args = ["--scout-build", str(build)] if scout else ["--builds", str(tmp_path), "--targets", "esp32c5"]
    result = subprocess.run([sys.executable, str(packager), *args, "--out", str(out)], capture_output=True, text=True)
    assert result.returncode and "cannot be mixed" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("profile,expected", [
    ("scout", "Unplug Scout USB for 5 s, then reconnect."),
    ("standard", "Press RESET with BOOT released, or reconnect the board."),
])
def test_verified_flash_without_a_greeting_shows_the_profile_restart_step(tmp_path, profile, expected):
    job = SimpleNamespace(state="done", path="", target={"node": None, "configured": False, "profile": profile},
                          restart_needed=True)
    screen = ui.Flashing(job)
    app = SimpleNamespace(nodes=Rig(tmp_path, {}).manager)
    assert expected in [text for text, _ in screen.words(app)]


@pytest.mark.parametrize("error", [flasher.SECURE_BOOT, flasher.ENCRYPTED])
def test_security_protected_board_is_not_offered_a_retry(error):
    screen = ui.Flashing(SimpleNamespace(state="failed", error=error % "ESP32-C5", mode="first"))
    assert screen.hints(None) == [("Esc", "Back")]


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("board", [None, "c5-8mb", "scout-c5"])
def test_scout_flash_return_requires_a_scout_greeting(known, board):
    returned = {"id": ONE, "port": "/dev/ttyACM0", "board": board, "connected": True}
    nodes = SimpleNamespace(known=lambda: [returned] if known else [], found=lambda: [] if known else [returned])
    job = SimpleNamespace(state="done", path="/dev/ttyACM0",
                          target={"node": ONE if known else None, "configured": known, "profile": "scout"})
    screen = ui.Flashing(job)
    expected = ("", None) if known else ("add", returned)
    assert screen.offer(SimpleNamespace(nodes=nodes)) == (expected if board == "scout-c5" else ("wait", None))


@pytest.mark.parametrize("board", ["c5-8mb", "scout-c5"])
def test_scout_reenumeration_ignores_new_nodes_with_another_profile(board):
    found = []
    nodes = SimpleNamespace(known=lambda: [], found=lambda: list(found))
    job = SimpleNamespace(state="done", path="/dev/ttyACM0",
                          target={"node": None, "configured": False, "profile": "scout"})
    screen = ui.Flashing(job)
    app = SimpleNamespace(nodes=nodes)
    assert screen.offer(app) == ("wait", None)
    returned = {"id": ONE, "port": "/dev/ttyACM1", "board": board, "connected": True}
    found.append(returned)
    assert screen.offer(app) == (("add", returned) if board == "scout-c5" else ("wait", None))


@pytest.mark.parametrize("profile", ["scout", "standard"])
def test_boot_help_uses_the_selected_board_profile_without_guessed_scout_pins(tmp_path, drawn, profile):
    rig = Rig(tmp_path, {})
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=True, profile=profile, title="USB board",
                  scout_detached=True)
    job = FlashJob(rig.manager, target, "first", FakeFlasher([], error=flasher.NO_ANSWER), cardputer=True)
    job.run()
    screen = ui.Flashing(job)
    screen.render(gfx.Canvas(), SimpleNamespace(nodes=rig.manager))
    text = " ".join(drawn)
    if profile == "scout":
        assert "Scout did not answer over native USB." in text
        assert all(step in text for step in ui.SCOUT_BOOT_HELP)
        assert "G28" not in text and "XIAO" not in text and "Hold BOOT" not in text
    else:
        assert all(step in text for step in ui.BOOT_HELP)
        assert flasher.NO_ANSWER in text


@pytest.mark.parametrize("profile", ["scout", "standard"])
def test_flash_targets_show_the_selected_profiles_bundled_version(monkeypatch, drawn, profile):
    target = {"profile": profile, "title": "USB board", "detail": "Up to date"}
    monkeypatch.setattr(ui, "flash_targets", lambda app: [target])
    screen = ui.FlashTargets()
    screen.render(gfx.Canvas(), SimpleNamespace(flash_blocked=lambda: ""))
    assert "Firmware %s came with Quartermaster." % ui.bundled_firmware(profile) in drawn


@pytest.mark.parametrize("selected_node", [None, ONE])
def test_late_scout_discovery_preserves_its_identity_and_usb_profile(tmp_path, selected_node):
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5"))}, node_cfg(ONE))
    rig.manager.scan()
    path = rig.manager.node(ONE)["port"]
    target = dict(node=selected_node, path=path, native=True, profile="standard", expected_chip="auto",
                  title="ESP32", configured=False, scout_detached=True)
    log = []
    job = FlashJob(rig.manager, target, "update", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.state == "done" and ("install", "update") in log
    assert job.manifest == flasher.SCOUT_MANIFEST
    assert job.target["profile"] == "scout" and job.target["expected_chip"] == "esp32c5"
    assert job.target["node"] == ONE and job.target["configured"]
    assert target["profile"] == "standard", "the worker must not mutate the caller's stale target"


def test_late_scout_discovery_refuses_a_conflicting_explicit_chip_selection(tmp_path):
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5"))}, node_cfg(ONE))
    rig.manager.scan()
    path = rig.manager.node(ONE)["port"]
    target = dict(node=None, path=path, native=True, profile="standard", expected_chip="esp32c3")
    log = []
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.state == "failed" and "Selected ESP32-C3, but found ESP32-C5" in job.error
    assert log == [] and hardware.port_holder(path) == "node"


def test_known_scout_refuses_a_custom_standard_manifest_before_connecting(tmp_path):
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5"))}, node_cfg(ONE))
    rig.manager.scan()
    path = rig.manager.node(ONE)["port"]
    manifest = tmp_path / "standard.json"
    manifest.write_bytes(Path(flasher.MANIFEST).read_bytes())
    target = dict(node=ONE, path=path, native=True, profile="standard", expected_chip="auto")
    log = []
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), manifest=str(manifest), cardputer=True)
    job.run()
    assert job.state == "failed" and job.error == flasher.SCOUT_PROFILE
    assert log == [] and hardware.port_holder(path) == "node"
    assert ui.Flashing(job).hints(None) == [("Esc", "Back")]


def test_unknown_board_selected_as_scout_refuses_a_custom_standard_manifest_before_connecting(tmp_path):
    rig = Rig(tmp_path, {})
    manifest = tmp_path / "standard.json"
    manifest.write_bytes(Path(flasher.MANIFEST).read_bytes())
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=True,
                  profile="scout", expected_chip="esp32c5")
    log = []
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), manifest=str(manifest), cardputer=True)
    job.run()
    assert job.state == "failed" and job.error == flasher.SCOUT_PROFILE
    assert log == [] and hardware.port_holder(target["path"]) is None


@pytest.mark.parametrize("profile", ["standard", "scout", "scout-gpio"])
def test_known_native_c5_can_deliberately_select_a_first_install_profile(tmp_path, profile):
    from quartermaster.ui import screens
    from tests.test_ui import node_app, press

    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE))}, configured=(ONE,))
    target = ui.flash_targets(app)[0]
    flashed = []
    app.flash = lambda target, mode: flashed.append((target, mode))
    app.ask_flash(target)
    assert app.screen.options[app.screen.index][0] == "update"
    press(app, "DOWN", "ENTER")
    assert isinstance(app.screen, screens.Picker) and app.screen.title == "Node firmware"
    assert [row[0] for row in app.screen.options] == ["standard", "scout", "scout-gpio"]
    assert app.screen.options[app.screen.index][0] == "standard" and flashed == []
    app.screen.index = [row[0] for row in app.screen.options].index(profile)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm) and flashed == []
    press(app, "Y")
    assert len(flashed) == 1 and flashed[0][1] == "first"
    assert flashed[0][0]["profile"] == profile and flashed[0][0]["node"] == ONE
    assert target["profile"] == "standard"


def test_known_native_c5_update_keeps_the_standard_profile_without_an_extra_picker(tmp_path):
    from tests.test_ui import node_app, press

    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE))}, configured=(ONE,))
    target = ui.flash_targets(app)[0]
    flashed = []
    app.flash = lambda target, mode: flashed.append((target, mode))
    app.ask_flash(target)
    press(app, "ENTER")
    assert flashed == [(target, "update")] and flashed[0][0]["profile"] == "standard"


def test_known_scout_first_install_cannot_select_standard_firmware_even_from_a_stale_target(tmp_path):
    from tests.test_ui import node_app, press

    scout = FakeNode(ONE, board="scout-c5")
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, scout)}, configured=(ONE,))
    target = dict(ui.flash_targets(app)[0], profile="standard")
    flashed = []
    app.flash = lambda target, mode: flashed.append((target, mode))
    app.ask_flash(target)
    press(app, "DOWN", "ENTER")
    assert [row[0] for row in app.screen.options] == ["scout", "scout-gpio"]
    press(app, "ENTER", "Y")
    assert len(flashed) == 1 and flashed[0][1] == "first"
    assert flashed[0][0]["profile"] == "scout" and target["profile"] == "standard"
