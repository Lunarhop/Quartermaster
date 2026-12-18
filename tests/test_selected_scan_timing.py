"""Selected-band scans must not end early when a different adapter finishes its sweep."""

from types import SimpleNamespace

import pytest

from quartermaster.radio import helper_client, wifi


def result(frequency, suffix):
    return ("BSS 00:11:22:33:44:%s(on wlan1)\n\tfreq: %s\n\tsignal: -55.00 dBm\n"
            "\tlast seen: 10 ms ago\n\tSSID: test-%s\n" % (suffix, frequency, suffix))


EARLY = result(5180, "01")
COMPLETE = result(2412, "02") + EARLY + result(6115, "03")


class Timing:
    """A clock and kernel events with no real radio, sleep or subprocess."""

    def __init__(self):
        self.now = 100.0
        self.scheduled = []
        self.listening = True
        self.events = wifi.ScanEvents(clock=self.clock)
        self.events.start = lambda: self.listening
        self.events.alive = lambda: self.listening

    def clock(self):
        return self.now

    def after(self, seconds, callback):
        self.scheduled.append((self.now + seconds, callback))
        self.scheduled.sort(key=lambda event: event[0])

    def sleep(self, seconds):
        target = round(self.now + seconds, 6)
        while self.scheduled and self.scheduled[0][0] <= target:
            self.now, callback = self.scheduled.pop(0)
            callback()
        self.now = target

    def begin(self, seconds=4.5, iface="wlan1"):
        self.events.note(iface, "started")
        self.after(seconds, lambda: self.events.note(iface, "finished"))

    def scanner(self, helper, runner=None):
        def refuse(*args, **kwargs):
            pytest.fail("Only the injected helper may start a scan")
        scanner = wifi.AdapterScanner(
            dict(interface="wlan1", external=True, scan_bands=["5", "6"],
                 scan_freqs=[5180, 6115], helper=helper),
            clock=self.clock, runner=runner or refuse)
        scanner.events, scanner.sleep = self.events, self.sleep
        return scanner


def test_other_adapter_completion_does_not_end_selected_scan_or_lose_later_band():
    timing = Timing()
    requests, dumps = [], []

    class Helper:
        features = {"scan_freqs"}

        def request(self, cmd, timeout=25, **args):
            requests.append((cmd, args, timing.clock()))
            assert timeout <= 25
            timing.begin(4.5)
            timing.begin(1.0, iface="wlan2")
            timing.sleep(1.0)
            return {"text": EARLY}  # iw returns on wlan2, while wlan1 is still scanning.

    def dump(args, **kwargs):
        assert args == ["iw", "dev", "wlan1", "scan", "dump"]
        assert not timing.events.look("wlan1")[2]
        dumps.append(timing.clock())
        return SimpleNamespace(returncode=0, stdout=COMPLETE.encode(), stderr=b"")

    scanner = timing.scanner(Helper(), dump)
    scanner.last_error = "Radio busy; retrying the selected bands"
    for _ in range(2):
        networks = scanner.scan()
        assert {net["band"] for net in networks} == {"5", "6"}
        assert scanner.method == "helper" and scanner.last_error == ""
    assert len(requests) == 2 and len(dumps) == 2
    assert [when for _, _, when in requests] == pytest.approx([100.0, 104.5])
    assert dumps == pytest.approx([104.5, 109.0])
    assert all(cmd == "scan" and args == {"iface": "wlan1", "freqs": [5180, 6115]}
               for cmd, args, _ in requests)


def test_existing_scan_finishes_before_selected_scan_and_uses_one_time_budget():
    timing = Timing()
    timing.begin(5.0)
    timeouts = []

    class Helper:
        features = {"scan_freqs"}

        def request(self, cmd, timeout=25, **args):
            assert not timing.events.look("wlan1")[2]
            assert timing.clock() == pytest.approx(105.0)
            timeouts.append(timeout)
            timing.begin(4.5)
            timing.sleep(4.5)
            return {"text": COMPLETE}

    scanner = timing.scanner(Helper())
    assert {net["band"] for net in scanner.scan()} == {"5", "6"}
    assert timeouts == pytest.approx([20.0])
    assert timing.clock() == pytest.approx(109.5)


@pytest.mark.parametrize("before_request", [False, True])
def test_stop_during_selected_scan_wait_is_prompt_and_does_not_trigger_or_dump(before_request):
    timing = Timing()
    requests = []

    class Helper:
        features = {"scan_freqs"}

        def request(self, cmd, **args):
            requests.append(cmd)
            timing.begin()
            return {"text": EARLY}

    scanner = timing.scanner(Helper())
    if before_request:
        timing.begin()
    timing.after(.3, scanner.halt.set)
    assert scanner.scan() == []
    assert scanner.halt.is_set() and timing.clock() == pytest.approx(100.3)
    assert requests == ([] if before_request else ["scan"])


def test_stuck_scan_is_reported_without_repeated_triggers_or_unbounded_wait():
    timing = Timing()
    timing.begin(120)
    helper = SimpleNamespace(features={"scan_freqs"},
                             request=lambda *a, **k: pytest.fail("existing scan still running"))
    scanner = timing.scanner(helper)
    with pytest.raises(wifi.ScanUnavailable, match="scan to finish"):
        scanner.scan()
    assert timing.clock() == pytest.approx(125.0)


def test_lost_event_listener_preserves_helper_fallback_without_hanging():
    timing = Timing()
    dumps = []

    class Helper:
        features = {"scan_freqs"}

        def request(self, cmd, **args):
            timing.begin(120)
            timing.after(.5, lambda: setattr(timing, "listening", False))
            return {"text": EARLY}

    def dump(args, **kwargs):
        dumps.append(args)
        return SimpleNamespace(returncode=0, stdout=EARLY.encode(), stderr=b"")

    scanner = timing.scanner(Helper(), dump)
    assert len(scanner.scan()) == 1
    assert timing.clock() == pytest.approx(100.5) and len(dumps) == 1


def test_busy_retry_has_readable_status_and_clears_after_success():
    timing = Timing()
    calls = []

    class Helper:
        features = {"scan_freqs"}

        def request(self, cmd, **args):
            calls.append(cmd)
            if len(calls) == 1:
                raise helper_client.HelperError("command failed: Device or resource busy (-16)")
            assert scanner.last_error == "Radio busy; waiting for the selected bands"
            return {"text": COMPLETE}

    scanner = timing.scanner(Helper())
    assert len(scanner.scan()) == 2 and scanner.last_error == ""
    assert calls == ["scan", "scan"]


def test_auto_helper_scan_keeps_its_existing_path_and_arguments():
    class Helper:
        def request(self, cmd, **args):
            assert cmd == "scan" and args == {"iface": "wlan1"}
            return {"text": COMPLETE}

    scanner = wifi.AdapterScanner(dict(interface="wlan1", helper=Helper()))
    scanner.events = SimpleNamespace(start=lambda: pytest.fail("Auto path must stay unchanged"))
    assert {net["band"] for net in scanner.scan()} == {"2.4", "5", "6"}
