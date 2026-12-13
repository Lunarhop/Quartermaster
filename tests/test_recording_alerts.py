import errno
import os
from types import SimpleNamespace

import pytest

from quartermaster.alerts import tones
from quartermaster.ui import recording_alerts as warnings, screens
from quartermaster.ui.app import HardwareWatch
from quartermaster.ui.recording_alerts import MIB
from tests.fakes import Display, FIX, NO_FIX, on_a_card
from tests.test_ui import KEYS, make_app, press, screen_text


def listen(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app.player, "play", lambda tone, volume, priority: calls.append((tone, volume, priority)))
    return calls


def tick(app, later, seconds=1.1):
    later(seconds)
    app.step(0)


def test_the_hardware_watch_uses_available_space_on_the_log_volume_and_handles_missing_reads(tmp_path, monkeypatch):
    hw = HardwareWatch()
    hw.log_folder = tmp_path / "logs"
    monkeypatch.setattr("quartermaster.ui.app.hardware.wifi_adapters", lambda: [])
    monkeypatch.setattr("quartermaster.ui.app.hardware.bluetooth_adapters", lambda: [])
    monkeypatch.setattr("quartermaster.ui.app.hardware.gps_candidates", lambda: [])
    monkeypatch.setattr("quartermaster.ui.app.serial_ports", lambda: [])
    monkeypatch.setattr("quartermaster.ui.app.hardware.rtl_sdr_dongles", lambda: [])
    monkeypatch.setattr("quartermaster.ui.app.hardware.stalled_usb_adapters", lambda: [])

    def measure(path):
        assert path == hw.log_folder
        return SimpleNamespace(f_bavail=7, f_bfree=50, f_frsize=4096, f_flag=os.ST_RDONLY)

    def missing(path):
        raise OSError("media unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(warnings.os, "statvfs", measure)
        hw.refresh()
        assert hw.storage == (7 * 4096, True)
        patch.setattr(warnings.os, "statvfs", missing)
        hw.refresh()
        assert hw.storage is None


def test_low_storage_is_an_early_warning_that_rearms_only_after_freeing_space(tmp_path, later, monkeypatch, drawn):
    app = make_app(tmp_path, keys=KEYS, drive_alert_tones=False, drive_alert_volume="off")
    sounds = listen(app, monkeypatch)
    app.hw.storage = (12 * MIB, False)
    app.step(0)
    assert not sounds and not app.recording_alerts.notice
    app.hw.storage = (128 * MIB, False)
    press(app, "W", "ESC")
    assert app.wardriving and not sounds
    app.hw.storage = (127 * MIB, False)
    tick(app, later)
    assert "LOW STORAGE" in screen_text(app, drawn) and "127 MiB free." in drawn
    assert sounds == [("space", "medium", tones.NOTICE_PRIORITY)]
    for free in (126, None, 131, 100, 159, 14):
        app.hw.storage = None if free is None else (free * MIB, False)
        tick(app, later, 10)
    assert len(sounds) == 1 and not app.recording_alerts.notice and app.wardriving
    app.hw.storage = (160 * MIB, False)
    tick(app, later)
    app.hw.storage = (100, False)
    tick(app, later)
    assert len(sounds) == 2 and "Less than 1 MiB free." in screen_text(app, drawn)
    app.stop_wardrive()
    assert not app.recording_alerts.notice and app.drive.log_path.exists()


@pytest.mark.parametrize("size", [None, 128, 240])
@pytest.mark.parametrize("number,title", [(errno.EROFS, "READ-ONLY STORAGE"), (errno.ENOSPC, "STORAGE FULL"),
                                          (errno.EIO, "LOG WRITE FAILED")])
def test_storage_faults_reach_other_screens_immediately_and_only_once(tmp_path, monkeypatch, later, drawn,
                                                                      size, number, title):
    if size:
        monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    app = make_app(tmp_path, keys=KEYS)
    sounds = listen(app, monkeypatch)
    press(app, "W", "ESC")
    app.open("Settings")
    on_a_card(app.drive.writer, room=0, error=OSError(number, "localized failure"))
    app.drive._append(["sample"], app.drive.clock())
    app.drive._sync(force=True)
    app.step(0)
    app.toast("Another message")
    assert title in screen_text(app, drawn) and app.wardriving
    assert sounds == [("write_error", "high", tones.WRITE_PRIORITY)]
    app.home()
    tick(app, later, 6)
    assert title in screen_text(app, drawn)
    tick(app, later, 7)
    assert title not in screen_text(app, drawn) and len(sounds) == 1
    app.stop_wardrive()
    assert app.drive.failed and isinstance(app.screen, screens.Summary)
    assert len(sounds) == 1


def test_read_only_mount_can_warn_before_a_failed_write_and_recovers(tmp_path, later, monkeypatch, drawn):
    app = make_app(tmp_path, keys=KEYS)
    sounds = listen(app, monkeypatch)
    press(app, "W")
    app.hw.storage = (100 * MIB, True)
    tick(app, later)
    assert "READ-ONLY STORAGE" in screen_text(app, drawn)
    assert "New records may not be saved." in drawn and not app.drive.failed
    tick(app, later, 20)
    assert len(sounds) == 1
    app.hw.storage = (200 * MIB, False)
    tick(app, later)
    app.hw.storage = (200 * MIB, True)
    tick(app, later)
    app.drive.write_fault = "readonly"
    app.step(0)
    assert len(sounds) == 2


def test_gps_sounds_need_a_previous_fix_a_sustained_loss_and_a_stable_return(tmp_path, later, monkeypatch, drawn):
    app = make_app(tmp_path, keys=KEYS, fix=NO_FIX, gps_alert_sounds=True)
    sounds = listen(app, monkeypatch)
    press(app, "W")
    tick(app, later, 60)
    assert not sounds and not app.recording_alerts.notice
    app.gps.fix = FIX
    assert not app.drive.status()["waiting_for_fix"]
    tick(app, later)
    app.gps.fix = NO_FIX
    tick(app, later)
    tick(app, later, 12)
    app.gps.fix = FIX
    tick(app, later)
    assert not sounds
    press(app, "ESC")
    app.gps.fix = dict(FIX, age_seconds=120)
    tick(app, later)
    tick(app, later, 15)
    assert "GPS FIX LOST" in screen_text(app, drawn)
    tick(app, later, 30)
    app.gps.fix = FIX
    tick(app, later)
    tick(app, later)
    app.gps.fix = NO_FIX
    tick(app, later)
    assert sounds == [("gps_lost", "medium", tones.NOTICE_PRIORITY)]
    app.gps.fix = FIX
    tick(app, later)
    tick(app, later, 3)
    assert "GPS FIX RESTORED" in screen_text(app, drawn)
    assert [s[0] for s in sounds] == ["gps_lost", "gps_restored"]
    assert app.wardriving


def test_sound_preferences_leave_all_visual_warnings_on(tmp_path, monkeypatch, later, drawn):
    app = make_app(tmp_path, keys=KEYS, storage_alert_sounds=False, gps_max_hdop=3)
    sounds = listen(app, monkeypatch)
    press(app, "W")
    app.gps.fix = dict(FIX, hdop=8)
    tick(app, later)
    tick(app, later, 16)
    assert "GPS FIX LOST" in screen_text(app, drawn)
    app.gps.fix = FIX
    tick(app, later)
    tick(app, later, 4)
    assert "GPS FIX RESTORED" in screen_text(app, drawn)
    app.hw.storage = (90 * MIB, False)
    tick(app, later)
    assert "LOW STORAGE" in screen_text(app, drawn)
    app.drive.write_fault = "failed"
    app.step(0)
    assert "LOG WRITE FAILED" in screen_text(app, drawn)
    assert not sounds


def test_a_critical_write_error_takes_priority_over_gps_and_battery_over_both(tmp_path, later, monkeypatch, drawn):
    app = make_app(tmp_path, keys=KEYS, gps_alert_sounds=True)
    sounds = listen(app, monkeypatch)
    press(app, "W")
    app.gps.fix = NO_FIX
    tick(app, later)
    app.hw.storage = (80 * MIB, False)
    app.drive._write_failed(OSError(errno.EROFS, "Read-only file system"))
    tick(app, later, 16)
    assert "READ-ONLY STORAGE" in screen_text(app, drawn)
    app.hw.battery = {"percent": 5, "charging": False}
    app.step(0)
    assert "LOW BATTERY  5%" in screen_text(app, drawn) and not app.wardriving
    assert "Stopped. Log may be incomplete." in drawn
    assert [s[0] for s in sounds] == ["write_error", "battery"]
    tick(app, later, 20)
    assert not app.recording_alerts.notice


def test_a_fault_at_close_warns_and_a_new_drive_gets_its_own_alerts(tmp_path, later, monkeypatch, drawn):
    app = make_app(tmp_path, keys=KEYS)
    sounds = listen(app, monkeypatch)
    press(app, "W")
    app.drive._write_failed(OSError(errno.EIO, "Input/output error"))
    app.stop_wardrive()
    assert "LOG WRITE FAILED" in screen_text(app, drawn) and not app.wardriving
    press(app, "W")
    assert not app.recording_alerts.notice and app.wardriving
    app.drive._write_failed(OSError(errno.EIO, "Input/output error"))
    tick(app, later)
    assert len(sounds) == 2


def test_a_late_speaker_notice_waits_for_the_users_confirmation_and_recording_warning(tmp_path, later, drawn):
    app = make_app(tmp_path, keys=KEYS)
    press(app, "W")
    watch = app.drive.watch
    watch.speaker_said = False
    watch.no_speaker = True
    app.toast("Quiet for 10 min. Alerts are still listed.")
    assert "Quiet for 10 min." in screen_text(app, drawn) and not watch.speaker_said
    app.hw.storage = (80 * MIB, False)
    tick(app, later, 4)
    assert "LOW STORAGE" in screen_text(app, drawn) and not watch.speaker_said
    tick(app, later, 9)
    assert "No speaker found" in screen_text(app, drawn) and watch.speaker_said
    tick(app, later, 6)
    assert "No speaker found" not in screen_text(app, drawn)
