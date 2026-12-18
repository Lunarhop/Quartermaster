"""USB monitor debug is explicit, bounded, reversible and reports measured channel visits."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from quartermaster.radio import deepscan, helper_client
from quartermaster.system import config, diagnostics, performance, radio_choices
from quartermaster.ui.screens.hardware import Hardware
from quartermaster.ui.screens.performance import Diagnostics, monitor_rows
from quartermaster.ui.screens.settings import Settings
from tests.test_all_listen import ALL_24, ALL_5, SIX, MultiClient, channels, started, deep_for
from tests.test_powerguard import Clock
from tests.test_radio_assignments import USB, INTERNAL, assigned
from tests.test_ui import make_app, press


def radio(name="wlan1", identity="1", bands=("2.4", "5", "6")):
    freqs = ALL_24 * ("2.4" in bands) + ALL_5 * ("5" in bands) + SIX * ("6" in bands)
    return dict(USB, interface=name, phy="phy" + name[-1], radio_id="wifi:" + identity * 32,
                bands=list(bands), freqs=freqs)


def test_debug_is_an_existing_selector_choice_and_does_not_change_defaults_or_saved_preferences(tmp_path):
    cfg = config.load(tmp_path / "absent.json")
    assert cfg["deep_scan"] is False and cfg["deep_scan_all"] == "auto"
    cfg.update(assigned((radio("wlan9", "9"), "off")))
    before = deepcopy(cfg)
    cfg["deep_scan"] = "debug"
    config.save(cfg, tmp_path / "config.json")
    loaded = config.load(tmp_path / "config.json")
    assert loaded == cfg and helper_client.wanted(loaded)
    deep = deepscan.DeepScan(loaded)
    assert deep.debug and deep.usb_mode and deep.cfg["deep_scan_adapter"] == "auto"
    assert loaded == cfg
    for value in (True, False):
        restored = dict(loaded, deep_scan=value)
        assert {k: v for k, v in restored.items() if k != "deep_scan"} == {
            k: v for k, v in before.items() if k != "deep_scan"}
        assert not deepscan.DeepScan(restored).debug


def test_each_debug_radio_independently_visits_every_enabled_channel_with_bounded_overflow():
    freqs = [2412, 2437, 5180, 5745] + list(range(5955, 7116, 20)) + [5935]
    plan = deepscan.FullBandPlan(radios=[("one", ("2.4", "5", "6"), freqs),
                                        ("two", ("5",), [5180, 5745])], independent=True)
    visited = {"one": set(), "two": set()}
    for _ in range(3):
        for name, steps in plan.build_all().items():
            assert 0 < len(steps) <= 64
            visited[name].update(freq for freq, _ in steps)
    assert visited == {"one": set(freqs), "two": {5180, 5745}}
    shared = deepscan.FullBandPlan(radios=[("one", ("5",), [5180, 5745]),
                                          ("two", ("5",), [5180, 5745])])
    assert len(channels(shared.build_all())) == 2  # Normal All USB still shares work.


def test_debug_keeps_all_bands_and_on_off_restore_the_monitor_policy_after_stop():
    physical = [radio(), INTERNAL]
    cfg = dict(deep_scan="debug", deep_scan_all=False,
               deep_scan_adapter="wlan9", deep_scan_plan="flock")
    before = deepcopy(cfg)
    chosen = radio_choices.wifi_adapters(physical, cfg)
    client = MultiClient(physical)
    deep, managed = started(client, chosen, **cfg)
    try:
        assert managed == [INTERNAL]
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + SIX)
        assert deep.status()["debug"] and deep.status()["listeners"][0]["debug"]
        assert cfg == before and chosen[0]["bands"] == ["2.4", "5", "6"]
    finally:
        deep.stop()
    assert client.closed and not client.live and deep.debug_report["debug"]
    assert deep.debug_report["coverage"][0]["enabled_frequencies"] == sorted(set(ALL_24 + ALL_5 + SIX))
    for value in (True, False):
        normal_cfg = dict(cfg, deep_scan=value, deep_scan_all="usb", deep_scan_adapter="auto")
        if not value:
            normal = deepscan.DeepScan(normal_cfg, connect=lambda: pytest.fail("Monitor Off needs no helper"))
            assert not normal.open()
            assert normal.scanners(physical) == physical
            normal.stop()
            continue
        normal_client = MultiClient(physical)
        normal, managed = started(normal_client, radio_choices.wifi_adapters(physical, normal_cfg), **normal_cfg)
        try:
            assert not normal.debug
            assert set(channels(normal_client.plans)) == set(ALL_24 + ALL_5 + SIX)
        finally:
            normal.stop()


def test_debug_preserves_internal_connected_default_route_and_disabled_radios():
    first, connected, routed, disabled = [radio("wlan%d" % n, str(n)) for n in range(1, 5)]
    connected["connected"] = True
    physical = [first, connected, routed, disabled, INTERNAL]
    cfg = dict(assigned((disabled, "off")), deep_scan="debug")
    selected = radio_choices.wifi_adapters(physical, cfg)
    class Client(MultiClient):
        def request(self, cmd, **args):
            reply = super().request(cmd, **args)
            if cmd == "adapters":
                for item in reply["adapters"]:
                    item["default_route"] = item["interface"] == routed["interface"]
            return reply
    client = Client(physical)
    deep, managed = started(client, selected, **cfg)
    try:
        assert set(client.live.values()) == {first["interface"]}
        assert [a["interface"] for a in managed] == [connected["interface"], routed["interface"], INTERNAL["interface"]]
        assert managed[0] is connected and managed[1] is routed
        assert all(args["iface"] == first["interface"] for cmd, args in client.requests if cmd == "monitor_start")
    finally:
        deep.stop()


@pytest.mark.parametrize("frequencies", [[], None, [5180, 5745]])
def test_debug_uses_kernel_frequencies_without_inferring_bands_from_a_product_name(frequencies):
    adapter = dict(radio(), label="AC1200")
    class Client(MultiClient):
        def request(self, cmd, **args):
            reply = super().request(cmd, **args)
            if cmd == "adapters":
                reply["adapters"][0]["freqs"] = frequencies
            return reply
    client = Client([adapter])
    deep, managed = started(client, [adapter], deep_scan="debug")
    try:
        if frequencies:
            assert set(channels(client.plans)) == set(frequencies)
            assert deep.monitor["bands"] == ["5"]
        else:
            assert not client.live and managed == [adapter]
            assert "No eligible USB" in deep.status()["unavailable"]
            assert not any(cmd == "monitor_start" for cmd, _ in client.requests)
    finally:
        deep.stop()


def test_debug_stays_ready_without_usb_then_handles_hotplug_unplug_and_interface_movement():
    clock, client = Clock(), MultiClient([INTERNAL])
    deep = deep_for(client, [INTERNAL], clock, deep_scan="debug")
    assert deep.plan_roles([INTERNAL]) == [INTERNAL]
    assert not deep.start(lambda networks, adapter: None)
    try:
        adapter = radio()
        cfg = assigned((adapter, "auto"))
        client.adapters = [adapter, INTERNAL]
        selected = radio_choices.wifi_adapters(client.adapters, cfg)
        deep.follow(selected, client.adapters)
        clock.tick(deepscan.STAGGER)
        assert deep.follow(selected, client.adapters) == [INTERNAL]
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + SIX)
        deep.follow([INTERNAL], [INTERNAL])
        assert not deep.listeners and not client.live
        adapter = radio("wlan8")
        client.adapters = [adapter, INTERNAL]
        selected = radio_choices.wifi_adapters(client.adapters, cfg)
        assert selected[0] is adapter and "scan_freqs" not in selected[0]
        deep.follow(selected, client.adapters)
        clock.tick(deepscan.STAGGER)
        assert deep.follow(selected, client.adapters) == [INTERNAL]
        assert set(client.live.values()) == {"wlan8"}
        assert set(channels(client.plans)) == set(ALL_24 + ALL_5 + SIX)
    finally:
        deep.stop()
    assert not client.live and client.closed


def test_a_driver_monitor_refusal_returns_to_automatic_normal_scans():
    adapter = radio()
    cfg = dict(deep_scan="debug")
    chosen = radio_choices.wifi_adapters([adapter], cfg)
    client = MultiClient([adapter])
    client.refuse_start = {adapter["interface"]}
    deep, managed = started(client, chosen, **cfg)
    try:
        assert not client.live and managed == chosen
        assert managed[0] is adapter and "scan_freqs" not in managed[0]
        assert "monitor mode failed" in deep.status()["error"]
    finally:
        deep.stop()


def test_debug_respects_the_existing_initial_cpu_limit():
    physical = [radio("wlan%d" % n, str(n)) for n in range(1, 6)]
    client = MultiClient(physical)
    deep, managed = started(client, physical, deep_scan="debug")
    try:
        assert len(deep.listeners) == deepscan.START_CAP
        assert len(managed) == len(physical) - deepscan.START_CAP
    finally:
        deep.stop()


def debug_status():
    return {"debug": True, "stats": {}, "coverage_age": 2, "queue_dropped": 0,
            "listeners": [{"interface": "qmmon0", "label": "private label", "original": "wlx001122334455",
                           "enabled_frequencies": [2412, 5180, 5955], "planned_frequencies": [2412, 5180, 5955]}],
            "coverage": [{"interface": "qmmon0", "tune_failures": 1, "received": 9, "dropped": 0,
                          "bands": {"2.4": {"frequencies": [2412], "visits": 2, "oldest_seconds": 1},
                                    "5": {"frequencies": [5180], "visits": 2, "oldest_seconds": 2}}}]}


def test_debug_evidence_distinguishes_planned_and_visited_channels_without_identifiers(tmp_path):
    snapshot = performance.monitor_snapshot(debug_status())
    assert snapshot["debug"]
    rows = monitor_rows(snapshot)
    assert ("Visited", "2 / 3 channels") in rows
    assert ("Planned now", "3 channels") in rows
    raw = json.dumps(snapshot)
    assert all(private not in raw for private in ("private label", "wlx001122334455", "qmmon0"))
    report = tmp_path / "sample.performance.json"
    performance.write(report, {"schema": 1, "monitor": snapshot})
    assert performance.read(tmp_path / "sample.wigle.csv")["monitor"] == snapshot
    missing = debug_status()
    missing["coverage"] = []
    assert ("Visited", "Waiting for measurement") in monitor_rows(performance.monitor_snapshot(missing))


@pytest.mark.parametrize("bad", [None, "5180", [True], [3000], [5180] * (performance.MAX_FREQUENCIES + 1)])
def test_debug_evidence_rejects_invalid_or_oversized_frequency_lists(bad):
    for key in ("enabled_frequencies", "planned_frequencies"):
        status = debug_status()
        status["listeners"][0][key] = bad
        assert performance.monitor_snapshot(status) is None


def test_diagnostics_retains_last_recon_debug_measurement_after_stop_and_reset_hides_it(tmp_path):
    snapshot = performance.monitor_snapshot(debug_status())
    app = make_app(tmp_path, deep_scan="debug")
    app.recon.deep = SimpleNamespace(debug=True, debug_report=snapshot, debug_report_at=4.0)
    found = diagnostics.collect(app.cfg, app.hw.adapters, recon=app.recon)
    assert found["usb_monitor_debug"] == snapshot
    assert ("Visited", "2 / 3 channels") in Diagnostics().rows(app)
    app.cfg["deep_scan"] = True
    assert "usb_monitor_debug" not in diagnostics.collect(app.cfg, app.hw.adapters, recon=app.recon)
    app.shutdown()


def test_diagnostics_shows_new_recon_measurements_instead_of_an_older_debug_drive(tmp_path):
    app = make_app(tmp_path, deep_scan="debug")
    app.drive = app.wardrive_factory(app.cfg, app.gps)
    old = debug_status()
    old["coverage"][0]["bands"] = {}
    old_snapshot = performance.monitor_snapshot(old)
    snapshot = performance.monitor_snapshot(debug_status())
    app.drive._performance_report = {"schema": 1, "monitor": old_snapshot}
    app.drive.deep = SimpleNamespace(debug=True, debug_report=old_snapshot, debug_report_at=2.0)
    app.recon.deep = SimpleNamespace(debug=True, debug_report=snapshot, debug_report_at=4.0)
    rows = Diagnostics().rows(app)
    assert ("Visited", "2 / 3 channels") in rows
    assert ("Visited", "0 / 3 channels") not in rows
    assert sum(row[:2] == ("USB monitor", "Debug all USB") for row in rows) == 1
    app.shutdown()


def test_debug_report_failure_cannot_skip_radio_restoration(monkeypatch):
    client = MultiClient([radio()])
    deep, _ = started(client, client.adapters, deep_scan="debug")
    def failed_report(status):
        raise ValueError("measurement failed")
    monkeypatch.setattr(performance, "monitor_snapshot", failed_report)
    deep.stop()
    assert client.closed and not client.live


def test_settings_explain_debug_overrides_and_keep_saved_monitor_options(tmp_path):
    app = make_app(tmp_path, deep_scan="debug", deep_scan_all=False, deep_scan_adapter="wlan7", deep_scan_plan="flock")
    screen = Settings()
    assert Settings.value(app, "deep_scan") == "Debug all USB"
    assert Settings.value(app, "deep_scan_all") == "All USB (debug)"
    app.push(screen)
    screen.index = next(i for i, entry in enumerate(screen.items) if entry[0] == "deep_scan_all")
    press(app, "ENTER")
    assert app.screen is screen and app.cfg["deep_scan_all"] is False
    screen.index = next(i for i, entry in enumerate(screen.items) if entry[0] == "deep_scan")
    press(app, "ENTER")
    assert [item[0] for item in app.screen.options] == [False, True, "debug"]
    assert "More CPU/power" in app.screen.options[-1][2]
    app.screen.index = 1
    press(app, "ENTER")
    assert app.cfg["deep_scan"] is True
    assert (app.cfg["deep_scan_all"], app.cfg["deep_scan_adapter"], app.cfg["deep_scan_plan"]) == (False, "wlan7", "flock")
    app.shutdown()


def test_hardware_marks_debug_monitors_and_does_not_claim_flock_only_coverage():
    item = {"interface": "qmmon0", "original": "wlan1", "label": "USB radio", "bands": ["5", "6"],
            "debug": True, "channels": 64}
    deep = {"debug": True, "listeners": [item], "level": 2, "stats": {}}
    assert "Debug: 5 + 6 GHz" in Hardware.monitor_card(item, deep, None)["detail"]
    assert "Debug full sweep" in Hardware.listen_card(item)["detail"]
