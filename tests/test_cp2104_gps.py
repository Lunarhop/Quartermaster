from types import ModuleType, SimpleNamespace
import sys

import pytest

from quartermaster.logbook.gnss import LineReader
from quartermaster.system import cp2104_gps


def usb_device(root, port, serial, *, vendor="10c4", product="ea60", address=5):
    device = root / port
    device.mkdir()
    for name, value in {"idVendor": vendor, "idProduct": product, "serial": serial, "busnum": "1",
                        "devnum": str(address)}.items():
        (device / name).write_text(value)
    return device


@pytest.fixture
def selected_device(tmp_path, monkeypatch):
    monkeypatch.setattr(cp2104_gps, "USB_DEVICES", tmp_path)
    usb_device(tmp_path, "1-1.1", "other", address=4)
    return usb_device(tmp_path, "1-1.2", "GPS")


def test_only_selected_unbound_cp2104_is_reported(selected_device):
    assert cp2104_gps.candidate("") == []
    assert cp2104_gps.candidate("absent") == []
    usb_device(selected_device.parent, "1-1.3", "GPS", vendor="ffff", address=6)
    match, = cp2104_gps.candidate("GPS")
    assert match["kind"] == "usb"
    assert match["label"] == "CP210x USB GPS"
    assert match["path"].endswith("/serial-GPS")
    interface = selected_device / "1-1.2:1.0"
    interface.mkdir()
    (interface / "driver").symlink_to(selected_device.parent / "drivers" / "cp210x")
    assert cp2104_gps.candidate("GPS") == []
    (interface / "driver").unlink()
    usb_device(selected_device.parent, "1-1.4", "GPS", address=7)
    assert cp2104_gps.candidate("GPS") == []


class USBError(OSError):
    pass


class USBTimeoutError(USBError):
    pass


def fake_usb(monkeypatch, *, serial="GPS", busy=False, runtime_present=True):
    operations = []

    def read(size, *, timeout):
        assert (size, timeout) == (64, 500)
        operations.append(("read",))
        if operations.count(("read",)) == 1:
            return b"$sentence\r\n$next\r\n"
        raise USBTimeoutError()

    class Interface(list):
        bInterfaceNumber = 2
        bAlternateSetting = 0
        bInterfaceClass = 0xff

    endpoint = SimpleNamespace(bEndpointAddress=0x81, bmAttributes=2, wMaxPacketSize=64, read=read)
    device = SimpleNamespace(serial_number=serial, get_active_configuration=lambda: [Interface([endpoint])],
                             ctrl_transfer=lambda *args, **kwargs: operations.append(("control", args, kwargs)))

    def find(**match):
        operations.append(("find", match))
        return device

    def claim_interface(found, number):
        assert found is device
        operations.append(("claim", number))
        if busy:
            raise USBError("interface busy")

    def dispose_resources(found):
        assert found is device
        operations.append(("dispose",))

    def get_backend(find_library=None):
        if find_library is None:
            operations.append(("backend", "default"))
        else:
            operations.append(("backend", find_library("usb-1.0")))
            if not runtime_present:
                return None
        return "libusb backend"

    usb = ModuleType("usb")
    usb.core = SimpleNamespace(find=find, USBError=USBError, USBTimeoutError=USBTimeoutError, NoBackendError=ValueError)
    usb.util = SimpleNamespace(claim_interface=claim_interface, dispose_resources=dispose_resources)
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.backend", SimpleNamespace(libusb1=SimpleNamespace(get_backend=get_backend)))
    return operations


def test_opens_only_selected_address_and_reads_without_losing_bytes(selected_device, monkeypatch):
    operations = fake_usb(monkeypatch)
    receiver, = cp2104_gps.candidate("GPS")
    with receiver["open_serial"](receiver["path"], 9600, timeout=0.5, exclusive=True) as stream:
        lines = LineReader(stream)
        assert lines.line() == b"$sentence\r\n"
        assert lines.line() == b"$next\r\n"
        assert lines.line() == b""
    assert operations[0] == ("backend", "/usr/lib/libusb-1.0.so.0")
    assert operations[1] == ("find", {"idVendor": 0x10c4, "idProduct": 0xea60, "bus": 1, "address": 5,
                                    "backend": "libusb backend"})
    assert operations[2] == ("claim", 2)
    assert [call[1] for call in operations if call[0] == "control"] == [
        (0x41, 0x00, 1, 2, None),
        (0x41, 0x1e, 0, 2, b"\x80%\x00\x00"),
        (0x41, 0x03, 0x0800, 2, None),
        (0x41, 0x00, 0, 2, None),
    ]
    assert operations[-1] == ("dispose",)


def test_uses_library_discovery_if_the_runtime_name_is_unavailable(selected_device, monkeypatch):
    operations = fake_usb(monkeypatch, runtime_present=False)
    receiver, = cp2104_gps.candidate("GPS")
    with receiver["open_serial"](receiver["path"], 115200):
        pass
    assert operations[:2] == [("backend", "/usr/lib/libusb-1.0.so.0"), ("backend", "default")]


@pytest.mark.parametrize(("serial", "busy"), [("other", False), ("GPS", True)])
def test_replaced_or_busy_device_receives_no_control_requests(selected_device, monkeypatch, serial, busy):
    operations = fake_usb(monkeypatch, serial=serial, busy=busy)
    receiver, = cp2104_gps.candidate("GPS")
    with pytest.raises(OSError), receiver["open_serial"](receiver["path"], 9600):
        pytest.fail("The receiver must not open")
    assert {call[0] for call in operations} == ({"backend", "find", "claim", "dispose"} if busy
                                                else {"backend", "find", "dispose"})
