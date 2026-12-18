"""Recon translations affect display text, never captured identifiers or routing."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quartermaster.alerts import drive_watch, recon, tones
from quartermaster.modes import report
from quartermaster.radio.vendor_prefixes import VENDOR_PREFIXES
from quartermaster.system import language
from quartermaster.ui import recon_screens, recon_text, report_text
from quartermaster.ui.control_text import footer_words
from quartermaster.ui.screens.performance import drive_rows


@pytest.fixture(autouse=True)
def english_again():
    language.set_language("en")
    yield
    language.set_language("en")


def translate(tmp_path, messages):
    (tmp_path / "fr.json").write_text(json.dumps({
        "schema": 1, "language": "fr", "messages": messages, "plurals": {},
    }), encoding="utf-8")
    language.set_language("fr", tmp_path)


def test_square_footer_translates_actions_after_physical_key_mapping(tmp_path):
    translate(tmp_path, {"Open": "Ouvrir", "Actions": "Actions", "Hold %s": "Maintenir %s"})
    hint = language.message("OK open · K3 actions")
    hat = footer_words(hint)
    handheld = footer_words(hint, handheld=True)
    assert hat == "OK open · Hold K3"
    assert str(hat) == "OK ouvrir · Maintenir K3"
    assert handheld == "A open · X actions"
    assert str(handheld) == "A ouvrir · X actions"


def test_square_unknown_footer_retains_explicit_translation_and_data(tmp_path):
    translate(tmp_path, {"OK inspect %s · K2 back": "OK examiner %s · K2 retour"})
    hint = language.message("OK inspect %s · K2 back") % "Unchanged-SSID"
    assert str(footer_words(hint, handheld=True)) == "A examiner Unchanged-SSID · B retour"
    assert footer_words("Unchanged-SSID") == "Unchanged-SSID"


def test_performance_radio_headings_are_explicit_and_keep_saved_values(tmp_path):
    translate(tmp_path, {"Radio %d": "Récepteur %d", "Monitor pool": "Groupe de moniteurs"})
    report = {"radios": [{"name": "Radio 2"}, {"name": "Monitor pool"}, {"name": "Unchanged adapter"}]}
    before = json.dumps(report)
    headings = [value for label, value, *_ in drive_rows(report) if label == ""]
    assert "Récepteur 2" in list(map(str, headings))
    assert "Groupe de moniteurs" in list(map(str, headings))
    assert "Unchanged adapter" in headings
    assert json.dumps(report) == before


@pytest.mark.parametrize("size", (128, 240))
@pytest.mark.parametrize("code", language.CODES[1:])
def test_translated_hat_home_keeps_all_physical_controls_visible(size, code, tmp_path, monkeypatch):
    from quartermaster.ui import gfx, textlayout
    from tests.fakes import Display
    from tests.test_ui import make_app

    monkeypatch.setattr(Display, "profile", "st7735-128" if size == 128 else "st7789-240", raising=False)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", size, raising=False)
    app = make_app(tmp_path)
    language.set_language(code)
    drawn, original = [], gfx.Canvas.put

    def record(canvas, xy, text, face, fill=gfx.TEXT, anchor="la", **options):
        if canvas.image.size == (size, size):
            drawn.append((str(text), *canvas.ink(xy, text, face, anchor, **options)))
            if xy[1] >= app.square.bottom - (2 if size == 240 else 10):
                actual, locale = textlayout.resolve(face, str(text))
                bounds = actual.getbbox(str(text), anchor=anchor,
                                        **textlayout.options(options.get("direction"), locale))
                assert 0 <= xy[1] + bounds[1] <= xy[1] + bounds[3] <= size, (code, text, xy, bounds)
        return original(canvas, xy, text, face, fill, anchor, **options)

    monkeypatch.setattr(gfx.Canvas, "put", record)
    try:
        app.compose()
        assert all(0 <= left <= right <= size for _, left, right in drawn), drawn
        words = [text for text, *_ in drawn]
        assert "OK" in words and "K2" in words
        assert any("K3" in text for text in words)
    finally:
        app.shutdown()


def test_recon_known_labels_keep_original_identity_and_cover_backend_tables():
    for marked, original in ((recon_text.CATEGORY_LABELS, drive_watch.LABELS),
                             (recon_text.CATEGORY_NAMES, drive_watch.NAMES),
                             (recon_text.CATEGORY_SHORT, drive_watch.SHORT),
                             (recon_text.FLOOD_NAMES, drive_watch.FLOOD_NAMES),
                             (recon_text.CONFIDENCE_NAMES, recon.CONFIDENCE_NAMES)):
        assert marked == original
        assert all(isinstance(value, language.Message) for value in marked.values())
    assert recon_text.TONE_NAMES == {key: value[0] for key, value in tones.TONES.items()}
    assert recon_screens.Recon.SORTS == ("threat", "signal", "recent")


def test_known_classifier_evidence_has_explicit_ui_templates():
    tree = ast.parse(Path(recon.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Tuple) or len(node.elts) != 3:
            continue
        if not any(isinstance(part, ast.Name) and part.id in {"LOW", "MEDIUM", "STRONG", "NONE"}
                   for part in ast.walk(node.elts[1])):
            continue
        value = node.elts[2]
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            marked = recon_text.evidence_text(value.value)
            assert isinstance(marked, language.Message), value.value
            assert marked == value.value
    for _, _, _, value in VENDOR_PREFIXES:
        marked = recon_text.evidence_text(value)
        assert isinstance(marked, language.Message), value
        assert marked == value


def test_received_name_vendor_address_and_recorded_evidence_stay_unchanged(tmp_path):
    device = {
        "transport": "wifi", "address": "00:25:DF:11:22:33", "name": "Signal",
        "vendor": "Vendor", "category": "camera", "label": "Camera", "confidence": 2,
        "evidence": "camera-like advertised name", "channel": 6, "frequency": 2437,
        "security": "WPA2", "rssi": -67, "best_rssi": -60, "count": 3,
        "last_seen": 98, "first_seen": 80,
    }
    before = json.dumps(device, sort_keys=True)
    app = SimpleNamespace(recon=SimpleNamespace(device=lambda *key: device, clock=lambda: 100))
    translate(tmp_path, {"Signal": "Signal traduit", "Vendor": "Fabricant", "Camera": "Caméra",
                         "Medium evidence": "Indices moyens", "camera-like advertised name": "Nom évoquant une caméra"})
    rows = recon_screens.ReconDetail("wifi", device["address"]).rows(app)
    assert str(recon_screens.device_title(device)) == "Signal"
    assert next(value for label, value, *rest in rows if label == "Name") == "Signal"
    assert next(value for label, value, *rest in rows if label == "Vendor") == "Vendor"
    assert str(next(value for label, value, *rest in rows if label == "Kind")) == "Caméra"
    assert "Nom évoquant une caméra" in [str(row[1]) for row in rows]
    assert json.dumps(device, sort_keys=True) == before


def test_external_evidence_and_unknown_errors_are_not_interpreted():
    raw = "Receiver: raw field 0x42, vendor-specific explanation"
    assert recon_text.evidence_text(raw) is raw
    assert recon_text.recon_error(raw) is raw
    assert recon_screens.device_title({"transport": "ble", "name": "Camera", "address": "01:02:03:04:05:06"}) == "Camera"


@pytest.mark.parametrize("evidence", [
    "Disconnect burst: 30 frames to everyone in 3 s from several senders, ch 6",
    "Disconnect burst: 14 frames in 3 s from 00:25:DF:11:22:33; 9 to everyone, ch 11",
    "LoRaWAN address prefix of NetID 000013; the likeliest of several operators",
    "Same name open on 00:11:22:33:44:55 and protected on 66:77:88:99:AA:BB; different makers; "
    "Same access point 00:11:22:33:44:55 on channels 1 and 6 within 3 s",
    "My alerts: veh*; camera-like advertised name",
])
def test_compound_app_evidence_is_deferred_and_keeps_english_record(evidence):
    marked = recon_text.evidence_text(evidence)
    assert isinstance(marked, language.Message)
    assert marked == evidence and str(marked) == evidence
    assert json.loads(json.dumps(marked)) == evidence


def test_flood_headings_translate_only_app_owned_names(tmp_path):
    translate(tmp_path, {"Flood: %d new %s": "Afflux : %d nouveaux %s", "drones": "drones repérés",
                         "Disconnect flood": "Rafale de déconnexions"})
    shown = {"flood": True, "category": "drone", "name": "Flood: 16 new drones"}
    assert str(recon_text.flood_title(shown)) == "Afflux : 16 nouveaux drones repérés"
    assert shown["name"] == "Flood: 16 new drones"
    assert str(recon_text.flood_title({"name": "Disconnect flood"})) == "Disconnect flood"
    assert str(recon_text.flood_title({"source": "scan", "incident": "deauth", "name": "Disconnect flood"})) == "Rafale de déconnexions"


@pytest.mark.parametrize("count", [1, 2, 1500])
def test_report_templates_cover_generated_findings_without_changing_statistics(count):
    found = {"wifi": count, "weak": count, "open": count, "wps": count, "tkip": count,
             "modern": 0, "hidden": count, "bands": {"6": count},
             "busiest": (100, count), "truncated": True}
    before = json.dumps(found, sort_keys=True)
    for _, value in report.findings(found):
        marked = report_text.finding_text(value)
        assert isinstance(marked, language.Message), value
        assert marked == value and str(marked) == value
    for _, _, value in report.GRADES:
        assert isinstance(report_text.verdict_text(value), language.Message)
    assert json.dumps(found, sort_keys=True) == before
