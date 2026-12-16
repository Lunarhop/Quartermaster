"""Scout GPIO status using synthetic replies and temporary sysfs trees only."""

from collections import deque
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from quartermaster.nodes import scout_gpio as scout


def snapshot():
    c = scout._cells
    nodes = {
        scout._GPIO: {"compatible": b"brcm,bcm2835-gpio\0", "phandle": c(7),
                      "gpio-controller": b"", "#gpio-cells": c(2)},
        scout._UART: {"compatible": b"raspberrypi,firmware-uart\0", "reg": c(0x7E000000, 0x100),
                      "tx-gpios": c(7, 7, 0), "rx-gpios": c(7, 22, 0),
                      "pinctrl-names": b"default\0", "pinctrl-0": c(190)},
        scout._PINS: {"phandle": c(190), "brcm,pins": c(7, 22), "brcm,function": c(1, 0),
                      "brcm,pull": c(0, 2)},
        scout._SPI: {"compatible": b"brcm,bcm2835-spi\0", "cs-gpios": c(7, 8, 1), "num-cs": c(3)},
        scout._GPIO + "/spi0_cs_pins": {"brcm,pins": c(8), "brcm,function": c(1)},
        scout._SPI + "/spidev@1": {"status": b"disabled\0"},
        "/gpio-spi-cs": {"status": b"disabled\0"},
        scout._DISPLAY: {"reg": c(0),
                         "compatible": b"cardputerzero,st7789v_lcd\0panel-mipi-dbi-m5stack\0"},
        scout._GPS: {"compatible": b"brcm,bcm2835-aux-uart\0", "reg": c(0x7E215040, 0x40)},
    }
    return scout._Snapshot(
        scout._MODEL, True, True, True, False, (1, 2, 3, 4), (240, 0), (240, 0),
        scout._DRIVER, scout._DEVICE, scout._DT + scout._UART, scout._DT + scout._DISPLAY,
        True, ("spi0.0",), 400000000, nodes,
    )


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Port:
    def __init__(self, clock, pong=scout._PONG, quiet=scout._QUIET, delay=0.0, stale=b""):
        self.clock = clock
        self.responses = {b"PING\n": pong, b"QUIET\n": quiet}
        self.delay = delay
        self.pending = deque([(0.0, stale)] if stale else [])
        self.writes, self.times = [], []
        self.closed = False
        self.received = 0
        self.write_fault = None

    def read(self, size):
        assert 0 < size <= 31
        self.clock.now += 0.02
        if not self.pending or self.pending[0][0] > self.clock.now:
            return b""
        ready, data = self.pending.popleft()
        if len(data) > size:
            self.pending.appendleft((ready, data[size:]))
        result = data[:size]
        self.received += len(result)
        return result

    def write(self, data):
        assert data in (b"PING\n", b"QUIET\n")
        self.writes.append(data)
        self.times.append(self.clock.now)
        if self.write_fault:
            value = self.write_fault(data)
            if value is not None:
                return value
        response = self.responses[data]
        for chunk in response if isinstance(response, list) else [response]:
            if chunk:
                self.pending.append((self.clock.now + self.delay, chunk))
        return len(data)

    def close(self):
        self.closed = True


class Leases:
    def __init__(self):
        self.owner, self.mark = None, None
        self.calls = []

    def port_mark(self, path):
        assert path == "/dev/ttyRFU0"
        return self.mark

    def hold_port(self, path, owner):
        assert path == "/dev/ttyRFU0"
        self.calls.append("hold")
        if self.owner is not None:
            return False
        self.owner = owner
        return True

    def let_go_port(self, path, owner):
        assert path == "/dev/ttyRFU0" and self.owner is owner
        self.calls.append("release")
        self.owner = None


class Environment:
    def __init__(self, port, clock):
        self.port, self.time = port, clock
        self.snapshots = deque([snapshot(), snapshot()])
        self.opens = self.clocks = 0
        self.clock_fault_at = 0
        self.descriptor_changed = False

    def snapshot(self):
        return self.snapshots.popleft()

    def clock(self, remaining):
        assert remaining > 0
        self.time.now += 0.05
        self.clocks += 1
        if self.clocks == self.clock_fault_at:
            raise scout.CheckError(scout._CLOCK_ERROR)

    def open(self):
        self.opens += 1
        return self.port

    def verify_open(self, port, before):
        assert port is self.port
        if self.descriptor_changed:
            raise scout.CheckError(scout._CHANGED)


class Rig:
    def __init__(self, **kwargs):
        self.clock = Clock()
        self.port = Port(self.clock, **kwargs)
        self.env = Environment(self.port, self.clock)
        self.leases = Leases()

    def check(self, cancelled=lambda: False):
        return scout._check(self.env, self.leases, self.clock, cancelled)


class ParserTests(unittest.TestCase):
    def test_valid_pong_and_both_quiet_forms_at_every_split(self):
        for quiet, data in ((False, scout._PONG), (True, scout._QUIET),
                            (True, scout._QUIET + b"\x80")):
            for split in range(len(data) + 1):
                with self.subTest(quiet=quiet, split=split, length=len(data)):
                    line = scout._Line(quiet)
                    line.feed(data[:split])
                    line.feed(data[split:])
                    self.assertTrue(line.complete)
                    self.assertEqual(line.release, data.endswith(b"\x80"))

    def test_partial_response_never_counts_as_complete(self):
        for length in range(len(scout._PONG)):
            line = scout._Line()
            line.feed(scout._PONG[:length])
            self.assertFalse(line.complete)

    def test_no_extra_bytes_versions_or_noise_are_stripped(self):
        malformed = [(False, scout._PONG + b"\x80"), (False, scout._PONG.replace(b"1.1.0", b"1.2.0")),
                     (False, b"\0" + scout._PONG), (False, scout._PONG.replace(b"\r\n", b"\n")),
                     (True, scout._QUIET + b"\x80\x80"), (True, scout._QUIET + b"x"),
                     (True, b"\x80" + scout._QUIET), (True, b"x" * 32)]
        for quiet, data in malformed:
            for split in range(len(data) + 1):
                with self.subTest(quiet=quiet, split=split, data=data):
                    line = scout._Line(quiet)
                    with self.assertRaises(scout.CheckError):
                        line.feed(data[:split])
                        line.feed(data[split:])


class GuardTests(unittest.TestCase):
    def test_valid_runtime_state_needs_no_private_boot_hash(self):
        scout._validate(snapshot())

    def test_required_properties_and_gps_remap_are_rejected(self):
        state = snapshot()
        for path, properties in state.nodes.items():
            for name in properties:
                candidate = deepcopy(state)
                candidate.nodes[path][name] = b"changed\0"
                with self.subTest(path=path, name=name), self.assertRaises(scout.CheckError):
                    scout._validate(candidate)
        for name, value in (("tx-gpios", scout._cells(7, 14, 0)),
                            ("rx-gpios", scout._cells(7, 15, 0)),
                            ("tx-gpios", scout._cells(8, 7, 0))):
            candidate = deepcopy(state)
            candidate.nodes[scout._UART][name] = value
            with self.subTest(name=name, value=value), self.assertRaises(scout.CheckError):
                scout._validate(candidate)

    def test_platform_display_power_and_clock_fail_before_open(self):
        changes = {"model": b"Raspberry Pi Zero 2 W\0", "cardputer_control": False,
                   "powered": False, "character_device": False, "symlink": True,
                   "device_number": (188, 0), "driver": "/sys/bus/platform/drivers/serial8250",
                   "platform": "3f215040.serial", "of_node": scout._DT + scout._GPS,
                   "display_of_node": scout._DT + scout._SPI, "display_bound": False,
                   "spi_devices": ("spi0.0", "spi0.1"), "aux_clock": 250000000}
        for field, value in changes.items():
            rig = Rig()
            rig.env.snapshots[0] = replace(snapshot(), **{field: value})
            with self.subTest(field=field), self.assertRaises(scout.CheckError):
                rig.check()
            self.assertFalse(rig.port.writes)
            self.assertEqual(rig.env.opens, 0)
            self.assertIsNone(rig.leases.owner)

    def test_extra_active_spi_child_is_rejected(self):
        state = snapshot()
        state.nodes[scout._SPI + "/extra@2"] = {"status": b"okay\0"}
        with self.assertRaises(scout.CheckError):
            scout._validate(state)

    def test_non_cardputer_caller_never_constructs_environment(self):
        with patch.object(scout, "_Environment") as environment:
            with self.assertRaisesRegex(scout.CheckError, "CardputerZero only"):
                scout.check(cardputer=False)
            environment.assert_not_called()

    def test_core_measurement_is_read_only_and_bounded(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(stdout="frequency(1)=400000000\n")
        scout._Environment(run=run).clock(0.3)
        self.assertEqual(calls[0][0], ["/usr/bin/vcgencmd", "measure_clock", "core"])
        self.assertLessEqual(calls[0][1]["timeout"], 0.3)
        for text in ("frequency(1)=250000000\n", "private data", "frequency(1)=400000000\nextra"):
            with self.subTest(text=text), self.assertRaises(scout.CheckError):
                scout._Environment(run=lambda *args, **kwargs: SimpleNamespace(stdout=text)).clock(0.4)

    def test_serial_factory_is_fixed_and_never_toggles_modem_or_discards_input(self):
        class Serial:
            def __init__(self, **settings):
                self.settings = settings
                self.opened = False

            def open(self):
                self._update_dtr_state()
                self._update_rts_state()
                self._reset_input_buffer()
                self.opened = True

            def _update_dtr_state(self):
                raise AssertionError("DTR changed")

            def _update_rts_state(self):
                raise AssertionError("RTS changed")

            def _reset_input_buffer(self):
                raise AssertionError("Stale input discarded")

            def close(self):
                self.opened = False

        serial = ModuleType("serial")
        serial.EIGHTBITS, serial.PARITY_NONE, serial.STOPBITS_ONE = 8, "N", 1
        posix = ModuleType("serial.serialposix")
        posix.Serial = Serial
        with patch.dict(sys.modules, {"serial": serial, "serial.serialposix": posix}):
            port = scout._Environment().open()
        self.assertTrue(port.opened)
        self.assertEqual(port.port, "/dev/ttyRFU0")
        self.assertEqual(port.settings, dict(port=None, baudrate=115200, bytesize=8, parity="N", stopbits=1,
                                            timeout=0.02, write_timeout=0.2, xonxoff=False, rtscts=False,
                                            dsrdtr=False, exclusive=True))
        port.close()


class PresenceTests(unittest.TestCase):
    def passive(self, state):
        rig = Rig()
        rig.env.snapshots = deque([state])
        with patch.object(sys, "platform", "linux"), \
                patch.object(scout, "_Environment", return_value=rig.env), \
                patch.object(scout, "_check", side_effect=AssertionError("Active check started")):
            result = scout.configured(cardputer=True)
        self.assertEqual(rig.env.opens, 0)
        self.assertEqual(rig.env.clocks, 0)
        self.assertEqual(rig.port.writes, [])
        self.assertEqual(rig.leases.calls, [])
        return result

    def test_prepared_interface_is_present_with_power_on_or_off(self):
        for powered in (True, False):
            with self.subTest(powered=powered):
                self.assertTrue(self.passive(replace(snapshot(), powered=powered)))

    def test_bad_hardware_binding_or_gpio_mapping_is_not_present(self):
        invalid = [replace(snapshot(), model=b"Raspberry Pi Zero 2 W\0"),
                   replace(snapshot(), platform="3f215040.serial"),
                   replace(snapshot(), driver="/sys/bus/platform/drivers/serial8250")]
        wrong_pin = snapshot()
        wrong_pin.nodes[scout._UART]["tx-gpios"] = scout._cells(7, 14, 0)
        invalid.append(wrong_pin)
        for state in invalid:
            with self.subTest(platform=state.platform, model=state.model):
                self.assertFalse(self.passive(state))

    def test_non_cardputer_or_non_linux_never_reads_hardware(self):
        for cardputer, platform in ((False, "linux"), (None, "linux"), (True, "win32")):
            with self.subTest(cardputer=cardputer, platform=platform), \
                    patch.object(sys, "platform", platform), patch.object(scout, "_Environment") as env:
                self.assertFalse(scout.configured(cardputer=cardputer))
                env.assert_not_called()

    def test_missing_or_unreadable_state_returns_false_without_error_details(self):
        with patch.object(sys, "platform", "linux"), patch.object(scout, "_Environment") as env:
            env.return_value.snapshot.side_effect = OSError("private system path")
            self.assertFalse(scout.configured(cardputer=True))
            env.return_value.open.assert_not_called()
            env.return_value.clock.assert_not_called()

    def test_passive_power_exception_does_not_relax_explicit_check(self):
        state = replace(snapshot(), powered=False)
        self.assertTrue(self.passive(state))
        rig = Rig()
        rig.env.snapshots[0] = state
        with self.assertRaisesRegex(scout.CheckError, "Cap and Grove power"):
            rig.check()
        self.assertEqual(rig.env.opens, 0)
        self.assertEqual(rig.port.writes, [])


class LifecycleTests(unittest.TestCase):
    def test_delayed_identity_and_release_ack_keep_existing_state(self):
        rig = Rig(delay=0.7, quiet=scout._QUIET + b"\x80")
        status = rig.check()
        self.assertEqual(asdict(status), {"version": "1.1.0", "transport": "Top GPIO",
                                          "quiet_confirmed": True, "quiet_release_byte": True})
        with self.assertRaises(FrozenInstanceError):
            status.version = "changed"
        self.assertEqual(rig.port.writes, [b"PING\n", b"QUIET\n"])
        self.assertGreater(rig.port.times[1] - rig.port.times[0], 0.7)
        self.assertTrue(rig.port.closed)
        self.assertEqual(rig.leases.calls, ["hold", "release"])
        self.assertIsNone(rig.leases.owner)
        self.assertIsNone(rig.leases.mark)
        self.assertEqual(rig.env.clocks, 3)
        self.assertLess(rig.clock.now, 6.0)

    def test_all_quiet_release_split_positions(self):
        reply = scout._QUIET + b"\x80"
        for split in range(len(reply) + 1):
            with self.subTest(split=split):
                rig = Rig(quiet=[reply[:split], reply[split:]])
                self.assertTrue(rig.check().quiet_release_byte)

    def test_cancel_before_request_never_opens(self):
        rig = Rig()
        with self.assertRaisesRegex(scout.CheckError, "cancelled"):
            rig.check(lambda: True)
        self.assertEqual(rig.env.opens, 0)
        self.assertEqual(rig.leases.calls, [])

    def test_cancel_after_ping_waits_for_reply_then_quiets_and_closes(self):
        rig = Rig(delay=0.7, quiet=scout._QUIET + b"\x80")
        with self.assertRaisesRegex(scout.CheckError, "cancelled"):
            rig.check(lambda: bool(rig.port.writes))
        self.assertEqual(rig.port.writes, [b"PING\n", b"QUIET\n"])
        self.assertGreater(rig.port.times[1] - rig.port.times[0], 0.7)
        self.assertTrue(rig.port.closed)
        self.assertIsNone(rig.leases.owner)
        self.assertLess(rig.clock.now, 6.0)

    def test_timeouts_never_retry_and_cleanup_is_bounded(self):
        rig = Rig(pong=b"", quiet=b"")
        with self.assertRaises(scout.CheckError):
            rig.check()
        self.assertEqual(rig.port.writes, [b"PING\n", b"QUIET\n"])
        self.assertTrue(rig.port.closed)
        self.assertIsNone(rig.leases.owner)
        self.assertLess(rig.clock.now, 6.0)

    def test_preexisting_data_fails_without_transmitting(self):
        for stale in (scout._PONG, b"noise", b"x" * 2000):
            rig = Rig(stale=stale)
            with self.subTest(length=len(stale)), self.assertRaises(scout.CheckError):
                rig.check()
            self.assertFalse(rig.port.writes)
            self.assertTrue(rig.port.closed)
            self.assertLessEqual(rig.port.received, 512)

    def test_bad_partial_or_duplicate_reply_fails_and_attempts_quiet(self):
        for reply in (b"PONG scout", scout._PONG + scout._PONG, scout._PONG + b"\x80", b"private: xyz\n"):
            rig = Rig(pong=reply)
            with self.subTest(reply=reply), self.assertRaises(scout.CheckError) as failure:
                rig.check()
            self.assertNotIn("xyz", str(failure.exception))
            self.assertEqual(rig.port.writes, [b"PING\n", b"QUIET\n"])
            self.assertTrue(rig.port.closed)

    def test_quiet_ack_is_required_and_its_extra_bytes_stay_strict(self):
        for reply in (b"", b"OK\r\n", scout._QUIET + b"\x80\x80", scout._QUIET + b"x"):
            rig = Rig(quiet=reply)
            with self.subTest(reply=reply), self.assertRaisesRegex(scout.CheckError, "idle"):
                rig.check()
            self.assertTrue(rig.port.closed)

    def test_failed_or_partial_ping_write_always_attempts_quiet(self):
        for fault in (2, OSError("private serial data"), KeyboardInterrupt()):
            rig = Rig()
            def write_fault(data):
                if data == b"PING\n":
                    if isinstance(fault, BaseException):
                        raise fault
                    return fault
            rig.port.write_fault = write_fault
            with self.subTest(fault=type(fault).__name__), self.assertRaises(scout.CheckError) as failure:
                rig.check()
            self.assertNotIn("private", str(failure.exception))
            self.assertEqual(rig.port.writes, [b"PING\n", b"QUIET\n"])
            self.assertTrue(rig.port.closed)

    def test_connection_change_after_open_never_transmits(self):
        for change in ("descriptor", "power", "state"):
            rig = Rig()
            if change == "descriptor":
                rig.env.descriptor_changed = True
            elif change == "power":
                rig.env.snapshots[1] = replace(snapshot(), powered=False)
            else:
                rig.env.snapshots[1] = replace(snapshot(), stamp=(1, 2, 3, 5))
            with self.subTest(change=change), self.assertRaises(scout.CheckError):
                rig.check()
            self.assertFalse(rig.port.writes)
            self.assertTrue(rig.port.closed)
            self.assertIsNone(rig.leases.owner)

    def test_existing_owner_or_mark_is_preserved(self):
        for kind in ("owner", "mark"):
            rig = Rig()
            if kind == "owner":
                rig.leases.owner = "GPS"
            else:
                rig.leases.mark = "gps"
            with self.subTest(kind=kind), self.assertRaisesRegex(scout.CheckError, "busy"):
                rig.check()
            self.assertEqual(rig.env.opens, 0)
            self.assertNotIn("release", rig.leases.calls)
            self.assertEqual(rig.leases.owner if kind == "owner" else rig.leases.mark,
                             "GPS" if kind == "owner" else "gps")

    def test_clock_failure_before_or_after_open_never_reports_success(self):
        for index in (1, 2, 3):
            rig = Rig()
            rig.env.clock_fault_at = index
            with self.subTest(index=index), self.assertRaises(scout.CheckError):
                rig.check()
            self.assertIsNone(rig.leases.owner)
            if index == 1:
                self.assertFalse(rig.env.opens)
            else:
                self.assertTrue(rig.port.closed)
            if index < 3:
                self.assertFalse(rig.port.writes)


@unittest.skipIf(sys.platform == "win32", "sysfs fixtures need POSIX ':' directory names")
class HierarchyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="scout-gpio-test-")
        self.addCleanup(temporary.cleanup)
        self.sysfs = Path(temporary.name).resolve() / "sys"
        self.platform = self.sysfs / "devices/platform/soc" / scout._DEVICE
        self.driver = self.sysfs / "bus/platform/drivers/rpi_fw-uart"
        self.serial = self.sysfs / "bus/serial-base/drivers/port"
        self.of_node = self.sysfs / "firmware/devicetree/base" / scout._UART.lstrip("/")
        self.tty = self.sysfs / "class/tty/ttyRFU0"
        for path in (self.platform, self.driver, self.serial, self.of_node, self.tty):
            path.mkdir(parents=True, exist_ok=True)
        (self.platform / "driver").symlink_to(self.driver)
        (self.driver / scout._DEVICE).symlink_to(self.platform)
        (self.platform / "of_node").symlink_to(self.of_node)

    def link(self, modern=False):
        leaf = self.platform
        if modern:
            leaf = self.platform / (scout._DEVICE + ":0") / (scout._DEVICE + ":0.0")
            leaf.mkdir(parents=True)
            (leaf / "driver").symlink_to(self.serial)
            (leaf / "of_node").symlink_to(self.of_node)
        (self.tty / "device").symlink_to(leaf)
        return leaf

    def test_both_exact_hierarchies_are_supported(self):
        self.link()
        self.assertEqual(scout._platform(self.tty, self.sysfs), self.platform)
        (self.tty / "device").unlink()
        self.link(modern=True)
        self.assertEqual(scout._platform(self.tty, self.sysfs), self.platform)

    def test_no_arbitrary_ancestor_walk_or_other_port(self):
        extra = self.platform / "extra" / (scout._DEVICE + ":0") / (scout._DEVICE + ":0.0")
        extra.mkdir(parents=True)
        (self.tty / "device").symlink_to(extra)
        with self.assertRaises(scout.CheckError):
            scout._platform(self.tty, self.sysfs)

    def test_modern_leaf_driver_and_of_node_cannot_change(self):
        leaf = self.link(modern=True)
        for name, target in (("driver", self.driver), ("of_node", self.platform)):
            link = leaf / name
            original = link.resolve()
            link.unlink()
            link.symlink_to(target)
            with self.subTest(name=name), self.assertRaises(scout.CheckError):
                scout._platform(self.tty, self.sysfs)
            link.unlink()
            link.symlink_to(original)


if __name__ == "__main__":
    unittest.main()
