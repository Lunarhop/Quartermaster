"""Listen: the frequencies and presets, what rtl_fm is asked and what it says, the sound, the recording, and one time
of listening from start to the polite end, all with stand-ins for rtl_fm and the player."""

import os
import signal
import struct
import subprocess
import sys
import threading
import time
import wave
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb
from quartermaster.sdr import bands as band_names
from quartermaster.sdr import listen, runner
from quartermaster.system import config
from tests.test_ui import wait_for

np = pytest.importorskip("numpy")
posix = pytest.mark.skipif(sys.platform == "win32", reason="the sound of rtl_fm is read from a pipe, as Linux has them")
pytestmark = pytest.mark.usefixtures("no_stray_radios")
NOW = 1_800_000_000
ROOMY = lambda path: SimpleNamespace(free=10 ** 9)      # noqa: E731
OPENED = ("Found 1 device(s):\n  0:  RTLSDRBlog, Blog V4, SN: 00000001\n\nUsing device 0: Generic RTL2832U OEM\n"
          "Found Rafael Micro R828D tuner\nRTL-SDR Blog V4 Detected\nTuner gain set to automatic.\n"
          "Tuned to 98352000 Hz.\nOversampling input by: 6x.\nOutput at 170000 Hz.\n")


def want(hz=121500000, mode=listen.AM, gain=-1, ppm=0, index=0):
    return listen.Want(hz, mode, gain, ppm, index)


# Frequencies and presets
def test_rtl_fm_is_asked_for_one_frequency_and_never_for_a_squelch_of_its_own():
    assert listen.command("/usr/bin/rtl_fm", want()) == [
        "/usr/bin/rtl_fm", "-d", "0", "-f", "121500000", "-M", "am", "-s", "12000", "-"]
    assert listen.command("rtl_fm", want(162550000, listen.NFM, gain=297, ppm=-12)) == [
        "rtl_fm", "-d", "0", "-f", "162550000", "-M", "fm", "-s", "16000", "-g", "29.7", "-p", "-12", "-"]
    assert listen.command("rtl_fm", want(98100000, listen.WFM, gain=0)) == [
        "rtl_fm", "-d", "0", "-f", "98100000", "-M", "wbfm", "-g", "0.0", "-"]
    for mode in listen.MODES:
        argv = listen.command("rtl_fm", want(mode=mode))
        assert "-l" not in argv and "-T" not in argv and "-E" not in argv


def test_the_player_plays_as_music_through_pipewire_and_is_never_aplay():
    argv = listen.player("/usr/bin/pw-play", 16000, 4.63)
    assert argv == ["/usr/bin/pw-play", "--playback", "--raw", "--media-role=Music", "--rate=16000", "--channels=1",
                    "--format=s16", "--latency=100ms", "--volume=4.630", "-"]
    assert listen.PLAYER == "pw-play"


def test_the_presets_follow_the_country():
    def keys(country):
        return [item.key for item in listen.bands(country)]
    assert keys("US") == ["fm", "air", "guard", "wx", "marine", "frs", "ham2"]
    assert keys("DE") == ["fm", "air", "guard", "marine", "pmr", "ham2"]
    assert keys("") == ["fm", "air", "guard", "marine", "ham2"]
    assert (listen.band("fm", "US").step, listen.band("fm", "US").start) == (200000, 98100000)
    assert (listen.band("fm", "DE").step, listen.band("fm", "JP").low) == (100000, 76000000)
    assert listen.band("air", "GB").step == 8333 and listen.band("air", "US").step == 25000
    assert listen.band("ham2", "US").start == 146520000 and listen.band("ham2", "AU").start == 146500000
    assert listen.band("ham2", "FR").start == 145500000 and listen.band("ham2", "FR").high == 146000000
    assert listen.band("wx", "DE") is None and listen.band("pmr", "US") is None
    assert [listen.band("ham2", country).high for country in ("MX", "BR", "CN", "JP")] == [
        148000000, 148000000, 148000000, 146000000], "the 2 m band ends where the country ends it"
    assert listen.band("ham2", "MX").start == 146520000 and listen.band("ham2", "JP").start == 145000000
    assert band_names.label(146.52, "MX") == "2 m ham radio" and band_names.label(146.52, "JP") != "2 m ham radio"
    for country in ("US", "CA", "DE", "GB", "JP", "AU", "BR", "MX", "CN", ""):
        found = listen.bands(country)
        assert len({item.key for item in found}) == len(found), "one preset of each name"
        for item in found:
            assert item.low <= item.start <= item.high and item.mode in listen.MODES
            assert listen.LOW_HZ <= item.low <= item.high <= listen.HIGH_HZ
            assert all(item.low <= hz <= item.high for hz in item.channels)
            assert item.channels or item.step in listen.STEPS


def test_the_channels_are_the_ones_the_services_use():
    assert listen.WEATHER == (162400000, 162425000, 162450000, 162475000, 162500000, 162525000, 162550000)
    frs = listen.band("frs", "US")
    assert len(frs.channels) == 22
    assert (frs.channels[0], frs.channels[6]) == (462562500, 462712500)
    assert (frs.channels[7], frs.channels[13]) == (467562500, 467712500)
    assert (frs.channels[14], frs.channels[21]) == (462550000, 462725000)
    pmr = listen.band("pmr", "DE")
    assert (pmr.channels[0], pmr.channels[15], len(pmr.channels)) == (446006250, 446193750, 16)
    assert listen.channel(462562500, frs) == "Ch 1" and listen.channel(462550000, frs) == "Ch 15"
    assert listen.channel(446006250, pmr) == "Ch 1"
    marine = listen.band("marine", "US")
    assert listen.channel(156800000, marine) == "Ch 16" and listen.channel(156525000) == "Ch 70"
    assert listen.channel(157425000) == "Ch 88" and listen.channel(156050000) == "Ch 1"
    assert listen.channel(156025000) == "Ch 60" and listen.channel(156000000) == listen.channel(121500000) == ""


def test_a_step_goes_around_in_a_preset_and_stops_at_what_a_stick_can_tune():
    fm = listen.band("fm", "US")
    assert listen.step(98100000, 200000, 1, fm) == 98300000
    assert listen.step(107900000, 200000, 1, fm) == 87900000 and listen.step(87900000, 200000, -1, fm) == 107900000
    weather = listen.band("wx", "US")
    assert listen.step(162550000, 0, 1, weather) == 162400000 and listen.step(162400000, 0, -1, weather) == 162550000
    guard = listen.band("guard", "US")
    assert listen.step(121500000, 0, 1, guard) == 121500000
    frs = listen.band("frs", "US")
    assert listen.step(462562500, 0, 1, frs) == 462587500, "channel 1 to 2, as the walkie-talkie numbers them"
    assert listen.step(462562500, 0, -1, frs) == 462725000 and listen.step(462725000, 0, 1, frs) == 462562500
    assert [listen.channel(listen.step(hz, 0, 1, frs), frs) for hz in (frs.channels[6], frs.channels[13])] == [
        "Ch 8", "Ch 15"]
    assert listen.step(listen.HIGH_HZ, 1000000, 1) == listen.HIGH_HZ
    assert listen.step(listen.LOW_HZ, 1000000, -1) == listen.LOW_HZ
    assert listen.step(145500000, 12500, 1) == 145512500 and listen.step(145503000, 12500, 1) == 145512500


def test_the_european_airband_is_stepped_in_thirds_and_named_as_its_charts_name_it():
    air = listen.band("air", "DE")
    hz, seen = 118000000, []
    for _ in range(4):
        seen.append((hz, listen.channel(hz, air, 8333)))
        hz = listen.step(hz, 8333, 1, air)
    assert seen == [(118000000, "118.005"), (118008333, "118.010"), (118016667, "118.015"), (118025000, "118.030")]
    assert listen.step(118008333, 8333, -1, air) == 118000000
    assert listen.step(118000000, 8333, -1, air) == air.high
    assert listen.channel(118000000, listen.band("air", "US"), 25000) == ""
    assert listen.channel(118030000, air, 8333) == listen.channel(118005000, air, 8333) == "", \
        "between two channels it is given no name, least of all the name of another channel"
    assert listen.channel(118033333, air, 8333) == "118.035"


def test_a_frequency_is_shown_with_the_places_it_needs_and_typed_in_mhz():
    assert listen.mhz_text(121500000) == "121.500" and listen.mhz_text(446006250) == "446.00625"
    assert listen.mhz_text(462562500) == "462.5625" and listen.mhz_text(118008333) == "118.00833"
    assert listen.parse_mhz("121.5") == 121500000 and listen.parse_mhz(" 462,5625 ") == 462562500
    for bad in ("", "abc", "23.9", "1767", "nan", "inf", "-5", "1.2.3"):
        assert listen.parse_mhz(bad) is None, bad
    assert listen.parse_mhz("24") == listen.LOW_HZ and listen.parse_mhz("1766") == listen.HIGH_HZ


def test_the_way_a_frequency_is_sent_is_guessed_and_named():
    assert listen.guess(121500000) == listen.AM and listen.guess(243000000) == listen.AM
    assert listen.guess(98100000, "US") == listen.WFM and listen.guess(80000000, "JP") == listen.WFM
    assert listen.guess(80000000, "US") == listen.NFM and listen.guess(162550000) == listen.NFM
    assert listen.default_step(listen.WFM, "US") == 200000 and listen.default_step(listen.WFM, "DE") == 100000
    assert listen.title(121500000, "US") == band_names.label(121.5, "US") == "Air emergency channel"
    assert listen.title(156800000, "US", listen.band("marine", "US")) == "Marine VHF"
    assert listen.title(300000000, "BR") == ""
    assert listen.gain_words(-1) == "auto" and listen.gain_words(297) == "29.7 dB"


def test_the_settings_keep_only_what_listen_offers(tmp_path):
    assert config.LISTEN_HZ == (listen.LOW_HZ, listen.HIGH_HZ) and config.LISTEN_MODES == listen.MODES
    assert config.LISTEN_STEPS == (0,) + listen.STEPS and config.LISTEN_GAINS == listen.GAINS
    assert config.LISTEN_VOLUMES == tuple(listen.VOLUMES)
    path = tmp_path / "config.json"
    cfg = config.load(path)
    assert (cfg["listen_hz"], cfg["listen_mode"], cfg["listen_squelch"], cfg["listen_told"]) == (0, "wfm", 0, False)
    cfg.update(listen_hz=121500000, listen_mode="am", listen_band="guard", listen_step=25000, listen_squelch=4,
               listen_gain=297, listen_volume="high", listen_told=True)
    config.save(cfg, path)
    again = config.load(path)
    assert {key: again[key] for key in cfg if key.startswith("listen_")} == {
        key: cfg[key] for key in cfg if key.startswith("listen_")}
    import json
    for key, bad in (("listen_hz", 5), ("listen_hz", 121.5), ("listen_hz", True), ("listen_mode", "usb"),
                     ("listen_band", "../x"), ("listen_step", 7), ("listen_squelch", 10), ("listen_squelch", True),
                     ("listen_gain", 300), ("listen_volume", "max"), ("listen_told", 1)):
        data = json.loads(path.read_text())
        data[key] = bad
        other = tmp_path / "bad.json"
        other.write_text(json.dumps(data))
        assert config.load(other)[key] == config.DEFAULTS[key], (key, bad)


# What rtl_fm says
def test_what_rtl_fm_says_is_read_bit_by_bit_and_kept(tmp_path):
    said = tmp_path / "listen.err"
    said.write_text("Found 1 device(s):\n  0:  RTLSDRBlog, Blog V4, SN: 00000001\n\nUsing device 0: Generic\n"
                    "Found Rafael Micro R828D tuner\n")
    ear = listen.Ear(said)
    ear.read()
    assert not ear.opened, "naming the tuner is not yet the moment rtl_fm listens for a stop"
    assert ear.serial == "00000001"
    with open(said, "a") as more:
        more.write("Tuner gain set to 29.70 dB.\nTuned to 121756000 Hz.\n")
    ear.read()
    assert ear.opened and ear.gain == "29.70 dB" and not ear.gone and ear.notes == []
    with open(said, "a") as more:
        more.write("WARNING: Failed to set center freq.\n[R82XX] PLL not locked!\nWARNING: Failed to set ppm error.\n"
                   "cb transfer status: 1, canceling...\n")
    ear.read()
    assert ear.notes == [listen.NO_TUNE, listen.NO_PPM] and ear.gone
    auto = tmp_path / "auto.err"
    auto.write_text("Tuner gain set to automatic.\n")
    ear = listen.Ear(auto)
    ear.read()
    assert ear.opened and ear.gain == "auto"
    refused = tmp_path / "refused.err"
    refused.write_text("WARNING: Failed to set tuner gain.\n")
    ear = listen.Ear(refused)
    ear.read()
    assert ear.opened and ear.notes == [listen.NO_GAIN]
    listen.Ear(tmp_path / "missing").read()


def test_a_flood_of_errors_is_noticed_without_reading_it_all(tmp_path):
    said = tmp_path / "listen.err"
    said.write_bytes(b"x" * (listen.MAX_SAID + 10))
    ear = listen.Ear(said)
    ear.read()
    assert ear.flooded and len(ear.text) <= 16384


def test_why_rtl_fm_ended_is_said_in_plain_words():
    assert listen.ended_words("usb_claim_interface error -6", True, False) == adsb.WORDS[adsb.BUSY]
    assert listen.ended_words("Kernel driver is active, or device is claimed", True, False) == adsb.WORDS[adsb.DRIVER]
    assert listen.ended_words("Kernel driver is active", True, False, pi=True) == adsb.PI_WORDS[adsb.DRIVER]
    assert listen.ended_words("usb_open error -3", True, False, pi=True) == adsb.PI_WORDS[adsb.DENIED]
    assert listen.ended_words("No supported devices found.", True, False) == listen.UNPLUGGED
    assert listen.ended_words("anything", False, True) == listen.UNPLUGGED
    assert listen.ended_words("No supported tuner found", True, False) == "This stick's tuner is not supported"
    assert listen.ended_words("Failed to open rtlsdr device #0.", True, False) == \
        "The stick could not be opened. Check it in Stick"
    assert listen.ended_words("Signal caught, exiting!", True, True) == "The radio stopped by itself. Start it again"
    assert "Unplug it" in listen.ended_words("cb transfer status: 1, canceling", True, True)


# The sound
def pcm(values):
    return np.asarray(values, dtype="<i2").tobytes()


def samples(sound):
    return np.frombuffer(sound, dtype="<i2")


def test_am_shows_the_carrier_and_plays_only_what_changes():
    chain = listen.Chain(listen.AM, np)
    t = np.arange(1200) / 12000.0
    weak = chain.feed(pcm(100 + 30 * np.sin(2 * np.pi * 1000 * t)), 0, 0.2)
    chain.feed(pcm(8000 + 2400 * np.sin(2 * np.pi * 1000 * t)), 0, 0.2)
    strong = chain.feed(pcm(8000 + 2400 * np.sin(2 * np.pi * 1000 * t)), 0, 0.2)
    assert 0.0 < weak[0] < strong[0] <= 1.0
    played = samples(strong[2])
    assert abs(float(played.mean())) < 200, "the carrier itself is not sound"
    assert 0.2 * 0.3 * 32767 * 0.7 < int(np.abs(played).max()) <= 0.2 * 32767
    silent = listen.Chain(listen.AM, np).feed(pcm(np.zeros(1200)), 0, 0.2)
    assert silent[0] == 0.0 and len(silent[2]) == 2400


def test_an_am_signal_too_strong_for_rtl_fm_reads_as_strong_and_is_said_to_be():
    """rtl_fm's AM number comes around below zero when the signal is too strong for it. That must not read as a weak
    signal that closes the squelch."""
    t = np.arange(1200) / 12000.0
    around = np.asarray(30000 + 9000 * np.sin(2 * np.pi * 1000 * t)).astype(np.int64)
    around = np.where(around > 32767, around - 65536, around)
    assert around.min() < 0
    chain = listen.Chain(listen.AM, np)
    level, opened, played, kept = chain.feed(pcm(around), 9, 0.2)
    assert level == 1.0 and opened and chain.loud and len(played) == 2400
    assert int(np.abs(samples(played)).max()) <= int(0.2 * 32767) + 1
    fine = listen.Chain(listen.AM, np)
    fine.feed(pcm(8000 + 2400 * np.sin(2 * np.pi * 1000 * t)), 0, 0.2)
    assert not fine.loud and fine.level < 1.0
    near = listen.Chain(listen.AM, np)
    near.feed(pcm(17000 + 3000 * np.sin(2 * np.pi * 1000 * t)), 0, 0.2)
    assert near.loud and near.level < 1.0, "close to it: said before it is heard"


def test_narrow_fm_is_clear_when_the_hiss_is_gone():
    rng = np.random.default_rng(7)
    chain = listen.Chain(listen.NFM, np)
    hiss = chain.feed(pcm(rng.uniform(-16000, 16000, 2000)), 0, 0.2)
    t = np.arange(2000) / 16000.0
    voice = chain.feed(pcm(5000 * np.sin(2 * np.pi * 800 * t)), 0, 0.2)
    assert hiss[0] < 0.2 and voice[0] > 0.8
    assert hiss[1] and voice[1], "no squelch set: always open"


def test_the_squelch_opens_at_once_and_closes_after_a_moment():
    rng = np.random.default_rng(3)
    chain = listen.Chain(listen.NFM, np)
    t = np.arange(1600) / 16000.0
    voice = pcm(5000 * np.sin(2 * np.pi * 800 * t))
    hiss = lambda: pcm(rng.uniform(-16000, 16000, 1600))      # noqa: E731
    assert chain.feed(voice, 5, 0.2)[1]
    first = chain.feed(hiss(), 5, 0.2)
    assert first[1], "a tenth of a second of hiss does not close it"
    for _ in range(4):
        last = chain.feed(hiss(), 5, 0.2)
    assert not last[1] and last[2] == bytes(3200) and last[3] == b"", "closed: silence is played, nothing recorded"
    opened = chain.feed(voice, 5, 0.2)
    assert opened[1] and opened[3]
    radio = listen.Chain(listen.WFM, np)
    assert radio.feed(pcm(rng.uniform(-100, 100, 3200)), 9, 0.2)[1], "FM radio has no squelch"


def test_the_volume_caps_what_is_played_and_the_recording_is_taken_before_it():
    rng = np.random.default_rng(5)
    for mode in listen.MODES:
        for name, share in listen.VOLUMES.items():
            chain = listen.Chain(mode, np)
            level, opened, played, kept = chain.feed(pcm(rng.uniform(-32000, 32000, 2000)), 0, share)
            assert int(np.abs(samples(played)).max()) <= int(share * 32767) + 1, (mode, name)
            assert len(played) == len(kept) == 4000
    quiet = listen.Chain(listen.NFM, np).feed(pcm(rng.uniform(-3000, 3000, 2000)), 0, 0.1)
    loud = listen.Chain(listen.NFM, np).feed(pcm(rng.uniform(-3000, 3000, 2000)), 0, 0.35)
    assert max(listen.VOLUMES.values()) <= 0.35, "the loudest step peaks at a third of what the speaker can give"
    assert np.abs(samples(loud[2])).max() > np.abs(samples(quiet[2])).max()
    assert chain.feed(b"", 0, 0.2)[2:] == (b"", b"")


def test_sound_is_handed_over_at_the_pace_it_plays_and_silence_fills_the_gaps():
    pacer = listen.Pacer(12000)
    assert pacer.size == 480
    first = pacer.due(10.0)
    assert len(first) == 6 and all(piece == bytes(480) for piece in first), "nothing kept back yet: silence"
    assert pacer.due(10.0) == [], "never more than its lead ahead"
    pacer.add(b"\x01\x00" * 2400)
    assert not pacer.flowing, "a fifth of a second is not enough to start on"
    pacer.add(b"\x01\x00" * 2400)
    assert pacer.flowing
    pieces = pacer.due(10.1)
    assert len(pieces) == 5 and all(piece == b"\x01\x00" * 240 for piece in pieces)
    for step in range(2, 40):
        pieces = pacer.due(10.0 + step * 0.1)
    assert pieces and all(piece == bytes(480) for piece in pieces) and not pacer.flowing, "ran dry: silence again"
    pacer.add(b"\x02\x00" * 240)
    assert pacer.due(20.0)[0] == bytes(480), "after running dry it fills up again before it plays"
    pacer.add(b"\x03\x00" * 40000)
    assert len(pacer.kept) == pacer.start, "too much kept back: the oldest is dropped"
    pacer.clear()
    assert not pacer.flowing and not pacer.kept
    assert len(pacer.due(100.0)) <= 16


# Recording
def recorder(tmp_path, **more):
    options = dict(epoch=lambda: NOW, free=ROOMY)
    options.update(more)
    return listen.Recorder(tmp_path / "listen", 121500000, listen.AM, **options)


def test_a_recording_is_a_wav_file_named_after_what_was_heard(tmp_path):
    rec = recorder(tmp_path)
    rec.start()
    rec.put(b"\x10\x00" * 12000)
    rec.put(b"")
    rec.put(b"\x20\x00" * 6000)
    rec.finish()
    assert rec.done.wait(5) and rec.saved and rec.note == listen.SAVED
    assert rec.path.name == "quartermaster_20270115-080000_121.500MHz_AM.wav"
    assert oct(rec.path.stat().st_mode & 0o777) in ("0o600", "0o666")
    with wave.open(str(rec.path)) as sound:
        assert (sound.getnchannels(), sound.getsampwidth(), sound.getframerate()) == (1, 2, 12000)
        assert sound.getnframes() == 12000 + 3000 + 6000, "a short silence marks where the squelch was closed"
    found = listen.recordings(tmp_path / "listen")
    assert len(found) == 1 and found[0]["mhz"] == "121.500" and found[0]["mode"] == "AM"
    assert found[0]["epoch"] == NOW and round(found[0]["seconds"], 2) == 1.75
    again = recorder(tmp_path)
    again.start()
    again.put(b"\x10\x00" * 100)
    again.finish()
    assert again.done.wait(5) and again.path.name == "quartermaster_20270115-080000-1_121.500MHz_AM.wav"
    (tmp_path / "listen" / "notes.txt").write_text("not a recording")
    (tmp_path / "listen" / "quartermaster_20270115-090000_121.500MHz_AM.wav").write_bytes(listen.header(12000, 0))
    assert len(listen.recordings(tmp_path / "listen")) == 2
    assert listen.delete(found[0]) and len(listen.recordings(tmp_path / "listen")) == 1
    assert listen.recordings(tmp_path / "nowhere") == []


def test_nothing_is_recorded_on_a_full_card_or_with_an_unset_clock_and_an_empty_file_is_removed(tmp_path):
    full = recorder(tmp_path, free=lambda path: SimpleNamespace(free=listen.MIN_FREE - 1))
    full.start()
    assert full.done.wait(5) and full.note == listen.FULL and not full.saved
    unset = recorder(tmp_path, epoch=lambda: 1000)
    unset.start()
    assert unset.done.wait(5) and unset.note == "The clock is not set yet, so nothing is recorded"
    empty = recorder(tmp_path)
    empty.start()
    empty.finish()
    assert empty.done.wait(5) and empty.note == "Nothing was heard, nothing saved" and not empty.saved
    assert listen.recordings(tmp_path / "listen") == []

    def refuse(path):
        raise OSError(5, "Input/output error")
    broken = recorder(tmp_path, free=refuse)
    broken.start()
    assert broken.done.wait(5) and broken.note == "The recording could not be saved: Input/output error"


def test_a_recording_that_fails_half_way_keeps_what_plays_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(listen, "HEADER_SECONDS", 0.0)
    asked = []

    def fails_later(path):
        asked.append(path)
        if len(asked) > 1:
            raise OSError(5, "Input/output error")
        return SimpleNamespace(free=10 ** 9)
    cut = recorder(tmp_path, free=fails_later)
    cut.start()
    cut.put(b"\x10\x00" * 500)
    assert cut.done.wait(5) and not cut.saved
    assert cut.note == "The recording was cut short: Input/output error"
    found = listen.recordings(tmp_path / "listen")
    assert len(found) == 1 and found[0]["size"] == 1044
    with wave.open(str(found[0]["path"])) as kept:
        assert kept.getnframes() == 500, "what was written plays"

    def fails_at_once(path):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(listen.Recorder, "_name", lambda self: fails_at_once(None))
    nothing = recorder(tmp_path)
    nothing.start()
    assert nothing.done.wait(5) and nothing.note == "The recording could not be saved: No space left on device"
    assert len(listen.recordings(tmp_path / "listen")) == 1


@posix
def test_a_recording_deleted_while_it_runs_is_not_said_to_be_saved(tmp_path):
    rec = recorder(tmp_path)
    rec.start()
    rec.put(b"\x10\x00" * 500)
    wait_for(lambda: rec.seconds > 0)
    rec.path.unlink()
    rec.finish()
    assert rec.done.wait(5) and not rec.saved and rec.note == "The recording was deleted, nothing saved"


def test_a_stop_that_met_a_full_queue_still_ends_the_recording(tmp_path):
    rec = recorder(tmp_path)
    for _ in range(listen.QUEUE + 5):
        rec.put(b"\x10\x00" * 10)
    rec.finish()                    # the queue is full: the mark that ends it finds no room
    assert rec.queue.full() and rec.lost
    for _ in range(50):
        rec.put(b"\x10\x00" * 10)   # sound that comes after the stop is not taken
    rec.start()
    assert rec.done.wait(3), "it ends without the mark, once what was queued is written"
    assert rec.saved and rec.note == "Recording saved, but some sound was lost"
    assert listen.recordings(tmp_path / "listen")[0]["size"] == 44 + listen.QUEUE * 20


def test_everything_listen_says_in_a_toast_fits_in_it():
    from quartermaster.ui.gfx import W, font
    said = [listen.SAVED, listen.FULL, listen.STUCK, "Recording saved. Tuning ends a recording",
            "Recording saved at the longest length allowed", "Recording saved. Storage is almost full",
            "Recording saved, but some sound was lost", "Nothing was heard, nothing saved",
            "The recording was deleted, nothing saved", "The clock is not set yet, so nothing is recorded",
            "The recording is still being saved", "The recording was cut short: No space left on device",
            "The recording could not be saved: No space left on device"]
    for words in said:
        assert font("bold", 10).getlength(words) <= W - 32, words


def test_a_recording_ends_by_itself_when_it_is_long_enough_or_the_card_fills(tmp_path, monkeypatch):
    monkeypatch.setattr(listen, "MAX_BYTES", 4000)
    long = recorder(tmp_path)
    long.start()
    for _ in range(5):
        long.put(b"\x10\x00" * 500)
    assert long.done.wait(5) and long.saved
    assert long.note == "Recording saved at the longest length allowed"
    monkeypatch.setattr(listen, "MAX_BYTES", 10 ** 9)
    monkeypatch.setattr(listen, "HEADER_SECONDS", 0.0)
    room = [10 ** 9]
    filling = recorder(tmp_path, epoch=lambda: NOW + 60, free=lambda path: SimpleNamespace(free=room[0]))
    filling.start()
    filling.put(b"\x10\x00" * 500)
    def size_written():
        try:
            with open(filling.path, "rb") as partly:
                start = partly.read(44)
        except (OSError, TypeError):
            return None
        return struct.unpack("<I", start[40:44])[0] if len(start) == 44 else None
    wait_for(lambda: size_written() == 1000)
    assert size_written() == 1000, "a file cut short now would still play"
    room[0] = listen.LOW_FREE - 1
    filling.put(b"\x10\x00" * 500)
    assert filling.done.wait(5) and filling.note == "Recording saved. Storage is almost full"


def test_a_slow_card_loses_sound_from_the_file_and_never_holds_up_the_radio(tmp_path):
    slow = threading.Event()

    def stalled(path):
        slow.wait(5)
        return SimpleNamespace(free=10 ** 9)
    rec = recorder(tmp_path, free=stalled)
    rec.start()
    started = time.monotonic()
    for _ in range(listen.QUEUE + 20):
        rec.put(b"\x10\x00" * 10)
    rec.finish("Recording saved. Tuning ends a recording")
    assert time.monotonic() - started < 1.0 and rec.lost and not rec.done.is_set()
    slow.set()
    assert rec.done.wait(5) and rec.saved
    assert rec.note == "Recording saved, but some sound was lost"


# One time of listening, with stand-ins for rtl_fm and the player
class Radio:
    """A stand-in for rtl_fm: it writes what it says, gives sound until it is asked to stop, and remembers how it
    was asked."""

    def __init__(self, tool, pid, said):
        self.tool, self.pid, self.returncode = tool, pid, None
        read, self.write = os.pipe()
        self.stdout = os.fdopen(read, "rb", buffering=0)
        self.signals, self.deaf = [], tool.deaf
        said.write(tool.said.encode())
        said.flush()
        self.feeder = threading.Thread(target=self.feed, daemon=True)
        self.feeder.start()

    def feed(self):
        while self.returncode is None and self.tool.sound:
            sound = self.tool.sound
            for piece in sound if isinstance(sound, tuple) else (sound,):
                try:
                    os.write(self.write, piece)
                except OSError:
                    return
                time.sleep(0.01)

    def end(self, code=0):
        if self.returncode is None:
            self.returncode = code
            try:
                os.close(self.write)
            except OSError:
                pass

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("rtl_fm", timeout)
        return self.returncode


class Sink:
    """A stand-in for the player: what it is handed can be read back."""

    def __init__(self, pid, room=None):
        self.pid, self.returncode = pid, None
        self.read, write = os.pipe()
        if room:
            import fcntl
            fcntl.fcntl(write, fcntl.F_SETPIPE_SZ, room)       # a player that takes little before it is full
        os.set_blocking(self.read, False)
        self.stdin = os.fdopen(write, "wb", buffering=0)
        self.shut = False

    def __del__(self):
        self.close()

    def close(self):
        if not self.shut:
            self.shut = True
            try:
                os.close(self.read)
            except OSError:
                pass

    def heard(self):
        got = b""
        while True:
            try:
                piece = os.read(self.read, 65536)
            except (BlockingIOError, OSError):
                return got
            if not piece:
                return got
            got += piece

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("pw-play", timeout)
        return self.returncode


class Tools:
    """What starts the stand-ins, and what signals them."""

    TONE = (4000 * np.sin(2 * np.pi * 800 * np.arange(320) / 16000.0)).astype("<i2").tobytes()

    def __init__(self, said=OPENED, sound=None, deaf=0, stubborn=False, fails=None, immortal=False, room=None):
        self.said, self.sound, self.deaf, self.stubborn, self.fails = said, self.TONE if sound is None else sound, \
            deaf, stubborn, fails
        # immortal: it is not gone even after it was killed. room: how much the player takes before it is full.
        # dying: every player made from now on has died already. who(): asked at each start and each signal.
        self.immortal, self.room, self.dying, self.who = immortal, room, False, None
        self.radios, self.sinks, self.started, self.events, self.seen = [], [], [], [], []

    def close(self):
        """End every stand-in and give back what it held open."""
        for radio in self.radios:
            radio.end()
        for sink in self.sinks:
            sink.close()

    def __call__(self, argv, stdin=None, stdout=None, stderr=None, cwd=None, close_fds=None, start_new_session=None):
        assert start_new_session is True and close_fds is True
        if self.who:
            self.seen.append(self.who())
        self.started.append(list(argv))
        pid = 5000 + len(self.started)
        if any(part.endswith("rtl_fm") for part in argv):
            if self.fails:
                raise self.fails
            assert stdin == subprocess.DEVNULL and stdout == subprocess.PIPE
            radio = Radio(self, pid, stderr)
            self.radios.append(radio)
            return radio
        assert stdin == subprocess.PIPE
        sink = Sink(pid, self.room)
        if self.dying:
            sink.returncode = 1
        self.sinks.append(sink)
        return sink

    def kill(self, pid, sig):
        if self.who:
            self.seen.append(self.who())
        for radio in self.radios:
            if radio.pid == pid:
                self.events.append(("closed" if radio.stdout.closed else "open", sig))
                radio.signals.append(sig)
                if sig == signal.SIGKILL:
                    if not self.immortal:
                        radio.end(-signal.SIGKILL)
                elif not self.stubborn:
                    if radio.deaf:
                        radio.deaf -= 1
                    else:
                        radio.end(0)
        for sink in self.sinks:
            if sink.pid == pid:
                sink.returncode = 0


def broker(tmp_path, tools, **more):
    known = ("rtl_fm", "pw-play", "nice", "setpriv", "stdbuf", "ionice")
    tmp_path.mkdir(parents=True, exist_ok=True)
    options = dict(launcher=tools, which=lambda name: "/usr/bin/" + name if name in known else None,
                   folder=tmp_path / "run", rest=0.0, tick=0.005, kill=tools.kill, wait=0.3)
    options.update(more)
    return runner.Broker(**options)


def session(tmp_path, wanted=None, **more):
    options = dict(folder=tmp_path / "listen", gain=lambda: ("/usr/bin/pw-play", 2.0), epoch=lambda: NOW, free=ROOMY)
    options.update(more)
    made = listen.Session(wanted or want(162550000, listen.NFM), **options)
    made.settle, made.open_wait, made.start_wait, made.silent = 0.05, 0.3, 0.6, 0.4
    made.rec_wait = 3.0         # a board that is slow for a moment is not what these look at
    return made


def start(tmp_path, tools, made=None, **more):
    stick = broker(tmp_path, tools, **more)
    made = made or session(tmp_path)
    job = runner.Stream(listen.NAME, made.body)
    assert stick.start(job) == ""
    return stick, made, job


@posix
def test_listening_plays_what_the_radio_gives_and_lets_go_the_polite_way(tmp_path):
    tools = Tools()
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
    assert stick.holder == listen.NAME
    radio_argv, player_argv = tools.started[0], tools.started[1]
    assert radio_argv == ["/usr/bin/setpriv", "--pdeathsig", "TERM", "/usr/bin/nice", "-n", "15", "/usr/bin/rtl_fm",
                          "-d", "0", "-f", "162550000", "-M", "fm", "-s", "16000", "-"], "sound is not line-buffered"
    assert player_argv[:3] == ["/usr/bin/setpriv", "--pdeathsig", "TERM"] and "/usr/bin/nice" not in player_argv
    assert player_argv[3:] == listen.player("/usr/bin/pw-play", 16000, 2.0), "louder by what the slider takes"
    heard = b""
    deadline = time.monotonic() + 5
    while not np.frombuffer(heard[:len(heard) // 2 * 2], dtype="<i2").any() and time.monotonic() < deadline:
        heard += tools.sinks[0].heard()
        time.sleep(0.02)
    played = np.frombuffer(heard[:len(heard) // 2 * 2], dtype="<i2")
    assert played.any() and int(np.abs(played).max()) <= int(0.2 * 32767) + 1
    assert made.view.level > 0.5 and made.view.open and made.view.gain == "auto" and made.view.hz == 162550000
    done = threading.Event()
    assert stick.stop(done.set) is True
    assert done.wait(5) and job.state == runner.STOPPED and job.error == ""
    assert tools.events == [("closed", signal.SIGTERM)], "its sound is no longer read, then it is asked once"
    assert tools.sinks[0].stdin.closed and stick.holder == ""
    stick.close()


@posix
def test_many_arrow_presses_move_the_stick_once_and_the_stick_is_never_free_between(tmp_path):
    tools = Tools()
    made = session(tmp_path)
    made.settle = 0.5
    stick, made, job = start(tmp_path, tools, made)
    wait_for(lambda: made.view.state == listen.PLAYING)
    tools.who = lambda: stick.holder
    held = []
    for hz in (162525000, 162500000, 162475000):
        made.tune(want(hz, listen.NFM))
        held.append(stick.holder)
        time.sleep(0.005)
    wait_for(lambda: made.view.state == listen.PLAYING and made.view.hz == 162475000)
    assert held == [listen.NAME] * 3 and stick.holder == listen.NAME
    assert len(tools.seen) >= 2 and set(tools.seen) == {listen.NAME}, \
        "held while the old radio was let go and while the new one was started"
    assert not job.over and job.state == runner.RUNNING, "one tool all along, not a new one for each frequency"
    tools.who = None
    made.settle = 0.05
    radios = [argv for argv in tools.started if "/usr/bin/rtl_fm" in argv]
    assert [argv[argv.index("-f") + 1] for argv in radios] == ["162550000", "162475000"]
    assert len(tools.sinks) == 1, "the same sort of sound: the player stays"
    made.tune(want(98100000, listen.WFM))
    wait_for(lambda: made.view.state == listen.PLAYING and made.view.mode == listen.WFM and len(tools.sinks) == 2)
    assert tools.sinks[0].stdin.closed, "another sort of sound: a player for it"
    assert all(event == ("closed", signal.SIGTERM) for event in tools.events)
    stick.stop()
    wait_for(lambda: job.over)
    assert len(tools.radios) == 3 and all(radio.returncode == 0 for radio in tools.radios)
    stick.close()


@posix
def test_rtl_fm_is_not_asked_to_stop_before_it_can_hear_it(tmp_path):
    tools = Tools(said="Found 1 device(s):\nUsing device 0: Generic\nFound Rafael Micro R828D tuner\n", sound=b"")
    made = session(tmp_path)
    made.open_wait, made.start_wait = 1.5, 5.0
    stick, made, job = start(tmp_path, tools, made)
    wait_for(lambda: tools.radios)
    stick.stop()
    time.sleep(0.3)
    assert tools.events == [] and not job.over, "it had not opened the stick yet: it is given the time to"
    wait_for(lambda: job.over)
    assert tools.events == [("closed", signal.SIGTERM)]
    stick.close()


@posix
def test_a_radio_that_missed_the_stop_is_asked_again_and_one_that_never_listens_is_said_to_be_stuck(tmp_path):
    deaf = Tools(deaf=2)
    stick, made, job = start(tmp_path, deaf)
    wait_for(lambda: made.view.state == listen.PLAYING)
    stick.stop()
    wait_for(lambda: job.over)
    assert deaf.radios[0].signals == [signal.SIGTERM] * 3 and job.error == "" and made.told[1] == ""
    stick.close()
    stubborn = Tools(stubborn=True)
    stick, made, job = start(tmp_path / "second", stubborn, wait=0.05)
    wait_for(lambda: made.view.state == listen.PLAYING)
    stick.stop()
    wait_for(lambda: job.over)
    assert stubborn.radios[0].signals[-1] == signal.SIGKILL and made.told[1:] == (listen.STUCK, "bad")
    stick.close()
    stuck = Tools(stubborn=True)
    stick, made, job = start(tmp_path / "third", stuck, wait=0.05)
    wait_for(lambda: made.view.state == listen.PLAYING)
    made.tune(want(162400000, listen.NFM))
    wait_for(lambda: job.over)
    assert job.state == runner.FAILED and job.error == listen.STUCK, "no second radio after one that had to be killed"
    assert len(stuck.radios) == 1
    stick.close()


@posix
def test_a_radio_that_is_not_gone_even_after_it_was_killed_is_said_to_be_stuck(tmp_path):
    for part, retune in (("stop", False), ("tune", True)):
        tools = Tools(stubborn=True, immortal=True)
        stick, made, job = start(tmp_path / part, tools, wait=0.05)
        wait_for(lambda: made.view.state == listen.PLAYING)
        made.tune(want(162400000, listen.NFM)) if retune else stick.stop()
        wait_for(lambda: job.over)
        radio = tools.radios[0]
        assert radio.signals[-1] == signal.SIGKILL and radio.returncode is None
        assert len(tools.radios) == 1, "no second radio beside one that still has the stick"
        assert (job.error == listen.STUCK) if retune else (made.told[1:] == (listen.STUCK, "bad"))
        with adsb._children_lock:
            assert radio in adsb._children, "it stays known, so that closing the app ends it all the same"
        tools.close()               # it is gone at last, as when the stick is pulled
        after = runner.Stream("after", lambda hold: "")
        assert stick.start(after) == ""
        wait_for(lambda: after.over)
        with adsb._children_lock:
            assert radio not in adsb._children and stick._stuck == [], "and then it is not kept for ever"
        stick.close()


@posix
def test_a_stuck_stick_is_the_last_thing_said_when_a_recording_ends_with_it(tmp_path):
    tools = Tools(stubborn=True)
    stick, made, job = start(tmp_path, tools, wait=0.05)
    wait_for(lambda: made.view.state == listen.PLAYING)
    made.record(True)
    wait_for(lambda: getattr(made._recorder, "seconds", 0) > 0)
    stick.stop()
    wait_for(lambda: job.over)
    assert made.told == (2, listen.STUCK, "bad") and len(listen.recordings(tmp_path / "listen")) == 1
    stick.close()


@posix
def test_a_radio_ended_before_it_could_listen_is_gone_and_the_stick_with_it(tmp_path):
    """rtl_fm only hears a request to stop once it opened the stick. Asked before that, it simply ends: that is no
    stuck stick."""
    class Opening:
        pid, returncode, stdout = 7, None, None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode
    proc = Opening()
    proc.signals = []

    def kill(pid, sig):
        proc.signals.append(sig)
        proc.returncode = -sig
    stick = runner.Broker(kill=kill, wait=0.05, tick=0.005, folder=tmp_path)
    hold = runner.Hold(stick, runner.Stream("x", lambda hold: ""), tmp_path)
    assert hold.let_go(proc) is True and not hold.killed and proc.signals == [signal.SIGTERM]


@posix
def test_a_stick_that_goes_quiet_or_is_pulled_ends_listening_in_words(tmp_path):
    silent = Tools(sound=b"")
    stick, made, job = start(tmp_path, silent)
    wait_for(lambda: job.over)
    assert job.state == runner.FAILED and job.error == "The stick opened but sent nothing. Check it in Stick"
    assert silent.radios[0].signals == [signal.SIGTERM], "let go the polite way all the same"
    stick.close()
    pulled = Tools()
    plugged = [True]
    stick, made, job = start(tmp_path / "pulled", pulled, session(tmp_path, plugged=lambda: plugged[0]))
    wait_for(lambda: made.view.state == listen.PLAYING)
    plugged[0] = False
    pulled.sound = b""
    wait_for(lambda: job.over)
    assert job.error == listen.UNPLUGGED
    stick.close()
    busy = Tools(said="usb_claim_interface error -6\nFailed to open rtlsdr device #0.\n", sound=b"")
    stick, made, job = start(tmp_path / "busy", busy)
    wait_for(lambda: busy.radios)
    busy.radios[0].end(1)
    wait_for(lambda: job.over)
    assert job.error == adsb.WORDS[adsb.BUSY]
    stick.close()
    ended = Tools()
    stick, made, job = start(tmp_path / "ended", ended)
    wait_for(lambda: made.view.state == listen.PLAYING)
    ended.radios[0].end(0)
    wait_for(lambda: job.over)
    assert job.error == "The radio stopped by itself. Start it again"
    stick.close()


@posix
def test_what_cannot_start_says_so(tmp_path):
    fails = Tools(fails=OSError(8, "Exec format error"))
    stick, made, job = start(tmp_path, fails)
    wait_for(lambda: job.over)
    assert job.state == runner.FAILED and job.error == "Listen could not start: Exec format error"
    stick.close()
    tools = Tools()
    for missing, words in (("rtl_fm", adsb.WORDS[adsb.NO_TOOLS]), ("pw-play", listen.NO_SPEAKER)):
        which = lambda name, missing=missing: None if name == missing else "/usr/bin/" + name    # noqa: E731
        stick, made, job = start(tmp_path / missing, tools, which=which)
        wait_for(lambda: job.over)
        assert job.error == words and tools.started == []
        stick.close()


@posix
def test_a_player_that_dies_is_started_again_and_then_given_up_in_words(tmp_path, monkeypatch):
    monkeypatch.setattr(listen, "SPEAKER_RETRY", 0.05)
    tools = Tools()
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: tools.sinks and made.view.state == listen.PLAYING)
    tools.dying = True              # every player after the first has died before it took anything
    tools.sinks[0].returncode = 1
    wait_for(lambda: job.over)
    assert job.error == listen.NO_SPEAKER and tools.radios[0].signals == [signal.SIGTERM]
    assert len(tools.sinks) == listen.SPEAKER_TRIES, "one player that died is no reason to stop: it is tried again"
    stick.close()
    again = Tools()
    stick, made, job = start(tmp_path / "again", again)
    wait_for(lambda: again.sinks and made.view.state == listen.PLAYING)
    again.sinks[0].returncode = 1
    wait_for(lambda: len(again.sinks) == 2)
    time.sleep(0.3)
    assert not job.over and made.view.state == listen.PLAYING, "the second player plays on"
    stick.close()


@posix
def test_a_pause_in_the_sound_as_when_tuning_is_not_held_against_the_player(tmp_path):
    made = []

    class Held:
        find = staticmethod(lambda name: None)

        def spawn(self, argv, **pipes):
            made.append(Sink(6000 + len(made), room=4096))
            return made[-1]

        def drop(self, proc, wait=0.3):
            proc.stdin.close()
    speaker = listen.Speaker(Held(), "/usr/bin/pw-play")
    piece, now = bytes(640), 100.0
    assert speaker.play(piece, 16000, 1.0, now)
    for _ in range(3):
        now += 2.5                  # nothing was handed over for longer than a stalled player is given
        assert speaker.play(piece, 16000, 1.0, now)
        now += 0.02
        assert speaker.play(piece, 16000, 1.0, now)
    assert len(made) == 1 and speaker.fails == 0, "the player that worked is kept"
    made[0].heard()
    while now < 110.0:              # handed sound all the time and taking none of it: that one did stop
        now += 0.02
        assert speaker.play(piece, 16000, 1.0, now)
        if len(made) == 2:
            break
    assert len(made) == 2 and speaker.fails == 1 and made[0].stdin.closed
    for sink in made:
        sink.close()


@posix
def test_a_player_that_stopped_taking_sound_is_started_again_and_then_given_up(tmp_path, monkeypatch):
    monkeypatch.setattr(listen, "SPEAKER_RETRY", 0.2)
    tools = Tools(room=4096)
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: len(tools.sinks) >= 2)
    assert tools.sinks[0].stdin.closed and not job.over
    wait_for(lambda: job.over)
    assert job.error == listen.NO_SPEAKER and len(tools.sinks) == listen.SPEAKER_TRIES
    assert tools.radios[0].signals == [signal.SIGTERM], "the radio is let go the polite way all the same"
    stick.close()


@posix
def test_a_player_that_takes_nothing_never_holds_up_the_radio_or_the_stop(tmp_path):
    tools = Tools(room=4096)
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: tools.sinks and made.view.state == listen.PLAYING)
    assert not os.get_blocking(tools.sinks[0].stdin.fileno()), "a write to the player can never wait"
    time.sleep(0.5)             # nobody reads what the player is handed: its small pipe is full by now
    with pytest.raises(BlockingIOError):
        os.write(tools.sinks[0].stdin.fileno(), bytes(4096))
    assert made.view.state == listen.PLAYING and not job.over
    done = threading.Event()
    asked = time.monotonic()
    stick.stop(done.set)
    assert done.wait(5) and time.monotonic() - asked < 2.0
    stick.close()


@posix
def test_a_recording_is_saved_and_tuning_ends_it(tmp_path):
    tools = Tools()
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: made.view.state == listen.PLAYING)
    made.record(True)
    wait_for(lambda: made.view.rec is not None)
    time.sleep(0.2)
    made.record(False)
    wait_for(lambda: made.told[0] == 1)
    assert made.told[1:] == (listen.SAVED, "good") and made.view.rec is None and not made.recording
    saved = listen.recordings(tmp_path / "listen")
    assert len(saved) == 1 and saved[0]["mhz"] == "162.550" and saved[0]["mode"] == "NFM" and saved[0]["seconds"] > 0
    made.record(True)
    wait_for(lambda: getattr(made._recorder, "seconds", 0) > 0)
    made.tune(want(162400000, listen.NFM))
    wait_for(lambda: made.told[0] == 2)
    assert made.told[1] == "Recording saved. Tuning ends a recording" and not made.recording
    wait_for(lambda: made.view.state == listen.PLAYING and made.view.hz == 162400000)
    made.record(True)
    wait_for(lambda: getattr(made._recorder, "seconds", 0) > 0)
    stick.stop()
    wait_for(lambda: job.over)
    wait_for(lambda: len(listen.recordings(tmp_path / "listen")) == 3)
    assert made.told[0] == 3 and made.told[2] == "good"
    stick.close()


@posix
def test_a_scan_that_starts_and_the_app_closing_both_end_listening(tmp_path):
    tools = Tools()
    stick = broker(tmp_path, tools)
    made = session(tmp_path)
    scanning = [False]
    job = runner.Stream(listen.NAME, made.body, cancel=lambda: scanning[0])
    stick.start(job)
    wait_for(lambda: made.view.state == listen.PLAYING)
    scanning[0] = True
    wait_for(lambda: job.over)
    assert job.state == runner.STOPPED and tools.radios[0].signals == [signal.SIGTERM]
    again = runner.Stream(listen.NAME, session(tmp_path).body)
    stick.start(again)
    wait_for(lambda: len(tools.radios) == 2)
    stick.close()
    assert again.over and tools.radios[1].returncode == 0, "closing the app waits for the radio to let go"


@posix
def test_tuning_away_and_back_before_the_stick_moved_leaves_nothing_behind(tmp_path):
    """Away and back inside the moment a new frequency must stand: the stick never moved. The next step away is then
    a new one: it ends the recording and waits its own moment, though it is the frequency that was wanted before."""
    tools = Tools()
    made = session(tmp_path)
    made.settle = 0.5
    stick, made, job = start(tmp_path, tools, made)
    wait_for(lambda: made.view.state == listen.PLAYING)
    here, there = made.want, want(162400000, listen.NFM)
    made.tune(there)
    time.sleep(0.1)
    made.tune(here)
    wait_for(lambda: made.view.state == listen.PLAYING and made.view.hz == here.hz)
    time.sleep(0.6)
    assert len(tools.radios) == 1, "the stick stayed where it was"
    made.record(True)
    wait_for(lambda: getattr(made._recorder, "seconds", 0) > 0)
    asked = time.monotonic()
    made.tune(there)
    wait_for(lambda: made.told[0] == 1)
    assert made.told[1] == "Recording saved. Tuning ends a recording" and not made.recording
    wait_for(lambda: len(tools.radios) == 2)
    assert time.monotonic() - asked >= 0.4, "the new frequency stood for its moment before the stick was moved"
    saved = listen.recordings(tmp_path / "listen")
    assert len(saved) == 1 and saved[0]["mhz"] == "162.550", "what was recorded is named after what was heard"
    stick.close()


@posix
def test_a_stalled_card_or_a_slider_that_does_not_answer_never_holds_up_the_stop(tmp_path):
    slow = threading.Event()

    def stalled(path):
        slow.wait(10)
        return SimpleNamespace(free=10 ** 9)
    tools = Tools()
    slowed = session(tmp_path, free=stalled)
    slowed.rec_wait = 0.3
    stick, made, job = start(tmp_path, tools, slowed)
    wait_for(lambda: made.view.state == listen.PLAYING)
    made.record(True)
    wait_for(lambda: made._recorder is not None)
    rec = made._recorder
    wait_for(lambda: rec.queue.qsize() > 0)
    made.tune(want(162400000, listen.NFM))
    wait_for(lambda: made.told[0] == 1)
    assert made.told[1:] == ("The recording is still being saved", "warn"), "nothing is said to be saved before it is"
    wait_for(lambda: made.view.state == listen.PLAYING and made.view.hz == 162400000)
    assert made.recording_path is rec.path, "it is still the one being written"
    slow.set()
    wait_for(lambda: made.told[0] == 2)
    assert made.told[1:] == ("Recording saved. Tuning ends a recording", "good"), "how it went is said once it is known"
    slow.clear()
    made.record(True)
    wait_for(lambda: made._recorder is not None)
    rec = made._recorder
    done = threading.Event()
    asked = time.monotonic()
    stick.stop(done.set)
    assert done.wait(5) and time.monotonic() - asked < 1.5, "the card is not waited for"
    assert made.told[1:] == ("The recording is still being saved", "warn")
    slow.set()
    assert rec.done.wait(5)
    stick.close()
    hung = threading.Event()
    tools = Tools()
    stick, made, job = start(tmp_path / "slider", tools, session(tmp_path, gain=lambda: hung.wait(10)))
    wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
    assert len([thread for thread in threading.enumerate() if thread.name == "listen-gain"]) == 1
    assert tools.started[1][-2] == "--volume=1.000", "no answer in time: it plays as loud as it is"
    done = threading.Event()
    asked = time.monotonic()
    stick.stop(done.set)
    assert done.wait(5) and time.monotonic() - asked < 1.5, "the slider is not waited for"
    hung.set()
    stick.close()


@posix
def test_sound_that_arrives_cut_in_the_middle_of_a_sample_is_put_together_again(tmp_path):
    tone = Tools.TONE
    tools = Tools(sound=(tone[:321], tone[321:]))
    stick, made, job = start(tmp_path, tools)
    wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
    heard = b""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        heard += tools.sinks[0].heard()
        if len(heard) >= 16000 and np.frombuffer(heard[-8000:], dtype="<i2").any():
            break
        time.sleep(0.02)
    assert not job.over and made.view.state == listen.PLAYING and made.view.level > 0.5
    played = np.frombuffer(heard[:len(heard) // 2 * 2], dtype="<i2")
    assert played.any() and int(np.abs(played).max()) <= int(0.2 * 32767 * 4000 / 10240.0) + 200, \
        "the tone, not the noise that halves of two samples make"
    stick.close()


@posix
def test_tuning_and_a_new_player_leave_no_file_and_no_thread_open(tmp_path, monkeypatch):
    monkeypatch.setattr(listen, "SPEAKER_RETRY", 0.05)

    def once(part):
        tools = Tools()
        stick, made, job = start(tmp_path / part, tools)
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        made.tune(want(162400000, listen.NFM))
        wait_for(lambda: made.view.state == listen.PLAYING and made.view.hz == 162400000)
        made.tune(want(98100000, listen.WFM))
        wait_for(lambda: made.view.state == listen.PLAYING and made.view.mode == listen.WFM and len(tools.sinks) == 2)
        tools.sinks[-1].returncode = 1
        wait_for(lambda: len(tools.sinks) == 3)
        stick.stop()
        wait_for(lambda: job.over)
        stick.close()
        assert all(radio.stdout.closed for radio in tools.radios) and len(tools.radios) == 3
        assert all(sink.stdin.closed for sink in tools.sinks)
        tools.close()
        wait_for(lambda: not [thread for thread in threading.enumerate()
                              if thread.name == "stick" or thread.name.startswith("listen-")])
    once("warm")
    before = len(os.listdir("/proc/self/fd"))
    once("counted")
    wait_for(lambda: len(os.listdir("/proc/self/fd")) <= before)
    assert len(os.listdir("/proc/self/fd")) <= before
