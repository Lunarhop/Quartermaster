"""Offline Python/C++ interoperability and terminal-failure regression tests."""

from dataclasses import replace
import ctypes
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import threading

import pytest

from quartermaster.nodes.scout_poll import (Busy, Cancelled, Client, ClockSample, Exchange, Frame, Kind, MAX_OPAQUE, ProtocolError,
                       TransportError, crc16, serialization_interval, validate_command)


CORE = Path(__file__).resolve().parents[1] / "firmware/quartermaster-node/main/scout_flow"
SESSION = 0x12345678


def native(body, marker=b"#"):
    checksum = 0
    for value in body:
        checksum ^= value
    return marker + body + b"*%02X\n" % checksum


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Result(ctypes.Structure):
    _fields_ = [("emit", ctypes.c_bool), ("release_tx", ctypes.c_bool),
                ("wire", ctypes.c_ubyte * 31), ("length", ctypes.c_size_t)]


@pytest.fixture(scope="session")
def shared(tmp_path_factory):
    compiler = shutil.which("g++")
    if compiler is None:
        pytest.skip("Portable C++ compiler is required for the cross-language fixture")
    path = tmp_path_factory.mktemp("scout-native") / "libscout_poll.so"
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-O2",
                    *(str(CORE / name) for name in ("compact.cpp", "wire.cpp", "engine.cpp", "scout_poll_v2.cpp")),
                    "-o", str(path)], check=True)
    return path


def load_core(path):
    lib = ctypes.CDLL(str(path))
    lib.qm_sp2_init.argtypes, lib.qm_sp2_init.restype = [], Result
    lib.qm_sp2_feed.argtypes, lib.qm_sp2_feed.restype = [ctypes.c_ubyte, ctypes.c_uint32], Result
    lib.qm_sp2_tick.argtypes, lib.qm_sp2_tick.restype = [ctypes.c_uint32], Result
    lib.qm_sp2_active.argtypes, lib.qm_sp2_active.restype = [], ctypes.c_bool
    lib.qm_sp2_generation.argtypes, lib.qm_sp2_generation.restype = [], ctypes.c_uint32
    lib.qm_sp2_capacity.argtypes, lib.qm_sp2_capacity.restype = [ctypes.c_bool], ctypes.c_size_t
    lib.qm_sp2_queued.argtypes, lib.qm_sp2_queued.restype = [], ctypes.c_size_t
    lib.qm_sp2_enqueue.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
                                 ctypes.c_bool, ctypes.c_uint32, ctypes.c_uint32]
    lib.qm_sp2_enqueue.restype = ctypes.c_int
    lib.qm_sp2_take_command.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    lib.qm_sp2_take_command.restype = ctypes.c_bool
    # Existing managed-port fixtures use these test-only aliases. Production
    # binds FLOW2 explicitly and never aliases the frozen v1 bench core.
    lib.qm_sp_init, lib.qm_sp_active = lib.qm_sp2_init, lib.qm_sp2_active
    lib.qm_sp_queued = lib.qm_sp2_queued
    return lib


class Device:
    """Only the portable core, byte-fed through its C ABI. No device handles."""

    def __init__(self, lib, chunk=31, uptime=5000):
        # Distinct library inode models a new MCU runtime without exposing a
        # production reset that could reuse session generations with old queues.
        self._library_directory = tempfile.TemporaryDirectory(prefix="scout-core-")
        path = Path(self._library_directory.name) / "libscout.so"
        shutil.copyfile(lib, path)
        self.lib, self.chunk, self.base = load_core(path), chunk, uptime
        self.clock = Clock()
        self.pending = b""
        self.writes = []
        self.responses = []
        self.change_reply = lambda frame: frame.encode()
        self.change_request = lambda frame: frame.encode()
        self.lib.qm_sp2_init()

    @property
    def uptime(self):
        return (self.base + round((self.clock.now - 100) * 1000)) & 0xffffffff

    def write(self, wire, timeout):
        assert len(wire) == 24 and timeout > 0 and not self.pending
        self.writes.append(wire)
        original = Frame.decode(wire)
        wire = self.change_request(original)
        self.clock.now += .002
        for index, value in enumerate(wire):
            result = self.lib.qm_sp2_feed(value, self.uptime)
            if index < len(wire) - 1:
                assert not result.emit
            if result.emit:
                assert result.length == 31 and not result.release_tx
                frame = Frame.decode(bytes(result.wire))
                self.responses.append(frame)
                self.pending = self.change_reply(frame)
        return 24

    def read(self, maximum, timeout):
        assert maximum <= 32 and timeout >= 0
        if timeout:
            self.clock.now += .001
        amount = min(maximum, self.chunk)
        result, self.pending = self.pending[:amount], self.pending[amount:]
        return result

    def enqueue(self, line, uptime=None, *, control=False, generation=None, uncertainty_ms=0xffffffff):
        generation = self.lib.qm_sp2_generation() if generation is None else generation
        return self.lib.qm_sp2_enqueue(line, len(line), self.uptime if uptime is None else uptime,
                                      self.uptime, control, generation, uncertainty_ms) == 0

    def command(self):
        result, length = ctypes.create_string_buffer(240), ctypes.c_size_t()
        if not self.lib.qm_sp2_take_command(result, 240, ctypes.byref(length)):
            return None
        return result.raw[:length.value]

    def client(self):
        result = Client(Exchange(self.write, self.read, self.clock), SESSION)
        result.open()
        return result


@pytest.mark.parametrize("reason,version,result", [(0, 0, None), (0, 1, 0), (4, 1, 4), (255, 1, 255)])
def test_reset_evidence_uses_only_tagged_open_reply(shared, reason, version, result):
    device = Device(shared)
    device.change_reply = lambda f: replace(f, payload=f.payload[:9] + bytes([reason, version])).encode() \
        if f.kind == Kind.OPENED else f.encode()
    client = device.client()
    assert client.status_details()["reset_reason"] == result
    client.close()


@pytest.mark.parametrize("extra", [b"\x09\x00", b"\x04\x02", b"\x01\x01\x01"])
def test_invalid_open_metadata_aborts_before_next_request(shared, extra):
    device = Device(shared)
    device.change_reply = lambda f: replace(f, payload=f.payload[:9] + extra).encode()
    with pytest.raises(ProtocolError):
        device.client()
    assert len(device.writes) == 1


def test_codec_golden_vector_and_canonical_tail():
    frame = Frame(Kind.DATA, SESSION, 65535, 12, bytes(range(21)))
    assert frame.encode().hex() == "2478563412ffff0c000102030405060708090a0b0c0d0e0f101112131403a8"
    assert Frame.decode(frame.encode()) == frame
    assert crc16(b"123456789") == 0x29b1
    for index in range(31):
        damaged = bytearray(frame.encode())
        damaged[index] ^= 1
        with pytest.raises(ProtocolError):
            Frame.decode(bytes(damaged))
    # A decoder that ignores base64's unused final bits sees identical raw bytes.
    request = Frame(Kind.POLL, SESSION, 65535, 12)
    assert request.encode() == b"~I3hWNBL__wwAAAAAAAB7nA\n"
    with pytest.raises(ProtocolError):
        Frame.decode(request.encode()[:-2] + b"B\n")


@pytest.mark.parametrize("chunk", [1, 2, 3, 5, 7, 23, 31])
def test_cpp_all_record_lengths_empty_and_exact_native_line_preservation(shared, chunk):
    device = Device(shared, chunk)
    client = device.client()
    assert client.read_record() is None
    for size in range(9, MAX_OPAQUE + 1):
        opaque = native(b"L,1," + b"x" * (size - 9), b"@")
        assert device.enqueue(opaque)
        record = client.read_record()
        assert record.opaque == opaque and record.sequence == size - 8
        assert record.position_unknown and record.serialization_age_at_receipt is not None
        assert record.first_request_at <= record.last_fragment_at <= record.acknowledged_at
        assert record.first_request_at <= record.first_reply_at <= record.last_fragment_at
        assert record.native_uncertainty_ms == 0xffffffff
        assert all(reply.roundtrip_seconds > 0 for reply in record.transactions)
        assert device.lib.qm_sp_queued() == 0
    for line in (native(b"W,6,14,A4:2B:B0:11:22:33,-55,36,5180,3,4,4,1c,54657374", b"@"),
                 native(b"B,7,12,11:22:33:44:55:66,1,-60,00,004c,", b"@"),
                 native(b"R,aabbccddeeff,@W,9,1740,A4:2B:B0:11:22:33,-61,6,2437,3,4,4,1c,486f6d65", b"@")):
        assert device.enqueue(line)
        received = client.read_record().opaque
        assert received == line
        if line.startswith(b"@R,"):
            assert received.split(b",")[1] == b"aabbccddeeff"
    client.close()
    assert not client.active and not device.lib.qm_sp_active()
    assert all(len(wire) == 24 for wire in device.writes)


@pytest.mark.parametrize("body", [b"HELLO", b"PLAN,1,US,2,1,30,80,110,0", b"START", b"STOP", b"USB",
                                  b"HUB,6," + b"0" * 32, b"PAIR,0", b"ADMIT,aabbccddeeff",
                                  b"FORGET,aabbccddeeff", b"TO,aabbccddeeff,HELLO",
                                  b"TO,aabbccddeeff,PLAN,1,US,2,1,30,80,110,0"])
def test_cpp_commands_ack_each_fragment_and_deliver_exactly_once(shared, body):
    device = Device(shared, chunk=3)
    client = device.client()
    line = native(body)
    replies = client.send_command(line)
    assert all(reply.frame.kind == Kind.COMMAND_ACK for reply in replies[:-1])
    assert replies[-1].frame.kind == Kind.COMMAND_ACCEPTED
    assert device.command() == line and device.command() is None
    assert client.command_sequence == 2


def test_cpp_maximum_command_bound(shared):
    device = Device(shared)
    client = device.client()
    line = native(b"PLAN," + b"1" * (240 - 5 - 5))
    assert len(line) == 240
    client.send_command(line)
    assert device.command() == line


@pytest.mark.parametrize("body", [b"BOOTLOADER", b"REBOOT", b"LED,none", b"IDENT,1", b"AIR", b"UNPAIR",
                                  b"STATUS", b"UNKNOWN", b"TO,aabbccddeeff,REBOOT",
                                  b"TO,aabbccddeeff,LED,none", b"TO,aabbccddeeff,IDENT,1"])
def test_disallowed_commands_are_rejected_before_any_io(body):
    with pytest.raises(ProtocolError):
        validate_command(native(body))


@pytest.mark.parametrize("line", [b"#HELLO*00\n", b"#HELLO*42\r\n", b"#HELLO*42\n#STOP*18\n", b"",
                                  b"#HELLO,\x80*00\n", b"#HELLO,\x00*00\n"])
def test_noncanonical_native_commands_are_rejected(line):
    with pytest.raises(ProtocolError):
        validate_command(line)


@pytest.mark.parametrize("fault", ["session", "sequence", "fragment", "kind", "crc", "extra", "empty", "padding"])
def test_cpp_corrupt_reply_aborts_without_a_retry(shared, fault):
    device = Device(shared)
    client = device.client()
    assert device.enqueue(native(b"L,1,x", b"@"))

    def change(frame):
        if fault == "session":
            return replace(frame, session=frame.session + 1).encode()
        if fault == "sequence":
            return replace(frame, sequence=frame.sequence + 1).encode()
        if fault == "fragment":
            return replace(frame, fragment=frame.fragment + 1).encode()
        if fault == "kind":
            return replace(frame, kind=Kind.STATS).encode()
        if fault == "crc":
            return frame.encode()[:10] + b"!" + frame.encode()[11:]
        if fault == "extra":
            return frame.encode() + b"x"
        if fault == "empty":
            return b""
        if frame.kind == Kind.DATA and frame.fragment == 1:
            return replace(frame, payload=frame.payload[:-1] + b"\x01").encode()
        return frame.encode()

    device.change_reply = change
    with pytest.raises((TransportError, ProtocolError)):
        client.read_record()
    writes = len(device.writes)
    with pytest.raises(TransportError):
        client.read_record()
    assert len(device.writes) == writes and not client.active and client.io.failed
    assert device.lib.qm_sp_queued() == 1


def test_cpp_whole_record_crc_prevents_delivery_after_frame_valid_corruption(shared):
    device = Device(shared)
    client = device.client()
    line = native(b"W,6,14,A4:2B:B0:11:22:33,-55,36,5180,3,4,4,1c,54657374", b"@")
    assert device.enqueue(line)
    # Change a compact RSSI byte while recomputing physical CRC. The native line
    # remains valid, but the complete-record ACK CRC no longer matches the MCU.
    device.change_reply = lambda frame: replace(frame, payload=frame.payload[:8] + b"\xc0" + frame.payload[9:]).encode() \
        if frame.kind == Kind.DATA and frame.fragment == 1 else frame.encode()
    with pytest.raises(TransportError):
        client.read_record()
    assert device.lib.qm_sp_queued() == 1
    assert Frame.decode(device.writes[-1]).kind == Kind.ACK


def test_cpp_whole_command_crc_blocks_corrupt_command_dispatch(shared):
    device = Device(shared)
    client = device.client()
    device.change_request = lambda frame: replace(frame, payload=b"x" + frame.payload[1:]).encode() \
        if frame.kind == Kind.COMMAND and frame.fragment == 1 else frame.encode()
    with pytest.raises(TransportError):
        client.send_command(native(b"HELLO"))
    assert device.command() is None and client.io.failed


@pytest.mark.parametrize("fault", ["short_write", "late_read", "empty_read", "clock_backwards"])
def test_injected_io_failure_is_terminal_and_never_sends_cleanup_or_retry(fault):
    clock = Clock()
    writes = []

    def write(wire, timeout):
        writes.append(wire)
        return 23 if fault == "short_write" else 24

    def read(maximum, timeout):
        if timeout == 0:
            return b""
        clock.now += 1 if fault == "late_read" else -1 if fault == "clock_backwards" else 0
        return b"" if fault == "empty_read" else Frame(Kind.OPENED, SESSION, payload=struct.pack("<IHBBB", 1, 240, 2, 16, 4)).encode()

    client = Client(Exchange(write, read, clock), SESSION)
    with pytest.raises((TransportError, ProtocolError)):
        client.open()
    for action in (client.open, client.close, client.read_record):
        with pytest.raises(TransportError):
            action()
    assert len(writes) == 1 and client.io.failed


def test_nested_exchange_cannot_write_a_second_outstanding_request():
    clock, writes = Clock(), []
    transport = None

    def write(wire, timeout):
        writes.append(wire)
        with pytest.raises(Busy):
            transport.transact(Frame(Kind.CLOCK, SESSION), {Kind.TIME})
        return 24

    transport = Exchange(write, lambda n, t: Frame(Kind.OPENED, SESSION).encode() if t else b"", clock)
    assert transport.transact(Frame(Kind.OPEN, SESSION), {Kind.OPENED}).frame.kind == Kind.OPENED
    assert len(writes) == 1 and not transport.failed


def test_slow_host_guard_runs_before_each_wire_budget_and_never_between_reply_reads():
    clock, events = Clock(), []
    response = Frame(Kind.OPENED, SESSION).encode()
    pending = b""

    def guard():
        assert not pending
        events.append("guard")
        clock.now += .6

    def write(wire, timeout):
        nonlocal pending
        events.append("write")
        assert timeout == pytest.approx(.5)
        clock.now += .1
        pending = response
        return 24

    def read(maximum, timeout):
        nonlocal pending
        events.append("read" if timeout else "surplus")
        if not timeout:
            assert not pending
            return b""
        clock.now += .1
        chunk, pending = pending[:16], pending[16:]
        return chunk

    transport = Exchange(write, read, clock, before_transaction=guard)
    for _ in range(2):
        before = clock.now
        reply = transport.transact(Frame(Kind.OPEN, SESSION), {Kind.OPENED})
        assert reply.sent_at == pytest.approx(before + .6)
        assert reply.roundtrip_seconds == pytest.approx(.3)
    assert events == ["guard", "write", "read", "read", "surplus"] * 2
    assert not transport.failed


@pytest.mark.parametrize("stage", ["write", "reply read", "surplus check"])
def test_slow_io_after_slow_guard_remains_terminal_with_bounded_diagnostics(stage):
    clock, writes, guards = Clock(), [], []

    def guard():
        guards.append(1)
        clock.now += .6

    def write(wire, timeout):
        writes.append(wire)
        assert timeout == pytest.approx(.5)
        clock.now += .51 if stage == "write" else .01
        return 24

    def read(maximum, timeout):
        clock.now += .51 if (stage == "reply read" and timeout) or (stage == "surplus check" and not timeout) else .01
        return Frame(Kind.OPENED, SESSION).encode() if timeout else b""

    transport = Exchange(write, read, clock, before_transaction=guard)
    with pytest.raises(TransportError) as error:
        transport.transact(Frame(Kind.OPEN, SESSION), {Kind.OPENED})
    assert "Transaction expired during " + stage in str(error.value)
    assert ("0/31" if stage == "write" else "31/31") in str(error.value)
    assert len(str(error.value)) < 100 and transport.failed
    with pytest.raises(TransportError, match="Transport aborted"):
        transport.transact(Frame(Kind.CLOSE, SESSION), set(), no_reply=True)
    assert len(writes) == len(guards) == 1


def test_failing_host_guard_sends_nothing_and_remains_terminal():
    clock, writes = Clock(), []
    def guard():
        raise OSError("Synthetic host guard refusal")
    transport = Exchange(lambda *args: writes.append(args), lambda *args: b"", clock,
                         before_transaction=guard)
    with pytest.raises(OSError, match="host guard refusal"):
        transport.transact(Frame(Kind.OPEN, SESSION), {Kind.OPENED})
    with pytest.raises(TransportError, match="Transport aborted"):
        transport.transact(Frame(Kind.CLOSE, SESSION), set(), no_reply=True)
    assert transport.failed and writes == []


def test_cpp_clock_wrap_and_nominal_age_bounds_do_not_become_observation_utc(shared):
    device = Device(shared, uptime=0xfffffff0)
    client = device.client()
    assert device.enqueue(native(b"L,1,opaque", b"@"))
    uptime = device.uptime
    device.clock.now += .1
    record = client.read_record()
    assert record.serialized_uptime_ms == uptime and record.clock.device_uptime_ms < uptime
    low, high = record.serialization_age_at_receipt
    assert 0 <= low <= high and high >= .1
    assert record.position_unknown and not hasattr(record, "observation_utc")
    assert serialization_interval(5000, ClockSample(4000, 1, 2, 0, 0)) is None


def test_cpp_queue_overflow_and_session_replay_are_explicit(shared):
    device = Device(shared)
    client = device.client()
    line = native(b"L,1,x", b"@")
    assert all(device.enqueue(line) for _ in range(12))
    assert all(device.enqueue(line, control=True) for _ in range(4))
    assert not device.enqueue(line)
    assert client.status() == (1, 16, 0)
    details = client.status_details()
    assert details["capacity_refusals"] == 1 and details["queued"] == 16 and details["abandoned"] == 0
    assert details["counter_scope"] == "device_runtime"
    client.close()
    other = Client(Exchange(device.write, device.read, device.clock), SESSION)
    with pytest.raises(TransportError):
        other.open()
    assert other.io.failed and not device.lib.qm_sp_active()


def test_cpp_compact_wifi_ble_and_relay_preserve_every_byte_and_uncertainty(shared):
    device = Device(shared)
    client = device.client()
    for relay in (False, True):
        for size in range(33):
            text = bytes(range(size)).hex().encode()
            for body in (b"W,4294967295,1234,02:AA:BB:CC:DD:FF,-128,149,5745,3,4,4,ffffffff," + text,
                         b"B,4294967295,1234,02:AA:BB:CC:DD:FF,1,-66,ffffffff,ffff," + text):
                line = native(b"R,123456abcdef,@" + body if relay else body, b"@")
                assert device.enqueue(line, uncertainty_ms=73)
                record = client.read_record()
                assert record.opaque == line and record.native_uncertainty_ms == 73
                first = record.transactions[0].frame
                assert first.payload[14] == ((1 if body.startswith(b"W") else 2) | (0x80 if relay else 0))
    assert not any(Frame.decode(wire).kind == Kind.CLOCK for wire in device.writes)


def test_cpp_ack_prefetch_keeps_original_first_frame_clock_interval(shared):
    device = Device(shared)
    client = device.client()
    lines = [native(b"W,%d,1,02:11:22:33:44:55,-55,36,5180,3,4,4,1,74657374" % i, b"@") for i in (1, 2)]
    assert all(device.enqueue(line, uncertainty_ms=50) for line in lines)
    first = client.read_record()
    next_start = first.transactions[-1]
    assert next_start.frame.kind == Kind.DATA
    device.clock.now += .7
    second = client.read_record()
    assert second.opaque == lines[1]
    assert second.first_request_at == next_start.sent_at
    assert second.first_reply_at == second.clock.received_at == next_start.received_at
    assert second.first_served_uptime_ms == second.clock.device_uptime_ms
    assert second.serialization_age_at_receipt[0] >= .69
    assert second.clock.received_at < second.last_fragment_at < second.acknowledged_at


def test_cpp_clean_cancel_allows_only_silent_close_after_consumed_frame(shared):
    device = Device(shared)
    client = device.client()
    assert device.enqueue(native(b"L,1," + b"x" * 231, b"@"))

    class CancelAfterFirst:
        calls = 0

        def is_set(self):
            self.calls += 1
            return self.calls >= 2

    with pytest.raises(Cancelled):
        client.read_record(cancel=CancelAfterFirst())
    assert client.active and not client.io.failed
    count = len(device.writes)
    with pytest.raises(Cancelled):
        client.read_record()
    assert len(device.writes) == count
    client.close()
    assert Frame.decode(device.writes[-1]).kind == Kind.CLOSE
    assert not client.active and not device.lib.qm_sp_active()


def test_cpp_partial_reply_cannot_be_reclassified_as_clean_cancellation(shared):
    device = Device(shared, chunk=4)
    client = device.client()
    assert device.enqueue(native(b"L,1,example", b"@"))
    cancel = threading.Event()

    def damaged(frame):
        cancel.set()
        return frame.encode()[:-1]

    device.change_reply = damaged
    with pytest.raises(TransportError):
        client.read_record(cancel=cancel)
    count = len(device.writes)
    assert client.io.failed
    with pytest.raises(TransportError):
        client.close()
    assert len(device.writes) == count


def test_cpp_old_producer_generation_cannot_enter_reopened_session(shared):
    device = Device(shared)
    client = device.client()
    generation = device.lib.qm_sp2_generation()
    client.close()
    replacement = Client(Exchange(device.write, device.read, device.clock), SESSION + 1)
    replacement.open()
    assert device.lib.qm_sp2_generation() > generation
    assert not device.enqueue(native(b"L,1,old", b"@"), generation=generation)
    assert replacement.read_record() is None


def test_cpp_control_priority_waits_for_inflight_record_and_keeps_transport_sequence(shared):
    device = Device(shared)
    client = device.client()
    lines = [native(b"L,%d," % seq + b"x" * 100, b"@") for seq in (1, 2)]
    control = native(b"A,3,STOP,ok,", b"@")
    assert device.enqueue(lines[0])
    inserted = False

    def enqueue_control(frame):
        nonlocal inserted
        if frame.kind == Kind.DATA and frame.fragment == 0 and not inserted:
            inserted = True
            assert device.enqueue(lines[1]) and device.enqueue(control, control=True)
        return frame.encode()

    device.change_reply = enqueue_control
    received = [client.read_record() for _ in range(3)]
    assert [record.opaque for record in received] == [lines[0], control, lines[1]]
    assert [record.sequence for record in received] == [1, 2, 3]
    # Native3-before2 is preserved, not silently renumbered. Only the trusted
    # managed FLOW2 route may account for this through its bounded reorder model.


def test_cpp_empty_clock_before_opened_epoch_is_rejected(shared):
    device = Device(shared)
    client = device.client()
    device.change_reply = lambda frame: replace(frame, payload=struct.pack("<I", 1) + frame.payload[4:]).encode()
    with pytest.raises(ProtocolError):
        client.read_record()
    assert client.io.failed


def test_cpp_control_flood_reserves_data_slot_and_yields_after_four_controls(shared):
    device = Device(shared)
    client = device.client()
    control = native(b"A,1,HELLO,ok,", b"@")
    data = native(b"W,2,1,02:11:22:33:44:55,-55,36,5180,3,4,4,1,74657374", b"@")
    assert all(device.enqueue(control, control=True) for _ in range(15))
    assert not device.enqueue(control, control=True)
    assert device.enqueue(data)
    for _ in range(4):
        assert client.read_record().opaque == control
        assert device.enqueue(control, control=True)
    assert client.read_record().opaque == data
