from unittest.mock import Mock

import pytest

from quartermaster.system import hg_hat


def board(tmp_path, **options):
    model = tmp_path / "model"
    model.write_text("Raspberry Pi Zero 2 W Rev 1.0\x00")
    device = Mock(spec=["read_byte_data", "read_i2c_block_data", "close"])
    device.read_byte_data.return_value = 0x6C
    device.read_i2c_block_data.return_value = [0x0F, 0xA0, 0, 0, 82, 1]  # 4.000 V, charging, HUB.
    factory = Mock(return_value=device)
    instance = hg_hat.HGHat("st7735-128", selected=True, model=model, rtc=tmp_path / "rtc",
                            factory=factory, **options)
    return instance, device, factory


def test_reads_verified_hg_registers_without_any_control_writes(tmp_path):
    instance, device, factory = board(tmp_path)
    assert instance.battery() == {"percent": 82, "charging": True}
    factory.assert_called_once_with(1)
    device.read_byte_data.assert_called_once_with(0x50, 0x08)
    device.read_i2c_block_data.assert_called_once_with(0x50, 0, 6)
    device.close.assert_called_once()
    assert instance.status()["reading"]["voltage"] == 4
    assert instance.status()["reading"]["usb_mode"] == "HUB"
    device.read_i2c_block_data.return_value = [0x0E, 0x74, 1, 1, 45, 0]
    assert instance.battery() == {"percent": 45, "charging": False}
    assert instance.status()["reading"]["usb_mode"] == "OTG"


@pytest.mark.parametrize("profile,selected", [("cardputer", True), ("r36max", True),
                                               ("st7735-128", False), ("st7789-240", False)])
def test_hg_never_opens_a_bus_on_other_profiles_or_by_default(tmp_path, profile, selected):
    factory = Mock(side_effect=AssertionError("Unexpected I2C access"))
    instance = hg_hat.HGHat(profile, selected=selected, model=tmp_path / "no-model", factory=factory)
    assert instance.battery() is None
    factory.assert_not_called()


def test_wrong_pi_model_never_opens_i2c(tmp_path):
    instance, _, factory = board(tmp_path)
    instance.model.write_text("Raspberry Pi 4 Model B Rev 1.4\x00")
    assert instance.battery() is None
    factory.assert_not_called()
    assert "Zero 2 W" in instance.status()["error"]


def test_wrong_signature_never_reads_power_data_and_releases_bus(tmp_path):
    instance, device, _ = board(tmp_path)
    device.read_byte_data.return_value = 0xFF
    assert instance.battery() is None
    device.read_i2c_block_data.assert_not_called()
    device.close.assert_called_once()
    assert "signature" in instance.status()["error"]


@pytest.mark.parametrize("values", [None, [], [0] * 6, [15, 160, 2, 0, 82, 1], [15, 160, 0, 2, 82, 1],
                                   [15, 160, 0, 0, 101, 1], [15, 160, 0, 0, 82, 3],
                                   [15, 256, 0, 0, 82, 1], [15, 160, False, 0, 82, 1]])
def test_bad_power_data_never_becomes_a_low_battery_reading(tmp_path, values):
    instance, device, _ = board(tmp_path)
    device.read_i2c_block_data.return_value = values
    assert instance.battery() is None
    assert instance.status()["error"] and instance.status()["reading"] is None
    device.close.assert_called_once()


@pytest.mark.parametrize("error", [FileNotFoundError(), PermissionError(), OSError(), ImportError()])
def test_missing_i2c_and_dependencies_are_reported_without_crashing(tmp_path, error):
    instance, _, factory = board(tmp_path)
    factory.side_effect = error
    assert instance.battery() is None
    assert instance.status()["error"]


def test_error_and_staleness_remove_previous_reading_and_reconnect_works(tmp_path):
    now = [100.0]
    instance, device, _ = board(tmp_path, clock=lambda: now[0])
    assert instance.battery()
    now[0] += 13
    assert instance.status()["reading"] is None
    assert "stale" in instance.status()["error"]
    device.read_i2c_block_data.side_effect = OSError()
    assert instance.battery() is None and instance.status()["reading"] is None
    device.read_i2c_block_data.side_effect = None
    assert instance.battery() and not instance.status()["error"]


def test_rtc_is_identified_by_driver_not_assumed_to_be_rtc0(tmp_path):
    for number, name in [(0, "other-clock"), (1, "rtc-pcf85063 1-0051")]:
        rtc = tmp_path / ("rtc%d" % number)
        rtc.mkdir()
        (rtc / "name").write_text(name)
    assert hg_hat.rtc_name(tmp_path) == "rtc1"
