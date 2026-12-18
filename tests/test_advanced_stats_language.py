"""Stats and assignment translations leave credentials, service data and radio choices intact."""

import copy
from types import SimpleNamespace

import pytest

from quartermaster.online import stats
from quartermaster.system import language
from quartermaster.ui import stats_screen
from quartermaster.ui.control_text import footer_words
from quartermaster.ui.screens.radio_assignments import choose_radio


@pytest.fixture
def translated(monkeypatch):
    monkeypatch.setattr(language, "_code", "fr")
    monkeypatch.setattr(language, "_messages", {
        "Networks": "Réseaux", "since %s": "depuis %s", "Sign in": "Connexion",
        "Signed in to Wardrift as %s": "Connexion à Wardrift : %s",
        "Wardrift ended the sign-in. Sign in again": "Session Wardrift terminée. Reconnectez-vous",
        "Auto": "Automatique", "Disabled": "Désactivé", "%s Wi-Fi scanning": "Balayage Wi-Fi %s",
        "Scan supported bands automatically": "Balayage automatique des bandes prises en charge",
        "Skip this adapter": "Ignorer cet adaptateur", "Site": "Site traduit", "Actions": "Actions traduites",
    })
    monkeypatch.setattr(language, "_plurals", {
        "%d day ago": {"one": "il y a %d jour", "other": "il y a %d jours"},
        "%d day": {"one": "%d jour", "other": "%d jours"},
        "%d badge": {"one": "%d insigne", "other": "%d insignes"},
        "in %d day": {"one": "en %d jour", "other": "en %d jours"},
    })


def test_stats_localizes_owned_labels_and_counts_without_rewriting_service_data(translated):
    numbers = {"user": "Networks", "hero": "Sign in", "since": "2026-01-01", "streak": 2}
    before = copy.deepcopy(numbers)
    assert str(stats_screen.subline("wardrift", numbers)) == "Sign in · Networks · depuis 2026"
    assert str(dict(stats_screen.tiles("wardrift", numbers))["Streak"]) == "2 jours"
    assert str(stats_screen.ago(2 * 86400)) == "il y a 2 jours"
    assert stats_screen.pills("wdgwars", {"badges": 1500})[0][0] == "★ 1,500 insignes"
    assert stats_screen.gain({"growth": (3, 2 * 86400), "last_find": None}, 0)[0] == "▲ 3 en 2 jours"
    assert numbers == before
    known = stats_screen.stats_words("Signed in to Wardrift as Networks")
    assert known == "Signed in to Wardrift as Networks"
    assert str(known) == "Connexion à Wardrift : Networks"
    raw = "Wardrift answered 400: Networks is a service response"
    assert stats_screen.stats_words(raw) is raw


def test_stats_sign_in_callback_and_service_identity_survive_translation(translated, monkeypatch):
    screen = stats_screen.StatsPages()
    app = SimpleNamespace()
    called = []
    monkeypatch.setattr(screen, "sign_in", lambda owner: called.append(owner))
    view = {"service": "wardrift", "busy": False, "ready": False, "state": stats.SIGN_IN}
    label, _, callback = screen.action(app, view)
    assert label == "Sign in" and str(label) == "Connexion"
    assert not called
    callback()
    assert called == [app] and view["service"] == "wardrift"


def test_radio_labels_translate_but_saved_role_and_advertised_label_do_not(translated):
    radio = {"radio_id": "wifi:" + "1" * 32, "interface": "Auto", "label": "Disabled"}
    before = copy.deepcopy(radio)
    pushed, changed = [], []
    app = SimpleNamespace(wardriving=False, recon_running=False, cfg={}, push=pushed.append,
                          change=lambda *values: changed.append(values))
    choose_radio(app, radio)
    picker = pushed[0]
    assert str(picker.title) == "Balayage Wi-Fi Auto"
    assert [(value, str(label)) for value, label, _ in picker.options] == [
        ("auto", "Automatique"), ("off", "Désactivé")]
    picker.on_select("off")
    assert changed == [("radio_assignments", {radio["radio_id"]: {"mode": "off", "label": "Disabled"}})]
    assert radio == before


def test_stats_footer_keeps_control_identity_until_handheld_mapping(translated):
    canvas = SimpleNamespace(text_width=lambda text, face: len(str(text)))
    ui = SimpleNamespace(handheld=True, small=None, size=240)
    foot = stats_screen.StatsPages.snug_foot(canvas, ui, "↔ site · OK sign in · K3 actions")
    assert foot == "↔ site · OK sign in · K3 actions"
    assert str(footer_words(foot, handheld=True)) == "↔ site traduit · A connexion · X actions traduites"
