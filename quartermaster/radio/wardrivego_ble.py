#!/usr/bin/python3
"""Forward live Quartermaster Wi-Fi sweeps over the WardriveESP GATT protocol.

No sightings are streamed until the user approves that connection in the
app. BlueZ StartNotify carries no peer identity, so approval is for the
subscribed connection, not a named phone: every new subscription pauses
sharing and asks again, and disconnecting clears approval. The app answers
through approval.json beside the live snapshot; this worker reports the
pending or approved connection in status.json for the app to prompt on.
"""
import asyncio
from collections import deque
import json
import logging
import os
from pathlib import Path
import re
import signal
import struct
import sys
import time

if __package__:
    from quartermaster.radio.wardrivego import BACKLOG_LIMIT, LIVE_PATH_ENV, MAX_AGE, OWNER_PID_ENV, write_snapshot
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from wardrivego import BACKLOG_LIMIT, LIVE_PATH_ENV, MAX_AGE, OWNER_PID_ENV, write_snapshot

from dbus_next import BusType
from dbus_next.aio import MessageBus
from dbus_next.constants import PropertyAccess
from dbus_next.service import ServiceInterface, dbus_property, method

ROOT = '/org/quartermaster/bridge'
SERVICE = ROOT + '/service0'
UUID = '47686f73-7445-5350-4272-696467655376'
RX = '0147686f-7374-4553-5042-726964675852'
TX = '0247686f-7374-4553-5042-726964675854'
CTRL = '0347686f-7374-4553-5042-72694c525443'
HEADER = struct.Struct('<2sBBBBIH')
READ = PropertyAccess.READ
# BlueZ notifications are shared; use the ATT minimum for every subscriber.
ATT_MTU = 23
# dbus-next reads these annotation values as D-Bus signatures, not Python types.
STRING, STRINGS, BOOLEAN, OBJECT_PATH, BYTES, OPTIONS = 's', 'as', 'b', 'o', 'ay', 'a{sv}'
LOG = logging.getLogger('bridge')
CAPS = 'WD:CAPS fw=1.0.2 chip=linux board=quartermaster board_name=Quartermaster bands=2g,5g gps=0 bt=0 ota=0 cap=0 link=ble'

def frames(line, ident, mtu):
    data = (line + '\n').encode()
    step = min(512, mtu - 3) - HEADER.size
    for pos in range(0, len(data), step):
        part = data[pos:pos + step]
        yield HEADER.pack(b'GB', 1, 3, 0, 0, ident, len(part)) + part

def observation(row):
    mac = row['MAC'].upper()
    if not re.fullmatch(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}', mac):
        raise ValueError('address')
    stamp = int(time.monotonic() * 1000) & 0xffffffff
    if row['Type'] != 'WIFI':
        return None
    freq = int(row.get('Frequency') or 0)
    name = row['SSID'].encode().hex()
    signal = int(row['RSSI'])
    if freq >= 5925:  # The AP record cannot disambiguate overlapping 6 GHz channels.
        return None
    auth = row['AuthMode'].upper()
    w3 = 'SAE' in auth or 'WPA3' in auth
    if w3:
        token = 'WPA2_WPA3' if 'WPA2' in auth else 'WPA3'
    else:
        token = next((t for t in ('WPA2', 'WPA', 'WEP') if t in auth),
                     'OPEN' if auth == '[ESS]' else 'UNKNOWN')
    return (f'WD:AP ts={stamp} bssid={mac} ssid_hex={name} rssi={signal} '
                 f'ch={int(row["Channel"])} auth={token} hidden={int(not name)}')

class Advertisement(ServiceInterface):
    def __init__(self, name):
        super().__init__('org.bluez.LEAdvertisement1')
        self.name_string = name

    @dbus_property(access=READ)
    def Type(self) -> STRING: return 'peripheral'

    @dbus_property(access=READ)
    def ServiceUUIDs(self) -> STRINGS: return [UUID]

    @dbus_property(access=READ)
    def LocalName(self) -> STRING: return self.name_string

    @method()
    def Release(self): pass

class Service(ServiceInterface):
    def __init__(self):
        super().__init__('org.bluez.GattService1')

    @dbus_property(access=READ)
    def UUID(self) -> STRING: return UUID

    @dbus_property(access=READ)
    def Primary(self) -> BOOLEAN: return True

class Characteristic(ServiceInterface):
    def __init__(self, uuid, bridge):
        super().__init__('org.bluez.GattCharacteristic1')
        self.uuid = uuid
        self.bridge = bridge
        self.value = b''

    @dbus_property(access=READ)
    def UUID(self) -> STRING: return self.uuid

    @dbus_property(access=READ)
    def Service(self) -> OBJECT_PATH: return SERVICE

    @dbus_property(access=READ)
    def Flags(self) -> STRINGS:
        return ['notify'] if self.uuid == TX else ['write', 'write-without-response']

    @dbus_property(access=READ)
    def Value(self) -> BYTES: return self.value

    @method()
    def StartNotify(self):
        if self.uuid == TX:
            self.bridge.subscribe()

    @method()
    def StopNotify(self):
        if self.uuid == TX:
            self.bridge.disconnect()

    @method()
    def WriteValue(self, value: BYTES, options: OPTIONS):
        if self.uuid != TX:
            self.bridge.command(value)

    def notify(self, packet):
        self.value = packet
        self.emit_properties_changed({'Value': packet})

class LiveFeed:
    """Drain a bounded, atomically published window in sequence, not by file version."""

    def __init__(self, path):
        self.path = path
        self.signature = None
        self.pending = deque()
        self.next_row = 0

    def _read(self):
        try:
            with self.path.open('rb') as stream:
                stat = os.fstat(stream.fileno())
                signature = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
                if signature == self.signature:
                    return
                self.signature = signature
                if stat.st_size > 2 * 1024 * 1024:
                    return
                data = json.load(stream)
            first, rows = data['first'], data['rows']
            if type(first) is not int or first < 0 or not isinstance(rows, list) or len(rows) > BACKLOG_LIMIT:
                return
            self.next_row = max(first, self.next_row)
            self.pending.extend(rows[self.next_row - first:])
        except (OSError, TypeError, ValueError, KeyError, RecursionError):
            return

    def peek(self, not_before=0):
        if not self.pending:
            self._read()
        while self.pending:
            entry = self.pending[0]
            if (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], (int, float))
                    and entry[0] >= not_before
                    and 0 <= time.monotonic() - entry[0] <= MAX_AGE and isinstance(entry[1], dict)):
                return entry[1]
            self.advance()
        return None

    def advance(self):
        self.pending.popleft()
        self.next_row += 1


class Bridge:
    def __init__(self, live):
        self.live = LiveFeed(live)
        self.tx = Characteristic(TX, self)
        self.intro = deque()
        self.replies = deque(maxlen=16)
        self.sending = asyncio.Lock()
        self.active = self.linked = False
        self.connection = 0
        self.pending = self.approved = self.denied = False
        self.approved_at = 0
        self.approval_path = live.parent / 'approval.json'
        self.epoch = 0
        self.sent = self.skipped = 0
        self.total_sent = 0
        self.last_emit = 0
        self.status_path = live.parent/'status.json'
        self.closing = False

    def disconnect(self):
        self.epoch += 1
        self.linked = self.active = False
        self.pending = self.approved = self.denied = False
        self.intro.clear()
        self.replies.clear()
        LOG.info('Disconnected. Forwarded %d records this connection', self.sent)

    def subscribe(self):
        # StartNotify has no peer identity, so every subscription is a new
        # recipient to approve: sharing pauses until the user answers, even
        # if a previous connection was approved. Notifications are shared
        # by BlueZ, so a second subscriber must not ride on the first
        # approval.
        if self.closing:
            return
        self.epoch += 1
        self.connection += 1
        self.linked = True
        self.active = self.approved = self.denied = False
        self.pending = True
        self.sent = 0
        self.intro.clear()
        self.replies.clear()
        LOG.info('Client subscribed; waiting for approval to share Wi-Fi sightings')

    def answer(self, connection, approved):
        """Apply the user's answer, only to the connection it was asked for."""
        if not self.linked or not self.pending or connection != self.connection:
            return False
        self.pending = False
        if approved:
            self.approved = self.active = True
            # Only sightings from approval onwards leave the device; the
            # backlog collected while the question was waiting is dropped.
            self.approved_at = time.monotonic()
            self.intro.extend((CAPS, 'WD:MODE mode=wifi', 'WD:BEGIN type=wifi interval=0 channel=auto'))
            LOG.info('Sharing approved for this connection')
        else:
            self.denied = True
            self.approved = self.active = False
            self.intro.clear()
            self.replies.clear()
            LOG.info('Sharing denied for this connection')
        return True

    def check_approval(self):
        if not self.pending:
            return
        try:
            data = json.loads(self.approval_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.answer(data.get('connection'), data.get('approved') is True)

    def command(self, value):
        # WriteValue identifies the writer, but StartNotify has no peer identity.
        # No writer may configure, start, or stop the shared notification feed.
        if self.closing or not self.linked or not self.approved or len(value) > 512 or len(self.replies) == self.replies.maxlen:
            return
        ident = 0
        ack = value.startswith(b'GB')
        if ack:
            if len(value) < HEADER.size:
                return
            _, version, kind, _, _, ident, length = HEADER.unpack_from(value)
            value = value[HEADER.size:]
            if version != 1 or kind != 1 or length != len(value):
                return
        words = value.decode(errors='replace').strip().lower().split()
        reply = None
        if words == ['caps']:
            reply = CAPS
        elif words == ['status']:
            reply = f'WD:STATUS active={int(self.active)} sent={self.sent}'
        elif words in (['bt', 'on'], ['bt', 'off']):
            reply = 'WD:MODE mode=wifi'
        if ack or reply:
            self.replies.append((ack, ident, reply))

    async def heartbeat(self):
        while True:
            if self.status_path is not None:
                write_snapshot(self.status_path,dict(at=time.monotonic(),running=True,
                             subscribed=self.linked,streaming=bool(self.active and self.approved),
                             connection=self.connection,pending=self.pending,
                             approved=self.approved,denied=self.denied,
                             last_emit=self.last_emit,sent=self.total_sent))
            await asyncio.sleep(.5)

    async def end_stream(self):
        self.closing = True
        self.active = self.pending = self.approved = False
        try:
            if self.linked:
                await asyncio.wait_for(self.emit_line('WD:END reason=exit', 0, self.epoch), timeout=1)
        except Exception as error:
            LOG.debug('End-of-stream notification: %s',error)
        finally:
            self.linked = False

    async def transmit_live(self):
        live = self.live
        while not self.closing:
            self.check_approval()
            if self.intro:
                await self.emit_line(self.intro.popleft(), 0, self.epoch)
                continue
            if self.replies:
                ack, ident, reply = self.replies.popleft()
                if ack:
                    self.tx.notify(HEADER.pack(b'GB', 1, 2, 0, 0, ident, 0))
                if reply:
                    await self.emit_line(reply, ident, self.epoch)
                if self.closing:
                    break
            row = live.peek(self.approved_at) if self.active and self.approved and self.linked else None
            if row is None:
                # Drain a short command burst promptly, but do not busy-loop.
                await asyncio.sleep(.01 if self.replies else .05)
                continue
            try:
                item = observation(row)
            except (KeyError, TypeError, ValueError, OverflowError):
                self.skipped += 1
                if self.skipped == 1 or self.skipped % 50 == 0:
                    LOG.warning('Rejected %d malformed live Wi-Fi rows', self.skipped)
                item = None
            if item:
                if not await self.emit_line(item, 0, self.epoch):
                    continue
                self.sent += 1
                self.total_sent += 1
                self.last_emit = time.monotonic()
                if self.sent == 1 or self.total_sent % 50 == 0:
                    LOG.info('Emitted live Wi-Fi notification: link=%d total=%d rejected=%d',
                             self.sent, self.total_sent, self.skipped)
            live.advance()

    async def emit_line(self, line, ident, epoch):
        async with self.sending:
            for packet in frames(line, ident, ATT_MTU):
                if not self.linked or epoch != self.epoch:
                    return False
                self.tx.notify(packet)
                await asyncio.sleep(.006)
            return self.linked and epoch == self.epoch

async def unregister_ble(advertising, gatt, advert):
    for operation, path in ((advertising.call_unregister_advertisement, advert),
                            (gatt.call_unregister_application, ROOT)):
        try:
            await asyncio.wait_for(operation(path), timeout=1)
        except Exception as error:
            LOG.debug('BLE unregister: %s', error)


async def watch_owner(owner, stopping):
    while os.getppid() == owner:
        await asyncio.sleep(.5)
    stopping.set()


async def main():
    live = Path(os.environ[LIVE_PATH_ENV])
    owner = int(os.environ[OWNER_PID_ENV])
    if os.getppid() != owner:
        return
    bridge = Bridge(live)
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    async def proxy(path):
        return bus.get_proxy_object('org.bluez', path, await bus.introspect('org.bluez', path))
    root = await proxy('/')
    objects = await root.get_interface('org.freedesktop.DBus.ObjectManager').call_get_managed_objects()
    adapter = next((p for p, ifaces in objects.items() if 'org.bluez.GattManager1' in ifaces and
                    'org.bluez.LEAdvertisingManager1' in ifaces and ifaces['org.bluez.Adapter1']['Powered'].value), None)
    if not adapter:
        raise RuntimeError('No powered BlueZ adapter with GATT server and LE advertising support')
    address = objects[adapter]['org.bluez.Adapter1']['Address'].value.replace(':','')
    name = 'WardriveESP-' + address[-4:]
    bus.export(ROOT, ServiceInterface('org.quartermaster.WardriveGo1'))
    bus.export(SERVICE, Service())
    for i, obj in enumerate((Characteristic(RX, bridge), bridge.tx, Characteristic(CTRL, bridge))):
        bus.export(SERVICE + '/char' + str(i), obj)
    advert = '/org/quartermaster/advert'
    bus.export(advert, Advertisement(name))
    a = await proxy(adapter)
    gatt = a.get_interface('org.bluez.GattManager1')
    advertising = a.get_interface('org.bluez.LEAdvertisingManager1')
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    for sig in signals:
        loop.add_signal_handler(sig, stopping.set)
    tasks = []
    try:
        await gatt.call_register_application(ROOT, {})
        if stopping.is_set():
            return
        await advertising.call_register_advertisement(advert, {})
        if stopping.is_set():
            return
        LOG.info('%s: Quartermaster Wi-Fi relay ready', name)
        (live.parent/'ready').write_text('ready\n')
        stop_task = asyncio.create_task(stopping.wait())
        tasks = [stop_task, *[asyncio.create_task(coro) for coro in
                 (bridge.transmit_live(), bridge.heartbeat(), bus.wait_for_disconnect(), watch_owner(owner, stopping))]]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if not stopping.is_set():
            for task in done:
                task.result()
            raise RuntimeError('BLE bridge worker or system bus stopped')
    finally:
        # Finish the in-flight line before sending END, but accept no new work.
        await bridge.end_stream()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # These registrations belong to this bus connection. Never disconnect
        # the peer or touch adapter settings to stop a single GATT stream.
        await unregister_ble(advertising, gatt, advert)
        bridge.status_path.unlink(missing_ok=True)
        live.unlink(missing_ok=True)
        (live.parent/'ready').unlink(missing_ok=True)
        bus.disconnect()
        for sig in signals:
            loop.remove_signal_handler(sig)
        LOG.info('BLE bridge stopped; advertising and GATT released')

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    asyncio.run(main())
