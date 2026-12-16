"""Synthetic tests only; no serial devices are opened."""

from dataclasses import FrozenInstanceError, asdict

import pytest

from quartermaster.nodes import scout_status as scout


PONG = b"PONG scoutCapFw=1.1.0\r\n"
IDENT = (b"PINGEQUA|brand=PINGEQUA|device=scout-cap|product=Scout Cap|hw=ESP32-C5HF4-4MB"
         b"|hwRev=V1.7|fw=1.1.0|mac=02:00:00:00:00:01|url=https://example.invalid"
         b"|support=https://support.invalid\r\n")
INFO = (b"=== Info ===\r\nbrand: PINGEQUA\nproduct: Scout Cap\ndeviceId: scout-cap\n"
        b"hardware: ESP32-C5HF4-4MB (V1.7)\ndeviceMac: 02:00:00:00:00:01\n"
        b"buildDate: ignored\nuptimeMs: 12345\nfreeHeap: 24680\nflashUrl: https://example.invalid\n"
        b"supportUrl: https://support.invalid\nscoutCapFw: 1.1.0\nscSchema: 1\nuartTxMode: QUIET_HIZ\n"
        b"unrelated: private field that must not be retained\n")


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Port:
    def __init__(self, replies=None, fragment=256, tick=0.05):
        self.clock = Clock()
        self.replies = dict(zip((b"PING\n", b"IDENT\n", b"INFO\n"), (PONG, IDENT, INFO)))
        self.replies.update(replies or {})
        self.fragment = fragment
        self.tick = tick
        self.pending = bytearray()
        self.writes = []
        self.reads = 0

    def write(self, value):
        self.writes.append(value)
        self.pending.extend(self.replies[value])
        return len(value)

    def read(self, size):
        assert size <= 256
        self.reads += 1
        self.clock.now += self.tick if self.pending or not self.tick else max(self.tick, 0.05)
        take = min(size, self.fragment)
        chunk = bytes(self.pending[:take])
        del self.pending[:take]
        return chunk


def check(port, **kwargs):
    return scout.identify(port, clock=port.clock, **kwargs)


def test_exact_published_format_retains_only_safe_fields():
    port = Port()
    result = check(port)
    assert asdict(result) == dict(version="1.1.0", hardware="ESP32-C5HF4-4MB", revision="V1.7",
                                  uart="QUIET_HIZ", uptime_ms=12345, free_heap=24680)
    assert port.writes == [b"PING\n", b"IDENT\n", b"INFO\n"]
    assert "02:00" not in repr(result) and "https" not in repr(result) and "private" not in repr(result)
    with pytest.raises(FrozenInstanceError):
        result.version = "changed"


@pytest.mark.parametrize("fragment", [1, 3, 7, 64, 255])
def test_fragmented_lines_and_unrelated_boot_output(fragment):
    port = Port({b"PING\n": b"boot message\n\xffunrelated\r\n" + PONG,
                 b"IDENT\n": b"noise\n" + IDENT}, fragment=fragment, tick=0.0001)
    assert check(port).version == "1.1.0"


def test_optional_info_timeout_returns_verified_identity():
    port = Port({b"INFO\n": b""})
    assert check(port) == scout.Status("1.1.0", "ESP32-C5HF4-4MB", "V1.7")


def test_product_page_short_hardware_label_keeps_brand_device_and_version_checks():
    short = b"PINGEQUA|brand=PINGEQUA|device=scout-cap|hw=ESP32-C5-4MB|fw=1.1.0\n"
    assert check(Port({b"IDENT\n": short})).hardware == "ESP32-C5-4MB"
    for missing in (b"|brand=PINGEQUA", b"|device=scout-cap", b"|fw=1.1.0"):
        with pytest.raises(scout.IdentificationError):
            check(Port({b"IDENT\n": short.replace(missing, b"")}))


def test_revision_is_optional_but_cannot_change_when_reported():
    port = Port({b"IDENT\n": IDENT.replace(b"|hwRev=V1.7", b""), b"INFO\n": b""})
    assert check(port).revision == ""


def test_optional_revision_can_be_supplied_by_info():
    port = Port({b"IDENT\n": IDENT.replace(b"|hwRev=V1.7", b"")})
    assert check(port).revision == "V1.7"


@pytest.mark.parametrize("reply", [b"", b"PONG\n", b"PONG scoutCapFw=bad\n", b"PONG scoutCapFw=1.1.0\x1b\n"])
def test_ping_must_positively_identify_version_before_ident(reply):
    port = Port({b"PING\n": reply})
    with pytest.raises(ValueError, match="Could not verify"):
        check(port)
    assert port.writes == [b"PING\n"]


@pytest.mark.parametrize("old,new", [(b"brand=PINGEQUA", b"brand=other"),
                                      (b"device=scout-cap", b"device=other"),
                                      (b"product=Scout Cap", b"product=Scout Pro"),
                                      (b"hw=ESP32-C5HF4-4MB", b"hw=ESP32-C3"),
                                      (b"fw=1.1.0", b"fw=1.1.1"),
                                      (b"|fw=1.1.0", b""),
                                      (b"hwRev=V1.7", b"hwRev=invalid revision")])
def test_ident_requires_matching_product_hardware_and_version(old, new):
    port = Port({b"IDENT\n": IDENT.replace(old, new)})
    with pytest.raises(ValueError):
        check(port)
    assert port.writes == [b"PING\n", b"IDENT\n"]


@pytest.mark.parametrize("extra", [b"|fw=1.1.0", b"|brand=PINGEQUA", b"|hw"])
def test_duplicate_or_malformed_identity_fields_are_rejected(extra):
    port = Port({b"IDENT\n": IDENT.rstrip(b"\r\n") + extra + b"\n"})
    with pytest.raises(ValueError):
        check(port)


@pytest.mark.parametrize("extra", [PONG.replace(b"1.1.0", b"1.1.1"), IDENT.replace(b"V1.7", b"V1.8")])
def test_conflicting_identity_after_valid_reply_is_rejected(extra):
    port = Port({b"IDENT\n": IDENT + extra})
    with pytest.raises(ValueError):
        check(port)


@pytest.mark.parametrize("old,new", [(b"brand: PINGEQUA", b"brand: other"),
                                      (b"deviceId: scout-cap", b"deviceId: other"),
                                      (b"product: Scout Cap", b"product: other"),
                                      (b"hardware: ESP32-C5HF4-4MB (V1.7)", b"hardware: ESP32-C3 (V1.7)"),
                                      (b"(V1.7)", b"(V1.8)"),
                                      (b"scoutCapFw: 1.1.0", b"scoutCapFw: 1.1.1"),
                                      (b"QUIET_HIZ", b"unknown"),
                                      (b"uptimeMs: 12345", b"uptimeMs: -1"),
                                      (b"freeHeap: 24680", b"freeHeap: 4294967296"),
                                      (b"freeHeap: 24680", b"freeHeap: 1.5")])
def test_info_rejects_identity_conflicts_and_invalid_health(old, new):
    with pytest.raises(ValueError):
        check(Port({b"INFO\n": INFO.replace(old, new)}))


def test_active_uart_is_reported_without_sending_a_control_command():
    port = Port({b"INFO\n": INFO.replace(b"QUIET_HIZ", b"ACTIVE")})
    assert check(port).uart == "ACTIVE"
    assert port.writes == [b"PING\n", b"IDENT\n", b"INFO\n"]


def test_health_fields_without_info_marker_are_ignored():
    port = Port({b"INFO\n": b"uptimeMs: 12\nfreeHeap: 34\nuartTxMode: ACTIVE\n"})
    assert check(port).uptime_ms is None


@pytest.mark.parametrize("reply", [b"x" * 1025, b"x" * 1025 + b"\n", b"x\n" * 9000])
def test_input_bounds(reply):
    port = Port({b"PING\n": reply}, tick=0)
    with pytest.raises(ValueError):
        check(port)
    assert port.reads <= scout._MAX_READS


def test_silent_port_has_finite_deadline():
    port = Port({b"PING\n": b""})
    with pytest.raises(ValueError):
        check(port)
    assert port.clock.now <= 1.05
    assert port.reads <= 21


def test_stalled_clock_has_finite_read_budget():
    port = Port({b"PING\n": b""}, tick=0)
    with pytest.raises(ValueError):
        check(port)
    assert port.reads == scout._MAX_READS


def test_cancelled_before_start_sends_nothing():
    port = Port()
    with pytest.raises(ValueError):
        check(port, cancelled=lambda: True)
    assert not port.writes and not port.reads


def test_cancelled_during_read_stops_before_next_command():
    port = Port()
    with pytest.raises(ValueError):
        check(port, cancelled=lambda: port.reads > 0)
    assert port.writes == [b"PING\n"]


def test_partial_write_is_not_retried():
    port = Port()
    original = port.write
    port.write = lambda value: original(value) - 1
    with pytest.raises(ValueError):
        check(port)
    assert port.writes == [b"PING\n"] and not port.reads


@pytest.mark.parametrize("operation", ["read", "write"])
def test_io_errors_never_disclose_response_or_path(operation):
    port = Port()

    def broken(*args):
        raise OSError("private-device-path and private-response")

    setattr(port, operation, broken)
    with pytest.raises(scout.IdentificationError) as error:
        check(port)
    assert str(error.value) == scout._ERROR
    assert error.value.__suppress_context__
    assert "private" not in str(error.value)


def test_truncated_optional_info_is_not_silently_accepted():
    with pytest.raises(ValueError):
        check(Port({b"INFO\n": b"=== Info ===\nuartTxMode: QUIET_"}))


def test_boot_identity_does_not_replace_required_ident_response():
    port = Port({b"PING\n": IDENT + PONG, b"IDENT\n": b""})
    with pytest.raises(ValueError):
        check(port)
    assert port.writes == [b"PING\n", b"IDENT\n"]
