"""Factory Scout batches use the ordinary GPS, deduplication and save boundaries."""

import json
import threading

import pytest

from quartermaster.modes.engine import Wardrive
from quartermaster.modes.recon_engine import Recon
from quartermaster.system import ownership
from tests.fakes import NoBle, QuietFleet, Silent
from tests.test_core import FIX, NOW
from tests.test_engine import ADAPTERS, FakeGPS, rows_of


ADAPTER = {"interface": "scout-factory", "label": "Scout Cap", "method": "scout",
           "driver": "scout-factory", "external": True, "bands": ["2.4", "5"], "error": ""}


def network(address="00:25:DF:11:22:33", band="5"):
    return {"bssid": address, "ssid": "Test network", "rssi": -55, "security": "WPA2",
            "capabilities": "[WPA2-PSK][ESS]", "band": band,
            "channel": 36 if band == "5" else 1, "frequency": 5180 if band == "5" else 2412}


class Source:
    def __init__(self, ready=True, fail=""):
        self.ready, self.fail = ready, fail
        self.owner = self.sink = None
        self.attached, self.detached, self.callbacks = [], [], []
        self.sweeps = self.networks = self.checked = 0
        self.on_attach = self.on_detach = None

    def available(self):
        self.checked += 1
        if self.fail == "available":
            raise OSError("unavailable")
        return self.ready

    def attach(self, owner, sink, *, bands=None):
        self.attached.append((owner, bands))
        if self.fail == "attach":
            raise OSError("unavailable")
        if self.fail == "refuse" or self.owner is not None:
            return False
        self.owner, self.sink = owner, sink
        self.callbacks.append(sink)
        if self.on_attach:
            self.on_attach()
        return True

    def emit(self, *items):
        self.sweeps += 1
        self.networks += len(items)
        self.sink(list(items), dict(ADAPTER))

    def detach(self, owner):
        self.detached.append(owner)
        if self.on_detach:
            self.on_detach()
        if self.owner is owner:
            self.owner = self.sink = None
        if self.fail == "detach":
            raise OSError("unavailable")

    def status(self):
        if self.fail == "status":
            raise OSError("unavailable")
        return dict(ADAPTER, state="scanning" if self.owner else "idle", sweeps=self.sweeps,
                    networks=self.networks)


def make(kind, root, source=None, cfg=None, gps=None, **kwargs):
    settings = {"ble": False, "log_rows": "track", "adsb": False, "lora": "off", "power_guard": False,
                "deep_scan": False, "drive_alerts": False, "recon_sound": False}
    settings.update(cfg or {})
    args = dict(root=root, adapters=ADAPTERS, fleet=QuietFleet, ble=NoBle(), gps=gps or FakeGPS(FIX),
                clock=lambda: NOW, scout=source, **kwargs)
    if kind == "recon":
        return Recon(settings, sound=Silent(), **args)
    return Wardrive(settings, **args)


def snapshot(mode):
    return mode.summary() if isinstance(mode, Recon) else mode.status()


def test_scout_and_usb_deduplicate_into_the_same_gps_log(tmp_path):
    source = Source()
    drive = make("drive", tmp_path, source)
    drive.start()
    drive._wifi_sink([network()], ADAPTERS[0])
    source.emit(network(), network("00:25:DF:11:22:34"))
    assert drive.status()["wifi"] == drive.status()["rows"] == 2
    assert drive.status()["scout"]["networks"] == 2
    assert drive.status()["scout"]["sweeps"] == 1
    assert drive.performance.radios["scout-factory"]["observations"] == 2
    assert drive.performance.radios["scout-factory"]["new"] == 1
    assert drive._node_bands() == ()
    assert drive.fleet.adapters == ADAPTERS
    drive.stop()
    rows = rows_of(drive.log_path)
    assert len(rows) == 2
    assert {row[0] for row in rows} == {"00:25:df:11:22:33", "00:25:df:11:22:34"}
    assert all(row[7:9] == [str(FIX["latitude"]), str(FIX["longitude"])] for row in rows)
    assert drive.gps.snapshot() == FIX


def test_scout_keeps_waiting_for_the_host_gps(tmp_path):
    source, gps = Source(), FakeGPS({"valid": False})
    drive = make("drive", tmp_path, source, gps=gps)
    drive.start()
    source.emit(network())
    assert drive.status()["waiting_for_fix"] and drive.rows == 0 and drive.log_path is None
    gps.fix = FIX
    source.emit(network())
    drive.stop()
    assert len(rows_of(drive.log_path)) == 1


def test_untimed_factory_batch_cannot_take_the_arrival_gps_fix(tmp_path):
    source = Source()
    drive = make("drive", tmp_path, source)
    drive.start()
    # Even a lag value must not overrule the explicit lack of observation timing.
    source.emit(dict(network(), position_unknown=True, lag=0, observation_timing="batch"))
    assert drive.status()["wifi"] == 1 and drive.rows == 0 and drive.log_path is None
    assert drive.skipped_no_fix == 1 and drive.gps.snapshot() == FIX
    drive._wifi_sink([network("00:25:DF:11:22:34")], ADAPTERS[0])
    drive.stop()
    assert len(rows_of(drive.log_path)) == 1
    assert rows_of(drive.log_path)[0][0] == "00:25:df:11:22:34"


def test_untimed_recon_batch_displays_without_recording_a_false_receiver_location(tmp_path):
    source = Source()
    mode = make("recon", tmp_path, source)
    mode.start()
    try:
        source.emit(dict(network(), position_unknown=True, observation_timing="batch"))
        item = mode.device("wifi", "00:25:DF:11:22:33")
        assert item["category"] == "axon" and not item["places"] and "best_fix" not in item
    finally:
        mode.stop()
    record = json.loads(mode.log_path.read_text().splitlines()[0])
    assert "receiver" not in record and mode.gps.snapshot() == FIX


def test_scout_only_can_start_with_a_ready_injected_source(tmp_path):
    source = Source()
    drive = make("drive", tmp_path, source)
    drive.adapters = []
    drive.start()
    source.emit(network())
    drive.stop()
    assert drive.rows == 1 and drive.fleet.adapters == []


@pytest.mark.parametrize("kind", ["drive", "recon"])
@pytest.mark.parametrize("band,expected", [("all", None), ("2.4", {"2.4"}), ("5", {"5"}),
                                           ("6", {"6"}), ("5+6", {"5", "6"})])
def test_global_band_selection_is_passed_without_changing_usb_coverage(tmp_path, kind, band, expected):
    source = Source()
    mode = make(kind, tmp_path, source, cfg={"wifi_bands": band})
    mode.start()
    try:
        assert source.attached == [(mode, expected)]
        assert mode.fleet.adapters == ADAPTERS and mode._node_bands() == ()
    finally:
        mode.stop()


@pytest.mark.parametrize("kind", ["drive", "recon"])
@pytest.mark.parametrize("profile", ["waveshare_1_3", "waveshare_1_54", "r36max", "desktop"])
def test_non_cardputer_profiles_never_consult_the_source(tmp_path, kind, profile):
    source = Source()
    mode = make(kind, tmp_path, source, display_profile=profile)
    mode.start()
    try:
        assert "scout" not in snapshot(mode)
        assert len(mode.radio_status()) == len(ADAPTERS)
    finally:
        mode.stop()
    assert not source.checked and not source.attached and not source.detached


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_wifi_off_never_consults_the_source(tmp_path, kind):
    source = Source()
    mode = make(kind, tmp_path, source, cfg={"wifi": False})
    mode.start()
    mode.stop()
    assert not source.checked and not source.attached and not source.detached


def test_lora_only_never_consults_the_source(tmp_path, monkeypatch):
    source = Source()
    mode = make("drive", tmp_path, source, lora_only=True)
    monkeypatch.setattr(mode, "_mesh_wanted", lambda checked=True: True)
    monkeypatch.setattr(mode, "_listen_mesh", lambda: None)
    mode.start()
    assert mode.radio_status() == [] and "scout" not in mode.status()
    mode.stop()
    assert not source.checked and not source.attached and not source.detached


@pytest.mark.parametrize("kind", ["drive", "recon"])
@pytest.mark.parametrize("failure", ["available", "attach", "refuse", "status", "detach"])
def test_optional_source_failure_preserves_ordinary_scanning_and_save(tmp_path, kind, failure):
    source = Source(fail=failure)
    mode = make(kind, tmp_path, source)
    mode.start()
    try:
        mode._wifi_sink([network()], ADAPTERS[0])
        assert snapshot(mode)["wifi"] == 1 and mode.state == "running"
        assert mode.fleet.adapters == ADAPTERS
    finally:
        mode.stop()
    assert mode.log_path.is_file() and ownership.owner() is None


def test_recon_classifies_and_logs_scout_with_the_host_position(tmp_path):
    source = Source()
    mode = make("recon", tmp_path, source)
    mode.start()
    try:
        source.emit(network())
        mode._wifi_sink([network()], ADAPTERS[0])
        assert mode.summary()["wifi_total"] == 1 and mode.summary()["flagged_total"] == 1
        assert mode.summary()["scout"]["networks"] == 1
        assert mode.device("wifi", "00:25:DF:11:22:33")["category"] == "axon"
    finally:
        mode.stop()
    records = [json.loads(line) for line in mode.log_path.read_text().splitlines()]
    assert len(records) == 1 and records[0]["receiver"]["latitude"] == FIX["latitude"]
    assert mode.gps.snapshot() == FIX


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_stop_fences_source_before_detach_and_before_log_close(tmp_path, kind):
    source = Source()
    mode = make(kind, tmp_path, source)
    mode.start()
    source.emit(network())
    old_sink = source.callbacks[-1]

    def at_detach():
        assert (mode._log if kind == "recon" else mode.writer) is not None
        old_sink([network("00:25:DF:11:22:34")], ADAPTER)

    source.on_detach = at_detach
    mode.stop()
    saved = mode.log_path.read_bytes()
    old_sink([network("00:25:DF:11:22:35")], ADAPTER)
    assert snapshot(mode)["wifi"] == 1 and mode.log_path.read_bytes() == saved
    assert source.detached == [mode]


def test_source_changes_owner_without_old_callbacks_reaching_either_mode(tmp_path):
    source = Source()
    drive = make("drive", tmp_path / "drive", source)
    drive.start()
    source.emit(network())
    old_sink = source.callbacks[-1]
    mode = make("recon", tmp_path / "recon", source)
    with pytest.raises(ownership.Busy):
        mode.start()
    assert len(source.attached) == 1 and source.owner is drive
    drive.stop()
    mode.start()
    try:
        old_sink([network("00:25:DF:11:22:34")], ADAPTER)
        assert drive.status()["wifi"] == 1 and mode.summary()["wifi_total"] == 0
        source.emit(network("00:25:DF:11:22:35"))
        assert mode.summary()["wifi_total"] == 1
    finally:
        mode.stop()


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_restart_drops_previous_generation_callbacks(tmp_path, kind):
    source = Source()
    mode = make(kind, tmp_path, source)
    mode.start()
    old_sink = source.callbacks[-1]
    mode.stop()
    mode.start()
    try:
        old_sink([network()], ADAPTER)
        assert snapshot(mode)["wifi"] == 0
        source.emit(network("00:25:DF:11:22:34"))
        assert snapshot(mode)["wifi"] == 1
    finally:
        mode.stop()


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_stop_waits_for_an_inflight_sink_then_saves_its_batch(tmp_path, kind):
    source = Source()
    mode = make(kind, tmp_path, source)
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    sink = mode._wifi_sink

    def delayed(networks, adapter):
        entered.set()
        assert release.wait(3)
        sink(networks, adapter)

    mode._wifi_sink = delayed
    mode.start()
    receive = threading.Thread(target=lambda: source.emit(network()))
    receive.start()
    assert entered.wait(3)
    stop = threading.Thread(target=lambda: (mode.stop(), stopped.set()))
    stop.start()
    try:
        assert not stopped.wait(.05)
    finally:
        release.set()
        receive.join(3)
        stop.join(3)
    assert not receive.is_alive() and not stop.is_alive() and stopped.is_set()
    assert mode.log_path.is_file() and snapshot(mode)["wifi"] == 1


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_stop_during_attach_cannot_resurrect_the_source(tmp_path, kind):
    source = Source()
    mode = make(kind, tmp_path, source)
    entered, release = threading.Event(), threading.Event()

    def attaching():
        entered.set()
        assert release.wait(3)
        source.emit(network())

    source.on_attach = attaching
    start = threading.Thread(target=mode.start)
    start.start()
    assert entered.wait(3)
    stop = threading.Thread(target=mode.stop)
    stop.start()
    assert mode._stop.wait(3)
    release.set()
    start.join(3)
    stop.join(3)
    assert not start.is_alive() and not stop.is_alive()
    assert source.detached == [mode] and source.owner is None
    assert snapshot(mode)["wifi"] == 0 and mode.state != "running"
