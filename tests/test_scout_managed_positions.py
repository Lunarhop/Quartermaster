"""Portable FLOW2 -> native nodes -> historical GPS -> saved WiGLE rows."""

import csv

import pytest

from quartermaster.logbook.timed_position import TimedPositions
from quartermaster.logbook.wigle import WigleWriter
from quartermaster.nodes.esp32 import AirLink, NodeLink
from quartermaster.nodes.scout_port import AgePolicy, NodePort
from tests import test_scout_poll_host
from tests.test_core import FIX, NOW
from tests.test_scout_poll_host import Device, native


shared = test_scout_poll_host.shared
POLICY = AgePolicy(rate_error_ppm=10000, allow_historical_placement=True)
LOCAL, AIR = "aabbccddeeff", "112233445566"
WIFI = b"W,9,2000,A4:2B:B0:11:22:33,-61,6,2437,3,4,4,1c,486f6d65"


class Sink:
    def __init__(self):
        self.records = []
        self.air = None

    def sightings(self, link, wifi, ble):
        self.records.extend(wifi + ble)

    def relayed(self, hub, fields, now, metadata=None):
        if self.air is None:
            self.air = AirLink(AIR, hub, self, hub.clock)
        self.air._fields([fields[2][1:], *fields[3:]], now, metadata)

    def closed(self, link):
        pass


def buffered_record(shared, relay=False, radius=30):
    device = Device(shared)
    port = NodePort(device.client(), POLICY)
    sink = Sink()
    link = NodeLink("/dev/ttyRFU0", port, sink, device.clock)
    link.hello, link.ready = {"id": LOCAL}, True
    link.transport, link.additive = "scout-gpio-poll-v2", True
    device.clock.now += 4
    observed = device.clock() - 2
    body = b"R," + AIR.encode() + b",@" + WIFI if relay else WIFI
    assert device.enqueue(native(body, b"@"), uncertainty_ms=radius)
    device.clock.now += 2  # Deliberately queue it while the receiver moves.
    link.pump()
    (sink.air or link)._flush()
    assert len(sink.records) == 1
    return device, port, sink.records[0], observed


def moving_history():
    history = TimedPositions()
    for tenth in range(151):
        elapsed = tenth / 10
        history.observe(dict(FIX, longitude=FIX["longitude"] + elapsed * .0001, utc=None, age_seconds=0),
                        100 + elapsed, NOW + elapsed)
    return history


@pytest.mark.parametrize("relay", [False, True])
def test_bounded_local_and_synthetic_timed_relay_save_historical_coordinates(shared, tmp_path, relay):
    # A timed relay is synthetic future-capability coverage. Current legacy
    # relay firmware marks its radius unknown and is tested separately below.
    device, port, record, observed = buffered_record(shared, relay)
    history = moving_history()
    assert not record["position_unknown"]
    assert record["transport_source"] == (AIR if relay else LOCAL)
    assert record["transport_hub"] == LOCAL
    bounds = record["observation_oldest_monotonic"], record["observation_latest_monotonic"]
    when, fix = history.place(record, device.clock())
    assert fix is not None and when == pytest.approx(NOW + observed - 100, abs=.1)
    assert fix["longitude"] == pytest.approx(FIX["longitude"] + (observed - 100) * .0001, abs=.000011)
    arrival_lon = FIX["longitude"] + (device.clock() - 100) * .0001
    assert abs(fix["longitude"] - arrival_lon) > .0003
    device.clock.now += 3
    assert history.place(record, device.clock()) == (when, fix)
    assert bounds == (record["observation_oldest_monotonic"], record["observation_latest_monotonic"])
    output = tmp_path / "drive.wigle.csv"
    writer = WigleWriter(output)
    assert writer.write("WIFI", {"mac": record["bssid"], "name": record["ssid"], "channel": record["channel"]},
                        record["rssi"], fix, when)
    writer.close()
    with output.open(newline="") as stream:
        next(stream)
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1 and float(rows[0]["CurrentLongitude"]) == pytest.approx(fix["longitude"], abs=1e-7)
    port.close()


@pytest.mark.parametrize("relay,radius", [(False, 0xffffffff), (True, 0xffffffff), (False, 600)])
def test_unknown_or_excessive_source_timing_never_acquires_arrival_gps(shared, relay, radius):
    device, port, record, _ = buffered_record(shared, relay, radius)
    assert record["position_unknown"]
    assert moving_history().place(record, device.clock()) == (None, None)
    assert "observation_oldest_monotonic" not in record
    port.close()
