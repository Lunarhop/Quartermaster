"""A new Wi-Fi recording never reuses the basename of an earlier aircraft- or mesh-only drive."""

import errno

import pytest

from quartermaster.aircraft import adsb
from quartermaster.logbook import wigle
from quartermaster.lora import mesh
from quartermaster.modes.engine import Wardrive
from quartermaster.radio.wifi import parse_iw_scan
from tests.fakes import FIX, FakeCap, QuietFleet, plane
from tests.test_core import NOW, SCAN
from tests.test_engine import ADAPTERS, FakeFleet, FakeGPS, TRACK, sky_drive, wait_for
from tests.test_lora import drive as mesh_drive


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
@pytest.mark.parametrize("journal", [False, True])
def test_companion_names_reserve_completed_logs_and_prior_journals(tmp_path, kind, journal):
    name = "quartermaster_20261118-110640-2.%s.json" % kind
    name = "." + name + ".part" if journal else name + ".gz"
    (tmp_path / name).write_bytes(b"old recording")
    assert wigle.companion_log_names(tmp_path) == {"quartermaster_20261118-110640-2.wigle.csv"}


def test_companion_name_scan_ignores_other_files_and_invalid_timestamps(tmp_path):
    for name in ["other_20261118-110640.aircraft.json.gz", "quartermaster_bad.mesh.json.gz",
                 "quartermaster_20261318-110640.mesh.json.gz", "quartermaster_20261118-256100.mesh.json.gz",
                 ".quartermaster_20261118-110640.mesh.json.gz", "quartermaster_20261118-110640.mesh.json.part"]:
        (tmp_path / name).write_bytes(b"unrelated")
    assert wigle.companion_log_names(tmp_path) == set()


@pytest.mark.parametrize("mode", ["track", "extremes"])
def test_aircraft_only_log_survives_a_new_ordinary_drive_at_the_same_time(tmp_path, mode):
    logs = tmp_path / "logs"
    logs.mkdir()
    previous = logs / "quartermaster_20261118-110640.aircraft.json.gz"
    old_sky = adsb.Sky()
    old_sky.update({"aircraft": [plane("aabbcc", 35.0, -80.0)]}, NOW)
    adsb.write(previous, old_sky, NOW)
    original = previous.read_bytes()
    drive, fake = sky_drive(tmp_path, log_rows=mode)
    try:
        wait_for(lambda: fake.processes)
        fake.air(plane("c0ffee", 36.0, -81.0))
        wait_for(lambda: drive.aircraft.count == 1)
    finally:
        drive.stop()
    assert previous.read_bytes() == original
    assert drive.log_path.name == "quartermaster_20261118-110640-1.wigle.csv"
    assert drive.aircraft_path == adsb.file_for(drive.log_path)
    assert [item["hex"] for item in adsb.load(drive.aircraft_path)["aircraft"]] == ["c0ffee"]
    assert not drive.failed


@pytest.mark.parametrize("mode", ["track", "extremes"])
def test_mesh_only_log_survives_a_new_ordinary_drive_at_the_same_time(tmp_path, mode):
    logs = tmp_path / "logs"
    logs.mkdir()
    previous = logs / "quartermaster_20261118-110640.mesh.json.gz"
    old_mesh = mesh.Mesh()
    old_mesh.hear({"network": "meshtastic", "node": "aabbccdd", "position": (35.0, -80.0)}, -90, 4, NOW)
    mesh.write(previous, old_mesh, NOW)
    original = previous.read_bytes()
    drive = mesh_drive(tmp_path, FakeCap(), log_rows=mode)
    drive.start()
    try:
        wait_for(lambda: drive.log_path is not None)
        with drive.mesh._lock:
            drive.mesh.mesh.hear({"network": "meshtastic", "node": "0badcafe", "position": (36.0, -81.0)},
                                 -95, 2, NOW)
    finally:
        drive.stop()
    assert previous.read_bytes() == original
    assert drive.log_path.name == "quartermaster_20261118-110640-1.wigle.csv"
    assert drive.mesh_path == mesh.file_for(drive.log_path)
    assert [item["node_id"] for item in mesh.load(drive.mesh_path)["nodes"]] == ["0badcafe"]
    assert not drive.failed


def test_name_scan_failure_stops_before_new_radios_or_files(tmp_path, monkeypatch):
    def denied(directory):
        raise PermissionError(errno.EACCES, "storage unavailable")

    monkeypatch.setattr(wigle, "companion_log_names", denied)
    drive = Wardrive(dict(TRACK), FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=FakeFleet,
                     clock=lambda: NOW)
    with pytest.raises(PermissionError):
        drive.start()
    assert drive.state != "running" and drive.writer is None and drive.fleet is None


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
def test_current_drive_journal_keeps_its_pairing_when_wifi_arrives_later(tmp_path, kind):
    if kind == "aircraft":
        drive, fake = sky_drive(tmp_path, fleet=QuietFleet)
    else:
        drive = mesh_drive(tmp_path, FakeCap())
        drive.fleet_class = QuietFleet
        drive.start()
    try:
        if kind == "aircraft":
            wait_for(lambda: fake.processes)
            fake.air(plane("c0ffee", 36.0, -81.0))
            wait_for(lambda: drive.aircraft.count == 1)
            companion = drive.aircraft
        else:
            companion = drive.mesh
            with companion._lock:
                companion.mesh.hear({"network": "meshtastic", "node": "0badcafe"}, -95, 2, NOW)
        companion.checkpoint()
        assert companion.journal.exists() and drive.log_path is None
        target = companion.target
        drive._wifi_sink(parse_iw_scan(SCAN), ADAPTERS[0])
    finally:
        drive.stop()
    assert drive.log_path.name == "quartermaster_20261118-110640.wigle.csv"
    assert getattr(drive, kind + "_path") == target
    assert target.is_file() and not companion.journal.exists() and not drive.failed
