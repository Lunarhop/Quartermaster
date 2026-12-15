"""A build must fail the Scout guard if UART/GPIO setup or USB transport changes."""

import json
from pathlib import Path

import pytest

from tools import check_scout_build


@pytest.fixture
def compiled(tmp_path, monkeypatch):
    (tmp_path / "sdkconfig").write_text("\n".join(check_scout_build.REQUIRED))
    (tmp_path / "project_description.json").write_text(json.dumps({"target": "esp32c5", "project_version": "test"}))
    symbols = {"main": " U hub_init\n U scan_init\n", "uplink":
               " U usb_serial_jtag_read_bytes\n U usb_serial_jtag_write_bytes\n"}
    monkeypatch.setattr(check_scout_build.subprocess, "check_output",
                        lambda args, **kw: symbols[Path(args[-1]).name.split(".")[0]])
    return tmp_path, symbols


def test_compiled_scout_keeps_its_usb_transport(compiled):
    assert check_scout_build.check(compiled[0]) == "test"


@pytest.mark.parametrize("object_name,symbol", [("main", "gpio_config"), ("main", "led_init"),
                                               ("uplink", "uart_driver_install"), ("uplink", "uart_write_bytes")])
def test_compiled_gpio_or_uart_use_is_refused(compiled, object_name, symbol):
    build, symbols = compiled
    symbols[object_name] += " U " + symbol
    with pytest.raises(ValueError, match="GPIO/UART"):
        check_scout_build.check(build)


@pytest.mark.parametrize("flag", sorted(check_scout_build.REQUIRED))
def test_wrong_profile_or_console_setting_is_refused(compiled, flag):
    build, _ = compiled
    (build / "sdkconfig").write_text("\n".join(check_scout_build.REQUIRED - {flag}))
    with pytest.raises(ValueError, match="configuration"):
        check_scout_build.check(build)


@pytest.mark.parametrize("symbol", ["usb_serial_jtag_read_bytes", "usb_serial_jtag_write_bytes"])
def test_missing_usb_direction_is_refused(compiled, symbol):
    build, symbols = compiled
    symbols["uplink"] = symbols["uplink"].replace(symbol, "missing")
    with pytest.raises(ValueError, match="native USB"):
        check_scout_build.check(build)
