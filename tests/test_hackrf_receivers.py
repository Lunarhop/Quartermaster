"""The opt-in source shares the existing trusted decoder, journals and viewer."""

import os
import time
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb, hackrf, skyview
from tests.fakes import FIX, Gps, frames_for, plane, sky_json
from tests.test_core import NOW


SERIAL = "0123456789abcdef0123456789abcdef"
OTHER = "f" * 32
DEVICE = dict(kind="hackrf", serial=SERIAL, port="1-2", label="HackRF")


class Native:
    made = []

    def __init__(self, tools, serial, **kwargs):
        self.tools, self.serial, self.options = tools, serial, kwargs
        self.returncode, self.error, self.stops = None, "", 0
        self.said = ""
        read, write = os.pipe()
        self.stdout = os.fdopen(read, "rb", buffering=0)
        self.writer = os.fdopen(write, "wb", buffering=0)
        self.made.append(self)

    def poll(self):
        return self.returncode

    def send(self, frames):
        self.writer.write(b"".join(frames))

    def stop(self):
        self.stops += 1
        self.writer.close()
        if self.returncode is None:
            self.returncode = 0

    def close(self):
        self.stop()
        self.stdout.close()

    def exit(self, message="Decoder stopped", said=""):
        self.error, self.said, self.returncode = message, said, 7
        self.writer.close()

    def stderr_tail(self):
        return {"HackRF": self.said, "Decoder": ""}


def wait_for(condition):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        if condition():
            return
        time.sleep(.01)
    assert condition()


@pytest.fixture
def native(tmp_path, monkeypatch):
    monkeypatch.setattr(hackrf, "Transport", Native)
    monkeypatch.setattr(adsb, "_hackrf_help", {})
    monkeypatch.setattr(Native, "made", [])
    probes = []

    def probe(transfer, decoder):
        probes.append((transfer, decoder))
        return hackrf.Tools(transfer, decoder, "test")

    monkeypatch.setattr(hackrf, "probe", probe)
    made = []
    found = [dict(DEVICE)]

    def forbidden():
        raise AssertionError("HackRF must not inspect RTL availability")

    def make(kind="receiver", **kwargs):
        root = tmp_path / str(len(made))
        root.mkdir()
        common = dict(source="hackrf", serial=SERIAL, hackrfs=lambda: list(found), dongles=forbidden, feeds=(),
                      which=lambda name: "/fake/" + name if name in ("hackrf_transfer", "dump1090-fa") else None,
                      tools=lambda name: "/usr/bin/" + name, clock=lambda: NOW)
        common.update(kwargs)
        if kind == "viewer":
            instance = skyview.Viewer(root, Gps(FIX), threads=False, **common)
        else:
            instance = adsb.Receiver(root, Gps(FIX), **common)
            instance.prepare(NOW)
        made.append(instance)
        return instance

    yield SimpleNamespace(make=make, found=found, probes=probes)
    for instance in made:
        instance.stop()
    for proc in Native.made:
        proc.close()


def send(receiver, *frames):
    target = receiver.decoder.frames + len(frames)
    receiver.proc.send(frames)
    wait_for(lambda: receiver.decoder.frames >= target)
    receiver._tick()


def test_receiver_uses_requested_serial_without_rtl_and_saves_existing_air_format(native):
    receiver = native.make()
    receiver._tick()
    assert receiver.state == adsb.RUNNING and receiver.feed is None
    assert receiver.proc.serial == SERIAL
    assert "taskset" not in " ".join(receiver.proc.options["prefix"])
    assert "setpriv" in " ".join(receiver.proc.options["prefix"])
    send(receiver, *frames_for(plane("a1b2c3", 25.1, -77.34)))
    assert receiver.count == 1 and "HackRF" in receiver.status()["detail"]
    receiver.checkpoint()
    assert receiver.journal.exists()
    proc = receiver.proc
    receiver.stop()
    path = receiver.finish()
    data = adsb.load(path)
    assert data["aircraft"][0]["hex"] == "a1b2c3" and data["aircraft"][0]["lat"] == pytest.approx(25.1, abs=.01)
    assert adsb.summary_path(path).is_file() and not receiver.journal.exists()
    assert proc.stdout.closed and proc.poll() is not None


def test_crc_and_two_valid_frame_admission_are_unchanged(native):
    receiver = native.make()
    receiver._tick()
    good = frames_for(plane("a1b2c3"))[0]
    bad = good[:-4] + (b"0" if good[-4:-3] != b"0" else b"1") + good[-3:]
    send(receiver, bad, bad)
    assert receiver.count == 0
    send(receiver, good)
    assert receiver.count == 0
    send(receiver, good)
    assert receiver.count == 1


def test_counting_gate_still_protects_wardrive_records(native):
    gate = [False]
    receiver = native.make(gate=lambda: gate[0])
    receiver._tick()
    frames = frames_for(plane("a1b2c3", 25.1, -77.34))
    send(receiver, *frames)
    assert receiver.count == 0 and receiver.finish() is None
    gate[0] = True
    send(receiver, *frames)
    assert receiver.count == 1


@pytest.mark.parametrize("waiting", ["decoded", "pipe"])
@pytest.mark.parametrize("counting", [True, False])
def test_stop_keeps_the_final_accepted_batch_without_bypassing_the_gate(native, monkeypatch, waiting, counting):
    receiver = native.make(gate=lambda: counting)
    receiver._tick()
    proc = receiver.proc
    frames = frames_for(plane("a1b2c3", 25.1, -77.34))
    if waiting == "decoded":
        proc.send(frames)
        wait_for(lambda: receiver.decoder.frames == len(frames))
    else:
        stop = proc.stop

        def last_batch():
            if not proc.writer.closed:
                proc.send(frames)
            stop()

        monkeypatch.setattr(proc, "stop", last_batch)
    assert receiver.count == 0
    receiver.stop()
    path = receiver.finish()
    assert receiver.proc is None and receiver.decoder is None and proc.stdout.closed
    if counting:
        assert receiver.count == 1
        assert adsb.load(path)["aircraft"][0]["hex"] == "a1b2c3"
    else:
        assert receiver.count == 0 and path is None


@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_explicit_hackrf_never_reads_an_unrelated_fresh_system_feed(native, tmp_path, kind):
    feed = tmp_path / "system-aircraft.json"
    sky_json(feed, [plane("abcdef", 25.1, -77.34)], NOW)
    instance = native.make(kind, feeds=(feed,))
    (instance.step if kind == "viewer" else instance._tick)()
    assert instance.feed is None and isinstance(instance.proc, Native)
    assert len(Native.made) == 1


@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_unplug_replug_keeps_session_and_does_not_switch_to_a_different_serial(native, kind):
    instance = native.make(kind, serial="")
    tick = instance.step if kind == "viewer" else instance._tick
    tick()
    first = instance.proc
    native.found[:] = [dict(DEVICE, serial=OTHER)]
    tick()
    assert first.poll() is not None
    tick()
    assert instance.proc is None and instance.state == adsb.NO_DONGLE
    native.found[:] = [dict(DEVICE)]
    tick()
    assert isinstance(instance.proc, Native) and instance.proc is not first and instance.proc.serial == SERIAL
    assert len(native.probes) == 1


@pytest.mark.parametrize("kind", ["receiver", "viewer"])
@pytest.mark.parametrize("problem", ["missing", "multiple", "tools", "capability"])
def test_source_failures_are_clear_and_do_not_open_a_transport(native, monkeypatch, kind, problem):
    extra = {}
    if problem == "missing":
        native.found.clear()
    elif problem == "multiple":
        native.found.append(dict(DEVICE, serial=OTHER))
        extra["serial"] = ""
    elif problem == "tools":
        extra["which"] = lambda name: None
    else:
        def fail(*_):
            raise hackrf.Unavailable("The decoder is incompatible")
        monkeypatch.setattr(hackrf, "probe", fail)
    instance = native.make(kind, **extra)
    tick = instance.step if kind == "viewer" else instance._tick
    tick()
    tick()
    assert not Native.made
    words = instance.status()["detail"].lower()
    assert {"missing": "usb mode", "multiple": "unique", "tools": "dump1090-fa", "capability": "incompatible"}[problem] in words


def test_viewer_reuses_wardrive_tap_and_closing_it_preserves_recording(native):
    receiver = native.make()
    receiver._tick()
    drive = SimpleNamespace(aircraft=receiver)
    viewer = native.make("viewer", drive=lambda: drive)
    viewer.step()
    assert viewer.shared and viewer.proc is None and receiver.tap == viewer.take
    frames = frames_for(plane("a1b2c3", 25.1, -77.34))
    send(receiver, *frames)
    viewer.step()
    assert receiver.count == 1 and len(viewer.seen) == 1
    assert len(Native.made) == 1
    viewer.stop()
    assert receiver.proc.poll() is None and receiver.tap is None


def test_viewer_ends_standalone_transport_before_attaching_to_a_drive(native):
    current = [None]
    viewer = native.make("viewer", drive=lambda: current[0])
    viewer.step()
    first = viewer.proc
    current[0] = SimpleNamespace(aircraft=None, _sky_waiting=True)
    viewer.step()
    assert first.poll() is not None and first.stdout.closed and viewer.proc is None
    receiver = native.make()
    receiver._tick()
    current[0].aircraft = receiver
    viewer.step()
    assert receiver.tap == viewer.take and len(Native.made) == 2


@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_ended_transport_uses_native_diagnostics_without_a_pid(native, kind):
    instance = native.make(kind)
    tick = instance.step if kind == "viewer" else instance._tick
    tick()
    proc = instance.proc
    proc.exit(said="LIBUSB_ERROR_ACCESS: permission denied")
    tick()
    assert instance.proc is None and instance.state == adsb.DENIED
    assert "permission" in instance.status()["detail"].lower()
    assert proc.stdout.closed and proc not in adsb._children


def test_global_shutdown_stops_native_wrapper_without_fake_pid(native):
    receiver = native.make()
    receiver._tick()
    proc = receiver.proc
    assert proc in adsb._children and not hasattr(proc, "pid")
    adsb.end_all()
    assert proc.poll() == 0 and proc not in adsb._children
    receiver.stop()
    assert proc.stdout.closed


@pytest.mark.parametrize("names, expected", [
    (("dump1090-fa", "dump1090"), "dump1090-fa"),
    (("dump1090",), "dump1090"),
    ((), None),
])
def test_tool_finder_accepts_flightaware_executable_names(names, expected):
    paths = {name: "/tools/" + name for name in ("hackrf_transfer", *names)}
    tools = adsb.find_hackrf_tools(paths.get)
    assert (tools.decoder if tools else None) == ("/tools/" + expected if expected else None)


def test_alternate_decoder_name_still_requires_verified_capabilities(monkeypatch):
    paths = {name: "/tools/" + name for name in ("hackrf_transfer", "dump1090")}
    monkeypatch.setattr(adsb, "_hackrf_help", {})
    seen = []

    def incompatible(transfer, decoder):
        seen.append(decoder)
        raise hackrf.Unavailable("Incompatible decoder")

    monkeypatch.setattr(hackrf, "probe", incompatible)
    with pytest.raises(hackrf.Unavailable, match="Incompatible"):
        adsb.hackrf_tools(paths.get)
    assert seen == ["/tools/dump1090"]


def test_tool_probe_cache_invalidates_when_binary_changes(tmp_path, monkeypatch):
    paths = {}
    for name in ("hackrf_transfer", "dump1090-fa"):
        path = tmp_path / name
        path.write_text("one")
        paths[name] = str(path)
    calls = []
    monkeypatch.setattr(adsb, "_hackrf_help", {})

    def probe(*args):
        calls.append(args)
        return hackrf.Tools(*args)

    monkeypatch.setattr(hackrf, "probe", probe)
    adsb.hackrf_tools(paths.get)
    adsb.hackrf_tools(paths.get)
    assert len(calls) == 1
    (tmp_path / "dump1090-fa").write_text("changed")
    adsb.hackrf_tools(paths.get)
    assert len(calls) == 2


@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_stop_requested_during_capability_probe_never_opens_usb(native, monkeypatch, kind):
    instance = native.make(kind)

    def cancelled(transfer, decoder):
        instance._stop.set()
        return hackrf.Tools(transfer, decoder)

    monkeypatch.setattr(hackrf, "probe", cancelled)
    (instance.step if kind == "viewer" else instance._tick)()
    assert not Native.made and instance.proc is None
