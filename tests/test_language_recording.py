"""Switching interface packs cannot restart receivers or change a recording."""

import copy
import json

import pytest

from quartermaster.system import language
from tests.test_ui import make_app, press


@pytest.fixture(autouse=True)
def restore_english():
    language.set_language("en")
    yield
    language.set_language("en")


def test_all_language_switches_keep_recording_receivers_gps_and_preferences(tmp_path, monkeypatch):
    app = make_app(tmp_path, country_set=True, auto_upload=False, deep_scan=False,
                   wifi_adapters="all", wifi_bands="all", scout_scan_band="5")
    try:
        press(app, "W")
        assert app.wardriving and not app.drive.waiting
        drive, gps, nodes, scout = app.drive, app.gps, app.nodes, app.scout
        path, fix = drive.log_path, copy.deepcopy(gps.snapshot())
        saved = copy.deepcopy(app.cfg)

        def unexpected(*args, **kwargs):
            pytest.fail("Changing an interface language must not reconfigure a receiver")

        with monkeypatch.context() as patch:
            for owner in (drive, app.recon, nodes, scout):
                for name in ("stop", "set_band", "set_role", "detach", "release"):
                    if hasattr(owner, name):
                        patch.setattr(owner, name, unexpected)
            for code in language.CODES:
                app.change("language", code)
                assert language.current() == code
                assert app.wardriving and app.drive is drive and drive.log_path == path
                assert app.gps is gps and app.nodes is nodes and app.scout is scout
                assert gps.snapshot() == fix
                assert {key: value for key, value in app.cfg.items() if key != "language"} == {
                    key: value for key, value in saved.items() if key != "language"}
                stored = json.loads((tmp_path / "config.json").read_text())
                assert stored["language"] == code
                assert stored["deep_scan"] is False and stored["scout_scan_band"] == "5"
                app.compose()
        app.stop_wardrive()
        assert not app.wardriving and path.is_file() and path.stat().st_size > 0
        assert app.gps.snapshot() == fix
    finally:
        app.shutdown()
