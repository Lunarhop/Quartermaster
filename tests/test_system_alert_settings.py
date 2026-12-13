import pytest

from quartermaster.system import config
from tests.fakes import Display
from tests.test_ui import make_app, press


@pytest.mark.parametrize("size", [None, 128, 240], ids=["cardputer", "1.44-inch", "1.3-inch"])
def test_system_alert_sounds_can_be_changed_independently_on_every_display(tmp_path, monkeypatch, size):
    if size:
        monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    path = tmp_path / "config.json"
    path.write_text('{"drive_alert_tones": false}')
    app = make_app(tmp_path)
    app.open("Settings")
    screen = app.screen
    section = next(i for i, item in enumerate(screen.items) if item[1] == "SYSTEM ALERTS")
    screen.index = section + 1
    assert screen.items[screen.index][:2] == ("storage_alert_sounds", "Storage sounds")
    assert screen.value(app, "storage_alert_sounds") == "On"
    press(app, "ENTER", "DOWN")
    assert screen.items[screen.index][:2] == ("gps_alert_sounds", "GPS fix sounds")
    assert screen.value(app, "gps_alert_sounds") == "Off"
    press(app, "ENTER")
    saved = config.load(path)
    assert saved["storage_alert_sounds"] is False
    assert saved["gps_alert_sounds"] is True
    assert saved["drive_alert_tones"] is False
