"""Automatic passive USB monitoring and its managed-mode recovery."""

import pytest

from quartermaster.radio import deepscan, helper_client, monitor, wifi
from quartermaster.system import config
from tests.test_all_listen import (ALL_24, ALL_5, SIX, MultiClient, channels, deep_for,
                                  started, usb, vifs_of)
from tests.test_deepscan import ALFA, AC1200, BUILTIN, beacon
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
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + SIX)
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
        assert set(counts) == set(ALL_24 + ALL_5 + SIX)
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


FULL6 = list(range(5955, 7116, 20))


def test_two_triband_radios_cover_every_enabled_channel_in_one_round():
    freqs = ALL_24 + ALL_5 + FULL6
    plan = deepscan.FullBandPlan(radios=[(v, ("2.4", "5", "6"), freqs) for v in ("a", "b")])
    each = {v: set() for v in ("a", "b")}
    for round_no in range(4):
        plans = plan.build_all()
        heard = [f for steps in plans.values() for f, _ in steps]
        assert set(heard) == set(freqs)
        assert len(heard) == len(set(heard))
        assert all(0 < len(steps) <= 64 for steps in plans.values())
        assert abs(len(plans["a"]) - len(plans["b"])) <= 1
        for vif, steps in plans.items():
            each[vif].update(f for f, _ in steps)
        if round_no % 2:
            assert each == {v: set(freqs) for v in ("a", "b")}
            each = {v: set() for v in ("a", "b")}


def test_one_radio_rotates_overflow_so_high_six_channels_are_never_starved():
    freqs = ALL_24 + ALL_5 + FULL6
    plan = deepscan.FullBandPlan(radios=[("a", ("2.4", "5", "6"), freqs)])
    for _ in range(5):
        heard = set()
        for _ in range(2):
            steps = plan.build_all()["a"]
            assert len(steps) <= 64
            heard.update(f for f, _ in steps)
        assert heard == set(freqs)


def test_each_radio_only_gets_its_enabled_channels_and_scarce_six_is_preserved():
    plan = deepscan.FullBandPlan(radios=[("a", ("2.4", "5", "6"), ALL_24 + ALL_5 + FULL6),
                                       ("b", ("2.4", "5"), ALL_24 + ALL_5)])
    plans = plan.build_all()
    assert set(FULL6) <= {f for f, _ in plans["a"]}
    assert {f for f, _ in plans["b"]} <= set(ALL_24 + ALL_5)
    lower6 = list(range(5955, 6416, 20))
    limited = deepscan.FullBandPlan(radios=[("eu", ("6",), lower6), ("unknown", ("6",), None)])
    assert {f for f, _ in limited.build_all()["eu"]} == set(lower6)
    assert limited.build_all()["unknown"] == []


def test_six_ghz_channel_two_decodes_to_the_actual_frequency():
    assert wifi.channel_of(5935) == 2
    assert deepscan.freq_of("6", 2) == monitor.frequency_of("6", 2) == 5935
    assert deepscan.band_channel(5935) == ("6", 2)
    for freq in [5935] + FULL6:
        net = monitor.parse_beacon(beacon(channel=0), -50, freq)
        assert net["frequency"] == freq and net["band"] == "6"


def test_all_usb_keeps_full_channel_rotation_even_with_flock_preference():
    adapters = [BUILTIN, ALFA]
    client = MultiClient(adapters)
    deep, _ = started(client, adapters, deep_scan_all="usb", deep_scan_plan="flock")
    try:
        assert isinstance(deep.plan, deepscan.FullBandPlan)
        assert deep.plan.mode == "balanced"
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + SIX)
        for _ in range(3):
            deep._degrade({"cpu": deepscan.CPU_LIMIT + 10})
        assert not deep.listeners
        assert deep.managed(adapters) == adapters
        assert "Scanning normally" in deep.error
    finally:
        deep.stop()


def test_missing_channel_report_returns_to_normal_scans():
    class MissingChannels(MultiClient):
        def request(self, cmd, **args):
            answer = super().request(cmd, **args)
            if cmd == "adapters":
                for adapter in answer["adapters"]:
                    adapter["freqs"] = []
            return answer

    adapters = [BUILTIN, ALFA]
    client = MissingChannels(adapters)
    deep, managed = started(client, adapters, deep_scan_all="usb")
    try:
        assert managed == adapters and not deep.listeners
        assert "No enabled listening channels" in deep.error
    finally:
        deep.stop()


class FullChannelClient(MultiClient):
    def request(self, cmd, **args):
        answer = super().request(cmd, **args)
        if cmd == "adapters":
            by_name = {a["interface"]: a for a in self.adapters}
            for adapter in answer["adapters"]:
                source = by_name[adapter["interface"]]
                adapter["default_route"] = source.get("default_route", False)
                if "6" in source["bands"]:
                    adapter["freqs"] = [f for f in adapter["freqs"] if f < 5925] + FULL6
        return answer


@pytest.mark.parametrize("bands", [("2.4",), ("2.4", "5"), ("2.4", "5", "6")])
@pytest.mark.parametrize("with_internal", [False, True])
def test_one_usb_adapter_covers_all_its_enabled_bands_without_a_second_radio(bands, with_internal):
    radio = usb("wlan1", bands)
    adapters = [BUILTIN, radio] if with_internal else [radio]
    client = FullChannelClient(adapters)
    deep, managed = started(client, adapters, deep_scan_all="usb")
    try:
        assert managed == ([BUILTIN] if with_internal else [])
        assert len(deep.listeners) == 1
        expected = set(ALL_24 + (ALL_5 if "5" in bands else []) + (FULL6 if "6" in bands else []))
        heard = set(channels(client.plans))
        deep._send_plan()
        heard.update(channels(client.plans))
        assert heard == expected
        assert all(len(plan) <= deepscan.MAX_STEPS for plan in client.plans.values())
        assert all(dwell == deepscan.LOOK6 for plan in client.plans.values() for _, _, dwell in plan)
        assert [args["iface"] for cmd, args in client.requests if cmd == "monitor_start"] == ["wlan1"]
    finally:
        deep.stop()


@pytest.mark.parametrize("protection", ["connected", "default_route", "internal"])
def test_a_protected_single_radio_stays_managed(protection):
    radio = usb("wlan1", ["2.4", "5", "6"])
    radio["external" if protection == "internal" else protection] = protection != "internal"
    client = FullChannelClient([radio])
    deep, managed = started(client, [radio], deep_scan_all="usb")
    try:
        assert managed == [radio] and not deep.listeners
        deep.follow([radio], [radio])
        assert not deep.joining
        assert "monitor_start" not in client.names()
    finally:
        deep.stop()


@pytest.mark.parametrize("direct_scan", [False, True])
def test_saved_deep_scan_off_stays_off_with_one_usb_adapter(tmp_path, direct_scan):
    path = tmp_path / "config.json"
    config.save(dict(config.DEFAULTS, deep_scan=False, deep_scan_all="usb", direct_scan=direct_scan), path)
    cfg = config.load(path)
    before = dict(cfg)
    client = FullChannelClient([ALFA])
    deep = deepscan.DeepScan(cfg, connect=lambda: (client, "ready", ""))
    try:
        assert deep.open() is direct_scan
        assert deep.plan_roles([ALFA]) == [ALFA]
        assert not deep.start(lambda networks, adapter: None)
        deep.follow([ALFA], [ALFA])
        deep._measure()
        assert not deep.listeners and not deep.joining
        assert not any(cmd in {"monitor_start", "hop_plan", "capture", "monitor_status"}
                       for cmd, _ in client.requests)
        assert cfg == before and config.load(path) == before
    finally:
        deep.stop()


def test_unplugging_forgets_the_old_connection_state_even_when_identity_is_reused():
    original = usb("wlan1", ["2.4", "5"], connected=True)
    client = FullChannelClient([original])
    clock = Clock()
    deep, managed = started(client, [original], clock, deep_scan_all="usb")
    try:
        assert managed == [original] and not deep.listeners
        client.adapters = []
        deep.follow([], [])
        assert not deep.helper_adapters
        replacement = dict(original, connected=False, bands=["2.4", "5", "6"])
        client.adapters = [replacement]
        deep.follow([replacement], [replacement])
        clock.tick(deepscan.STAGGER)
        deep.follow([replacement], [replacement])
        assert len(deep.listeners) == 1
        heard = set(channels(client.plans))
        deep._send_plan()
        assert heard | set(channels(client.plans)) == set(ALL_24 + ALL_5 + FULL6)
        assert client.names().count("adapters") == 2
    finally:
        deep.stop()


def test_replacing_the_only_active_radio_refreshes_its_full_channel_plan():
    old = usb("wlan1", ["2.4", "5"], phy="phy7")
    client = FullChannelClient([old])
    clock = Clock()
    deep, _ = started(client, [old], clock, deep_scan_all="usb")
    try:
        old_vif = deep.vif
        replacement = usb("wlan1", ["2.4", "5", "6"], phy="phy8")
        client.adapters = [replacement]
        deep.follow([replacement], [replacement])
        assert old_vif not in deep.listeners and "wlan1" in deep.joining
        clock.tick(deepscan.STAGGER)
        deep.follow([replacement], [replacement])
        assert len(deep.listeners) == 1 and deep.vif != old_vif
        assert deep.listeners[deep.vif]["adapter"] is replacement
        heard = set(channels(client.plans))
        deep._send_plan()
        assert heard | set(channels(client.plans)) == set(ALL_24 + ALL_5 + FULL6)
        assert client.names().count("adapters") == 2
    finally:
        deep.stop()


@pytest.mark.parametrize("protection", ["connected", "default_route", "internal"])
def test_same_name_replacement_cannot_inherit_an_unprotected_pending_join(protection):
    clock = Clock()
    client = FullChannelClient([])
    deep, _ = started(client, [], clock, deep_scan_all="usb")
    try:
        old = usb("wlan1", ["2.4", "5"], phy="phy7")
        client.adapters = [old]
        deep.follow([old], [old])
        assert "wlan1" in deep.joining
        replacement = usb("wlan1", ["2.4", "5", "6"], phy="phy8")
        replacement["external" if protection == "internal" else protection] = protection != "internal"
        client.adapters = [replacement]
        deep.follow([replacement], [replacement])
        clock.tick(deepscan.STAGGER)
        deep._join_due("wlan1")
        assert deep.managed([replacement]) == [replacement]
        assert not deep.listeners and not deep.joining
        assert "monitor_start" not in client.names()
    finally:
        deep.stop()


@pytest.mark.parametrize("with_second_radio", [False, True])
def test_same_name_replacement_refreshes_channels_and_restarts_its_stagger(with_second_radio):
    peer = [AC1200] if with_second_radio else []
    client = FullChannelClient(peer)
    clock = Clock()
    deep, _ = started(client, peer, clock, deep_scan_all="usb")

    def follow(radios):
        client.adapters = radios
        present = vifs_of(radios, deep)
        return deep.follow([a for a in present if a.get("type") != "803"], present)

    try:
        old = usb("wlan1", ["2.4", "5"], phy="phy7")
        follow(peer + [old])
        assert deep.joining["wlan1"][0] is old
        clock.tick(deepscan.STAGGER / 2)
        replacement = usb("wlan1", ["2.4", "5", "6"], phy="phy8")
        follow(peer + [replacement])
        assert deep.joining["wlan1"][0] is replacement
        clock.tick(deepscan.STAGGER / 2)
        deep._join_due("wlan1")  # The old hardware's timer must not shorten the new device's stagger.
        assert "wlan1" in deep.joining
        clock.tick(deepscan.STAGGER / 2)
        follow(peer + [replacement])
        entry = next(e for e in deep.listeners.values() if e["original"] == "wlan1")
        assert entry["adapter"] is replacement
        assert set(entry["freqs"]) == set(ALL_24 + ALL_5 + FULL6)
        assert len(deep.listeners) == (2 if with_second_radio else 1)
        heard = set(channels(client.plans))
        deep._send_plan()
        assert heard | set(channels(client.plans)) == set(ALL_24 + ALL_5 + FULL6)
        assert client.names().count("adapters") == 3
    finally:
        deep.stop()


def test_monitor_and_managed_transitions_keep_cached_capabilities_without_extra_queries():
    client = FullChannelClient([ALFA])
    deep, _ = started(client, [ALFA], deep_scan_all="usb")
    try:
        expected = list(deep.listeners[deep.vif]["freqs"])
        client.adapters = []  # A real helper omits the managed interface while its monitor exists.
        deep.follow([], vifs_of([ALFA], deep))
        assert deep.listeners[deep.vif]["freqs"] == expected
        deep._drop(deep.vif, "")
        deep.follow([], [])  # Intentional restoration can briefly have no interface at all.
        assert deep.helper_adapters[0]["freqs"] == expected
        client.adapters = [ALFA]
        deep.follow([ALFA], [ALFA])
        assert client.names().count("adapters") == 1
    finally:
        deep.stop()


@pytest.mark.parametrize("message", ["the radio helper did not answer", "temporarily unavailable"])
def test_transient_monitor_metrics_failures_retry_without_changing_radios(message):
    clock = Clock()
    calls = []
    result = [{"interface": "qmmon0", "bands": {"6": {"visits": 3}}}]

    class Metrics:
        def request(self, command, **args):
            calls.append((command, args))
            if len(calls) == 1:
                raise helper_client.HelperError(message)
            return {"monitors": result}

    deep = deepscan.DeepScan({"deep_scan": True}, clock=clock)
    deep.client = Metrics()
    deep.listeners = {"qmmon0": {"original": "wlan1", "adapter": ALFA}}
    deep._measure()
    clock.tick(9)
    deep._measure()
    assert len(calls) == 1 and deep._metrics_supported
    clock.tick(1)
    deep._measure()
    assert calls == [("monitor_status", {"timeout": 1.0})] * 2
    assert deep.coverage == result and deep.status()["coverage_age"] == 0
    assert deep.listeners.keys() == {"qmmon0"} and not deep.error
