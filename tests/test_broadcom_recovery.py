import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quartermaster.radio import broadcom_recovery as broadcom
from quartermaster.radio.ble import BleScanner, ScanUnavailable


ADAPTER = "/org/bluez/hci0"
DEVICE = ADAPTER + "/dev_01_02_03_04_05_06"
TIMEOUT = "Bluetooth: hci0: command 0x200c tx timeout"
TARGET = broadcom.UsbTarget(Path("/sys/devices/mock/1-1:1.0"), 71, 1, 4)


class KernelLog:
    def __init__(self):
        self.messages = []
        self.closed = False

    def lines(self):
        messages, self.messages = self.messages, []
        return messages

    def close(self):
        self.closed = True


class ResetProcess:
    def __init__(self):
        self.returncode = None
        self.kills = 0

    def poll(self):
        return self.returncode

    def kill(self):
        self.kills += 1

    def wait(self, timeout):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("test reset", timeout)
        return self.returncode


@pytest.fixture
def bench(monkeypatch):
    now = [0.0]
    logs, children = [], []
    active = [True]

    def open_log():
        reader = KernelLog()
        logs.append(reader)
        return reader

    def launch(adapter_path, target):
        assert (adapter_path, target) == (ADAPTER, TARGET)
        child = ResetProcess()
        children.append(child)
        return child

    monkeypatch.setattr(broadcom, "selected_adapter", lambda path: TARGET if path == ADAPTER else None)
    recovery = broadcom.BroadcomRecovery(active=lambda: active[0], clock=lambda: now[0], kmsg=open_log, launch=launch)
    recovery.begin()

    def check(at, *messages, discovering=False, **device):
        now[0] = at
        logs[-1].messages.extend(messages)
        objects = {ADAPTER: {"org.bluez.Adapter1": {"Discovering": discovering}}}
        if device:
            objects[DEVICE] = {"org.bluez.Device1": device}
        return recovery.check(ADAPTER, objects)

    yield SimpleNamespace(active=active, now=now, logs=logs, children=children, check=check, recovery=recovery)
    recovery.close()


def test_requires_repeated_fresh_timeouts_for_the_selected_adapter(bench):
    assert not bench.check(1, TIMEOUT.replace("hci0", "hci1"), TIMEOUT.replace("200c", "200d"), TIMEOUT)
    assert not bench.check(2)
    assert not bench.check(40, TIMEOUT, TIMEOUT)
    assert not bench.check(41, TIMEOUT)
    assert bench.check(42, TIMEOUT.replace("200c", "2001"))
    assert bench.recovery.in_progress()
    assert len(bench.children) == 1


def test_leaves_connected_devices_alone_and_cancels_after_deadline(bench):
    assert not bench.check(1, TIMEOUT, TIMEOUT, Connected=True)
    assert bench.check(2, Connected=False)
    assert bench.recovery.in_progress()
    bench.now[0] = 2 + broadcom.RESET_DEADLINE
    assert not bench.recovery.in_progress()
    assert bench.children[0].kills == 1
    assert not bench.check(31)
    assert not bench.check(48, TIMEOUT, TIMEOUT)
    assert len(bench.children) == 1  # the cancelled child has still not exited


def test_limits_reset_attempts_until_advertisements_resume(bench):
    assert not bench.check(1, discovering=True, RSSI=-80)
    assert bench.check(2, TIMEOUT, TIMEOUT)
    bench.children[-1].returncode = 1
    assert not bench.check(8, discovering=True, RSSI=-80)
    assert not bench.check(24, TIMEOUT, TIMEOUT)
    assert bench.check(47, TIMEOUT, TIMEOUT)
    bench.children[-1].returncode = 0
    assert not bench.check(53, discovering=True)
    assert not bench.check(54, discovering=True, RSSI=-80)  # cached value reappears
    assert not bench.check(69)
    assert not bench.check(93, TIMEOUT, TIMEOUT)
    assert len(bench.children) == 2
    assert not bench.check(94, discovering=True, RSSI=-67)
    assert bench.check(95, TIMEOUT, TIMEOUT)


def test_stop_cancels_work_and_next_drive_gets_fresh_kernel_baseline(bench):
    assert bench.check(1, TIMEOUT, TIMEOUT)
    bench.active[0] = False
    bench.recovery.close()
    assert bench.logs[0].closed
    assert bench.children[0].kills == 1
    assert not bench.check(2, TIMEOUT, TIMEOUT)
    bench.children[0].returncode = -9
    bench.active[0] = True
    bench.recovery.begin()
    assert len(bench.logs) == 2
    assert not bench.check(3, TIMEOUT)
    assert bench.check(4, TIMEOUT)


@pytest.fixture
def bluez(monkeypatch):
    state = SimpleNamespace(calls=[], buses=[], rssi=None, start_error=None)

    class DBusException(Exception):
        def get_dbus_name(self):
            return self.args[0]

    class Bus:
        def __init__(self, *, private):
            assert private
            self.index = len(state.buses)
            state.buses.append(self)

        def get_object(self, *args):
            return self

        def GetManagedObjects(self, **kwargs):
            objects = {ADAPTER: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}}}
            if state.rssi is not None:
                objects[DEVICE] = {"org.bluez.Device1": {"RSSI": state.rssi}}
            return objects

        def Get(self, *args, **kwargs):
            return True

        def SetDiscoveryFilter(self, value, **kwargs):
            assert value == {"Transport": "le", "DuplicateData": True}

        def StartDiscovery(self, **kwargs):
            state.calls.append((self.index, "start"))
            if state.start_error:
                raise DBusException(state.start_error)

        def StopDiscovery(self, **kwargs):
            state.calls.append((self.index, "stop"))

        def close(self):
            state.calls.append((self.index, "close"))

    fake = SimpleNamespace(SystemBus=Bus, Interface=lambda bus, interface: bus, Boolean=bool, String=str,
                           exceptions=SimpleNamespace(DBusException=DBusException))
    monkeypatch.setitem(sys.modules, "dbus", fake)
    return state


def test_quiet_discovery_reopens_once_then_waits_for_new_rssi(bench, bluez):
    scanner = BleScanner(recovery=bench.recovery)
    assert scanner.scan() == [] and bluez.calls == [(0, "start")]
    bench.now[0] = 24.9
    assert scanner.scan() == [] and len(bluez.buses) == 1
    bench.now[0] = 25
    assert scanner.scan() == []
    assert bluez.calls == [(0, "start"), (0, "stop"), (0, "close"), (1, "start")]
    bench.now[0] = 51
    assert scanner.scan() == [] and len(bluez.buses) == 2
    bluez.rssi = -71
    assert len(scanner.scan()) == 1
    bench.now[0] = 76
    assert scanner.scan() == []
    assert bluez.calls[-3:] == [(1, "stop"), (1, "close"), (2, "start")]
    assert not bench.children
    scanner.close()
    assert bluez.calls[-2:] == [(2, "stop"), (2, "close")]


def test_quiet_discovery_never_reopens_another_adapter(bench, bluez, monkeypatch):
    monkeypatch.setattr(broadcom, "selected_adapter", lambda path: None)
    scanner = BleScanner(recovery=bench.recovery)
    assert scanner.scan() == []
    bench.now[0] = 60
    assert scanner.scan() == []
    assert bluez.calls == [(0, "start")]
    scanner.close()


def test_private_discovery_refusal_closes_its_bus_and_does_not_claim_the_session(bench, bluez):
    bluez.start_error = "org.bluez.Error.InProgress"
    scanner = BleScanner(recovery=bench.recovery)
    with pytest.raises(ScanUnavailable, match="InProgress"):
        scanner.open()
    assert not scanner.started
    assert bluez.calls == [(0, "start"), (0, "close")]


def test_hard_recovery_closes_the_private_bus_without_waiting_for_stop(bench, bluez):
    scanner = BleScanner(recovery=bench.recovery)
    assert scanner.scan() == []
    bench.now[0] = 5
    bench.logs[-1].messages.extend([TIMEOUT, TIMEOUT])
    with pytest.raises(ScanUnavailable, match="Reconnecting"):
        scanner.scan()
    assert bluez.calls == [(0, "start"), (0, "close")]
    assert len(bench.children) == 1


def test_selected_adapter_requires_correct_sysfs_driver_and_usb_id(tmp_path, monkeypatch):
    sys_bt = tmp_path / "class" / "bluetooth"
    monkeypatch.setattr(broadcom, "SYS_BLUETOOTH", sys_bt)
    selected = sys_bt / "hci0"
    selected.mkdir(parents=True)
    usb = tmp_path / "devices" / "1-1"
    interface = usb / "1-1:1.0"
    interface.mkdir(parents=True)
    (selected / "device").symlink_to(interface)
    (usb / "idVendor").write_text("0a5c\n")
    (usb / "idProduct").write_text("21e8\n")
    (usb / "busnum").write_text("1\n")
    (usb / "devnum").write_text("4\n")
    assert broadcom.selected_adapter(ADAPTER) is None
    driver = tmp_path / "btusb"
    driver.mkdir()
    (interface / "driver").symlink_to(driver)
    assert broadcom.selected_adapter(ADAPTER) == broadcom.UsbTarget(interface.resolve(), interface.stat().st_ino, 1, 4)
    assert broadcom.selected_adapter(ADAPTER + "/dev_1") is None
    (usb / "idProduct").write_text("21e9\n")
    assert broadcom.selected_adapter(ADAPTER) is None


def test_reset_revalidates_usbfs_descriptor_and_sysfs_identity(monkeypatch):
    calls = []
    descriptor = bytearray(18)
    descriptor[:2] = b"\x12\x01"
    descriptor[8:12] = b"\x5c\x0a\xe8\x21"
    original_os = broadcom.os
    usbfs = SimpleNamespace(O_RDWR=original_os.O_RDWR, O_CLOEXEC=original_os.O_CLOEXEC, O_NOFOLLOW=original_os.O_NOFOLLOW,
                            open=lambda path, flags: 7, fstat=lambda fd: SimpleNamespace(st_mode=stat.S_IFCHR),
                            read=lambda fd, size: descriptor, close=lambda fd: calls.append(("closed", fd)))
    monkeypatch.setattr(broadcom, "os", usbfs)
    monkeypatch.setattr(broadcom.fcntl, "ioctl", lambda *args: calls.append(args))
    monkeypatch.setattr(broadcom, "selected_adapter", lambda path: TARGET)
    assert broadcom.reset_adapter(ADAPTER, TARGET)
    assert calls == [(7, broadcom.USBDEVFS_RESET, 0), ("closed", 7)]
    calls.clear()
    descriptor[8] = 0
    assert not broadcom.reset_adapter(ADAPTER, TARGET)
    assert calls == [("closed", 7)]
    calls.clear()
    descriptor[8] = 0x5c
    selections = iter([TARGET, TARGET._replace(inode=72)])
    monkeypatch.setattr(broadcom, "selected_adapter", lambda path: next(selections))
    assert not broadcom.reset_adapter(ADAPTER, TARGET)
    assert calls == [("closed", 7)]
