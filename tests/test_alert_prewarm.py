"""Cold-start preparation stays silent and does not block the app or create a worker per edit."""

import threading
import wave

from quartermaster.alerts import drive_watch, tones
from tests.test_ui import make_app


def test_app_warms_only_enabled_tones_after_selecting_its_custom_sound_folder(tmp_path, monkeypatch):
    sounds = tmp_path / tones.SOUNDS
    sounds.mkdir()
    with wave.open(str(sounds / "Start.wav"), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(tones.RATE)
        out.writeframes(b"\x01\x00" * 100)
    prepared, played = [], []
    monkeypatch.setattr(tones.Player, "prepare", lambda self, wanted: prepared.append((tones.folder(), list(wanted))))
    monkeypatch.setattr(tones.Player, "play", lambda *args, **kwargs: played.append(args))
    app = make_app(tmp_path, drive_alert_types=["axon", "flock", "ring"], drive_alert_volume="high",
                   drive_alert_sounds={"axon": "my:Start", "flock": "silent", "ring": "ping"},
                   drive_alert_mute=["ring"])
    try:
        assert prepared == [(sounds, [("my:Start", "high")])]
        assert not played and app.player._thread is None
        assert app.drive is None and not app.recon_running
    finally:
        app.shutdown()


def test_idle_audio_edits_warm_new_settings_but_unrelated_or_disabled_settings_do_not(tmp_path, monkeypatch):
    prepared = []
    monkeypatch.setattr(tones.Player, "prepare", lambda self, wanted: prepared.append(list(wanted)))
    app = make_app(tmp_path, drive_alert_types=["axon"], drive_alert_sounds={"axon": "siren"})
    try:
        assert prepared == [[("siren", "medium")]]
        app.change("drive_alert_volume", "high")
        assert prepared[-1] == [("siren", "high")]
        count = len(prepared)
        app.change("drive_alert_floor", -90)
        app.change("drive_alert_tones", False)
        app.change("drive_alert_volume", "low")
        assert len(prepared) == count
        app.change("drive_alert_tones", True)
        assert prepared[-1] == [("siren", "low")]
        app.change("drive_alert_sounds", {"axon": "yelp"})
        assert prepared[-1] == [("yelp", "low")]
        app.change("drive_alert_volume", "off")
        assert prepared[-1] == [("yelp", "low")]
    finally:
        app.shutdown()


def test_idle_warmup_and_live_watcher_select_the_same_watchlist_tone(tmp_path, monkeypatch):
    prepared = []
    cfg = {"drive_alert_types": [], "drive_watch": ["My device*"], "drive_alert_volume": "high",
           "drive_alert_sounds": {"mine": "chirp"}}

    class Player:
        def prepare(self, wanted):
            prepared.append(wanted)

    watcher = drive_watch.DriveWatch(cfg, None, tmp_path, player=Player(), threads=False)
    watcher.prepare()
    assert prepared == [[("chirp", "high")]]
    assert prepared[0] == drive_watch.tone_requests(cfg)


def test_many_warmup_requests_share_one_bounded_worker_and_never_play(tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    played = []
    player = tones.Player(tmp_path, popen=lambda *args, **kwargs: played.append(args))
    entered, release = threading.Event(), threading.Event()
    rendered = []

    def slow_path(tone, volume, **kwargs):
        rendered.append((tone, volume))
        if len(rendered) == 1:
            entered.set()
            assert release.wait(5)
        return tmp_path / "prepared.wav"

    monkeypatch.setattr(player, "path", slow_path)
    first = player.prepare([("caw", "medium")])
    try:
        assert entered.wait(2)
        requests = [(tone, volume) for tone in tones.TONES if tone != "silent"
                    for volume in ("low", "medium", "kinda", "high")]
        assert len(requests) > tones.PREPARE_MAX
        for pair in requests:
            assert player.prepare([pair]) is first
        assert first.is_alive() and len(player._prepare_pending) == tones.PREPARE_MAX
        assert not played and player._thread is None
    finally:
        release.set()
        first.join(5)
        player.stop()
    assert not first.is_alive() and len(rendered) <= tones.PREPARE_MAX + 1
    assert player._prepare_thread is None and not player._prepare_pending and not played
