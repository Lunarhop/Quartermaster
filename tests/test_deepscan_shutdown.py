"""Shutdown must remain bounded when either multiprocessing pipe is full."""

import multiprocessing
import threading

import pytest

from quartermaster.radio.deepscan import DeepScan, FORWARD_QUEUE


pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
PAYLOAD = b"x" * (4 * 1024 * 1024)


def blocked_output(reader, writer):
    try:
        # Larger than the pipe buffer: the parent deliberately never drains this message.
        writer.send_bytes(PAYLOAD)
        reader.recv_bytes()
    except (EOFError, OSError):
        pass
    finally:
        reader.close()
        writer.close()


def consume_until_stopped(reader, writer):
    try:
        while reader.recv_bytes():
            pass
    except (EOFError, OSError):
        pass
    finally:
        reader.close()
        writer.close()


class Sender:
    def __init__(self, pipe):
        self.pipe = pipe
        self.calls = []
        self.closed_by = []
        self.entered = threading.Event()
        self.finished = threading.Event()

    def send_bytes(self, body):
        self.calls.append((threading.current_thread().name, len(body)))
        self.entered.set()
        self.pipe.send_bytes(body)
        self.finished.set()

    def close(self):
        self.closed_by.append(threading.current_thread().name)
        self.pipe.close()


class Process:
    def __init__(self, process, actions):
        self.process, self.actions = process, actions

    def join(self, timeout=None):
        self.actions.append(("join", timeout))
        self.process.join(timeout)

    def is_alive(self):
        return self.process.is_alive()

    def terminate(self):
        self.actions.append(("terminate",))
        self.process.terminate()


class Client:
    def __init__(self, actions):
        self.actions = actions
        self.frames = None

    def request(self, command, **args):
        self.actions.append((command, args))
        return {}

    def close(self):
        self.actions.append(("close",))


def make_deep(target, actions):
    context = multiprocessing.get_context("spawn")

    def start(interface, step):
        reader, inbox = context.Pipe(duplex=False)
        outbox, writer = context.Pipe(duplex=False)
        process = context.Process(target=target, args=(reader, writer), daemon=True)
        process.start()
        reader.close()
        writer.close()
        return Sender(inbox), outbox, Process(process, actions)

    deep = DeepScan({}, process=start)
    deep.client = Client(actions)
    deep.listeners = {"qmmon0": {}, "qmmon1": {}}
    deep.tuned = ["wlan1", "wlan2"]
    deep._start_worker()
    return deep


def stop_in_thread(deep):
    errors = []

    def stop():
        try:
            deep.stop()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=stop, daemon=True, name="stop-test")
    thread.start()
    return thread, errors


def cleanup(deep, stopping):
    # Also clean up if an assertion fails against the old, unbounded implementation.
    deep._stop.set()
    if deep._worker.is_alive():
        deep._worker.terminate()
    deep._worker.join(2)
    if stopping is not None:
        stopping.join(2)
    for thread in deep._threads:
        thread.join(2)
    if not any(thread.is_alive() for thread in deep._threads):
        for end in (deep._inbox, deep._outbox):
            end.close()


def test_full_input_and_output_pipes_cannot_block_radio_restoration_or_stop():
    actions = []
    deep = make_deep(blocked_output, actions)
    stopping = None
    try:
        assert deep._outbox.poll(5)  # The child is filling the undrained output pipe.
        deep._receive(PAYLOAD)
        assert deep._inbox.entered.wait(2)
        assert not deep._inbox.finished.is_set()  # The feeder is blocked on the child's unread input.
        for _ in range(FORWARD_QUEUE):
            deep._receive(b"queued")
        assert deep._forward.full()
        stopping, errors = stop_in_thread(deep)
        stopping.join(8)
        assert not stopping.is_alive(), "Stop blocked before reaching its process timeout"
        assert not errors
        assert not deep._worker.is_alive()
        assert all(not thread.is_alive() for thread in deep._threads)
        assert [name for name, _ in deep._inbox.calls] == ["deepscan-feed"]
        assert deep._inbox.closed_by == ["deepscan-feed"]
        assert actions[:4] == [("monitor_stop", {"vif": "qmmon1"}),
                               ("monitor_stop", {"vif": "qmmon0"}),
                               ("untune", {"iface": "wlan2"}),
                               ("untune", {"iface": "wlan1"})]
        assert actions[4:7] == [("join", 3), ("terminate",), ("join", 1)]
        assert actions[-1] == ("close",)
        assert not deep.listeners and not deep.tuned
    finally:
        cleanup(deep, stopping)


def test_worker_without_dispatch_still_gets_a_graceful_single_writer_stop():
    # Capture may fail after the worker was created, before a dispatch thread starts.
    actions = []
    deep = make_deep(consume_until_stopped, actions)
    stopping = None
    try:
        deep._receive(b"S")  # Slow-parse control words use the same feeder as frames and shutdown.
        assert deep._inbox.finished.wait(2)
        stopping, errors = stop_in_thread(deep)
        stopping.join(5)
        assert not stopping.is_alive() and not errors
        assert not deep._worker.is_alive()
        assert ("terminate",) not in actions
        assert deep._inbox.calls == [("deepscan-feed", 1), ("deepscan-feed", 0)]
        assert deep._inbox.closed_by == ["deepscan-feed"]
        assert all(not thread.is_alive() for thread in deep._threads)
        assert actions[-1] == ("close",)
    finally:
        cleanup(deep, stopping)


def test_injected_input_transport_does_not_need_a_close_method():
    sent = []

    class Input:
        def send_bytes(self, body):
            sent.append(body)

    deep = DeepScan({})
    deep._inbox = Input()
    deep._stop.set()
    deep._pump()
    assert sent == [b""]
