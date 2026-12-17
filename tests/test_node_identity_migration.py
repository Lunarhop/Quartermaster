"""Identity corrections preserve settings only with a verified, bound native-USB update."""

import json
import threading

import pytest

from quartermaster.nodes import esp32, flasher
from quartermaster.system import config, hardware
from quartermaster.ui import gfx, screens
from quartermaster.ui.app import FlashJob
from quartermaster.ui.screens import nodes as node_screen
from tests.fakes import Clock, FakeAir, FakeFlasher, FakeHub, FakeNode, line_xor
from tests.test_nodes import BRIDGE, NATIVE, Rig
from tests.test_ui import node_app, press

OLD, NEW, OTHER, AIR = "a0b1c2feffd3", "a0b1c2d3e4f5", "a0b1c2d3ffff", "b0b1c2d3e4f5"
VERSION = "1.3.1-test"
KEY = "12" * 16


@pytest.fixture(autouse=True)
def ports_released():
    yield
    hardware._held.clear()
    hardware._marks.clear()


def frame(body):
    return ("@%s*%02X\n" % (body, line_xor(body))).encode()


class IdentityNode(FakeNode):
    legacy = None

    def _hello(self):
        if self.legacy is not None:
            self._emit("I", "1", self.node_id, self.legacy, "efuse6", seq=False)
        super()._hello()

    def corrected(self, identity=NEW, legacy=OLD, firmware=VERSION):
        self.node_id, self.legacy, self.firmware = identity, legacy, firmware
        self.out.clear()
        self.commands.clear()
        self._hello()


def setup(tmp_path, *, board="c5-8mb", native=True, allow_scout=True, extra=()):
    entry = {"id": OLD, "name": "My Scout", "ble": True, "wifi_band": "5", "led": "gpio,27,1"}
    device = IdentityNode(OLD, board=board)
    port = ("303a:1001", NATIVE, device) if native else ("1a86:55d4", BRIDGE, device)
    rig = Rig(tmp_path, {"ttyACM0": port}, {"nodes": [entry, *extra], "cluster_key": KEY},
              allow_scout=allow_scout)
    requests = []
    rig.manager.on_identity = requests.append
    rig.manager.scan()
    rig.settle()
    return rig, device, requests


def update(rig, device, *, verified=True, firmware=VERSION):
    ticket = rig.manager.identity_update(OLD)
    path = rig.manager.release(OLD)
    device.corrected(firmware=firmware)
    if verified:
        rig.manager.verified_identity_update(ticket, VERSION)
    rig.manager.take_back(path)
    rig.manager.scan()
    return ticket, path


def test_optional_metadata_is_unsequenced_and_hello_stays_compatible():
    clock = Clock()
    link = esp32.NodeLink("/dev/ttyACM0", None, clock=clock)
    hello = "H,1,%s,%s,1.0,8,0,c5-8mb,wifi24+wifi5+ble,US,0,idle" % (NEW, VERSION)
    link._take(frame("I,1,%s,%s,efuse6" % (NEW, OLD)) + frame(hello), clock())
    assert link.identity == {"factory": NEW, "legacy": OLD}
    assert link.node_id == NEW and link.bad == link.lost == 0 and link.seq is None
    assert len(hello.split(",")) == 12 and esp32.hello_record(hello.split(","))["id"] == NEW
    link._take(frame(hello), clock())
    assert link.identity is None and link.bad == 0


@pytest.mark.parametrize("metadata", [
    "I,2,%s,%s,efuse6" % (NEW, OLD), "I,1,%s,%s,unknown" % (NEW, OLD),
    "I,1,%s,%s,efuse6,extra" % (NEW, OLD), "I,1,short,%s,efuse6" % OLD,
    "I,1,%s,%s,efuse6" % (NEW.upper(), OLD),
])
def test_bad_metadata_cannot_be_used_but_old_hello_still_works(metadata):
    link = esp32.NodeLink("/dev/ttyACM0", None, clock=Clock())
    link._take(frame(metadata) + frame("H,1,%s,1.3.1,1.0,8,0,c5,wifi24,US,0,idle" % NEW), 0)
    assert link.identity is None and link.node_id == NEW and link.bad == 1


@pytest.mark.parametrize("between", [b"bad line\n", b"@broken*00\n", frame("A,1,HELLO,ok,"),
                                    frame("R,%s,@irrelevant" % AIR)])
def test_identity_must_immediately_precede_matching_hello(between):
    link = esp32.NodeLink("/dev/ttyACM0", None, clock=Clock())
    link._take(frame("I,1,%s,%s,efuse6" % (NEW, OLD)) + between +
               frame("H,1,%s,1.3.1,1.0,8,0,c5,wifi24,US,0,idle" % NEW), 0)
    assert link.identity is None


@pytest.mark.parametrize("board", ["c5", "c5-8mb", "stamp-c5", "c6", "scout-c5"])
def test_verified_update_preserves_every_setting_and_saves_before_commands(tmp_path, board):
    rig, device, requests = setup(tmp_path, board=board, extra=[{"id": AIR, "wireless": True, "name": "Remote"}])
    before = rig.manager.entries()
    update(rig, device)
    assert len(requests) == 1 and rig.manager.entries() == before
    assert not any(command in device.commands for command in ("LED", "PLAN", "START", "HUB"))
    writes = []

    def save(entries):
        assert rig.manager.entries() == before
        assert rig.manager.key == KEY
        writes.append(entries)
        return True

    assert rig.manager.commit_identity(requests[0], save)
    expected = [dict(before[0], id=NEW), before[1]]
    if board == "scout-c5":
        expected[0]["board"] = "scout-c5"
    assert rig.manager.entries() == writes[0] == expected and rig.manager.key == KEY
    assert OLD not in rig.manager.identity_errors and NEW not in rig.manager.identity_errors
    rig.settle()
    assert "LED" in device.commands


@pytest.mark.parametrize("kind", ["write_failed", "external_flash", "bridge", "wrong_version", "stale", "twins",
                                  "canonical_exists", "entry_edited", "wrong_board", "wrong_legacy", "wrong_route"])
def test_ambiguous_or_unverified_correction_keeps_original_entries(tmp_path, kind):
    extra = [{"id": NEW, "name": "Existing remote", "wireless": True}] if kind == "canonical_exists" else []
    rig, device, requests = setup(tmp_path, native=kind != "bridge", extra=extra)
    ticket = rig.manager.identity_update(OLD)
    path = rig.manager.release(OLD)
    if kind == "stale":
        rig.clock.advance(901)
    if kind == "entry_edited":
        rig.manager.configured[0]["name"] = "Edited during update"
    if kind not in ("write_failed", "external_flash"):
        rig.manager.verified_identity_update(ticket, VERSION)
    device.corrected(legacy=OTHER if kind == "wrong_legacy" else OLD,
                     firmware="wrong" if kind == "wrong_version" else VERSION)
    if kind == "wrong_board":
        device.board = "c6"
        device.out.clear()
        device._hello()
    rig.manager.take_back(path)
    if kind == "twins":
        rig.manager.twins["/other/physical/device"] = OLD
    if kind == "wrong_route":
        route = rig.by_id / NATIVE
        route.rename(rig.by_id / (NATIVE + "-different-device"))
    before = rig.manager.entries()
    rig.manager.scan()
    assert requests == [] and rig.manager.entries() == before and rig.manager.key == KEY
    assert rig.manager.node(OLD)["error"] == esp32.IDENTITY_REVIEW
    assert "FORGET" not in device.commands and "ADMIT" not in device.commands


def test_seen_duplicate_legacy_id_disables_migration_ticket(tmp_path):
    rig, _, _ = setup(tmp_path)
    rig.manager.twins["/second/device"] = OLD
    assert rig.manager.identity_update(OLD) is None


@pytest.mark.parametrize("mutation", ["canonical_added", "entry_removed", "key_changed", "disconnected",
                                      "alias_collision"])
def test_delayed_callback_rechecks_every_binding(tmp_path, mutation):
    rig, device, requests = setup(tmp_path)
    update(rig, device)
    if mutation == "canonical_added":
        rig.manager.configured.append({"id": NEW, "name": "Other", "ble": False})
    elif mutation == "entry_removed":
        rig.manager.configured.clear()
    elif mutation == "key_changed":
        rig.manager.key = "34" * 16
    elif mutation == "alias_collision":
        other = esp32.NodeLink("/another", None, clock=rig.clock)
        other.identity = {"factory": OTHER, "legacy": OLD}
        rig.manager.links[OTHER] = other
    else:
        rig.manager.links[NEW].stop()
    before, key = rig.manager.entries(), rig.manager.key
    saved = []
    assert not rig.manager.commit_identity(requests[0], lambda entries: saved.append(entries) or True)
    assert not saved and rig.manager.entries() == before and rig.manager.key == key


def test_failed_save_keeps_transaction_and_reconnect_can_retry(tmp_path):
    rig, device, requests = setup(tmp_path)
    before = rig.manager.entries()
    update(rig, device)
    assert not rig.manager.commit_identity(requests[0], lambda entries: False)
    assert rig.manager.entries() == before and rig.manager.node(NEW)["error"] == esp32.IDENTITY_SAVE_FAILED
    rig.manager.links[NEW].stop()
    device.out.clear()
    rig.clock.advance(2)
    rig.manager.scan()
    assert len(requests) == 2
    assert rig.manager.commit_identity(requests[1], lambda entries: True)


@pytest.mark.parametrize("allow_scout", [False, True])
def test_scout_host_platform_cannot_be_enabled_by_metadata(tmp_path, allow_scout):
    rig, device, requests = setup(tmp_path, board="scout-c5", allow_scout=allow_scout)
    ticket, _ = update(rig, device)
    assert bool(ticket) is allow_scout and bool(requests) is allow_scout
    if not allow_scout:
        assert rig.manager.node(NEW)["error"] == esp32.SCOUT_PLATFORM
        assert rig.manager.found() == []


def test_corrected_air_hello_matches_outer_mac_without_migrating_wireless_settings():
    hub = esp32.NodeLink("/dev/ttyACM0", None, clock=Clock())
    air = esp32.AirLink(NEW, hub, clock=Clock())
    air._take(frame("I,1,%s,%s,efuse6" % (NEW, OLD)) +
              frame("H,1,%s,1.3.1,1.0,8,0,c5,wifi24+espnow,US,0,idle" % NEW), 0)
    assert air.node_id == NEW and air.hello["id"] == NEW and air.bad == 0
    air._take(frame("H,1,%s,1.3.0,1.0,8,0,c5,wifi24+espnow,US,0,idle" % OLD), 0)
    assert air.bad == 1 and air.node_id == NEW


@pytest.mark.parametrize("outcome", ["ok", "restart", "write_failed", "first"])
def test_flash_job_registers_only_verified_application_updates(tmp_path, outcome):
    rig, _, _ = setup(tmp_path)

    class Flash(FakeFlasher):
        def install(self, manifest_path, mode="first", progress=None):
            if outcome == "write_failed":
                raise flasher.FlashError(flasher.LOST)
            super().install(manifest_path, mode, progress)
            if outcome == "restart":
                raise flasher.RestartNeeded()

    path = rig.manager.node(OLD)["port"]
    target = {"node": OLD, "path": path, "native": True, "configured": True}
    job = FlashJob(rig.manager, target, "first" if outcome == "first" else "update", Flash([]))
    job.run()
    assert bool(rig.manager.identity_updates) is (outcome in ("ok", "restart"))
    assert job.state == ("failed" if outcome == "write_failed" else "done")


@pytest.mark.parametrize("save_ok", [True, False])
def test_ui_persists_config_before_adopting_new_id(tmp_path, monkeypatch, save_ok):
    device = IdentityNode(OLD, board="c5-8mb")
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, device)}, configured=(OLD,))
    before = rig.manager.entries()
    original = config.save

    def save(cfg, path):
        assert rig.manager.entries() == before and app.cfg["nodes"] == before
        if not save_ok:
            raise OSError("full disk")
        original(cfg, path)

    monkeypatch.setattr(config, "save", save)
    update(rig, device)
    assert rig.manager.entries() == before
    app.step(0)
    assert rig.manager.entries()[0]["id"] == (NEW if save_ok else OLD)
    assert app.cfg["nodes"] == rig.manager.entries()
    if save_ok:
        assert json.loads((tmp_path / "config.json").read_text())["nodes"][0]["id"] == NEW


def test_identity_review_is_visible_and_flash_screen_does_not_offer_a_silent_duplicate(tmp_path):
    rig, device, _ = setup(tmp_path)
    _, path = update(rig, device, verified=False)
    target = {"node": OLD, "path": path, "native": True, "configured": True}
    job = FlashJob(rig.manager, target, "update", FakeFlasher([]))
    job.state = "done"
    app = type("App", (), {"nodes": rig.manager})()
    screen = screens.Flashing(job)
    assert screen.offer(app)[0] == "review"
    assert "Saved node settings kept" in screen.words(app)[1][0]
    assert node_screen.node_word(rig.manager.node(OLD))[0] == "Review identity"


@pytest.mark.parametrize("native", [True, False])
def test_external_update_has_only_an_explicit_repair_path(tmp_path, native):
    rig, device, _ = setup(tmp_path, native=native)
    before = rig.manager.entries()
    update(rig, device, verified=False)
    request = rig.manager.identity_repair(NEW)
    assert request is not None and request["manual"] and request["ticket"]["entry"] == before[0]
    assert rig.manager.entries() == before
    assert rig.manager.commit_identity(request, lambda entries: True)
    assert rig.manager.entries() == [dict(before[0], id=NEW)] and rig.manager.key == KEY


@pytest.mark.parametrize("ambiguous", ["old_connected", "alias_collision", "canonical_configured", "wireless_old",
                                      "top_uart", "unsupported_scout", "recording", "twins"])
def test_manual_repair_refuses_ambiguity_or_unsupported_transport(tmp_path, ambiguous):
    rig, device, _ = setup(tmp_path)
    update(rig, device, verified=False)
    manager = rig.manager
    if ambiguous == "old_connected":
        manager.links[OLD] = esp32.NodeLink("/another", None, clock=rig.clock)
    elif ambiguous == "alias_collision":
        other = esp32.NodeLink("/another", None, clock=rig.clock)
        other.identity = {"factory": OTHER, "legacy": OLD}
        manager.links[OTHER] = other
    elif ambiguous == "canonical_configured":
        manager.configured.append({"id": NEW, "name": "Wireless", "ble": False, "wireless": True})
    elif ambiguous == "wireless_old":
        manager.configured[0]["wireless"] = True
    elif ambiguous == "top_uart":
        manager.top_real = manager.links[NEW].real
    elif ambiguous == "unsupported_scout":
        manager.links[NEW].hello["board"] = "scout-c5"
        manager.allow_scout = False
    elif ambiguous == "recording":
        manager.owner = object()
    else:
        manager.twins["/another"] = OLD
    before = manager.entries()
    assert manager.identity_repair(NEW) is None and manager.entries() == before


@pytest.mark.parametrize("changed", ["entry", "key", "port", "greeting", "disconnected", "expired"])
def test_manual_confirmation_rechecks_the_selected_board_and_config(tmp_path, changed):
    rig, device, _ = setup(tmp_path)
    update(rig, device, verified=False)
    manager = rig.manager
    request = manager.identity_repair(NEW)
    if changed == "entry":
        manager.configured[0]["ble"] = False
    elif changed == "key":
        manager.key = "34" * 16
    elif changed == "port":
        manager.links[NEW].path = "/another"
    elif changed == "greeting":
        manager.links[NEW].hello["firmware"] = "different"
    elif changed == "expired":
        rig.clock.advance(901)
    else:
        manager.links[NEW].stop()
    saved, before = [], manager.entries()
    assert not manager.commit_identity(request, lambda entries: saved.append(entries) or True)
    assert not saved and manager.entries() == before


@pytest.mark.parametrize("confirm", [False, True])
def test_manual_ui_requires_confirmation_of_name_id_and_current_port(tmp_path, confirm):
    device = IdentityNode(OLD, board="c5-8mb")
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, device)}, configured=(OLD,))
    rig.manager.rename(OLD, "W" * config.NODE_NAME_MAX)
    update(rig, device, verified=False)
    app.open_nodes(NEW)
    assert app.screen.hints(app)[0] == ("OK", "Review")
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    assert OLD in app.screen.detail and NEW in app.screen.detail and "ttyACM0" in app.screen.detail
    assert app.screen.action == "Use settings" and app.screen.choice == 0
    assert len(gfx.Canvas().wrap(app.screen.detail, gfx.W - 96, gfx.font("ui", 9))) <= 4
    if confirm:
        press(app, "RIGHT", "ENTER")
    else:
        press(app, "ENTER")
    assert rig.manager.entries()[0]["id"] == (NEW if confirm else OLD)


def test_hub_identity_change_keeps_actual_radio_peers_and_cluster_key(tmp_path):
    class Hub(FakeHub):
        corrected = False

        def _hello(self):
            wire_id = self.node_id if self.corrected else OLD
            if self.corrected:
                self._emit("I", "1", self.node_id, OLD, "efuse6", seq=False)
            self._emit("H", "1", wire_id, VERSION if self.corrected else "1.3.0", "1.0", "8", "0",
                       "c5-8mb", self.caps, "US", "0", "idle", seq=False)

    remote = FakeAir(AIR)
    remote.hub = NEW
    hub = Hub(NEW, airs=[remote])
    hub.saved_key, hub.admitted = KEY, {AIR: None}
    cfg = {"cluster_key": KEY, "nodes": [{"id": OLD, "name": "My hub", "hub": True},
                                         {"id": AIR, "name": "Remote", "wireless": True}]}
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, hub)}, cfg)
    requests = []
    rig.manager.on_identity = requests.append
    rig.manager.scan()
    rig.settle()
    before = rig.manager.entries()
    ticket = rig.manager.identity_update(OLD)
    path = rig.manager.release(OLD)
    hub.corrected = True
    hub.out.clear()
    hub.reset()
    hub.hub_commands.clear()
    rig.manager.verified_identity_update(ticket, VERSION)
    rig.manager.take_back(path)
    rig.manager.scan()
    assert rig.manager.commit_identity(requests[0], lambda entries: True)
    rig.settle(2)
    assert rig.manager.entries() == [dict(before[0], id=NEW), before[1]]
    assert hub.node_id == NEW and remote.hub == NEW and set(hub.admitted) == {AIR}
    assert hub.saved_key == rig.manager.key == KEY
    assert ("HUB", "6", KEY) in hub.hub_commands
    assert not any(command[0] in ("PAIR", "ADMIT", "FORGET", "UNPAIR", "USB") for command in hub.hub_commands)
    assert rig.manager.node(AIR)["connected"]


def greeting(link, *, node_id=None, board=None, firmware=None):
    hello = link.hello
    return frame(
        "H,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s" %
        (hello["protocol"], node_id or hello["id"], firmware or hello["firmware"], hello["chip"],
         hello["flash_mb"], hello["psram_mb"], board or hello["board"], "+".join(hello["capabilities"]),
         hello["country"], hello["plan"], hello["state"]))


def test_board_replaced_during_save_cannot_rekey_live_link_or_corrupt_saved_entry(tmp_path):
    rig, device, requests = setup(tmp_path)
    update(rig, device)
    link = requests[0]["link"]
    saved = []

    def save(entries):
        saved.append(entries)
        # Simulate a bridge/module replacement just as a settings write completes.
        link._take(greeting(link, node_id=OTHER), rig.clock())
        return True

    assert rig.manager.commit_identity(requests[0], save)
    assert rig.manager.entries() == saved[0] and saved[0][0]["id"] == NEW
    assert link.closed and NEW not in rig.manager.links and OTHER not in rig.manager.links
    assert rig.manager.key == KEY


def test_greeting_reader_waits_for_atomic_identity_save_without_deadlocking(tmp_path):
    rig, device, requests = setup(tmp_path)
    update(rig, device)
    link = requests[0]["link"]
    data = greeting(link, firmware="next-greeting")
    saving, finish_save, greeting_started, greeting_done = (threading.Event() for _ in range(4))
    results = []

    def save(entries):
        saving.set()
        assert finish_save.wait(2)
        return True

    def receive():
        greeting_started.set()
        link._take(data, rig.clock())
        greeting_done.set()

    commit = threading.Thread(target=lambda: results.append(rig.manager.commit_identity(requests[0], save)))
    reader = threading.Thread(target=receive)
    commit.start()
    try:
        assert saving.wait(2)
        reader.start()
        assert greeting_started.wait(2)
        assert not greeting_done.wait(0.05)
        assert link.hello["firmware"] == VERSION
    finally:
        finish_save.set()
        commit.join(2)
        if reader.ident is not None:
            reader.join(2)
    assert not commit.is_alive() and not reader.is_alive() and results == [True]
    assert greeting_done.is_set() and link.hello["firmware"] == "next-greeting"


def test_late_scout_profile_is_reprobed_and_cannot_keep_a_diy_scan_plan(tmp_path):
    rig, device, _ = setup(tmp_path, allow_scout=False)
    manager = rig.manager
    manager.attach(object(), lambda *args: None)
    rig.settle()
    assert OLD in manager.plans
    link = manager.links[OLD]
    link._take(greeting(link, board="scout-c5"), rig.clock())
    assert link.closed and OLD not in manager.links and OLD not in manager.plans
    device.board = "scout-c5"
    device.out.clear()
    rig.clock.advance(2)
    manager.scan()
    assert manager.node(OLD)["error"] == esp32.SCOUT_PLATFORM
    assert OLD not in manager.plans and manager.found() == []


@pytest.mark.parametrize("verified", [False, True])
def test_later_metadata_is_classified_once_when_first_greeting_was_incomplete(tmp_path, verified):
    rig, device, requests = setup(tmp_path)
    ticket = rig.manager.identity_update(OLD)
    path = rig.manager.release(OLD)
    device.corrected(legacy=None)
    if verified:
        rig.manager.verified_identity_update(ticket, VERSION)
    rig.manager.take_back(path)
    rig.manager.scan()
    assert rig.manager.links[NEW].identity is None and not requests
    for _ in range(2):
        device.legacy = OLD
        device._hello()
        rig.manager.pump()
    if verified:
        assert len(requests) == 1 and rig.manager.node(NEW)["error"] == esp32.IDENTITY_SAVING
        assert not rig.manager.commit_identity(requests[0], lambda entries: False)
        device._hello()
        rig.manager.pump()
        assert len(requests) == 1 and rig.manager.node(NEW)["error"] == esp32.IDENTITY_SAVE_FAILED
    else:
        assert not requests and rig.manager.node(NEW)["error"] == esp32.IDENTITY_REVIEW
        assert rig.manager.identity_repair(NEW) is not None


@pytest.mark.parametrize("role", ["hub", "last_hub"])
def test_identity_repair_never_generates_a_replacement_for_a_missing_hub_key(tmp_path, role):
    device = IdentityNode(NEW, board="c5-8mb", caps="wifi24+wifi5+ble+espnow", firmware=VERSION)
    device.legacy = OLD
    device.out.clear()
    device._hello()
    cfg = {"nodes": [{"id": OLD, "name": "Saved hub", role: True},
                     {"id": AIR, "name": "Remote", "wireless": True}]}
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, device)}, cfg)
    before = rig.manager.entries()
    rig.manager.scan()
    assert rig.manager.identity_repair(NEW) is None
    assert rig.manager.entries() == before and rig.manager.key is None
    rig.settle()
    assert "HUB" not in device.commands and "FORGET" not in device.commands


@pytest.mark.parametrize("role", ["hub", "last_hub"])
def test_auto_migration_ticket_requires_saved_hub_key(tmp_path, role):
    rig, _, _ = setup(tmp_path)
    rig.manager.configured[0][role] = True
    rig.manager.key = None
    assert rig.manager.identity_update(OLD) is None


@pytest.mark.parametrize("method", ["remove", "configure"])
def test_removing_saved_legacy_entry_clears_review_and_allows_normal_add(tmp_path, method):
    rig, device, _ = setup(tmp_path)
    update(rig, device, verified=False)
    assert rig.manager.node(NEW)["error"] == esp32.IDENTITY_REVIEW
    if method == "remove":
        rig.manager.remove(OLD)
    else:
        rig.manager.configure({"nodes": []})
    assert rig.manager.node(NEW)["error"] == ""
    assert rig.manager.identity_repair(NEW) is None
    rig.manager.add(NEW, "New scanner")
    assert rig.manager.entries()[0]["id"] == NEW


def test_legacy_alias_does_not_mask_unrelated_wireless_entry_status(tmp_path):
    device = IdentityNode(NEW, board="c5-8mb", firmware=VERSION)
    device.legacy = OLD
    device.out.clear()
    device._hello()
    cfg = {"nodes": [{"id": OLD, "name": "Unrelated remote", "wireless": True}]}
    rig = Rig(tmp_path, {"ttyACM0": ("303a:1001", NATIVE, device)}, cfg)
    before = rig.manager.entries()
    error = rig.manager.node(OLD)["error"]
    rig.manager.scan()
    assert rig.manager.entries() == before
    assert rig.manager.node(OLD)["error"] == error == esp32.NO_HUB_SET
    assert rig.manager.node(NEW)["error"] == "" and rig.manager.identity_repair(NEW) is None


def test_return_to_legacy_firmware_clears_obsolete_identity_review(tmp_path):
    rig, device, _ = setup(tmp_path)
    update(rig, device, verified=False)
    assert rig.manager.node(OLD)["error"] == esp32.IDENTITY_REVIEW
    rig.manager.links[NEW].stop()
    device.node_id, device.legacy, device.firmware = OLD, None, "1.3.0"
    device.out.clear()
    rig.clock.advance(2)
    rig.manager.scan()
    assert rig.manager.node(OLD)["connected"] and rig.manager.node(OLD)["error"] == ""
    assert not rig.manager.identity_errors
