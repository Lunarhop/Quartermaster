import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

from quartermaster.system import config
from quartermaster.ui import screens
from tests.fakes import NO_FIX
from tests.test_ui import make_app, press


def eventually(check, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.01)
    assert check(), 'relay did not reach expected state'


def test_settings_toggle_does_not_wait_for_ble_or_interrupt_drive(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego import Relay

    worker = tmp_path / 'slow.py'
    worker.write_text('''import os, signal, sys, time
from pathlib import Path
root = Path(sys.argv[1])
private = Path(os.environ['QUARTERMASTER_WARDIVEGO_LIVE']).parent

def stop(*_):
    (root / 'stopping').touch()
    while not (root / 'allow-stop').exists():
        time.sleep(.01)
    (root / 'exited').touch()
    sys.exit(0)

signal.signal(signal.SIGTERM, stop)
(root / 'started').write_text(str(private))
while not (root / 'allow-ready').exists():
    time.sleep(.01)
(private / 'ready').touch()
while True:
    time.sleep(.01)
''')
    monkeypatch.setattr(Relay, 'command', lambda self: [sys.executable, str(worker), str(tmp_path)])
    app = make_app(tmp_path, fix=NO_FIX)
    press(app, 'S')
    page = app.screen
    assert isinstance(page, screens.Settings)
    page.index = [item[0] for item in page.items].index('wardrive_go')
    assert app.start_wardrive(ask=False)
    drive = app.drive
    assert drive is not None
    app.push(page)
    try:
        before = time.monotonic()
        press(app, 'ENTER')
        assert time.monotonic() - before < .5, 'Settings waited for BLE readiness'
        assert page.value(app, 'wardrive_go') == 'Starting'
        eventually((tmp_path / 'started').is_file)
        first = (tmp_path / 'started').read_text()
        before = time.monotonic()
        press(app, 'ENTER')
        assert time.monotonic() - before < .5, 'Settings waited for BLE shutdown'
        assert page.value(app, 'wardrive_go') == 'Stopping'
        assert not drive.relay.running
        eventually((tmp_path / 'stopping').is_file)
        press(app, 'ENTER')
        assert page.value(app, 'wardrive_go') == 'Starting'
        assert (tmp_path / 'started').read_text() == first
        assert drive.state == 'running' and drive.fleet is not None
        (tmp_path / 'allow-stop').touch()
        (tmp_path / 'allow-ready').touch()
        eventually(lambda: page.value(app, 'wardrive_go') == 'Waiting')
        assert (tmp_path / 'exited').exists()
        assert (tmp_path / 'started').read_text() != first
    finally:
        (tmp_path / 'allow-stop').touch()
        app.shutdown()


def test_native_menu_opt_in_and_live_sweeps_before_gps(tmp_path, monkeypatch):
    app = make_app(tmp_path, fix=NO_FIX, min_rssi=-80, log_hidden=False,
                   ignore=['Ignored'], wifi_bands='all')
    press(app, 'S')
    page = app.screen
    assert isinstance(page, screens.Settings)
    entries = [item[0] for item in page.items]
    assert 'wardrive_go' in entries, 'Settings has no Wardrive Go toggle'
    assert config.load(app.config_path)['wardrive_go'] is False
    from quartermaster.radio.wardrivego import Relay

    child = tmp_path / 'worker.py'
    child.write_text('import os,time,sys\nfrom pathlib import Path\n'
                     'p=Path(os.environ["QUARTERMASTER_WARDIVEGO_LIVE"])\n'
                     '(p.parent/"ready").touch()\n'
                     'time.sleep(90)\n')
    monkeypatch.setattr(Relay, 'command', lambda self: [sys.executable, str(child)])
    page.index = entries.index('wardrive_go')
    assert page.value(app, 'wardrive_go') == 'Off'
    assert app.start_wardrive(ask=False)
    drive = app.drive
    try:
        app.push(page)
        assert not page.locked(app, 'wardrive_go')
        press(app, 'ENTER')
        assert config.load(app.config_path)['wardrive_go'] is True
        relay = drive.relay
        assert relay is not None
        snapshot = eventually(lambda: relay.snapshot)
        assert page.value(app, 'wardrive_go') == 'Waiting'
        def ap(i, name, frequency=5180, channel=36, signal=-55, band='5'):
            return dict(bssid=f'02:00:00:00:00:{i:02X}', ssid=name, frequency=frequency,
                        channel=channel, rssi=signal, band=band, capabilities='[WPA2-PSK][ESS]', security='WPA2')
        drive._host_wifi_sink([ap(1, 'Test'), ap(2, 'Ignored'), ap(3, 'Weak', signal=-95),
                               ap(4, ''), ap(5, 'Six', 5975, 5, band='6')], {'interface': 'wlan1'})
        assert relay.flush(timeout=5)
        data = json.loads(snapshot.read_text())
        assert [r['SSID'] for _, r in data['rows']] == ['Test']
        (_, row), = data['rows']
        assert row['Frequency'] == 5180 and row['RSSI'] == -55
        assert not any(row.get(k) for k in ('CurrentLatitude', 'CurrentLongitude'))
        assert drive.waiting and drive.log_path is None
        drive._host_wifi_sink([ap(1, 'Test', signal=-63)], {'interface': 'wlan1'})
        assert relay.flush(timeout=5)
        assert json.loads(snapshot.read_text())['rows'][-1][1]['RSSI'] == -63
        press(app, 'ENTER')
        assert config.load(app.config_path)['wardrive_go'] is False
        assert not relay.running
        assert relay.wait(timeout=5) and not snapshot.parent.exists()
        assert drive.state == 'running'
        press(app, 'ENTER')
        active = eventually(lambda: relay.snapshot)
        app.shutdown()
        assert not relay.running and not active.parent.exists()
    finally:
        drive.stop()


def test_worker_shutdown_only_unregisters_its_own_ble_objects(tmp_path, monkeypatch):
    from quartermaster.radio import wardrivego_ble as ble

    adapter = '/org/bluez/hci0'
    peer = adapter + '/dev_02_00_00_00_00_01'
    calls, frames, exports = [], [], {}
    value = lambda v: SimpleNamespace(value=v)

    async def managed():
        return {adapter: {'org.bluez.Adapter1': {'Powered': value(True), 'Address': value('02:00:00:00:00:02')},
                          'org.bluez.GattManager1': {}, 'org.bluez.LEAdvertisingManager1': {}},
                peer: {'org.bluez.Device1': {'Connected': value(True)}}}

    async def record(action, path, *_):
        calls.append((action, path))
        if action == 'advertise':
            exports[ble.SERVICE + '/char1'].StartNotify()
            exports[ble.SERVICE + '/char0'].WriteValue(b'iam test', {'device': value(peer)})
        if action == 'unadvertise':
            assert b'WD:END reason=exit\n' in b''.join(frames)

    class Bus:
        def __init__(self, **_):
            pass

        async def connect(self):
            return self

        async def introspect(self, _name, path):
            if path == peer:
                calls.append(('access peer', path))
            return None

        def get_proxy_object(self, _name, path, _info):
            return SimpleNamespace(get_interface=lambda iface: interfaces[iface])

        def export(self, path, obj):
            exports[path] = obj

        async def wait_for_disconnect(self):
            await asyncio.Future()

        def disconnect(self):
            calls.append(('close relay bus', None))

    interfaces = {
        'org.freedesktop.DBus.ObjectManager': SimpleNamespace(call_get_managed_objects=managed),
        'org.bluez.GattManager1': SimpleNamespace(
            call_register_application=lambda *args: record('register', *args),
            call_unregister_application=lambda *args: record('unregister', *args)),
        'org.bluez.LEAdvertisingManager1': SimpleNamespace(
            call_register_advertisement=lambda *args: record('advertise', *args),
            call_unregister_advertisement=lambda *args: record('unadvertise', *args)),
        'org.bluez.Device1': SimpleNamespace(call_disconnect=lambda: record('disconnect peer', peer)),
    }

    async def stop(_owner, stopping):
        await asyncio.sleep(.05)
        stopping.set()

    monkeypatch.setenv(ble.LIVE_PATH_ENV, str(tmp_path / 'live.json'))
    monkeypatch.setenv(ble.OWNER_PID_ENV, str(os.getppid()))
    monkeypatch.setattr(ble, 'MessageBus', Bus)
    monkeypatch.setattr(ble, 'watch_owner', stop)
    monkeypatch.setattr(ble.Characteristic, 'notify', lambda self, packet: frames.append(packet[ble.HEADER.size:]))
    asyncio.run(ble.main())
    assert calls == [('register', ble.ROOT), ('advertise', '/org/quartermaster/advert'),
                     ('unadvertise', '/org/quartermaster/advert'), ('unregister', ble.ROOT),
                     ('close relay bus', None)]
    assert not (tmp_path / 'ready').exists()


def test_end_marker_does_not_interleave_with_an_inflight_line(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego_ble import Bridge, Characteristic, HEADER

    async def exchange():
        bridge = Bridge(tmp_path / 'live.json')
        bridge.linked = True
        frames, first = [], asyncio.Event()
        line = 'WD:STATUS ' + 'x' * 72

        def notify(_characteristic, packet):
            frames.append(packet[HEADER.size:])
            first.set()

        monkeypatch.setattr(Characteristic, 'notify', notify)
        sending = asyncio.create_task(bridge.emit_line(line, 0, bridge.epoch))
        await asyncio.wait_for(first.wait(), timeout=1)
        await bridge.end_stream()
        await sending
        assert b''.join(frames).decode() == line + '\nWD:END reason=exit\n'

    asyncio.run(exchange())


def test_second_ble_peer_cannot_change_the_shared_stream(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego_ble import Bridge, Characteristic, HEADER, RX

    async def exchange():
        bridge = Bridge(tmp_path / 'live.json')
        rx = Characteristic(RX, bridge)
        packets = []
        monkeypatch.setattr(Characteristic, 'notify', lambda self, packet: packets.append(packet))
        bridge.subscribe()
        assert bridge.answer(bridge.connection, True)
        epoch = bridge.epoch
        for peer, command in [(1, b'wdstream start'), (2, b'wdstream start -ch 165'),
                              (2, b'wdstream stop'), (2, b'bye'), (1, b'status')]:
            options = {'device': SimpleNamespace(value=f'/org/bluez/hci0/dev_02_00_00_00_00_0{peer}'),
                       'mtu': SimpleNamespace(value=247 if peer == 2 else 23)}
            request = HEADER.pack(b'GB', 1, 1, 0, 0, peer, len(command)) + command
            rx.WriteValue(request, options)
            assert bridge.active and bridge.epoch == epoch
        sender = asyncio.create_task(bridge.transmit_live())
        try:
            async with asyncio.timeout(2):
                while True:
                    lines = b''.join(p[HEADER.size:] for p in packets)
                    if b'WD:STATUS active=1' in lines:
                        break
                    await asyncio.sleep(.01)
            assert all(len(p) <= 20 for p in packets)
            assert lines.count(b'WD:BEGIN') == 1 and b'WD:END' not in lines
            assert [HEADER.unpack_from(p)[5] for p in packets if HEADER.unpack_from(p)[2] == 2] == [1, 2, 2, 2, 1]
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    asyncio.run(exchange())


def test_overlapping_sweeps_preserve_pending_rows_at_minimum_mtu(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego import Relay
    from quartermaster.radio.wardrivego_ble import Bridge, Characteristic, HEADER

    async def exchange():
        live = tmp_path / 'live.json'
        relay = Relay()
        relay._snapshot = live
        bridge = Bridge(live)
        packets = []
        first_ap = asyncio.Event()

        def collect(_characteristic, packet):
            if packet[HEADER.size:] == b'WD:AP ts':
                first_ap.set()
            packets.append(packet)

        monkeypatch.setattr(Characteristic, 'notify', collect)
        filters = dict(bands=[], min_rssi=-100, hidden=True, ignore_macs=set(), ignore_names=set())

        def ap(number):
            return dict(bssid=f'02:00:00:00:00:{number:02X}', ssid='Bench', frequency=5180,
                        channel=36, rssi=-54, band='5', capabilities='[ESS]')

        bridge.subscribe()
        assert bridge.answer(bridge.connection, True)
        relay.publish([ap(1), ap(2)], **filters)
        assert relay.flush(timeout=5)
        sender = asyncio.create_task(bridge.transmit_live())
        try:
            async with asyncio.timeout(2):
                await first_ap.wait()
                relay.publish([], **filters)
                relay.publish([ap(3)], **filters)
                assert relay.flush(timeout=5)
                while bridge.sent < 3:
                    await asyncio.sleep(.01)
            wire = b''.join(p[HEADER.size:] for p in packets).decode()
            assert [line.split('bssid=')[1].split()[0] for line in wire.splitlines() if line.startswith('WD:AP ')] == [
                '02:00:00:00:00:01', '02:00:00:00:00:02', '02:00:00:00:00:03']
            assert all(len(p) <= 20 for p in packets)
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    asyncio.run(exchange())


def test_backlog_is_bounded_and_old_rows_are_not_replayed(tmp_path, monkeypatch):
    from quartermaster.radio import wardrivego, wardrivego_ble

    now = [100]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(wardrivego, 'time', clock)
    monkeypatch.setattr(wardrivego_ble, 'time', clock)
    live = tmp_path / 'live.json'
    relay = wardrivego.Relay()
    relay._snapshot = live
    feed = wardrivego_ble.LiveFeed(live)
    filters = dict(bands=[], min_rssi=-100, hidden=True, ignore_macs=set(), ignore_names=set())

    def sweep(batch):
        return [dict(bssid=f'02:00:00:00:{batch:02X}:{i:02X}', ssid='Bench', frequency=5180,
                     channel=36, rssi=-54, band='5', capabilities='[ESS]') for i in range(256)]

    for batch in range(3):
        relay.publish(sweep(batch), **filters)
    assert relay.flush(timeout=5)
    data = json.loads(live.read_text())
    assert data['first'] == 256 and len(data['rows']) == 512
    assert feed.peek()['MAC'] == '02:00:00:00:01:00'
    feed.advance()
    now[0] += wardrivego.MAX_AGE + 1
    assert feed.peek() is None
    relay.publish(sweep(3)[:1], **filters)
    assert relay.flush(timeout=5)
    assert feed.peek()['MAC'] == '02:00:00:00:03:00'
    feed.advance()
    assert feed.peek() is None


def test_wire_transmits_coordinate_free_ap_at_minimum_mtu(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego import write_snapshot
    from quartermaster.radio.wardrivego_ble import Bridge, Characteristic, HEADER

    async def exchange():
        live = tmp_path / 'live.json'
        bridge = Bridge(live)
        frames = []
        monkeypatch.setattr(Characteristic, 'notify', lambda self, frame: frames.append(frame))
        bridge.subscribe()
        assert bridge.answer(bridge.connection, True)
        write_snapshot(live, {'first': 0, 'rows': [(time.monotonic(), dict(
            MAC='02:00:00:00:00:01', SSID='Bench', Frequency=5180, Channel=36,
            RSSI=-54, AuthMode='[WPA2-PSK][ESS]', Type='WIFI'))]})
        sender = asyncio.create_task(bridge.transmit_live())
        try:
            deadline = time.monotonic() + 3
            while bridge.sent < 1 and time.monotonic() < deadline:
                await asyncio.sleep(.02)
            assert bridge.sent == 1
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        await bridge.end_stream()
        assert all(len(p) <= 20 and HEADER.unpack_from(p)[-1] == len(p) - HEADER.size for p in frames)
        wire = b''.join(p[HEADER.size:] for p in frames).decode()
        assert 'board_name=Quartermaster' in wire and 'gps=0' in wire
        assert 'ch=36 auth=WPA2' in wire and 'ssid_hex=42656e6368' in wire
        assert 'WD:GPS' not in wire and wire.endswith('WD:END reason=exit\n')
    asyncio.run(exchange())


def _ap(number=1, name='Bench'):
    return dict(bssid=f'02:00:00:00:00:{number:02X}', ssid=name, frequency=5180,
                channel=36, rssi=-54, band='5', capabilities='[WPA2-PSK][ESS]', security='WPA2')


def test_slow_or_failing_snapshot_writer_cannot_delay_or_skip_local_work(tmp_path, monkeypatch):
    """Valley's synthetic check: a 200 ms or ValueError writer, sharing on."""
    from quartermaster.radio import wardrivego

    app = make_app(tmp_path, fix=NO_FIX)
    assert app.start_wardrive(ask=False)
    drive = app.drive
    offers, local = [], []
    if drive.watch is not None:
        monkeypatch.setattr(drive.watch, 'offer_wifi', lambda networks: offers.append(list(networks)))
    real_sink = drive._wifi_sink
    monkeypatch.setattr(drive, '_wifi_sink',
                        lambda networks, adapter: (local.append(list(networks)), real_sink(networks, adapter)))
    relay = wardrivego.Relay()
    relay._snapshot = tmp_path / 'live.json'
    drive.relay = relay
    real_write = wardrivego.write_snapshot
    try:
        for writer in (lambda path, data: time.sleep(.2),
                       lambda path, data: (_ for _ in ()).throw(ValueError('synthetic'))):
            monkeypatch.setattr(wardrivego, 'write_snapshot', writer)
            offers.clear(); local.clear()
            before = time.monotonic()
            drive._host_wifi_sink([_ap()], {'interface': 'wlan1'})
            elapsed = time.monotonic() - before
            assert elapsed < .1, 'sharing writer delayed the local callback'
            assert len(offers) == 1, 'local alert offer was skipped'
            assert len(local) == 1, 'local record callback was skipped'
            assert relay.flush(timeout=5)
        # Sharing off gives the same local result.
        drive.relay = None
        offers.clear(); local.clear()
        drive._host_wifi_sink([_ap()], {'interface': 'wlan1'})
        assert len(offers) == 1 and len(local) == 1
        # A later good write still lands after a failing one.
        drive.relay = relay
        monkeypatch.setattr(wardrivego, 'write_snapshot', real_write)
        drive._host_wifi_sink([_ap(2)], {'interface': 'wlan1'})
        assert relay.flush(timeout=5)
        rows = json.loads((tmp_path / 'live.json').read_text())['rows']
        assert rows[-1][1]['MAC'] == '02:00:00:00:00:02'
    finally:
        app.shutdown()


def test_unapproved_recipient_gets_nothing_until_approved(tmp_path, monkeypatch):
    from quartermaster.radio.wardrivego import Relay, write_snapshot
    from quartermaster.radio.wardrivego_ble import Bridge, Characteristic, HEADER

    async def exchange():
        live = tmp_path / 'live.json'
        write_snapshot(live, {'first': 0, 'rows': [(time.monotonic(), dict(
            MAC='02:00:00:00:00:01', SSID='Bench', Frequency=5180, Channel=36,
            RSSI=-54, AuthMode='[WPA2-PSK][ESS]', Type='WIFI'))]})
        bridge = Bridge(live)
        packets = []
        monkeypatch.setattr(Characteristic, 'notify', lambda self, packet: packets.append(packet))
        sender = asyncio.create_task(bridge.transmit_live())
        try:
            for cycle in range(3):  # repeated subscribe / answer / disconnect
                bridge.subscribe()
                assert bridge.pending and not bridge.approved and not bridge.active
                await asyncio.sleep(.15)
                assert bridge.sent == 0 and not packets, 'unapproved recipient received data'
                assert not bridge.answer(bridge.connection + 99, True), 'wrong connection approved'
                await asyncio.sleep(.05)
                assert not packets
                if cycle == 1:
                    assert bridge.answer(bridge.connection, False)
                    assert bridge.denied and not bridge.active
                    await asyncio.sleep(.15)
                    assert not packets, 'denied recipient received data'
                else:
                    # Answer through the approval file, as the app does.
                    relay = Relay()
                    relay._snapshot = live
                    assert relay.approve(bridge.connection, True)
                    await asyncio.sleep(.05)
                    write_snapshot(live, {'first': cycle, 'rows': [(time.monotonic(), dict(
                        MAC='02:00:00:00:00:01', SSID='Bench', Frequency=5180, Channel=36,
                        RSSI=-54, AuthMode='[WPA2-PSK][ESS]', Type='WIFI'))]})
                    bridge.live.signature = None
                    async with asyncio.timeout(2):
                        while bridge.sent < 1:
                            await asyncio.sleep(.01)
                    wire = b''.join(p[HEADER.size:] for p in packets).decode()
                    assert 'WD:AP ' in wire and 'ssid_hex=42656e6368' in wire
                bridge.disconnect()
                assert not bridge.pending and not bridge.approved and not bridge.active
                packets.clear()
                bridge.sent = 0
                # The next row is a fresh sighting for the next connection.
                write_snapshot(live, {'first': cycle + 1, 'rows': [(time.monotonic(), dict(
                    MAC='02:00:00:00:00:01', SSID='Bench', Frequency=5180, Channel=36,
                    RSSI=-54, AuthMode='[WPA2-PSK][ESS]', Type='WIFI'))]})
                bridge.live.next_row = cycle + 1
                bridge.live.signature = None
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    asyncio.run(exchange())


def test_approval_prompt_before_gps_fix_and_cancel_denies(tmp_path):
    app = make_app(tmp_path, fix=NO_FIX)
    assert app.cfg['wardrive_go'] is False  # off by default
    assert app.start_wardrive(ask=False)
    assert app.drive.waiting and app.drive.log_path is None  # no GPS fix yet
    live = tmp_path / 'live.json'
    app.wardrive_go._snapshot = live
    try:
        app.wardrive_go._pending_connection = 7
        app.step(0)
        assert isinstance(app.screen, screens.Confirm)
        assert app.screen.title == 'Share with Wardrive Go?'
        assert 'Wi-Fi name, address, channel, signal and security' in app.screen.detail
        assert 'No GPS' in app.screen.detail
        press(app, 'Y')
        assert json.loads((tmp_path / 'approval.json').read_text()) == {'connection': 7, 'approved': True}
        # A later connection asks again; cancelling denies that connection.
        app.wardrive_go._pending_connection = None
        app.step(0)
        app.wardrive_go._pending_connection = 8
        app.step(0)
        assert isinstance(app.screen, screens.Confirm)
        press(app, 'ESC')
        assert json.loads((tmp_path / 'approval.json').read_text()) == {'connection': 8, 'approved': False}
    finally:
        app.wardrive_go._snapshot = None
        app.wardrive_go._pending_connection = None
        app.shutdown()
