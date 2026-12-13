"""Settings > Home Wi-Fi: NetworkManager over D-Bus, the built-in Wi-Fi only, and never during a wardrive."""

import sys
import types

import pytest

from quartermaster.online import homewifi
from quartermaster.online.homewifi import NM, PROPS

DEVICE = "/org/freedesktop/NetworkManager/Devices/3"
REAL_BUILTIN = homewifi.builtin_interface     # before the tests' own stand-in takes its place


@pytest.fixture(autouse=True)
def fake_dbus(monkeypatch):
    module = types.ModuleType("dbus")
    module.Boolean = bool
    module.ByteArray = bytes
    module.Dictionary = lambda value, signature=None: value
    monkeypatch.setitem(sys.modules, "dbus", module)


class Refusal(Exception):
    def __init__(self, name):
        super().__init__(name)
        self.name = name

    def get_dbus_name(self):
        return self.name


class FakeNM:
    """NetworkManager with one built-in Wi-Fi device, the access points it heard and the saved networks."""

    def __init__(self, aps=(), saved=(), permissions="yes", answer="activated", reason=0):
        self.aps = {"/ap/%d" % i: ap for i, ap in enumerate(aps)}
        self.saved = {}
        for row in saved:
            self.add(row)
        self.permissions, self.answer, self.reason = permissions, answer, reason
        self.device_state, self.active_ap, self.address = 30, "/", ""
        self.added, self.activated, self.deleted, self.calls = [], [], [], []
        self.refuse_add = None

    def add(self, settings):
        path = "/settings/%d" % (len(self.saved) + 1)
        self.saved[path] = settings
        return path

    def get_object(self, service, path):
        assert service == NM
        return FakeObject(self, path)


class FakeObject:
    def __init__(self, nm, path):
        self.nm, self.path = nm, path

    def __getattr__(self, method):
        def call(*args, dbus_interface=None):
            nm = self.nm
            nm.calls.append((self.path, dbus_interface, method))
            if method == "GetDeviceByIpIface":
                assert args == ("wlan0",), "only the built-in Wi-Fi is ever asked for"
                return DEVICE
            if method == "GetPermissions":
                return {action: nm.permissions for action in homewifi.PERMISSIONS}
            if method == "ListConnections":
                return list(nm.saved)
            if method == "GetSettings":
                return nm.saved[self.path]
            if method == "GetAllAccessPoints":
                return list(nm.aps)
            if method == "Delete":
                nm.deleted.append(self.path)
                nm.saved.pop(self.path, None)
                return None
            if method == "AddAndActivateConnection":
                settings, device, specific = args
                if nm.refuse_add:
                    raise Refusal(nm.refuse_add)
                nm.added.append((settings, device, specific))
                return nm.add(settings), "/active/1"
            if method == "ActivateConnection":
                nm.activated.append(args)
                return "/active/1"
            if method in ("Get", "GetAll"):
                return self.prop(dbus_interface == PROPS and args)
            raise AssertionError(method)
        return call

    def prop(self, args):
        nm, interface = self.nm, args[0]
        name = args[1] if len(args) > 1 else None
        if self.path in nm.aps:
            return nm.aps[self.path] if name is None else nm.aps[self.path][name]
        if interface == NM + ".Device" and name is None:
            return {"State": nm.device_state, "Ip4Config": "/ip4" if nm.address else "/"}
        if interface == NM + ".Device" and name == "StateReason":
            return (120, nm.reason)
        if interface == NM + ".Device.Wireless":
            return nm.active_ap
        if interface == NM + ".AccessPoint":
            return nm.aps[self.path]["Ssid"]
        if interface == NM + ".IP4Config":
            return [{"address": nm.address, "prefix": 24}]
        if interface == NM + ".Connection.Active":
            return {"activated": homewifi.ACTIVE_ACTIVATED, "failed": homewifi.ACTIVE_DEACTIVATED}.get(nm.answer, 1)
        raise AssertionError((self.path, interface, name))


def ap(ssid, strength=70, security="psk", freq=2437):
    rsn = {"psk": homewifi.PSK, "sae": homewifi.SAE, "eap": homewifi.EAP, "open": 0, "wep": 0}[security]
    return {"Ssid": ssid.encode(), "Strength": strength, "Flags": 1 if security != "open" else 0, "WpaFlags": 0,
            "RsnFlags": rsn, "Frequency": freq}


def saved(ssid, ours=True, interface="wlan0", kind="802-11-wireless"):
    return {"connection": {"id": (homewifi.PREFIX if ours else "") + ssid, "type": kind, "interface-name": interface},
            "802-11-wireless": {"ssid": ssid.encode(), "mode": "infrastructure"}}


def wifi(nm):
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds
    return homewifi.HomeWifi(bus=nm, interface="wlan0", clock=lambda: clock[0], sleep=sleep)


def test_the_networks_heard_are_listed_strongest_first_once_each_with_their_security():
    nm = FakeNM(aps=[ap("Home", 40), ap("Cafe", 80, "open"), ap("Home", 65, freq=5180), ap(""), ap("Work", 50, "eap"),
                     ap("New", 30, "sae", freq=6115)])
    rows = wifi(nm).networks()
    assert [(row["ssid"], row["signal"], row["security"]) for row in rows] == [
        ("Cafe", 80, "open"), ("Home", 65, "psk"), ("Work", 50, "enterprise"), ("New", 30, "sae")]
    assert rows[1]["ghz"] == 5 and rows[3]["ghz"] == 6
    assert not any(method == "RequestScan" for _, _, method in nm.calls), "nothing here starts a scan"


def test_a_join_saves_the_network_for_the_built_in_wifi_with_the_password_inside_the_settings():
    nm = FakeNM(aps=[ap("Home")])
    assert wifi(nm).join("Home", homewifi.PERSONAL, "correct horse")
    settings, device, _ = nm.added[0]
    assert device == DEVICE
    assert settings["connection"]["interface-name"] == "wlan0" and settings["connection"]["autoconnect"]
    assert settings["connection"]["id"] == homewifi.PREFIX + "Home"
    assert settings["802-11-wireless"]["ssid"] == b"Home"
    assert settings["802-11-wireless-security"] == {"key-mgmt": "wpa-psk", "psk": "correct horse"}


def test_the_password_never_goes_on_a_command_line(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("no program is run"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no program is run"))
    wifi(FakeNM(aps=[ap("Home")])).join("Home", homewifi.PERSONAL, "correct horse")


@pytest.mark.parametrize("security, password, words", [
    (homewifi.PERSONAL, "short", "8 to 63"), (homewifi.PERSONAL, "x" * 64, "8 to 63"),
    (homewifi.PERSONAL, "pässwörd1", "plain letters"), (homewifi.ENTERPRISE, "", "Enterprise"),
    (homewifi.WEP, "", "WEP")])
def test_a_password_or_network_it_cannot_take_is_refused_before_networkmanager_is_asked(security, password, words):
    nm = FakeNM()
    with pytest.raises(homewifi.Refused) as raised:
        wifi(nm).join("Home", security, password)
    assert words in str(raised.value) and nm.added == []


def test_a_64_digit_key_and_an_open_network_are_taken():
    nm = FakeNM()
    wifi(nm).join("Home", homewifi.PERSONAL, "ab" * 32)
    wifi(nm).join("Cafe", homewifi.OPEN)
    assert "802-11-wireless-security" not in nm.added[1][0]


@pytest.mark.parametrize("reason, words", [(7, "Wrong password"), (8, "Wrong password"), (53, "out of range"),
                                           (1, "Could not join")])
def test_a_join_that_fails_is_not_kept_and_says_why(reason, words):
    nm = FakeNM(answer="failed", reason=reason)
    with pytest.raises(homewifi.Refused) as raised:
        wifi(nm).join("Home", homewifi.PERSONAL, "wrong password")
    assert words in str(raised.value)
    assert nm.deleted == ["/settings/1"] and nm.saved == {}


def test_a_join_with_no_answer_gives_up_and_is_not_kept():
    nm = FakeNM(answer="activating")
    with pytest.raises(homewifi.Refused) as raised:
        wifi(nm).join("Home", homewifi.PERSONAL, "correct horse")
    assert "No answer" in str(raised.value) and nm.deleted == ["/settings/1"]


def test_joining_again_replaces_only_what_quartermaster_saved_for_that_name():
    nm = FakeNM(saved=[saved("Home"), saved("Home", ours=False), saved("Other")])
    wifi(nm).join("Home", homewifi.PERSONAL, "new password")
    assert nm.deleted == ["/settings/1"]
    assert {row["connection"]["id"] for row in nm.saved.values()} == {
        "Home", homewifi.PREFIX + "Other", homewifi.PREFIX + "Home"}


def test_saved_networks_are_those_the_built_in_wifi_may_use_and_only_ours_can_be_forgotten():
    nm = FakeNM(saved=[saved("Home"), saved("Phone", ours=False), saved("Usb", interface="wlan1"),
                       saved("Cable", kind="802-3-ethernet")])
    home = wifi(nm)
    rows = home.saved()
    assert [(row["ssid"], row["ours"]) for row in rows] == [("Home", True), ("Phone", False)]
    with pytest.raises(homewifi.Refused):
        home.forget(rows[1]["path"])
    home.forget(rows[0]["path"])
    assert nm.deleted == [rows[0]["path"]]


def test_a_saved_network_is_joined_as_it_is():
    nm = FakeNM(saved=[saved("Phone", ours=False)])
    home = wifi(nm)
    assert home.join_saved(home.saved()[0]["path"])
    assert nm.activated == [("/settings/1", DEVICE, "/")] and nm.added == []


def test_networkmanager_refusing_says_quartermaster_may_not():
    nm = FakeNM()
    nm.refuse_add = "org.freedesktop.NetworkManager.PermissionDenied"
    with pytest.raises(homewifi.Refused) as raised:
        wifi(nm).join("Home", homewifi.PERSONAL, "correct horse")
    assert "may not" in str(raised.value)


def test_permission_is_asked_of_networkmanager():
    assert wifi(FakeNM(permissions="yes")).allowed()
    assert not wifi(FakeNM(permissions="auth")).allowed()


def test_the_status_says_which_network_and_address():
    nm = FakeNM(aps=[ap("Home")])
    nm.device_state, nm.active_ap, nm.address = 100, "/ap/0", "192.168.1.20"
    assert wifi(nm).status() == {"state": "connected", "ssid": "Home", "address": "192.168.1.20"}
    nm.device_state = 20
    assert wifi(nm).status()["state"] == "off"


def test_without_a_built_in_wifi_nothing_is_offered():
    home = homewifi.HomeWifi(bus=FakeNM())
    assert home.status()["state"] == "none"
    with pytest.raises(homewifi.Refused):
        home.join("Home", homewifi.PERSONAL, "correct horse")


def test_the_built_in_wifi_is_the_one_wifi_not_on_usb():
    adapters = [{"interface": "wlan1", "external": True}, {"interface": "wlan0", "external": False}]
    assert REAL_BUILTIN(adapters) == "wlan0"
    assert REAL_BUILTIN([{"interface": "wlan1", "external": True}]) is None
    assert REAL_BUILTIN(adapters + [{"interface": "wlan2", "external": False}]) is None, "unsure: none"


# The service the screen reads.

class FakeWifi:
    def __init__(self):
        self.joined, self.forgot = [], []
        self.fail = None

    def status(self):
        return {"state": "disconnected", "ssid": "", "address": ""}

    def saved(self):
        return []

    def networks(self):
        return [{"ssid": "Home", "signal": 70, "security": "psk", "ghz": 2.4}]

    def allowed(self):
        return True

    def join(self, ssid, security, password="", hidden=False):
        if self.fail:
            raise homewifi.Refused(self.fail)
        self.joined.append((ssid, security, password, hidden))

    def join_saved(self, path):
        self.joined.append(path)

    def forget(self, path):
        self.forgot.append(path)


def wait_idle(service):
    import time
    deadline = time.monotonic() + 5
    while (service.busy or service._reading) and time.monotonic() < deadline:
        time.sleep(0.01)


def test_the_service_joins_in_the_background_and_starts_the_uploads_once_joined():
    kicked = []
    service = homewifi.Service(FakeWifi(), on_joined=lambda: kicked.append(1))
    assert service.join("Home", homewifi.PERSONAL, "correct horse")
    wait_idle(service)
    assert service.take_result() == (True, "Joined Home") and kicked == [1]
    assert service.take_result() is None


def test_a_failed_join_says_why_and_starts_nothing():
    kicked = []
    fake = FakeWifi()
    fake.fail = "Wrong password, or the network did not answer."
    service = homewifi.Service(fake, on_joined=lambda: kicked.append(1))
    service.join("Home", homewifi.PERSONAL, "wrong")
    wait_idle(service)
    assert service.take_result() == (False, fake.fail) and kicked == []


def test_the_view_is_read_in_the_background():
    service = homewifi.Service(FakeWifi())
    service.refresh()
    wait_idle(service)
    assert service.view["networks"][0]["ssid"] == "Home" and service.view["allowed"] is True


# The screen.

def test_the_screen_never_joins_during_a_wardrive(monkeypatch):
    from quartermaster.ui.screens.homewifi import HomeWifi, rows
    service = homewifi.Service(FakeWifi())
    service.view = {"status": {"state": "disconnected", "ssid": "", "address": ""},
                    "networks": FakeWifi().networks(), "saved": [], "allowed": True}
    toasts, pushed = [], []
    app = types.SimpleNamespace(home_wifi=lambda: service, wardriving=True, square=None, cfg={},
                                toast=lambda text, *a, **k: toasts.append(text), push=pushed.append)
    screen = HomeWifi()

    class Key(str):
        name, repeat = "ENTER", False
    assert screen.handle(Key("ENTER"), app)
    assert pushed == [] and "wardrive" in toasts[0] and service.busy == ""
    app.wardriving = False
    screen.handle(Key("ENTER"), app)
    assert pushed and pushed[0].secret, "the password is typed hidden"
    assert rows(service.view)[-1][0] == "hidden"


def test_the_rows_put_heard_networks_first_then_saved_ones_then_a_hidden_one():
    from quartermaster.ui.screens.homewifi import rows
    view = {"networks": [{"ssid": "Home", "signal": 70, "security": "psk", "ghz": 2.4}],
            "saved": [{"path": "/1", "id": "Phone", "ssid": "Phone", "ours": False},
                      {"path": "/2", "id": homewifi.PREFIX + "Home", "ssid": "Home", "ours": True}]}
    assert [(kind, ssid, saved and saved["path"]) for kind, ssid, _, saved in rows(view)] == [
        ("heard", "Home", "/2"), ("saved", "Phone", "/1"), ("hidden", "Add a hidden network", None)]
