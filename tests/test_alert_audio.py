import wave

import numpy as np
import pytest

from quartermaster.alerts import tones


@pytest.mark.parametrize("tone", [tone for tone in tones.TONES if tone != "silent"])
def test_each_tone_volume_sounds_its_share_of_loud_and_never_clips(tone):
    loud = tones.render(tone, "high").astype(float)
    assert np.abs(loud).max() <= tones.PEAK * 32767
    assert tones.VOLUMES["high"] == tones.PEAK == max(tones.VOLUMES.values()), "Loud is the most the speaker gives"
    for volume, share in (("kinda", 0.70), ("medium", 0.45), ("low", 0.20)):
        # Heard loudness goes with the 0.6th power of amplitude: the step's amplitude, to that power, is its share.
        assert (tones.VOLUMES[volume] / tones.VOLUMES["high"]) ** 0.6 == pytest.approx(share, abs=1e-3)
        np.testing.assert_allclose(tones.render(tone, volume).astype(float),
                                   loud * tones.VOLUMES[volume] / tones.VOLUMES["high"], rtol=0, atol=3)
    np.testing.assert_array_equal(tones.render(tone, "high", cardputer=True), tones.render(tone, "high"))


def test_silent_plays_nothing_and_says_so_in_settings(tmp_path, monkeypatch):
    from tests.test_ui import make_app

    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    started = []
    player = tones.Player(tmp_path, lambda argv, **kwargs: started.append(argv))
    assert not player.play("siren", "off") and player.queue.pending == {} and started == []
    assert player.play("siren", "low")
    app = make_app(tmp_path / "app", drive_alert_volume="off")
    try:
        app.preview("siren")
        assert app.toast_text == "Tone volume is Silent"
    finally:
        app.shutdown()


def test_existing_wav_cache_does_not_override_cardputer_gain(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    cached = tones.Player(tmp_path).path("ping", "medium")
    cardputer = tones.Player(tmp_path, cardputer=True)
    updated = cardputer.path("ping", "medium")
    assert updated != cached and cached.exists()
    assert cardputer.path("ping", "medium") == updated
    with wave.open(str(updated), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == tones.render("ping", "medium", cardputer=True).tobytes()
    assert not cardputer.play("silent")


@pytest.mark.parametrize("profile,width", [("cardputer", 320), ("st7735-128", 128), ("st7789-240", 240)])
def test_app_selects_gain_for_its_display(tmp_path, monkeypatch, profile, width):
    from tests.fakes import Display
    from tests.test_ui import make_app

    if profile != "cardputer":
        monkeypatch.setattr(Display, "profile", profile, raising=False)
        monkeypatch.setattr(Display, "width", width, raising=False)
        monkeypatch.setattr(Display, "height", width, raising=False)
    app = make_app(tmp_path)
    try:
        assert app.player.cardputer == (profile == "cardputer")
    finally:
        app.shutdown()


SPEAKER_GAIN = tones.speaker_gain       # taken before the autouse fixture swaps it out


def ask_speaker(monkeypatch, said, *, programs=("pw-play", "wpctl")):
    """speaker_gain with wpctl answering `said`, or failing when `said` is an exception."""
    monkeypatch.setattr(tones.shutil, "which", lambda name: "/usr/bin/" + name if name in programs else None)
    asked = []

    def run(argv, **kwargs):
        asked.append(argv)
        assert kwargs["timeout"] == tones.GAIN_TIMEOUT
        if isinstance(said, Exception):
            raise said
        return type("Done", (), {"stdout": said})()
    return SPEAKER_GAIN(run), asked


@pytest.mark.parametrize("said,gain", [("Volume: 0.60\n", 0.5 / 0.216), ("Volume: 0.60 [MUTED]\n", 0.5 / 0.216),
                                       ("Volume: 1.00\n", 0.5), ("Volume: 1.30\n", 0.5 / 1.3 ** 3),
                                       ("Volume: 0.20\n", tones.MAX_GAIN), ("Volume: 0.00\n", tones.MAX_GAIN)])
def test_an_alert_asks_back_what_the_speaker_slider_took(monkeypatch, said, gain):
    (command, found), asked = ask_speaker(monkeypatch, said)
    assert command == "/usr/bin/pw-play" and found == pytest.approx(gain)
    assert asked == [["/usr/bin/wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]]


@pytest.mark.parametrize("said", ["", "Volume:\n", "Volume: loud\n", "No sink\n", OSError("gone"),
                                  tones.subprocess.TimeoutExpired("wpctl", 2)])
def test_a_speaker_that_cannot_say_its_volume_leaves_tones_to_aplay(monkeypatch, said):
    assert ask_speaker(monkeypatch, said)[0] is None


@pytest.mark.parametrize("programs", [("wpctl",), ("pw-play",), ()])
def test_without_pipewire_tools_tones_play_with_aplay(monkeypatch, programs):
    found, asked = ask_speaker(monkeypatch, "Volume: 0.60\n", programs=programs)
    assert found is None and asked == []


def test_a_boosted_tone_plays_with_pw_play_and_falls_back_to_aplay_when_that_fails(tmp_path, monkeypatch):
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    started, checks = [], []

    def popen(argv, **kwargs):
        started.append(Child(argv))
        return started[-1]

    def gain():
        checks.append(clock.now)
        return "/usr/bin/pw-play", 1 / 0.216
    clock = Clock()
    player = tones.Player(tmp_path, popen, clock, cardputer=True, gain=gain)
    player._thread = object()
    assert player.play("beep", kind="recon") and player.step() == "recon"
    argv = started[0].argv
    assert argv[:3] == ["/usr/bin/pw-play", "--media-role=Notification", "--volume=4.630"]
    assert argv[3].replace("\\", "/").endswith("/cardputer-v2/beep-high.wav")
    started[0].code = 0
    clock.advance(tones.REPEAT_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon" and len(checks) == 1
    started[1].code = 0
    clock.advance(tones.GAIN_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon" and len(checks) == 2
    started[2].code = 1                              # pw-play could not play
    assert player.play("ping", kind="glasses") and player.step() == "glasses"      # at once, no waiting
    assert started[3].argv[:2] == ["/usr/bin/aplay", "-q"] and len(checks) == 2
    assert started[3].argv[-1].replace("\\", "/").endswith("/cardputer-v2/ping-high-plain.wav")
    started[3].code = 0
    assert player.step() == "recon" and started[4].argv[:2] == ["/usr/bin/aplay", "-q"]   # the lost beep again
    assert started[4].argv[-1].replace("\\", "/").endswith("/cardputer-v2/beep-high-plain.wav")
    started[4].code = 0
    clock.advance(tones.PIPEWIRE_AGAIN_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon"
    assert started[5].argv[0] == "/usr/bin/pw-play" and len(checks) == 3


def plain_peak(path):
    import wave
    with wave.open(str(path)) as wav:
        return int(np.abs(np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")).max())


def test_aplay_plays_tones_as_loud_as_it_always_did(tmp_path, monkeypatch):
    """aplay is turned down by the speaker slider, so it keeps the 1.4.23 levels, not the boosted ones."""
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    started = []

    def popen(argv, **kwargs):
        started.append(Child(argv))
        return started[-1]
    for cardputer in (False, True):
        started.clear()
        player = tones.Player(tmp_path / str(cardputer), popen, Clock(), cardputer=cardputer, gain=lambda: None)
        player._thread = object()
        assert player.play("ping", "medium", kind="glasses") and player.step() == "glasses"
        argv = started[0].argv
        assert argv[:2] == ["/usr/bin/aplay", "-q"]
        assert argv[-1].endswith("ping-medium-plain.wav" if cardputer else "ping-medium.wav")
        peak = plain_peak(argv[-1])
        assert 0.8 * tones.PLAIN_VOLUMES["medium"] * 32767 <= peak <= tones.PLAIN_VOLUMES["medium"] * 32767 + 1
        assert peak > np.abs(tones.render("ping", "medium", cardputer=cardputer)).max()  # louder than the boosted file


def test_only_the_cardputer_speaker_gets_the_boosted_stream(tmp_path):
    asked = []
    player = tones.Player(tmp_path, cardputer=False, gain=lambda: asked.append(1) or ("/usr/bin/pw-play", 4.0))
    assert player.route() is None and asked == []


def test_a_boosted_tone_that_ends_badly_late_does_not_give_up_pw_play(tmp_path, monkeypatch):
    """Cut short by a newer alert or a busy card long after it began playing, pw-play still works."""
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    started = []

    def popen(argv, **kwargs):
        started.append(Child(argv))
        return started[-1]
    clock = Clock()
    player = tones.Player(tmp_path, popen, clock, cardputer=True, gain=lambda: ("/usr/bin/pw-play", 2.0))
    player._thread = object()
    assert player.play("beep", kind="recon") and player.step() == "recon"
    clock.advance(tones.EARLY_SECONDS + 0.5)
    started[0].code = 1
    assert player.play("ping", kind="glasses") and player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "glasses" and started[1].argv[0] == "/usr/bin/pw-play"


def test_the_recon_beep_is_as_loud_as_the_other_alert_tones():
    beep = np.abs(tones.render("beep", "high", cardputer=True)).max()
    assert beep >= 0.85 * 0.95 * 32767 and beep <= 0.95 * 32767


@pytest.mark.parametrize("interrupt_preview", [False, True])
def test_a_write_error_interrupts_alerts_and_previews_but_yields_to_battery(tmp_path, monkeypatch, interrupt_preview):
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, Child, Clock())
    player._thread = object()
    assert player.play("ping", priority=99, preview=interrupt_preview)
    assert player.step() == ("preview" if interrupt_preview else "ping")
    first = player._child
    assert player.play("write_error", priority=tones.WRITE_PRIORITY) and player.step() == "write_error"
    assert first.ended
    error = player._child
    assert player.play("chirp", preview=True) and player.step() is None and not error.ended
    assert player.play("battery", priority=tones.BATTERY_PRIORITY) and player.step() == "battery" and error.ended
    # A different write accident can be waiting while the battery warning is still playing.
    assert player.play("write_error", kind="other write", priority=tones.WRITE_PRIORITY)
    assert player.step() is None and not player._child.ended


def test_device_notices_queue_before_ordinary_alerts_and_after_previews(tmp_path, monkeypatch):
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, Child, Clock())
    player._thread = object()
    assert player.play("ping", priority=99)
    assert player.play("gps_lost", priority=tones.NOTICE_PRIORITY)
    assert player.play("chirp", preview=True) and player.step() == "preview"
    assert player.step() is None and not player._child.ended
    player._child.code = 0
    assert player.step() == "gps_lost"
    player._child.code = 0
    assert player.step() == "ping"


def test_device_notices_have_distinct_short_sounds():
    samples = [tones.render(tone, "high") for tone in ("space", "write_error", "gps_lost", "gps_restored")]
    assert all(0 < len(sound) <= tones.RATE for sound in samples)
    assert len({sound.tobytes() for sound in samples}) == len(samples)
