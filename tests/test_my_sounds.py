"""Your own alert sounds: WAV files in the sounds folder, sent from the setup page, picked per kind, played and
deleted."""

import http.client
import io
import json
import shutil
import subprocess
import types
import urllib.parse
import wave

import numpy as np
import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.online.setup_server import SetupServer
from quartermaster.system import config
from tests.test_setup import Browser, unlocked


def wav(seconds=1.0, rate=44100, channels=2, width=2, frequency=440.0, level=0.5):
    """A test tone as WAV bytes."""
    t = np.arange(int(rate * seconds)) / rate
    signal = level * np.sin(2 * np.pi * frequency * t)
    if width == 1:
        data = (signal * 127 + 128).astype(np.uint8)
    elif width == 2:
        data = (signal * 32767).astype("<i2")
    else:
        data = (signal * 2147483647).astype("<i4")
    data = np.repeat(data, channels)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(data.tobytes())
    return buffer.getvalue()


@pytest.fixture
def folder(tmp_path):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    tones.use_folder(sounds)
    yield sounds
    tones.use_folder(None)


@pytest.mark.parametrize("rate,channels,width", [(44100, 2, 2), (22050, 1, 2), (8000, 1, 1), (48000, 2, 4)])
def test_any_short_wav_is_read_as_one_channel_at_the_tone_rate_and_made_loud(rate, channels, width):
    samples = tones.read_wav(wav(1.0, rate, channels, width, level=0.3))
    assert abs(len(samples) - tones.RATE) <= 2
    assert 0.99 <= np.max(np.abs(samples)) <= 1.0
    spectrum = np.abs(np.fft.rfft(samples))
    assert abs(np.argmax(spectrum) * tones.RATE / len(samples) - 440) < 5


def test_a_long_sound_is_cut_to_six_seconds_and_fades_out():
    samples = tones.read_wav(wav(9.0, 22050, 1, 2))
    assert len(samples) == int(tones.RATE * tones.MY_SECONDS)
    assert abs(samples[-1]) < 0.01 and abs(samples[0]) < 0.01


@pytest.mark.parametrize("raw", [b"", b"ID3 an mp3 file", wav(0.5, level=0.0)])
def test_anything_else_is_refused(raw):
    with pytest.raises(ValueError):
        tones.read_wav(raw)


def test_names_are_cleaned_to_plain_file_names():
    assert tones.my_name("  Power ✨ Up!.mp3 ") == "Power  Up.mp3"
    assert tones.my_name("../../etc/passwd") == "etcpasswd"
    assert tones.my_name("...") == "" and tones.my_name("") == "" and tones.my_name(None) == ""
    assert len(tones.my_name("x" * 80)) == 32


def test_sounds_in_the_folder_are_tones_after_the_built_in_ones_and_before_silent(folder):
    (folder / "zap.wav").write_bytes(wav())
    (folder / "Alarm.wav").write_bytes(wav())
    (folder / "notes.txt").write_text("not a sound")
    (folder / ".hidden.wav").write_bytes(wav())
    (folder / "Alarm.mp3").write_bytes(b"ID3 the WAV of the same name wins")
    assert tones.my_tones() == ("my:Alarm", "my:zap")
    assert tones.my_path("my:Alarm").suffix == ".wav"
    assert tones.choices() == tones.ORDER[:-1] + ("my:Alarm", "my:zap", "silent")
    assert tones.known("my:zap") and not tones.known("my:gone") and not tones.known("my:../x")
    assert tones.name("my:zap") == "zap"
    rendered = tones.render("my:zap", "high")
    assert abs(len(rendered) - tones.RATE) <= 2
    assert np.abs(tones.render("my:zap", "low")).max() < np.abs(rendered).max() <= 32767 * tones.PEAK + 1


def test_a_sound_replaced_under_the_same_name_plays_new(folder, tmp_path):
    (folder / "zap.wav").write_bytes(wav(frequency=440))
    player = tones.Player(tmp_path / "cache")
    first = player.path("my:zap", "high")
    (folder / "zap.wav").write_bytes(wav(seconds=2.0, frequency=880))
    second = player.path("my:zap", "high")
    assert first != second and first.exists() and second.exists()
    assert player.path("siren", "high").name == "siren-high.wav"


def test_a_kind_alerts_with_your_sound_and_falls_back_when_the_file_is_gone(folder):
    (folder / "zap.wav").write_bytes(wav())
    cfg = {"drive_alert_sounds": {"axon": "my:zap"}}
    assert drive_watch.tone_for(cfg, "axon") == "my:zap"
    (folder / "zap.wav").unlink()
    assert drive_watch.tone_for(cfg, "axon") == "siren"


def test_settings_keep_your_sound_by_name_even_while_its_file_is_missing(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"drive_alert_sounds": {"axon": "my:zap", "flock": "my:../bad", "glasses": "nope"}}))
    sounds = config.load(path)["drive_alert_sounds"]
    assert sounds["axon"] == "my:zap" and sounds["flock"] == "caw" and sounds["glasses"] == "ping"


@pytest.fixture
def page(tmp_path):
    saved = []
    server = SetupServer(tmp_path / "logs", {}, tmp_path / "accounts.json", port=0, host="127.0.0.1",
                         sounds_dir=tmp_path / "sounds", on_sound=saved.append).start()
    server.saved = saved
    yield server
    server.stop()


def send(page, browser, raw, name="Zap", csrf=None):
    conn = http.client.HTTPConnection("127.0.0.1", page.port, timeout=5)
    query = urllib.parse.urlencode({"csrf": csrf or page.csrf, "name": name})
    conn.request("POST", "/sound?" + query, raw, {"Cookie": browser.cookie, "Content-Type": "audio/wav"})
    reply = conn.getresponse()
    body = reply.read()
    conn.close()
    return reply.status, json.loads(body or b"{}")


def test_the_setup_page_keeps_a_sound_as_a_loud_plain_wav_and_lists_it(page, tmp_path):
    browser = unlocked(page)
    status, result = send(page, browser, wav(8.0, 44100, 2, 2, level=0.2))
    assert status == 200 and result == {"ok": True, "detail": "Saved Zap."} and page.saved == ["Zap"]
    with wave.open(str(tmp_path / "sounds" / "Zap.wav"), "rb") as kept:
        assert (kept.getnchannels(), kept.getsampwidth(), kept.getframerate()) == (1, 2, tones.RATE)
        assert kept.getnframes() == int(tones.RATE * tones.MY_SECONDS)
        loudest = np.max(np.abs(np.frombuffer(kept.readframes(kept.getnframes()), "<i2")))
    assert loudest > 0.9 * 32767 * tones.PEAK
    status, html, _ = browser.request("GET", "/")
    assert status == 200 and "Alert sounds" in html and "<td>Zap</td>" in html and 'id="sound-form"' in html


def test_the_setup_page_refuses_what_it_cannot_keep(page, tmp_path):
    browser = unlocked(page)
    assert send(page, browser, b"ID3 not a wav")[1]["ok"] is False
    assert send(page, browser, wav(), name="...")[1]["detail"].startswith("Give the sound a name")
    assert send(page, browser, wav(), csrf="wrong")[0] == 403
    assert send(page, Browser(page.port), wav())[0] == 403
    for i in range(tones.MY_LIMIT):
        assert send(page, browser, wav(0.2), name="s%02d" % i)[1]["ok"]
    full = send(page, browser, wav(0.2), name="one more")[1]
    assert not full["ok"] and "Delete one first" in full["detail"]
    assert send(page, browser, wav(0.3), name="s05")[1]["ok"]      # replacing one is fine
    assert not list((tmp_path / "sounds").glob(".*"))


def test_a_sound_too_big_to_be_one_from_the_page_is_refused_unread(page):
    browser = unlocked(page)
    conn = http.client.HTTPConnection("127.0.0.1", page.port, timeout=5)
    conn.putrequest("POST", "/sound?csrf=%s&name=Big" % page.csrf)
    conn.putheader("Cookie", browser.cookie)
    conn.putheader("Content-Length", str(64 * 1024 * 1024))
    conn.endheaders()
    reply = conn.getresponse()
    assert reply.status == 413 and json.loads(reply.read())["ok"] is False
    conn.close()


def test_a_sound_is_deleted_from_the_setup_page(page, tmp_path):
    browser = unlocked(page)
    send(page, browser, wav())
    status, _, headers = browser.request("POST", "/sound-remove", {"csrf": page.csrf, "name": "Zap"})
    assert status == 303 and headers["Location"] == "/?sound-removed"
    assert not (tmp_path / "sounds" / "Zap.wav").exists()
    (tmp_path / "keep.wav").write_bytes(wav())
    browser.request("POST", "/sound-remove", {"csrf": page.csrf, "name": "../keep"})
    assert (tmp_path / "keep.wav").exists()


def test_settings_lists_your_sounds_plays_them_and_deletes_one_putting_its_kinds_back(tmp_path, drawn):
    from quartermaster.ui import recon_screens, screens
    from tests.test_drive_watch import Player
    from tests.test_ui import make_app, press
    app = make_app(tmp_path)
    app.player = Player()
    press(app, "S")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "my_sounds")
    press(app)
    assert "My alert sounds" in drawn and "None" in drawn
    press(app, "ENTER")
    assert isinstance(app.screen, screens.MySounds) and "No sounds of your own" in drawn
    press(app, "ESC")
    sounds = tmp_path / "tones"
    sounds.mkdir()
    (sounds / "Zap.wav").write_bytes(wav())
    (sounds / "Bell.wav").write_bytes(wav(frequency=880))
    press(app, "ENTER")
    assert "Bell" in drawn and "Zap" in drawn and "unused" in drawn
    press(app, "ENTER")
    assert app.player.calls[-1] == ("my:Bell", None)
    press(app, "ESC")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "drive_alert_types")
    press(app, "ENTER")
    assert isinstance(app.screen, recon_screens.AlertTypes)
    choices = tones.choices()
    assert choices[-3:] == ("my:Bell", "my:Zap", "silent")
    app.screen.index = 1                                       # the second kind is Axon, which plays the siren
    while drive_watch.tone_for(app.cfg, "axon") != "my:Zap":
        press(app, "RIGHT")
    press(app, "ESC")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "my_sounds")
    del drawn[:]
    press(app, "ENTER", "DOWN")
    assert "1 kind" in drawn and "Plays for Axon body cams." in drawn
    press(app, "D")
    assert isinstance(app.screen, screens.Confirm)
    press(app, "RIGHT", "ENTER")
    assert not (sounds / "Zap.wav").exists() and app.cfg["drive_alert_sounds"]["axon"] == "siren"
    assert tones.my_tones() == ("my:Bell",)


def test_mp3_files_copied_in_are_tones_when_ffmpeg_can_play_them(folder, monkeypatch):
    (folder / "Power Up (theme).MP3").write_bytes(b"ID3")
    (folder / "zap.wav").write_bytes(wav())
    monkeypatch.setattr(tones, "_ffmpeg", [None])
    assert tones.my_tones() == ("my:zap",) and not tones.known("my:Power Up (theme)")
    monkeypatch.setattr(tones, "_ffmpeg", ["/usr/bin/ffmpeg"])
    assert tones.my_tones() == ("my:Power Up (theme)", "my:zap")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        whole = wav(1.0, tones.RATE, 1, 2)
        at = whole.find(b"data")
        streamed = bytearray(whole)          # as ffmpeg writes to a pipe: no lengths in the header
        streamed[4:8] = streamed[at + 4:at + 8] = bytes([255]) * 4
        return types.SimpleNamespace(returncode=0, stdout=bytes(streamed))
    monkeypatch.setattr(tones.subprocess, "run", run)
    samples = tones.render("my:Power Up (theme)", "high")
    assert abs(len(samples) - tones.RATE) <= 2 and calls[0][0] == "/usr/bin/ffmpeg"
    assert calls[0][calls[0].index("-t") + 1] == "6" and calls[0][calls[0].index("-i") + 1].endswith(".MP3")
    monkeypatch.setattr(tones.subprocess, "run", lambda argv, **kwargs: types.SimpleNamespace(returncode=1,
                                                                                             stdout=b""))
    with pytest.raises(ValueError):
        tones.render("my:Power Up (theme)", "high")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg here")
def test_a_real_mp3_plays(folder, tmp_path):
    (tmp_path / "in.wav").write_bytes(wav(8.0))
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(tmp_path / "in.wav"), str(folder / "Beep.mp3")],
                   check=True)
    tones._ffmpeg.clear()
    samples = tones.render("my:Beep", "high")
    assert abs(len(samples) - tones.RATE * tones.MY_SECONDS) < tones.RATE * 0.1


def test_the_setup_page_lists_and_deletes_mp3_files_copied_in(page, tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "_ffmpeg", ["/usr/bin/ffmpeg"])
    (tmp_path / "sounds").mkdir()
    (tmp_path / "sounds" / "Copied in.mp3").write_bytes(b"ID3")
    browser = unlocked(page)
    assert "<td>Copied in</td>" in browser.request("GET", "/")[1]
    browser.request("POST", "/sound-remove", {"csrf": page.csrf, "name": "Copied in"})
    assert not (tmp_path / "sounds" / "Copied in.mp3").exists()
