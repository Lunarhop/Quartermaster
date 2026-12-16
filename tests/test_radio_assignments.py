"""Optional host-radio assignments preserve Auto and enforce explicit limits on ordinary scans."""

from copy import deepcopy
import sys
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine, recon_engine
from quartermaster.radio import ble, deepscan, helper_client, wifi
from quartermaster.system import config, hardware, radio_choices
from quartermaster.ui import gfx, screens
from quartermaster.ui.screens.radio_assignments import RadioAssignments, choose_radio
from tests.fakes import Display, Hardware, QuietFleet, Silent
from tests.test_ble_source import Interface
from tests.test_core import FIX, SCAN
from tests.test_engine import FakeGPS
from tests.test_radiod import Radios, ask, radiod, session
from tests.test_ui import make_app, press


USB_ID, INT_ID, BT_ID = "wifi:" + "1" * 32, "wifi:" + "2" * 32, "bt:" + "3" * 32
USB = dict(interface="wlan0", external=True, radio_id=USB_ID, phy="phy7", driver="mt7921u", monitor=True,
           bands=["2.4", "5", "6"], freqs=[2412, 2437, 5180, 5745, 5955, 6115], label="Tri-band USB",
           band_label="tri-band")
INTERNAL = dict(interface="wlan7", external=False, radio_id=INT_ID, phy="phy2", driver="brcmfmac", monitor=False,
                bands=["2.4"], freqs=[2412, 2437], label="Built-in Wi-Fi", band_label="single-band")
BLUETOOTH = dict(name="hci9", radio_id=BT_ID, external=False, label="Built-in Bluetooth")


def assigned(*choices):
    cfg = {}
    for radio, mode in choices:
        cfg["radio_assignments"] = radio_choices.changed(cfg, radio, mode)
    return cfg


def test_auto_keeps_existing_settings_and_adapter_objects(tmp_path):
    cfg = config.load(tmp_path / "absent.json")
    assert cfg["wifi_adapters"] == "all" and cfg["wifi_bands"] == "all" and cfg["ble_source"] == "auto"
    assert cfg["radio_assignments"] == {}
    radios = [USB, INTERNAL]
    selected = radio_choices.wifi_adapters(radios, cfg)
    assert all(a is b for a, b in zip(radios, selected))
    assert not radio_choices.needs_helper(cfg)
    cfg.update(wifi_adapters="external", wifi_bands="5+6", ble_source="internal", drive_alert_volume="high")
    config.save(cfg, tmp_path / "config.json")
    assert config.load(tmp_path / "config.json") == cfg


def test_assignments_are_validated_persisted_and_auto_removes_only_one(tmp_path):
    cfg = config.load(tmp_path / "absent.json")
    cfg.update(assigned((USB, "5+6"), (INTERNAL, "2.4"), (BLUETOOTH, "selected")))
    config.save(cfg, tmp_path / "config.json")
    kept = config.load(tmp_path / "config.json")
    assert kept["radio_assignments"] == cfg["radio_assignments"]
    changed = radio_choices.changed(kept, USB, "auto")
    assert USB_ID not in changed and changed[BT_ID]["mode"] == "selected"
    assert USB_ID in kept["radio_assignments"]
    assert radio_choices.entries({"wlan0": {"mode": "5"}, USB_ID: {"mode": ["5"]},
                                  BT_ID: {"mode": "5"}}) == {}
    with pytest.raises(ValueError, match="supports"):
        radio_choices.changed(cfg, INTERNAL, "6")


def test_physical_identity_survives_interface_names_and_usb_ports_when_identifiable(tmp_path):
    usb1, usb2 = tmp_path / "usb1", tmp_path / "usb2"
    for usb in (usb1, usb2):
        usb.mkdir()
        for name, text in (("idVendor", "0e8d"), ("idProduct", "7961"), ("serial", "receiver-123")):
            (usb / name).write_text(text)
    assert hardware.radio_identity("wifi", usb1 / "wlan0", usb1) == \
        hardware.radio_identity("wifi", usb2 / "wlan7", usb2)
    assert hardware.radio_identity("wifi", usb1, permanent_mac="00:11:22:33:44:55") == \
        hardware.radio_identity("wifi", usb2, permanent_mac="00:11:22:33:44:55")
    assert hardware.radio_identity("bt", usb1, usb1) != hardware.radio_identity("wifi", usb1, usb1)
    (usb2 / "serial").write_text("receiver-456")
    assert hardware.radio_identity("wifi", usb1, usb1) != hardware.radio_identity("wifi", usb2, usb2)


def test_duplicate_usb_serials_do_not_override_unique_permanent_macs_or_apply_to_two_devices(tmp_path):
    usb = tmp_path / "usb"
    usb.mkdir()
    for name, value in (("idVendor", "0e8d"), ("idProduct", "7961"), ("serial", "0000000001")):
        (usb / name).write_text(value)
    first = hardware.radio_identity("wifi", usb, usb, "00:11:22:33:44:55")
    second = hardware.radio_identity("wifi", usb, usb, "00:11:22:33:44:66")
    assert first != second
    radios = [dict(USB, _identity_port="port1"), dict(USB, interface="wlan8", _identity_port="port2")]
    hardware._mark_radio_identity_collisions(radios)
    assert all(radio["identity_ambiguous"] for radio in radios)
    cfg = assigned((USB, "5+6"))
    assert all(radio["scan_error"] for radio in radio_choices.wifi_adapters(radios, cfg))
    with pytest.raises(ValueError, match="share this identity"):
        radio_choices.changed({}, radios[0], "5")
    duplicate_bt = [dict(BLUETOOTH, identity_ambiguous=True), dict(BLUETOOTH, name="hci0", identity_ambiguous=True)]
    assert not radio_choices.bluetooth_names(duplicate_bt, "auto", {BT_ID: "selected"})


def test_internal_radio_choices_do_not_offer_partial_bands_without_a_supported_control_path():
    dual = dict(INTERNAL, bands=["2.4", "5"])
    assert [choice[0] for choice in radio_choices.wifi_options(dual)] == ["auto", "2.4+5", "off"]
    assert [choice[0] for choice in radio_choices.wifi_options(INTERNAL)] == ["auto", "2.4", "off"]


def test_band_split_uses_identity_and_capability_not_wlan_number():
    before = deepcopy([USB, INTERNAL])
    cfg = assigned((USB, "5+6"), (INTERNAL, "2.4"))
    external, internal = radio_choices.wifi_adapters([USB, INTERNAL], cfg)
    assert external["scan_freqs"] == [5180, 5745, 5955, 6115]
    assert external["bands"] == ["5", "6"] and internal["bands"] == ["2.4"]
    assert internal["scan_freqs"] is None  # No privileged path needed for the 2.4-only built-in radio.
    assert [USB, INTERNAL] == before
    renamed = dict(USB, interface="wlx000000000001", phy="phy8")
    assert radio_choices.wifi_adapters([renamed], cfg)[0]["scan_freqs"] == external["scan_freqs"]
    assert radio_choices.wifi_adapters([USB, INTERNAL], assigned((USB, "off"))) == [INTERNAL]


def test_unsupported_or_unknown_channels_do_not_widen_a_saved_assignment():
    cfg = assigned((USB, "6"))
    for adapter in (dict(USB, bands=["2.4", "5"], freqs=[2412, 5180]), dict(USB, freqs=[])):
        chosen = radio_choices.wifi_adapters([adapter], cfg)[0]
        assert chosen["scan_freqs"] == [] and chosen["scan_error"]
        scanner = wifi.AdapterScanner(chosen, runner=lambda *a, **k: pytest.fail("must not scan another band"))
        with pytest.raises(wifi.ScanUnavailable, match="No enabled channels"):
            scanner.scan()


def test_direct_scan_asks_only_the_selected_frequencies_and_discards_cached_other_bands(monkeypatch):
    calls = []
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=SCAN, stderr="")
    adapter = radio_choices.wifi_adapters([USB], assigned((USB, "5+6")))[0]
    scanner = wifi.AdapterScanner(adapter, runner=run, clock=lambda: 1.0)
    found = scanner.scan()
    assert calls == [["iw", "dev", "wlan0", "scan", "freq", "5180", "5745", "5955", "6115"]]
    assert found and {item["band"] for item in found} <= {"5", "6"}


def test_helper_refusal_never_falls_back_to_an_all_band_networkmanager_sweep(monkeypatch):
    calls, requests = [], []
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    class Refusing:
        def request(self, command, **args):
            requests.append((command, args))
            raise helper_client.HelperError("frequency no longer enabled")
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout="", stderr="Operation not permitted (-1)")
    adapter = radio_choices.wifi_adapters([USB], assigned((USB, "5+6")))[0]
    scanner = wifi.AdapterScanner(dict(adapter, helper=Refusing()), runner=run)
    for _ in range(2):
        with pytest.raises(wifi.ScanUnavailable, match="Band-limited scan unavailable"):
            scanner.scan()
    assert len(requests) == 2 and requests[0][1]["freqs"] == [5180, 5745, 5955, 6115]
    assert len(calls) == 1 and calls[0][4] == "freq"
    assert all("nmcli" not in call for call in calls)


def test_explicit_assignments_stay_managed_and_get_helper_without_enabling_monitor():
    cfg = assigned((USB, "5+6"))
    adapters = radio_choices.wifi_adapters([USB, INTERNAL], cfg)
    helper = [{"interface": "wlan0", "monitor": True}]
    assert deepscan.assign(adapters, helper=helper)["monitor"] is None
    assert deepscan.assign_all(adapters, helper, usb=True)["monitors"] == []
    assert helper_client.wanted(cfg) and not cfg.get("deep_scan")
    deep = deepscan.DeepScan(cfg)
    deep.client = object()
    assert deep.scanners(adapters)[0]["helper"] is deep.client
    assert "helper" not in deep.scanners(adapters)[1]


def test_full_five_and_six_ghz_scan_does_not_inherit_the_64_step_monitor_limit(tmp_path):
    radios = Radios(tmp_path)
    frequencies = list(range(5180, 5721, 20)) + list(range(5955, 7116, 20))
    assert len(frequencies) > 64
    system, connection = session(radios)
    original = connection.system.phy_info
    connection.system.phy_info = lambda phy: dict(original(phy), freqs={freq: {} for freq in frequencies})
    answer = ask(connection, cmd="scan", iface="wlan1", freqs=frequencies)
    assert answer["ok"]
    assert radios.calls[-1] == ["iw", "dev", "wlan1", "scan", "freq", *map(str, frequencies)]
    assert not ask(connection, cmd="scan", iface="wlan1", freqs=[2412])["ok"]
    with pytest.raises(radiod.Refused, match="bad frequency list"):
        radiod.check_freqs(frequencies, frequencies)  # Other callers retain their existing bound.


def test_bluetooth_assignment_follows_selected_identity_and_does_not_fall_back_when_missing():
    builtin, usb = "/org/bluez/hci9", "/org/bluez/hci0"
    controllers = [dict(BLUETOOTH), dict(name="hci0", external=True, radio_id="bt:" + "4" * 32)]
    objects = {path: {"org.bluez.Adapter1": {"Powered": True}} for path in (usb, builtin)}
    assigned_radios = radio_choices.bluetooth_options(assigned((BLUETOOTH, "selected")))
    scanner = ble.BleScanner(source="auto", adapters=lambda: controllers, assignments=assigned_radios)
    calls = []
    scanner.dbus = SimpleNamespace(Interface=lambda obj, name: Interface(calls), Boolean=bool, String=str,
                                   exceptions=SimpleNamespace(DBusException=RuntimeError))
    bus = SimpleNamespace(get_object=lambda name, path: path)
    scanner._start_discovery(bus, None, objects, {})
    assert scanner.adapter_path == builtin
    scanner.close()
    with pytest.raises(wifi.ScanUnavailable, match="No selected Bluetooth radio"):
        scanner._start_discovery(bus, None, {usb: objects[usb]}, {})


def test_bluetooth_reused_hci_name_is_not_read_or_reset_as_the_selected_radio():
    path = "/org/bluez/hci9"
    controllers = [dict(BLUETOOTH)]
    objects = {path: {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}}}
    assigned_radios = radio_choices.bluetooth_options(assigned((BLUETOOTH, "selected")))
    scanner = ble.BleScanner(adapters=lambda: controllers, assignments=assigned_radios)
    calls = []
    scanner.dbus = SimpleNamespace(Interface=lambda obj, name: Interface(calls), Boolean=bool, String=str,
                                   exceptions=SimpleNamespace(DBusException=RuntimeError))
    bus = SimpleNamespace(get_object=lambda name, path: path)
    manager = SimpleNamespace(GetManagedObjects=lambda **kwargs: pytest.fail("Replacement must not be read"))
    scanner._start_discovery(bus, manager, objects, {})
    scanner.recovery = SimpleNamespace(check=lambda *args: pytest.fail("Replacement must not be reset"))
    controllers[0] = dict(BLUETOOTH, radio_id="bt:" + "4" * 32)
    with pytest.raises(wifi.ScanUnavailable, match="radio changed"):
        scanner.scan()
    assert scanner.adapter_path is None and not scanner.started and "stop" not in calls
    with pytest.raises(wifi.ScanUnavailable, match="No selected Bluetooth radio"):
        scanner._start_discovery(bus, manager, objects, {})


@pytest.mark.parametrize("explicit", [False, True])
def test_only_explicit_bluetooth_assignments_open_and_close_a_private_discovery_connection(monkeypatch, explicit):
    events, calls = [], []
    bus = SimpleNamespace(get_object=lambda name, path: path, close=lambda: events.append("close"))
    manager = SimpleNamespace(GetManagedObjects=lambda **kwargs: {
        "/org/bluez/hci9": {"org.bluez.Adapter1": {"Powered": True, "Discovering": True}}})
    def system_bus(**kwargs):
        events.append(kwargs)
        return bus
    module = SimpleNamespace(SystemBus=system_bus, Boolean=bool, String=str,
                             Interface=lambda obj, name: manager if name.endswith("ObjectManager") else Interface(calls),
                             exceptions=SimpleNamespace(DBusException=RuntimeError))
    monkeypatch.setitem(sys.modules, "dbus", module)
    scanner = ble.BleScanner(adapters=lambda: [BLUETOOTH], assignments={BT_ID: "selected"} if explicit else {})
    scanner.open()
    scanner.close()
    assert events == ([{"private": True}, "close"] if explicit else [{}])


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_modes_apply_and_keep_assignments_after_hotplug(tmp_path, monkeypatch, kind):
    cfg = assigned((USB, "5+6"), (INTERNAL, "2.4"))
    kwargs = dict(root=tmp_path, adapters=[USB, INTERNAL], fleet=QuietFleet, deep=None)
    mode = engine.Wardrive(cfg, FakeGPS(FIX), **kwargs) if kind == "wardrive" else \
        recon_engine.Recon(cfg, FakeGPS(FIX), sound=Silent(), **kwargs)
    choose = mode._chosen_adapters if kind == "wardrive" else mode._usable
    assert choose()[0]["scan_freqs"] == [5180, 5745, 5955, 6115]
    mode._hotplug = True
    mode.fleet = QuietFleet([], lambda *args: None, 0)
    mode.deep = None
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [dict(USB, interface="wlan8", phy="phy9"), INTERNAL])
    mode._follow_adapters()
    assert mode.fleet.adapters[0]["interface"] == "wlan8"
    assert mode.fleet.adapters[0]["scan_freqs"] == [5180, 5745, 5955, 6115]


@pytest.mark.parametrize("profile,size", [("cardputer", 0), ("st7735-128", 128), ("st7789-240", 240)])
def test_radio_ui_selects_hardware_then_saves_bands_and_renders_all_picker_rows(tmp_path, monkeypatch, profile, size):
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    if size:
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    hw = Hardware(adapters=[USB, INTERNAL])
    hw.bluetooth = [BLUETOOTH]
    app = make_app(tmp_path, hw=hw)
    app.recon.adapters = [USB, INTERNAL]
    app.open("Hardware")
    app.screen.top = next(i for i, card in enumerate(app.screen.cards(app)) if card.get("radio") == USB)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Picker)
    options = app.screen.options
    assert [option[0] for option in options] == ["auto", "2.4", "5", "6", "2.4+5", "2.4+6", "5+6", "off"]
    for index in range(len(options)):
        app.screen.index = index
        app.screen.clamp(len(options), app.screen.VISIBLE)
        app.compose()
        if size:
            from tests.test_square_ui import on_hat
            on_hat(app, monkeypatch)
    app.screen.index = 6
    press(app, "ENTER")
    assert config.load(tmp_path / "config.json")["radio_assignments"][USB_ID]["mode"] == "5+6"
    assert app.recon._usable()[0]["scan_freqs"] == [5180, 5745, 5955, 6115]
    app.push(RadioAssignments())
    app.compose()
    if size:
        on_hat(app, monkeypatch)
    choose_radio(app, BLUETOOTH)
    app.screen.index = 1
    press(app, "ENTER")
    assert app.cfg["ble_source"] == "auto" and app.cfg["radio_assignments"][BT_ID]["mode"] == "selected"
    assert radio_choices.bluetooth_options(app.recon.cfg) == {BT_ID: "selected"}
    hw.adapters = [INTERNAL]
    assert any(radio.get("unplugged") and radio["radio_id"] == USB_ID for radio in RadioAssignments.radios(app))
    app.shutdown()


def test_failed_assignment_save_preserves_app_and_existing_recon_preferences(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.change("radio_assignments", assigned((USB, "5+6"))["radio_assignments"])
    before = deepcopy(app.cfg["radio_assignments"])
    monkeypatch.setattr(app, "save", lambda: False)
    app.change("radio_assignments", assigned((USB, "off"))["radio_assignments"])
    assert app.cfg["radio_assignments"] == before
    assert app.recon.cfg["radio_assignments"] == before
    app.shutdown()


@pytest.mark.parametrize("blocked", [None, "soft", "hard"])
def test_bluetooth_assignment_cards_keep_off_and_blocked_status_and_identify_unselected_radios(tmp_path, blocked):
    hw = Hardware()
    hw.bluetooth = [BLUETOOTH, dict(name="hci0", external=True, label="USB Bluetooth", radio_id="bt:" + "4" * 32)]
    if blocked:
        hw.gh0st_bt_blocks = {"hci9": blocked}
    app = make_app(tmp_path, hw=hw, ble=True, **assigned((BLUETOOTH, "selected")))
    def cards():
        return [card for card in screens.Hardware().cards(app) if card["tag"] == "BT"]
    details = [card["detail"] for card in cards()]
    assert details[1] == "Not selected in Radio assignments"
    expected = {None: "Selected for wardrive and Recon", "soft": "Off in Gh0st OS. Check Settings > Bluetooth",
                "hard": "Bluetooth blocked by hardware"}
    assert details[0] == expected[blocked]
    app.cfg["ble"] = False
    assert all("Bluetooth scan is off" in card["detail"] for card in cards())
    app.shutdown()


def test_cardputer_assignment_help_stays_above_footer(tmp_path, monkeypatch):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB, INTERNAL]))
    drawn, put = [], gfx.Canvas.put
    def record(canvas, xy, text, face, fill=gfx.TEXT, anchor="la"):
        drawn.append((xy[1], face.size, text))
        return put(canvas, xy, text, face, fill, anchor)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    RadioAssignments().render(gfx.Canvas(), app)
    assert drawn and all(y + size <= gfx.CONTENT_BOTTOM for y, size, text in drawn)
    app.shutdown()
