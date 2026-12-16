"""Gh0st's OS switch, app setting and controller choice are separate."""

import pytest

from quartermaster.online import updates_check
from quartermaster.system import hardware
from quartermaster.ui import app as app_module, gfx
from tests.fakes import Hardware
from tests.test_ui import make_app


def switch(root, index, name, soft, hard, kind="bluetooth"):
    folder = root / ("rfkill%d" % index)
    folder.mkdir()
    for key, value in (("type", kind), ("name", name), ("soft", soft), ("hard", hard)):
        (folder / key).write_text(str(value) + "\n")
    return folder


def test_blocks_are_per_controller_and_disappear_when_cleared(tmp_path):
    assert hardware.bluetooth_blocks(tmp_path / "hidden") == {}
    internal = switch(tmp_path, 7, "hci2", 1, 0)
    external = switch(tmp_path, 2, "hci0", 1, 1)
    switch(tmp_path, 3, "hci1", 0, 0)
    switch(tmp_path, 4, "hci1", 1, 0, kind="wlan")
    switch(tmp_path, 5, "platform", 1, 1)
    assert hardware.bluetooth_blocks(tmp_path) == {"hci2": "soft", "hci0": "hard"}
    (internal / "soft").write_text("0\n")
    (external / "name").unlink()
    assert hardware.bluetooth_blocks(tmp_path) == {}


@pytest.mark.parametrize("gh0st", [True, False])
def test_only_gh0st_reads_rfkill_and_refreshes_the_display(tmp_path, monkeypatch, gh0st):
    monkeypatch.setattr(updates_check, "on_gh0st", lambda: gh0st)
    hw = Hardware()
    hw.bluetooth = [{"name": "hci2", "label": "Built-in Bluetooth", "external": False},
                    {"name": "hci0", "label": "USB Bluetooth", "external": True}]
    switch_dir = switch(tmp_path, 4, "hci2", 1, 0)
    reads, reader = [], hardware.bluetooth_blocks

    def blocks():
        reads.append(True)
        return reader(tmp_path)

    monkeypatch.setattr(hardware, "bluetooth_blocks", blocks)
    monkeypatch.setattr(hardware, "bluetooth_adapters", lambda: hw.bluetooth)
    for key in ("wifi_adapters", "gps_candidates", "rtl_sdr_dongles", "stalled_usb_adapters"):
        monkeypatch.setattr(hardware, key, lambda: [])
    monkeypatch.setattr(app_module, "serial_ports", lambda: [])
    monkeypatch.setattr(app_module.adsb, "find_decoder", lambda: "")
    watch = app_module.HardwareWatch()
    app = make_app(tmp_path, hw=hw, ble_source="auto")
    app.cfg["ble"] = True
    app.open("Hardware")

    def details():
        watch.refresh()
        hw.gh0st_bt_blocks = watch.gh0st_bt_blocks
        return [card["detail"] for card in app.screen.cards(app) if card["tag"] == "BT"]

    try:
        if gh0st:
            assert details() == ["Off in Gh0st OS. Check Settings > Bluetooth", "Enabled in Quartermaster settings"]
            assert (switch_dir / "soft").read_text() == "1\n"
            (switch_dir / "soft").write_text("0\n")
            assert details() == ["Enabled in Quartermaster settings"] * 2
            assert len(reads) == 2
        else:
            assert details() == ["Bluetooth scanning is enabled"] * 2
            assert not reads
    finally:
        app.shutdown()


def test_hardware_distinguishes_settings_from_an_os_block(tmp_path):
    hw = Hardware(adapters=[])
    hw.gh0st_bt_blocks = {"hci0": "hard"}
    hw.bluetooth.append({"name": "hci1", "label": "USB Bluetooth", "external": True})
    app = make_app(tmp_path, hw=hw)
    app.open("Hardware")

    def details():
        cards = app.screen.cards(app)
        assert all("Bluetooth still scans" not in card.get("detail", "") for card in cards)
        shown = [card["detail"] for card in cards if card["tag"] == "BT"]
        assert all(gfx.Canvas().text_width(line, gfx.font("ui", 8)) <= gfx.W - 57 for line in shown)
        return shown

    try:
        assert details() == ["Bluetooth scan is off in Quartermaster"] * 2
        app.cfg.update(ble=True, ble_source="internal")
        assert details() == ["Bluetooth blocked by hardware", "Not selected. Bluetooth radio is Built-in only"]
        app.cfg["ble_source"] = "external"
        assert details() == ["Not selected. Bluetooth radio is USB only", "Enabled in Quartermaster settings"]
        hw.bluetooth.clear()
        assert details() == ["Check Gh0st OS > Settings > Bluetooth"]
    finally:
        app.shutdown()
