import json
import struct
import threading
import time

from quartermaster.nodes import biscuit, jcmk
from quartermaster.radio import helper_client
from quartermaster.system import config
from quartermaster.ui import biscuit_screen, gfx, icons, jcmk_screen, node_screen, screens
from quartermaster.ui.app import NODE_ON, NODE_ON_SHORT
from tests import test_pi_words, test_radiod
from tests.test_biscuit import (ADAPTERS6, NET6, PAGER, FakeRadio, Link, QuietSocket, beacon, drawn_in, radiotap,
                                wait_for)
from tests.test_biscuit import FakeClient as BiscuitClient
from tests.test_pi_words import act, look, said
from tests.test_radiod import ask, radiod, session
from tests.test_ui import make_app, press, screen_text

device = test_pi_words.device
radios = test_radiod.radios

CORE = bytes.fromhex("30eda05c410b")
OTHER = bytes.fromhex("30eda0617f22")
CAPABILITY = b"C5P1;ROLE=EXTERNAL;BANDS=6"


OWN_NODE = bytes.fromhex("30eda0000007")


def wardrive_line(text):
    """The six fields the core reads from a record, as its C code does: the text ends at its first NUL."""
    fields = text.split(b"\0")[0].split(b",", 5)
    return fields if len(fields) == 6 else None


class FakeCore:
    """A Dual Band Wardriver in Core mode, as its firmware answers an external 6 GHz node. With encryption on it
    still answers each ask in the clear and confirms no record. `own` gives it a node of its own, which it talks to
    encrypted; `strict` makes it drop what this node sends in the clear once it has answered it."""

    def __init__(self, mac=CORE, acks=True, encrypted=False, rssi=-45, own=False, strict=False):
        self.mac, self.acks, self.encrypted, self.rssi = mac, acks, encrypted, rssi
        self.own, self.strict = own, strict
        self.asked, self.heartbeats, self.records, self.counters = [], [], [], []
        self.silent = False
        self.skip = set()
        self.replied = False
        self.seq = 0

    def chatter(self):
        """What the core sends its own node now and then: encrypted when encryption is on."""
        if not (self.own and self.encrypted) or self.silent:
            return []
        self.seq += 1
        frame = radiod.espnow_frame(OWN_NODE, self.mac, self.seq, radiod.enow(5, 0, b""), nonce=b"1234")
        return [radiotap(2437, self.rssi) + frame[:1] + b"\x40" + frame[2:24] + bytes(len(frame) - 24)]

    def heard(self, dst, payload, out):
        if self.silent or dst not in (self.mac, radiod.BROADCAST):
            return
        if self.encrypted and self.strict and self.replied and dst == self.mac:
            return
        kind, counter, text = radiod.read_enow(payload)
        if len(payload) != 212:
            return
        if kind == radiod.CORE_REQUEST:
            self.asked.append((dst, text))
            out.append(self.say(radiod.enow(radiod.CORE_REPLY, 0, b"DELIVERY=2")))
        elif kind == radiod.NODE_HEARTBEAT:
            self.heartbeats.append((dst, counter, text))
        elif kind == radiod.NODE_TEXT:
            fields = wardrive_line(text)
            if fields is None:
                return
            self.records.append(fields)
            self.counters.append(counter)
            if self.acks and not self.encrypted and len(self.records) not in self.skip:
                channel = int(fields[3])
                out.append(self.say(radiod.enow(radiod.RECORD_ACK, counter, b"W6,%d" % (5950 + 5 * channel))))

    def say(self, payload):
        self.seq += 1
        frame = radiod.espnow_frame(PAGER, self.mac, self.seq, payload, nonce=b"1234")
        self.replied = True
        return radiotap(2437, self.rssi) + frame


class Hook(FakeRadio):
    """The fake radio, with something done once the node has run for a while."""

    def __init__(self, cores, limit=30.0, at=None, then=None, networks=1):
        super().__init__(cores, limit)
        self.at, self.then, self.networks = at, then, networks

    def recv(self, timeout):
        if self.at is not None and self.now >= self.at:
            self.at = None
            self.then(self)
        got = super().recv(timeout)
        if self.freq == 2437:
            got += [frame for core in self.biscuits for frame in core.chatter()]
        if self.freq == 5975 and self.networks > 1:
            got = [radiotap(5975, -60) + beacon(bytes.fromhex("aa00000001%02x" % i), b"net %d" % i)
                   for i in range(self.networks)]
        return got


def run_jcmk(cores, core=None, limit=30.0, **hook):
    radio = Hook(cores, limit, **hook)
    reports = []
    node = radiod.JcmkNode(radio.tune, radio, lambda kind, body: reports.append((kind, body)),
                           set(radiod.ALL_6GHZ), core=core, clock=radio.clock)
    radio.node = node
    node.run()
    return node, radio, reports


def last_status(reports):
    return [body for kind, body in reports if kind == "status"][-1]


def test_a_record_is_the_line_jcmks_pager_node_sends():
    assert radiod.jcmk_record(NET6, 37, -61, 0x04, b"My,Net\n\r") == b"AA:00:00:00:00:06,My_Net__,[WPA3_PSK],37,-61,W6"
    assert radiod.jcmk_record(NET6, 5, -70, 0x00, b"hid\0\0") == b"AA:00:00:00:00:06,hid,[OPEN],5,-70,W6"
    assert radiod.jcmk_record(NET6, 5, 3, 0x0D, b"a\0b") == b"AA:00:00:00:00:06,a_b,[OWE],5,0,W6"
    assert radiod.jcmk_record(NET6, 5, -200, 0x99, b"x" * 40).endswith(b"," + b"x" * 32 + b",[UNDEFINED],5,-128,W6")
    labels = {code: radiod.jcmk_record(NET6, 5, -50, code, b"n").split(b",")[2] for code in range(16)}
    assert labels[0x03] == labels[0x05] == b"[WPA2_PSK]" and labels[0x09] == labels[0x0F] == b"[WPA3_PSK]"
    assert labels[0x06] == labels[0x07] == b"[WPA3_ENTERPRISE]" and labels[0x02] == labels[0x0E] == b"[WPA_PSK]"
    line = radiod.jcmk_record(NET6, 233, -50, 0x04, bytes(range(1, 33)))
    assert wardrive_line(line)[5] == b"W6" and len(line) <= radiod.ENOW_TEXT


def test_without_a_core_the_node_lists_the_cores_that_answer_and_joins_none():
    cores = [FakeCore(), FakeCore(OTHER, rssi=-80)]
    node, radio, reports = run_jcmk(cores, limit=6.0)
    status = last_status(reports)
    assert status["state"] == "pairing" and status["core"] is None and status["final"]
    assert status["cores"] == [["30:ED:A0:5C:41:0B", -45], ["30:ED:A0:61:7F:22", -80]]
    assert set(radio.tuned) == {2437} and all(freq == 2437 for _, _, freq in radio.sent)
    asks = [(dst, radiod.read_enow(payload)) for dst, payload, _ in radio.sent]
    assert asks and all(dst == radiod.BROADCAST and kind == radiod.CORE_REQUEST and text == CAPABILITY
                        for dst, (kind, _, text) in asks)
    assert 8 <= len(asks) <= 14 and not cores[0].records and not cores[0].heartbeats and radio.closed


def test_a_paired_node_asks_only_its_core_scans_6ghz_and_sends_each_network_until_confirmed():
    cores = [FakeCore(), FakeCore(OTHER)]
    node, radio, reports = run_jcmk(cores, core=CORE, limit=40.0)
    ours, theirs = cores
    status = last_status(reports)
    assert status["state"] == "scanning" and status["core"] == "30:ED:A0:5C:41:0B" and status["cores"] == []
    assert not theirs.asked and not theirs.records and not theirs.heartbeats
    assert ours.asked and all(dst == CORE and text == CAPABILITY for dst, text in ours.asked)
    assert all(freq == 2437 for _, _, freq in radio.sent) and 5975 in radio.tuned
    assert ours.records[0] == [b"AA:00:00:00:00:06", b"six-gig", b"[WPA3_PSK]", b"5", b"-60", b"W6"]
    assert 1 <= len(ours.records) <= 2 and status["sent"] == 1 and status["updates"] == len(ours.records)
    assert status["heard"] == 1 and status["queued"] == 0 and status["dropped"] == 0
    assert not [fields for fields in ours.records if fields[0] == b"AA:00:00:00:00:24"]
    assert len(set(ours.counters)) == len(ours.counters) and 0 not in ours.counters
    beats = ours.heartbeats
    assert beats and all(dst == CORE and text == CAPABILITY for dst, _, text in beats)
    assert [counter for _, counter, _ in beats] == list(range(len(beats))) and len(beats) >= 8
    assert len(ours.asked) <= 6


def test_a_record_the_core_does_not_confirm_is_sent_again_with_a_new_counter_then_dropped():
    core = FakeCore()
    core.skip = {1}
    node, radio, reports = run_jcmk([core], core=CORE, limit=12.0)
    assert len(core.records) == 2 and core.records[0] == core.records[1] and len(set(core.counters)) == 2
    assert last_status(reports)["sent"] == 1 and last_status(reports)["dropped"] == 0
    core = FakeCore()
    core.skip = {1, 2, 3}
    node, radio, reports = run_jcmk([core], core=CORE, limit=25.0)
    assert len(core.records) == 3 and len(set(core.counters)) == 3
    status = last_status(reports)
    assert status["sent"] == 0 and status["dropped"] == 1 and status["state"] == "scanning"


def test_a_core_without_pager_support_still_gets_every_record_and_is_said():
    core = FakeCore(acks=False)
    node, radio, reports = run_jcmk([core], core=CORE, limit=40.0, networks=30)
    status = last_status(reports)
    assert status["state"] == "unconfirmed" and status["sent"] == 30 and status["records"] == len(core.records)
    assert 30 <= status["updates"] < status["records"]
    names = {fields[1] for fields in core.records}
    assert names == {b"net %d" % i for i in range(30)}
    assert len(core.records) < 30 * radiod.JCMK_SENDS


def test_an_encrypted_core_with_nodes_of_its_own_is_said_and_gets_nothing():
    core = FakeCore(encrypted=True, own=True)
    node, radio, reports = run_jcmk([core], core=CORE, limit=20.0)
    statuses = [body for kind, body in reports if kind == "status"]
    assert {status["state"] for status in statuses} == {"secure"}
    assert core.asked and not core.records and not statuses[-1]["sent"] and statuses[-1]["queued"] == 1
    core = FakeCore(encrypted=True, own=True, strict=True)
    node, radio, reports = run_jcmk([core], core=CORE, limit=40.0)
    assert last_status(reports)["state"] == "secure" and not core.records
    asks = [payload for _, payload, _ in radio.sent if payload[4] == radiod.CORE_REQUEST]
    assert len(core.asked) == 1 and 2 <= len(asks) <= 40 / radiod.JCMK_HEARTBEAT_GAP + 2


def test_an_encrypted_core_without_nodes_of_its_own_is_said_as_one_that_confirms_nothing():
    core = FakeCore(encrypted=True)
    node, radio, reports = run_jcmk([core], core=CORE, limit=60.0, networks=30)
    status = last_status(reports)
    assert status["state"] == "unconfirmed" and status["records"] == len(core.records)
    assert {fields[1] for fields in core.records} == {b"net %d" % i for i in range(30)}
    assert "encryption off" in jcmk_screen.WORDS[jcmk.UNCONFIRMED][1]


class SlowCore(Hook):
    """The fake radio with a core whose record confirmations come `delay` seconds late."""

    def __init__(self, cores, limit, delay, **hook):
        super().__init__(cores, limit, **hook)
        self.delay, self.later = delay, []

    def send(self, dst, payload):
        self.sent.append((dst, payload, self.freq))
        if self.freq == 2437:
            out = []
            for one in self.biscuits:
                one.heard(dst, payload, out)
            wait = self.delay if payload[4] == radiod.NODE_TEXT else 0.01
            self.later += [(self.now + wait, frame) for frame in out]
        return True

    def recv(self, timeout):
        due = self.now + max(timeout, 0.01)
        ready = [frame for at, frame in self.later if at <= due]
        self.later = [(at, frame) for at, frame in self.later if at > due]
        got = super().recv(timeout)
        return ready + got if self.freq == 2437 else got


def test_a_confirmation_after_the_wait_still_counts_while_the_node_is_on_channel_6():
    for delay in (0.05, 0.2, 0.28):
        core = FakeCore()
        radio = SlowCore([core], 60.0, delay, networks=20)
        reports = []
        node = radiod.JcmkNode(radio.tune, radio, lambda kind, body: reports.append((kind, body)),
                               set(radiod.ALL_6GHZ), core=CORE, clock=radio.clock)
        radio.node = node
        node.run()
        states = {body["state"] for kind, body in reports if kind == "status"}
        status = last_status(reports)
        assert states == {"scanning"}, (delay, states)
        assert status["sent"] == 20 and status["dropped"] == 0, (delay, status)
        assert len({fields[0] for fields in core.records}) == 20


def test_a_tune_that_fails_after_the_radio_moved_never_sends_off_channel_6():
    class Stuck(Hook):
        calls = 0

        def tune(self, freq):
            self.calls += 1
            if freq != 2437 and self.calls > 30 and self.tuned[-1] == 2437 and not getattr(self, "stuck", False):
                self.stuck, self.freq = True, freq
                self.tuned.append(freq)
                self.now += 10.0
                raise OSError("iw timed out")
            super().tune(freq)

    core = FakeCore()
    radio = Stuck([core], 30.0)
    node = radiod.JcmkNode(radio.tune, radio, lambda kind, body: None, set(radiod.ALL_6GHZ), core=CORE,
                           clock=radio.clock)
    radio.node = node
    node.run()
    assert radio.stuck and node.tune_failures == 1 and all(freq == 2437 for _, _, freq in radio.sent)


def test_the_link_drops_when_the_core_goes_quiet_and_comes_back_with_it():
    core = FakeCore()

    def quiet(radio):
        core.silent = True
        radio.at, radio.then = radio.now + 25, lambda radio: setattr(core, "silent", False)
    node, radio, reports = run_jcmk([core], core=CORE, limit=60.0, at=10.0, then=quiet)
    states = [body["state"] for kind, body in reports if kind == "status"]
    gone = states.index("searching")
    assert "scanning" in states[:gone] and "scanning" in states[gone:] and states[-1] == "scanning"
    assert all(freq == 2437 for _, _, freq in radio.sent)


def test_the_6ghz_channel_is_reported_while_the_node_scans_and_not_while_it_waits_for_the_core():
    core = FakeCore()

    def quiet(radio):
        core.silent = True
        radio.at, radio.then = radio.now + 25, lambda radio: setattr(core, "silent", False)
    node, radio, reports = run_jcmk([core], core=CORE, limit=60.0, at=10.0, then=quiet)
    states = [(body["state"], body["channel"]) for kind, body in reports if kind == "status"]
    scanning = [channel for state, channel in states if state == "scanning" and channel is not None]
    assert len(scanning) > 15 and set(scanning) <= set(radiod.ALL_6GHZ) and len(set(scanning)) > 5
    assert [state for state, _ in states].count("searching") > 10
    assert all(channel is None for state, channel in states if state != "scanning")
    gone = [state for state, _ in states].index("searching")
    assert all(channel is not None for _, channel in states[1:gone])


def test_a_core_picked_while_the_node_runs_is_joined():
    cores = [FakeCore(), FakeCore(OTHER)]
    node, radio, reports = run_jcmk(cores, limit=20.0, at=5.0, then=lambda radio: radio.node.pair(OTHER))
    states = [body["state"] for kind, body in reports if kind == "status"]
    assert states[0] == "pairing" and states[-1] == "scanning" and last_status(reports)["core"] == "30:ED:A0:61:7F:22"
    assert cores[1].records and not cores[0].records and not cores[0].heartbeats


def test_the_helper_runs_a_jcmk_node_with_its_core_and_changes_the_core_on_request(radios):  # noqa: F811
    sent = []
    _, sess = session(radios, sent)
    sockets = []
    sess.system.node_socket = lambda vif: sockets.append(QuietSocket(PAGER)) or sockets[-1]
    assert ask(sess, cmd="jcmk_node", vif="qmmon0")["ok"] is False
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    for bad in ({"core": "FF:FF:FF:FF:FF:FF"}, {"core": "ff:ff:ff:ff:ff:ff"}, {"core": "01:00:5e:00:00:01"},
                {"core": "30:ED:A0:5C:41:0B"}, {"core": "00:00:00:00:00:00"}, {"core": "30eda05c410b"},
                {"core": 5}, {"core": "30:ed:a0:5c:41:0b", "device": "pi"}, {"core": "30:ed:a0:5c:41:0b", "text": "x"}):
        assert ask(sess, cmd="jcmk_node", vif=vif, **bad)["ok"] is False, bad
    assert ask(sess, cmd="jcmk_pair", vif=vif, core="30:ed:a0:5c:41:0b")["error"] == "no JCMK node runs on this monitor"
    answer = ask(sess, cmd="jcmk_node", vif=vif, core="30:ed:a0:5c:41:0b")
    assert answer == {"ok": True, "channels": 2, "answers": True}
    node = sess.monitors[vif]["node"]
    assert isinstance(node, radiod.JcmkNode) and node.core == CORE and node.channels == {1, 33}
    assert ask(sess, cmd="biscuit_node", vif=vif, device="pi")["error"] == "the monitor is busy"
    assert ask(sess, cmd="jcmk_node", vif=vif)["error"] == "the monitor is busy"
    assert ask(sess, cmd="jcmk_pair", vif=vif, core="ff:ff:ff:ff:ff:ff")["error"] == "bad address"
    assert ask(sess, cmd="jcmk_pair", vif=vif, core="30:ed:a0:61:7f:22") == {"ok": True}
    assert node.wanted == OTHER
    deadline = time.monotonic() + 3
    while not any(m.startswith(b"B") for m in sent) and time.monotonic() < deadline:
        time.sleep(0.02)
    status = json.loads(next(m for m in sent if m.startswith(b"B"))[1:])
    assert status["kind"] == "status" and status["state"] in ("searching", "pairing")
    payloads = sockets[-1].sent
    assert payloads and all(p[4] == radiod.CORE_REQUEST and radiod.read_enow(p)[2] == CAPABILITY for p in payloads)
    assert (vif, 2437) in sess.system.hops and radios.links.get("qmack0") == "monitor"
    sess.restore()
    assert not node.is_alive() and sockets[-1].closed and vif not in sess.monitors


def test_the_helper_starts_a_jcmk_node_without_a_core_to_pick_one(radios):  # noqa: F811
    _, sess = session(radios)
    sess.system.node_socket = lambda vif: QuietSocket(PAGER)
    vif = ask(sess, cmd="monitor_start", iface="wlan2")["vif"]
    assert ask(sess, cmd="jcmk_node", vif=vif)["ok"]
    node = sess.monitors[vif]["node"]
    assert node.core is None and node.state == "pairing"
    sess.restore()


class FakeClient:
    def __init__(self, script=(), refuse=None):
        self.closed = threading.Event()
        self.biscuit = None
        self.requests = []
        self.script, self.refuse = list(script), refuse

    def request(self, cmd, timeout=None, **args):
        self.requests.append(dict(args, cmd=cmd))
        if cmd == self.refuse:
            raise helper_client.HelperError("unknown command")
        if cmd == "adapters":
            return {"adapters": ADAPTERS6}
        if cmd == "monitor_start":
            return {"vif": "qmmon0"}
        if cmd == "jcmk_node":
            def talk():
                for message in self.script:
                    time.sleep(0.02)
                    if self.biscuit and not self.closed.is_set():
                        self.biscuit(message)
            threading.Thread(target=talk, daemon=True).start()
            return {"channels": 59}
        if cmd == "jcmk_pair":
            return {}
        raise helper_client.HelperError("refused")

    def close(self):
        self.closed.set()


def test_the_link_starts_with_the_saved_core_or_lists_cores_and_pairs_through_the_helper():
    clients = []

    def opened(script=(), refuse=None):
        def connect():
            clients.append(FakeClient(script, refuse))
            return clients[-1], "ready", ""
        return connect
    link = jcmk.JcmkLink(connect=opened([{"kind": "status", "state": "pairing",
                                          "cores": [["30:ED:A0:5C:41:0B", -48], ["30:ED:A0:61:7F:22", None],
                                                    ["FF:FF:FF:FF:FF:FF", -20], ["x", 1], ["30:ED:A0:00:00:01", True]]}]))
    assert link.first == jcmk.PAIRING and link.start()
    assert wait_for(lambda: link.cores())
    assert clients[-1].requests[-1] == {"cmd": "jcmk_node", "vif": "qmmon0"}
    assert link.cores() == [("30:ED:A0:5C:41:0B", -48), ("30:ED:A0:61:7F:22", None)]
    assert not link.pair("ff:ff:ff:ff:ff:ff") and not link.pair("nonsense")
    assert link.pair("30:ED:A0:61:7F:22") and link.core == "30:ed:a0:61:7f:22" and link.state == jcmk.SEARCHING
    assert wait_for(lambda: clients[-1].requests[-1] == {"cmd": "jcmk_pair", "vif": "qmmon0",
                                                         "core": "30:ed:a0:61:7f:22"})
    link._message({"kind": "status", "state": "pairing", "cores": []})
    assert link.state == jcmk.SEARCHING and link.cores() == [] and not link.pair("30:ed:a0:5c:41:0b")
    link.stop(wait=True)
    assert link.state == biscuit.OFF and clients[-1].closed.is_set()
    link.connect = opened([{"kind": "status", "state": "scanning", "heard": 3}])
    assert link.first == jcmk.SEARCHING and link.start()
    assert wait_for(lambda: link.state == jcmk.SCANNING)
    assert clients[-1].requests[-1] == {"cmd": "jcmk_node", "vif": "qmmon0", "core": "30:ed:a0:61:7f:22"}
    link.stop(wait=True)
    link.connect = opened(refuse="jcmk_node")
    assert link.start()
    assert wait_for(lambda: link.state == biscuit.FAILED) and link.error == biscuit.OLD_HELPER


def test_a_saved_core_is_kept_only_when_it_is_one():
    saved = config.load(None if False else "/nonexistent/config.json")
    assert saved["jcmk_core"] == ""
    assert jcmk.core_address(" 30-ED-A0-5C-41-0B ") == "30:ed:a0:5c:41:0b"
    for bad in ("", None, 5, "ff:ff:ff:ff:ff:ff", "01:02:03:04:05:06", "00:00:00:00:00:00", "30:ed:a0:5c:41",
                "30:ed:a0:5c:41:0g"):
        assert jcmk.core_address(bad) == "", bad


def test_the_core_is_saved_with_the_settings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"jcmk_core": "30:ED:A0:5C:41:0B"}), encoding="utf-8")
    cfg = config.load(path)
    assert cfg["jcmk_core"] == "30:ed:a0:5c:41:0b"
    cfg["jcmk_core"] = "30:ed:a0:61:7f:22"
    config.save(cfg, path)
    assert json.loads(path.read_text(encoding="utf-8"))["jcmk_core"] == "30:ed:a0:61:7f:22"
    path.write_text(json.dumps({"jcmk_core": "ff:ff:ff:ff:ff:ff"}), encoding="utf-8")
    assert config.load(path)["jcmk_core"] == ""


class JLink(Link):
    """JCMK node mode in the state a test puts it in."""

    def __init__(self, state=biscuit.OFF, cores=(), **live):
        super().__init__(state, **live)
        self.core, self.listed, self.paired = "", list(cores), []

    def cores(self):
        return list(self.listed) if self.state == jcmk.PAIRING else []

    def pair(self, core):
        if self.state != jcmk.PAIRING:
            return False
        self.paired.append(core)
        self.core, self.state = jcmk.core_address(core), jcmk.SEARCHING
        return True

    def start(self):
        self.started += 1
        self.state = jcmk.SEARCHING if self.core else jcmk.PAIRING
        return True


def test_the_jcmk_screen_pairs_once_and_starts_with_that_core_after(device, tmp_path, drawn):
    app = make_app(tmp_path)
    app.jcmk = JLink()
    app.open("Node")
    app.screen.index = next(i for i, entry in enumerate(node_screen.ENTRIES) if entry[0] == "jcmk")
    assert node_screen.value(app, "jcmk") == ("Off", gfx.MUTED)
    look(app)
    press(app, "ENTER")
    assert isinstance(app.screen, jcmk_screen.JcmkNode)
    look(app)
    text = screen_text(app, drawn)
    assert "JCMK Node" in text and "encryption off" in text.replace("\n", " ")
    press(app, "P")
    assert app.cfg["jcmk_core"] == ""
    press(app, "ENTER")
    assert app.jcmk.started == 1 and app.jcmk.state == jcmk.PAIRING and app.jcmk.core == ""
    look(app)
    assert "Looking for cores" in screen_text(app, drawn)
    press(app, "ENTER")
    assert app.jcmk.paired == [] and app.toast_text == "No core has answered yet."
    app.jcmk.listed = [("30:ED:A0:5C:41:0B", -48), ("30:ED:A0:61:7F:22", -77)]
    look(app)
    text = screen_text(app, drawn)
    assert "30:ED:A0:5C:41:0B" in text and "30:ED:A0:61:7F:22" in text
    press(app, "DOWN")
    app.jcmk.listed.reverse()
    look(app)
    app.jcmk.listed = [("30:ED:A0:5C:41:0B", -48)]
    press(app, "ENTER")
    assert app.jcmk.paired == [] and app.toast_text == jcmk_screen.GONE
    app.jcmk.listed = [("30:ED:A0:61:7F:22", -77), ("30:ED:A0:5C:41:0B", -48)]
    press(app, "UP")
    look(app)
    app.jcmk.listed = []
    press(app, "ENTER")
    assert app.jcmk.paired == [] and app.toast_text == jcmk_screen.GONE
    look(app)
    app.jcmk.listed = [("30:ED:A0:00:00:09", -30)]
    press(app, "ENTER")
    assert app.jcmk.paired == [] and app.toast_text == "No core has answered yet."
    app.jcmk.listed = [("30:ED:A0:61:7F:22", -77), ("30:ED:A0:5C:41:0B", -48)]
    look(app)
    app.jcmk.listed.append(("30:ED:A0:00:00:09", -30))
    press(app, "ENTER")
    assert app.jcmk.paired == ["30:ED:A0:61:7F:22"] and app.cfg["jcmk_core"] == "30:ed:a0:61:7f:22"
    assert config.load(tmp_path / "config.json")["jcmk_core"] == "30:ed:a0:61:7f:22"
    app.jcmk.state = jcmk.SCANNING
    app.jcmk.live = {"heard": 96, "sent": 88, "updates": 263, "queued": 4, "channel": 53}
    look(app)
    text = screen_text(app, drawn)
    assert "Scanning" in text and "30:ED:A0:61:7F:22" in text
    assert node_screen.value(app, "jcmk") == ("Scanning", gfx.GREEN)
    for state in (jcmk.SEARCHING, jcmk.SECURE, jcmk.UNCONFIRMED):
        app.jcmk.state = state
        look(app)
    press(app, "P")
    assert app.cfg["jcmk_core"] == "30:ed:a0:61:7f:22" and app.toast_text == jcmk_screen.RUNNING
    press(app, "ENTER")
    assert app.jcmk.state == biscuit.OFF
    look(app)
    assert "30:ED:A0:61:7F:22" in " ".join(drawn)
    app.jcmk.core = ""
    press(app, "ENTER")
    assert app.jcmk.started == 2 and app.jcmk.core == "30:ed:a0:61:7f:22" and app.jcmk.state == jcmk.SEARCHING
    press(app, "S")
    assert app.jcmk.state == biscuit.OFF
    act(app, "New core")
    assert app.cfg["jcmk_core"] == "" and app.toast_text == jcmk_screen.FORGOTTEN
    app.jcmk.state, app.jcmk.error = biscuit.FAILED, helper_client.words("missing", diy=bool(app.square))
    look(app)
    said(device, drawn, [])


def test_one_node_mode_runs_at_a_time_and_each_holds_back_a_wardrive(device, tmp_path, monkeypatch):
    app = make_app(tmp_path)
    face = gfx.font("bold", 10) if app.square is None else app.square.small
    app.biscuit, app.jcmk = Link(biscuit.SCANNING), JLink()
    app.push(jcmk_screen.JcmkNode())
    press(app, "ENTER")
    assert app.jcmk.started == 0 and app.toast_text == biscuit_screen.OTHER % "Biscuit"
    assert " ".join(drawn_in(app, monkeypatch, gfx.AMBER, face)) == biscuit_screen.OTHER % "Biscuit"
    app.biscuit, app.jcmk = Link(), JLink(jcmk.SCANNING)
    app.push(biscuit_screen.BiscuitNode())
    press(app, "ENTER")
    assert app.biscuit.started == 0 and app.toast_text == biscuit_screen.OTHER % "JCMK"
    on = NODE_ON % ("JCMK", "JCMK") if app.square else NODE_ON_SHORT % "JCMK"
    for start in (app.start_wardrive, app.start_recon):
        app.home()
        start()
        assert not app.wardriving and not app.recon_running and app.toast_text == on
        assert " ".join(drawn_in(app, monkeypatch, gfx.AMBER, face)).replace("\u00a0", " ") == on
    app.jcmk = JLink()
    app.start_wardrive()
    app.push(jcmk_screen.JcmkNode())
    press(app, "ENTER")
    assert app.jcmk.started == 0 and app.toast_text == biscuit_screen.BUSY % "the wardrive"
    app.stop_wardrive()


def test_the_node_menu_opens_each_entry_and_says_what_each_does(device, tmp_path, drawn):
    app = make_app(tmp_path, country_set=True)
    app.biscuit, app.jcmk = Link(), JLink()
    kinds = {"nodes": screens.Nodes, "flash": screens.FlashTargets, "biscuit": biscuit_screen.BiscuitNode,
             "jcmk": jcmk_screen.JcmkNode}
    for index, (key, label, icon, line) in enumerate(node_screen.ENTRIES):
        app.open("Node")
        press(app, *["DOWN"] * index)
        look(app)
        text = screen_text(app, drawn)
        assert label in text and (line in text or app.square is not None)
        if app.square is None:
            assert node_screen.HELP[key] in text
        press(app, "ENTER")
        assert isinstance(app.screen, kinds[key]) and len(app.stack) == 3, key
        press(app, "ESC")
        assert isinstance(app.screen, node_screen.NodeMenu)
    said(device, drawn, [])


def test_the_node_tile_says_what_runs_or_how_many_nodes_there_are(tmp_path):
    app = make_app(tmp_path)
    app.biscuit, app.jcmk = Link(), JLink()
    assert node_screen.tile(app) == (node_screen.IDLE, gfx.MUTED)
    app.cfg["nodes"] = [{"id": "dc5475c8a1b2", "name": "Mast", "ble": False}]
    assert node_screen.tile(app) == ("1 node", gfx.MUTED)
    app.jcmk = JLink(jcmk.SCANNING)
    assert node_screen.tile(app) == ("Scanning", gfx.GREEN)
    app.jcmk = JLink(jcmk.PAIRING)
    assert node_screen.tile(app) == ("Pick a core", gfx.AMBER)
    app.jcmk = JLink(biscuit.FAILED)
    assert node_screen.tile(app) == ("Stopped", gfx.AMBER)
    app.biscuit, app.jcmk = Link(biscuit.FAILED), JLink(jcmk.SCANNING)
    assert node_screen.tile(app) == ("Scanning", gfx.GREEN)


def test_the_jcmk_logo_is_white_art_and_both_logos_fit_the_tile():
    shape = gfx.image(icons.JCMK_LOGO)
    assert shape.size == (160, 160) and shape.mode == "RGBA" and "jcmk-logo.png" in gfx.WHITE_ART
    assert {pixel[:3] for pixel in shape.getdata() if pixel[3]} == {(255, 255, 255)}
    for size in (14, 18, 23, 26, 48):
        mask = icons.jcmk(size)
        assert mask.size == (size, size) and mask.getextrema()[1] == 255
        assert icons.render("jcmk", size, gfx.TEXT).getchannel("A").tobytes() == mask.tobytes()
    assert icons.width("node", 26) == 26 * 2 + icons.gap(26) <= 75 - 3 - 14
    assert icons.width("chip", 18) == 18


def test_the_jcmk_screens_draw_in_every_theme(tmp_path):
    for theme in gfx.THEMES:
        app = make_app(tmp_path / theme, theme=theme)
        gfx.set_theme(theme)
        app.jcmk = JLink(jcmk.PAIRING, cores=[("30:ED:A0:5C:41:0B", -48)])
        for screen in (node_screen.NodeMenu(), jcmk_screen.JcmkNode()):
            app.push(screen)
            app.compose()
        app.jcmk.state = jcmk.SCANNING
        app.compose()
    gfx.set_theme("dark")


def test_records_reach_the_core_through_the_real_frame_parser():
    core = FakeCore()
    node, radio, reports = run_jcmk([core], core=CORE, limit=12.0)
    sent = [radiod.read_enow(payload) for dst, payload, _ in radio.sent if dst == CORE]
    texts = [text for kind, _, text in sent if kind == radiod.NODE_TEXT]
    assert texts and all(struct.unpack_from("<H", radiod.enow(radiod.NODE_TEXT, 1, t), 9)[0] == len(t) for t in texts)


def test_an_adapter_pulled_out_during_node_mode_is_said_in_plain_words_and_ok_starts_again(device, tmp_path,
                                                                                           monkeypatch):
    app = make_app(tmp_path)
    for error in ("OSError: [Errno 100] Network is down", "OSError: [Errno 19] No such device"):
        for name, link, screen, client in (("biscuit", biscuit.BiscuitLink, biscuit_screen.BiscuitNode, BiscuitClient),
                                           ("jcmk", jcmk.JcmkLink, jcmk_screen.JcmkNode, FakeClient)):
            def connect(script=({"kind": "error", "error": error},), client=client):
                return client(script), "ready", ""
            setattr(app, name, link(connect=connect))
            app.push(screen())
            press(app, "ENTER")
            assert wait_for(lambda: getattr(app, name).state == biscuit.FAILED)
            assert getattr(app, name).error == biscuit.GONE
            assert " ".join(drawn_in(app, monkeypatch, gfx.RED)) == biscuit.GONE
            getattr(app, name).connect = lambda client=client: (client(), "ready", "")
            press(app, "ENTER")
            assert wait_for(lambda: getattr(app, name).state in (biscuit.SEARCHING, jcmk.PAIRING))
            getattr(app, name).stop(wait=True)
            app.home()
