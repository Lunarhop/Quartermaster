import json
from unittest.mock import Mock

import pytest

from quartermaster.system import config
from quartermaster.ui import orientation, screens
from quartermaster.ui.app import HardwareWatch
from quartermaster.ui.hg_screen import HGStatus
from tests.fakes import Display
from tests.test_ui import make_app, press


@pytest.mark.parametrize("profile", ["cardputer", "r36max", "st7735-128", "st7789-240"])
def test_only_waveshare_profiles_offer_or_apply_diy_settings(tmp_path, monkeypatch, profile):
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    if profile != "cardputer":
        monkeypatch.setattr(Display, "width", 240, raising=False)
        monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path)
    app.display.set_rotation, app.keyboard.set_rotation = Mock(), Mock()
    app.open("Settings")
    keys = {item[0] for item in app.screen.items}
    expected = profile in orientation.PROFILES
    assert ("hat_rotation" in keys) == expected
    assert ("pi_hat" in keys) == expected
    assert ("hg_status" in keys) == expected
    app.change("hat_rotation", 90)
    app.change("pi_hat", "hg")
    if expected:
        app.display.set_rotation.assert_called_once_with(90)
        app.keyboard.set_rotation.assert_called_once_with(90)
        saved = config.load(tmp_path / "config.json")
        assert saved["hat_rotation"] == 90 and saved["pi_hat"] == "hg"
        assert app.diy_hat is None  # Selection takes effect only next launch.
        assert screens.Settings.value(app, "pi_hat").endswith(" *")
    else:
        app.display.set_rotation.assert_not_called()
        app.keyboard.set_rotation.assert_not_called()
        assert app.cfg["hat_rotation"] == 0 and app.cfg["pi_hat"] == "none"


@pytest.mark.parametrize("value", [True, "90", 1, -90, 360, 45, None])
def test_invalid_saved_rotation_falls_back_to_original_orientation(tmp_path, value):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"hat_rotation": value}))
    assert config.load(path)["hat_rotation"] == 0
    with pytest.raises(ValueError):
        orientation.checked(value)


@pytest.mark.parametrize("side", [128, 240])
def test_hg_status_opens_and_scrolls_at_native_size(tmp_path, monkeypatch, side):
    monkeypatch.setattr(Display, "profile", "st7735-128" if side == 128 else "st7789-240", raising=False)
    monkeypatch.setattr(Display, "width", side, raising=False)
    monkeypatch.setattr(Display, "height", side, raising=False)
    app = make_app(tmp_path, pi_hat="hg")
    app.diy_hat = Mock(enabled=True)
    app.diy_hat.status.return_value = {"reading": {"percent": 82, "voltage": 4.0, "charging": True,
                                                   "adapter_present": True, "usb_mode": "HUB"},
                                      "rtc": "rtc1", "error": ""}
    app.open("Settings")
    app.screen.index = next(i for i, row in enumerate(app.screen.items) if row[0] == "hg_status")
    assert press(app, "ENTER").size == (side, side)
    assert isinstance(app.screen, HGStatus)
    assert "RTC: rtc1" in app.screen.rows(app)[0]
    for _ in range(11):
        assert press(app, "DOWN").size == (side, side)
    app.diy_hat.status.return_value = {"reading": None, "rtc": "", "error": "HG I2C access denied"}
    assert app.compose().size == (side, side)
    assert "access denied" in app.screen.rows(app)[1]


def test_hg_read_failure_does_not_reuse_old_battery_for_power_decisions(monkeypatch):
    from quartermaster.system import hardware, powerguard
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    monkeypatch.setattr(hardware, "bluetooth_adapters", lambda: [])
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: [])
    monkeypatch.setattr(powerguard, "usb_load", lambda **_: {})
    reader = Mock(side_effect=[{"percent": 4, "charging": False}, None, {"percent": 5, "charging": True}])
    watch = HardwareWatch(gps_ports=lambda: [], battery_reader=reader)
    watch.refresh()
    assert watch.battery == {"percent": 4, "charging": False}
    watch.refresh()
    assert watch.battery is None
    watch.refresh()
    assert watch.battery == {"percent": 5, "charging": True}


def test_failed_hg_setting_save_keeps_previous_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(Display, "profile", "st7789-240", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path)
    monkeypatch.setattr(app, "save", lambda: False)
    app.change("pi_hat", "hg")
    assert app.cfg["pi_hat"] == "none" and app.diy_hat is None


@pytest.mark.parametrize("profile", ["cardputer", "st7735-128", "st7789-240"])
def test_startup_scopes_saved_rotation_and_hg_to_waveshare(tmp_path, monkeypatch, profile):
    from quartermaster import __main__
    from quartermaster.logbook.gnss import GPS
    from quartermaster.modes import engine
    from quartermaster.system import hg_hat
    from quartermaster.ui import app as app_module, display, hat, keys

    panel, keyboard = Mock(profile=profile), Mock()
    monkeypatch.setattr(display, "FramebufferDisplay", lambda: panel)
    monkeypatch.setattr(keys, "EvdevInput", lambda: keyboard)
    monkeypatch.setattr(hat, "HatDisplay", lambda _: panel)
    monkeypatch.setattr(hat, "HatInput", lambda: keyboard)
    monkeypatch.setattr(config, "load", lambda: {"hat_rotation": 180, "pi_hat": "hg"})
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    monkeypatch.setattr(__main__.signal, "signal", lambda *_: None)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(GPS, "run", lambda self, stopped: stopped.wait(5))
    factory = Mock(return_value=Mock(enabled=True))
    monkeypatch.setattr(hg_hat, "HGHat", factory)

    def create(*args, **options):
        if profile == "cardputer":
            assert "diy_hat" not in options
            assert options["hw"]._battery_reader is None
            factory.assert_not_called()
            panel.set_rotation.assert_not_called()
            keyboard.set_rotation.assert_not_called()
        else:
            factory.assert_called_once_with(profile, selected=True)
            assert options["diy_hat"] is factory.return_value
            assert options["hw"]._battery_reader is factory.return_value.battery
            panel.set_rotation.assert_called_once_with(180)
            keyboard.set_rotation.assert_called_once_with(180)
        return Mock(logs_dir=tmp_path)

    monkeypatch.setattr(app_module, "App", create)
    assert __main__.main(["--display", profile, "--no-splash"]) == 0
