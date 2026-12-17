"""Scout GPIO runtime firmware has a separate, USB-only installation and update path."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from quartermaster.nodes import flasher
from quartermaster.system import hardware
from quartermaster.ui import screens
from quartermaster.ui.app import FlashJob
from quartermaster.ui.screens import nodes as ui
from tests.fakes import FakeFlasher, FakeNode
from tests.test_flasher import APP, NVS, OTADATA, Rom, connected, firmware, manifest
from tests.test_nodes import NATIVE, ONE, Rig, node_cfg
from tests.test_ui import finish, node_app, press


VERSION = "1.3.2-scout-gpio-exp.3"


@pytest.fixture(autouse=True)
def clean_ports():
    yield
    hardware._marks.clear()
    hardware._held.clear()


def test_gpio_bundle_is_the_reviewed_image_and_app_with_the_correct_chip_and_description():
    index = json.loads(Path(flasher.SCOUT_GPIO_MANIFEST).read_text())
    assert index["profile"] == "scout-gpio" and index["transport"] == "native-usb"
    assert index["gpio_baudrate"] == 38400 and index["gpio_transport"] == "scout-gpio-poll-v2"
    assert index["version"] == VERSION and set(index["chips"]) == {"esp32c5"}
    selected, piece = flasher.load(flasher.SCOUT_GPIO_MANIFEST)
    (merged, base), (app, offset) = flasher.checked_images(selected, piece, "esp32c5")
    assert base == 0 and offset == APP and merged[APP:] == app
    assert hashlib.sha256(merged).hexdigest() == "709974203e296cf7df11ff3b878b60341d94879fa4ee31318f77a5c3f501b7a3"
    assert hashlib.sha256(app).hexdigest() == "70b8359f561e9dffc334427afaa8fd2258c056f8a5c0df89f94ea48259a6d978"


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("mode", ["first", "update"])
def test_gpio_flash_uses_native_usb_and_update_preserves_settings(mode, native):
    selected, piece = flasher.load(flasher.SCOUT_GPIO_MANIFEST)
    merged, _ = piece("merged")
    rom = Rom()
    rom.flash[:len(merged)] = merged
    rom.flash[NVS:NVS + 8] = b"settings"
    before = bytes(rom.flash)
    board = connected(rom, native_usb=native)
    if not native:
        with pytest.raises(flasher.FlashError, match=flasher.SCOUT_USB):
            board.install(flasher.SCOUT_GPIO_MANIFEST, mode)
        assert not rom.begins and bytes(rom.flash) == before
        return
    board.install(flasher.SCOUT_GPIO_MANIFEST, mode)
    assert rom.booted and not rom.is_open
    if mode == "update":
        assert [offset for _, offset in rom.begins] == [APP, OTADATA]
        assert rom.flash[:OTADATA] == before[:OTADATA]
        assert rom.flash[OTADATA + flasher.OTADATA_SIZE:APP] == before[OTADATA + flasher.OTADATA_SIZE:APP]
        assert rom.flash[NVS:NVS + 8] == b"settings"
    else:
        assert bytes(rom.flash[:len(merged)]) == merged


@pytest.mark.parametrize("profile,image_version,declared", [
    ("scout-gpio", "1.3.1-scout.1", VERSION),
    ("scout-gpio", "1.3.1-scout.1", "1.3.1-scout.1"),
    ("scout", VERSION, VERSION),
    ("scout", VERSION, "1.3.1-scout.1"),
    ("standard", VERSION, VERSION),
    ("scout-gpio", "1.3.2-scout-gpio-exp.3-extra", "1.3.2-scout-gpio-exp.3-extra"),
])
@pytest.mark.parametrize("mode", ["first", "update"])
def test_scout_profiles_cannot_be_relabelled_even_with_matching_hashes(tmp_path, profile, image_version, declared, mode):
    image = firmware(version=image_version)
    path = manifest(tmp_path, image)
    data = json.loads(path.read_text())
    data.update(profile=profile, version=declared, board="scout-c5", transport="native-usb",
                gpio_transport="scout-gpio-poll-v2", gpio_baudrate=38400)
    path.write_text(json.dumps(data))
    rom = Rom()
    rom.flash[:len(image)] = image
    with pytest.raises(flasher.FlashError, match=flasher.DAMAGED):
        connected(rom).install(path, mode)
    assert not rom.begins


@pytest.mark.parametrize("field,value", [("gpio_baudrate", 115200), ("gpio_baudrate", "38400"),
                                         ("gpio_baudrate", True), ("gpio_transport", "uart"),
                                         ("board", "c5"), ("transport", "gpio")])
def test_gpio_manifest_rejects_wrong_transport_metadata(tmp_path, field, value):
    data = json.loads(Path(flasher.SCOUT_GPIO_MANIFEST).read_text())
    data[field] = value
    path = tmp_path / "firmware.json"
    path.write_text(json.dumps(data))
    with pytest.raises(flasher.FlashError, match=flasher.DAMAGED):
        flasher.load(path)


@pytest.mark.parametrize("found,current,expected", [
    (VERSION, "1.3.2-scout-gpio-exp.2", True),
    ("1.3.2-scout-gpio-exp.10", VERSION, True),
    (VERSION, "1.3.2-scout-gpio-exp.10", False),
    (VERSION, VERSION, False),
    ("1.4.0-scout.1", VERSION, False),
    (VERSION, "1.3.1-scout.1", False),
    ("1.4.0", VERSION, False),
    (VERSION, "1.3.2-scout-gpio-exp.bad", False),
])
def test_gpio_version_order_never_crosses_to_usb_or_standard(found, current, expected):
    assert ui.scout_firmware_newer(found, current) is expected


def test_gpio_node_updates_use_gpio_bundle_and_keep_usb_bundle_unchanged(monkeypatch):
    profiles = []
    monkeypatch.setattr(ui, "bundled_firmware", lambda profile: profiles.append(profile) or VERSION)
    node = {"board": "scout-c5", "firmware": "1.3.2-scout-gpio-exp.2", "error": ""}
    assert ui.old_firmware(node) and profiles == ["scout-gpio"]
    assert ui.node_profile(dict(node, firmware="1.3.1-scout.1")) == "scout"
    assert ui.node_profile(dict(node, firmware="unknown", capabilities=["gpio-flow2"])) == "scout-gpio"


@pytest.mark.parametrize("profile", flasher.SCOUT_PROFILES)
def test_worker_requires_detach_confirmation_before_opening_scout(tmp_path, profile):
    rig, log = Rig(tmp_path, {}), []
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=True, profile=profile)
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.error == flasher.SCOUT_DETACH and log == []
    assert hardware.port_holder(target["path"]) is None


@pytest.mark.parametrize("path", ["ttyAMA0", "ttyS0", "serial0", "ttyUSB0", "scout-poll"])
def test_worker_never_opens_a_gpio_path_even_if_target_claims_native(tmp_path, path):
    rig, log = Rig(tmp_path, {}), []
    target = dict(node=None, path=str(tmp_path / path), native=True, profile="scout-gpio", scout_detached=True)
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.error == flasher.SCOUT_USB and log == []


@pytest.mark.parametrize("stale", ["standard", "scout", "scout-gpio"])
def test_detected_gpio_update_preserves_family_even_from_stale_usb_selection(tmp_path, stale):
    scout = FakeNode(ONE, board="scout-c5", firmware=VERSION)
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, scout)}, node_cfg(ONE))
    rig.manager.scan()
    target = dict(node=ONE, path=rig.path("ttyACM0"), native=True, profile=stale,
                  expected_chip="auto", scout_detached=True, firmware_selected=True)
    log = []
    job = FlashJob(rig.manager, target, "update", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.state == "done" and ("install", "update") in log
    assert job.target["profile"] == "scout-gpio" and job.manifest == flasher.SCOUT_GPIO_MANIFEST


@pytest.mark.parametrize("profile", flasher.SCOUT_PROFILES)
def test_scout_first_install_has_erasure_then_separate_detach_confirmation(tmp_path, profile):
    app, rig = node_app(tmp_path, ports={})
    log = []
    app.flasher_class = FakeFlasher(log)
    target = dict(node=None, path=str(tmp_path / "ttyACM0"), native=True, configured=False,
                  title="USB C5", profile=profile)
    app.ask_flash(target)
    assert app.screen.title == "Node firmware"
    assert app.screen.options[app.screen.index][0] == profile
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm) and "erases the board" in app.screen.detail
    press(app, "Y")
    assert app.screen.title == "Scout detached?" and log == [] and app.flash_job is None
    assert "top connector" in app.screen.detail and "only" in app.screen.detail
    press(app, "Y")
    finish(app)
    assert app.flash_job.state == "done" and app.flash_job.target["profile"] == profile
    assert ("install", "first") in log


@pytest.mark.parametrize("profile", flasher.SCOUT_PROFILES)
def test_flash_return_matches_the_selected_scout_family(profile):
    returned = {"id": ONE, "port": "/dev/ttyACM0", "board": "scout-c5", "connected": True,
                "firmware": VERSION}
    nodes = SimpleNamespace(known=lambda: [], found=lambda: [returned])
    job = SimpleNamespace(state="done", path="/dev/ttyACM0", target={"node": None, "profile": profile})
    result = ui.Flashing(job).offer(SimpleNamespace(nodes=nodes))
    assert result == (("add", returned) if profile == "scout-gpio" else ("wait", None))


def test_gpio_packager_requires_explicit_flow_configuration_before_creating_output(tmp_path):
    packager = Path(__file__).resolve().parents[1] / "firmware/quartermaster-node/package.py"
    build, out = tmp_path / "build", tmp_path / "out"
    build.mkdir()
    (build / "sdkconfig").write_text("CONFIG_QM_SCOUT_GPIO=y\n")
    result = subprocess.run([sys.executable, str(packager), "--scout-gpio-build", str(build), "--out", str(out)],
                            capture_output=True, text=True)
    assert result.returncode and "explicit C5 flow build" in result.stderr and not out.exists()


def test_explicit_gpio_packager_reproduces_the_bundled_manifest_and_image(tmp_path):
    root = Path(__file__).resolve().parents[1]
    build, out = tmp_path / "build", tmp_path / "out"
    build.mkdir()
    settings = ("CONFIG_QM_SCOUT_GPIO=y", "CONFIG_QM_SCOUT_GPIO_POLL_BENCH=y", "CONFIG_QM_SCOUT_GPIO_FLOW=y",
                "CONFIG_IDF_TARGET_ESP32C5=y", "CONFIG_ESP_CONSOLE_NONE=y", "CONFIG_ESP_CONSOLE_SECONDARY_NONE=y",
                "CONFIG_BOOTLOADER_LOG_LEVEL_NONE=y")
    (build / "sdkconfig").write_text("\n".join(settings))
    (build / "project_description.json").write_text(json.dumps({"project_version": VERSION}))
    selected, piece = flasher.load(flasher.SCOUT_GPIO_MANIFEST)
    merged, _ = piece("merged")
    (build / "quartermaster-node-merged.bin").write_bytes(merged)
    (build / "quartermaster-node.bin").write_bytes(piece("app")[0])
    table = selected["partition_table_offset"]
    (build / "partition-table.bin").write_bytes(merged[table:table + flasher.TABLE_SIZE])
    args = {"extra_esptool_args": {"chip": "esp32c5"},
            "flash_settings": {key: selected[key] for key in ("flash_size", "flash_mode", "flash_freq")},
            "bootloader": {"offset": hex(selected["bootloader_offset"])},
            "app": {"offset": hex(APP), "file": "quartermaster-node.bin"},
            "partition-table": {"offset": hex(table), "file": "partition-table.bin"}}
    (build / "flasher_args.json").write_text(json.dumps(args))
    result = subprocess.run([sys.executable, str(root / "firmware/quartermaster-node/package.py"),
                             "--scout-gpio-build", str(build), "--out", str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    shipped = Path(flasher.SCOUT_GPIO_MANIFEST).parent
    assert {path.name: path.read_bytes() for path in out.iterdir()} == \
        {path.name: path.read_bytes() for path in shipped.iterdir()}
