"""Buffered observations use historical GPS, with explicit timing uncertainty."""

import math

import pytest

from quartermaster.logbook.timed_position import TimedPositions, OLDEST, LATEST, timed
from tests.test_core import FIX, NOW


def observation(oldest=101.8, latest=102.2, **extra):
    return {OLDEST: oldest, LATEST: latest, "observation_uncertainty_ms": (latest - oldest) * 1000, **extra}


def history():
    result = TimedPositions()
    for second in range(11):
        result.observe(dict(FIX, longitude=FIX["longitude"] + second * .001, age_seconds=0, utc=None),
                       100 + second, NOW + second)
    return result


def test_buffered_record_uses_original_fix_and_inflates_accuracy():
    when, fix = history().place(observation(), 110)
    assert when == pytest.approx(NOW + 2)
    assert fix["longitude"] == pytest.approx(FIX["longitude"] + .002)
    assert fix["accuracy"] > 100
    assert FIX.get("accuracy") is None


def test_air_node_adds_range_uncertainty_without_moving_receiver():
    positions = history()
    _, local = positions.place(observation(), 110)
    _, remote = positions.place(observation(air=True), 110)
    assert remote["longitude"] == local["longitude"]
    assert remote["accuracy"] == pytest.approx(local["accuracy"] + 50)


def test_absolute_time_stays_correct_while_alert_waits_in_queue():
    positions = history()
    assert positions.place(observation(), 106) == positions.place(observation(), 115)
    assert positions.place(observation(), 150) == (None, None)


@pytest.mark.parametrize("change", [
    {OLDEST: None}, {LATEST: math.nan}, {LATEST: math.inf}, {OLDEST: True},
    {"observation_uncertainty_ms": -1}, {"observation_uncertainty_ms": 50},
    {"observation_uncertainty_ms": 1001}, {OLDEST: 103}, {LATEST: 111},
    {"position_unknown": True},
])
def test_bad_intervals_never_fall_back_to_arrival_fix(change):
    assert history().place(observation(**change), 110) == (None, None)


def test_gps_gap_or_uncovered_interval_is_not_placed():
    positions = TimedPositions()
    positions.observe(dict(FIX, utc=None), 100, NOW)
    positions.observe(dict(FIX, utc=None), 110, NOW + 10)
    assert positions.place(observation(104.9, 105.1), 110) == (None, None)


def test_snapshot_age_names_fix_time_not_arrival_time():
    positions = TimedPositions()
    positions.observe(dict(FIX, age_seconds=3, utc=None), 103, NOW + 3)
    when, fix = positions.place(observation(100, 100), 105)
    assert when == NOW and fix["longitude"] == FIX["longitude"]


def test_utc_step_invalidates_old_history():
    positions = history()
    positions.observe(dict(FIX, age_seconds=0, utc=None), 111, NOW + 600)
    assert positions.place(observation(), 112) == (None, None)


@pytest.mark.parametrize("extra", [{"latitude": "bad"}, {"longitude": math.nan},
                                  {"latitude": 91}, {"age_seconds": "bad"},
                                  {"age_seconds": math.inf}, {"age_seconds": -1}])
def test_invalid_fix_does_not_pollute_history(extra):
    positions = TimedPositions()
    positions.observe(dict(FIX, **extra), 100, NOW)
    assert positions.place(observation(100, 100), 100) == (None, None)


def test_missing_accuracy_remains_usable_but_invalid_accuracy_is_rejected():
    positions = TimedPositions()
    fix = dict(FIX, utc=None)
    fix.pop("hdop", None)
    positions.observe(fix, 100, NOW)
    assert positions.place(observation(100, 100), 100)[1] is not None
    positions.clear()
    positions.observe(dict(fix, accuracy=math.nan), 100, NOW)
    assert positions.place(observation(100, 100), 100) == (None, None)


def test_only_explicit_time_metadata_uses_new_path():
    assert not timed({"lag": 1, "air": True})
    assert timed({OLDEST: 100})
    assert timed({"observation_uncertainty_ms": None})


def test_clear_prevents_previous_drive_position_reuse():
    positions = history()
    positions.clear()
    assert positions.place(observation(), 110) == (None, None)
