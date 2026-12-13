"""Radio selection, chat clock and on-demand spectrum regressions. No real radios are opened."""

import threading
from types import SimpleNamespace

import pytest

from quartermaster.lora import clock, mesh, session, sx1262
from quartermaster.sdr import spectrum
from quartermaster.system import config
from quartermaster.ui import lora_screens
from quartermaster.ui.spectrum_screens import Spectrum
from tests.fakes import FakeCap, Gps, FIX
from tests.test_lora_usb import lora, MESHSTICK, StickRadio
from tests.test_ui import mesh_app, press, typed, wait_for


def test_usb_choice_uses_stick_with_cap_fitted_and_never_falls_back_on_removal():
    cap, devices = FakeCap(), [MESHSTICK]
    manager = lora(cap, devices)
    manager.source = "usb"
    manager.start()
    manager.wait(1)
    assert manager.kind == "stick" and manager.label == "MeshStick"
    radio = manager.radio()
    assert isinstance(radio, StickRadio)
    radio.open(sx1262.plan("US")[0])
    radio.close()
    devices.clear()
    with pytest.raises(sx1262.RadioError, match="absent"):
        manager.radio().open()
    assert cap.the_radio.opened == []
    devices.append(MESHSTICK)
    assert isinstance(manager.radio(), StickRadio)


def test_cap_choice_does_not_open_usb_when_cap_is_missing():
    cap = FakeCap(sx1262.ABSENT)
    manager = lora(cap, [MESHSTICK])
    manager.source = "cap"
    manager.start()
    manager.wait(1)
    assert manager.radio() is cap.the_radio and StickRadio.made == []
    assert manager.look_again() is False and StickRadio.made == []


def test_saved_radio_choice_is_validated_and_old_settings_keep_auto(tmp_path):
    path = tmp_path / "config.json"
    assert config.load(path)["lora_source"] == "auto"
    for source in ("usb", "cap", "auto"):
        config.save(dict(config.load(path), lora_source=source), path)
        assert config.load(path)["lora_source"] == source
    config.save(dict(config.load(path), lora_source="whatever"), path)
    assert config.load(path)["lora_source"] == "auto"


def test_clock_check_is_nonblocking_single_worker_and_expires():
    entered, release = threading.Event(), threading.Event()
    monotonic = [0.0]
    calls = []

    def query():
        calls.append(1)
        entered.set()
        release.wait(2)
        return True
    source = clock.MessageClock(query, clock=lambda: 1800000000, monotonic=lambda: monotonic[0])
    assert source.now() is None
    assert entered.wait(1)
    for _ in range(20):
        assert source.now() is None
    assert calls == [1]
    release.set()
    source._worker.join(1)
    assert source.now() == 1800000000
    source.query = lambda: False
    monotonic[0] = 61
    assert source.now() is None
    source._worker.join(1)
    assert source.now() is None


def test_system_clock_only_fills_chat_time_and_never_wardrive_time(tmp_path, monkeypatch):
    monkeypatch.setattr(clock.MESSAGE_CLOCK, "now", lambda: 1800000000)
    chat = session.Session(Gps(FIX), None, sx1262.plan("US"))
    drive = mesh.Listener(tmp_path, Gps(FIX), None, sx1262.plan("US"))
    assert session.epoch_now(chat) == 1800000000
    assert session.epoch_now(drive) is None


@pytest.mark.parametrize("choice,steps", [("longfast", []), ("meshcore", ["DOWN", "DOWN"])])
def test_messaging_menu_pins_network_and_sends_roundtrip(tmp_path, choice, steps, monkeypatch):
    from quartermaster.lora import meshpackets, meshsend
    monkeypatch.setattr(clock.MESSAGE_CLOCK, "now", lambda: 1800000000)
    app = mesh_app(tmp_path, lora_tx=True)
    try:
        press(app, "A", "DOWN", "ENTER", "ENTER", *steps, "ENTER")
        assert isinstance(app.screen, lora_screens.LoraScreen) and app.screen.view == "chat"
        wait_for(lambda: app.lora.state == mesh.LISTENING)
        assert app.lora.plan == sx1262.listen("US", choice)
        press(app, "S", "ENTER")
        typed(app, "test reply")
        press(app, "ENTER")
        wait_for(lambda: app.cap.the_radio.transmitted)
        sent = app.cap.the_radio.transmitted[-1]
        # The stand-in records (frame, profile, power); decode the actual transmit payload.
        decoded = meshpackets.decode(sent[0], app.lora.plan[0].protocol, texts=True)
        assert decoded["text"] == "test reply"
        assert app.lora.plan == sx1262.listen("US", choice), "keep listening for the reply"
        reply = (meshsend.meshcore_public_text("Peer", "received", 1800000001) if choice == "meshcore" else
                 meshsend.meshtastic_text(0x12345678, 42, "received"))
        app.cap.the_radio.hear(reply)
        wait_for(lambda: any(row.text == "received" and not row.mine for row in app.lora_feed.said()))
    finally:
        app.lora_close()


def test_spectrum_commands_are_receive_only_and_fixed_duration():
    hackrf = spectrum.command("hackrf_sweep", {"kind": "hackrf", "serial": "a" * 32}, "915")
    assert hackrf[0] == "hackrf_sweep" and "-1" in hackrf and "902:928" in hackrf
    assert hackrf[hackrf.index("-a") + 1] == "0" and hackrf[hackrf.index("-p") + 1] == "0"
    assert "-t" not in hackrf and spectrum.SECONDS == 8
    rtl = spectrum.command("rtl_power", {"kind": "rtl", "index": 2}, "fm")
    assert "-1" in rtl and "88M:108M:100k" in rtl
    with pytest.raises(ValueError):
        spectrum.command("hackrf_sweep", {"kind": "hackrf", "serial": "-x"}, "915")


def test_spectrum_rejects_bad_measurements_and_keeps_strongest_bins():
    rows = "date,time,90000000,90400000,100000,20,-70,-40,-60,-50\n"
    rows += "date,time,90000000,90400000,100000,20,-65,nan,inf,-45\n"
    rows += "date,time,90000000,90400000,0,20,100\n"
    rows += "date,time,2400000000,2400100000,100000,20,0\n"
    assert spectrum.peaks(rows, "fm") == [(90150000, -40), (90350000, -45), (90250000, -60), (90050000, -65)]


def test_spectrum_cannot_start_during_a_drive_or_active_lora():
    said = []
    app = SimpleNamespace(wardriving=True, recon_running=False, fox_running=False,
                          toast=lambda *args: said.append(args), sky=None, lora=None)
    screen = Spectrum()
    screen.begin(app)
    assert "Save and stop" in said[-1][0] and screen.job is None
    app.wardriving, app.lora = False, object()
    screen.begin(app)
    assert "Close the active radio" in said[-1][0] and screen.job is None


def test_spectrum_finds_hackrf_and_rtl_without_opening_usb(tmp_path):
    from tests.test_lora_usb import usb_device
    usb_device(tmp_path, "1-1", vendor="1d50", product="6089", serial="a" * 32, name_text="HackRF Pro")
    usb_device(tmp_path, "1-2", vendor="0bda", product="2838", serial="12345678", name_text="RTL2838")
    usb_device(tmp_path, "1-3", vendor="1fc9", product="000c", name_text="DFU")
    found = spectrum.receivers(tmp_path)
    assert {row["kind"] for row in found} == {"rtl", "hackrf"}
    assert next(row for row in found if row["kind"] == "hackrf")["serial"] == "a" * 32
    assert len(found) == 2, "firmware recovery mode is not a receiver"


def test_spectrum_uses_broker_cancellation_and_saved_rtl_clock_correction(tmp_path, monkeypatch):
    from quartermaster.sdr import runner
    app = mesh_app(tmp_path, sdr_ppm=12)
    receiver = dict(kind="rtl", port="1-1", label="RTL-SDR", serial="12345678", index=0)
    monkeypatch.setattr(spectrum, "receivers", lambda: [receiver])
    jobs, stopped = [], []
    app.sticks = SimpleNamespace(find=lambda _: "/usr/bin/rtl_power", start=lambda job: jobs.append(job),
                                stop=lambda: stopped.append(True))
    screen = Spectrum()
    screen.begin(app)
    assert screen.job is jobs[0] and screen.job.seconds == 8 and not screen.job.cancel()
    assert screen.job.argv[screen.job.argv.index("-p") + 1] == "12"
    assert screen.job.argv[screen.job.argv.index("-d") + 1] == "12345678"
    app.recon.state = "running"
    assert screen.job.cancel(), "the tool yields when collection starts"
    screen.closed(app)
    assert stopped == [True]
    screen.job.state = runner.DONE
    screen.job.out = "date,time,90000000,90100000,100000,20,-40\n"
    assert any("90.050 MHz" in str(row) for row in screen.rows(app))
    screen.select("band", "915")
    assert screen.job is None and screen._peaks == [], "old measurements never appear under a new band"
