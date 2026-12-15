import time
from unittest.mock import Mock

import pytest

from quartermaster.online import uploads
from quartermaster.system.clock_health import ClockStatus
from quartermaster.ui import screens
from quartermaster.ui.screens.system_clock import SystemClock, health
from tests.fakes import FIX
from tests.test_ui import make_app, press, screen_text


def setup_clock(tmp_path, state=ClockStatus(False, False, checked=5)):
    app = make_app(tmp_path)
    app.clock_health = Mock()
    app.clock_health.status.return_value = state
    app.clock_health.enable_network_time.return_value = True
    return app


def test_network_time_needs_confirmation_and_rechecks_are_read_only(tmp_path, drawn):
    app = setup_clock(tmp_path)
    press(app, "S")
    app.screen.index = next(i for i, row in enumerate(app.screen.items) if row[0] == "system_clock")
    assert "Network time off" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, SystemClock)
    assert "No fresh GPS time" in screen_text(app, drawn)
    press(app, "R", "ENTER")
    app.clock_health.status.assert_any_call(refresh=True)
    assert isinstance(app.screen, screens.Confirm) and app.screen.choice == 0
    press(app, "ENTER")
    app.clock_health.enable_network_time.assert_not_called()
    press(app, "ENTER", "RIGHT", "ENTER")
    app.clock_health.enable_network_time.assert_called_once_with(confirmed=True)
    app.clock_health.status.return_value = ClockStatus(True, False, result="requested", checked=10)
    assert "Unsynchronized" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, SystemClock)
    assert app.clock_health.enable_network_time.call_count == 1
    app.clock_health.status.return_value = ClockStatus(True, True, checked=15)
    assert "Synchronized" in screen_text(app, drawn)


def test_repair_is_locked_during_recording_including_between_prompt_and_confirmation(tmp_path):
    app = setup_clock(tmp_path)
    press(app, "L", "I", "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    app._drive_waits = True
    press(app, "RIGHT", "ENTER")
    app._drive_waits = False
    assert "Stop recording" in app.toast_text
    app.start_wardrive()
    try:
        assert app.wardriving
        app.push(SystemClock())
        press(app, "ENTER")
        assert "Stop recording" in app.toast_text and isinstance(app.screen, SystemClock)
        assert app.wardriving
        app.clock_health.enable_network_time.assert_not_called()
    finally:
        app.stop_wardrive(show=False, upload=False)


@pytest.mark.parametrize("keys", [("L",), ("L", "S"), ("L", "S", "K")])
def test_date_failure_shortcut_returns_to_same_screen_without_changing_time(tmp_path, keys):
    app = setup_clock(tmp_path)
    press(app, *keys)
    original = app.screen
    press(app, "I")
    assert isinstance(app.screen, SystemClock)
    press(app, "ESC")
    assert app.screen is original
    app.clock_health.enable_network_time.assert_not_called()
    assert not app.sent


def test_gps_disagreement_uses_status_bar_without_polling_the_os(tmp_path, drawn):
    app = setup_clock(tmp_path, ClockStatus(True, True, checked=5))
    gps_date = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
    app.gps.fix = dict(FIX, utc=gps_date)
    text = screen_text(app, drawn)
    assert "TIME!" in text and "GPS 14" in text
    assert not app.clock_health.mock_calls
    press(app, "L", "I")
    text = screen_text(app, drawn)
    assert "Check clock" in text and gps_date[:10] in text and "behind GPS" in text
    app.gps.fix = dict(app.gps.fix, age_seconds=6)
    text = screen_text(app, drawn)
    assert "TIME!" not in text and "No fresh GPS time" in text
    assert health(ClockStatus(True, True), None)[0] == "Synchronized"
    assert not app.clock_health.enable_network_time.called


def test_denied_repair_hands_off_to_os_and_does_not_retry(tmp_path, drawn):
    app = setup_clock(tmp_path, ClockStatus(False, False, result="failed", checked=5))
    press(app, "L", "I")
    assert "OS settings" in screen_text(app, drawn)
    press(app, "R")
    app.clock_health.enable_network_time.assert_not_called()


def test_saved_key_date_error_shows_clock_shortcut(tmp_path, drawn):
    app = setup_clock(tmp_path)
    app.tests["wigle"] = uploads.RETRY, uploads.CERTIFICATE_DATE
    press(app, "L", "S", "K", "DOWN")
    assert "Press I to check the clock" in screen_text(app, drawn)
    assert not app.sent


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max"])
def test_other_platforms_keep_existing_clock_controls(tmp_path, monkeypatch, profile):
    from tests.fakes import Display
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path)
    assert app.clock_health is None
    app.open("Settings")
    assert all(row[0] != "system_clock" for row in app.screen.items)
    app.open("Logs")
    previous = app.screen
    press(app, "I")
    assert app.screen is previous
