"""HackRF is opt-in, keeps its chosen USB identity, and shares ownership with Spectrum."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import hackrf
from quartermaster.modes.engine import Wardrive
from quartermaster.sdr import spectrum
from quartermaster.system import config
from quartermaster.ui import screens
from quartermaster.ui.screens.hardware import Hardware, sky_ready
from quartermaster.ui.spectrum_screens import Spectrum
from tests.test_ui import make_app, press


SERIAL = "a" * 32
DEVICE = dict(kind="hackrf", serial=SERIAL, port="1-1", label="HackRF Pro")


def test_existing_settings_keep_default_receiver_and_saved_serial_round_trips(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"adsb": True, "drive_alert_volume": "medium"}))
    cfg = config.load(path)
    assert cfg["adsb_source"] == "auto" and cfg["adsb_hackrf_serial"] == "" and cfg["adsb"] is True
    cfg.update(adsb_source="hackrf", adsb_hackrf_serial=SERIAL.upper())
    config.save(cfg, path)
    assert config.load(path)["adsb_hackrf_serial"] == SERIAL
    path.write_text(json.dumps({"adsb_source": "other", "adsb_hackrf_serial": "-x"}))
    restored = config.load(path)
    assert restored["adsb_source"] == "auto" and restored["adsb_hackrf_serial"] == ""


def test_hackrf_selection_requires_explicit_source_and_never_substitutes_another_device():
    drive = object.__new__(Wardrive)
    drive.cfg = {"adsb": "auto", "adsb_source": "hackrf", "adsb_hackrf_serial": SERIAL}
    drive.sdr = lambda: [DEVICE]
    assert drive._sky_wanted()
    drive.sdr = lambda: [dict(DEVICE, serial="b" * 32)]
    assert not drive._sky_wanted()
    drive.cfg["adsb_hackrf_serial"] = ""
    drive.sdr = lambda: [DEVICE, dict(DEVICE, serial="b" * 32)]
    assert not drive._sky_wanted()
    drive.cfg["adsb"] = False
    drive.sdr = lambda: pytest.fail("disabled aircraft must not inspect a receiver")
    assert not drive._sky_wanted()


def test_hackrf_readiness_does_not_require_rtl_and_explains_missing_tools(tmp_path):
    app = make_app(tmp_path, adsb_source="hackrf")
    app.hw.sdr, app.hw.decoder = [], ""
    app.hw.hackrfs, app.hw.hackrf_tools = [DEVICE], None
    assert sky_ready(app)[0] is False and "dump1090-fa" in sky_ready(app)[1]
    app.hw.hackrf_tools = hackrf.Tools("hackrf_transfer", "dump1090-fa")
    assert sky_ready(app) == (True, "")
    card = Hardware.aircraft_card(app, None)
    assert "HackRF" in card["title"] and "2.4 MS/s" in card["detail"]
    app.cfg["adsb_hackrf_serial"] = "b" * 32
    assert not sky_ready(app)[0]
    assert "Ready:" not in Hardware.aircraft_card(app, None)["detail"]


def test_receiver_picker_retains_unplugged_selection_and_blocks_live_changes(tmp_path, monkeypatch):
    app = make_app(tmp_path, adsb_source="hackrf", adsb_hackrf_serial="b" * 32)
    monkeypatch.setattr(hackrf, "devices", lambda: [DEVICE])
    settings = screens.Settings()
    settings.index = next(i for i, row in enumerate(settings.items) if row[0] == "adsb_hackrf_serial")
    app.push(settings)
    press(app, "ENTER")
    assert any("unplugged" in str(row) for row in app.screen.options)
    app.sky = SimpleNamespace()
    app.change("adsb_source", "auto")
    assert app.cfg["adsb_source"] == "hackrf" and "close Aircraft" in app.toast_text
    assert settings.locked(app, "adsb_hackrf_serial") == "the aircraft viewer"
    app.sky = None


@pytest.mark.parametrize("busy", [False, True])
def test_spectrum_holds_the_same_serial_lock_until_its_job_ends(tmp_path, monkeypatch, busy):
    app = make_app(tmp_path)
    app.hw.sky_use = ""
    jobs = []
    app.sticks = SimpleNamespace(find=lambda _: "hackrf_sweep", holder="",
                                start=lambda job: jobs.append(job) or ("busy" if busy else ""))
    monkeypatch.setattr(spectrum, "receivers", lambda: [DEVICE])
    acquire = hackrf.acquire
    folder = tmp_path / "locks"
    monkeypatch.setattr(hackrf, "acquire", lambda serial: acquire(serial, folder))
    screen = Spectrum()
    screen.begin(app)
    assert len(jobs) == 1
    if not busy:
        with pytest.raises(hackrf.Busy):
            acquire(SERIAL, folder)
        jobs[0].on_end()
    with acquire(SERIAL, folder):
        pass


def test_spectrum_does_not_start_when_aircraft_owns_that_hackrf(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.hw.sky_use = ""
    app.sticks = SimpleNamespace(find=lambda _: "hackrf_sweep", holder="",
                                start=lambda job: pytest.fail("USB was opened despite the aircraft lock"))
    monkeypatch.setattr(spectrum, "receivers", lambda: [DEVICE])
    acquire = hackrf.acquire
    folder = tmp_path / "locks"
    monkeypatch.setattr(hackrf, "acquire", lambda serial: acquire(serial, folder))
    with acquire(SERIAL, folder):
        Spectrum().begin(app)
    assert "already in use" in app.toast_text
