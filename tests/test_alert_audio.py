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


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("tone", sorted(set(tones.TONES) - tones.DEVICE_TONES - {"silent"}))
def test_cardputer_alert_steps_and_headroom(tone, plain):
    levels = tones.CARDPUTER_PLAIN_VOLUMES if plain else tones.CARDPUTER_VOLUMES
    previous = 0
    for volume in ("off", "low", "medium", "kinda", "high"):
        sound = tones.render(tone, volume, cardputer=True, plain=plain)
        if plain:
            full = tones.render(tone, volume, cardputer=True)
            np.testing.assert_array_equal(sound, full)
        if volume != "off":
            loud = tones.render(tone, "high", cardputer=True).astype(float)
            np.testing.assert_allclose(sound, loud * levels[volume] / levels["high"], atol=2, rtol=0)
        rms = np.mean(sound.astype(float) ** 2) ** 0.5
        if volume == "off":
            assert rms == 0
        else:
            assert rms > previous
        previous = rms
        assert abs(sound).max() <= 32767 * levels[volume]
        assert abs(sound).max() <= 0.85 * 32767


@pytest.mark.parametrize("plain", [False, True])
@pytest.mark.parametrize("volume", ["low", "medium", "kinda", "high"])
def test_upper_siren_keeps_both_sweeps_without_gaps_or_hard_edges(plain, volume):
    wave = tones.render("siren", volume, cardputer=True, plain=plain) / 32767
    assert len(wave) == round(3.4 * tones.RATE)
    # Count upward crossings at the two plateaus and in the trough between them.
    for start, hz in ((0.7, 1700), (1.64, 755), (2.4, 1700)):
        section = wave[round(start * tones.RATE):round((start + 0.05) * tones.RATE)]
        crossings = np.count_nonzero((section[1:] >= 0) & (section[:-1] < 0))
        assert crossings * 20 == pytest.approx(hz, abs=30)
    blocks = wave.reshape(170, -1)[2:-4]  # 20 ms blocks between the attack and fade
    rms = np.sqrt(np.mean(blocks ** 2, axis=1))
    assert min(rms) > 0.95 * max(rms)
    assert max(abs(np.diff(wave))) < 0.75 * max(abs(wave))
    assert max(rms) < 0.69


@pytest.mark.parametrize("tone", sorted(tones.DEVICE_TONES))
def test_cardputer_device_warnings_keep_their_playback_levels(tmp_path, monkeypatch, tone):
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, Child, cardputer=True, gain=lambda: ("pw-play", 2.315))
    player._thread = object()
    volume = "high" if tone in ("battery", "write_error") else "medium"
    assert player.play(tone, volume) and player.step() == tone
    assert "--volume=2.315" in player._child.argv
    for plain in (True, False):
        np.testing.assert_array_equal(tones.render(tone, volume, cardputer=True, plain=plain),
                                      tones.render(tone, volume, plain=plain))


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


@pytest.mark.parametrize("requested", [0.5, 2.315, 10.0])
@pytest.mark.parametrize("preview", [True, False])
def test_file_fallback_uses_the_same_siren_gain_for_preview_and_normal_playback(tmp_path, monkeypatch, requested, preview):
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    old = tmp_path / "cardputer-v4" / "siren-high.wav"
    old.parent.mkdir()
    old.write_bytes(tones.wav_bytes("siren", "high"))
    player = tones.Player(tmp_path, Child, cardputer=True, streaming=False, gain=lambda: ("pw-play", requested))
    player._thread = object()
    assert player.play("siren", "high", preview=preview)
    assert player.step() == ("preview" if preview else "siren")
    argv = player._child.argv
    assert "--volume=1.000" in argv
    assert argv[-1] != str(old)
    assert plain_peak(argv[-1]) == pytest.approx(0.85 * 32767, abs=2)
    with wave.open(argv[-1], "rb") as wav:
        expected = tones.tone_stream.startup_silence(tones.RATE) + tones.render("siren", "high", cardputer=True).tobytes()
        assert wav.readframes(wav.getnframes()) == expected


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
def test_speaker_gain_reports_shared_compensation_to_callers(monkeypatch, said, gain):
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
    player = tones.Player(tmp_path, popen, clock, cardputer=True, streaming=False, gain=gain)
    player._thread = object()
    assert player.play("beep", kind="recon") and player.step() == "recon"
    argv = started[0].argv
    assert argv[:3] == ["/usr/bin/pw-play", "--media-role=Notification", "--volume=1.000"]
    assert argv[3].replace("\\", "/").endswith("/cardputer-v6/start-100/beep-high.wav")
    started[0].code = 0
    clock.advance(tones.REPEAT_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon" and len(checks) == 1
    started[1].code = 0
    clock.advance(tones.GAIN_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon" and len(checks) == 2
    started[2].code = 1                              # pw-play could not play
    assert player.play("ping", kind="glasses") and player.step() == "glasses"      # at once, no waiting
    assert started[3].argv[:2] == ["/usr/bin/aplay", "-q"] and len(checks) == 2
    assert started[3].argv[-1].replace("\\", "/").endswith("/cardputer-v6/start-100/ping-high.wav")
    started[3].code = 0
    assert player.step() == "recon" and started[4].argv[:2] == ["/usr/bin/aplay", "-q"]   # the lost beep again
    assert started[4].argv[-1].replace("\\", "/").endswith("/cardputer-v6/start-100/beep-high.wav")
    started[4].code = 0
    clock.advance(tones.PIPEWIRE_AGAIN_SECONDS)
    assert player.play("beep", kind="recon") and player.step() == "recon"
    assert started[5].argv[0] == "/usr/bin/pw-play" and len(checks) == 3


def plain_peak(path):
    import wave
    with wave.open(str(path)) as wav:
        return int(np.abs(np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")).max())


def test_aplay_keeps_the_cardputer_alert_level_without_extra_attenuation(tmp_path, monkeypatch):
    from tests.fakes import Clock
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    started = []

    def popen(argv, **kwargs):
        started.append(Child(argv))
        return started[-1]
    for cardputer in (False, True):
        started.clear()
        player = tones.Player(tmp_path / str(cardputer), popen, Clock(), cardputer=cardputer, streaming=False, gain=lambda: None)
        player._thread = object()
        assert player.play("ping", "medium", kind="glasses") and player.step() == "glasses"
        argv = started[0].argv
        assert argv[:2] == ["/usr/bin/aplay", "-q"]
        assert argv[-1].endswith("ping-medium.wav")
        peak = plain_peak(argv[-1])
        expected = tones.CARDPUTER_VOLUMES["medium"] if cardputer else tones.PLAIN_VOLUMES["medium"]
        assert 0.8 * expected * 32767 <= peak <= expected * 32767 + 1


def test_only_the_cardputer_speaker_gets_the_boosted_stream(tmp_path):
    asked = []
    player = tones.Player(tmp_path, cardputer=False, gain=lambda: asked.append(1) or ("/usr/bin/pw-play", 4.0))
    assert player.route() is None and asked == []


def test_ordinary_cardputer_alert_never_waits_for_the_system_volume_probe(tmp_path, monkeypatch):
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "/usr/bin/aplay")
    monkeypatch.setattr(tones.shutil, "which", lambda name: "/usr/bin/pw-play" if name == "pw-play" else None)

    def blocked():
        pytest.fail("ordinary playback queried the speaker volume")

    monkeypatch.setattr(tones, "speaker_gain", blocked)
    player = tones.Player(tmp_path, Child, cardputer=True, streaming=False)
    player._thread = object()
    assert player.play("siren", "high") and player.step() == "siren"
    assert player._child.argv[:3] == ["/usr/bin/pw-play", "--media-role=Notification", "--volume=1.000"]


def test_prepare_keeps_identical_backend_pcm_in_memory_for_a_burst(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    player = tones.Player(tmp_path, cardputer=True)
    wanted = [("siren", "high"), ("yelp", "high"), ("caw", "high")]
    worker = player.prepare(wanted)
    worker.join(timeout=5)
    assert not worker.is_alive()

    def no_read(*args):
        pytest.fail("a prepared sound was reread during playback")

    monkeypatch.setattr(tones.tone_stream, "samples", no_read)
    for tone, volume in wanted:
        path = player.path(tone, volume)
        assert path == player.path(tone, volume, plain=True)
        assert player.samples(path) == tones.render(tone, volume, cardputer=True).tobytes()
        assert player.playback_path(path).parent.name == "start-100"
    assert player._pcm_bytes <= tones.PCM_CACHE_BYTES


def test_prepare_reloads_pcm_after_restart_even_when_both_wav_caches_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    wanted = [("siren", "high"), ("yelp", "high")]
    previous = tones.Player(tmp_path, cardputer=True)
    worker = previous.prepare(wanted)
    worker.join(timeout=5)
    assert not worker.is_alive()
    paths = [previous.path(tone, volume) for tone, volume in wanted]
    assert all(previous.playback_path(path).exists() for path in paths)

    restarted = tones.Player(tmp_path, cardputer=True)
    assert not restarted._pcm_cache
    reads = []
    original = tones.tone_stream.samples

    def read(path, rate):
        reads.append(path)
        return original(path, rate)

    monkeypatch.setattr(tones.tone_stream, "samples", read)
    worker = restarted.prepare(wanted)
    worker.join(timeout=5)
    assert not worker.is_alive() and reads == paths

    def no_read(*args):
        pytest.fail("a restarted, prepared player reread PCM during the first burst")

    monkeypatch.setattr(tones.tone_stream, "samples", no_read)
    for path, (tone, volume) in zip(paths, wanted):
        assert restarted.samples(path) == tones.render(tone, volume, cardputer=True).tobytes()


@pytest.mark.parametrize("plain", [False, True], ids=["pipewire", "alsa"])
@pytest.mark.parametrize("volume", ["low", "medium", "kinda", "high"])
@pytest.mark.parametrize("tone", ["siren", "yelp", "my:Opening"])
def test_file_fallback_preserves_every_source_sample_after_its_startup_guard(tmp_path, monkeypatch,
                                                                          plain, volume, tone):
    from tests.test_drive_watch import Child
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    (sounds / "Opening.wav").write_bytes(tones.wav_bytes("chirp", "high"))
    previous = tones.folder()
    tones.use_folder(sounds)
    try:
        player = tones.Player(tmp_path / "cache", Child, cardputer=True, streaming=False,
                              gain=lambda: None if plain else ("pw-play", 1.0))
        player._thread = object()
        assert player.play(tone, volume) and player.step() == tone
        with wave.open(player._child.argv[-1], "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, tones.RATE)
            pcm = wav.readframes(wav.getnframes())
        expected = tones.render(tone, volume, cardputer=True, plain=plain).tobytes()
        assert pcm == tones.tone_stream.startup_silence(tones.RATE) + expected
        assert pcm[int(tones.RATE * 0.100) * 2:] == expected
    finally:
        tones.use_folder(previous)


def test_pcm_cache_stays_bounded_and_can_reload_an_evicted_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "PCM_CACHE_BYTES", 64)
    reads = []

    def read(path, rate):
        reads.append(path)
        return bytes([int(path.name)]) * 32

    monkeypatch.setattr(tones.tone_stream, "samples", read)
    player = tones.Player(tmp_path, cardputer=True)
    paths = [tmp_path / str(i) for i in range(5)]
    for i, path in enumerate(paths):
        assert player.samples(path) == bytes([i]) * 32
        assert player._pcm_bytes <= 64
    assert player.samples(paths[-1]) == bytes([4]) * 32 and len(reads) == 5
    assert player.samples(paths[0]) == bytes(32) and reads[-1] == paths[0]
    assert player._pcm_bytes <= 64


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
    player = tones.Player(tmp_path, popen, clock, cardputer=True, streaming=False, gain=lambda: ("/usr/bin/pw-play", 2.0))
    player._thread = object()
    assert player.play("beep", kind="recon") and player.step() == "recon"
    clock.advance(tones.EARLY_SECONDS + 0.5)
    started[0].code = 1
    assert player.play("ping", kind="glasses") and player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "glasses" and started[1].argv[0] == "/usr/bin/pw-play"


def test_the_recon_beep_is_as_loud_as_the_other_alert_tones():
    beep = np.abs(tones.render("beep", "high", cardputer=True)).max()
    peak = tones.CARDPUTER_VOLUMES["high"] * 32767
    assert 0.85 * peak <= beep <= peak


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
