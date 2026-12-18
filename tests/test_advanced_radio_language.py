"""Advanced radio UI translates presentation without changing received data."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import language
from quartermaster.system.language import message
from quartermaster.ui.status_text import MAX_TEXT, status_message


@pytest.fixture(autouse=True)
def english_again():
    language.set_language("en")
    yield
    language.set_language("en")


def test_known_status_templates_keep_identifiers_and_english_identity(tmp_path):
    templates = (message("Ready"), message("Receiver %s: %+d ppm after %d readings"))
    raw = "Receiver Settings %s: -4 ppm after 6 readings"
    shown = status_message(raw, templates)
    path = tmp_path / "de.json"
    path.write_text(json.dumps({"schema": 1, "language": "de", "messages": {
        "Ready": "Bereit", "Receiver %s: %+d ppm after %d readings": "Empfänger %s: %+d ppm nach %d Messungen"
    }}), encoding="utf-8")
    language.set_language("de", tmp_path)
    assert str(shown) == "Empfänger Settings %s: -4 ppm nach 6 Messungen"
    assert shown == raw and json.loads(json.dumps(shown)) == raw
    assert str(status_message("Ready", templates)) == "Bereit"
    language.set_language("en")
    assert str(shown) == raw


def test_status_allowlist_does_not_translate_unknown_or_malformed_data():
    templates = (message("Receiver %s: %d readings"), message("Value %.1f dB"))
    for raw in ("Settings", "Receiver raw: 3.5 readings", "Value nan dB", "Value 1.00 dB", "x" * (MAX_TEXT + 1)):
        assert status_message(raw, templates) is raw
    assert status_message("Ready", ("Ready",)) == "Ready"
    assert type(status_message("Ready", ("Ready",))) is str
    already = message("Ready")
    assert status_message(already, templates) is already


def test_status_matching_is_bounded_and_uses_literal_separators():
    template = message("%s : %s : %s : %s : %d")
    raw = " : " * 1000 + "not a number"
    assert status_message(raw, (template,)) is raw
    assert status_message("1", (message("%999999999999d"),)) == "1"
    assert status_message("xy", (message("%s%s"),)) == "xy"
    text = "node : named : 2 readings"
    shown = status_message(text, (message("%s : %d readings"),))
    assert isinstance(shown, language.Message) and shown.values == ("node : named", 2)


def test_radio_routes_and_received_message_text_stay_raw(tmp_path):
    from quartermaster.ui import lora_screens, radio_screens, stick_screens
    data = {"schema": 1, "language": "de", "messages": {
        "From": "Von", "Message": "Nachricht", "Packet": "Paket", "Ready": "Bereit", "direct": "direkt"
    }}
    (tmp_path / "de.json").write_text(json.dumps(data), encoding="utf-8")
    language.set_language("de", tmp_path)
    said = SimpleNamespace(mine=False, sender="Message", network="meshtastic", to="", at=100,
                           rssi=-80, hops=0, text="Packet")
    app = SimpleNamespace(lora_feed=SimpleNamespace(clock=lambda: 110))
    rows = lora_screens.MessageDetail(said).rows(app)
    assert str(rows[0][0]) == "Von"
    assert rows[0][1] == "Message" and type(rows[0][1]) is str
    assert rows[-1][1] == "Packet" and type(rows[-1][1]) is str
    assert stick_screens.tuner_words(SimpleNamespace(tuner="Ready", gains=())) == "Ready"
    assert all(type(key) is str and type(icon) is str for key, _label, icon, _detail in radio_screens.ENTRIES)
    assert lora_screens.VIEWS == ("nodes", "chat", "packets")


def test_recognized_status_cache_stays_lazy_across_language_switch(tmp_path):
    templates = (message("Ready"),)
    initial = status_message("Ready", templates)
    (tmp_path / "de.json").write_text(json.dumps({"schema": 1, "language": "de",
                                                 "messages": {"Ready": "Bereit"}}), encoding="utf-8")
    language.set_language("de", tmp_path)
    assert status_message("Ready", templates) is initial
    assert str(initial) == "Bereit" and json.loads(json.dumps(initial)) == "Ready"
