"""Keep experimental transport exception chains without logging record payloads."""
from types import SimpleNamespace

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.nodes.scout_poll import TransportError
from quartermaster.system import faults


@pytest.fixture
def fault_log(monkeypatch, tmp_path):
    path = tmp_path / "errors.log"
    monkeypatch.setattr(faults, "path", path)
    monkeypatch.setattr(faults, "_recent", {})
    monkeypatch.setattr(faults, "_counts", {})
    return path


class FailedPort:
    def __init__(self):
        self.closed = 0

    def read_node_record(self):
        try:
            raise TransportError("Empty or invalid read; no retry is safe")
        except TransportError as error:
            raise OSError("Injected Scout transport aborted") from error

    def write(self, line):
        try:
            raise TransportError("Transaction expired or monotonic clock moved backwards")
        except TransportError as error:
            raise OSError("Injected Scout command refused or transport aborted") from error

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("stage", ["read", "command"])
def test_scout_pump_records_underlying_failure_once_then_closes(fault_log, stage):
    port = FailedPort()
    link = esp32.NodeLink("synthetic", port)
    link.transport = scout_managed.TRANSPORT
    if stage == "command":
        link.send("START")
    assert link.pump() is False
    assert link.pump() is False
    assert link.closed and link.error == esp32.UNPLUGGED and port.closed == 1
    report = fault_log.read_text()
    assert report.count("Scout GPIO transport") == 1
    assert "TransportError:" in report and "OSError:" in report
    assert ("Empty or invalid read" if stage == "read" else "Transaction expired") in report
    assert faults.counts() == {"OSError": 1}


def test_ordinary_usb_failure_keeps_existing_behavior_without_new_log(fault_log):
    port = FailedPort()
    link = esp32.NodeLink("synthetic", port)
    assert link.pump() is False
    assert link.closed and link.error == esp32.UNPLUGGED and port.closed == 1
    assert not fault_log.exists() and faults.counts() == {}


def test_connection_failure_before_node_pump_records_cause_without_open(fault_log):
    class Environment:
        def snapshot(self):
            raise OSError("Synthetic host guard refusal")

        def open(self):
            pytest.fail("A failed guard must not open a device")

    connector = scout_managed.ScoutConnector(
        cardputer=True, enabled=True,
        profile=scout_managed.FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                              clock_rate_error_ppm=10000),
        environment=Environment(), leases=SimpleNamespace(), kernel=lambda: scout_managed.KERNEL)
    with pytest.raises(OSError, match="Synthetic host guard refusal"):
        connector.open()
    report = fault_log.read_text()
    assert report.count("Scout GPIO transport") == 1
    assert "Synthetic host guard refusal" in report
    assert connector.error == "Scout experimental connection failed; existing radios are unchanged"
    assert faults.counts() == {"OSError": 1}
