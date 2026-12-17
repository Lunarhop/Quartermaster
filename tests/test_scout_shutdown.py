"""Intentional Scout shutdown is quiet only after a consumed boundary and CLOSE."""

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.nodes.scout_poll import Frame, Kind
from quartermaster.system import faults
from tests import test_scout_managed
from tests.test_nodes import TWO, node_cfg
from tests.test_scout_managed import connection, pump
from tests.test_scout_poll_host import native


shared = test_scout_managed.shared


@pytest.fixture
def fault_log(monkeypatch, tmp_path):
    path = tmp_path / "errors.log"
    monkeypatch.setattr(faults, "path", path)
    monkeypatch.setattr(faults, "_recent", {})
    monkeypatch.setattr(faults, "_counts", {})
    return path


@pytest.mark.parametrize("fault", ["none", "partial-reply", "close-timeout"])
def test_shutdown_at_fragment_boundary_logs_only_real_transport_failure(shared, fault_log, fault):
    from serial import SerialTimeoutException
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    link = manager.links[TWO]
    assert device.enqueue(native(b"L,1," + b"x" * 100, b"@"))
    stopped = []

    def stop_after_reply(frame):
        if frame.kind == Kind.DATA and not stopped:
            stopped.append(True)
            # Models the main thread's stop while the worker owns the reader.
            link.stop()
            if fault == "partial-reply":
                return frame.encode()[:10]
        return frame.encode()

    def fail_close(frame):
        if frame.kind == Kind.CLOSE and fault == "close-timeout":
            raise SerialTimeoutException("Synthetic close failure")
        return frame.encode()

    device.change_reply = stop_after_reply
    device.change_request = fail_close
    before, received = len(device.writes), link.port.received
    assert not link.pump()
    assert stopped and link.closed and env.closed and leases.owner is None
    assert TWO not in manager.links and link.port.received == received
    kinds = [Frame.decode(wire).kind for wire in device.writes[before:]]
    assert kinds == [Kind.POLL] + ([] if fault == "partial-reply" else [Kind.CLOSE])
    if fault == "none":
        assert link.port.client.cancelled and not link.port.client.io.failed
        assert leases.mark is None and not fault_log.exists() and link.error == ""
        # A clean cancellation has no recovery lock and can reconnect normally.
        device.change_reply = lambda frame: frame.encode()
        connector.nonce = lambda: 456
        assert manager.connect_scout(connector) == TWO
        manager.disconnect_scout()
        assert leases.mark is None and leases.owner is None
    else:
        assert link.port.client.io.failed and leases.mark == scout_managed.RECOVERY_MARK
        assert fault_log.read_text().count("Scout GPIO transport") == 1
    count = len(device.writes)
    assert not link.pump()
    link.stop()
    assert len(device.writes) == count


@pytest.mark.parametrize("new_generation", [False, True])
def test_clean_cancel_keeps_completed_batches_and_recording_fence(shared, fault_log, new_generation):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    got, later, owner = [], [], object()
    manager.attach(owner, lambda records, adapter: got.extend(records))
    pump(manager, device)
    assert device.node.wifi("00:11:22:33:44:55", b"accepted", age=0)
    device.flush()
    link = manager.links[TWO]
    for _ in range(20):
        manager.pump()
        if link._wifi:
            break
    assert len(link._wifi) == 1 and not got
    assert device.enqueue(native(b"L,100," + b"x" * 100, b"@"))
    stopped = []

    def cancel(frame):
        if frame.kind == Kind.DATA and not stopped:
            stopped.append(True)
            link._ending = ""
            link.port.close()
            if new_generation:
                manager.detach(owner)
                manager.attach(object(), lambda records, adapter: later.extend(records))
        return frame.encode()

    device.change_reply = cancel
    assert not link.pump()
    assert stopped and link.closed and not fault_log.exists()
    assert leases.owner is None and leases.mark is None and env.closed
    assert not later
    assert [record["bssid"] for record in got] == ([] if new_generation else ["00:11:22:33:44:55"])


def test_close_cleanup_failure_is_not_hidden_by_cancelled_client_flags(shared, fault_log):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    link = manager.links[TWO]
    release = link.port._on_closed

    def failed_cleanup():
        release()
        raise OSError("Synthetic cleanup failure")

    def cancel(frame):
        if frame.kind == Kind.DATA:
            link._ending = ""
            link.port.close()
        return frame.encode()

    link.port._on_closed = failed_cleanup
    device.change_reply = cancel
    assert device.enqueue(native(b"L,1," + b"x" * 100, b"@"))
    assert not link.pump()
    assert link.port.client.cancelled and not link.port.client.active and not link.port.client.io.failed
    assert link.closed and env.closed and leases.owner is None
    report = fault_log.read_text()
    assert report.count("Scout GPIO transport") == 1 and "Synthetic cleanup failure" in report

