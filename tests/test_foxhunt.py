"""Fox hunt: the heat levels, the smoothing, the radios it listens with, its sound and its screen."""

import struct

import pytest

from quartermaster.alerts import fox_sound
from quartermaster.modes import foxhunt
from quartermaster.radio import helper_client
from quartermaster.system import ownership
from quartermaster.ui import fox_screen, recon_screens, screens
from tests.fakes import ADAPTERS, FIX, Clock, Fox, Gps, QuietFleet, QuietFox
from tests.test_deepscan import FakeClient, beacon, header, radiotap
from tests.test_ui import make_app, press, screen_text

AP = "B4:1E:52:3A:10:07"
DEVICE = {"transport": "wifi", "address": AP, "name": "Flock-3A1007", "category": "flock", "channel": 6,
          "frequency": 2437, "rssi": -74, "label": "Flock camera"}
TAG = {"transport": "ble", "address": "D1:22:33:44:55:66", "address_type": 1, "name": "", "rssi": -69}


def test_the_levels_climb_at_each_step_and_drop_back_only_three_db_under_it():
    steps = foxhunt.STEPS["wifi"]
    assert steps == (-76.0, -68.0, -60.0, -52.0, -44.0, -36.0)
    assert [foxhunt.level_for(v, steps) for v in (-95, -72, -64, -56, -48, -40, -30)] == [0, 1, 2, 3, 4, 5, 6]
    assert foxhunt.level_for(-54.9, steps, 4) == 4 and foxhunt.level_for(-55.1, steps, 4) == 3
    assert foxhunt.level_for(-62.9, steps, 3) == 3 and foxhunt.level_for(-63.1, steps, 3) == 2
    assert foxhunt.level_for(-52, steps, 3) == 4
    assert foxhunt.LEVELS == ("VERY COLD", "COLD", "WARM", "WARMER", "HOT", "VERY HOT", "HOLY MOLY!")
    assert foxhunt.within(-56, 3, steps, foxhunt.SPAN["wifi"]) == pytest.approx(0.5)
    assert foxhunt.within(-200, 0, steps, foxhunt.SPAN["wifi"]) == 0.0


def test_every_level_is_eight_db_and_the_top_one_begins_a_meter_away():
    for kind in ("wifi", "ble"):
        steps = foxhunt.STEPS[kind]
        assert steps[-1] == foxhunt.REFERENCE[kind]
        assert {round(b - a, 6) for a, b in zip(steps, steps[1:])} == {8.0}
    # The same room as an access point is not the top two levels any more: 3 m off is HOT, 6 m WARMER.
    wifi = foxhunt.STEPS["wifi"]
    assert foxhunt.level_for(-36 - 27 * 0.477, wifi) == 4 and foxhunt.level_for(-36 - 27 * 0.778, wifi) == 3


def test_bluetooth_levels_sit_lower_and_follow_a_beacons_own_power():
    assert foxhunt.STEPS["ble"][-1] < foxhunt.STEPS["wifi"][-1]
    assert foxhunt.calibration(DEVICE) is None and foxhunt.calibration(TAG) is None
    assert foxhunt.target_of(TAG)["offset"] == 0.0 and not foxhunt.target_of(TAG)["calibrated"]
    tag = dict(TAG, beacon={"measured_power": -59})
    assert foxhunt.calibration(tag) == -11.0
    assert foxhunt.target_of(tag)["offset"] == -11.0 and foxhunt.target_of(tag)["calibrated"]
    assert foxhunt.calibration(dict(TAG, beacon={"measured_power": -20})) == foxhunt.MOST_OFFSET
    assert foxhunt.calibration(dict(TAG, beacon={"measured_power": 99})) is None
    assert foxhunt.calibration(dict(TAG, tx_power=-4)) == pytest.approx(3.0)
    tracker = foxhunt.Tracker("ble", -11.0, calibrated=True)
    assert tracker.steps[-1] == -59.0 and tracker.snapshot()["calibrated"]


def test_recon_leaves_the_power_an_advertisement_says_out_so_levels_stay_as_before(tmp_path):
    app = make_app(tmp_path)
    press(app, "R", "SPACE")
    app.recon.observe("ble", {"address": TAG["address"], "address_type": 1, "rssi": -69, "name": "", "uuids": [],
                              "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {},
                              "tx_power": 4})
    device = next(d for d in app.recon.devices.values() if d["address"] == TAG["address"])
    assert "tx_power" not in device and not foxhunt.target_of(device)["calibrated"]
    app.shutdown()


def test_readings_are_smoothed_by_median_then_moving_average():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for rssi in (-70, -70, -70, -20, -70, -70):
        clock.advance(0.1)
        tracker.add(rssi, "monitor")
    reading = tracker.snapshot()
    assert reading["state"] == foxhunt.LIVE and reading["smoothed"] == pytest.approx(-70)
    assert reading["peak"] == pytest.approx(-70) and reading["raw"] == -70
    for _ in range(45):
        clock.advance(0.1)
        tracker.add(-45, "monitor")
    reading = tracker.snapshot()
    assert reading["level"] == 4 and reading["smoothed"] > -46 and reading["trend"] == 0
    assert len(reading["history"]) == 51 and reading["rate"] > 5
    for step in range(20):
        clock.advance(0.1)
        tracker.add(-45 - step, "monitor")
    assert tracker.snapshot()["trend"] == -1


def test_the_radio_that_hears_most_steers_and_another_takes_over_when_it_goes_quiet():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for i in range(20):
        clock.advance(0.1)
        tracker.add(-60, "monitor")
        if i % 10 == 0:
            tracker.add(-75, "built-in")
    assert tracker.lead == "monitor" and tracker.snapshot()["smoothed"] == pytest.approx(-60)
    clock.advance(3.0)
    tracker.add(-75, "built-in")
    # The new lead carries on from where the meter stood, so nothing jumps, and settles on its own readings.
    assert tracker.lead == "built-in" and -75 < tracker.snapshot()["smoothed"] < -60
    assert tracker.snapshot()["level"] == 2
    for _ in range(8):
        clock.advance(1.0)
        tracker.add(-75, "built-in")
    assert tracker.snapshot()["smoothed"] == pytest.approx(-75, abs=0.5) and tracker.snapshot()["level"] == 1
    names = [s["name"] for s in tracker.snapshot()["sources"]]
    assert names[0] == "built-in" and set(names) == {"monitor", "built-in"}


def test_a_quiet_device_coasts_then_is_lost_and_starts_afresh():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("ble", clock=clock)
    assert tracker.snapshot()["state"] == foxhunt.LISTENING
    for _ in range(6):
        clock.advance(0.2)
        tracker.add(-60, "Built-in Bluetooth")
    clock.advance(3.0)
    assert tracker.snapshot()["state"] == foxhunt.COASTING and tracker.snapshot()["level"] == 4
    assert tracker.heat()[0] is False
    clock.advance(3.0)
    reading = tracker.snapshot()
    assert reading["state"] == foxhunt.LOST and reading["level"] is None and reading["age"] == pytest.approx(6.0)
    tracker.add(-80, "Built-in Bluetooth")
    assert tracker.snapshot()["smoothed"] == -80 and tracker.snapshot()["state"] == foxhunt.LIVE


def test_a_radio_that_scans_every_few_seconds_gets_longer_windows():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for _ in range(5):
        clock.advance(4.0)
        tracker.add(-66, "Built-in Wi-Fi")
    clock.advance(8.0)
    assert tracker.snapshot()["state"] == foxhunt.LIVE
    clock.advance(5.0)
    assert tracker.snapshot()["state"] == foxhunt.COASTING
    clock.advance(4.0)
    assert tracker.snapshot()["state"] == foxhunt.LOST


def test_old_or_impossible_readings_are_left_out_and_the_peak_keeps_where_it_was_heard():
    clock = Clock(100.0)
    gps = Gps(FIX)
    tracker = foxhunt.Tracker("wifi", clock=clock, gps=gps)
    assert not tracker.add(-60, "scan", when=80.0)
    assert not tracker.add(None, "scan") and not tracker.add(-200, "scan") and not tracker.add(40, "scan")
    # What a driver reports when it has no reading is not a device right here.
    assert not tracker.add(0, "scan") and not tracker.add(-5, "scan") and not tracker.add(True, "scan")
    assert tracker.snapshot()["state"] == foxhunt.LISTENING
    assert tracker.add(-55, "scan")
    assert tracker.snapshot()["peak_fix"] == (FIX["latitude"], FIX["longitude"])
    tracker.reset_peak()
    assert tracker.snapshot()["peak_fix"] is None and tracker.snapshot()["peak"] == -55


def test_the_beeps_come_faster_and_higher_with_the_heat():
    plans = [fox_sound.beep_plan(level) for level in range(7)]
    gaps, pitches = [g for g, _ in plans], [p for _, p in plans]
    assert gaps == sorted(gaps, reverse=True) and pitches == sorted(pitches)
    assert gaps[0] == 1.5 and gaps[-1] < 0.1 and fox_sound.beep_plan(2, 0.9)[0] < fox_sound.beep_plan(2, 0.0)[0]
    assert fox_sound.beep_plan(2, 0.9)[0] > fox_sound.beep_plan(3, 0.0)[0]


def test_the_score_is_silent_when_nothing_is_heard_and_plays_a_fanfare_at_holy_moly():
    score = fox_sound.Score()
    assert score.due(0.0) == []
    score.set(0, 0.0, True)
    assert len(score.due(0.0)) == 1 and score.due(1.0) == [] and len(score.due(1.5)) == 1
    score.set(4, 0.0, True)
    assert len(score.due(1.9)) == 1
    score.set(6, 0.5, True)
    # HOLY MOLY! has to hold a second before the fanfare: until then it beeps as the top level does.
    assert [p for p, _, _ in score.due(2.0)] == [fox_sound.HOLY_PITCHES[1] + 0.5 * fox_sound.CLOSEST_RISE]
    assert score.due(2.5) and score.due(2.9) != []
    fanfare = score.due(3.0)
    assert [p for p, _, _ in fanfare] == list(fox_sound.FLOURISH)
    assert score.due(3.2) == []
    beeps = [score.due(3.3 + i * 0.09) for i in range(1, 6)]
    pitches = [b[0][0] for b in beeps if b]
    assert len(pitches) == 5 and set(pitches) == {p + 0.5 * fox_sound.CLOSEST_RISE for p in fox_sound.HOLY_PITCHES}
    assert all(a != b for a, b in zip(pitches, pitches[1:]))
    score.set(6, 0.5, False)
    assert score.due(5.0) == []


def test_the_fanfare_plays_once_for_each_time_the_hunt_gets_there():
    def flourishes(score, start, seconds):
        heard = [score.due(start + i * 0.05) for i in range(int(seconds / 0.05))]
        return sum(1 for beeps in heard if len(beeps) == len(fox_sound.FLOURISH))
    score = fox_sound.Score()
    score.set(6, 0.2, True)
    assert flourishes(score, 0.0, 0.9) == 0                 # a reading that touches the top level and falls back
    score.set(5, 0.9, True)
    assert flourishes(score, 0.9, 1.0) == 0
    score.set(6, 0.2, True)
    assert flourishes(score, 2.0, 3.0) == 1
    score.set(5, 0.5, True)                                 # hovering at the edge does not play it again
    assert flourishes(score, 5.0, 8.0) == 0
    score.set(6, 0.2, True)
    assert flourishes(score, 13.0, 3.0) == 0
    score.set(3, 0.5, True)                                 # walked off for a while, and back
    assert flourishes(score, 16.0, 5.5) == 0
    score.set(6, 0.2, True)
    assert flourishes(score, 21.5, 3.0) == 1
    # Lost for a moment while standing on it is not a new arrival. Lost for longer, and found again, is.
    score.set(6, 0.2, False)
    assert flourishes(score, 24.5, 2.0) == 0
    score.set(6, 0.2, True)
    assert flourishes(score, 26.5, 3.0) == 0
    score.set(0, 0.0, False)
    assert flourishes(score, 29.5, 6.0) == 0
    score.set(6, 0.2, True)
    assert flourishes(score, 35.5, 3.0) == 1
    # The player was down while the top level was reached: it has to hold a second once the sound is back.
    score = fox_sound.Score()
    score.set(6, 0.2, True)
    assert flourishes(score, 0.0, 0.5) == 0
    assert flourishes(score, 6.0, 0.9) == 0 and flourishes(score, 6.9, 1.0) == 1


def test_no_single_reading_moves_a_level_and_noise_on_a_step_does_not_flap():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for _ in range(20):
        clock.advance(0.1)
        tracker.add(-58, "monitor")
    assert tracker.level == 3
    for spike in (-6, -10, -20):
        clock.advance(0.1)
        tracker.add(spike, "monitor")
        for _ in range(6):
            clock.advance(0.1)
            tracker.add(-58, "monitor")
            assert tracker.level == 3 and tracker.smoothed == pytest.approx(-58)
    # Sitting on the step to HOT with a few dB of noise: it settles on one side and stays.
    levels = set()
    for i in range(300):
        clock.advance(0.1)
        tracker.add(-52 + (2, -1, 1, -2, 0, 3, -3)[i % 7], "monitor")
        if i > 30:
            levels.add(tracker.level)
    assert len(levels) == 1
    # A real step closer still shows within about a second.
    for i in range(12):
        clock.advance(0.1)
        tracker.add(-40, "monitor")
    assert tracker.level == 5


def test_the_median_is_the_middle_and_never_the_higher_of_two():
    assert foxhunt._median([-70, -50]) == -60 and foxhunt._median([-70, -60, -50]) == -60
    assert foxhunt._median([-50, -90, -70, -60]) == -65 and foxhunt.RING % 2 == 1


def test_a_usb_adapter_is_read_on_the_built_in_radios_scale():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    tracker.radio("USB monitor", foxhunt.USB_GAIN, learn=True)
    for _ in range(30):
        clock.advance(0.1)
        tracker.add(-40, "USB monitor")
    reading = tracker.snapshot()
    assert reading["smoothed"] == pytest.approx(-48) and reading["level"] == 4
    assert reading["sources"][0]["gain"] == foxhunt.USB_GAIN
    # The built-in radio hears it too, 17 dB quieter: the difference is learned, and the meter follows smoothly.
    for i in range(800):
        clock.advance(0.1)
        tracker.add(-40, "USB monitor")
        if i % 10 == 0:
            tracker.add(-57, "Built-in Wi-Fi")
    reading = tracker.snapshot()
    assert tracker.lead == "USB monitor" and reading["sources"][0]["gain"] == pytest.approx(-17, abs=0.5)
    assert reading["smoothed"] == pytest.approx(-57, abs=0.5) and reading["level"] == 3
    # The built-in radio alone never changes its own scale.
    assert next(s for s in reading["sources"] if s["name"] == "Built-in Wi-Fi")["gain"] == 0.0


def test_the_top_level_stays_near_the_strongest_signal_heard_until_r():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("ble", clock=clock)

    def hear(rssi, count=30):
        for _ in range(count):
            clock.advance(0.2)
            tracker.add(rssi, "Built-in Bluetooth")
        return tracker.snapshot()
    assert hear(-46)["level"] == foxhunt.HOLY and tracker.lift == 0.0
    # A device far louder than usual, passed close: HOLY MOLY! now means back near that spot.
    reading = hear(-30, 150)
    assert reading["lift"] == pytest.approx(10.0, abs=0.2) and reading["steps"][-1] == pytest.approx(-38, abs=0.2)
    assert reading["level"] == foxhunt.HOLY and reading["within"] > 0.6
    assert hear(-46)["level"] == 5 and hear(-54)["level"] == 4
    lifted = tracker.lift
    hear(-35)
    assert tracker.lift == lifted                           # it only ever rises
    tracker.reset_peak()
    assert tracker.lift == 0.0 and tracker.steps == foxhunt.STEPS["ble"]
    assert hear(-46)["level"] == foxhunt.HOLY


def test_a_hand_trim_stays_on_top_of_the_scales_own_rise():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)

    def hear(rssi, count=60):
        for _ in range(count):
            clock.advance(0.1)
            tracker.add(rssi, "monitor")
    hear(-20)
    assert tracker.lift == pytest.approx(8.0, abs=0.1) and tracker.steps[-1] == pytest.approx(-28.0, abs=0.1)
    assert tracker.nudge(1) == 4.0 and tracker.steps[-1] == pytest.approx(-32.0, abs=0.1)
    hear(-19)                                               # a new strongest signal does not take the trim back
    assert tracker.lift == pytest.approx(9.0, abs=0.1) and tracker.steps[-1] == pytest.approx(-31.0, abs=0.1)
    assert tracker.snapshot()["trim"] == 4.0
    # A key press shows at once: the level is the one the signal is in on the moved scale.
    hear(-45)
    assert tracker.level == 4
    tracker.nudge(1)
    tracker.nudge(1)
    tracker.nudge(1)
    assert tracker.level == 5 and tracker.steps[-2] == pytest.approx(-51.0, abs=0.1)


def test_noise_never_raises_the_scale_out_of_reach_of_the_device():
    import random
    rng = random.Random(3)
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("ble", clock=clock)
    top = held = 0
    for i in range(1200):                                   # ten minutes a hand away from a noisy Bluetooth tag
        clock.advance(0.5)
        tracker.add(round(-35 + rng.gauss(0, 6)), "Built-in Bluetooth")
        if i > 40:
            held += 1
            top += tracker.level == foxhunt.HOLY
    assert top / held > 0.95 and tracker.steps[-1] < -37


def test_a_lone_strong_reading_does_not_raise_the_scale():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for rssi in [-50] * 20 + [-10] * 3 + [-50] * 20:
        clock.advance(0.1)
        tracker.add(rssi, "monitor")
    assert tracker.lift == 0.0 and tracker.steps == foxhunt.STEPS["wifi"]


def test_a_radio_that_hears_it_far_more_often_takes_the_lead_from_a_slow_scan():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    tracker.radio("USB monitor", foxhunt.USB_GAIN, learn=True)
    for i in range(200):
        clock.advance(0.1)
        if i % 30 == 0:
            tracker.add(-56, "Built-in Wi-Fi")
        if i >= 70:                                         # the monitor starts late, as after a retry
            tracker.add(-48, "USB monitor")
        if i == 69:
            assert tracker.lead == "Built-in Wi-Fi" and tracker.level == 3
        if i == 85:
            assert tracker.lead == "USB monitor"
    # The meter carried on from where it was: the two agree, so the level never moved.
    assert tracker.level == 3 and tracker.smoothed == pytest.approx(-56, abs=0.5)
    # Two radios that hear it about as often do not swap.
    tracker = foxhunt.Tracker("ble", clock=clock)
    for i in range(100):
        clock.advance(0.1)
        tracker.add(-60, "hci0")
        if i % 2:
            tracker.add(-60, "hci1")
    assert tracker.lead == "hci0"


def test_a_walk_toward_the_device_is_not_taken_for_a_louder_adapter():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    tracker.radio("USB monitor", foxhunt.USB_GAIN, learn=True)
    for i in range(300):                                    # 30 dB closer in half a minute, the scan every 3 s
        clock.advance(0.1)
        true = -80 + i * 0.1
        tracker.add(round(true + 8), "USB monitor")
        if i % 30 == 0:
            tracker.add(round(true), "Built-in Wi-Fi")
    gain = next(s for s in tracker.snapshot()["sources"] if s["name"] == "USB monitor")["gain"]
    assert gain == pytest.approx(foxhunt.USB_GAIN, abs=1.0)
    assert tracker.smoothed == pytest.approx(-50, abs=2.5)
    # However wrong the built-in radio reads, the difference stays within bounds.
    for i in range(3000):
        clock.advance(0.1)
        tracker.add(-30, "USB monitor")
        if i % 10 == 0:
            tracker.add(-90, "Built-in Wi-Fi")
    gain = next(s for s in tracker.snapshot()["sources"] if s["name"] == "USB monitor")["gain"]
    assert gain == pytest.approx(foxhunt.USB_GAIN - foxhunt.GAIN_ROOM)


def test_another_radio_that_still_hears_it_takes_over_and_the_device_is_not_lost():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for i in range(1, 256):                                 # a monitor ten times a second, a scan every 6 s
        clock.advance(0.1)
        tracker.add(-40, "monitor")
        if i % 60 == 10:
            tracker.add(-42, "scan")
    assert tracker.lead == "monitor" and tracker.level == 5
    for _ in range(11):                                     # the monitor goes quiet; the scan heard it a moment ago
        clock.advance(0.5)
        live, level, _ = tracker.heat()
        reading = tracker.snapshot()
        assert live and level == 5 and reading["state"] == foxhunt.LIVE
    assert tracker.lead == "scan"
    tracker.add(-42, "scan")
    assert tracker.level == 5 and tracker.smoothed == pytest.approx(-41, abs=1.5)


def test_a_slow_radios_first_readings_settle_together_and_it_follows_within_a_few():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for rssi in (-60, -60, -40):                            # a scan every 6 s, the third one odd
        clock.advance(5.5)
        assert tracker.snapshot()["state"] != foxhunt.LOST
        clock.advance(0.5)
        tracker.add(rssi, "scan")
    assert tracker.level == 3 and tracker.smoothed == pytest.approx(-60)
    for _ in range(4):
        clock.advance(6.0)
        tracker.add(-60, "scan")
    assert tracker.level == 3
    # A walk right up to it shows at HOLY MOLY! within three scans, however many levels that is.
    for _ in range(3):
        clock.advance(3.0)
        tracker.add(-27, "scan")
    assert tracker.level == foxhunt.HOLY


def test_a_radio_that_set_the_strongest_signal_keeps_it_when_another_ones_difference_is_learned():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    tracker.radio("USB monitor", foxhunt.USB_GAIN, learn=True)
    for _ in range(8):
        clock.advance(3.0)
        tracker.add(-30, "Built-in Wi-Fi")
    assert tracker.best == pytest.approx(-30) and tracker.lift == 0.0
    for i in range(1200):                                   # the adapter joins and reads just as the built-in one
        clock.advance(0.1)
        tracker.add(-60, "USB monitor")
        if i % 30 == 0:
            tracker.add(-60, "Built-in Wi-Fi")
    assert tracker.lead == "USB monitor" and tracker.best == pytest.approx(-30) and tracker.lift == 0.0


def test_a_monitor_heard_once_a_second_takes_the_lead_back_from_a_scan():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    for i in range(400):
        clock.advance(0.1)
        if i % 30 == 0:
            tracker.add(-50, "scan")
        if i % 10 == 5 and not 100 <= i < 160:              # one long gap hands the lead to the scan
            tracker.add(-50, "monitor")
        if i == 155:
            assert tracker.lead == "scan"
    assert tracker.lead == "monitor"


def test_plus_and_minus_move_the_whole_scale_by_hand():
    clock = Clock(100.0)
    tracker = foxhunt.Tracker("wifi", clock=clock)
    assert tracker.nudge(-1) == -4.0 and tracker.steps[-1] == -32.0
    assert tracker.nudge(1) == 0.0 and tracker.steps == foxhunt.STEPS["wifi"]
    assert tracker.nudge(1) == 4.0 and tracker.steps[-1] == -40.0 and tracker.snapshot()["trim"] == 4.0
    for _ in range(20):
        tracker.nudge(1)
    assert tracker.snapshot()["trim"] == foxhunt.MOST_TRIM


def test_a_walk_reads_mid_scale_across_a_room_and_hot_only_up_close():
    import math
    import random

    def levels(kind, at_1m, meters, noise, rate, source="radio", gain=None):
        rng = random.Random(7)
        clock = Clock(100.0)
        tracker = foxhunt.Tracker(kind, clock=clock)
        if gain is not None:
            tracker.radio(source, gain, learn=True)
        seen = set()
        for i in range(int(20 * rate)):
            clock.advance(1.0 / rate)
            tracker.add(round(at_1m - 27 * math.log10(meters) + rng.gauss(0, noise)), source)
            if i > 3 * rate:
                seen.add(tracker.level)
        return seen
    # An access point heard by a USB adapter, which reads it at -28 dBm from a meter.
    # Each level is about twice as far as the one above it.
    assert levels("wifi", -28, 0.7, 3, 10, gain=foxhunt.USB_GAIN) == {6}
    assert levels("wifi", -28, 1.4, 3, 10, gain=foxhunt.USB_GAIN) == {5}
    assert levels("wifi", -28, 2.8, 3, 10, gain=foxhunt.USB_GAIN) == {4}
    assert levels("wifi", -28, 5.6, 3, 10, gain=foxhunt.USB_GAIN) == {3}
    assert max(levels("wifi", -28, 15, 3, 10, gain=foxhunt.USB_GAIN)) <= 2
    # A phone on Bluetooth, with the deep fades of its three channels.
    assert levels("ble", -50, 4, 6, 3) <= {3, 4} and max(levels("ble", -50, 8, 6, 3)) <= 3
    assert min(levels("ble", -50, 0.5, 6, 3)) >= 5


def test_the_sound_renders_raw_samples_at_its_volume():
    sound = fox_sound.FoxSound("high")
    sound.set(3, 0.0, True)
    loud = sound.render(10.0, fox_sound.CHUNK)
    assert len(loud) == 2 * round(fox_sound.RATE * fox_sound.CHUNK) and max(loud) > 0
    quiet = fox_sound.FoxSound("off")
    quiet.set(3, 0.0, True)
    assert set(quiet.render(10.0, fox_sound.CHUNK)) == {0}
    sound.set_volume("nonsense")
    assert sound.volume == "medium"


class Stream:
    def __init__(self):
        self.data, self.closed = bytearray(), False

    def write(self, chunk):
        self.data += chunk

    def flush(self):
        pass

    def close(self):
        self.closed = True


class Child:
    def __init__(self):
        self.stdin, self.ended = Stream(), False

    def poll(self):
        return 0 if self.ended else None

    def terminate(self):
        self.ended = True

    def wait(self, timeout=None):
        return 0


def test_one_aplay_plays_the_whole_hunt_and_is_closed_at_the_end(monkeypatch):
    started = []

    def popen(command, **kwargs):
        started.append((command, Child()))
        return started[-1][1]
    sound = fox_sound.FoxSound("medium", popen=popen, gain=lambda: None)
    sound.command = "/usr/bin/aplay"
    assert sound.available() and sound.start()
    sound.set(5, 0.5, True)
    import time
    time.sleep(0.4)
    sound.stop()
    assert len(started) == 1
    command, child = started[0]
    assert command[1:] == ["-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "22050", "-B", "80000"]
    assert len(child.stdin.data) > 2 * 22050 * 0.2 and child.stdin.closed and child.ended


def test_where_pipewire_plays_it_the_hunt_asks_back_what_the_slider_takes_and_falls_back_to_aplay():
    clock = Clock(50.0)
    started = []

    def popen(command, **kwargs):
        started.append((command, Child()))
        return started[-1][1]
    sound = fox_sound.FoxSound("high", popen=popen, clock=clock, gain=lambda: ("/usr/bin/pw-play", 4.63))
    sound.command = "/usr/bin/aplay"
    assert sound._open() and sound._boosted
    assert started[0][0] == ["/usr/bin/pw-play", "--playback", "--raw", "--media-role=Notification", "--rate=22050",
                             "--channels=1", "--format=s16", "--latency=40ms", "--volume=4.630", "-"]
    clock.advance(0.5)
    sound._failed(clock())                                  # it ended at once: aplay from here on, without a wait
    assert sound.failed_at is None and not sound.unheard
    assert sound._open() and not sound._boosted and started[1][0][0] == "/usr/bin/aplay"
    clock.advance(30.0)
    sound._failed(clock())
    assert sound.failed_at == clock() and sound.unheard
    # The slider moved during the hunt: the player is opened again at what it takes now, between beeps only.
    route = [("/usr/bin/pw-play", 4.63)]
    sound = fox_sound.FoxSound("high", popen=popen, clock=clock, gain=lambda: route[0])
    assert sound._open() and not sound._moved(clock())
    def moved():
        """One look at the slider: it is asked on a thread of its own, and the answer is taken on a later pass."""
        import time
        first = sound._moved(clock())
        for _ in range(200):
            if sound._probe is None or "route" in sound._probe:
                break
            time.sleep(0.005)
        return first or sound._moved(clock())
    clock.advance(fox_sound.tones.GAIN_SECONDS + 1)
    assert not moved()                                      # looked, and it had not moved
    route[0] = ("/usr/bin/pw-play", 1.0)
    assert not moved() and sound._probe is None             # not looked at again this soon
    clock.advance(fox_sound.tones.GAIN_SECONDS + 1)
    sound._voices.append([None, 0])
    assert not moved()                                      # never in the middle of a beep
    sound._voices.clear()
    assert moved()
    sound._close()
    assert sound._open() and started[-1][0][-2] == "--volume=1.000"
    # A slider that could not be read when the hunt began is read again, and the player moves to PipeWire then.
    route[0] = None
    sound = fox_sound.FoxSound("high", popen=popen, clock=clock, gain=lambda: route[0])
    sound.command = "/usr/bin/aplay"
    assert sound._open() and not sound._boosted and started[-1][0][0] == "/usr/bin/aplay"
    clock.advance(fox_sound.tones.GAIN_SECONDS + 1)
    assert not moved()
    route[0] = ("/usr/bin/pw-play", 4.63)
    clock.advance(fox_sound.tones.GAIN_SECONDS + 1)
    assert moved()
    sound._close()
    assert sound._open() and sound._boosted and started[-1][0][0] == "/usr/bin/pw-play"
    # Loud is all the speaker gives, as the alert tones are.
    assert fox_sound.VOLUMES["high"] == pytest.approx(0.95) and fox_sound.VOLUMES["off"] == 0.0
    assert fox_sound.VOLUMES["high"] > fox_sound.VOLUMES["medium"] > fox_sound.VOLUMES["low"] > 0


def hunt_with(client=None, cfg=None, adapters=ADAPTERS, device=DEVICE):
    cfg = dict({"deep_scan": True} if cfg is None else cfg)
    made = foxhunt.FoxHunt(cfg, device, Gps(FIX), adapters=lambda: [dict(a) for a in adapters],
                           connect=lambda: (client, "ready" if client else "missing", ""), fleet=QuietFleet,
                           sound=QuietFox())
    return made


def test_a_wifi_hunt_puts_one_usb_adapter_on_the_devices_channel_and_the_others_scan():
    client = FakeClient()
    hunt = hunt_with(client)
    hunt.start()
    for thread in hunt._threads[:1]:
        thread.join(5)
    assert ownership.owner() == "foxhunt"
    asked = [(cmd, args) for cmd, args in client.requests if cmd != "adapters"]
    assert asked[0] == ("monitor_start", {"iface": "wlan1"})
    assert asked[1] == ("hop_plan", {"vif": "qmmon0", "plan": [[2437, 20, foxhunt.MONITOR_DWELL]]})
    assert asked[2] == ("capture", {"vif": "qmmon0"})
    assert hunt.monitor["interface"] == "wlan1" and hunt.notes == []
    scanning = {a["interface"] for a in hunt.fleet.adapters}
    assert "wlan1" not in scanning and "wlan2" in scanning
    target = bytes.fromhex(AP.replace(":", ""))
    other = radiotap(rssi=-30) + beacon(bssid="AA:BB:CC:00:00:01")
    client.send(other)
    assert hunt.tracker.heard == 0
    client.send(radiotap(rssi=-61) + beacon(bssid=AP), radiotap(rssi=-59) + header(0x08, "AA:BB:CC:00:00:01", AP, AP),
                radiotap(rssi=-40) + header(0x08, AP, "AA:BB:CC:00:00:02", AP))
    assert target and hunt.tracker.heard == 2 and hunt.monitor["frames"] == 2
    radios = hunt.radios()
    assert radios[0][0].endswith(" monitor") and radios[0][1] == "Monitor, channel 6" and radios[0][2] is not None
    hunt.stop()
    assert ("monitor_stop", {"vif": "qmmon0"}) in client.requests and client.closed
    assert ownership.owner() is None and hunt.state == "idle"


def test_without_the_helper_every_adapter_on_the_band_scans_and_the_screen_says_how_to_get_more():
    hunt = hunt_with(None, cfg={})
    hunt.start()
    hunt._threads[0].join(5)
    assert hunt.monitor is None and hunt.notes[0] == helper_client.WORDS["missing"]
    assert {a["interface"] for a in hunt.fleet.adapters} == {a["interface"] for a in ADAPTERS}
    hunt._networks([{"bssid": AP.lower(), "rssi": -66, "lag": 0.5}, {"bssid": "AA:BB:CC:00:00:01", "rssi": -30}],
                   {"interface": "wlan0", "label": "Built-in Wi-Fi"})
    assert hunt.tracker.heard == 1 and hunt.tracker.lead == "Built-in Wi-Fi"
    hunt.stop()


def test_a_five_ghz_device_leaves_out_the_built_in_radio_and_a_scan_asks_only_its_channel():
    device = dict(DEVICE, channel=36, frequency=5180)
    hunt = hunt_with(FakeClient(fail=("monitor_start",)), cfg={"deep_scan": True, "direct_scan": True},
                     device=device)
    hunt.start()
    hunt._threads[0].join(5)
    assert hunt.monitor is None and "No spare USB adapter" in hunt.notes[0]
    scanning = {a["interface"]: a for a in hunt.fleet.adapters}
    assert "wlan0" not in scanning and scanning["wlan1"]["helper"] is hunt.client
    scanner = foxhunt.FoxScanner(scanning["wlan1"])
    scanner.freqs = [5180]
    assert scanner._helper_sweep(hunt.client)
    assert hunt.client.requests[-1] == ("scan", {"iface": "wlan1", "freqs": [5180]})
    hunt.stop()


class DBusError(Exception):
    def get_dbus_name(self):
        return "org.freedesktop.DBus.Error.UnknownObject"


class Props:
    def __init__(self, values):
        self.values = values

    def Get(self, interface, name):
        value = self.values.get(name)
        if value is None:
            raise DBusError()
        return value


class Bus:
    def __init__(self, devices):
        self.devices = devices

    def get_object(self, service, path, introspect=True):
        return path


class FakeDbus:
    class exceptions:
        DBusException = DBusError

    def __init__(self, bus):
        self.bus = bus

    def Interface(self, path, interface):
        return Props(self.bus.devices.get(path, {}))


def test_bluetooth_counts_a_reading_when_the_signal_changes_on_each_adapter():
    heard = []
    watch = foxhunt.BleWatch("d1:22:33:44:55:66", lambda rssi, source: heard.append((rssi, source)))
    device = {"RSSI": -60}
    watch.bus = Bus({"/org/bluez/hci0/dev_D1_22_33_44_55_66": device, "/org/bluez/hci1/dev_D1_22_33_44_55_66": {}})
    watch.dbus = FakeDbus(watch.bus)
    for path in ("/org/bluez/hci0", "/org/bluez/hci1"):
        watch.read(path)
    watch.read("/org/bluez/hci0")
    device["RSSI"] = -58
    watch.read("/org/bluez/hci0")
    assert heard == [(-60, "Built-in Bluetooth"), (-58, "Built-in Bluetooth")]
    assert foxhunt.BleWatch.label("/org/bluez/hci1") == "Bluetooth hci1"


def recon_with_device(app):
    app.recon.observe("wifi", {"bssid": AP, "ssid": "Flock-3A1007", "rssi": -74, "channel": 6, "frequency": 2437,
                               "security": "WPA2", "band": "2.4"})
    press(app)


def test_h_in_recon_stops_it_and_hunts_the_device_and_esc_starts_recon_again(tmp_path, drawn):
    app = make_app(tmp_path)
    clock = Clock(5000.0)
    hunts = []

    def factory(cfg, device):
        hunts.append(Fox(cfg, device, app.gps, clock))
        return hunts[-1]
    app.fox_factory = factory
    press(app, "R", "SPACE")
    recon_with_device(app)
    assert "Fox hunt" in screen_text(app, drawn)
    press(app, "H")
    assert isinstance(app.screen, fox_screen.FoxHunt) and not app.recon_running and app.fox_running
    assert ownership.owner() == "foxhunt" and hunts[0].target["frequency"] == 2437
    assert "LISTENING" in screen_text(app, drawn)
    fox = hunts[0]
    for rssi in (-88, -72, -64, -56, -48, -40, -30):
        fox.hear(rssi, 0.2, count=25)
        text = screen_text(app, drawn)
        level = foxhunt.LEVELS[foxhunt.level_for(rssi, foxhunt.STEPS["wifi"])]
        assert level in text.split("\n")
    assert "STEPS AWAY" in text and fox.tracker.snapshot()["level"] == foxhunt.HOLY
    press(app, "V")
    assert app.cfg["fox_volume"] == "high" and fox.sound.volume == "high"
    press(app, "V", "V", "V")
    assert app.cfg["fox_volume"] == "medium"
    press(app, "D")
    assert isinstance(app.screen, fox_screen.FoxRadios) and "Monitor, channel 6" in screen_text(app, drawn)
    assert "HOLY MOLY! from -36 dBm, usual for Wi-Fi." in " ".join(screen_text(app, drawn).split())
    press(app, "ESC", "R")
    assert fox.tracker.snapshot()["peak"] == fox.tracker.snapshot()["smoothed"]
    press(app, "-")
    assert fox.tracker.steps[-1] == -32.0 and app.toast_text == "Meter reads 4 dB colder"
    assert "scale -4 dB" in screen_text(app, drawn)
    press(app, "+", "=")
    assert fox.tracker.steps[-1] == -40.0 and app.toast_text == "Meter reads 4 dB hotter"
    press(app, "_")
    assert fox.tracker.steps == foxhunt.STEPS["wifi"] and app.toast_text == "Meter at its own scale"
    press(app, "ESC")
    assert fox.stopped == 1 and app.fox is None and app.recon_running
    assert isinstance(app.screen, recon_screens.Recon) and ownership.owner() == "recon"


def test_ok_in_details_hunts_and_going_home_ends_the_hunt_without_restarting_recon(tmp_path, drawn):
    app = make_app(tmp_path)
    app.fox_factory = lambda cfg, device: Fox(cfg, device, app.gps)
    press(app, "R", "SPACE")
    recon_with_device(app)
    press(app, "ENTER")
    assert "Fox hunt" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, fox_screen.FoxHunt)
    app.home()
    press(app)
    assert app.fox is None and not app.recon_running and isinstance(app.screen, screens.Home)
    assert ownership.owner() is None


def test_a_lost_random_address_says_it_may_have_changed(tmp_path, drawn):
    app = make_app(tmp_path)
    clock = Clock(5000.0)
    app.fox_factory = lambda cfg, device: Fox(cfg, device, app.gps, clock)
    app.fox = None
    press(app, "R", "SPACE")
    app.recon.observe("ble", {"address": TAG["address"], "address_type": 1, "rssi": -69, "name": "",
                              "uuids": [], "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)},
                              "service_data": {}})
    press(app)
    press(app, "H")
    app.fox.hear(-70, 0.2, "Built-in Bluetooth", count=5)
    clock.advance(30)
    text = screen_text(app, drawn)
    assert "SIGNAL LOST" in text and "If it changed address, the hunt looks for it." in text

    class Looking:
        searching, lookalikes = True, 3
    app.fox.ble = Looking()
    text = screen_text(app, drawn)
    assert "SEARCHING" in text and "3 lookalikes. Waiting" in text
    Looking.lookalikes = 0
    assert "Listening for it under a new address." in screen_text(app, drawn)
    app.fox._moved(TAG["address"], "E2:22:33:44:55:77")
    screen_text(app, drawn)
    assert app.fox.target["address"] == "E2:22:33:44:55:77" and "Still following" in app.toast_text
    press(app, "ESC")


def test_a_hunt_that_cannot_start_goes_back_to_recon(tmp_path, drawn):
    app = make_app(tmp_path)

    class Refused(Fox):
        def start(self):
            raise ownership.Busy("Stop the wardrive first")
    app.fox_factory = lambda cfg, device: Refused(cfg, device, app.gps)
    press(app, "R", "SPACE")
    recon_with_device(app)
    press(app, "H")
    assert app.fox is None and app.recon_running and "Stop the wardrive first" in screen_text(app, drawn)


def test_quit_while_hunting_says_the_hunt_stops(tmp_path, drawn):
    app = make_app(tmp_path)
    app.fox_factory = lambda cfg, device: Fox(cfg, device, app.gps)
    press(app, "R", "SPACE")
    recon_with_device(app)
    press(app, "H")
    app.ask_quit()
    assert "The fox hunt stops." in screen_text(app, drawn)
    app.shutdown()
    assert ownership.owner() is None


def test_the_hunt_sound_setting_is_kept(tmp_path):
    from quartermaster.system import config
    cfg = config.load(tmp_path / "config.json")
    assert cfg["fox_volume"] == "medium"
    cfg["fox_volume"] = "off"
    config.save(cfg, tmp_path / "config.json")
    assert config.load(tmp_path / "config.json")["fox_volume"] == "off"


def test_relayed_batches_without_the_device_are_passed_over_unread(monkeypatch):
    hunt = hunt_with(None, cfg={})
    hunt.monitor = {"vif": "qmmon0", "interface": "wlan1", "label": "MT7921AU", "frames": 0}
    monkeypatch.setattr(helper_client, "split_batch", lambda body: pytest.fail("read a batch without the device"))
    body = struct.pack("<IIId", 1, 0, 2437, 0.0) + struct.pack("<H", 10) + bytes(10)
    hunt._frames(body)


def test_holy_moly_keeps_its_own_scale_up_close_and_the_beeps_close_in():
    steps, span = foxhunt.STEPS["wifi"], foxhunt.SPAN["wifi"]
    assert foxhunt.within(-36, foxhunt.HOLY, steps, span) == 0.0
    assert foxhunt.within(-24, foxhunt.HOLY, steps, span) == pytest.approx(0.5)
    assert foxhunt.within(-10, foxhunt.HOLY, steps, span) == 1.0
    # A top level raised to stay near the strongest signal keeps the bar's own scale, so it begins part full.
    raised = tuple(step + 12 for step in steps)
    assert foxhunt.within(-24, foxhunt.HOLY, raised, span, close=-36) == pytest.approx(0.5)
    assert fox_sound.beep_plan(6, 0.0) == (0.085, 3000)
    gap, pitch = fox_sound.beep_plan(6, 1.0)
    assert gap == pytest.approx(fox_sound.CLOSEST_GAP) and pitch == 3000 + fox_sound.CLOSEST_RISE
    score = fox_sound.Score()
    score.set(6, 1.0, True)
    assert score.due(0.0)[0][0] == fox_sound.HOLY_PITCHES[0] + fox_sound.CLOSEST_RISE


def test_holy_moly_shows_how_close_on_its_bar(tmp_path, drawn):
    app = make_app(tmp_path)
    app.fox_factory = lambda cfg, device: Fox(cfg, device, app.gps)
    press(app, "R", "SPACE")
    recon_with_device(app)
    press(app, "H")
    app.fox.hear(-33, 0.2, count=25)
    assert "STEPS AWAY" in screen_text(app, drawn)
    app.fox.hear(-16, 0.2, count=40)
    assert "RIGHT HERE" in screen_text(app, drawn)
    press(app, "ESC")


def advertised(address, rssi, makers=None, kind="random", name=None):
    found = {"Address": address, "AddressType": kind, "RSSI": rssi,
             "ManufacturerData": {0x004C: bytes([0x12, 0x19]) + bytes(25)} if makers is None else makers}
    if name:
        found["Name"] = name
    return {"org.bluez.Device1": found}


def test_what_a_device_advertises_knows_it_again_under_a_new_address():
    tag = advertised("D1:22:33:44:55:66", -60)["org.bluez.Device1"]
    same = advertised("E9:00:11:22:33:44", -61)["org.bluez.Device1"]
    nearby = advertised("E9:00:11:22:33:45", -61, {0x004C: bytes([0x10, 0x05]) + bytes(5)})["org.bluez.Device1"]
    assert foxhunt.fingerprint(tag) == foxhunt.fingerprint(same) != foxhunt.fingerprint(nearby)
    assert foxhunt.fingerprint({"Address": "x", "RSSI": -50}) is None
    assert foxhunt.pick_lookalike({"A": -70}, None) == "A"
    assert foxhunt.pick_lookalike({"A": -70, "B": -50}, -68) == "A"
    assert foxhunt.pick_lookalike({"A": -70, "B": -66}, -68) is None
    assert foxhunt.pick_lookalike({"A": -90, "B": -40}, -68) is None
    assert foxhunt.pick_lookalike({}, -68) is None


def test_a_bluetooth_hunt_follows_the_device_to_its_new_address():
    clock = Clock(100.0)
    moved = []
    watch = foxhunt.BleWatch("D1:22:33:44:55:66", lambda rssi, source: None, clock=clock, follow=True,
                             moved=lambda old, new: moved.append((old, new)))
    watch._learn({"/org/bluez/hci0/dev_D1": advertised("D1:22:33:44:55:66", -60),
                  "/org/bluez/hci0/dev_E1": advertised("E1:00:00:00:00:01", -55)})
    assert watch.print is not None and "E1:00:00:00:00:01" in watch.known
    watch.last_rssi = -62
    assert not watch._wants_search()
    clock.advance(foxhunt.ROTATE_AFTER)
    assert watch._wants_search()
    air = {"/org/bluez/hci0/dev_E1": advertised("E1:00:00:00:00:01", -60),
           "/org/bluez/hci0/dev_F1": advertised("F1:00:00:00:00:02", -63),
           "/org/bluez/hci0/dev_F2": advertised("F2:00:00:00:00:03", -30, kind="public"),
           "/org/bluez/hci0/dev_F3": advertised("F3:00:00:00:00:04", -63, {0x0006: bytes(8)})}
    assert watch.search(air) is None and watch.searching
    air["/org/bluez/hci0/dev_F1"] = advertised("F1:00:00:00:00:02", -61)
    air["/org/bluez/hci0/dev_E1"] = advertised("E1:00:00:00:00:01", -58)
    assert watch.search(air) == "F1:00:00:00:00:02"
    assert watch.address == "F1:00:00:00:00:02" and not watch.searching and "D1:22:33:44:55:66" in watch.known
    assert moved == [("D1:22:33:44:55:66", "F1:00:00:00:00:02")]
    assert not watch._wants_search()


def test_a_bluetooth_hunt_waits_while_lookalikes_are_not_clear():
    watch = foxhunt.BleWatch("D1:22:33:44:55:66", lambda rssi, source: None, clock=Clock(0.0), follow=True)
    watch._learn({"/a": advertised("D1:22:33:44:55:66", -60)})
    watch.last_rssi = -62
    air = {"/b": advertised("F1:00:00:00:00:02", -63), "/c": advertised("F1:00:00:00:00:03", -60)}
    watch.search(air)
    air = {"/b": advertised("F1:00:00:00:00:02", -64), "/c": advertised("F1:00:00:00:00:03", -61)}
    assert watch.search(air) is None and watch.lookalikes == 2 and watch.address == "D1:22:33:44:55:66"


def test_the_trail_keeps_the_strongest_signal_every_few_meters_and_finds_the_hottest_spot():
    clock = Clock(10.0)
    gps = Gps(FIX)
    tracker = foxhunt.Tracker("wifi", clock=clock, gps=gps)
    for i, rssi in enumerate((-80, -75, -70, -60, -50, -51, -62)):
        gps.fix = dict(FIX, latitude=FIX["latitude"] + 0.0001 * i)
        for _ in range(8):
            clock.advance(0.1)
            tracker.add(rssi, "monitor")
        tracker.add(rssi + 1, "monitor")
    trail = tracker.snapshot()["trail"]
    assert len(trail) == 7 and trail[4][2] > trail[3][2]
    spot = tracker.hot_spot()
    assert spot[2] == max(point[2] for point in trail) and spot[3] >= 2
    assert FIX["latitude"] + 0.0004 <= spot[0] <= FIX["latitude"] + 0.0006
    tracker.reset_peak()
    assert tracker.hot_spot() is None
    assert foxhunt.hot_spot([]) is None


def test_the_map_draws_the_trail_and_says_where_the_hottest_spot_is(tmp_path, drawn):
    app = make_app(tmp_path)
    app.fox_factory = lambda cfg, device: Fox(cfg, device, app.gps)
    press(app, "R", "SPACE")
    recon_with_device(app)
    press(app, "H")
    fix = app.gps.fix
    app.gps.fix = dict(fix, valid=False)
    press(app, "M")
    assert isinstance(app.screen, fox_screen.FoxMap) and "Waiting for a GPS fix" in screen_text(app, drawn)
    for i, rssi in enumerate((-80, -70, -55, -45, -60)):
        app.gps.fix = dict(fix, latitude=fix["latitude"] + 0.0002 * i)
        app.fox.hear(rssi, 0.2, count=10)
    text = screen_text(app, drawn)
    assert "HOTTEST SPOT" in text and "m S" in text and "Trail" in text
    press(app, "R")
    assert app.fox.tracker.hot_spot() is None
    press(app, "ESC")
    assert isinstance(app.screen, fox_screen.FoxHunt)
    app.gps.fix = fix
    press(app, "ESC")


def test_a_wifi_hunt_asks_the_helper_without_deep_scan_and_scans_through_it():
    client = FakeClient()
    hunt = hunt_with(client, cfg={})
    hunt.start()
    hunt._threads[0].join(5)
    assert hunt.monitor is not None and hunt.notes == []
    assert all(a["helper"] is client for a in hunt.fleet.adapters if a.get("external"))
    hunt.stop()
    assert client.closed
