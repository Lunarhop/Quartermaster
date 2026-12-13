#!/usr/bin/env python3
"""Measure how fast each Wi-Fi adapter of this device really sweeps, and how much of that a scan loop gets.

Run it on the device as the user that runs Quartermaster, with the wardrive stopped:

    python3 scan_probe.py

It starts sweeps the ways an app without root can (through NetworkManager and through wpa_supplicant), watches the
kernel's own "scan started" and "scan finished" events beside them, and compares three loops on each adapter:

    app     the loop Quartermaster has used so far: ask NetworkManager, then read the results every second until
            their number stands still
    nm      ask NetworkManager, wait for the kernel to say the sweep is over, read the results once
    wpas    the same, asking wpa_supplicant directly

Run from a copy of the repository, it then tries the scanner of that copy on all adapters at once, as a wardrive
does: first polling, then with the kernel's events.

It prints numbers only. No network name and no address is printed or kept. Nothing is connected to and no setting
is changed. With two USB adapters it takes about a quarter of an hour. During a wardrive, run it with --watch 120
instead: it then only listens, and says how often the sweeps of that wardrive really start.
"""

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time

EVENT = re.compile(r"^(?:(\d+\.\d+): )?(\S+) \(phy #(\d+)\): scan (started|finished|aborted)(?::\s*(.*))?$")
BSS = re.compile(rb"(?:^|\n)BSS ([0-9a-f:]{17})(.*?)(?=\nBSS [0-9a-f:]{17}|\Z)", re.S)
AGO = re.compile(rb"\n\tlast seen: ([0-9]{1,12}) ms ago")
FREQ = re.compile(rb"\n\tfreq: ([0-9]{4,5})")
NM, NM_PATH = "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"
WPAS, WPAS_PATH = "fi.w1.wpa_supplicant1", "/fi/w1/wpa_supplicant1"
POLL, LIMIT = 1.0, 12.0
TROUBLE = re.compile(r"under-?voltage|over-current|usb disconnect|descriptor read|vendor request\b[^\n]*?\bfailed|"
                     r"reset \S+ usb device|not accepting address|unable to enumerate|cannot enable|"
                     r"hub_ext_port_status failed|(?:error|err|status|ret|failed)[ =:,]*-71\b", re.I)
RADIO = re.compile(r"message [0-9a-f]+ \(seq \d+\) timeout|timed out waiting for pending tx|chip reset failed|"
                   r"driver own failed|hardware init failed|brcmf_\w+: (?:scan error|scan abort failed|"
                   r"scanning (?:already|being aborted|suppressed)|timer expired)", re.I)
STAMP = re.compile(r"\[\s*(\d+\.\d+)\]")


def run(args, timeout=20, text=True):
    """A command's (exit code, output, errors, seconds). A command that is missing or hangs says so in errors."""
    began = time.monotonic()
    try:
        done = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
        out, err, code = done.stdout, done.stderr.decode("utf-8", "replace"), done.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        out, err, code = b"", "%s: %s" % (type(exc).__name__, exc), 127
    return code, (out.decode("utf-8", "replace") if text else out), err.strip(), time.monotonic() - began


def bus(*args):
    return run(["busctl", "--system"] + list(args), timeout=10)


def band(freq):
    return "2.4" if freq < 3000 else "5" if freq < 5925 else "6"


def by_band(freqs):
    return {name: sum(1 for freq in freqs if band(freq) == name) for name in ("2.4", "5", "6")}


class Events:
    """The kernel's scan events, as `iw event` prints them."""

    def __init__(self):
        self.rows, self.heard, self.child, self.error = [], threading.Condition(), None, ""

    def start(self):
        args = ["iw", "event", "-t"]
        if shutil.which("stdbuf"):
            args = ["stdbuf", "-oL"] + args
        try:
            self.child = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.error = str(exc)
            return
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.child.stdout:
            read = time.time()
            found = EVENT.match(line.decode("utf-8", "replace").strip())
            if not found:
                continue
            listed = [int(freq) for freq in re.findall(r"\b\d{4}\b", (found.group(5) or "").split(",")[0])]
            row = {"t": float(found.group(1) or read), "read": read, "iface": found.group(2),
                   "kind": found.group(4), "freqs": listed}
            with self.heard:
                self.rows.append(row)
                self.heard.notify_all()

    def stop(self):
        if self.child is not None:
            self.child.terminate()

    def wait(self, iface, kinds, after, timeout):
        """The first event of these kinds on the interface later than a time, or None when none comes."""
        end = time.monotonic() + timeout
        with self.heard:
            while True:
                for row in self.rows:
                    if row["iface"] == iface and row["kind"] in kinds and row["t"] > after:
                        return row
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.heard.wait(left)

    def between(self, iface, first, last):
        with self.heard:
            return [row for row in self.rows if row["iface"] == iface and first <= row["t"] <= last]

    def between_all(self, first, last):
        with self.heard:
            return [row for row in self.rows if first <= row["t"] <= last]

    def sweeping(self, iface, at):
        """Whether a sweep of the interface was under way at that time."""
        with self.heard:
            before = [row for row in self.rows if row["iface"] == iface and row["t"] <= at]
        return bool(before) and before[-1]["kind"] == "started"

    def settle(self, iface, timeout=20):
        """Wait until no sweep of the interface is under way, so that the next ask is not lost."""
        end = time.monotonic() + timeout
        while self.sweeping(iface, time.time()) and time.monotonic() < end:
            time.sleep(0.1)
        time.sleep(0.3)

    def sweeps(self, iface, first, last):
        """Each whole sweep in a stretch of time, as (start, end, frequencies)."""
        found, began = [], None
        for row in self.between(iface, first, last):
            if row["kind"] == "started":
                began = row["t"]
            elif began is not None:
                found.append((began, row["t"], row["freqs"]))
                began = None
        return found


def heard(raw, window):
    """The addresses in a scan dump that were heard within so many milliseconds, each with its band."""
    found = {}
    for block in BSS.finditer(raw):
        ago, freq = AGO.search(block.group(2)), FREQ.search(block.group(2))
        if ago and int(ago.group(1)) <= window:
            found[block.group(1)] = band(int(freq.group(1))) if freq else "?"
    return found


def dump(iface):
    code, out, _, took = run(["iw", "dev", iface, "scan", "dump"], text=False)
    return (out if code == 0 else b""), took


def interfaces():
    """The Wi-Fi interfaces that scan as a station, with what NetworkManager says of each."""
    found, current = [], None
    for line in run(["iw", "dev"])[1].splitlines():
        words = line.split()
        if words[:1] == ["Interface"] and len(words) > 1:
            current = {"name": words[1], "type": ""}
            found.append(current)
        elif line[:1] not in ("\t", " ") or words[:1] == ["Unnamed/non-netdev"]:
            current = None
        elif words[:1] == ["type"] and current is not None and len(words) > 1:
            current["type"] = words[1]
    states = {}
    for line in run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"])[1].splitlines():
        parts = line.split(":")
        if len(parts) >= 3:
            states[parts[0]] = parts[2]
    for item in found:
        device = os.path.realpath("/sys/class/net/%s/device" % item["name"])
        item["state"] = states.get(item["name"], "unknown")
        item["driver"] = os.path.basename(os.path.realpath(device + "/driver"))
        item["usb"] = "/usb" in device
    return [item for item in found if item["type"] == "managed"]


def quoted(text):
    found = re.search(r'"([^"]+)"', text)
    return found.group(1) if found else ""


def nm_device(iface):
    code, out, _, _ = bus("call", NM, NM_PATH, NM, "GetDeviceByIpIface", "s", iface)
    return quoted(out) if code == 0 else ""


def last_scan(path):
    code, out, _, _ = bus("get-property", NM, path, NM + ".Device.Wireless", "LastScan")
    return out.split()[-1] if code == 0 and out.split() else ""


def wpas_interface(iface):
    code, out, err, _ = bus("call", WPAS, WPAS_PATH, WPAS, "GetInterface", "s", iface)
    return (quoted(out), "") if code == 0 and quoted(out) else ("", (err or out)[:120])


def ask_nm(iface, state, freqs=None):
    code, _, err, took = run(["nmcli", "device", "wifi", "rescan", "ifname", iface], timeout=10)
    return code == 0, err[:120], took


def ask_wpas(iface, state, freqs=None):
    args = ["call", WPAS, state["wpas"], WPAS + ".Interface", "Scan", "a{sv}", "3" if freqs else "2",
            "Type", "s", "active", "AllowRoam", "b", "false"]
    if freqs:
        args += ["Channels", "a(uu)", str(len(freqs))]
        for freq in freqs:
            args += [str(freq), "20"]
    code, out, err, took = bus(*args)
    return code == 0, (err or out)[:120], took


def app_sweep(iface):
    """One sweep as Quartermaster has done it so far when it may not start a scan itself."""
    started, wall = time.monotonic(), time.time()
    code, _, err, _ = run(["nmcli", "device", "wifi", "rescan", "ifname", iface], timeout=10)
    previous, deadline = -1, started + LIMIT
    while True:
        time.sleep(POLL)
        raw, _ = dump(iface)
        window = (time.monotonic() - started) * 1000 + 300
        fresh = sum(1 for ago in AGO.findall(raw) if int(ago) <= window)
        steady = bool(fresh) and fresh == previous
        if steady or time.monotonic() >= deadline:
            elapsed = time.monotonic() - started
            return {"asked": wall, "end": time.time(), "elapsed": elapsed, "limit": not steady, "refused": code != 0,
                    "said": err[:120], "found": heard(raw, elapsed * 1000 + 1500)}
        previous = fresh


def app_loop(iface, events, seconds):
    events.settle(iface)
    rows, first, end = [], time.time(), time.monotonic() + seconds
    usage = os.times()
    while time.monotonic() < end:
        rows.append(app_sweep(iface))
    last, spent = time.time(), os.times()
    time.sleep(0.3)
    found, own = {}, 0
    for row in rows:
        found.update(row["found"])
        own += any(event["kind"] == "started" for event in events.between(iface, row["asked"] - 0.05, row["end"]))
    real = events.sweeps(iface, first - 0.05, last + 0.3)
    return {"loop": "app", "seconds": last - first, "sweeps": len(rows), "kernel_sweeps": len(real),
            "kernel_sweep_s": [round(b - a, 2) for a, b, _ in real],
            "ended_early": sum(1 for row in rows if events.sweeping(iface, row["end"])),
            "no_sweep_of_its_own": len(rows) - own, "waited_the_limit": sum(1 for row in rows if row["limit"]),
            "refused": sum(1 for row in rows if row["refused"]),
            "said": next((row["said"] for row in rows if row["said"]), ""),
            "sweep_s": [round(row["elapsed"], 1) for row in rows], "found": found, "cpu": cpu(usage, spent)}


def cpu(before, after):
    return round(sum(after[:4]) - sum(before[:4]), 2)


def event_loop(name, iface, events, seconds, ask, state, freqs=None, most=None):
    """Sweeps asked one after another, each read once when the kernel says it is over."""
    events.settle(iface)
    rows, found, said, first = [], {}, [], time.time()
    end, usage, lag = time.monotonic() + seconds, os.times(), []
    while time.monotonic() < end and (most is None or len(rows) < most):
        mark = last_scan(state["nm"]) if name == "nm" and len(lag) < 3 and state.get("nm") else ""
        asked = time.time()
        ok, words, took = ask(iface, state, freqs)
        if not ok:
            said.append(words)
            if events.wait(iface, ("finished", "aborted"), asked, 15) is None:
                time.sleep(1.0)
            continue
        began = events.wait(iface, ("started",), asked - 0.05, 12)
        if began is None:
            rows.append({"asked": asked, "began": None})
            continue
        done = events.wait(iface, ("finished", "aborted"), began["t"], 45)
        if done is None:
            rows.append({"asked": asked, "began": began["t"], "done": None})
            continue
        if mark:
            until = time.monotonic() + 2.0
            while time.monotonic() < until and last_scan(state["nm"]) == mark:
                time.sleep(0.05)
            lag.append(round(time.time() - done["t"], 2))
        raw, read = dump(iface)
        fresh = heard(raw, (time.time() - began["t"]) * 1000 + 300)
        found.update(fresh)
        rows.append({"asked": asked, "began": began["t"], "done": done["t"], "aborted": done["kind"] == "aborted",
                     "freqs": done["freqs"], "fresh": len(fresh), "dump": read, "ask": took,
                     "late": done["read"] - done["t"]})
    last, spent = time.time(), os.times()
    whole = [row for row in rows if row.get("done")]
    starts = [row["began"] for row in whole]
    return {"loop": name, "seconds": last - first, "sweeps": len(whole),
            "never_started": sum(1 for row in rows if row["began"] is None),
            "never_ended": sum(1 for row in rows if row["began"] and not row.get("done")),
            "aborted": sum(1 for row in whole if row["aborted"]), "errors": len(said), "said": said[:2],
            "sweep_s": [round(row["done"] - row["began"], 2) for row in whole],
            "start_after_ask_s": [round(row["began"] - row["asked"], 2) for row in whole],
            "cycle_s": [round(b - a, 2) for a, b in zip(starts, starts[1:])],
            "ask_ms": mean([row["ask"] * 1000 for row in whole]), "dump_ms": mean([row["dump"] * 1000 for row in whole]),
            "event_late_ms": mean([row["late"] * 1000 for row in whole]), "lastscan_lag_s": lag,
            "channels": by_band(whole[-1]["freqs"]) if whole else {}, "freqs": whole[-1]["freqs"] if whole else [],
            "fresh": [row["fresh"] for row in whole], "found": found, "cpu": cpu(usage, spent)}


def mean(values):
    return round(statistics.mean(values), 2) if values else None


def spread(values):
    return "none" if not values else "%s (%s to %s, %d)" % (mean(values), min(values), max(values), len(values))


def root_sweeps(iface, count):
    """Sweeps started as root with iw, which is what Direct scans does through the radio helper."""
    rows, found = [], {}
    for _ in range(count):
        code, out, err, took = run(["sudo", "-n", "iw", "dev", iface, "scan"], timeout=60, text=False)
        if code != 0:
            return {"loop": "root", "said": err[:120], "sweep_s": rows, "found": found}
        rows.append(round(took, 2))
        found.update(heard(out, took * 1000 + 1500))
    return {"loop": "root", "said": "", "sweep_s": rows, "found": found}


def facts(say):
    say("kernel %s, python %s" % (os.uname().release, sys.version.split()[0]))
    for line in run(["dpkg-query", "-W", "-f", "${Package} ${Version}\n", "network-manager", "wpasupplicant", "iw",
                     "python3-dbus", "python3-gi", "libglib2.0-bin"])[1].splitlines():
        say("package " + line)
    groups = run(["id", "-nG"])[1].split()
    say("user in netdev: %s, in sudo: %s" % ("netdev" in groups, "sudo" in groups))
    allowed = [line for line in run(["nmcli", "-t", "general", "permissions"])[1].splitlines() if "wifi.scan" in line]
    say("NetworkManager scan permission here: %s" % (allowed[0].split(":")[-1] if allowed else "unknown"))
    session = os.environ.get("XDG_SESSION_ID", "")
    if session:
        shown = run(["loginctl", "show-session", session, "-p", "Remote", "-p", "Active", "-p", "Type"])[1]
        say("this session: " + " ".join(shown.split()))
    for path in ("/etc/dbus-1/system.d/wpa_supplicant.conf", "/usr/share/dbus-1/system.d/wpa_supplicant.conf"):
        try:
            with open(path, encoding="utf-8", errors="replace") as policy:
                say("%s names netdev: %s" % (path, "netdev" in policy.read()))
        except OSError:
            pass
    try:
        say("wpa_supplicant control sockets: %s" % " ".join(sorted(os.listdir("/run/wpa_supplicant"))))
    except OSError as exc:
        say("wpa_supplicant control sockets: %s" % type(exc).__name__)
    say("regulatory: " + "; ".join(line.strip() for line in run(["iw", "reg", "get"])[1].splitlines()
                                   if line.startswith("country")))
    apps = [line for line in run(["pgrep", "-af", "quartermaster"])[1].splitlines() if "scan_probe" not in line]
    say("Quartermaster processes: %d" % len(apps))
    for line in apps[:4]:
        pid = line.split()[0]
        checked = run(["pkcheck", "--action-id", "org.freedesktop.NetworkManager.wifi.scan", "--process", pid])
        try:
            with open("/proc/%s/cgroup" % pid, encoding="utf-8") as group:
                where = group.read().strip().splitlines()[-1][-70:]
        except OSError:
            where = "?"
        say("  process %s in %s, may ask NetworkManager for a scan: %s" % (
            pid, where, "yes" if checked[0] == 0 else "no (%s)" % (checked[2] or checked[1])[:60]))
    try:
        with open(os.path.expanduser("~/.config/quartermaster/config.json"), encoding="utf-8") as saved:
            settings = json.load(saved)
        say("settings: " + ", ".join("%s=%r" % (key, settings.get(key)) for key in (
            "direct_scan", "deep_scan", "radio_tuning", "wifi_pause", "power_guard")))
    except (OSError, ValueError) as exc:
        say("settings: not read (%s)" % type(exc).__name__)


def power(since=None):
    """Signs of trouble: the under-voltage flags of a Pi, how many kernel lines tell of trouble on USB, how many tell
    of a radio that did not answer a command or a scan, and the time of the last kernel line. With `since`, only the
    lines written after that time count, so that old lines that drop out of a full kernel log hide nothing new. Each
    is None when it cannot be read here."""
    flags = run(["vcgencmd", "get_throttled"], timeout=5)
    kernel = run(["dmesg"], timeout=10)
    told = flags[1].strip().rpartition("=")[2] if flags[0] == 0 else None
    if kernel[0] != 0:
        return told, None, None, None
    usb = radio = 0
    last = since
    for line in kernel[1].splitlines():
        stamp = STAMP.match(line)
        when = float(stamp.group(1)) if stamp else None
        if when is not None:
            last = when if last is None else max(last, when)
        if since is not None and when is not None and when <= since:
            continue
        usb += bool(TROUBLE.search(line))
        radio += bool(RADIO.search(line))
    return told, usb, radio, last


def costs(iface, state, say):
    took, size, count = [], 0, 0
    for _ in range(5):
        raw, seconds = dump(iface)
        took.append(seconds * 1000)
        size, count = len(raw), len(BSS.findall(raw))
    line = "  one read of the results: %s ms for %d networks (%d kB)" % (mean(took), count, size // 1024)
    if state.get("nm"):
        began = time.monotonic()
        for _ in range(5):
            last_scan(state["nm"])
        line += ", one D-Bus question: %s ms" % round((time.monotonic() - began) * 200, 1)
    say(line)


def tell(say, result, others=()):
    name = result["loop"]
    if name == "app":
        say("  app:  %d sweeps in %.0f s, but the kernel made %d (each %s s). Ended early %d, no sweep of its own %d, "
            "waited the 12 s limit %d, refused %d. Each took %s s. Networks %d. CPU %s s" % (
                result["sweeps"], result["seconds"], result["kernel_sweeps"], spread(result["kernel_sweep_s"]),
                result["ended_early"], result["no_sweep_of_its_own"], result["waited_the_limit"], result["refused"],
                spread(result["sweep_s"]), len(result["found"]), result["cpu"]))
    elif name == "root":
        say("  root: each sweep %s s. Networks %d. %s" % (spread(result["sweep_s"]), len(result["found"]),
                                                          result["said"]))
    else:
        say("  %-5s %d sweeps in %.1f s, each %s s, start to start %s s, start after the ask %s s. Never started "
            "%d, never ended %d, aborted %d, errors %d %s. Channels %s. Fresh per sweep %s. Networks %d. Ask %s ms, "
            "read %s ms, event late %s ms%s. CPU %s s" % (
                name + ":", result["sweeps"], result["seconds"], spread(result["sweep_s"]),
                spread(result["cycle_s"]), spread(result["start_after_ask_s"]), result["never_started"],
                result["never_ended"], result["aborted"], result["errors"], result["said"] or "",
                result["channels"], spread(result["fresh"]), len(result["found"]), result["ask_ms"],
                result["dump_ms"], result["event_late_ms"],
                ", LastScan after the end %s s" % result["lastscan_lag_s"] if result["lastscan_lag_s"] else "",
                result["cpu"]))
    if result.get("said") and name == "app":
        say("        nmcli said: %s" % result["said"])
    bands = {}
    for where in result["found"].values():
        bands[where] = bands.get(where, 0) + 1
    if bands:
        say("        by band: %s" % ", ".join("%s GHz %d" % (key, bands[key]) for key in sorted(bands)))
    for other in others:
        mine, theirs = set(result["found"]), set(other["found"])
        say("        against %s: both %d, only %s %d, only %s %d" % (
            other["loop"], len(mine & theirs), name, len(mine - theirs), other["loop"], len(theirs - mine)))


def watch(events, seconds, say):
    first = time.time()
    time.sleep(seconds)
    last = time.time()
    names = sorted({row["iface"] for row in events.between_all(first, last)})
    if not names:
        say("  no scan was seen in %d s" % seconds)
    for name in names:
        real = events.sweeps(name, first, last)
        starts = [a for a, _, _ in real]
        say("  %s: %d sweeps in %d s, each %s s, start to start %s s, idle between %s s, channels %s" % (
            name, len(real), seconds, spread([round(b - a, 2) for a, b, _ in real]),
            spread([round(b - a, 2) for a, b in zip(starts, starts[1:])]),
            spread([round(c - b, 2) for (_, b, _), (c, _, _) in zip(real, real[1:])]),
            by_band(real[-1][2]) if real else {}))
    return {name: sum(1 for row in events.between(name, first, last) if row["kind"] == "started")
            for name in names}


def app_scanner():
    """The scanner module of the copy of the app this tool lies in, or the reason it cannot be tried."""
    home = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isfile(os.path.join(home, "quartermaster", "radio", "wifi.py")):
        return None, "this tool is not in a copy of the repository"
    sys.path.insert(0, home)
    try:
        from quartermaster.radio import wifi
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:80])
    if not hasattr(wifi, "ScanEvents"):
        return None, "this copy ends its sweeps by polling only"
    return wifi, ""


def trial(wifi, names, events, seconds, say, usb=()):
    """The app's own scanner on every adapter at once, as in a wardrive: polling, then with the kernel's events. The
    first sweeps of the USB adapters start 1.5 s apart, as Power guard starts them. A network handed on again within
    half a second of the moment it was last heard is the same sighting again, and is counted apart."""
    for label, listen in (("polling", False), ("events", True)):
        for name in names:
            events.settle(name)
        heard = {name: {} for name in names}
        again, late = {name: 0 for name in names}, {name: [] for name in names}

        def sink(networks, adapter, heard=heard, again=again, late=late):
            name, now = adapter["interface"], time.monotonic()
            for net in networks:
                lag = net.get("lag") or 0.0
                times = heard[name].setdefault(net["bssid"], [])
                if times and abs(times[-1] - (now - lag)) < 0.5:
                    again[name] += 1
                    continue
                times.append(now - lag)
                late[name].append(round(lag, 1))
        fleet = wifi.WifiFleet([{"interface": name, "external": name in usb} for name in names], sink)
        fleet.stagger = 1.5
        if not listen:
            fleet.events.closed = True
        first, before = time.time(), os.times()
        fleet.start()
        time.sleep(seconds)
        rows = {row["interface"]: row for row in fleet.status()}
        blind = {scanner.interface: scanner.blind for scanner in fleet.scanners}
        fleet.stop()
        last = time.time()
        for name in names:
            real, row = events.sweeps(name, first, last), rows.get(name, {})
            counts = [len(times) for times in heard[name].values()]
            say("  %-7s %s: %d reads in %.0f s by %s, the kernel made %d sweeps (each %s s, idle between them %s s), "
                "networks %d, sightings %d, fewest for one network %d, the same sighting again %d, handed on %s s "
                "after it was heard%s%s" % (
                    label, name, row.get("sweeps", 0), last - first, row.get("method"), len(real),
                    spread([round(b - a, 2) for a, b, _ in real]),
                    spread([round(c - b, 2) for (_, b, _), (c, _, _) in zip(real, real[1:])]), len(counts),
                    sum(counts), min(counts, default=0), again[name], spread(late[name]),
                    ", went back to polling" if blind.get(name, 0) >= 2 else "",
                    ", error: %s" % row["error"][:60] if row.get("error") else ""))
        say("  %-7s CPU %s s" % (label, cpu(before, os.times())))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seconds", type=int, default=60, help="how long each loop runs on a USB adapter")
    parser.add_argument("--watch", type=int, default=0, help="only listen for this many seconds")
    parser.add_argument("--root", action="store_true", help="also time sweeps started with sudo, as Direct scans does")
    parser.add_argument("--trial", type=int, default=90, help="how long the app's own scanner runs each way, 0 for not")
    parser.add_argument("--only", default="", help="test this interface only")
    parser.add_argument("--out", default="/tmp/qm-scan-probe.txt", help="where the report is also written")
    args = parser.parse_args()
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin", "/sbin"])
    lines = []

    def say(text=""):
        print(text, flush=True)
        lines.append(text)
        try:
            with open(args.out, "w", encoding="utf-8") as out:
                out.write("\n".join(lines) + "\n")
        except OSError:
            pass
    say("QM-SCAN-PROBE 4, %s" % time.strftime("%Y-%m-%d %H:%M:%S %Z"))
    facts(say)
    before = power()
    events = Events()
    events.start()
    found = interfaces()
    for item in found:
        say("interface %(name)s: driver %(driver)s, usb %(usb)s, NetworkManager says %(state)s" % item)
    quiet = args.watch or 34
    say("Listening for %d s:" % quiet)
    seen = watch(events, quiet, say)
    if events.error or (events.child is not None and events.child.poll() is not None):
        say("  iw event did not run: %s" % (events.error or "it ended"))
    busy = [name for name, count in seen.items() if count >= 2]
    if busy and not args.watch:
        say("Sweeps are already running on %s: a wardrive may be on. Listening for 100 s more to be sure."
            % ", ".join(busy))
        watch(events, 50, say)
        later = watch(events, 50, say)
        busy = [name for name in busy if later.get(name, 0) >= 3]
        if busy:
            say("A wardrive is on: stop it, then run this tool again.")
        else:
            say("Too few sweeps for a wardrive in the last 50 s: testing now.")
    if not args.watch and not busy:
        for item in sorted(found, key=lambda item: (not item["usb"], item["name"])):
            name = item["name"]
            if args.only and name != args.only:
                continue
            state = {"nm": nm_device(name)}
            state["wpas"], refused = wpas_interface(name)
            linked = item["state"].startswith(("connected", "connecting"))
            seconds = args.seconds if item["usb"] and not linked else max(20, args.seconds // 2)
            say("%s (%s%s), each loop %d s:" % (name, item["driver"], ", carries a connection" if linked else "",
                                                seconds))
            say("  wpa_supplicant over D-Bus: %s" % ("allowed" if state["wpas"] else "not allowed: " + refused))
            costs(name, state, say)
            first = app_loop(name, events, seconds)
            tell(say, first)
            if first["found"] and not events.between_all(0, time.time()):
                say("  The kernel told of no scan at all: iw event cannot be read here, so the next loops cannot run.")
                continue
            second = event_loop("nm", name, events, seconds, ask_nm, state)
            tell(say, second, [first])
            if state["wpas"] and not linked:
                third = event_loop("wpas", name, events, seconds, ask_wpas, state)
                tell(say, third, [first, second])
                freqs = third["freqs"] or second["freqs"]
                for label, part in (("2.4 GHz", [f for f in freqs if band(f) == "2.4"]),
                                    ("5 GHz", [f for f in freqs if band(f) == "5"]),
                                    ("6 GHz", [f for f in freqs if band(f) == "6"]),
                                    ("6 GHz main channels", [f for f in freqs if f >= 5925 and (f - 5975) % 80 == 0]),
                                    ("channels 1, 6, 11", [f for f in freqs if f in (2412, 2437, 2462)])):
                    if part:
                        say("  %s alone, %d channels:" % (label, len(part)))
                        tell(say, event_loop("part", name, events, 30, ask_wpas, state, part, most=3))
            elif linked:
                say("  wpas: not tried on the adapter that carries a connection")
            if args.root and not linked:
                tell(say, root_sweeps(name, 3), [first])
        names = [item["name"] for item in found if not args.only or item["name"] == args.only]
        if args.trial and names:
            wifi, why = app_scanner()
            say("The app's own scanner on %s, %d s each way:" % (", ".join(names), args.trial))
            if wifi is None:
                say("  not tried: %s" % why)
            else:
                trial(wifi, names, events, args.trial, say, [item["name"] for item in found if item["usb"]])
    events.stop()
    after = power(before[3])
    said = ["not read" if value is None else value for value in before + after]
    say("USB power: under-voltage flags %s before and %s after, kernel lines about USB trouble %s before and %s during"
        % (said[0], said[4], said[1], said[5]))
    say("Radios: kernel lines about a command or a scan that a radio did not answer, %s before and %s during"
        % (said[2], said[6]))
    say("DONE")


if __name__ == "__main__":
    main()
