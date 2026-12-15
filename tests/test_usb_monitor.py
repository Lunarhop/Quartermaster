"""Automatic passive USB monitoring and its managed-mode recovery."""

from quartermaster.radio import deepscan
from quartermaster.system import config
from tests.test_all_listen import (ALL_24, ALL_5, PSC, MultiClient, channels, deep_for,
                                  started, usb, vifs_of)
from tests.test_deepscan import ALFA, AC1200, BUILTIN
from tests.test_powerguard import Clock


def test_all_usb_is_saved_without_changing_existing_preferences(tmp_path):
    path = tmp_path / "config.json"
    before = config.load(path)
    assert before["deep_scan"] is False and before["deep_scan_all"] == "auto"
    config.save(dict(before, deep_scan=True, deep_scan_all="usb"), path)
    after = config.load(path)
    assert after["deep_scan_all"] == "usb" and after["deep_scan"] is True
    assert {k: v for k, v in before.items() if not k.startswith("deep_scan")} == {
        k: v for k, v in after.items() if not k.startswith("deep_scan")}


def test_all_usb_stays_ready_without_a_usb_adapter_and_respects_manual_choice():
    cfg = {"deep_scan": True, "deep_scan_all": "usb"}
    assert deepscan.all_listen(cfg, [BUILTIN])
    assert not deepscan.all_listen(dict(cfg, deep_scan=False), [ALFA])
    assert not deepscan.all_listen(dict(cfg, deep_scan_adapter="wlan1"), [ALFA])


def test_all_usb_uses_capabilities_and_preserves_connections_and_cpu_limit():
    generic = usb("wlan3", ["2.4", "5"], driver="rtw89_8852bu")
    unsupported = usb("wlan4", ["2.4"], monitor=False)
    adapters = [BUILTIN, ALFA, AC1200, generic, unsupported]
    roles = deepscan.assign_all(adapters, usb=True)
    assert {a["interface"] for a in roles["monitors"]} == {"wlan1", "wlan2", "wlan3"}
    assert roles["roles"]["wlan0"] == roles["roles"]["wlan4"] == "managed"
    helper = [{"interface": "wlan1", "connected": True}, {"interface": "wlan2", "default_route": True}]
    protected = deepscan.assign_all(adapters, helper, usb=True)
    assert protected["monitors"] == [generic]
    limited = deepscan.assign_all(adapters, cap=1, held={"wlan1"}, stay={"wlan3"}, usb=True)
    assert limited["monitors"] == [AC1200]


def test_one_triband_usb_listens_on_all_three_bands_and_restores_at_stop():
    adapters = [BUILTIN, ALFA]
    client = MultiClient(adapters)
    deep, managed = started(client, adapters, deep_scan_all="usb")
    try:
        assert managed == [BUILTIN]
        assert len(deep.listeners) == 1
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + PSC)
        assert len(client.plans[deep.vif]) <= deepscan.MAX_STEPS
        assert all(args["iface"] != "wlan0" for cmd, args in client.requests if cmd == "monitor_start")
    finally:
        deep.stop()
    assert not client.live


def test_two_triband_adapters_share_channels_without_repeating_them():
    adapters = [BUILTIN, ALFA, AC1200]
    client = MultiClient(adapters)
    deep, managed = started(client, adapters, deep_scan_all="usb")
    try:
        assert managed == [BUILTIN] and len(deep.listeners) == 2
        counts = channels(client.plans)
        assert set(counts) == set(ALL_24 + ALL_5 + PSC)
        assert len(counts) == len(set(counts))
    finally:
        deep.stop()


def test_first_usb_hotplug_and_replug_join_during_the_same_drive():
    clock = Clock()
    client = MultiClient([BUILTIN])
    deep = deep_for(client, [BUILTIN], clock, deep_scan_all="usb")
    assert deep.plan_roles([BUILTIN]) == [BUILTIN]
    assert not deep.start(lambda networks, adapter: None)
    try:
        adapters = [BUILTIN, ALFA]
        client.adapters = adapters
        deep.follow(adapters, adapters)
        assert deep.joining.keys() == {"wlan1"}
        clock.tick(deepscan.STAGGER)
        assert deep.follow(adapters, adapters) == [BUILTIN]
        assert len(deep.listeners) == 1
        deep.follow([BUILTIN], [BUILTIN])
        assert not deep.listeners
        deep.follow(adapters, adapters)
        clock.tick(deepscan.STAGGER)
        deep.follow(adapters, adapters)
        assert len(deep.listeners) == 1 and deep.joined == 2
        present = vifs_of(adapters, deep)
        assert deep.follow([BUILTIN], present) == [BUILTIN]
    finally:
        deep.stop()


def test_refused_monitor_keeps_normal_scanning_and_retries_later():
    clock = Clock()
    adapters = [BUILTIN, ALFA]
    client = MultiClient(adapters)
    client.refuse_start.add("wlan1")
    deep, managed = started(client, adapters, clock, deep_scan_all="usb")
    try:
        assert managed == adapters and not deep.listeners
        deep.follow(adapters, adapters)
        assert not deep.joining
        client.refuse_start.clear()
        clock.tick(deepscan.RETRY_JOIN + 1)
        deep.follow(adapters, adapters)
        clock.tick(deepscan.STAGGER)
        deep.follow(adapters, adapters)
        assert len(deep.listeners) == 1
    finally:
        deep.stop()
