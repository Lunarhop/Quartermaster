"""Opening Alert me about can prepare previews without changing or playing anything."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.ui import recon_screens, screens


def open_alerts(player, cfg):
    opened = []
    app = SimpleNamespace(player=player, cfg=cfg, square=not player.cardputer, push=opened.append)
    settings = screens.Settings(diy=app.square)
    settings.index = next(i for i, item in enumerate(settings.items) if item[0] == "drive_alert_types")
    before = deepcopy(cfg)
    settings.handle(SimpleNamespace(name="ENTER", repeat=False), app)
    assert cfg == before
    assert len(opened) == 1 and isinstance(opened[0], recon_screens.AlertTypes)
    return app, opened[0]


@pytest.mark.parametrize("first,expected", [("caw", ["caw", "siren", "yelp"]), ("yelp", ["yelp", "siren"])])
def test_open_prepares_selected_tone_then_sweeps_once(first, expected):
    prepared = []
    player = SimpleNamespace(cardputer=True, prepare=prepared.append)
    cfg = {"drive_alert_sounds": {drive_watch.TYPES[0]: first}, "drive_alert_volume": "kinda"}
    open_alerts(player, cfg)
    assert prepared == [[(tone, "kinda") for tone in expected]]


def test_open_skips_silent_and_custom_assignments(monkeypatch):
    prepared = []
    player = SimpleNamespace(cardputer=True, prepare=prepared.append)
    monkeypatch.setattr(tones, "known", lambda tone: tone == "my:one")
    selected = dict(zip(drive_watch.TYPES, ("silent", "my:one", "ping")))
    open_alerts(player, {"drive_alert_sounds": selected})
    assert prepared == [[("ping", "medium"), ("siren", "medium"), ("yelp", "medium")]]


@pytest.mark.parametrize("cardputer,cfg", [(False, {}), (True, {"drive_alert_tones": False}),
                                          (True, {"drive_alert_volume": "off"})])
def test_open_skips_diy_and_disabled_audio(cardputer, cfg):
    prepared = []
    open_alerts(SimpleNamespace(cardputer=cardputer, prepare=prepared.append), cfg)
    assert not prepared


@pytest.mark.parametrize("cardputer", [False, True])
@pytest.mark.parametrize("direction,chosen", [("LEFT", "chirp"), ("RIGHT", "shutter")])
def test_tone_step_without_prepare_keeps_assignment_and_previews_once(monkeypatch, cardputer, direction, chosen):
    monkeypatch.setattr(tones, "choices", lambda: tones.ORDER)
    key = drive_watch.TYPES[0]
    app, screen = open_alerts(SimpleNamespace(cardputer=cardputer), {"drive_alert_sounds": {key: "caw"}})
    events = []
    app.preview = lambda tone: events.append(("preview", tone))
    app.change = lambda field, value: events.append((field, value))
    screen.handle(SimpleNamespace(name=direction, repeat=False), app)
    preview = ("preview", chosen)
    save = ("drive_alert_sounds", {key: chosen})
    assert events == ([preview, save] if cardputer else [save, preview])
