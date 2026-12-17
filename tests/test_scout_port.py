"""Age uncertainty, relay identity and injected serial-like lifecycle checks."""

from dataclasses import replace
import threading

import pytest

from quartermaster.nodes.scout_port import AgePolicy, NodePort, Unplaceable, native_fields, translate
from quartermaster.nodes.scout_poll import ClockSample, Frame, Kind, Record
from tests import test_scout_poll_host
from tests.test_scout_poll_host import Device, native

shared = test_scout_poll_host.shared


BENCH = AgePolicy(rate_error_ppm=10000)
WIFI = b"W,9,100,A4:2B:B0:11:22:33,-61,6,2437,3,4,4,1c,486f6d65"
BLE = b"B,7,100,11:22:33:44:55:66,1,-60,00,004c,"


def fixture(body=WIFI):
    line = native(body, b"@")
    anchor = ClockSample(1000, 100, 100.01, 0, 0)
    sample = ClockSample(1800, 100.799, 100.809, 0, 0)
    record = Record(line, 1, 1500, 100.799, 100.995, 100.998, (), sample, None, None,
                    first_served_uptime_ms=1800, first_reply_at=100.809, native_uncertainty_ms=0)
    return record, anchor, 101.010


@pytest.mark.parametrize("body", [WIFI, BLE, b"R,aabbccddeeff,@" + WIFI, b"R,aabbccddeeff,@" + BLE])
def test_direct_and_relayed_ages_keep_every_other_field_and_outer_xor(body):
    record, anchor, now = fixture(body)
    converted = translate(record, now, anchor, BENCH)
    before, kind, offset, source = native_fields(record.opaque)
    after, after_kind, after_offset, after_source = native_fields(converted.line)
    index = offset + 2
    assert kind == after_kind and offset == after_offset and source == after_source
    assert before[:index] + before[index + 1:] == after[:index] + after[index + 1:]
    assert converted.native_age_ms == 100
    assert converted.observation_age_lower_ms <= 610 <= converted.observation_age_upper_ms
    assert int(after[index]) == converted.observation_age_upper_ms
    assert converted.uncertainty_ms > 0 and converted.position_unknown
    assert converted.source_node_id == ("aabbccddeeff" if offset else None)


def test_no_default_rate_assumption_can_make_an_observation_placeable():
    record, anchor, now = fixture()
    with pytest.raises(Unplaceable, match="explicit device clock"):
        translate(record, now, anchor)
    with pytest.raises(Unplaceable, match="explicit device clock"):
        translate(record, now, anchor, AgePolicy())


@pytest.mark.parametrize("fault", ["no_anchor", "stale_sample", "long_rtt", "clock_reboot", "future_stamp",
                                  "pre_session", "inconsistent_rate", "age_too_old", "uncertain", "nan", "timeline"])
def test_uncertain_reset_or_stale_observations_are_rejected(fault):
    record, anchor, now = fixture()
    policy = BENCH
    if fault == "no_anchor":
        anchor = None
    elif fault == "stale_sample":
        now += 1.1
    elif fault == "long_rtt":
        record = replace(record, clock=replace(record.clock, received_at=101.6), first_reply_at=101.6,
                         last_fragment_at=101.6, acknowledged_at=101.6)
        now = 101.61
    elif fault == "clock_reboot":
        record = replace(record, clock=replace(record.clock, device_uptime_ms=10), first_served_uptime_ms=10)
    elif fault == "future_stamp":
        record = replace(record, serialized_uptime_ms=2001)
    elif fault == "pre_session":
        record = replace(record, serialized_uptime_ms=999)
    elif fault == "inconsistent_rate":
        record = replace(record, clock=replace(record.clock, device_uptime_ms=2500), first_served_uptime_ms=2500)
    elif fault == "age_too_old":
        record = replace(record, opaque=native(WIFI.replace(b",100,", b",14999,"), b"@"))
    elif fault == "uncertain":
        policy = replace(BENCH, max_uncertainty_ms=1)
    elif fault == "nan":
        now = float("nan")
    else:
        record = replace(record, acknowledged_at=102)
    with pytest.raises(Unplaceable):
        translate(record, now, anchor, policy)


def test_uptime_wrap_is_accepted_only_with_matching_host_epoch():
    record, anchor, now = fixture()
    anchor = replace(anchor, device_uptime_ms=0xffffff00)
    record = replace(record, serialized_uptime_ms=(0xffffff00 + 500) & 0xffffffff,
                     clock=replace(record.clock, device_uptime_ms=(0xffffff00 + 800) & 0xffffffff),
                     first_served_uptime_ms=(0xffffff00 + 800) & 0xffffffff)
    result = translate(record, now, anchor, BENCH)
    assert result.observation_age_lower_ms <= 610 <= result.observation_age_upper_ms
    # A reset that happens to cross zero is rejected if its tick delta disagrees
    # with the host epoch. A true reset also loses the C++ session (tested below).
    record = replace(record, clock=replace(record.clock, device_uptime_ms=3), first_served_uptime_ms=3)
    with pytest.raises(Unplaceable):
        translate(record, now, anchor, BENCH)


@pytest.mark.parametrize("line", [b"@W,1,20,a,b*00\n", b"@W,1,20\n@W,2,20*00\n",
                                  native(b"R,bad,@" + WIFI, b"@"),
                                  native(WIFI.replace(b",100,", b",-1,"), b"@"),
                                  native(WIFI.replace(b",100,", b",00100,"), b"@"),
                                  native(WIFI.replace(b",100,", b",4294967296,"), b"@"),
                                  native(b"R,aabbccddeeff,@R,112233445566,@" + WIFI, b"@")])
def test_bad_xor_framing_age_or_nested_relay_is_not_rewritten(line):
    record, anchor, now = fixture()
    with pytest.raises(Unplaceable):
        translate(replace(record, opaque=line), now, anchor, BENCH)


def test_non_observation_identity_ack_and_status_lines_remain_byte_exact():
    for body in (b"I,1,aabbccddeeff,112233445566,efuse6", b"H,1,aabbccddeeff,1.3,1,4,0,scout-c5,wifi5,US,1,idle",
                 b"A,1,HELLO,ok,", b"S,2,1000,1,1200,4,0,0,1,20000,run",
                 b"R,aabbccddeeff,@A,1,PLAN,ok,2"):
        record, _, now = fixture(body)
        result = translate(record, now)
        assert result.line == record.opaque and result.native_age_ms is None


@pytest.mark.parametrize("body", [WIFI, BLE, b"R,aabbccddeeff,@" + WIFI, b"R,aabbccddeeff,@" + BLE])
def test_cpp_port_keeps_relay_identity_and_refreshes_age_at_whole_line_delivery(shared, body):
    device = Device(shared, chunk=3)
    client = device.client()
    port = NodePort(client, BENCH)
    assert device.enqueue(native(body, b"@"))
    assert port.in_waiting == 0
    assert port.read(1) == b"", "do not emit an age field before the whole line has read credit"
    initial = port.in_waiting
    device.clock.now += .2
    # in_waiting is a local preview, with no physical I/O or lost bytes.
    before = len(device.writes)
    size = port.in_waiting
    assert size >= initial and len(device.writes) == before
    line = port.read(size)
    fields, _, offset, source = native_fields(line)
    metadata = port.metadata[-1]
    assert int(fields[offset + 2]) == metadata.observation_age_upper_ms >= 300
    assert metadata.source_node_id == source and metadata.position_unknown
    assert port.in_waiting == 0 and port.received == 1
    assert port.read(240) == b"" and port.empty_polls == 1
    port.close()
    assert port.closed and not device.lib.qm_sp_active()


def test_cpp_port_defaults_to_rejecting_observations_but_can_exchange_identity(shared):
    device = Device(shared)
    client = device.client()
    port = NodePort(client)
    assert port.write(native(b"HELLO")) == len(native(b"HELLO"))
    assert device.command() == native(b"HELLO")
    assert device.enqueue(native(WIFI, b"@"))
    assert port.read(240) == b"" and port.rejected == 1
    hello = native(b"H,1,aabbccddeeff,1.3,1,4,0,scout-c5,wifi5,US,1,idle", b"@")
    assert device.enqueue(hello)
    assert port.read(240) == hello and port.received == 1
    port.close()


def test_cpp_port_rejects_stale_pending_record_without_another_poll(shared):
    device = Device(shared)
    port = NodePort(device.client(), BENCH)
    assert device.enqueue(native(WIFI, b"@"))
    assert port.read(1) == b"" and port.in_waiting
    before = len(device.writes)
    device.clock.now += 2
    assert port.in_waiting == 0 and port.rejected == 1
    assert len(device.writes) == before
    port.close()


def test_cpp_port_rejects_old_queued_observations_even_with_a_fresh_clock(shared):
    device = Device(shared)
    port = NodePort(device.client(), BENCH)
    assert device.enqueue(native(WIFI, b"@"))
    device.clock.now += 16
    assert port.read(240) == b"" and port.rejected == 1 and "stale" in port.last_rejection
    port.close()


def test_cpp_reboot_cannot_reuse_the_previous_host_session(shared):
    device = Device(shared)
    port = NodePort(device.client(), BENCH)
    device.lib.qm_sp_init()
    with pytest.raises(OSError):
        port.read(240)
    before = len(device.writes)
    port.close()
    assert port.read(240) == b"" and len(device.writes) == before and port.closed


def test_cpp_stop_during_fragment_read_fences_output_and_does_not_retry(shared):
    device = Device(shared)
    client = device.client()
    port = NodePort(client, BENCH)
    assert device.enqueue(native(WIFI, b"@"))
    entered, release = threading.Event(), threading.Event()
    normal_read = client.io.read

    def delayed(maximum, timeout):
        if timeout and not entered.is_set():
            entered.set()
            assert release.wait(3)
        return normal_read(maximum, timeout)

    client.io.read = delayed
    results = []

    def read():
        try:
            results.append(port.read(240))
        except OSError:
            results.append(b"")

    worker = threading.Thread(target=read)
    worker.start()
    assert entered.wait(3)
    before = len(device.writes)
    port.close()
    release.set()
    worker.join(3)
    assert not worker.is_alive() and results == [b""] and port.closed
    assert len(device.writes) == before + 1 and not port.metadata
    assert Frame.decode(device.writes[-1]).kind == Kind.CLOSE
