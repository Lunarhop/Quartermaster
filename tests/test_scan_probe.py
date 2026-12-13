"""tools/scan_probe.py: what it reads from the kernel's scan events and from a scan dump, and what it prints."""

import io
import re
import types

from quartermaster.radio import wifi
from tools import scan_probe

DUMP = (b"BSS 02:00:00:00:00:01(on wlan1)\n\tlast seen: 812.4s [boottime]\n\tfreq: 2437\n\tsignal: -61.00 dBm\n"
        b"\tlast seen: 120 ms ago\n\tSSID: harbor\n"
        b"BSS 02:00:00:00:00:02(on wlan1)\n\tlast seen: 809.0s [boottime]\n\tfreq: 5180\n\tsignal: -70.00 dBm\n"
        b"\tlast seen: 3400 ms ago\n\tSSID: quay\n"
        b"BSS 02:00:00:00:00:03(on wlan1)\n\tlast seen: 812.5s [boottime]\n\tfreq: 6135\n\tsignal: -80.00 dBm\n"
        b"\tlast seen: 20 ms ago\n\tSSID: \n")
LINES = (b"1796270500.100000: wlan1 (phy #1): scan started\n"
         b"1796270500.200000: wlan0 (phy #0): scan started\n"
         b"1796270500.300000: phy #1: regulatory domain change\n"
         b'1796270504.600000: wlan1 (phy #1): scan finished: 2412 2437 2462 5180 5955 6135, ""\n'
         b"1796270505.000000: wlan1 (phy #1): scan started\n"
         b"1796270506.500000: wlan1 (phy #1): scan aborted: 2412 2437, \n")


class Child:
    def __init__(self, lines):
        self.stdout = io.BytesIO(lines)


def events(lines=LINES):
    heard = scan_probe.Events()
    heard.child = Child(lines)
    heard._read()
    return heard


def test_the_kernels_scan_events_are_read_per_interface_with_their_own_times():
    heard = events()
    assert [(row["iface"], row["kind"]) for row in heard.rows] == [
        ("wlan1", "started"), ("wlan0", "started"), ("wlan1", "finished"), ("wlan1", "started"), ("wlan1", "aborted")]
    assert heard.rows[0]["t"] == 1796270500.1 and heard.rows[2]["freqs"] == [2412, 2437, 2462, 5180, 5955, 6135]
    assert heard.sweeps("wlan1", 0, 2e9) == [(1796270500.1, 1796270504.6, [2412, 2437, 2462, 5180, 5955, 6135]),
                                             (1796270505.0, 1796270506.5, [2412, 2437])]
    assert heard.sweeps("wlan0", 0, 2e9) == [], "a sweep that never ended is not a whole sweep"
    assert heard.sweeping("wlan1", 1796270502) and not heard.sweeping("wlan1", 1796270504.8)
    assert heard.sweeping("wlan0", 1796270509) and not heard.sweeping("wlan2", 1796270509)
    assert heard.wait("wlan1", ("finished", "aborted"), 1796270505.0, 0)["kind"] == "aborted"
    assert heard.wait("wlan1", ("started",), 1796270505.0, 0) is None
    assert scan_probe.by_band(heard.rows[2]["freqs"]) == {"2.4": 3, "5": 1, "6": 2}


def test_a_dump_gives_the_networks_heard_in_the_window_by_band_and_nothing_else():
    assert scan_probe.heard(DUMP, 300) == {b"02:00:00:00:00:01": "2.4", b"02:00:00:00:00:03": "6"}
    assert set(scan_probe.heard(DUMP, 5000).values()) == {"2.4", "5", "6"} and scan_probe.heard(b"", 5000) == {}
    assert [scan_probe.band(freq) for freq in (2412, 2484, 5180, 5885, 5955, 7115)] == ["2.4", "2.4", "5", "5", "6",
                                                                                         "6"]


def test_the_loop_of_the_app_ends_when_the_count_stands_still_or_at_its_limit(monkeypatch):
    clock = [100.0]
    dumps = [b"", DUMP, DUMP]
    monkeypatch.setattr(scan_probe.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(scan_probe.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(scan_probe, "run", lambda args, **more: (0, "", "", 0.0))
    monkeypatch.setattr(scan_probe, "dump", lambda iface: (dumps.pop(0) if dumps else b"", 0.01))
    done = scan_probe.app_sweep("wlan1")
    assert done["elapsed"] == 3.0 and not done["limit"] and not done["refused"] and len(done["found"]) == 3
    clock[0] = 200.0
    late = scan_probe.app_sweep("wlan1")
    assert late["elapsed"] == 12.0 and late["limit"] and late["found"] == {}
    monkeypatch.setattr(scan_probe, "run", lambda args, **more: (4, "", "Error: not authorized", 0.0))
    clock[0] = 300.0
    assert scan_probe.app_sweep("wlan1")["refused"]


def test_wpa_supplicant_is_asked_as_networkmanager_asks_it_and_for_a_list_of_channels(monkeypatch):
    asked = []
    monkeypatch.setattr(scan_probe, "bus", lambda *args: asked.append(args) or (0, "", "", 0.02))
    state = {"wpas": "/fi/w1/wpa_supplicant1/Interfaces/4"}
    assert scan_probe.ask_wpas("wlan1", state) == (True, "", 0.02)
    assert asked[0][3:] == ("fi.w1.wpa_supplicant1.Interface", "Scan", "a{sv}", "2", "Type", "s", "active",
                            "AllowRoam", "b", "false")
    scan_probe.ask_wpas("wlan1", state, [2412, 2437])
    assert asked[1][5:] == ("a{sv}", "3", "Type", "s", "active", "AllowRoam", "b", "false", "Channels", "a(uu)", "2",
                            "2412", "20", "2437", "20")
    monkeypatch.setattr(scan_probe, "bus", lambda *args: (1, "", "Call failed: Scan request rejected", 0.02))
    assert scan_probe.ask_wpas("wlan1", state) == (False, "Call failed: Scan request rejected", 0.02)


def test_the_report_holds_numbers_only_never_a_name_or_an_address():
    lines = []
    found = scan_probe.heard(DUMP, 5000)
    scan_probe.tell(lines.append, {"loop": "app", "seconds": 60.0, "sweeps": 5, "kernel_sweeps": 4,
                                   "kernel_sweep_s": [5.1, 5.0], "ended_early": 3, "no_sweep_of_its_own": 2,
                                   "waited_the_limit": 1, "refused": 0, "said": "", "sweep_s": [3.1, 12.0],
                                   "found": found, "cpu": 1.2})
    scan_probe.tell(lines.append, {"loop": "nm", "seconds": 60.0, "sweeps": 9, "never_started": 0, "never_ended": 0,
                                   "aborted": 0, "errors": 0, "said": [], "sweep_s": [5.0], "start_after_ask_s": [0.3],
                                   "cycle_s": [5.3], "ask_ms": 200.0, "dump_ms": 80.0, "event_late_ms": 3.0,
                                   "lastscan_lag_s": [0.1], "channels": {"2.4": 13, "5": 25, "6": 59}, "freqs": [],
                                   "fresh": [3], "found": found, "cpu": 0.4},
                    [{"loop": "app", "found": {b"02:00:00:00:00:01": "2.4"}}])
    text = "\n".join(lines)
    assert "5 sweeps in 60 s, but the kernel made 4" in text and "Ended early 3" in text
    assert "by band: 2.4 GHz 1, 5 GHz 1, 6 GHz 1" in text and "against app: both 1, only nm 2, only app 0" in text
    assert not re.search(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", text) and "harbor" not in text and "quay" not in text


IW_DEV = ("phy#1\n\tInterface wlan1\n\t\tifindex 4\n\t\twdev 0x100000001\n\t\taddr 02:00:00:00:00:0a\n"
          "\t\ttype managed\n\t\ttxpower 3.00 dBm\n\t\tmulticast TXQ:\n\t\t\tqsz-byt\tqsz-pkt\n\t\t\t0\t0\n"
          "phy#0\n\tUnnamed/non-netdev interface\n\t\twdev 0x2\n\t\taddr 02:00:00:00:00:0b\n\t\ttype P2P-device\n"
          "\tInterface wlan0\n\t\tifindex 3\n\t\twdev 0x1\n\t\taddr 02:00:00:00:00:0c\n\t\ttype managed\n"
          "\t\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz\n\t\ttxpower 31.00 dBm\n"
          "phy#2\n\tInterface mon0\n\t\tifindex 5\n\t\ttype monitor\n")


def test_every_station_interface_is_found_whatever_order_iw_lists_the_radios_in(monkeypatch):
    """On a CardputerZero, iw lists the USB adapter first and then the built-in radio, whose P2P device comes before
    its own interface: its type belongs to no interface."""
    said = {"iw": (0, IW_DEV, "", 0.0), "nmcli": (0, "wlan1:wifi:disconnected\nwlan0:wifi:connected\n", "", 0.0)}
    monkeypatch.setattr(scan_probe, "run", lambda args, **more: said[args[0]])
    found = scan_probe.interfaces()
    assert [(item["name"], item["type"], item["state"]) for item in found] == [
        ("wlan1", "managed", "disconnected"), ("wlan0", "managed", "connected")]


def test_signs_of_short_usb_power_and_of_radios_that_did_not_answer_are_counted_and_never_quoted(monkeypatch):
    kernel = ("[ 10.1] usb 1-1.2: USB disconnect, device number 5\n[ 11.0] wlan1: authenticate with 02:00:00:00:00:01\n"
              "[ 12.4] hwmon hwmon1: Undervoltage detected!\n[ 13.0] usb 1-1.2: device descriptor read/64, error -110\n"
              "[ 14.2] usb 1-1.3: reset high-speed USB device number 7 using xhci_hcd\n"
              "[ 14.6] mt7921u 1-1.3:1.0: vendor request req:63 off:0000 failed:-110\n"
              "[ 15.0] mt7921u 1-1.3:1.0: Message 00020009 (seq 5) timeout\n"
              "[ 15.3] mt7921u 1-1.3:1.0: timed out waiting for pending tx\n"
              "[ 15.9] mt7921u 1-1.3:1.0: chip reset failed\n[ 15.95] mt7921u 1-1.3:1.0: driver own failed\n"
              "[ 15.97] mt7921u 1-1.3:1.0: hardware init failed\n"
              "[ 16.1] ieee80211 phy0: brcmf_cfg80211_scan: scan error (-52)\n"
              "[ 16.2] ieee80211 phy0: brcmf_escan_timeout: timer expired\n"
              "[ 16.4] ieee80211 phy0: brcmf_cfg80211_scan: Scanning already: status (1)\n"
              "[ 17.0] wlan0: timer expired for the link test\n[ 17.2] mt7921u 1-1.3:1.0: Message 00020009 (seq 6)\n")
    said = {"vcgencmd": (0, "throttled=0x50005\n", "", 0.0), "dmesg": (0, kernel, "", 0.0)}
    monkeypatch.setattr(scan_probe, "run", lambda args, **more: said[args[0]])
    assert scan_probe.power() == ("0x50005", 5, 8, 17.2)
    said["dmesg"] = (0, kernel + "[ 18.0] usb 1-1.2: device not accepting address 6, error -71\n"
                     "[ 18.2] usb 1-1.3: can't set config #1, error -71\n"
                     "[ 18.5] usb 1-1-port2: over-current change #1\n[ 19.0] usb 1-1.3: USB disconnect, device number 7\n"
                     "[ 19.1] usb 1-1.4: new high-speed USB device number 8 using xhci_hcd\n"
                     "[ 19.2] usb 1-1-port4: Cannot enable. Maybe the USB cable is bad?\n"
                     "[ 19.3] usb 1-1.4: unable to enumerate USB device\n"
                     "[ 19.4] hub 1-1:1.0: hub_ext_port_status failed (err = -71)\n"
                     "[ 19.5] mt7921u 1-1.3:1.0: Message 00020010 (seq 2) timeout\n"
                     "[ 19.6] wlan1: deauthenticating from 02:00:00:00:00:01\n", "", 0.0)
    assert scan_probe.power(17.2) == ("0x50005", 7, 1, 19.6), "only what the kernel wrote during the run"
    said["dmesg"] = (0, "[ 900.0] usb 1-1.3: USB disconnect, device number 9\n", "", 0.0)
    assert scan_probe.power(17.2) == ("0x50005", 1, 0, 900.0), "older lines that dropped out of the log hide nothing"
    said["vcgencmd"], said["dmesg"] = (127, "", "FileNotFoundError", 0.0), (1, "", "Operation not permitted", 0.0)
    assert scan_probe.power() == (None, None, None, None)


def test_the_scanner_of_the_copy_the_tool_lies_in_is_found_and_a_lone_tool_says_why_not(tmp_path, monkeypatch):
    monkeypatch.setattr(scan_probe.sys, "path", list(scan_probe.sys.path))
    assert scan_probe.app_scanner() == (wifi, "")
    monkeypatch.delattr(wifi, "ScanEvents")
    assert scan_probe.app_scanner() == (None, "this copy ends its sweeps by polling only")
    monkeypatch.setattr(scan_probe, "__file__", str(tmp_path / "tools" / "scan_probe.py"))
    assert scan_probe.app_scanner() == (None, "this tool is not in a copy of the repository")


class Fleet:
    """A fleet that reads twice on each adapter while it polls and three times while it listens."""

    made = []

    def __init__(self, adapters, sink):
        self.adapters, self.sink, self.events, self.state = adapters, sink, types.SimpleNamespace(closed=False), "new"
        Fleet.made.append(self)

    def start(self):
        """Each read hands on one network while it polls and two while it listens, a second after the read before.
        The third read while it listens hands on the hearing of the second read again."""
        self.reads, self.state = (2 if self.events.closed else 3), "started"
        for adapter in self.adapters:
            for read in range(self.reads):
                self.sink([{"bssid": "02:00:00:00:00:01", "lag": 1.0 + (read == 2)},
                           {"bssid": "02:00:00:00:00:02", "lag": 1.0 + (read == 2)}][:self.reads - 1], adapter)

    def status(self):
        if self.state == "stopped":
            return []
        return [{"interface": adapter["interface"], "method": "nm+iw", "sweeps": self.reads,
                 "error": "" if adapter["interface"] == "wlan1" else "wlan0: Device or resource busy (-16)"}
                for adapter in self.adapters]

    @property
    def scanners(self):
        if self.state == "stopped":
            return []
        return [types.SimpleNamespace(interface=adapter["interface"],
                                      blind=2 if adapter["interface"] == "wlan0" and self.reads == 3 else 0)
                for adapter in self.adapters]

    def stop(self):
        self.state = "stopped"


def test_the_scanner_of_the_app_is_tried_on_every_adapter_at_once_first_polling_then_with_the_events(monkeypatch):
    settled, lines = [], []
    heard = types.SimpleNamespace(settle=settled.append,
                                  sweeps=lambda name, first, last: [(1.0, 6.0, []), (6.5, 11.5, [])])
    slept, clock = [], [100.0]
    monkeypatch.setattr(scan_probe.time, "sleep", slept.append)
    monkeypatch.setattr(scan_probe.time, "monotonic", lambda: clock.__setitem__(0, clock[0] + 1) or clock[0])
    monkeypatch.setattr(Fleet, "made", [])
    scan_probe.trial(types.SimpleNamespace(WifiFleet=Fleet), ["wlan1", "wlan0"], heard, 90, lines.append, ["wlan1"])
    polling, listening = Fleet.made
    assert (polling.events.closed, listening.events.closed) == (True, False) and slept == [90, 90]
    assert polling.state == listening.state == "stopped" and settled == ["wlan1", "wlan0"] * 2
    assert polling.adapters == [{"interface": "wlan1", "external": True}, {"interface": "wlan0", "external": False}]
    assert polling.stagger == listening.stagger == 1.5, "USB adapters start apart, as Power guard starts them"
    text = "\n".join(lines)
    kernel = "the kernel made 2 sweeps (each 5.0 (5.0 to 5.0, 2) s, idle between them 0.5 (0.5 to 0.5, 1) s)"
    assert ("polling wlan1: 2 reads in 0 s by nm+iw, %s, networks 1, sightings 2, fewest for one network 2, the same "
            "sighting again 0, handed on 1.0 (1.0 to 1.0, 2) s after it was heard" % kernel in text)
    assert ("events  wlan1: 3 reads in 0 s by nm+iw, %s, networks 2, sightings 4, fewest for one network 2, the same "
            "sighting again 2, handed on 1.0 (1.0 to 1.0, 4) s after it was heard" % kernel in text)
    assert "events  wlan0: 3 reads" in text and text.count("went back to polling") == 1
    assert text.count("error: wlan0: Device or resource busy (-16)") == 2 and text.count("CPU") == 2
    assert not re.search(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", text)


def test_the_tool_tries_the_scanner_of_its_own_copy_even_where_another_copy_of_the_app_comes_first(tmp_path,
                                                                                                    monkeypatch):
    other = tmp_path / "installed" / "quartermaster"
    (other / "radio").mkdir(parents=True)
    (other / "__init__.py").write_text("")
    (other / "radio" / "__init__.py").write_text("")
    (other / "radio" / "wifi.py").write_text("class AdapterScanner:\n    pass\n")
    monkeypatch.setattr(scan_probe.sys, "path", [str(tmp_path / "installed")] + list(scan_probe.sys.path))
    for name in ("quartermaster", "quartermaster.radio", "quartermaster.radio.wifi", "quartermaster.system",
                 "quartermaster.system.faults"):
        monkeypatch.delitem(scan_probe.sys.modules, name, raising=False)
    found, why = scan_probe.app_scanner()
    assert why == "" and found.__file__ == wifi.__file__


def probe_main(monkeypatch, seen, *argv):
    said, tested = [], []
    monkeypatch.setenv("PATH", scan_probe.os.environ.get("PATH", ""))
    monkeypatch.setattr(scan_probe.sys, "argv", ["scan_probe.py", "--out", "/nonexistent/report.txt"] + list(argv))
    monkeypatch.setattr(scan_probe, "print", lambda text, **more: said.append(text), raising=False)
    monkeypatch.setattr(scan_probe, "facts", lambda say: None)
    monkeypatch.setattr(scan_probe, "power", lambda since=None: ("0x0", 7, 2, 50.0) if since is None else (
        "0x0", 3 if since == 50.0 else 99, 1, 80.0))
    monkeypatch.setattr(scan_probe, "Events", lambda: types.SimpleNamespace(
        start=lambda: None, stop=lambda: None, error="", child=None, between_all=lambda first, last: []))
    monkeypatch.setattr(scan_probe, "interfaces", lambda: [{"name": "wlan1", "driver": "mt7921u", "usb": True,
                                                            "state": "disconnected"}])
    monkeypatch.setattr(scan_probe, "watch", lambda events, seconds, say: seen.pop(0))
    monkeypatch.setattr(scan_probe, "nm_device", lambda name: "")
    monkeypatch.setattr(scan_probe, "wpas_interface", lambda name: ("", "not allowed"))
    monkeypatch.setattr(scan_probe, "costs", lambda name, state, say: None)
    monkeypatch.setattr(scan_probe, "app_loop", lambda name, events, seconds: tested.append(name) or {"found": {}})
    monkeypatch.setattr(scan_probe, "event_loop", lambda *args, **more: {"freqs": []})
    monkeypatch.setattr(scan_probe, "tell", lambda *args: None)
    scan_probe.main()
    return said, tested


def test_a_short_burst_of_sweeps_while_no_wardrive_runs_does_not_cancel_the_run(monkeypatch):
    """NetworkManager sweeps an idle adapter a few times in a row by itself. A wardrive keeps sweeping."""
    said, tested = probe_main(monkeypatch, [{"wlan1": 3}, {"wlan1": 4}, {"wlan1": 2}], "--trial", "0")
    assert said[0].startswith("QM-SCAN-PROBE 4, ") and said[-1] == "DONE" and tested == ["wlan1"]
    assert "Listening for 34 s:" in said and "Too few sweeps for a wardrive in the last 50 s: testing now." in said
    said, tested = probe_main(monkeypatch, [{"wlan1": 2}, {"wlan1": 4}, {"wlan1": 3}], "--trial", "0")
    assert tested == [] and "A wardrive is on: stop it, then run this tool again." in said and said[-1] == "DONE"
    assert any("a wardrive may be on. Listening for 100 s more to be sure." in line for line in said)
    said, tested = probe_main(monkeypatch, [{"wlan1": 1}], "--trial", "0")
    assert tested == ["wlan1"] and not any("wardrive" in line for line in said)


def test_the_kernel_lines_written_during_the_run_are_told_apart_from_those_before(monkeypatch):
    said, tested = probe_main(monkeypatch, [{"wlan1": 0}], "--trial", "0")
    assert said[-3:] == [
        "USB power: under-voltage flags 0x0 before and 0x0 after, kernel lines about USB trouble 7 before and 3 during",
        "Radios: kernel lines about a command or a scan that a radio did not answer, 2 before and 1 during", "DONE"]
