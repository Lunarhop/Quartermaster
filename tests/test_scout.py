"""Scout USB profile, chip selection, and per-node band constraints."""

import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from quartermaster.nodes import flasher
from quartermaster.radio import planner
from quartermaster.system import config, hardware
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
    finally:
        running.stop()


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
])
def test_chip_and_profile_selection_is_checked_before_any_install(tmp_path, selected, actual, profile, native, accepted):
    rig = Rig(tmp_path, {})
    log = []
    fake = FakeFlasher(log)
    fake.chip = flasher.chip_named(actual)
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=native, expected_chip=selected, profile=profile)
    job = FlashJob(rig.manager, target, "first", fake)
    job.run()
    assert (("install", "first") in log) is accepted
    assert job.state == ("done" if accepted else "failed")
    if profile == "scout":
        assert job.manifest == flasher.SCOUT_MANIFEST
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
    assert manifest["version"] == "1.3.0-scout.1" and manifest["flash_size"] == "4MB"
    standard = json.loads(Path(flasher.MANIFEST).read_text())
    assert set(standard["chips"]) == {"esp32c5", "esp32c3", "esp32c6", "esp32s3"}
    assert standard["version"] == "1.3.0"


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
