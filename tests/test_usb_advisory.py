"""The optional Cardputer USB load advisory only changes how the estimate is shown."""

from types import SimpleNamespace

import pytest

from quartermaster.system import config, powerguard
from quartermaster.ui import screens
from quartermaster.ui.gfx import AMBER, MUTED
from tests.test_ui import make_app, press


def load_at(ma):
    return {"devices": [{"kind": "gps"}], "ma": ma, "peak": ma + 500, "budget": 1000,
            "over": ma > 1000, "hubs": {}}


def notify(app, load, kind="over", number=1):
    notice = {"id": number, "kind": kind, "text": powerguard.WORDS[kind]}
    status = {"power": {"notice": notice, "load": load}}
    screens.Wardrive.notices(app, status)
    screens.Wardrive.notices(app, status)
    assert app.drive.guard.said == number


@pytest.fixture
def display_app():
    messages = []
    return SimpleNamespace(cfg={"usb_warn_ma": 1500}, display=SimpleNamespace(profile="cardputer"), square=None,
                           drive=SimpleNamespace(guard=SimpleNamespace(said=None)), messages=messages,
                           toast=lambda text, color, seconds: messages.append(text), _battery_notice=None,
                           recording_alerts=SimpleNamespace(notice=None))


def test_usb_warning_defaults_and_settings_round_trip(tmp_path):
    path = tmp_path / "config.json"
    # Current saves include alert_place. Its absence invokes the legacy volume migration.
    path.write_text('{"hub_power": true, "drive_alert_volume": "high", "alert_place": "bottom"}')
    app = make_app(tmp_path)
    assert app.cfg["usb_warn_ma"] == 1000
    press(app, "S")
    app.screen.index = next(i for i, row in enumerate(app.screen.items) if row[0] == "usb_warn_ma")
    press(app, "ENTER")
    cfg = config.load(path)
    assert cfg["usb_warn_ma"] == 1500 and cfg["power_guard"] is True
    assert cfg["hub_power"] is True and cfg["drive_alert_volume"] == "high"
    press(app, "ENTER")
    assert config.load(path)["usb_warn_ma"] == 1000
    path.write_text('{"usb_warn_ma": 2500}')
    assert config.load(path)["usb_warn_ma"] == 1000


@pytest.mark.parametrize("threshold,ma,warn", [(1000, 1001, True), (1000, 1250, True),
                                               (1500, 1250, False), (1500, 1500, False), (1500, 1501, True)])
def test_only_the_estimate_waits_until_above_the_selected_threshold(display_app, threshold, ma, warn):
    app, load = display_app, load_at(ma)
    app.cfg["usb_warn_ma"] = threshold
    notify(app, load)
    assert app.messages == ([powerguard.WORDS["over"]] if warn else [])
    card = screens.Hardware.power_cards(app, {"load": load})[0]
    assert card["color"] == (AMBER if warn else MUTED)
    assert load["over"] and load["budget"] == powerguard.PORT_MA == 1000
    assert load == load_at(ma)


@pytest.mark.parametrize("kind", ["limit", "eased", "parked", "needs_power"])
def test_real_power_notices_and_per_hub_warnings_remain_visible(display_app, kind):
    app, load = display_app, load_at(1250)
    load["hubs"]["1-1"] = {"over": True, "ma": 950, "nodes": 0}
    notify(app, load)
    notify(app, load, kind, 2)
    assert app.messages == [powerguard.WORDS[kind]]
    app.hw = SimpleNamespace(power=load)
    total, hub = screens.Hardware.power_cards(app, {})
    assert "1,250 mA" in total["title"] and "1,500 mA" in total["detail"]
    assert "Unpowered hub" in hub["title"] and "900 mA" in hub["title"] and hub["color"] == AMBER


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max"])
def test_even_a_copied_preference_has_no_effect_on_other_devices(display_app, profile):
    app, load = display_app, load_at(1250)
    app.display.profile = profile
    app.square = True
    assert all(row[0] != "usb_warn_ma" for row in screens.Settings(diy=True, waveshare=profile != "r36max").items)
    notify(app, load)
    assert app.messages == [powerguard.WORDS["over"]]
    assert screens.Hardware.power_cards(app, {"load": load})[0]["color"] == AMBER


def test_unknown_estimate_preserves_the_warning(display_app):
    notify(display_app, None)
    assert display_app.messages == [powerguard.WORDS["over"]]
