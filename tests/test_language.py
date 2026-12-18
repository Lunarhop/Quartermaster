"""Language switches change presentation, never scan settings or recorded data."""

import json

import pytest

from quartermaster.system import config, language
from quartermaster.system.language import count_message, message


@pytest.fixture(autouse=True)
def english_again():
    language.set_language("en")
    yield
    language.set_language("en")


def pack(tmp_path, code="fr", messages=None, plurals=None):
    data = {"schema": 1, "language": code, "messages": messages or {"Settings": "Réglages"},
            "plurals": plurals or {}}
    path = tmp_path / (code + ".json")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_explicit_markers_switch_without_changing_identity_or_data(tmp_path):
    label, ssid = message("Settings"), "Settings"
    pack(tmp_path)
    assert str(label) == "Settings"
    language.set_language("fr", tmp_path)
    assert str(label) == "Réglages"
    assert f"{label}" == "Réglages"
    assert label == "Settings" and hash(label) == hash("Settings")
    assert {"Settings": 7}[label] == 7
    assert json.loads(json.dumps([label, ssid])) == ["Settings", "Settings"]
    assert str(ssid) == "Settings"
    language.set_language("en")
    assert str(label) == "Settings"


def test_deferred_formatting_nested_labels_and_raw_names(tmp_path):
    pack(tmp_path, messages={"Settings": "Réglages", "%s: %d saved": "%s : %d enregistrés",
                            "Receiver {name}": "Récepteur {name}"})
    text = message("%s: %d saved") % (message("Settings"), 3)
    raw = message("Receiver {name}").format(name="Settings")
    language.set_language("fr", tmp_path)
    assert str(text) == "Réglages : 3 enregistrés"
    assert str(raw) == "Récepteur Settings"
    assert str("[" + message("Settings").upper() + "]") == "[RÉGLAGES]"
    assert text == "Settings: 3 saved"


def test_join_resolves_marked_parts_and_separator_only_for_display(tmp_path):
    pack(tmp_path, messages={" and ": " et ", "Settings": "Réglages"})
    joined = message(" and ").join([message("Settings"), "Settings"])
    language.set_language("fr", tmp_path)
    assert str(joined) == "Réglages et Settings"
    assert joined == "Settings and Settings"
    assert str(language.join_messages(" / ", [message("Settings"), "Settings"])) == "Réglages / Settings"


@pytest.mark.parametrize("code,counts,categories", [
    ("ar", [0, 1, 2, 3, 10, 11, 99, 100, 103],
     ["zero", "one", "two", "few", "few", "many", "many", "other", "few"]),
    ("pl", [0, 1, 2, 5, 12, 22, 101], ["many", "one", "few", "many", "many", "few", "many"]),
    ("fr", [0, 1, 2, 1000000], ["one", "one", "other", "many"]),
    ("hi", [0, 1, 2], ["one", "one", "other"]),
    ("bn", [0, 1, 2], ["one", "one", "other"]),
    ("fa", [0, 1, 2], ["one", "one", "other"]),
    ("zh-Hans-CN", [0, 1, 2], ["other"] * 3),
    ("zh-Hant-TW", [0, 1, 2], ["other"] * 3),
    ("zh-Hant-HK", [0, 1, 2], ["other"] * 3),
])
def test_integer_plural_categories(code, counts, categories):
    assert [language.plural_category(count, code) for count in counts] == categories


def test_plural_lookup_uses_complete_phrases(tmp_path):
    pack(tmp_path, "pl", plurals={"%d radio": {"one": "%d radio", "few": "%d radia", "many": "%d radioodbiorników",
                                              "other": "%d radioodbiornika"}})
    labels = [count_message(n, "%d radio", "%d radios") for n in (1, 2, 5)]
    language.set_language("pl", tmp_path)
    assert [str(x) for x in labels] == ["1 radio", "2 radia", "5 radioodbiorników"]
    assert [str.__str__(x) for x in labels] == ["1 radio", "2 radios", "5 radios"]


@pytest.mark.parametrize("translated", ["%s enregistré", "%d %d enregistrés", "{bad.__class__}", "bad\u202eText"])
def test_bad_pack_is_rejected_atomically(tmp_path, translated):
    pack(tmp_path)
    language.set_language("fr", tmp_path)
    pack(tmp_path, "de", {"%d saved": translated})
    with pytest.raises(language.PackError):
        language.set_language("de", tmp_path)
    assert language.current() == "fr"
    assert str(message("Settings")) == "Réglages"


@pytest.mark.parametrize("raw", ['{"schema":1,"schema":1}', '{"schema":true,"language":"fr","messages":{}}',
                                 '[]', '{bad', '\ud800'])
def test_invalid_json_or_schema_has_controlled_failure(tmp_path, raw):
    (tmp_path / "fr.json").write_bytes(raw.encode("utf-8", errors="surrogatepass"))
    with pytest.raises(language.PackError):
        language.read_pack("fr", tmp_path)


def test_unknown_language_and_oversized_pack_are_rejected(tmp_path):
    for code in ("../../private", "fr.json", "", "xx"):
        with pytest.raises(language.PackError):
            language.read_pack(code, tmp_path)
    (tmp_path / "fr.json").write_bytes(b" " * (language.MAX_BYTES + 1))
    with pytest.raises(language.PackError, match="too large"):
        language.read_pack("fr", tmp_path)


def test_language_setting_is_independent_and_defaults_to_english():
    assert config.DEFAULTS["language"] == "en"
    values = next(item[2] for item in config.SETTINGS if item[0] == "language")
    assert [row[0] for row in values] == list(language.CODES)
    assert len(set(row[0] for row in values)) == 13
    assert config.DEFAULTS["deep_scan"] is False
    assert config.DEFAULTS["wifi_adapters"] == "all"
    assert config.DEFAULTS["scout_scan_band"] == "5"


def test_shipped_packs_match_explicit_source_catalog():
    from tools.language_catalog import sources
    messages, plurals = sources()
    for code in language.CODES:
        data = language.read_pack(code)
        assert set(data["messages"]) == set(messages), code
        assert set(data["plurals"]) == set(plurals), code
        assert data["review_status"] == ("source" if code == "en" else "draft")


def test_marker_lookup_failure_never_hides_an_english_label(monkeypatch):
    monkeypatch.setattr(language, "_messages", {"%d saved": "%Q"})
    assert str(message("%d saved") % 4) == "4 saved"
    assert str(message("Untranslated diagnostic")) == "Untranslated diagnostic"


def test_rtl_interpolation_isolates_identifiers_without_mutating_them(tmp_path):
    pack(tmp_path, "ar", messages={"Receiver %s: %d": "المستقبل %s: %d", "Receiver {name}": "المستقبل {name}"})
    identifier = "wlan1 -67 dBm 192.168.1.10"
    label = message("Receiver %s: %d") % (identifier, 5)
    language.set_language("ar", tmp_path)
    rendered = str(label)
    assert "\u2066" + identifier + "\u2069" in rendered
    assert "\u20665\u2069" in rendered
    assert label == "Receiver wlan1 -67 dBm 192.168.1.10: 5"
    assert identifier == "wlan1 -67 dBm 192.168.1.10"
    assert "\u2066wlan1\u2069" in str(message("Receiver {name}").format(name="wlan1"))


def test_language_change_preserves_radio_configuration_and_rolls_back_failed_save(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.ui import textlayout
    app = make_app(tmp_path)
    before = dict(app.cfg)
    monkeypatch.setattr(textlayout, "language_available", lambda code: True)
    app.change("language", "es")
    assert language.current() == "es"
    assert {key: value for key, value in app.cfg.items() if key != "language"} == {
        key: value for key, value in before.items() if key != "language"}
    assert config.load(tmp_path / "config.json")["language"] == "es"
    monkeypatch.setattr(app, "save", lambda: False)
    app.change("language", "en")
    assert language.current() == "es" and app.cfg["language"] == "es"
    app.shutdown()


def test_language_picker_shortcut_and_english_escape(tmp_path):
    from tests.test_ui import make_app, press
    from quartermaster.ui import screens
    app = make_app(tmp_path, language="es")
    app.open("Settings")
    press(app, "L")
    assert isinstance(app.screen, screens.Picker)
    assert app.screen.title == "Language"
    assert app.screen.options[0][:2] == ("en", "English")
    app.screen.index = 0
    press(app, "ENTER")
    assert language.current() == "en" and app.cfg["language"] == "en"
    app.open(message("Hardware"))
    assert isinstance(app.screen, screens.Hardware)
    app.shutdown()
