"""Scout and node translations change display text without changing device identity or actions."""

import copy
from types import SimpleNamespace

import pytest

from quartermaster.nodes import biscuit, flasher
from quartermaster.system import language
from quartermaster.ui import biscuit_screen, fox_screen, node_screen, scout_gpio
from quartermaster.ui.screens import nodes


@pytest.fixture
def translated(monkeypatch):
    monkeypatch.setattr(language, "_code", "fr")
    monkeypatch.setattr(language, "_messages", {
        "My nodes": "Mes nœuds", "Top connector": "Connecteur supérieur",
        "USB connection": "Connexion USB", "Name": "Nom", "Role": "Rôle",
        "Scanner": "Scanner traduit", "All supported": "Toutes prises en charge",
        "Scanning": "Balayage", "Scans": "Balaye", "Scans channel %s": "Balaye le canal %s",
        "not heard yet": "pas encore reçu", "No Wi-Fi adapter here covers %s GHz.": "Aucun adaptateur pour %s GHz.",
        "Radio helper failed: %s": "Échec radio : %s",
        "Needs a firmware update": "Mise à jour du micrologiciel requise",
        "This %s is an early sample (revision %d.%d) and cannot run the node firmware.":
            "Ce %s est un prototype (révision %d.%d) incompatible avec le micrologiciel du nœud.",
        "Check Cap and Grove power in Settings.": "Vérifiez l’alimentation Cap et Grove dans les réglages.",
        "Check the USB connection": "Vérifiez la connexion USB",
        "Scout experimental connection failed; existing radios are unchanged":
            "Échec de la connexion Scout ; les radios existantes restent inchangées",
        "The 6 GHz adapter went away. Plug it back in and press OK to start again.":
            "Reconnectez l’adaptateur 6 GHz, puis appuyez sur OK.",
        "VERY COLD": "TRÈS FROID",
    })
    monkeypatch.setattr(language, "_plurals", {
        "Your %d wireless node stops until this node is the hub again.": {
            "one": "Votre %d nœud sans fil attend que ce nœud redevienne le concentrateur.",
            "other": "Vos %d nœuds sans fil attendent que ce nœud redevienne le concentrateur.",
        },
    })


def test_scout_and_node_menu_routes_stay_english_while_labels_switch(translated):
    assert [(key, str(label)) for key, label, *_ in scout_gpio.ScoutMenu.ENTRIES] == [
        ("gpio", "Connecteur supérieur"), ("usb", "Connexion USB")]
    assert node_screen.ENTRIES[0][0] == "nodes"
    assert str(node_screen.ENTRIES[0][1]) == "Mes nœuds"
    assert node_screen.ENTRIES[0][1] == "My nodes"


def test_node_actions_keep_names_ids_roles_and_band_values(translated, monkeypatch):
    node = {"id": "aabbccddeeff", "name": "Scanning", "configured": True, "error": "",
            "wireless": False, "port": "/dev/ttyUSB0", "hub": False, "hub_ready": False,
            "board": "stamp-c5", "capabilities": ("espnow", "wifi24", "wifi5"), "ble": True,
            "wifi_band": "auto", "led": "none", "firmware": "1.0.0"}
    monkeypatch.setattr(nodes, "old_firmware", lambda value: False)
    before = copy.deepcopy(node)
    actions = {key: (label, value) for key, label, value in nodes.NodeDetail.actions(node)}
    assert str(actions["name"][0]) == "Nom"
    assert str(actions["name"][1]) == "Scanning"
    assert str(actions["hub"][0]) == "Rôle"
    assert str(actions["hub"][1]) == "Scanner traduit"
    assert actions["hub"][1] == "Scanner"
    assert [value for value, *_ in nodes.band_choices(node)] == ["auto", "2.4", "5"]
    assert str(actions["band"][1]) == "Toutes prises en charge"
    assert node == before


def test_node_and_flash_status_translation_preserves_classification(translated):
    source = flasher.EARLY % ("ESP32-C5", 0, 1)
    shown = nodes.flash_error(source)
    assert str(shown) == "Ce ESP32-C5 est un prototype (révision 0.1) incompatible avec le micrologiciel du nœud."
    assert shown == source
    job = SimpleNamespace(error=source, target={})
    screen = nodes.Flashing(job)
    assert screen.permanent()
    assert str(screen.error_text()) == str(shown)
    assert job.error == source and type(job.error) is str
    assert str(nodes.node_status("Needs a firmware update")) == "Mise à jour du micrologiciel requise"
    raw = "ttyUSB0: unexpected bytes 01 ff"
    assert nodes.flash_error(raw) is raw and nodes.node_status(raw) is raw


@pytest.mark.parametrize("source,expected", [
    ("Check Cap and Grove power in Settings.", "Vérifiez l’alimentation Cap et Grove dans les réglages."),
    ("Check the USB connection", "Vérifiez la connexion USB"),
    ("Scout experimental connection failed; existing radios are unchanged",
     "Échec de la connexion Scout ; les radios existantes restent inchangées"),
])
def test_scout_status_messages_are_explicit_and_keep_originals(translated, source, expected):
    shown = scout_gpio.scout_error(source)
    assert str(shown) == expected and shown == source
    raw = "custom serial error: " + source
    assert scout_gpio.scout_error(raw) is raw


def test_biscuit_advertised_identity_is_never_translated(translated):
    app = SimpleNamespace(biscuit=SimpleNamespace(running=False), cfg={"biscuit_name": "quartermaster"})
    assert biscuit_screen.reports_as(app) == "Pager:v1.1.0 QUARTERMASTER"
    assert str(biscuit_screen.WORDS[biscuit.SCANNING][0]) == "Balayage"
    assert str(biscuit_screen.node_mode_error(biscuit.GONE)) == "Reconnectez l’adaptateur 6 GHz, puis appuyez sur OK."
    assert str(biscuit_screen.helper_status("Radio helper failed: Scans")) == "Échec radio : Scans"


def test_hunt_modes_and_notes_translate_but_radio_names_and_errors_do_not(translated):
    hunt = SimpleNamespace(snapshot=lambda: {"notes": ["No Wi-Fi adapter here covers 6 GHz."]},
                           radios=lambda: [("Scans", "Scans channel 6", 0, "raw radio diagnostic")])
    rows = fox_screen.FoxRadios().rows(SimpleNamespace(fox=hunt))
    words = [str(row[1]) for row in rows]
    assert words[:3] == ["Scans", "Balaye le canal 6, pas encore reçu", "raw radio diagnostic"]
    assert "Aucun adaptateur pour 6 GHz." in words
    assert str(fox_screen.LEVEL_NAMES[0]) == "TRÈS FROID"
    assert tuple(fox_screen.LEVEL_NAMES) == fox_screen.foxhunt.LEVELS


def test_hub_stop_warning_uses_complete_plural_message(translated):
    assert str(nodes.NodeDetail.stops(1)).startswith("Votre 1 nœud sans fil attend")
    assert str(nodes.NodeDetail.stops(2)).startswith("Vos 2 nœuds sans fil attendent")
    assert nodes.NodeDetail.stops(2) == "Your 2 wireless nodes stop until this node is the hub again."
