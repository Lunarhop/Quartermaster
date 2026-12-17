"""Scout preferences and status do not open serial ports or alter ordinary radios."""

import copy
import json
import time
from types import SimpleNamespace

import pytest

from quartermaster.system import config
from quartermaster.ui import scout_gpio as ui, screens
from tests.fakes import Display
from tests.test_scout_gpio_ui import app_with_nodes, verified
from tests.test_ui import make_app, press, screen_text


@pytest.fixture(autouse=True)
def no_device_access(monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: False)
    monkeypatch.setattr(ui.scout_gpio, "check", lambda **kwargs: pytest.fail("No physical GPIO access"))


@pytest.mark.parametrize("band", ["2.4", "5", "all"])
def test_band_round_trip_is_independent_of_usb_and_gps(tmp_path, band):
    app, rig = app_with_nodes(tmp_path)
    previous = copy.deepcopy(app.cfg)
    app.change("scout_scan_band", band)
    loaded = config.load(tmp_path / "config.json")
    assert loaded["scout_scan_band"] == band
    assert {k: v for k, v in app.cfg.items() if k != "scout_scan_band"} == {
        k: v for k, v in previous.items() if k != "scout_scan_band"}
    assert not app.scout.available() and not rig.bus.ports


@pytest.mark.parametrize("bad", [True, 5, "6", "5+6", [], {"band": "5"}])
def test_invalid_saved_band_uses_five_ghz_default(tmp_path, bad):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scout_scan_band": bad}))
    assert config.load(path)["scout_scan_band"] == "5"


def test_settings_only_exposes_scout_on_cardputer_zero():
    assert "scout_scan_band" in {item[0] for item in screens.Settings(cardputer=True).items}
    for page in (screens.Settings(), screens.Settings(cardputer="cardputer"),
                 screens.Settings(diy=True, cardputer=True), screens.Settings(diy=True, waveshare=True)):
        assert "scout_scan_band" not in {item[0] for item in page.items}


def test_my_nodes_band_picker_saves_preference_without_claiming_scans(tmp_path, monkeypatch, drawn):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = app_with_nodes(tmp_path)
    app._scout_gpio_last_check = ui.LastCheck(verified(), "", time.monotonic())
    app.open_nodes()
    assert "5 GHz selected" in screen_text(app, drawn)
    press(app, "ENTER", "B", "DOWN", "ENTER")
    assert app.cfg["scout_scan_band"] == "2.4"
    text = screen_text(app, drawn)
    assert "2.4 GHz" in text and "Unavailable" in text
    assert "Factory firmware: hub unavailable" in text
    assert not rig.bus.ports


def test_hardware_names_scout_but_identity_does_not_imply_scanning(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = app_with_nodes(tmp_path)
    app._scout_gpio_last_check = ui.LastCheck(verified(), "", time.monotonic())
    app.open("Hardware")
    cards = app.screen.cards(app)
    card = next(card for card in cards if card["tag"] == "SCOUT")
    assert card["title"] == "Scout Cap · ESP32-C5"
    assert card["right"] == "Not scanning" and not card["bands"]
    assert "5 GHz selected" in card["detail"]
    assert any(card["tag"] == "GPS" for card in cards)
    assert not rig.bus.ports


def test_cached_identity_does_not_use_live_scanning_color(tmp_path):
    app, _ = app_with_nodes(tmp_path)
    app._scout_gpio_last_check = ui.LastCheck(verified(), "", time.monotonic())
    assert ui.last_check_word(app) == ("Last verified", ui.MUTED)
    app.scout = SimpleNamespace(status=lambda: {"scanning": True})
    assert ui.last_check_word(app) == ("Scanning", ui.GREEN)


def test_actual_source_status_and_counters_are_visible(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: True)
    app, _ = app_with_nodes(tmp_path)
    app.cfg["scout_scan_band"] = "all"
    app.scout = SimpleNamespace(status=lambda: {"state": "scanning", "scanning": True,
                                                "active_bands": ("5",), "received": 9})
    card = ui.hardware_card(app)
    assert card["right"] == "Scanning" and card["bands"] == ("5",)
    assert "9 observations" in card["detail"]
    assert "2.4" not in card["detail"]  # show actual active bands, not a broader saved preference
    assert ui.last_check_word(app)[0] == "Scanning"


def test_non_cardputer_cannot_change_band_or_show_scout(tmp_path, monkeypatch):
    monkeypatch.setattr(Display, "profile", "desktop")
    app = make_app(tmp_path)
    before = copy.deepcopy(app.cfg)
    monkeypatch.setattr(ui.scout_gpio, "configured", lambda **kwargs: pytest.fail("No GPIO access on DIY"))
    app.change("scout_scan_band", "all")
    assert app.cfg == before and ui.hardware_card(app) is None


def test_setting_rolls_back_if_save_fails(tmp_path, monkeypatch):
    app, _ = app_with_nodes(tmp_path)
    monkeypatch.setattr(app, "save", lambda: False)
    app.change("scout_scan_band", "all")
    assert app.cfg["scout_scan_band"] == "5"


def test_band_change_refused_during_recon(tmp_path):
    app, _ = app_with_nodes(tmp_path)
    app.recon.state = "running"
    app.change("scout_scan_band", "all")
    assert app.cfg["scout_scan_band"] == "5"
    app.recon.state = "stopped"
