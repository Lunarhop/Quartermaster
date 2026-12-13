"""Sending with the Cap LoRa-1262: the one guarded way a frame leaves the radio, and that listening is as it was."""

import inspect
import struct
import threading
import time

import pytest

from quartermaster.lora import sx1262
from quartermaster.system.power import Rails
from tests.test_lora import Chip

US = sx1262.plan("US")
EU = sx1262.plan("DE")
TURBO = sx1262.meshtastic("US", "LongTurbo")
FRAME = bytes(range(66))
# What the radio is told, in order, to go back to listening after a send, and the last word asked of it.
RESTORE = [0x80, 0x8C, 0x08, 0x02, 0x82, 0x11]


class Clock:
    """A clock a test moves by hand, so a send that never finishes is over at once."""

    def __init__(self, monkeypatch):
        self.now, self.waits = 1000.0, []
        monkeypatch.setattr(sx1262.time, "monotonic", lambda: self.now)

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += seconds
        return False


def opened(monkeypatch, tmp_path, profile=None):
    chip = Chip(monkeypatch, tmp_path)
    chip.registers[0x0889] = b"\xfb"
    radio = chip.radio().open(profile or US[0])
    chip.frames.clear()
    del chip.sent[:]
    return chip, radio


def test_listening_tells_the_radio_exactly_what_it_did_before_it_could_send(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    radio = chip.radio().open(US[0])
    radio.tune(US[1])
    chip.packet, chip.irq = bytes(range(40)), 0x0002
    radio.receive(0)
    radio.alive()
    radio.close()
    longfast = [b"\x80\x00", b"\x98\xe1\xe9", b"\x86\x38\xae\x00\x00", b"\x8b\x0b\x05\x01\x00",
                b"\x0d\x07\x40\x24\xb4", b"\x1d\x07\x40\x00\x00\x00", b"\x0d\x08\xac\x96", b"\x1d\x07\x36\x00\x00",
                b"\x0d\x07\x36\x04", b"\x1d\x08\xd8\x00\x00", b"\x0d\x08\xd8\x1e", b"\x8c\x00\x10\x00\xff\x01\x00",
                b"\x08\x02\x62\x02\x62\x00\x00\x00\x00", b"\x02\xff\xff", b"\x82\xff\xff\xff"]
    meshcore = [b"\x80\x00", b"\x98\xe1\xe9", b"\x86\x38\xe8\x66\x66", b"\x8b\x07\x03\x01\x00",
                b"\x0d\x07\x40\x14\x24", b"\x1d\x07\x40\x00\x00\x00", b"\x0d\x08\xac\x96", b"\x1d\x07\x36\x00\x00",
                b"\x0d\x07\x36\x04", b"\x1d\x08\xd8\x00\x00", b"\x0d\x08\xd8\x1e", b"\x8c\x00\x20\x00\xff\x01\x00",
                b"\x08\x02\x62\x02\x62\x00\x00\x00\x00", b"\x02\xff\xff", b"\x82\xff\xff\xff"]
    assert chip.frames == [
        b"\x80\x00", b"\x97\x06\x00\x01\x40", b"\x89\x7f", b"\x96\x01", b"\x8a\x01", b"\x11\x00\x00", b"\x9d\x01",
        b"\x8f\x00\x00"] + longfast + meshcore + [
        b"\x12\x00\x00\x00", b"\x02\x00\x02", b"\x13\x00\x00\x00", b"\x1e\x2a\x00" + bytes(40),
        b"\x14\x00\x00\x00\x00", b"\x11\x00\x00", b"\x80\x00"]
    assert not set(chip.sent) & sx1262.TX_COMMANDS and chip.transmitted == []
    assert not {0x0889, 0x08E7} & set(chip.registers)


def test_the_commands_that_send_are_refused_everywhere_but_inside_a_send(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    for opcode in (0x0E, 0x83, 0x8E, 0x95, 0xD1, 0xD2):
        with pytest.raises(sx1262.RadioError):
            radio._command(opcode, b"\x00")
    for address, data in ((0x0889, b"\x04"), (0x08E7, b"\x38"), (0x0741, b"\x00"), (0x0740, b"\x00"),
                          (0x0740, b"\x00\x00\x00"), (0x0000, b"\x00")):
        with pytest.raises(sx1262.RadioError):
            radio._write_register(address, data)
    assert chip.frames == []
    radio._tx_window = True
    for opcode in (0xD1, 0xD2):
        with pytest.raises(sx1262.RadioError):
            radio._command(opcode, b"\x00")
    radio._write_register(0x0889, b"\xff")
    radio._write_register(0x08E7, b"\x38")
    with pytest.raises(sx1262.RadioError):
        radio._write_register(0x08E7, b"\x38\x00")
    radio._tx_window = False
    assert inspect.getsource(sx1262).count("_tx_window = True") == 1
    radio.close()


def test_a_frame_is_sent_on_the_setting_the_radio_is_on_and_then_it_listens_again(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    assert radio.transmit(FRAME, US[0], 17) == (sx1262.SENT, sx1262.airtime(US[0], 66))
    assert chip.frames == [
        b"\x80\x00", b"\x1d\x08\x89\x00\x00", b"\x0d\x08\x89\xff", b"\x95\x04\x07\x00\x01", b"\x0d\x08\xe7\x38",
        b"\x8e\x11\x04", b"\x8f\x00\x00", b"\x0e\x00" + FRAME, b"\x8c\x00\x10\x00\x42\x01\x00",
        b"\x08\x02\x01\x02\x01\x00\x00\x00\x00", b"\x02\xff\xff", b"\x83\x01\x0f\x1b", b"\x12\x00\x00\x00",
        b"\x80\x00", b"\x8c\x00\x10\x00\xff\x01\x00", b"\x08\x02\x62\x02\x62\x00\x00\x00\x00", b"\x02\xff\xff",
        b"\x82\xff\xff\xff", b"\x11\x00\x00"]
    assert chip.transmitted == [dict(frame=FRAME, power=17, pa=b"\x04\x07\x00\x01", mask=0x0201, steps=0x010F1B,
                                     size=66, quality=b"\xff", ocp=b"\x38")]
    assert chip.mode == "rx" and chip.irq == 0 and radio._tx_window is False and radio.sent == 1
    assert radio.counts == {"received": 0, "crc_errors": 0, "header_errors": 0}
    assert 0x86 not in chip.sent
    chip.packet, chip.irq = bytes(range(40)), 0x0002
    assert radio.receive(0) == (bytes(range(40)), -88.5, -2.5, True)
    radio.close()


@pytest.mark.parametrize("profile, steps, quality, preamble", [
    (US[0], 0x010F1B, 0xFF, 16), (TURBO, 0x00BEDA, 0xFB, 16), (US[1], 0x006EC9, 0xFF, 32), (EU[1], 0x0114DE, 0xFF, 32)])
def test_each_network_is_sent_with_its_own_settings(monkeypatch, tmp_path, profile, steps, quality, preamble):
    chip, radio = opened(monkeypatch, tmp_path, profile)
    chip.registers[0x0889] = b"\xff" if quality == 0xFB else b"\xfb"
    assert radio.transmit(FRAME, profile, 10)[0] == sx1262.SENT
    sent = chip.transmitted[0]
    assert (sent["steps"], sent["quality"], sent["power"]) == (steps, bytes([quality]), 10)
    assert struct.pack(">H", preamble) + b"\x00\x42\x01\x00" in [frame[1:] for frame in chip.frames]
    radio.close()


def test_how_long_a_frame_is_on_air():
    for profile, size, seconds in ((US[0], 66, 0.722944), (TURBO, 66, 0.508928), (US[1], 66, 0.295424),
                                   (EU[1], 66, 0.738304), (US[0], 1, 0.2724), (US[1], 1, 0.1009)):
        assert sx1262.airtime(profile, size) == pytest.approx(seconds, abs=1e-4), (profile.short, size)
    assert sx1262.airtime(US[0], 255) == pytest.approx(2.1565, abs=1e-3)


def test_what_is_not_a_mesh_frame_on_the_radios_own_setting_is_not_sent(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    odd = US[0]._replace(preamble_symbols=8)
    wrong_sync = US[0]._replace(sync_word=0x34)
    outside = US[0]._replace(frequency_hz=927000000)
    for frame, profile, reason in ((FRAME, US[1], "profile"), (b"", US[0], "size"), (bytes(256), US[0], "size")):
        with pytest.raises(sx1262.TxRefused, match=reason):
            radio.transmit(frame, profile, 17)
    for profile in (odd, wrong_sync, outside, sx1262.meshcore("BR_902"), sx1262.lorawan("US")):
        radio.profile = profile
        with pytest.raises(sx1262.TxRefused, match="setting"):
            radio.transmit(FRAME, profile, 17)
    radio.profile = US[0]
    assert chip.frames == [] and radio._tx_window is False
    refused = []
    other = threading.Thread(target=lambda: refused.append(pytest.raises(sx1262.TxRefused, radio.transmit, FRAME,
                                                                          US[0], 17)))
    other.start()
    other.join()
    assert str(refused[0].value) == "thread" and chip.frames == []
    radio.close()
    with pytest.raises(sx1262.RadioError, match="closed"):
        radio.transmit(FRAME, US[0], 17)


def test_the_power_asked_for_is_held_inside_what_the_radio_gives(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    for asked, given in ((30, 22), (-20, -9), (2, 2)):
        radio.transmit(FRAME, US[0], asked)
        assert chip.transmitted[-1]["power"] == given
    assert b"\x8e\xf7\x04" in chip.frames
    radio.close()


@pytest.mark.parametrize("result, answer", [("timeout", sx1262.TX_TIMEOUT), ("never", sx1262.TX_TIMEOUT),
                                            ("silent", sx1262.SENT)])
def test_a_send_that_does_not_finish_or_does_not_say_so_still_ends_in_listening(monkeypatch, tmp_path, result,
                                                                               answer):
    chip, radio = opened(monkeypatch, tmp_path)
    clock = Clock(monkeypatch)
    chip.tx_result = result
    seconds = sx1262.airtime(US[0], 66)
    assert radio.transmit(FRAME, US[0], 17, clock.wait) == (answer, seconds if answer == sx1262.SENT else
                                                            seconds * 1.5)
    assert chip.sent[-6:] == RESTORE and chip.frames[-5] == b"\x8c\x00\x10\x00\xff\x01\x00"
    assert chip.frames[-4] == b"\x08\x02\x62\x02\x62\x00\x00\x00\x00"
    assert chip.mode == "rx" and radio._tx_window is False and radio.sent == (answer == sx1262.SENT)
    if result != "timeout":
        assert sum(clock.waits) == pytest.approx(seconds * 1.5 + 0.1)
    radio.close()


def test_a_send_stops_at_once_when_the_radio_is_wanted_back(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    chip.tx_result = "never"
    waits = []
    result, seconds = radio.transmit(FRAME, US[0], 17, lambda seconds: waits.append(seconds) or True)
    assert result == sx1262.TX_STOPPED and waits == [sx1262.POLL] and 0 <= seconds <= sx1262.airtime(US[0], 66) * 1.5
    assert chip.sent[-6:] == RESTORE and chip.mode == "rx" and radio._tx_window is False and radio.sent == 0
    assert 0x12 not in chip.sent
    radio.close()


def test_a_packet_that_already_waits_is_read_before_anything_is_sent(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    chip.packet, chip.irq = bytes(range(40)), 0x0002
    assert radio.transmit(FRAME, US[0], 17) == (sx1262.TX_BUSY, 0.0)
    assert chip.frames == [] and chip.mode == "rx"
    assert radio.receive(0) == (bytes(range(40)), -88.5, -2.5, True)
    radio.close()


def test_a_radio_that_fails_in_the_middle_of_a_send_says_so(monkeypatch, tmp_path):
    chip, radio = opened(monkeypatch, tmp_path)
    chip.tx_result = "dies"
    with pytest.raises(OSError):
        radio.transmit(FRAME, US[0], 17)
    assert radio._tx_window is False
    chip.tx_result = "done"
    stuck, radio = opened(monkeypatch, tmp_path)
    clock = Clock(monkeypatch)
    monkeypatch.setattr(sx1262.time, "sleep", clock.wait)
    stuck.busy = True
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        radio.transmit(FRAME, US[0], 17)
    assert radio._tx_window is False and stuck.transmitted == []
    stuck.busy = False
    reset, radio = opened(monkeypatch, tmp_path)
    plain = reset.transfer
    reset.transfer = lambda data: [0] * len(data) if data[0] == 0x11 else plain(data)
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        radio.transmit(FRAME, US[0], 17)


def test_the_radio_never_sends_by_itself():
    radio = sx1262.CapRadio(Rails([]))
    assert radio._tx_window is False and radio.sent == 0
    source = inspect.getsource(sx1262)
    assert source.count(".transmit(") == 0


# The send queue of a listener: what is posted to it goes out between two packets heard, on the setting it is on.

from quartermaster.lora import mesh  # noqa: E402
from tests.fakes import FIX, FakeRadio, Gps, meshtastic_packet, nodeinfo  # noqa: E402
from tests.test_core import NOW  # noqa: E402
from tests.test_lora import needs_crypto, wait_for  # noqa: E402


class Results:
    """What each posted frame came to, as its callback was told."""

    def __init__(self):
        self.seen = []

    def of(self, name):
        return lambda status, detail, seconds: self.seen.append((name, status, detail, seconds))


def listening(tmp_path, plan=None, permit=17, radio=None, **more):
    radio = radio or FakeRadio()
    listener = mesh.Listener(tmp_path, Gps(FIX), lambda: radio, plan or US[:1], clock=lambda: NOW, **more)
    if permit is not None:
        listener.permit = lambda item: (permit, "")
    listener.start(NOW)
    wait_for(lambda: listener.state == mesh.LISTENING)
    return listener, radio


def test_a_listener_sends_nothing_unless_its_owner_allows_it(tmp_path):
    listener, radio = listening(tmp_path, permit=None)
    assert listener.post(FRAME, US[0], 17) is False
    time_passes(listener)
    listener.stop()
    assert radio.transmitted == [] and not listener._outbox


def time_passes(listener, steps=20):
    """Lets the radio thread go round a few times."""
    seen = []
    listener.taps = (lambda *args: seen.append(1),)
    for _ in range(steps):
        listener.radio and listener.radio.hear(b"\x00" * 30)
    wait_for(lambda: len(seen) >= steps or listener.radio is None)
    listener.taps = ()


def test_a_posted_frame_goes_out_on_the_radio_thread_after_the_packets_that_wait(tmp_path):
    radio = FakeRadio()
    results, events, go = Results(), [], threading.Event()
    receive, transmit = radio.receive, radio.transmit

    def received(*args, **more):
        go.wait(5)
        heard = receive(*args, **more)
        events.append("packet" if heard is not None else "quiet")
        return heard

    def transmitted(*args):
        result = transmit(*args)
        events.append("send" if result[0] == "sent" else "held")
        return result
    # In place before the radio thread exists, so every look for a packet is seen.
    radio.receive, radio.transmit = received, transmitted
    listener, radio = listening(tmp_path, radio=radio)
    radio.hear(b"\x00" * 30)
    radio.hear(b"\x00" * 30)
    assert listener.post(FRAME, US[0], 20, results.of("a")) is True
    go.set()
    wait_for(lambda: results.seen)
    listener.stop()
    assert results.seen == [("a", "sent", "sent", 0.5)]
    assert radio.transmitted == [(FRAME, US[0], 17, 0, "lora")] and radio.tuned == []
    # It went only in a step in which nothing was heard, after both packets that waited.
    at = len(events) - 1 - events[::-1].index("send")
    assert events[:at].count("packet") == 2 and events[at - 1] == "quiet" and events.count("send") == 1
    assert radio.closed == 1 and listener.packets == 2


def test_the_lower_of_the_power_asked_for_and_the_power_allowed_is_used(tmp_path):
    listener, radio = listening(tmp_path, permit=22)
    listener.post(FRAME, US[0], 10)
    wait_for(lambda: radio.transmitted)
    listener.stop()
    assert radio.transmitted[0][2] == 10


def test_two_frames_are_never_sent_one_right_after_the_other(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.3)
    listener, radio = listening(tmp_path)
    results, times = Results(), []
    plain = radio.transmit
    radio.transmit = lambda *args: times.append(time.monotonic()) or plain(*args)
    assert listener.post(FRAME, US[0], 17, results.of("a")) and listener.post(FRAME, US[0], 17, results.of("b"))
    wait_for(lambda: len(results.seen) == 2)
    listener.stop()
    assert [name for name, *_ in results.seen] == ["a", "b"] and times[1] - times[0] >= 0.3


def test_a_frame_waits_for_the_turn_of_its_setting_and_never_moves_the_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    listener, radio = listening(tmp_path, plan=US, dwell=1.5)
    results = Results()
    assert listener.post(b"mc", US[1], 17, results.of("mc"), patience=20)
    assert listener.post(b"mt", US[0], 17, results.of("mt"), patience=20)
    wait_for(lambda: len(results.seen) == 2, 20)
    listener.stop()
    sent = {frame: profile for frame, profile, *_ in radio.transmitted}
    assert sent == {b"mc": US[1], b"mt": US[0]}
    # A frame behind one that waits for another setting is not held up by it, and the radio is only ever tuned
    # by the turns.
    assert radio.transmitted[0][0] == b"mt" and radio.tuned[0] == US[1]
    assert all(a != b for a, b in zip(radio.tuned, radio.tuned[1:]))


def test_no_send_starts_too_close_to_the_end_of_a_turn(tmp_path):
    listener, radio = listening(tmp_path, plan=US, dwell=30.0)
    results = Results()
    with listener._posting:
        pass
    listener._deadline = time.monotonic() + 0.5
    hold = listener._deadline
    assert listener.post(FRAME, US[0], 17, results.of("late"), patience=0.3)
    wait_for(lambda: results.seen or listener._deadline != hold)
    listener.stop()
    assert radio.transmitted == [] and results.seen[0][:3] == ("late", "failed", "expired")


def test_what_cannot_be_sent_here_is_refused_at_once_or_fails_with_its_reason(tmp_path):
    listener, radio = listening(tmp_path)
    results = Results()
    assert listener.post(FRAME, US[1], 17) is False and listener.post(b"", US[0], 17) is False
    assert listener.post(bytes(256), US[0], 17) is False
    listener.permit = lambda item: (None, "budget")
    assert listener.post(FRAME, US[0], 17, results.of("refused"))
    wait_for(lambda: results.seen)
    listener.permit = lambda item: 1 / 0
    assert listener.post(FRAME, US[0], 17, results.of("broken"))
    wait_for(lambda: len(results.seen) == 2)
    listener.permit = lambda item: (17, "")
    radio.tx_error = mesh.sx1262.TxRefused("setting")
    assert listener.post(FRAME, US[0], 17, results.of("odd"))
    wait_for(lambda: len(results.seen) == 3)
    listener.stop()
    assert results.seen == [("refused", "failed", "budget", 0.0), ("broken", "failed", "permit", 0.0),
                            ("odd", "failed", "setting", 0.0)]
    assert len(radio.transmitted) == 1 and listener.state == mesh.LISTENING


def test_a_frame_whose_setting_was_taken_off_the_list_fails(tmp_path):
    listener, radio = listening(tmp_path, plan=US, dwell=30.0)
    results = Results()
    assert listener.post(FRAME, US[1], 17, results.of("gone"))
    listener.replan(US[:1])
    wait_for(lambda: results.seen)
    listener.stop()
    assert results.seen == [("gone", "failed", "no turn", 0.0)] and radio.transmitted == []


def test_a_busy_radio_keeps_the_frame_and_a_send_that_times_out_fails_without_closing_the_radio(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    listener, radio = listening(tmp_path)
    results = Results()
    radio.tx_result = "busy"
    assert listener.post(FRAME, US[0], 17, results.of("a"))
    wait_for(lambda: len(radio.transmitted) >= 3)
    assert results.seen == []
    radio.tx_result = "timeout"
    wait_for(lambda: results.seen)
    assert results.seen == [("a", "failed", "timeout", 0.5)]
    assert listener.state == mesh.LISTENING and radio.closed == 0
    listener.stop()


def test_only_so_many_frames_wait_and_none_is_taken_while_the_radio_is_not_listening(tmp_path):
    listener, radio = listening(tmp_path, plan=US, dwell=30.0)
    results = Results()
    for index in range(mesh.OUTBOX_MAX):
        assert listener.post(FRAME, US[1], 17, results.of(index))
    assert listener.post(FRAME, US[1], 17, results.of("ninth")) is False
    listener.stop()
    assert sorted(name for name, *_ in results.seen) == list(range(mesh.OUTBOX_MAX))
    assert all(entry[1:] == ("failed", "stopped", 0.0) for entry in results.seen)
    assert listener.post(FRAME, US[0], 17) is False and radio.transmitted == []
    idle = mesh.Listener(tmp_path, Gps(FIX), lambda: FakeRadio(), US[:1])
    idle.permit = lambda item: (17, "")
    assert idle.post(FRAME, US[0], 17) is False


def test_stopping_in_the_middle_of_a_send_is_quick_and_every_frame_gets_its_answer(tmp_path):
    listener, radio = listening(tmp_path)
    results = Results()
    radio.tx_result = "stopped"
    assert listener.post(FRAME, US[0], 17, results.of("a")) and listener.post(FRAME, US[0], 17, results.of("b"))
    wait_for(lambda: radio.transmitted)
    started = time.monotonic()
    listener.stop()
    assert time.monotonic() - started < 2.0 and not listener._thread.is_alive()
    assert sorted(results.seen) == [("a", "failed", "stopped", 0.5), ("b", "failed", "stopped", 0.0)]


def test_a_radio_that_fails_while_sending_fails_every_waiting_frame_and_is_opened_again(tmp_path):
    listener, radio = listening(tmp_path, retry=0.05)
    results = Results()
    radio.tx_error = mesh.sx1262.RadioError(mesh.sx1262.ABSENT)
    assert listener.post(FRAME, US[0], 17, results.of("a")) and listener.post(FRAME, US[0], 17, results.of("b"))
    wait_for(lambda: len(results.seen) == 2)
    assert results.seen == [("a", "failed", "radio", mesh.sx1262.airtime(US[0], 66)), ("b", "failed", "radio", 0.0)]
    wait_for(lambda: listener.state == mesh.REMOVED or radio.closed)
    radio.tx_error = None
    wait_for(lambda: listener.state == mesh.LISTENING and len(radio.opened) == 2)
    listener.stop()


def test_a_callback_that_fails_does_not_stop_the_listening(tmp_path, monkeypatch):
    noted = []
    monkeypatch.setattr(mesh.faults, "note", lambda what: noted.append(what))
    listener, radio = listening(tmp_path)
    assert listener.post(FRAME, US[0], 17, lambda *args: 1 / 0)
    wait_for(lambda: noted)
    time_passes(listener)
    assert noted == ["LoRa send"] and listener.state == mesh.LISTENING and listener._thread.is_alive()
    listener.stop()


def test_posting_while_the_listener_stops_leaves_no_frame_without_an_answer(tmp_path):
    for _ in range(10):
        listener, radio = listening(tmp_path)
        # Every step drops one frame, so frames keep being taken until the very stop.
        listener.permit = lambda item: (None, "budget")
        results, posted = Results(), []

        def hammer():
            index = after = 0
            while after < 50:
                after += not listener._thread.is_alive()
                if listener.post(FRAME, US[0], 17, results.of(index)):
                    posted.append(index)
                index += 1
        poster = threading.Thread(target=hammer)
        poster.start()
        time.sleep(0.02)
        listener.stop()
        poster.join()
        assert not listener._thread.is_alive() and posted
        assert sorted(name for name, *_ in results.seen) == posted and not listener._outbox
        assert radio.transmitted == []


def test_a_frame_queued_at_the_very_moment_of_the_stop_is_still_answered(tmp_path):
    listener, radio = listening(tmp_path)
    results = Results()

    class Racing(type(US[0])):
        """A setting that, when the queue compares it, lets the listener stop right inside the post."""

        def __eq__(self, other):
            if threading.current_thread() is not listener._thread:
                listener._stop.set()
                listener._thread.join(0.3)
            return tuple.__eq__(self, other)
        __hash__ = tuple.__hash__
    assert listener.post(FRAME, Racing(*US[0]), 17, results.of("raced")) is True
    listener._thread.join(5)
    assert not listener._thread.is_alive() and not listener._outbox
    assert results.seen == [("raced", "failed", "stopped", 0.0)] and radio.transmitted == []


def timed(radio):
    """When each frame was handed to the radio, by its first byte."""
    times, plain = [], radio.transmit

    def transmit(frame, *args):
        times.append((bytes(frame)[:1], time.monotonic()))
        return plain(frame, *args)
    radio.transmit = transmit
    return times


def test_frames_queued_together_go_one_right_after_the_other_and_the_next_message_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.6)
    listener, radio = listening(tmp_path)
    times, results = timed(radio), Results()
    assert listener.queue([(b"note", results.of("note")), (b"text", results.of("text"))], US[0], 17) == ""
    assert listener.post(b"later", US[0], 17, results.of("later"))
    wait_for(lambda: len(results.seen) == 3)
    listener.stop()
    assert [entry[:3] for entry in results.seen] == [("note", "sent", "sent"), ("text", "sent", "sent"),
                                                     ("later", "sent", "sent")]
    assert [frame for frame, _ in times] == [b"n", b"t", b"l"]
    assert times[1][1] - times[0][1] < 0.3, "the message follows its note at once"
    assert times[2][1] - times[1][1] >= 0.6, "and the next message keeps its distance"


def test_a_message_whose_note_is_on_air_goes_as_soon_as_the_channel_is_free(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 60.0)
    listener, radio = listening(tmp_path)
    results, plain, calls = Results(), radio.transmit, []

    def transmit(frame, *args):
        calls.append(bytes(frame))
        if calls == [b"note", b"text"]:
            return "busy", 0.0          # a packet came in right behind the note
        return plain(frame, *args)
    radio.transmit = transmit
    assert listener.queue([(b"note", results.of("note")), (b"text", results.of("text"))], US[0], 17) == ""
    wait_for(lambda: len(results.seen) == 2)
    assert [entry[:3] for entry in results.seen] == [("note", "sent", "sent"), ("text", "sent", "sent")]
    assert calls == [b"note", b"text", b"text"] and listener._owed is None
    # One that can never go is given up in the end, however long its own patience was.
    monkeypatch.setattr(mesh, "OWED_SECONDS", 0.2)
    del calls[:]
    radio.transmit = lambda frame, *args: calls.append(bytes(frame)) or (
        plain(frame, *args) if bytes(frame) == b"note" else ("busy", 0.0))
    listener._sent_at = 0.0
    assert listener.queue([(b"note", results.of("n2")), (b"text", results.of("t2"))], US[0], 17, 2.0) == ""
    wait_for(lambda: len(results.seen) == 4)
    listener.stop()
    assert [entry[:3] for entry in results.seen[2:]] == [("n2", "sent", "sent"), ("t2", "failed", "expired")]
    assert listener._owed is None and not listener._outbox


def test_a_message_never_goes_without_the_note_queued_before_it(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    pair = lambda results: [(b"note", results.of("note")), (b"text", results.of("text"))]  # noqa: E731
    # The note does not make it: the message is not sent behind it.
    listener, radio = listening(tmp_path)
    results = Results()
    radio.tx_result = "timeout"
    assert listener.queue(pair(results), US[0], 17) == ""
    wait_for(lambda: len(results.seen) == 2)
    listener.stop()
    assert [entry[:3] for entry in results.seen] == [("note", "failed", "timeout"), ("text", "failed", "timeout")]
    assert [entry[0] for entry in radio.transmitted] == [b"note"]
    # Sending switched off while they wait: neither goes.
    listener, radio = listening(tmp_path)
    listener.permit = lambda item: (None, "off")
    results = Results()
    assert listener.queue(pair(results), US[0], 17) == ""
    wait_for(lambda: len(results.seen) == 2)
    listener.stop()
    assert [entry[1:3] for entry in results.seen] == [("failed", "off")] * 2 and radio.transmitted == []
    # A stop while the note is on air: nothing more is started.
    listener, radio = listening(tmp_path)
    results, plain = Results(), radio.transmit
    radio.transmit = lambda *args: listener._stop.set() or plain(*args)
    assert listener.queue(pair(results), US[0], 17) == ""
    wait_for(lambda: len(results.seen) == 2)
    listener._thread.join(5)
    assert [entry[:3] for entry in results.seen] == [("note", "sent", "sent"), ("text", "failed", "stopped")]
    assert [entry[0] for entry in radio.transmitted] == [b"note"]


def test_nothing_is_started_once_a_stop_was_asked_for_even_right_before_the_send(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    listener, radio = listening(tmp_path)
    results = Results()
    # The stop lands while the listener asks whether it may send: the last moment before the radio is keyed.
    listener.permit = lambda item: (listener._stop.set(), (17, ""))[1]
    assert listener.queue([(b"note", results.of("note")), (b"text", results.of("text"))], US[0], 17) == ""
    listener._thread.join(5)
    assert not listener._thread.is_alive() and radio.transmitted == [] and not listener._outbox
    assert [entry[:3] for entry in results.seen] == [("note", "failed", "stopped"), ("text", "failed", "stopped")]


def test_a_note_does_not_start_where_the_turn_has_no_room_left_for_its_message(tmp_path):
    listener, radio = listening(tmp_path, plan=US, dwell=30.0)
    results = Results()
    with listener._posting:
        pass
    one = sx1262.airtime(US[0], len(FRAME))
    # Room for one frame before the turn ends, not for the two that belong together.
    listener._deadline = time.monotonic() + one * 1.5 + 0.2 + one
    hold = listener._deadline
    assert listener.queue([(FRAME, results.of("note")), (FRAME, results.of("text"))], US[0], 17, 0.4) == ""
    wait_for(lambda: len(results.seen) == 2 or listener._deadline != hold)
    listener.stop()
    assert radio.transmitted == []
    assert [entry[:3] for entry in results.seen] == [("note", "failed", "expired"), ("text", "failed", "expired")]


def test_frames_that_belong_together_are_queued_all_or_none_and_a_refusal_says_why(tmp_path):
    listener, radio = listening(tmp_path, plan=US, dwell=30.0)
    results = Results()
    for index in range(mesh.OUTBOX_MAX - 1):
        assert listener.post(FRAME, US[1], 17, results.of(index))
    pair = [(FRAME, results.of("note")), (FRAME, results.of("text"))]
    assert listener.queue(pair, US[1], 17) == "full" and len(listener._outbox) == mesh.OUTBOX_MAX - 1
    assert listener.queue(pair[:1], US[1], 17) == "" and listener.queue(pair[:1], US[1], 17) == "full"
    assert listener.queue(pair, TURBO, 17) == "no turn" and listener.queue([], US[0], 17) == "permit"
    assert listener.queue([(b"", None)], US[0], 17) == "permit" and listener.queue(pair, US[0], None) == "permit"
    listener.permit = None
    assert listener.queue(pair, US[0], 17) == "off"
    listener.permit = lambda item: (17, "")
    listener.stop()
    assert listener.queue(pair, US[0], 17) == "stopped" and radio.transmitted == []
    assert len(results.seen) == mesh.OUTBOX_MAX and {entry[2] for entry in results.seen} == {"stopped"}


@needs_crypto
def test_what_this_device_sent_and_hears_again_is_not_logged_as_a_node(tmp_path):
    listener, radio = listening(tmp_path)
    listener.own = frozenset({("meshtastic", "1a2b3c4d")})
    tapped = []
    listener.taps = (lambda listener, raw, rssi, snr, packet: tapped.append(packet and packet.get("node")),)
    radio.hear(meshtastic_packet(0x1A2B3C4D, 4, nodeinfo(0x1A2B3C4D, "Me", "ME")))
    radio.hear(meshtastic_packet(0x0BADCAFE, 4, nodeinfo(0x0BADCAFE, "Other", "OT")))
    wait_for(lambda: len(tapped) == 2)
    listener.stop()
    assert tapped == ["1a2b3c4d", "0badcafe"] and list(listener.mesh.nodes) == [("meshtastic", "0badcafe")]


def test_a_listener_with_nothing_to_send_goes_round_as_it_always_did(tmp_path):
    with_queue, radio = listening(tmp_path, plan=US, dwell=0.1)
    wait_for(lambda: len(radio.tuned) >= 4)
    with_queue.stop()
    assert radio.tuned[:4] == [US[1], US[0], US[1], US[0]] and radio.transmitted == []


# The frames: what a message is as bytes, read back by the decoder every node's packets go through.

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

from quartermaster.lora import identity, meshpackets, meshsend, sending, session  # noqa: E402
from tests.fakes import NO_FIX, meshtastic_packet as fake_packet  # noqa: E402

NODE, PACKET = 0x12345678, 0x9ABCDEF1
TIMED = dict(FIX, utc="2026-11-18T12:00:00Z")
TEXT_A = "ffffffff78563412f1debc9a6308007811c93113c5b67c02"
MESHCORE_F = "15001153b027c0b201876e2165e9a43bc049e10f7e"


@needs_crypto
def test_a_meshtastic_message_is_the_bytes_every_node_reads():
    frame = meshsend.meshtastic_text(NODE, PACKET, "hi")
    assert frame.hex() == TEXT_A
    assert meshpackets.decode(frame, "meshtastic", texts=True) == {
        "network": "meshtastic", "node": "12345678", "via_mqtt": False, "hops": 0, "text": "hi",
        "id": meshsend.meshtastic_id(NODE, PACKET)}
    assert meshpackets.decode(frame, "meshtastic") == {"network": "meshtastic", "node": "12345678",
                                                       "via_mqtt": False, "hops": 0}
    turbo = meshsend.meshtastic_text(NODE, PACKET, "hi", "LongTurbo")
    assert turbo.hex() == "ffffffff78563412f1debc9a6376007811c93113c5b67c02"
    # The same message without the mark that keeps it off the internet is what the tests' own node sends.
    assert frame[:-2] == fake_packet(NODE, 1, b"hi", packet_id=PACKET)


@needs_crypto
def test_the_note_that_names_this_node_gives_names_and_nothing_of_the_device():
    frame = meshsend.meshtastic_nodeinfo(NODE, 0x9ABCDEF2, "Quartermaster 5678", "QM")
    assert frame.hex() == ("ffffffff78563412f2debc9a630800787e5aeb8b08651902795590cd2c65a00189fa53b0eea1155960d33d0b53"
                           "b8438a7640996672b27197fdadd61de0ad5338")
    assert meshpackets.decode(frame, "meshtastic") == {
        "network": "meshtastic", "node": "12345678", "via_mqtt": False, "hops": 0, "name": "Quartermaster 5678",
        "short_name": "QM", "role": "CLIENT_MUTE"}
    long = meshsend.meshtastic_nodeinfo(NODE, 5, "é" * 30, "ééé")
    named = meshpackets.decode(long, "meshtastic")
    assert named["name"] == "é" * 19 and named["short_name"] == "éé", "a name is never cut inside a character"


@needs_crypto
def test_a_meshcore_message_is_the_bytes_every_node_reads():
    frame = meshsend.meshcore_public_text("QM", "hi", 1700000000)
    assert frame.hex() == MESHCORE_F
    assert meshpackets.decode(frame, "meshcore", texts=True) == {
        "network": "meshcore", "channel": "Public", "sender": "QM", "text": "hi", "hops": 0,
        "id": meshsend.meshcore_id(frame)}
    assert meshsend.meshcore_id(frame) == "a725d2d600a91270"
    repeat = b"\x15\x01\xab" + frame[2:]
    assert meshpackets.decode(repeat, "meshcore", texts=True)["id"] == "a725d2d600a91270"
    exact = meshsend.meshcore_public_text("QM", "1234567", 1700000000)
    assert len(exact) == 21 and meshpackets.decode(exact, "meshcore", texts=True)["text"] == "1234567"


@needs_crypto
def test_the_longest_messages_still_fit_and_longer_ones_are_refused_not_cut():
    frame = meshsend.meshtastic_text(NODE, PACKET, "x" * 200)
    assert len(frame) == 223 and meshpackets.decode(frame, "meshtastic", texts=True)["text"] == "x" * 200
    with pytest.raises(meshsend.SendError, match="201 of 200"):
        meshsend.meshtastic_text(NODE, PACKET, "x" * 201)
    name = "n" * 31
    room = meshsend.meshcore_room(name)
    assert room == 107
    frame = meshsend.meshcore_public_text(name, "y" * room, 1700000000)
    assert len(frame) <= 255 and meshpackets.decode(frame, "meshcore", texts=True)["text"] == "y" * room
    with pytest.raises(meshsend.SendError, match="108 of 107"):
        meshsend.meshcore_public_text(name, "y" * (room + 1), 1700000000)


def test_what_is_typed_is_sent_as_every_node_will_show_it():
    assert meshsend.clean("a‍b\nx") == "ab x" and meshsend.clean(" hi ") == "hi"
    assert meshsend.clean("north gate\tclosed\xa0now\n") == "north gate closed now", "a gap stays a gap"
    for nothing in ("", "   ", "\n\t"):
        with pytest.raises(meshsend.SendError, match="Type a message"):
            meshsend.meshtastic_text(NODE, PACKET, nothing)
        with pytest.raises(meshsend.SendError, match="Type a message"):
            meshsend.meshcore_public_text("QM", nothing, 1700000000)
    for name in ("", "a: b", "a:b", "n" * 32):
        with pytest.raises(meshsend.SendError):
            meshsend.meshcore_public_text(name, "hi", 1700000000)
    with pytest.raises(meshsend.SendError):
        meshsend.meshtastic_text(NODE, PACKET, "hi", "ShortFast")
    for node in (0, 3, 9, 0xFFFFFFFF, 0x12345600):
        with pytest.raises(meshsend.SendError, match="No LoRa identity"):
            meshsend.meshtastic_text(node, PACKET, "hi")


def test_node_numbers_and_packet_numbers_are_ones_a_mesh_accepts(monkeypatch):
    drawn = [bytes(4), (5).to_bytes(4, "little"), b"\xff\xff\xff\xff", (0x4400).to_bytes(4, "little"),
             (0x12345678).to_bytes(4, "little")]
    monkeypatch.setattr(meshsend.os, "urandom", lambda size: drawn.pop(0))
    assert meshsend.new_node_number() == 0x12345678
    drawn[:] = [bytes(4), (7).to_bytes(4, "little"), (8).to_bytes(4, "little")]
    assert meshsend.new_packet_id(recent=(7,)) == 8


def test_nothing_of_sending_is_loaded_until_it_is_used():
    code = ("import sys; import quartermaster.lora.mesh, quartermaster.lora.session, quartermaster.ui.app; "
            "print(sorted(name for name in sys.modules if name.split('.')[-1] in "
            "('meshsend', 'identity', 'sending')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert out.stdout.strip() == "[]", out.stderr[-400:]
    assert "sx1262" not in inspect.getsource(meshsend)


# The identity: who this Cardputer is on the meshes.

def test_an_identity_is_made_once_and_kept_in_a_file_only_the_user_reads(tmp_path):
    path = tmp_path / "deep" / "lora-identity.json"
    assert identity.load(path) is None and not path.exists(), "looking never makes one"
    made, replaced = identity.create(path)
    assert replaced is False and identity.load(path) == made and identity.create(path) == (made, False)
    node = made["meshtastic"]["node"]
    assert meshsend.valid_node(int(node, 16)) and made["meshtastic"]["long_name"] == "Quartermaster " + node[-4:]
    assert made["meshtastic"]["short_name"] == node[-4:]
    name = made["meshcore"]["name"]
    assert name.startswith("QM-") and len(name) == 7
    assert set(json.loads(path.read_text())) == {"version", "meshtastic", "meshcore"}
    assert identity.own(made) == frozenset({("meshtastic", node)}) and identity.own(None) == frozenset()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
        wide = path.with_name("." + path.name)
        wide.write_text("old")
        os.chmod(wide, 0o644)
        identity.save(made, path)
        assert path.stat().st_mode & 0o777 == 0o600


def test_the_meshcore_name_is_not_made_from_the_meshtastic_number(tmp_path, monkeypatch):
    monkeypatch.setattr(meshsend, "new_node_number", lambda: 0x1234ABCD)
    monkeypatch.setattr(identity.os, "urandom", lambda size: b"\x9f\x3c")
    made, _ = identity.create(tmp_path / "id.json")
    assert made["meshtastic"]["node"] == "1234abcd" and made["meshcore"]["name"] == "QM-9f3c"


def test_a_damaged_identity_is_set_aside_and_the_user_is_told(tmp_path):
    path = tmp_path / "lora-identity.json"
    odd = [json.dumps({"version": 1, "meshtastic": {"node": node, "long_name": "a", "short_name": "b"},
                       "meshcore": {"name": "c"}}) for node in ("0x123456", "1234_5_6", "+1234567", " 123456 ")]
    for count, damaged in enumerate(odd + ["{", json.dumps({"version": 1, "meshtastic": {
                    "node": "00000005", "long_name": "a", "short_name": "b"}, "meshcore": {"name": "c"}}),
                    json.dumps({"version": 2}), json.dumps([1]),
                    json.dumps({"version": 1, "meshtastic": {"node": "1234ABCD", "long_name": "a",
                                                             "short_name": "b"}, "meshcore": {"name": "c"}}),
                    json.dumps({"version": 1, "meshtastic": {"node": "1234abcd", "long_name": "a",
                                                             "short_name": "b"}, "meshcore": {"name": "a: b"}})]):
        path.write_text(damaged)
        assert identity.load(path) is None and path.read_text() == damaged
        made, replaced = identity.create(path)
        assert replaced is True and identity.load(path) == made
        # Each one set aside is kept: an earlier one is never written over.
        aside = path.name + ".bad" + (str(count) if count else "")
        assert path.with_name(aside).read_text() == damaged


def test_an_identity_file_of_nothing_but_brackets_is_a_damaged_one(tmp_path):
    path = tmp_path / "lora-identity.json"
    path.write_text("[" * 100000)
    assert identity.load(path) is None
    made, replaced = identity.create(path)
    assert replaced is True and identity.load(path) == made and path.with_name(path.name + ".bad").exists()


def test_a_damaged_identity_stays_where_a_new_one_cannot_be_saved_so_the_user_is_still_told(tmp_path, monkeypatch):
    path = tmp_path / "lora-identity.json"
    path.write_text("{")
    plain = identity.os.fsync

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(identity.os, "fsync", full)
    with pytest.raises(OSError):
        identity.create(path)
    assert path.read_text() == "{" and not path.with_name(path.name + ".bad").exists()
    monkeypatch.setattr(identity.os, "fsync", plain)
    made, replaced = identity.create(path)
    assert replaced is True and identity.load(path) == made
    assert path.with_name(path.name + ".bad").read_text() == "{"
    assert sorted(found.name for found in tmp_path.iterdir()) == [path.name, path.name + ".bad"]


def test_an_identity_that_cannot_be_read_right_now_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "lora-identity.json"
    made, _ = identity.create(path)
    kept = path.read_bytes()
    plain = type(path).read_text

    def unreadable(self, *args, **more):
        if self == path:
            raise PermissionError(13, "Permission denied")
        return plain(self, *args, **more)
    monkeypatch.setattr(type(path), "read_text", unreadable)
    assert identity.load(path) is None
    with pytest.raises(OSError):
        identity.create(path)
    monkeypatch.undo()
    assert path.read_bytes() == kept and list(tmp_path.iterdir()) == [path], "the node number is never lost to it"
    assert identity.create(path) == (made, False)


def test_names_can_be_changed_within_what_a_mesh_takes(tmp_path):
    path = tmp_path / "lora-identity.json"
    made, _ = identity.create(path)
    changed = identity.rename(made, "long_name", "  Van 2 ", path)
    changed = identity.rename(changed, "short_name", "VAN2", path)
    changed = identity.rename(changed, "meshcore_name", "Van", path)
    assert identity.load(path) == changed and changed["meshtastic"]["node"] == made["meshtastic"]["node"]
    assert (changed["meshtastic"]["long_name"], changed["meshtastic"]["short_name"],
            changed["meshcore"]["name"]) == ("Van 2", "VAN2", "Van")
    for field, bad in (("long_name", ""), ("long_name", "x" * 40), ("short_name", "12345"),
                       ("meshcore_name", "a:b"), ("meshcore_name", "x" * 32), ("meshcore_name", " ")):
        with pytest.raises(ValueError):
            identity.rename(changed, field, bad, path)
    assert identity.load(path) == changed


# The rules: where, how strongly and how much.

def settings(**more):
    return dict(dict(lora_tx=True, lora="auto", country="US", country_set=True, lora_tx_dbm=17), **more)


def test_sending_is_only_allowed_where_the_rules_are_known_and_never_stronger_than_they_say():
    assert sending.allowed(settings(), US[0]) == (17, "") and sending.allowed(settings(), US[1]) == (17, "")
    assert sending.allowed(settings(), TURBO) == (17, "")
    assert sending.allowed(settings(lora_tx_dbm=22), US[0]) == (22, "")
    assert sending.allowed(settings(lora_tx_dbm=30), US[0]) == (17, ""), "an odd power is the normal one"
    assert sending.allowed(dict(settings(), lora_tx=False), US[0]) == (None, "off")
    assert sending.allowed(dict(settings(), lora_tx="yes"), US[0]) == (None, "off")
    assert sending.allowed(dict(settings(), lora=False), US[0]) == (None, "off")
    assert sending.allowed(dict(settings(), country_set=False), US[0]) == (None, "country")
    assert sending.allowed(settings(), sx1262.lorawan("US")) == (None, "region")
    korea = sx1262.plan("KR")[0]
    assert sending.allowed(dict(settings(), country="KR"), korea) == (None, "region")
    assert sending.allowed(dict(settings(), country="XX"), US[0]) == (None, "region")
    # A country changed while the screen still listens on the old one's channel: nothing goes out there.
    assert sending.allowed(dict(settings(), country="DE"), US[0]) == (None, "band")
    assert sending.allowed(dict(settings(), country="BR"), sx1262.meshcore("BR_902")) == (None, "band")
    assert sending.allowed(dict(settings(), country="DE"), EU[0]) == (17, "")
    for country in ("US", "DE", "AU", "NZ", "BR"):
        assert sending.rule(country) is not None
    for country in ("KR", "JP", "TW", "IN", "XX"):
        assert sending.rule(country) is None
    assert sending.rule("DE")[1] == 180.0 and sending.rule("US")[1] == 360.0


def test_the_airtime_of_an_hour_is_counted_and_never_passed():
    now = [0.0]
    ledger = sending.Ledger(lambda: now[0])
    first = ledger.reserve(200.0, 360.0)
    second = ledger.reserve(150.0, 360.0)
    assert first and second and ledger.reserve(20.0, 360.0) is None and ledger.used() == 350.0
    ledger.settle(second, 0.0)
    assert ledger.used() == 200.0 and ledger.reserve(160.0, 360.0)
    now[0] = 3601.0
    assert ledger.used() == 0.0 and ledger.reserve(360.0, 360.0)


# The Sender: a message typed on the screen, from the key press to the relay heard.

class Sending:
    """A listening Session stand-in with a Sender on it."""

    def __init__(self, tmp_path, plan=None, fix=TIMED, **cfg):
        self.cfg = settings(**cfg)
        self.feed = session.Feed()
        self.radio = FakeRadio()
        self.listener = session.Session(Gps(fix), lambda: self.radio, plan or US[:1], clock=lambda: NOW)
        self.sender = sending.Sender(lambda: self.cfg, self.feed, path=tmp_path / "lora-identity.json")
        self.listener.permit = self.sender.permit
        self.listener.taps = (self.feed,)
        self.listener.begin()
        wait_for(lambda: self.listener.state == mesh.LISTENING)

    def state(self, said):
        return self.feed.status(said.id)

    def stop(self):
        self.listener.stop()


@needs_crypto
def test_a_typed_message_goes_out_after_the_note_that_names_this_node(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.05)
    world = Sending(tmp_path)
    said = world.sender.send(world.listener, "longfast", "  hello mesh ")
    assert said.mine and said.text == "hello mesh" and world.feed.said()[0] == said
    assert world.state(said)[0] in (session.QUEUED, session.SENT)
    wait_for(lambda: world.state(said)[0] == session.SENT)
    made = world.sender.identity
    node = made["meshtastic"]["node"]
    note, text = [meshpackets.decode(frame, "meshtastic", texts=True) for frame, *_ in world.radio.transmitted]
    assert note["name"] == made["meshtastic"]["long_name"] and note["node"] == node and "text" not in note
    assert text["text"] == "hello mesh" and text["node"] == node
    assert [entry[1:3] for entry in world.radio.transmitted] == [(US[0], 17), (US[0], 17)]
    assert world.sender.budget() == (1.0, 360.0), "what went on air is counted, as the radio said"
    again = world.sender.send(world.listener, "longfast", "second")
    wait_for(lambda: world.state(again)[0] == session.SENT)
    assert len(world.radio.transmitted) == 3, "the name is told once, not before every message"
    ids = {struct.unpack("<I", frame[8:12])[0] for frame, *_ in world.radio.transmitted}
    assert len(ids) == 3
    world.stop()


@needs_crypto
def test_a_relay_heard_repeating_a_message_is_counted_and_never_shown_as_a_message_come_in(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    world = Sending(tmp_path)
    said = world.sender.send(world.listener, "longfast", "anyone there")
    wait_for(lambda: world.state(said)[0] == session.SENT)
    assert sending.state_words(world.state(said), 5) == ("Sent", False)
    assert sending.state_words(world.state(said), 31) == ("No repeat heard", False)
    frame = world.radio.transmitted[-1][0]
    low = world.sender.node & 0xFF
    relayed = frame[:12] + bytes([0x62]) + frame[13:15] + b"\x42" + frame[16:]
    kept = frame[:15] + bytes([0x43 if low != 0x43 else 0x44]) + frame[16:]
    for copy in (relayed, relayed, kept, frame[:15] + bytes([low]) + frame[16:]):
        world.radio.hear(copy)
    for other in range(90):
        world.radio.hear(fake_packet(0x0BADCAFE, 1, b"busy %d" % other, packet_id=1000 + other))
    world.radio.hear(relayed)
    # Every packet has been through the feed, the last one too, before anything is asserted or cleared.
    wait_for(lambda: not world.radio.packets and world.feed.messages == 90 and world.feed.total == 95)
    assert world.state(said) == (session.SENT, "sent", 2)
    assert sending.state_words(world.state(said), 60) == ("Repeated by 2", False)
    assert [row.text for row in world.feed.said() if row.mine] == ["anyone there"]
    assert all(row.text.startswith("busy") for row in world.feed.said() if not row.mine)
    assert world.listener.mesh.nodes.keys() == {("meshtastic", "0badcafe")}, "our own node is not a node heard"
    world.feed.clear()
    world.radio.hear(relayed)
    wait_for(lambda: world.feed.total == 1)
    assert world.feed.said() == [] and world.feed.messages == 0
    world.stop()


@needs_crypto
def test_a_meshcore_message_carries_the_gps_time_and_its_repeat_is_known_again(tmp_path):
    world = Sending(tmp_path, plan=US[1:])
    said = world.sender.send(world.listener, "meshcore", "hello core")
    wait_for(lambda: world.state(said)[0] == session.SENT)
    frame = world.radio.transmitted[0][0]
    read = meshpackets.decode(frame, "meshcore", texts=True)
    assert read["text"] == "hello core" and read["sender"] == world.sender.identity["meshcore"]["name"]
    assert len(world.radio.transmitted) == 1, "MeshCore has no name note"
    world.radio.hear(b"\x15\x01\xab" + frame[2:])
    world.radio.hear(b"\x15\x02\xab\xcd" + frame[2:])
    wait_for(lambda: world.state(said)[2] == 2)
    assert [row.mine for row in world.feed.said()] == [True]
    world.stop()
    waiting = Sending(tmp_path / "b", plan=US[1:], fix=NO_FIX)
    assert waiting.sender.why_not(waiting.listener, "meshcore") == "time"
    with pytest.raises(meshsend.SendError, match="GPS time or an internet-synchronized clock"):
        waiting.sender.send(waiting.listener, "meshcore", "too early")
    waiting.stop()
    assert waiting.radio.transmitted == [] and waiting.feed.said() == []


@needs_crypto
def test_what_cannot_be_sent_is_said_at_once_and_nothing_is_listed_or_queued(tmp_path):
    world = Sending(tmp_path)
    for choice, text, words in (("longfast", "   ", "Type a message"), ("longfast", "x" * 201, "201 of 200"),
                                ("meshcore", "hi", "not listened to"), ("longturbo", "hi", "not listened to")):
        with pytest.raises(meshsend.SendError, match=words):
            world.sender.send(world.listener, choice, text)
    world.cfg["lora_tx"] = False
    with pytest.raises(meshsend.SendError, match="Sending is off"):
        world.sender.send(world.listener, "longfast", "hi")
    world.cfg.update(lora_tx=True, country="KR")
    assert world.sender.why_not(world.listener, "longfast") == "region"
    world.cfg.update(country="DE")
    assert world.sender.why_not(world.listener, "longfast") == "no turn"
    world.cfg.update(country="US")
    world.stop()
    assert world.sender.why_not(world.listener, "longfast") == "quiet"
    assert world.sender.why_not(None, "longfast") == "quiet"
    assert world.radio.transmitted == [] and world.feed.said() == []


@needs_crypto
def test_a_message_that_could_not_go_out_says_so_and_costs_no_airtime(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    world = Sending(tmp_path)
    world.radio.tx_result = "timeout"
    said = world.sender.send(world.listener, "longfast", "lost")
    wait_for(lambda: world.state(said)[0] == session.NOT_SENT)
    assert world.state(said)[1] == "timeout" and sending.state_words(world.state(said), 1) == ("Not sent", True)
    world.radio.tx_result = "sent"
    # A switch to Off, or to a country without rules, between the key press and the radio's turn stops the frame.
    world.cfg["lora_tx"] = False
    late = []
    world.listener.post(b"late", US[0], 17, lambda *args: late.append(args))
    wait_for(lambda: late)
    assert late == [("failed", "off", 0.0)]
    world.cfg["lora_tx"] = True
    assert world.sender.ledger.reserve(359.9 - world.sender.ledger.used(), 360.0)
    full = world.sender.send(world.listener, "longfast", "one too many")
    wait_for(lambda: world.state(full)[0] == session.NOT_SENT)
    assert world.state(full)[1] == "budget" and sending.WORDS["budget"].startswith("The airtime limit")
    world.stop()


@needs_crypto
def test_the_name_note_never_goes_out_without_its_message_and_counts_only_once_on_air(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    world = Sending(tmp_path)
    sender = world.sender
    # The hour has room for the note but not for the long message behind it: neither goes.
    held = sender.ledger.reserve(359.0, 360.0)
    said = sender.send(world.listener, "longfast", "x" * 200)
    wait_for(lambda: world.state(said)[0] == session.NOT_SENT)
    time_passes(world.listener)
    assert world.state(said)[1] == "budget" and world.radio.transmitted == []
    assert sender.announced == {} and sender._telling == {} and sender.ledger.used() == 359.0
    sender.ledger.settle(held, 0.0)
    # A note that did not make it on air is not a name told: the next message brings it again.
    world.radio.tx_result = "timeout"
    lost = sender.send(world.listener, "longfast", "lost")
    wait_for(lambda: world.state(lost)[0] == session.NOT_SENT and len(world.radio.transmitted) == 1)
    assert sender.announced == {} and sender._telling == {} and world.state(lost)[1] == "timeout"
    assert "name" in meshpackets.decode(world.radio.transmitted[0][0], "meshtastic", texts=True)
    world.radio.tx_result = "sent"
    del world.radio.transmitted[:]
    first = sender.send(world.listener, "longfast", "first")
    second = sender.send(world.listener, "longfast", "second")
    wait_for(lambda: world.state(first)[0] == world.state(second)[0] == session.SENT)
    read = [meshpackets.decode(frame, "meshtastic", texts=True) for frame, *_ in world.radio.transmitted]
    names = [bool(packet.get("name")) for packet in read]
    assert names.count(True) == 1 and len(read) == 3
    assert read[names.index(True) + 1].get("text") in ("first", "second"), "the note goes right before a message"
    assert sorted(packet["text"] for packet in read if packet.get("text")) == ["first", "second"]
    assert set(sender.announced) == {"LongFast"} and sender._telling == {}
    # A listener that stopped between the key press and the hand-over is the reason given, not a full queue.
    used = sender.ledger.used()
    world.stop()
    assert sender._queue(world.listener, US[0], 17, 360.0, [(FRAME, None)]) == "stopped"
    assert sender.ledger.used() == used, "and what was not queued costs no airtime"


@needs_crypto
def test_a_new_name_is_told_before_the_next_message(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "SEND_GAP_SECONDS", 0.0)
    world = Sending(tmp_path)
    sender = world.sender
    said = sender.send(world.listener, "longfast", "one")
    wait_for(lambda: world.state(said)[0] == session.SENT and set(sender.announced) == {"LongFast"})
    sender.rename("long_name", "Black Pearl")
    assert sender.announced == {} and sender._telling == {}
    said = sender.send(world.listener, "longfast", "two")
    wait_for(lambda: world.state(said)[0] == session.SENT)
    world.stop()
    read = [meshpackets.decode(frame, "meshtastic", texts=True) for frame, *_ in world.radio.transmitted]
    assert len(read) == 4 and read[2].get("name") == "Black Pearl" and read[3].get("text") == "two"


@needs_crypto
def test_a_name_changed_while_its_note_waits_is_told_again_and_the_old_note_counts_for_nothing(tmp_path):
    feed = session.Feed()
    sender = sending.Sender(lambda: settings(), feed, path=tmp_path / "lora-identity.json")
    sender.ensure()

    class Waiting:
        """A listener that takes what is queued and sends nothing by itself."""

        def __init__(self):
            self.queued = []

        def queue(self, frames, profile, dbm):
            self.queued.append(frames)
            return ""
    held = Waiting()
    assert sender._hand_over(held, "longfast", "one", "mine-1") == ""
    assert len(held.queued[0]) == 2 and sender._telling == {"LongFast": 0}
    sender.rename("long_name", "Black Pearl")
    assert sender._hand_over(held, "longfast", "two", "mine-2") == ""
    note = meshpackets.decode(held.queued[1][0][0], "meshtastic", texts=True)
    assert len(held.queued[1]) == 2 and note["name"] == "Black Pearl" and sender._telling == {"LongFast": 1}
    held.queued[0][0][1]("sent", "sent", 0.1)
    assert sender.announced == {} and sender._telling == {"LongFast": 1}, "the old name on air is not the name told"
    assert sender._hand_over(held, "longfast", "three", "mine-3") == "" and len(held.queued[2]) == 1
    held.queued[1][0][1]("sent", "sent", 0.1)
    assert set(sender.announced) == {"LongFast"} and sender._telling == {}


def test_no_repeat_heard_is_counted_from_when_a_message_went_on_air(tmp_path):
    from quartermaster.ui import lora_screens
    now = [100.0]
    feed = session.Feed(clock=lambda: now[0])
    said = session.Said(now[0], "meshcore", "QM-1", "hello", "", None, None, None, "mine-1", True)
    feed.sent(said)
    assert feed.sent_at("mine-1") is None and feed.mine == 1
    now[0] = 140.0          # it waited 40 seconds for its network's turn
    assert lora_screens.sent_words(feed, said, now[0]) == ("Sending", False)
    feed.mark("mine-1", session.SENT, "sent")
    assert feed.sent_at("mine-1") == 140.0 and feed.status("mine-1") == (session.SENT, "sent", 0)
    assert lora_screens.sent_words(feed, said, 145.0) == ("Sent", False)
    assert lora_screens.sent_words(feed, said, 169.0) == ("Sent", False)
    assert lora_screens.sent_words(feed, said, 171.0) == ("No repeat heard", False)
    assert lora_screens.sent_words(None, said, 171.0) == ("Sent", False)
    # A message that failed still says so while the chat can show it, however many came after it.
    feed.mark("mine-1", session.NOT_SENT, "timeout")
    for index in range(2, session.CHAT_ROWS + 1):
        feed.sent(said._replace(id="mine-%d" % index))
    assert feed.said()[-1].id == "mine-1" and feed.status("mine-1") == (session.NOT_SENT, "timeout", 0)
    assert lora_screens.sent_words(feed, said, 900.0) == ("Not sent", True)
    feed.clear()
    assert feed.mine == 0 and feed.said() == []


def test_the_time_for_a_message_comes_from_the_gps_as_it_stands():
    listener = session.Session(Gps(TIMED), lambda: FakeRadio(), US[:1], clock=lambda: NOW)
    assert listener._offset is None and session.epoch_now(listener) == 1795003200
    assert session.epoch_now(session.Session(Gps(FIX), lambda: FakeRadio(), US[:1], clock=lambda: NOW)) is None
    blind = session.Session(Gps(NO_FIX), lambda: FakeRadio(), US[:1], clock=lambda: NOW)
    assert session.epoch_now(blind) is None
    blind._offset = 0.0
    assert session.epoch_now(blind) == int(NOW)
    blind._offset = -NOW
    assert session.epoch_now(blind) is None, "a clock that was never set stamps nothing"
