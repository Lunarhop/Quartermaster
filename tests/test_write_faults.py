import errno
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine
from tests.fakes import NO_FIX, on_a_card
from tests.test_engine import closest_and_furthest, hear, quiet_drive


@pytest.mark.parametrize("number, reason", [
    (errno.EROFS, "readonly"), (errno.ENOSPC, "full"), (errno.EDQUOT, "full"),
    (errno.EIO, "failed"), (errno.EACCES, "failed"),
])
def test_a_recording_failure_survives_a_successful_write_before_the_screen_refreshes(tmp_path, number, reason):
    drive = quiet_drive(tmp_path)
    assert not drive.write_fault
    assert drive._append(["first"], drive.clock())
    drive._sync(force=True)
    on_a_card(drive.writer, room=0, error=OSError(number, "localized message"))
    drive._append(["refused"], drive.clock())
    drive._sync(force=True)
    assert drive.error and drive.write_fault == reason
    assert drive._append(["later"], drive.clock())
    assert not drive.error and drive.failed and drive.status()["write_fault"] == reason
    drive.stop()
    assert drive.write_fault == reason
    assert not quiet_drive(tmp_path).write_fault


def test_compaction_failure_marks_the_log_and_keeps_the_journal(tmp_path, monkeypatch):
    drive, clock = closest_and_furthest(tmp_path)
    hear(drive, clock, -60)
    journal = drive.active_log()

    def readonly(*args):
        raise OSError(errno.EROFS, "localized message")
    monkeypatch.setattr(engine, "_compact", readonly)
    drive.stop()
    assert drive.write_fault == "readonly" and drive.failed and journal.exists()


def test_summary_failure_warns_without_marking_the_main_log_unwritable(tmp_path, monkeypatch):
    drive = quiet_drive(tmp_path)
    assert drive._append(["first"], drive.clock())

    def full(*args):
        raise OSError(errno.ENOSPC, "localized message")
    monkeypatch.setattr(engine.os, "replace", full)
    drive.stop()
    assert drive.log_path.exists() and not drive.error
    assert drive.failed == "Cannot write the summary: localized message" and drive.write_fault == "full"


@pytest.mark.parametrize("name, error, reason", [
    ("mesh", OSError(errno.EROFS, "localized message"), "readonly"),
    ("aircraft", ValueError("invalid data"), "failed"),
])
def test_failure_to_finish_a_companion_log_warns(tmp_path, name, error, reason):
    drive = quiet_drive(tmp_path)

    def broken():
        raise error
    setattr(drive, name, SimpleNamespace(stop=lambda: None, finish=broken))
    drive.stop()
    assert drive.failed.startswith("Cannot write the %s log" % name)
    assert not drive.error and drive.write_fault == reason


def test_write_fault_ignores_unrelated_warnings_and_clears_on_discard(tmp_path):
    drive = quiet_drive(tmp_path)
    drive.gps.fix = NO_FIX
    drive.ble_error = "Unavailable"
    assert not drive.status()["write_fault"]
    with drive._lock:
        drive._refused(OSError(errno.EROFS, "localized message"))
        drive._refused(OSError(errno.EIO, "secondary error"))
    assert drive.write_fault == "readonly"
    drive.discard()
    assert not drive.write_fault
