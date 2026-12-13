"""Session-owned, unprivileged Wardrive Go peripheral for host Wi-Fi sweeps.

Sharing is explicit and local work never waits for it. The engine hands a
sweep to :meth:`Relay.publish`, which only queues the newest snapshot for a
writer thread and returns; a slow or failing snapshot write therefore cannot
delay or skip logging or Drive Alerts. The BLE worker streams no sightings
until the user approves that connection in the app (see ``wardrivego_ble``);
approval is passed to the worker through ``approval.json`` in the same
private runtime folder as the live snapshot, and the worker reports a
pending or approved connection back through ``status.json``.
"""
from collections import deque
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

try:
    from quartermaster.system import faults
except ImportError:  # the BLE worker runs this file as a script, without the package
    class faults:
        @staticmethod
        def note(where):
            pass

MAC = re.compile(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}')
MAX_ROWS = 256
BACKLOG_LIMIT = 512
MAX_AGE = 25
LIVE_PATH_ENV = 'QUARTERMASTER_WARDIVEGO_LIVE'
OWNER_PID_ENV = 'QUARTERMASTER_WARDIVEGO_PARENT'


def write_snapshot(path, data):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(data, stream, allow_nan=False)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def relay_rows(networks, bands, min_rssi, hidden, ignore_macs, ignore_names):
    rows = []
    seen = set()
    for net in networks:
        try:
            mac = net['bssid'].upper()
            name = net['ssid']
            band = net['band']
            frequency, channel = net['frequency'], net['channel']
            signal = float(net['rssi'])
            caps = net['capabilities']
            if not isinstance(name, str) or len(name) > 32 or not isinstance(caps, str) or len(caps) > 256 or not MAC.fullmatch(mac):
                continue
            if not (2400 <= frequency < 2500 if band == '2.4' else band == '5' and 4900 <= frequency < 5925):
                continue
            if (bands and band not in bands) or not (max(-127, min_rssi) <= signal <= 0):
                continue
            if not isinstance(channel, int) or not 1 <= channel <= 196:
                continue
            if (not name and not hidden) or mac in ignore_macs or name in ignore_names or (mac, frequency) in seen:
                continue
            if name.lower().endswith('_nomap'):
                continue
            seen.add((mac, frequency))
            rows.append(dict(MAC=mac, SSID=name, Frequency=frequency, Channel=channel,
                             RSSI=round(signal), AuthMode=caps, Type='WIFI'))
            if len(rows) == MAX_ROWS:
                break
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    return rows


class Relay:
    """Serialize worker lifetimes without waiting for Bluetooth on the caller's thread.

    ``status`` is one of Off, Starting, Waiting (worker ready, no approved
    client), Approve (a client subscribed and is waiting for the user),
    Sharing (approved and streaming), Denied, Stopping or Unavailable.
    ``on_change``, if set, is called from the supervisor thread whenever the
    status, pending connection or sharing state changes; the app uses it to
    wake the screen thread, which is where the approval question is asked.
    """

    def __init__(self):
        self._changed = threading.Condition()
        self._backlog = deque(maxlen=BACKLOG_LIMIT)
        self._backlog_path = None
        self._next_row = 0
        self._thread = None
        self._writer_thread = None
        self._write_pending = None
        self._writing = False
        self._enabled = False
        self._revision = 0
        self._status = 'Off'
        self._snapshot = None
        self._pending_connection = None
        self._sharing = False
        self.on_change = None

    @property
    def status(self):
        with self._changed:
            return self._status

    @property
    def snapshot(self):
        with self._changed:
            return self._snapshot

    @property
    def running(self):
        return self.snapshot is not None

    @property
    def pending_connection(self):
        """The subscribed connection waiting for approval, or None."""
        with self._changed:
            return self._pending_connection

    @property
    def sharing(self):
        """True only while an approved client is being sent sightings."""
        with self._changed:
            return self._sharing

    def command(self):
        return [sys.executable, '-I', str(Path(__file__).with_name('wardrivego_ble.py'))]

    def set_enabled(self, enabled):
        with self._changed:
            if enabled == self._enabled and self._status != 'Unavailable':
                return
            self._enabled = enabled
            self._revision += 1
            self._snapshot = None  # Stop accepting sweeps before asynchronous teardown.
            self._write_pending = None
            self._pending_connection = None
            self._sharing = False
            self._status = 'Starting' if enabled else 'Stopping' if self._thread else 'Off'
            if enabled and self._thread is None:
                self._thread = threading.Thread(target=self._supervise, name='wardrive-go', daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread, self._status = None, 'Unavailable'
            self._changed.notify_all()
        self._tell()

    def stop(self):
        self.set_enabled(False)

    def wait(self, timeout=None):
        with self._changed:
            return self._changed.wait_for(lambda: self._thread is None, timeout)

    def flush(self, timeout=None):
        """Wait until the queued snapshot has been written. For tests."""
        with self._changed:
            return self._changed.wait_for(
                lambda: self._write_pending is None and not self._writing, timeout)

    def approve(self, connection, approved=True):
        """Answer the approval question for one subscribed connection.

        Returns True if the answer was handed to the worker. The worker
        applies it only if that connection is still the pending one, so a
        late answer can never approve a different, later client.
        """
        snapshot = self.snapshot
        if snapshot is None or connection is None:
            return False
        try:
            write_snapshot(snapshot.parent / 'approval.json',
                           {'connection': connection, 'approved': bool(approved)})
        except Exception:
            faults.note('Answering Wardrive Go sharing')
            return False
        return True

    def deny(self, connection):
        return self.approve(connection, approved=False)

    def _tell(self):
        callback = self.on_change
        if callback is not None:
            try:
                callback()
            except Exception:
                faults.note('Wardrive Go status change')

    def _supervise(self):
        while True:
            with self._changed:
                revision = self._revision
                if not self._enabled:
                    self._finish('Off')
                    return
            try:
                self._run(revision)
            except (OSError, ValueError):
                # Relay failure must not stop or block the wardrive.
                pass
            with self._changed:
                if self._revision == revision:
                    self._finish('Unavailable')
                    return
                # A menu toggle occurred during startup or teardown. Start only after
                # the previous process and its private runtime have been cleaned up.

    def _finish(self, status):
        # Called with _changed held. on_change only appends to the app's
        # call_soon deque, so telling it here cannot block the supervisor.
        changed = (self._status, self._pending_connection, self._sharing) != (status, None, False)
        self._snapshot, self._thread, self._status = None, None, status
        self._pending_connection, self._sharing = None, False
        self._write_pending = None
        self._changed.notify_all()
        if changed:
            self._tell()

    def _poll_worker(self, directory):
        """Read the worker's status file; update pending/sharing/status."""
        try:
            data = json.loads((directory / 'status.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        pending = data.get('connection') if data.get('pending') else None
        if not isinstance(pending, int):
            pending = None
        sharing = bool(data.get('streaming') and data.get('approved'))
        if pending is not None:
            status = 'Approve'
        elif sharing:
            status = 'Sharing'
        elif data.get('denied'):
            status = 'Denied'
        else:
            status = 'Waiting'
        with self._changed:
            if (self._pending_connection, self._sharing, self._status) == (pending, sharing, status):
                return
            self._pending_connection, self._sharing, self._status = pending, sharing, status
            self._changed.notify_all()
        self._tell()

    def _run(self, revision):
        with tempfile.TemporaryDirectory(prefix='quartermaster-wardrivego-',
                                         dir=os.environ.get('XDG_RUNTIME_DIR') or None) as directory_name:
            directory = Path(directory_name)
            snapshot = directory / 'live.json'
            ready = snapshot.with_name('ready')
            env = dict(os.environ, **{LIVE_PATH_ENV: str(snapshot), OWNER_PID_ENV: str(os.getpid())})
            with snapshot.with_name('worker.log').open('wb') as log:
                process = subprocess.Popen(self.command(), env=env, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 3
                started = False
                while process.poll() is None:
                    started = started or ready.is_file()
                    with self._changed:
                        if revision != self._revision:
                            break
                        if started and self._snapshot is None:
                            self._snapshot, self._status = snapshot, 'Waiting'
                        elif not started and time.monotonic() >= deadline:
                            break
                        self._changed.wait(.2 if started else .05)
                    if started and revision == self._revision:
                        self._poll_worker(directory)
            finally:
                with self._changed:
                    self._snapshot = None
                    self._pending_connection = None
                    self._sharing = False
                    self._write_pending = None
                    self._changed.notify_all()
                self._tell()
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    def publish(self, networks, **filters):
        """Queue a sweep for sharing and return at once.

        The snapshot file is written by a writer thread, latest-only: if
        sweeps arrive faster than the file can be written, only the newest
        backlog is written next. A slow or failing write is noted and
        dropped here, never raised into the wardrive's local callback.
        """
        snapshot = self.snapshot
        if snapshot is None:
            return
        try:
            rows = relay_rows(networks, **filters)
        except Exception:
            faults.note('Sharing a Wardrive Go sweep')
            return
        if not rows:
            return
        with self._changed:
            if snapshot != self._snapshot:
                return
            if snapshot != self._backlog_path:
                self._backlog.clear()
                self._backlog_path, self._next_row = snapshot, 0
            now = time.monotonic()
            while self._backlog and now - self._backlog[0][0] > MAX_AGE:
                self._backlog.popleft()
            self._backlog.extend((now, row) for row in rows)
            self._next_row += len(rows)
            self._write_pending = (snapshot, {'first': self._next_row - len(self._backlog),
                                              'rows': list(self._backlog)})
            if self._writer_thread is None:
                self._writer_thread = threading.Thread(target=self._write_loop,
                                                       name='wardrive-go-writer', daemon=True)
                try:
                    self._writer_thread.start()
                except RuntimeError:
                    self._writer_thread = None
                    self._write_pending = None
                    faults.note('Sharing a Wardrive Go sweep')
                    return
            self._changed.notify_all()

    def _write_loop(self):
        while True:
            with self._changed:
                while self._write_pending is None:
                    self._changed.wait()
                snapshot, data = self._write_pending
                self._write_pending = None
                self._writing = True
            try:
                write_snapshot(snapshot, data)
            except Exception:
                # A failed snapshot (for example a ValueError from the JSON
                # writer) loses only this sharing update.
                faults.note('Sharing a Wardrive Go sweep')
            finally:
                with self._changed:
                    self._writing = False
                    self._changed.notify_all()
