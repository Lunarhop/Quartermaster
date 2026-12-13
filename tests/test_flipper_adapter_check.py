"""The bench report must not turn host observations into a hardware compatibility claim."""

import json
from pathlib import Path

import pytest

from tools import flipper_adapter_check as check


def host(tmp_path, switch="0", power="255", cmdline="console=tty1 root=private-value"):
    for name, value in ((check.SWITCH, switch), (check.POWER, power), ("proc/cmdline", cmdline)):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
    return tmp_path


def test_missing_controls_and_uart_do_not_count_as_a_ready_board(tmp_path):
    report = check.inspect("babelfin", tmp_path)
    assert not report["adapter_detected"] and not report["uart_qualified"]
    assert report["gpio_usb_switch"]["state"] == "missing"
    assert report["expansion_5v"]["state"] == "missing"
    assert report["uart"]["state"] == "unresolved"
    assert len(report["issues"]) == 4


def test_normal_host_state_cannot_qualify_an_unmeasured_accessory(tmp_path, monkeypatch):
    root = host(tmp_path)
    monkeypatch.setattr(check, "_character_target", lambda p: root / "dev/ttyS0" if p.name == "serial0" else None)
    report = check.inspect("cardconverter-v2", root)
    assert report["issues"] == []
    assert report["uart"]["alias"] == "serial0"
    assert report["uart"]["state"] == "present"
    assert not report["uart_qualified"] and not report["adapter_detected"]
    assert "private-value" not in json.dumps(report)


def test_usb_routing_and_unpowered_rail_are_reported_without_writes(tmp_path, monkeypatch):
    root = host(tmp_path, switch="255", power="0")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    def forbidden(*args, **kwargs):
        raise AssertionError("The bench tool must not write host state")
    monkeypatch.setattr(Path, "write_text", forbidden)
    monkeypatch.setattr(Path, "write_bytes", forbidden)
    report = check.inspect("babelfin", root)
    assert any("USB routing is enabled" in item for item in report["issues"])
    assert any("reports off" in item for item in report["issues"])
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("value", ["", "-1", "256", "9999", "gpio", "255\n0"])
def test_invalid_sysfs_values_are_unknown_not_gpio_or_power_on(tmp_path, value):
    report = check.inspect("babelfin", host(tmp_path, switch=value, power=value))
    assert report["gpio_usb_switch"]["state"] == "invalid"
    assert report["expansion_5v"]["state"] == "invalid"


def test_unreadable_controls_are_reported(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("permission denied")
    monkeypatch.setattr(Path, "read_text", denied)
    report = check.inspect("babelfin", tmp_path)
    assert report["gpio_usb_switch"]["state"] == "unreadable"
    assert report["expansion_5v"]["state"] == "unreadable"


def test_bluetooth_alias_and_its_fallback_are_excluded(tmp_path, monkeypatch):
    target = tmp_path / "dev/ttyS0"
    monkeypatch.setattr(check, "_character_target", lambda p: target)
    assert check.inspect("babelfin", host(tmp_path))["uart"]["state"] == "unresolved"


def test_uart_device_is_never_opened_even_for_reading(tmp_path, monkeypatch):
    root = host(tmp_path)
    target = root / "dev/ttyS0"
    monkeypatch.setattr(check, "_character_target", lambda p: target if p.name == "ttyS0" else None)
    original = Path.open
    def guarded(path, *args, **kwargs):
        assert path.parent != root / "dev", "serial devices must not be opened"
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    assert check.inspect("babelfin", root)["uart"]["device"] == str(target)


def test_an_ordinary_file_is_not_a_uart(tmp_path):
    root = host(tmp_path)
    (root / "dev").mkdir()
    (root / "dev/ttyS0").write_text("not a device", encoding="utf-8")
    assert check.inspect("babelfin", root)["uart"]["state"] == "unresolved"


@pytest.mark.parametrize("console", ["serial0", "ttyS0", "/dev/ttyS0"])
def test_console_conflicts_are_reported_without_other_boot_arguments(tmp_path, console):
    report = check.inspect("babelfin", host(tmp_path, cmdline="console=%s,115200 secret=value" % console))
    assert report["uart_consoles"] == [console.removeprefix("/dev/")]
    assert any("kernel console" in item for item in report["issues"])
    assert "secret" not in json.dumps(report)


def test_json_cli_keeps_the_inspection_only_status(tmp_path, monkeypatch, capsys):
    inspect = check.inspect
    monkeypatch.setattr(check, "inspect", lambda adapter: inspect(adapter, host(tmp_path)))
    assert check.main(["--adapter", "babelfin", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["inspection_only"] and not report["uart_qualified"]
