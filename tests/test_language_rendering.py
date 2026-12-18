"""Language glyph coverage, cached shaping and display-only truncation."""

from hashlib import sha256
import json
import unicodedata

from PIL import Image, ImageChops, ImageDraw
import pytest

from quartermaster.ui import gfx, textlayout
from quartermaster.system import language


SAMPLES = {
    "zh-Hans-CN": "设置语言 简体中文",
    "zh-Hant-TW": "設定語言 繁體中文臺灣",
    "zh-Hant-HK": "設置語言 繁體中文香港",
    "ar": "الشبكة اللاسلكية",
    "fa": "زبان فارسی",
    "hi": "हिन्दी क्षेत्र",
    "bn": "বাংলা সংযোগ",
}


@pytest.fixture(autouse=True)
def locale(monkeypatch):
    monkeypatch.setattr(textlayout, "current_locale", lambda: "en")


def test_fallback_font_assets_match_their_coverage_manifest():
    manifest = json.loads((textlayout.FONTS / "language-fonts.json").read_text(encoding="utf-8"))
    assert set(manifest["fonts"]) == {"QuartermasterUI-Regular.ttf", "QuartermasterUI-Bold.ttf"}
    for filename, record in manifest["fonts"].items():
        data = (textlayout.FONTS / filename).read_bytes()
        assert len(data) == record["bytes"]
        assert sha256(data).hexdigest() == record["sha256"]
    for text in SAMPLES.values():
        assert not textlayout.missing_characters(text), text
    for _, native, _, _ in language.LANGUAGES:
        assert not textlayout.missing_characters(native), native


def test_every_catalog_character_is_present_in_both_ui_font_weights():
    for path in sorted(language.PACKS.glob("*.json")):
        pack = json.loads(path.read_text(encoding="utf-8"))
        texts = list(pack["messages"].values()) + [text for forms in pack["plurals"].values()
                                                for text in forms.values()]
        for weight in ("Regular", "Bold"):
            for text in texts:
                printable = "".join(char for char in text if char.isprintable())
                assert not textlayout.missing_characters(printable, weight), (path.name, text, weight)


@pytest.mark.parametrize("code", ("en", "fr", "es", "de", "pl", "it", *SAMPLES))
def test_latin_data_keeps_the_original_face_and_pixels_in_every_language(code, monkeypatch):
    monkeypatch.setattr(textlayout, "current_locale", lambda: code)
    face = gfx.font("mono", 10)
    text = "SSID Settings 192.168.1.10 -67 dBm"
    resolved, tag = textlayout.resolve(face, text)
    assert resolved is face and tag is None
    canvas = gfx.Canvas()
    canvas.put((4, 4), text, face)
    expected = Image.new("RGB", (gfx.W, gfx.H), gfx.BG)
    ImageDraw.Draw(expected).text((4, 4), text, font=face, fill=gfx.TEXT)
    assert ImageChops.difference(expected, canvas.image).getbbox() is None
    assert canvas.text_width(text, face) == face.getlength(text, "L")


@pytest.mark.parametrize("code", SAMPLES)
@pytest.mark.parametrize("anchor,xy", (("la", (6, 4)), ("ra", (315, 4)), ("ma", (160.5, 45.25)),
                                       ("lm", (3.84375, 90)), ("ls", (5, 120)), ("la", (-2.5, -1.25))))
def test_complex_cached_text_matches_pillow_raqm(code, anchor, xy, monkeypatch):
    if not textlayout.shaping_available():
        pytest.skip("RAQM is required for complex-script raster validation")
    monkeypatch.setattr(textlayout, "current_locale", lambda: code)
    text, role = SAMPLES[code], gfx.font("ui", 11)
    face, tag = textlayout.resolve(role, text)
    assert face is not role
    expected = Image.new("RGB", (gfx.W, gfx.H), gfx.BG)
    ImageDraw.Draw(expected).text(xy, text, font=face, fill=gfx.TEXT, anchor=anchor, language=tag)
    for _ in range(2):
        canvas = gfx.Canvas()
        canvas.put(xy, text, role, anchor=anchor)
        assert ImageChops.difference(expected, canvas.image).getbbox() is None
        assert canvas.text_width(text, role) == face.getlength(text, "L", language=tag)


def test_regional_chinese_forms_are_selected_by_language_tag(monkeypatch):
    if not textlayout.shaping_available():
        pytest.skip("RAQM is required for OpenType localized forms")
    images = []
    for code in ("zh-Hans-CN", "zh-Hant-TW", "zh-Hant-HK"):
        monkeypatch.setattr(textlayout, "current_locale", lambda: code)
        canvas = gfx.Canvas()
        canvas.put((5, 5), "骨直令", gfx.font("ui", 30))
        images.append(canvas.image.tobytes())
    assert len(set(images)) == 3


@pytest.mark.parametrize("text,expected", (("कि", ("कि",)), ("क्षेत्र", ("क्षे", "त्र")),
                                          ("সংযোগ", ("সং", "যো", "গ")), ("g\u0300", ("g\u0300",)),
                                          ("👩‍💻", ("👩‍💻",)), ("🇨🇦", ("🇨🇦",))))
def test_truncation_boundaries_keep_marks_conjuncts_and_joiners(text, expected):
    assert textlayout.clusters(text) == expected


@pytest.mark.parametrize("code", SAMPLES)
@pytest.mark.parametrize("width", (0, 4, 12, 27, 60, 120, 232, 310))
def test_fitted_strings_stay_inside_the_field_without_detached_marks(code, width, monkeypatch):
    monkeypatch.setattr(textlayout, "current_locale", lambda: code)
    text = SAMPLES[code] + " " + SAMPLES[code]
    canvas, face = gfx.Canvas(), gfx.font("ui", 11)
    result = canvas.fit(text, width, face)
    assert canvas.text_width(result, face) <= width
    prefix = result.removesuffix("…").rstrip()
    if prefix:
        assert any("".join(textlayout.clusters(text)[:i]).rstrip() == prefix
                   for i in range(1, len(textlayout.clusters(text)) + 1))
        assert not unicodedata.combining(prefix[-1]) == 9


def test_fitting_and_wrapping_rtl_values_balance_isolates():
    canvas, face = gfx.Canvas(), gfx.font("ui", 11)
    text = "الشبكة \u2066192.168.1.10 -67 dBm\u2069 متصلة"
    for width in (28, 60, 110, 310):
        fitted = canvas.fit(text, width, face, direction="rtl")
        assert fitted.count("\u2066") == fitted.count("\u2069")
        assert canvas.text_width(fitted, face, direction="rtl") <= width
        for line in canvas.wrap(text, width, face, direction="rtl"):
            assert line.count("\u2066") == line.count("\u2069")
            assert canvas.text_width(line, face, direction="rtl") <= width


def test_cjk_line_break_units_keep_punctuation_with_their_words():
    assert textlayout.line_units("（語言）設定，返回。") == ["（語", "言）", "設", "定，", "返", "回。"]


def test_unavailable_shaping_does_not_claim_complex_language_support(monkeypatch):
    monkeypatch.setattr(textlayout, "shaping_available", lambda: False)
    assert textlayout.language_available("en") and textlayout.language_available("pl")
    assert not any(textlayout.language_available(code) for code in SAMPLES)
    assert textlayout.options("rtl", "ar") == {}


@pytest.mark.parametrize("size", ((320, 170), (240, 240), (128, 128)))
@pytest.mark.parametrize("code", SAMPLES)
def test_ui_fields_fit_all_display_widths_with_explicit_rtl_alignment(size, code, monkeypatch):
    monkeypatch.setattr(textlayout, "current_locale", lambda: code)
    monkeypatch.setattr(language, "direction", lambda: "rtl" if code in ("ar", "fa") else "ltr")
    canvas, width = gfx.Canvas(size), size[0] - 16
    used = canvas.ui_text((8, 20), SAMPLES[code], gfx.font("ui", 11), width=width)
    ink = ImageChops.difference(canvas.image, Image.new("RGB", size, gfx.BG)).getbbox()
    assert used <= width
    assert ink and ink[0] >= 7 and ink[2] <= size[0] - 7
    assert ink[1] >= 16 and ink[3] <= 36


def test_only_marked_interface_messages_inherit_rtl_direction(monkeypatch):
    monkeypatch.setattr(language, "direction", lambda: "rtl")
    monkeypatch.setattr(language, "translate", lambda text: "Wi-Fi الشبكة")
    marked = language.message("Wi-Fi network")
    assert textlayout.ui_direction(marked) == "rtl"
    assert textlayout.ui_direction("Wi-Fi الشبكة") is None
    assert textlayout.ui_direction("Settings") is None
    recorded = []
    original = gfx._length

    def length(face, text, direction=None, language=None):
        recorded.append(direction)
        return original(face, text, direction, language)

    monkeypatch.setattr(gfx, "_length", length)
    canvas = gfx.Canvas()
    canvas.text_width(marked, gfx.font("ui", 11))
    canvas.text_width(str(marked), gfx.font("ui", 11))
    assert recorded == ["rtl", None]


@pytest.mark.parametrize("code", language.CODES)
def test_save_and_discard_labels_do_not_need_ellipsis_in_three_choice_dialogs(code, monkeypatch):
    monkeypatch.setattr(textlayout, "current_locale", lambda: code)
    try:
        language.set_language(code)
        canvas = gfx.Canvas()
        for source in ("Cancel", "Stop + save", "Stop, don't save"):
            label = language.message(source)
            # Cardputer: 89px button, four pixels of padding on each side.
            assert canvas.text_width(label, gfx.font("bold", 10)) <= 81, (code, source, str(label))
            assert canvas.fit(label, 81, gfx.font("bold", 10)) == str(label)
            # The 128px HAT shows one selected choice with navigation marks.
            assert canvas.text_width("‹ " + label + " ›", gfx.font("ui", 11)) <= 118, (code, source)
    finally:
        language.set_language("en")
