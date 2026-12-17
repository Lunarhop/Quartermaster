import json
import time
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, performance
from quartermaster.ui.screens.logs import LogDetail
from quartermaster.ui.screens.performance import Diagnostics, DrivePerformance
from tests.test_ui import make_app, press, screen_text


def test_diagnostics_opens_from_settings_and_exports_without_private_data(tmp_path, drawn):
    app = make_app(tmp_path)
    app.home()
    press(app, "S")
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "diagnostics")
    press(app, "ENTER")
    assert isinstance(app.screen, Diagnostics)
    assert "DIAGNOSTICS" in screen_text(app, drawn)
    press(app, "E")
    until = time.monotonic() + 3
    while app.screen.busy and time.monotonic() < until:
        time.sleep(.01)
        app.step(0)
    assert not app.screen.busy and app.screen.result.startswith("Saved.")
    found = json.loads((tmp_path / "logs" / diagnostics.FILE).read_text())
    assert "settings" in found and "radios" in found and "kernel" in found
    assert "accounts" not in found and "gps" not in found


def test_diagnostic_export_waits_for_recording_to_stop(tmp_path):
    app = make_app(tmp_path)
    press(app, "W")
    assert app.wardriving
    app.push(Diagnostics())
    press(app, "E")
    assert not app.screen.busy and not (tmp_path / "logs" / diagnostics.FILE).exists()
    app.stop_wardrive()


def test_diagnostics_shows_audio_backlog_and_overflow(tmp_path):
    app = make_app(tmp_path)
    app.player = SimpleNamespace(audio_status=lambda: {
        "pending": 2, "coalesced": 7, "expired": 1, "played": 9, "failures": 0})
    rows = Diagnostics().rows(app)
    assert ("Tones waiting", "2") in rows
    assert ("Tones started", "9") in rows
    assert ("Queue full", "7") in rows
    assert ("Expired", "1") in rows


@pytest.mark.parametrize("active", ["fox", "transition"])
def test_diagnostics_does_not_write_during_foxhunt_or_a_drive_transition(tmp_path, active):
    app = make_app(tmp_path)
    if active == "fox":
        app.fox = SimpleNamespace(running=True)
    else:
        app._drive_waits = True
    screen = Diagnostics()
    assert screen.handle("E", app)
    assert not screen.busy and not (tmp_path / "logs" / diagnostics.FILE).exists()


def test_log_details_open_performance_and_deleting_log_removes_its_report(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC", "L", "ENTER")
    assert isinstance(app.screen, LogDetail)
    log = app.screen.entry["path"]
    assert performance.read(log)["complete"]
    press(app, "P")
    assert isinstance(app.screen, DrivePerformance) and app.screen.found["complete"]
    press(app, "ESC")
    app.delete_log(app.screen.entry)
    assert not log.exists() and not performance.path_for(log).exists()


def test_older_log_without_measurements_has_clear_message(tmp_path):
    app = make_app(tmp_path)
    screen = DrivePerformance(tmp_path / "old.wigle.csv")
    assert "No performance report" in screen.rows(app)[0][1]
