"""WDGWars aircraft records use the saved ADS-B position and capture time, without changing the AIR log."""

import copy
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.logbook import wigle

NOW = 1795000000


def report():
    return dict(hex="a1b2c3", flight=" QM123  ", lat=25.1, lon=-77.34, alt_baro=32500,
                gs=450.9, track=90.2, seen=1.2, seen_pos=17.5)


def changed(**changes):
    return dict(report(), **changes)


def test_signed_aircraft_contract_uses_the_saved_position_time_and_preserves_the_document():
    data = {"now": NOW, "aircraft": [report()]}
    before = copy.deepcopy(data)
    assert adsb.wdgwars_records(data) == [{
        "icao": "a1b2c3", "callsign": "QM123", "lat": 25.1, "lon": -77.34, "alt_ft": 32500,
        "speed_kt": 450, "heading": 90, "first_seen": "2026-11-18T11:06:22", "type": "ADSB",
    }]
    assert data == before


def test_saved_aircraft_without_receiver_gps_keeps_its_own_position_and_time(tmp_path):
    sky = adsb.Sky()
    sky.update({"aircraft": [report()]}, NOW)
    path = tmp_path / "quartermaster_20261118-110640.aircraft.json.gz"
    adsb.write(path, sky, NOW + 100)
    original = path.read_bytes()
    record, = adsb.wdgwars_records(adsb.load(path))
    assert (record["lat"], record["lon"]) == (25.1, -77.34)
    assert record["first_seen"] == time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(NOW - 17.5))
    assert path.read_bytes() == original


def test_unpositioned_aircraft_cannot_use_top_level_receiver_coordinates():
    data = {"now": NOW, "lat": 25.1, "lon": -77.34,
            "aircraft": [{"hex": "a1b2c3", "seen": 1.2}]}
    assert adsb.wdgwars_records(data) == []


@pytest.mark.parametrize("changes", [
    {"hex": "~a1b2c3"}, {"hex": "a1b2c3bad"}, {"hex": None},
    {"lat": None}, {"lon": None}, {"lat": 91}, {"lon": -181}, {"lat": True},
    {"lat": float("nan")}, {"lon": float("inf")}, {"lat": 0, "lon": 0},
    {"seen_pos": None}, {"seen_pos": -1}, {"seen_pos": True},
    {"seen_pos": float("nan")}, {"seen_pos": NOW},
])
def test_invalid_identity_position_or_observation_age_is_not_submitted(changes):
    assert adsb.wdgwars_records({"now": NOW, "aircraft": [changed(**changes)]}) == []


@pytest.mark.parametrize("epoch", [None, True, float("nan"), float("inf"), wigle.MIN_EPOCH, 1e30])
def test_invalid_file_time_is_not_replaced_with_upload_time(epoch):
    assert adsb.wdgwars_records({"now": epoch, "aircraft": [report()]}) == []


def test_missing_position_age_can_use_report_age_but_missing_both_has_no_known_observation_time():
    item = report()
    del item["seen_pos"]
    record, = adsb.wdgwars_records({"now": NOW, "aircraft": [item]})
    assert record["first_seen"] == "2026-11-18T11:06:38"
    del item["seen"]
    assert adsb.wdgwars_records({"now": NOW, "aircraft": [item]}) == []


def test_optional_unknown_values_follow_official_zero_defaults_and_case_deduplicates():
    first = changed(hex="A1B2C3", alt_baro="ground", gs=None, track=float("nan"), flight=None)
    record, = adsb.wdgwars_records({"now": NOW, "aircraft": [None, [], first, report()]})
    assert record["icao"] == "a1b2c3"
    assert (record["callsign"], record["alt_ft"], record["speed_kt"], record["heading"]) == ("", 0, 0, 0)
