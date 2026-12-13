"""The old polling loop and the new one on the same pretend radio for two minutes of its clock, with NetworkManager
in front: how often the radio sweeps when NetworkManager holds a request back, whether one hearing is handed on
twice, and how soon a network heard early in a long sweep is handed on."""

import pytest

from quartermaster.radio import wifi
from tests.test_sweeps import IFACE, Radio, Told


class Held(Radio):
    """NetworkManager in front of the radio. A request within `hold` seconds of the start of its last request is
    kept: one flag, no queue. With `pending`, its own timer for a sweep is already set, so the kept request waits for
    it and is not sent by itself. Some networks are heard only in some sweeps."""

    def __init__(self, hold=1.5, pending=True, heard_in=None, **more):
        super().__init__(**more)
        self.hold, self.pending, self.kept, self.last = hold, pending, False, None
        self.heard_in = heard_in or (lambda name, index: True)

    def sleep(self, seconds):
        super().sleep(seconds)
        if self.kept and not self.pending and self.now[0] >= self.last + self.hold:
            self.kept = False
            self.send()

    def send(self):
        self.last = self.now[0]
        if self.under_way() or any(start > self.now[0] for start, _, _ in self.sweeps):
            self.lost += 1
        else:
            self.begin(self.now[0] + self.delay)

    def ask(self):
        self.asked.append(self.now[0])
        if self.last is not None and self.now[0] < self.last + self.hold:
            self.kept = True
        else:
            self.kept = False
            self.send()

    def heard(self):
        found = {}
        for index, (start, end, _) in enumerate(self.sweeps):
            for after, name in self.hears:
                if after < end - start and start + after <= self.now[0] and self.heard_in(name, index):
                    found[name] = max(found.get(name, 0), start + after)
        return found


def drive(radio, events, seconds=120):
    """Sweeps started in the time, and each network handed on: its name, when it was heard and how late."""
    held = wifi.AdapterScanner({"interface": IFACE}, runner=radio.runner, clock=radio.clock)
    held.sleep, held.direct = radio.sleep, False
    held.events = Told(radio) if events else None
    handed, end = [], radio.now[0] + seconds

    def hand(found):
        handed.extend((net["bssid"][-2:], round(radio.now[0] - net["lag"], 1), net["lag"]) for net in found)
    held.handover = hand
    while radio.now[0] < end:
        hand(held.scan())
    return sum(1 for start, _, _ in radio.sweeps if start <= end), handed


@pytest.fixture(autouse=True)
def tools(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)


def test_a_short_sweep_that_network_manager_holds_back_sweeps_more_often_than_with_the_old_loop():
    made = {}
    for events in (False, True):
        radio = Held(sweep=0.68, hears=((0.3, "01"), (0.6, "02")), delay=0.05, hold=1.5, pending=True)
        made[events] = drive(radio, events)[0]
    assert made[True] > made[False], made


@pytest.mark.parametrize("stamps", [True, False])
def test_the_same_hearing_is_not_handed_on_again_more_often_than_before(stamps):
    repeats = {}
    for events in (False, True):
        radio = Held(sweep=5.0, hold=0.0, heard_in=lambda name, index: name != "03" or index % 2 == 0)
        radio.stamps = stamps
        sweeps, handed = drive(radio, events)
        repeats[events] = (len(handed) - len({(name, at) for name, at, _ in handed})) / sweeps
    assert repeats[True] <= repeats[False], repeats
    if stamps:
        assert repeats[True] == 0, "each hearing once, by the kernel's stamp"


def test_a_network_heard_early_in_a_long_sweep_is_handed_on_within_two_seconds_and_sooner_than_before():
    late = {}
    for events in (False, True):
        radio = Held(sweep=6.0, hears=((0.5, "01"), (1.0, "02"), (5.8, "03")), hold=0.0)
        radio.stamps = True
        first = {}
        for name, at, lag in drive(radio, events)[1]:
            if name in ("01", "02"):
                first[name, at] = min(lag, first.get((name, at), lag))
        late[events] = max(first.values())
    assert late[True] <= wifi.HANDOVER + 0.1 and late[True] < late[False], late
