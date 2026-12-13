"""The RTL-SDR stick itself: what USB says about it, the one tool at a time that may read it, the check that says
whether it is healthy, the names of what is heard on a frequency, and the Stick screen in Radio."""

import os
import signal
import subprocess
import threading

import pytest

from quartermaster.aircraft import adsb
from quartermaster.sdr import bands, check, runner
from quartermaster.system import config, sticks
from quartermaster.ui import gfx, lora_screens, radio_screens, screens, stick_screens
from quartermaster.ui.gfx import W, font
from tests.fakes import SkyHardware
from tests.test_sky_ui import with_viewer
from tests.test_ui import press, screen_text, sky_app, wait_for

REAL_RUN_DIR = runner.run_dir       # before any test stands in for it

LISTING = """Found 1 device(s):
  0:  RTLSDRBlog, Blog V4, SN: 00000001

Using device 0: Generic RTL2832U OEM
"""
GAINS = ("Supported gain values (29): 0.0 0.9 1.4 2.7 3.7 7.7 8.7 12.5 14.4 15.7 16.6 19.7 20.7 22.9 25.4 28.0 29.7 "
         "32.8 33.8 36.4 37.2 38.6 40.2 42.1 43.4 43.9 44.5 48.0 49.6 \n")
READING = """Sampling at 2048000 S/s.

Info: This tool will continuously read from the device, and report if
samples get lost. If you observe no further output, everything is fine.

Reading samples in async mode...
"""
ENDED = """Signal caught, exiting!

User cancel, exiting...
Samples per million lost (minimum): 0
"""
V4 = LISTING + "Found Rafael Micro R828D tuner\nRTL-SDR Blog V4 Detected\n" + GAINS + READING + ENDED
OLD = LISTING.replace("RTLSDRBlog, Blog V4", "Realtek, RTL2838UHIDIR") + "Found Rafael Micro R820T tuner\n" + GAINS + \
    READING + ENDED
BUSY = LISTING + "usb_claim_interface error -6\nFailed to open rtlsdr device #0.\n"
PPM = "real sample rate: 2048%03d current PPM: %d cumulative PPM: %d\n"


def readings(count, ppm=3):
    return "".join(PPM % (i, ppm + 1, ppm) for i in range(count))


# What USB says
def usb_tree(root, *devices):
    """A stand-in for /sys/bus/usb/devices: each device is (port, vendor, product id, maker, product, serial)."""
    for port, vendor, product_id, maker, product, serial in devices:
        node = root / port
        node.mkdir(parents=True)
        (node / "idVendor").write_text(vendor + "\n")
        (node / "idProduct").write_text(product_id + "\n")
        for name, text in (("manufacturer", maker), ("product", product), ("serial", serial)):
            if text is not None:
                (node / name).write_text(text + "\n")
    return root


def test_usb_says_which_sticks_are_plugged_in_and_which_is_a_blog_v4(tmp_path):
    root = usb_tree(tmp_path / "usb", ("1-1.2", "0bda", "2838", "RTLSDRBlog", "Blog V4", "00000001"),
                    ("1-1.3", "0BDA", "2832", "Realtek", "RTL2838UHIDIR", None),
                    ("1-1.4", "0bda", "8153", "Realtek", "USB 10/100/1000 LAN", "000001"),
                    ("usb1", "1d6b", "0002", "Linux", "Host", "x"))
    (root / "1-1:1.0").mkdir()      # an interface, which is no device
    found = sticks.found(root)
    assert list(found) == ["1-1.2", "1-1.3"], "only RTL-SDR sticks, in the order of their ports"
    blog, plain = found["1-1.2"], found["1-1.3"]
    assert sticks.v4(blog) and sticks.model(blog) == "RTL-SDR Blog V4" and blog.serial == "00000001"
    assert not sticks.v4(plain) and sticks.model(plain) == "Realtek RTL2838UHIDIR" and plain.serial == ""
    assert plain.usb_id == "0bda:2832" and not sticks.tv_driver(plain) and not sticks.tv_driver(None)
    assert sticks.model(None) == "RTL-SDR" and not sticks.v4(None)
    assert sticks.found(tmp_path / "missing") == {}


def test_what_a_stick_says_about_itself_is_never_trusted_to_be_short_or_clean(tmp_path):
    root = usb_tree(tmp_path / "usb", ("1-1", "0bda", "2838", "Evil\x1b[31m\nMaker", "P" * 500, "S\x00N"))
    stick = sticks.found(root)["1-1"]
    assert "\n" not in stick.maker and "\x1b" not in stick.maker and len(stick.product) == sticks.TEXT
    assert "\x00" not in stick.serial


def test_the_tv_driver_on_a_stick_is_seen_without_opening_it(tmp_path):
    root = usb_tree(tmp_path / "usb", ("1-1", "0bda", "2838", "Realtek", "RTL2838UHIDIR", "1"))
    (root / "1-1" / "1-1:1.0").mkdir()
    drivers = tmp_path / "drivers" / "dvb_usb_rtl28xxu"
    drivers.mkdir(parents=True)
    try:
        os.symlink(drivers, root / "1-1" / "1-1:1.0" / "driver")
    except (OSError, NotImplementedError):
        pytest.skip("this system makes no links")
    stick = sticks.found(root)["1-1"]
    assert stick.driver == "dvb_usb_rtl28xxu" and sticks.tv_driver(stick)


# What rtl_test says
def test_a_healthy_blog_v4_is_good_and_its_tuner_and_gains_are_read():
    result = check.parse("", V4)
    assert result.tuner == "Rafael Micro R828D" and len(result.gains) == 29 and result.gains[-1] == 49.6
    assert result.v4 and result.serial == "00000001" and result.sampling and not result.state and not result.losses
    assert check.tuner_words(result) == "Rafael Micro R828D, 29 gains to 49.6 dB"
    assert check.verdict(result, 5.2, v4=True, serial="00000001") == (check.OK, "Good. No samples lost in 5 s.")


def test_samples_lost_once_at_the_start_are_harmless_and_lost_again_are_a_warning():
    once = check.parse("lost at least 148 bytes\n", V4)
    assert check.verdict(once, 5)[0] == check.OK and "once" in check.verdict(once, 5)[1]
    often = check.parse("lost at least 148 bytes\n" * 7, V4)
    level, words = check.verdict(often, 5)
    assert level == check.WARN and "7 times in 5 s" in words and "USB port" in words
    assert often.lost == 7 * 148


def test_a_stick_that_cannot_be_opened_says_why_in_the_words_of_the_aircraft_receiver():
    busy = check.parse("", BUSY)
    assert busy.state == adsb.BUSY and check.verdict(busy, 1) == (check.BAD, adsb.WORDS[adsb.BUSY])
    denied = check.parse("", LISTING + "usb_open error -3\nPlease fix the device permissions\n")
    assert check.verdict(denied, 1) == (check.BAD, adsb.WORDS[adsb.DENIED])
    assert check.verdict(denied, 1, words=adsb.PI_WORDS) == (check.BAD, adsb.PI_WORDS[adsb.DENIED])
    assert "Cardputer" not in check.verdict(denied, 1, words=adsb.PI_WORDS)[1]
    gone = check.parse("", "No supported devices found.\n")
    assert check.verdict(gone, 1) == (check.BAD, adsb.WORDS[adsb.NO_DONGLE])
    odd = check.parse("", LISTING + "Failed to open rtlsdr device #0.\n")
    assert check.verdict(odd, 1)[0] == check.BAD and "could not be opened" in check.verdict(odd, 1)[1]
    silent = check.parse("", "")
    assert check.verdict(silent, 1)[0] == check.BAD


def test_a_stick_without_a_known_tuner_is_bad_and_its_made_up_gain_is_not_believed():
    # Such a stick still opens and still gives samples, from the chip alone, so only its own words tell.
    said = LISTING + "No supported tuner found\nSupported gain values (1): 0.0 \n" + READING
    result = check.parse("", said + ENDED)
    assert result.gains == () and result.sampling and check.verdict(result, 5)[0] == check.BAD
    assert "no tuner" in check.verdict(result, 5)[1]
    assert check.measured(check.parse(readings(8), said), False)[::2] == (check.BAD, None)
    assert check.measured(check.parse(readings(8), said), True)[::2] == (check.BAD, None)


def test_a_blog_v4_on_an_rtl_sdr_too_old_for_it_is_told_apart_from_a_healthy_one():
    old = check.parse("", V4.replace("RTL-SDR Blog V4 Detected\n", ""))
    level, words = check.verdict(old, 5, v4=True)
    assert level == check.BAD and "too old for a Blog V4" in words
    assert check.verdict(check.parse("", OLD), 5, v4=False)[0] == check.OK, "an ordinary stick needs no such line"


def test_a_check_that_ran_on_another_stick_than_the_one_shown_says_so():
    result = check.parse("", V4)
    level, words = check.verdict(result, 5, v4=True, serial="77aa0001")
    assert level == check.WARN and "another stick" in words and "00000001" in words
    assert check.verdict(result, 5, v4=True, serial=None)[0] == check.OK, "an unknown serial is no mismatch"
    clock = check.parse(readings(8), V4)
    assert check.measured(clock, False, serial="00000001")[2] == 3
    level, words, ppm = check.measured(clock, False, serial="77aa0001")
    assert (level, ppm) == (check.WARN, None) and "another stick" in words, "its clock is not this stick's"


def test_a_stick_that_stops_answering_while_it_is_read_is_bad():
    result = check.parse("", V4 + "cb transfer status: 1, canceling...\n\nLibrary error -5, exiting...\n")
    assert result.broke and check.verdict(result, 5)[0] == check.BAD


def test_numbers_in_what_rtl_test_says_are_never_trusted():
    wild = check.parse("lost at least 99999999999999999999 bytes\n" + PPM % (0, 5, 99999),
                       LISTING + "Found " + "X" * 500 + " tuner\nSupported gain values (3): 1e999 -500 nan 12.5 \n"
                       + READING)
    assert wild.tuner == "" and wild.gains == () and wild.lost == check.MAX_LOST
    short = check.parse("", V4.replace("values (29)", "values (30)"))
    assert short.gains == (), "a list that is not as long as it says is not believed"
    assert check.measured(wild, False)[0] == check.WARN and check.measured(wild, False)[2] is None
    assert check.parse(None, None).state, "nothing at all is a stick that did not open"


def test_the_clock_is_only_a_correction_once_it_settled_without_lost_samples():
    said = V4.replace(ENDED, "")
    assert check.measured(check.parse("", said), True)[0] == "" and "15 seconds" in check.measured(
        check.parse("", said), True)[1]
    assert check.measured(check.parse("", said + ENDED), False)[:1] == (check.WARN,)
    early = check.parse(readings(2), said)
    assert check.measured(early, True) == ("", "+3 ppm so far, from 2 of 6 readings", None)
    assert check.measured(check.parse(readings(12), said), True) == ("", "+3 ppm after 12 readings", None)
    for nothing in ("", LISTING, LISTING + "Found Rafael Micro R828D tuner\n"):
        assert check.unsaid(check.parse("", nothing))
        assert check.measured(check.parse("", nothing), True) == ("", check.FIRST, None), "no verdict before it opened"
        assert check.measured(check.parse("", nothing), False)[0] == check.BAD
    assert not check.unsaid(check.parse("", BUSY)) and not check.unsaid(check.parse("", said))
    pulled = "lost at least 4 bytes\n" + "".join(PPM % (0, 3, ppm) for ppm in (-640, -318, -211, -158, -126, -104,
                                                                                -89, -78))
    level, words, ppm = check.measured(check.parse(pulled, said), False)
    assert (level, ppm) == (check.WARN, None) and "still moving" in words, "one early loss must not set the correction"
    calm = "".join(PPM % (0, 3, ppm) for ppm in (58, 33, 25, 22, 20, 19, 19, 18))
    assert check.measured(check.parse(calm, said), False) == (check.OK, "The stick runs +18 ppm off.", 18)
    assert check.measured(early, False)[0] == check.WARN and check.measured(early, False)[2] is None
    settled = check.parse(readings(6, -12), said + ENDED)
    assert check.measured(settled, False) == (check.OK, "The stick runs -12 ppm off.", -12)
    lossy = check.parse(readings(3) + "lost at least 100 bytes\n" + readings(4), said)
    assert lossy.late == 1 and check.measured(lossy, False)[0] == check.WARN
    assert check.measured(lossy, False)[2] is None
    far = check.parse(readings(8, 450), said)
    assert check.measured(far, False)[0] == check.WARN and check.measured(far, False)[2] is None
    assert check.measured(check.parse("", BUSY), True) == (check.BAD, adsb.WORDS[adsb.BUSY], None)


def test_rtl_test_is_asked_for_the_stick_by_its_place_and_measures_only_when_told():
    assert check.command("/usr/bin/rtl_test", 0) == ["/usr/bin/rtl_test", "-d", "0"]
    assert check.command("/usr/bin/rtl_test", 1, measure=True) == ["/usr/bin/rtl_test", "-d", "1", "-p"]


# The names of what is heard
def test_a_frequency_gets_the_name_of_what_is_heard_there_and_the_narrower_band_wins():
    assert bands.label(121.5) == "Air emergency channel" and bands.label(124.35) == "Airband"
    assert bands.label(156.8) == "Marine channel 16, distress" and bands.label(157.1) == "Marine VHF"
    assert bands.label(1090) == "Aircraft positions (ADS-B)" and bands.label(98.1) == "FM radio"
    assert bands.label(433.92) == "433 MHz remotes and sensors" and bands.label(436.0) == "70 cm ham radio"
    assert bands.label(1575.42) == "GPS (L1)" and bands.label(406.05) == "Emergency beacons"
    assert bands.label(3.5) == "" and bands.label("x") == "" and bands.label(None) == ""
    assert bands.label(159.0) == "", "between the ship and the shore channels is other radio"
    assert bands.label(74.0, "US") == "" and bands.label(60.0, "US") == "TV broadcast"


def test_names_that_differ_by_country_are_only_given_where_they_hold():
    assert bands.label(462.5625, "US") == "FRS and GMRS walkie-talkies" and bands.label(462.5625, "DE") == ""
    assert bands.label(446.1, "DE") == "PMR446 walkie-talkies" and bands.label(446.1, "US") == "70 cm ham radio"
    assert bands.label(162.55, "US") == "Weather radio" and bands.label(162.55, "GB") == ""
    assert bands.label(868.3, "FR") == "868 MHz remotes and sensors" and bands.label(868.3, "US") == ""
    assert bands.label(915.0, "US") == bands.label(915.0, "AU") == "915 MHz remotes and sensors"
    assert bands.label(905.0, "AU") == "" and bands.label(230.0, "DE") == "DAB digital radio"
    assert bands.label(240.0, "US") == "Military aircraft" and bands.label(147.0, "DE") == ""
    assert bands.label(315.0, "JP") == bands.label(315.0, "MX") == "315 MHz remotes and sensors"
    assert bands.label(351.0, "JP") == "" and bands.label(351.0, "") == "" and bands.label(300.0, "GB")
    assert bands.label(100.0, "JP") == "" and bands.label(100.0, "") == "FM radio" == bands.label(100.0, "01")
    assert bands.label(433.92, "JP") == "70 cm ham radio" and bands.label(425.0, "CA") == ""
    assert bands.label(425.0, "US") == bands.label(445.0, "CA") == bands.label(445.0, "AU") == "70 cm ham radio"
    assert bands.label(200.0, "AU") == "" and bands.label(235.0, "DE") == "Military aircraft"
    assert bands.label(147.0, "CA") == "2 m ham radio" and bands.label(90.0, "JP") == "FM radio"
    assert bands.label(80.0, "JP") == "FM radio" and bands.label(80.0, "DE") == ""


def test_every_band_is_a_real_range_with_a_name_and_countries_the_settings_know():
    known = {code for code, _ in config.COUNTRIES}
    for low, high, name, where in bands.BANDS:
        assert 24.0 <= low < high <= 1766.0, "%s lies where a stick can tune" % name
        assert name and name == name.strip() and len(name) <= 30
        named = where[1] if isinstance(where, tuple) else where
        assert where is bands.EVERYWHERE or (named and named <= known), name


# One tool at a time
class Tool:
    """A stand-in for a program on the stick: it writes what it was given and runs until it is signalled, unless
    `ends`."""

    def __init__(self, out="", said="", ends=False, stubborn=False, fails=None):
        self.out, self.said, self.ends, self.stubborn, self.fails = out, said, ends, stubborn, fails
        self.started, self.signals, self.procs = [], [], []

    def __call__(self, argv, stdin=None, stdout=None, stderr=None, cwd=None, close_fds=None, start_new_session=None):
        if self.fails:
            raise self.fails
        assert stdin == subprocess.DEVNULL and start_new_session is True
        stdout.write(self.out.encode())
        stderr.write(self.said.encode())
        proc = Proc(self.ends)
        self.started.append(list(argv))
        self.procs.append(proc)
        return proc

    def kill(self, pid, sig):
        self.signals.append(sig)
        proc = self.procs[-1]
        if sig == signal.SIGKILL or not self.stubborn:
            proc.returncode = 0


class Proc:
    pid = 4242

    def __init__(self, ended):
        self.returncode = 0 if ended else None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("tool", timeout)
        return self.returncode


def broker(tmp_path, tool, **more):
    options = dict(launcher=tool, which=lambda name: "/usr/bin/" + name if name in ("nice", "rtl_test") else None,
                   folder=tmp_path / "run", rest=0.0, tick=0.005, kill=tool.kill, wait=0.05)
    options.update(more)
    return runner.Broker(**options)


def test_a_tool_runs_behind_everything_else_and_what_it_says_is_kept(tmp_path):
    tool = Tool(out="lost at least 5 bytes\n", said=V4)
    stick = broker(tmp_path, tool)
    ended = threading.Event()
    job = runner.Job("check", ["/usr/bin/rtl_test", "-d", "0"], seconds=0.05, on_end=ended.set)
    assert stick.find("rtl_test") == "/usr/bin/rtl_test" and stick.find("rtl_fm") is None
    assert stick.holder == "" and stick.start(job) == "" and stick.holder == "check"
    assert ended.wait(5) and stick.holder == ""
    assert tool.started == [["/usr/bin/nice", "-n", "15", "/usr/bin/rtl_test", "-d", "0"]]
    assert job.state == runner.DONE and job.over and "lost at least 5" in job.out and "R828D" in job.said
    assert tool.signals == [signal.SIGTERM], "it is asked to stop the polite way when its time is up"
    assert job.ran(0) >= 0.05 and list((tmp_path / "run").iterdir()) == [], "nothing is left behind"
    stick.close()


def test_the_programs_a_tool_is_started_through_are_only_those_installed():
    assert runner.gentle(lambda name: "/usr/bin/" + name) == [
        "/usr/bin/setpriv", "--pdeathsig", "TERM", "/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "3",
        "/usr/bin/stdbuf", "-oL"]
    assert runner.gentle(lambda name: None) == []
    own, shared = REAL_RUN_DIR(), adsb.run_dir()
    assert own != shared and own.parent == shared.parent and "stick" in own.name and "adsb" not in own.name, \
        "the aircraft receiver's own folder is left alone"


def test_only_one_tool_has_the_stick_and_the_next_waits_until_it_rested(tmp_path):
    tool = Tool(said=V4)
    order = []
    naps = []
    stick = broker(tmp_path, tool, rest=0.5, sleep=lambda seconds: (naps.append(seconds), order.append("rested")))
    first = runner.Job("check", ["rtl_test"], on_end=lambda: order.append("first ended"))
    second = runner.Job("measure", ["rtl_test", "-p"])
    assert stick.start(first) == ""
    wait_for(lambda: first.state == runner.RUNNING)
    assert stick.start(second) == runner.BUSY and second.state == runner.WAITING
    freed = threading.Event()
    assert stick.stop(lambda: (order.append("free"), freed.set())) is True
    assert freed.wait(5)
    assert order == ["rested", "first ended", "free"] and naps == [0.5]
    assert first.state == runner.STOPPED and stick.holder == ""
    assert stick.start(second) == ""
    wait_for(lambda: len(tool.started) == 2)
    stick.close()
    assert second.state == runner.STOPPED and naps == [0.5, 0.5]


def test_asking_a_free_stick_to_stop_answers_at_once(tmp_path):
    stick = broker(tmp_path, Tool())
    told = []
    assert stick.stop(lambda: told.append(threading.current_thread())) is False
    assert told == [threading.current_thread()]
    stick.close()
    assert stick.start(runner.Job("check", ["rtl_test"])) == runner.BUSY, "nothing starts after the app closed it"


def test_a_tool_that_ignores_the_polite_stop_is_ended_anyway_and_only_then(tmp_path):
    tool = Tool(stubborn=True)
    stick = broker(tmp_path, tool)
    job = runner.Job("check", ["rtl_test"], seconds=0.01)
    ended = threading.Event()
    job.on_end = ended.set
    stick.start(job)
    assert ended.wait(5)
    assert tool.signals[-1] == signal.SIGKILL and len(tool.signals) >= 3, "it is asked more than once first"
    assert set(tool.signals[:-1]) == {signal.SIGTERM} and job.state == runner.DONE
    stick.close()


def test_a_tool_that_cannot_start_or_ends_by_itself_never_stops_the_next_one(tmp_path, noted):
    broken = Tool(fails=OSError(2, "No such file or directory"))
    stick = broker(tmp_path, broken)
    job = runner.Job("check", ["rtl_test"])
    ended = threading.Event()
    job.on_end = ended.set
    stick.start(job)
    assert ended.wait(5) and job.state == runner.FAILED and "No such file" in job.error
    quick = Tool(said=BUSY, ends=True)
    stick.launcher, stick.kill = quick, quick.kill
    again = runner.Job("check", ["rtl_test"], on_end=lambda: 1 / 0)
    stick.start(again)
    wait_for(lambda: again.over and stick.holder == "")
    assert again.state == runner.DONE and "error -6" in again.said and quick.signals == []
    last = runner.Job("check", ["rtl_test"], seconds=0.01)
    assert stick.start(last) == ""
    wait_for(lambda: last.over)
    stick.close()


def test_a_scan_that_starts_ends_the_tool_and_a_flood_of_output_too(tmp_path, monkeypatch):
    tool = Tool(said=V4)
    stick = broker(tmp_path, tool)
    scanning = []
    job = runner.Job("measure", ["rtl_test", "-p"], seconds=60, cancel=lambda: bool(scanning))
    stick.start(job)
    wait_for(lambda: job.state == runner.RUNNING)
    scanning.append("wardrive")
    wait_for(lambda: job.over and stick.holder == "")
    assert job.state == runner.STOPPED and tool.signals == [signal.SIGTERM]
    monkeypatch.setattr(runner, "MAX_OUTPUT", 1000)
    monkeypatch.setattr(runner, "TAIL", 100)
    loud = Tool(out="lost at least 5 bytes\n" * 100)
    stick.launcher, stick.kill = loud, loud.kill
    flood = runner.Job("check", ["rtl_test"], seconds=60)
    assert stick.start(flood) == ""
    wait_for(lambda: flood.over)
    assert flood.flooded and flood.state == runner.DONE and len(flood.out) == 100
    stick.close()


def test_no_test_can_start_a_real_tool(tmp_path):
    stick = runner.Broker(folder=tmp_path / "run", rest=0.0)
    job = runner.Job("check", ["rtl_test", "-d", "0"])
    assert stick.find("rtl_test") is None
    stick.start(job)
    wait_for(lambda: job.over)
    assert job.state == runner.FAILED
    stick.close()


# The Stick screen
def stick_app(tmp_path, tool=None, hw=None, facts=(), **settings):
    """An app with a stick, a stand-in for rtl_test, and what USB says about the sticks."""
    app = with_viewer(sky_app(tmp_path, hw=hw or SkyHardware(), **settings), tmp_path)
    tool = tool or Tool(said=V4)
    app.tool = tool
    app.stick_factory = lambda: broker(tmp_path, tool)
    if facts:
        root = usb_tree(tmp_path / "usb", *facts)
        sticks.found.__defaults__ = (root,)
    return app


def open_stick(app):
    press(app, "A")
    app.screen.index = [entry[0] for entry in radio_screens.entries(app)].index("stick")
    press(app, "ENTER")
    assert isinstance(app.screen, stick_screens.StickScreen)
    return app.screen


def finish(app, screen):
    wait_for(lambda: screen.job is not None and screen.job.over and app.sticks.holder == "")
    wait_for(lambda: (app.step(0), screen.job is None)[1])


BLOG = ("1-1.3", "0bda", "2838", "RTLSDRBlog", "Blog V4", "00000001")


def test_radio_keeps_the_stick_position_and_says_whether_one_is_plugged_in(tmp_path, drawn):
    app = stick_app(tmp_path)
    assert [entry[0] for entry in radio_screens.entries(app)][3] == "stick"
    press(app, "A", "DOWN", "DOWN", "DOWN")
    text = screen_text(app, drawn).split("\n")
    assert "Stick" in text and "Plugged in" in text and radio_screens.HELP["stick"] in text
    press(app, "ENTER")
    assert isinstance(app.screen, stick_screens.StickScreen)
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu)
    bare = stick_app(tmp_path / "bare", hw=SkyHardware(sdr=False))
    assert stick_screens.value(bare) == ("No stick", gfx.MUTED)
    for words in radio_screens.HELP.values():
        assert font("ui", 9).getlength(words) <= W - 20


def test_the_stick_screen_says_what_is_plugged_in_without_opening_the_stick(tmp_path, drawn):
    app = stick_app(tmp_path, facts=[BLOG])
    screen = open_stick(app)
    text = screen_text(app, drawn).split("\n")
    for words in ("STICK", "RTL-SDR Blog V4", "00000001", "Port 1-1.3, 0bda:2838", "Free", "Not checked yet",
                  "Not measured yet", "None"):
        assert words in text, words
    assert app.tool.started == [] and app.sticks is None, "looking starts nothing"
    assert screen.hints(app) == [("T", "Check"), ("M", "Measure"), ("S", "Correct"), ("F/X", "Scroll"),
                                 ("Esc", "Back")]


def test_every_hint_of_the_stick_screen_fits_in_the_footer(tmp_path, drawn):
    app = stick_app(tmp_path, hw=SkyHardware())
    app.hw.sdr.append({"usb_id": "0bda:2838", "label": "RTL2838UHIDIR", "port": "1-1.4"})
    open_stick(app)
    screen = app.screen
    one = [("T", "Check"), ("M", "Measure"), ("S", "Correct"), ("F/X", "Scroll"), ("Esc", "Back")]
    two = [("T", "Check"), ("M", "Measure"), ("S", "Correct"), ("Z/C", "Stick"), ("Esc", "Back")]
    assert screen.hints(app) == two
    for hints in (one, two, [("M", "Stop"), ("F/X", "Scroll"), ("Esc", "Back")]):
        x = 4
        for key, label in hints:
            x += int(font("monob", 8).getlength(key)) + 6 + 3 + font("ui", 9).getlength(label)
            assert x <= W, "%s %s ends inside the screen" % (key, label)
            x += 8
    assert "Back" in screen_text(app, drawn).split("\n")


def test_without_a_stick_the_screen_says_so_and_offers_no_check(tmp_path, drawn):
    app = stick_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_stick(app)
    text = screen_text(app, drawn)
    assert "Not plugged in" in text and "Plug an RTL-SDR stick into USB." in text
    assert screen.hints(app) == [("S", "Correct"), ("F/X", "Scroll"), ("Esc", "Back")]
    press(app, "T")
    assert app.toast_text == stick_screens.NO_STICK and app.tool.started == []


def test_a_check_reads_the_stick_for_a_few_seconds_and_gives_its_verdict(tmp_path, drawn, monkeypatch):
    monkeypatch.setattr(check, "CHECK_SECONDS", 0.05)
    app = stick_app(tmp_path, facts=[BLOG])
    screen = open_stick(app)
    press(app, "T")
    assert screen.running() and app.sticks.holder == "check" and stick_screens.value(app) == ("Checking", gfx.GREEN)
    assert screen.hints(app) == [("T", "Stop"), ("F/X", "Scroll"), ("Esc", "Back")]
    assert any(line.startswith("Checking, ") for line in screen_text(app, drawn).split("\n"))
    finish(app, screen)
    assert app.tool.started == [["/usr/bin/nice", "-n", "15", "/usr/bin/rtl_test", "-d", "0"]]
    text = screen_text(app, drawn)
    assert "Good. No samples lost in 1 s." in text and "Rafael Micro R828D, 29 gains to" in text
    assert screen.checks["1-1.3"][0] == check.OK and "Free" in text.split("\n")
    assert app.tool.signals == [signal.SIGTERM]


def test_a_check_says_in_this_devices_words_why_a_stick_could_not_be_opened(tmp_path, drawn):
    app = stick_app(tmp_path, tool=Tool(said=LISTING + "usb_open error -3\n", ends=True))
    screen = open_stick(app)
    press(app, "T")
    finish(app, screen)
    assert screen.checks["1-1.3"] == (check.BAD, adsb.WORDS[adsb.DENIED], "")
    assert "No permission yet. Restart the" in screen_text(app, drawn)


def test_a_check_cannot_start_while_a_scan_or_another_reader_has_the_say(tmp_path, drawn):
    app = stick_app(tmp_path, adsb=True)
    press(app, "W")
    assert app.wardriving
    press(app, "ESC")
    screen = open_stick(app)
    assert "The wardrive listens with it" in screen_text(app, drawn).split("\n")
    assert ("T", "Check") not in screen.hints(app)
    press(app, "T")
    assert app.toast_text == "The wardrive comes first. Check the stick after it"
    press(app, "M")
    assert app.tool.started == [] and app.sticks is None
    app.stop_wardrive()
    busy = stick_app(tmp_path / "busy", hw=SkyHardware(sky_use=adsb.BUSY))
    open_stick(busy)
    press(busy, "T")
    assert busy.toast_text == adsb.WORDS[adsb.BUSY] and busy.tool.started == []
    bare = stick_app(tmp_path / "bare", tool=Tool())
    bare.stick_factory = lambda: broker(tmp_path / "bare", bare.tool, which=lambda name: None)
    open_stick(bare)
    press(bare, "T")
    assert bare.toast_text == adsb.WORDS[adsb.NO_TOOLS] and bare.tool.started == []


def test_leaving_the_screen_ends_the_check_and_the_viewer_waits_until_the_stick_is_free(tmp_path):
    app = stick_app(tmp_path)
    screen = open_stick(app)
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    held = threading.Event()
    real = app.tool.kill
    app.tool.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    app.sticks.kill = app.tool.kill
    press(app, "ESC")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.sticks.holder == "measure"
    assert screens.sky_ready(app) == (False, stick_screens.LETTING_GO)
    press(app, "UP", "UP", "UP", "ENTER")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.toast_text == stick_screens.LETTING_GO
    assert app.sky is None and app.view_rtl.started == []
    held.set()
    wait_for(lambda: app.sticks.holder == "")
    app.step(0)
    assert screens.sky_ready(app) == (True, "")
    assert app.tool.signals == [signal.SIGTERM]


def test_a_wardrive_asked_for_during_a_check_starts_by_itself_once_the_stick_is_free(tmp_path):
    app = stick_app(tmp_path, adsb=True)
    screen = open_stick(app)
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    held = threading.Event()
    real = app.tool.kill
    app.sticks.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    assert app.start_wardrive() is False and not app.wardriving
    assert app.toast_text == "Letting go of the RTL-SDR stick" and app.rtl.started == []
    assert app.start_wardrive() is False, "asked twice, it still starts once"
    held.set()
    wait_for(lambda: app.sticks.holder == "")
    assert not app.wardriving, "the wardrive starts on the screen thread, after the stick is free"
    wait_for(lambda: (app.step(0), app.wardriving)[1])
    assert isinstance(app.screen, screens.Wardrive)
    assert app.tool.signals == [signal.SIGTERM] and app.drive.aircraft is not None
    app.stop_wardrive()
    app.rtl.close()


def test_the_wardrive_asked_for_last_during_a_check_is_the_one_that_starts(tmp_path, monkeypatch):
    app = stick_app(tmp_path, adsb=True)
    screen = open_stick(app)
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    held = threading.Event()
    real = app.tool.kill
    app.sticks.kill = lambda pid, sig: (held.wait(5), real(pid, sig))
    monkeypatch.setattr(lora_screens, "why_quiet", lambda app: None)
    assert app.start_wardrive() is False and app.start_wardrive(False, lora_only=True) is False
    started = []
    app.start_wardrive = lambda *wants: started.append(wants)
    held.set()
    wait_for(lambda: (app.step(0), started)[1])
    assert started == [(False, True)], "a LoRa wardrive pressed last is the one that starts, once"


def test_the_clock_is_measured_and_only_a_settled_reading_is_offered_as_the_correction(tmp_path, drawn):
    tool = Tool(out=readings(7, -4), said=V4.replace(ENDED, ""))
    app = stick_app(tmp_path, tool=tool)
    screen = open_stick(app)
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING and screen.job.out)
    text = screen_text(app, drawn)
    assert "-4 ppm after 7 readings" in text.split("\n") and screen.hints(app)[0] == ("M", "Stop")
    press(app, "T")
    assert screen.running(), "the other key does not stop a measurement"
    press(app, "S")
    assert isinstance(app.screen, stick_screens.StickScreen), "no setting changes while the stick is read"
    press(app, "M")
    finish(app, screen)
    assert tool.started[0][-1] == "-p"
    assert screen.clocks["1-1.3"] == (check.OK, "The stick runs -4 ppm off.", -4)
    assert "The stick runs -4 ppm off." in screen_text(app, drawn)
    press(app, "S")
    assert isinstance(app.screen, screens.Picker)
    assert [option[:2] for option in app.screen.options] == [(0, "No correction"), (-4, "-4 ppm")]
    press(app, "DOWN", "ENTER")
    assert app.cfg["sdr_ppm"] == -4 and config.load(tmp_path / "config.json")["sdr_ppm"] == -4
    assert app.toast_text == "Correction: -4 ppm" and "-4 ppm" in screen_text(app, drawn).split("\n")
    press(app, "S")
    assert [option[:2] for option in app.screen.options] == [(0, "No correction"), (-4, "-4 ppm")]
    press(app, "UP", "ENTER")
    assert app.cfg["sdr_ppm"] == 0 and app.toast_text == "No correction"


def test_a_correction_in_the_settings_file_is_only_believed_as_a_small_whole_number(tmp_path):
    path = tmp_path / "config.json"
    for saved, kept in ((25, 25), (-200, -200), (201, 0), ("25", 0), (2.5, 0), (True, 0), (None, 0), ([1], 0)):
        cfg = config.load(path)
        cfg["sdr_ppm"] = saved
        config.save(cfg, path)
        assert config.load(path)["sdr_ppm"] == kept, saved
    assert config.DEFAULTS["sdr_ppm"] == 0


def test_a_stick_pulled_during_the_check_is_not_called_healthy_and_its_results_are_forgotten(tmp_path, drawn):
    app = stick_app(tmp_path)
    screen = open_stick(app)
    press(app, "T")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    app.hw.sdr = []
    press(app, "T")
    finish(app, screen)
    assert screen.checks == {}, "what was found out about a stick that is gone is forgotten"
    assert "Not plugged in" in screen_text(app, drawn)
    app.hw.sdr = [{"usb_id": "0bda:2838", "label": "RTL2838UHIDIR", "port": "1-1.3"}]
    assert "Not checked yet" in screen_text(app, drawn).split("\n")


def test_with_two_sticks_the_screen_checks_the_one_it_shows(tmp_path, drawn, monkeypatch):
    monkeypatch.setattr(check, "CHECK_SECONDS", 0.05)
    app = stick_app(tmp_path)
    app.hw.sdr.append({"usb_id": "0bda:2832", "label": "Generic OEM", "port": "1-1.4"})
    screen = open_stick(app)
    assert ("Z/C", "Stick") in screen.hints(app)
    assert "RTL2838UHIDIR (1 of 2)" in screen_text(app, drawn).split("\n")
    press(app, "RIGHT")
    assert "Generic OEM (2 of 2)" in screen_text(app, drawn).split("\n")
    press(app, "T")
    finish(app, screen)
    assert app.tool.started[0][-2:] == ["-d", "1"] and list(screen.checks) == ["1-1.4"]
    press(app, "RIGHT")
    assert "Not checked yet" in screen_text(app, drawn).split("\n"), "the other stick was not checked"
    assert stick_screens.value(app) == ("2 sticks", gfx.MUTED)


def test_closing_the_app_ends_a_check_that_is_still_running(tmp_path):
    app = stick_app(tmp_path)
    screen = open_stick(app)
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    job = screen.job
    app.shutdown()
    assert job.over and app.tool.signals == [signal.SIGTERM] and not app.sticks._thread.is_alive()
    app.view_rtl.close()
    app.rtl.close()


def test_a_thread_that_cannot_start_never_leaves_the_stick_looking_taken(tmp_path, monkeypatch):
    tool = Tool(said=V4)
    stick = broker(tmp_path, tool)
    real = threading.Thread.start

    def full(self):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading.Thread, "start", full)
    assert stick.start(runner.Job("check", ["rtl_test"])) == runner.BUSY
    assert stick.holder == "" and stick.stop() is False, "nothing holds up a wardrive"
    monkeypatch.setattr(threading.Thread, "start", real)
    job = runner.Job("check", ["rtl_test"], seconds=0.01)
    assert stick.start(job) == ""
    wait_for(lambda: job.over and stick.holder == "")
    stick.close()


def test_a_check_stopped_before_the_stick_was_opened_says_nothing_bad_about_the_stick(tmp_path, drawn):
    opening = LISTING + "Found Rafael Micro R828D tuner\n"
    for key, kept in (("T", "checks"), ("M", "clocks")):
        app = stick_app(tmp_path / key, tool=Tool(said=opening))
        screen = open_stick(app)
        press(app, key)
        wait_for(lambda: screen.job.state == runner.RUNNING)
        lines = screen_text(app, drawn).split("\n")
        assert not any("could not be opened" in line for line in lines), "no verdict while it still opens the stick"
        press(app, key)
        finish(app, screen)
        level, words = getattr(screen, kept)["1-1.3"][:2]
        assert level == "" and words.startswith("Stopped before"), "a stop is no verdict"
        assert "could not be opened" not in screen_text(app, drawn)
    busy = stick_app(tmp_path / "busy", tool=Tool(said=BUSY))
    screen = open_stick(busy)
    press(busy, "T")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    press(busy, "T")
    finish(busy, screen)
    assert screen.checks["1-1.3"][:2] == (check.BAD, adsb.WORDS[adsb.BUSY]), "what the stick said still counts"


def test_no_check_starts_or_goes_on_during_recon_or_a_fox_hunt(tmp_path, monkeypatch):
    app = stick_app(tmp_path)
    screen = open_stick(app)
    monkeypatch.setattr(type(app), "recon_running", property(lambda self: True))
    press(app, "T")
    assert app.toast_text == "Recon comes first. Check the stick after it" and app.tool.started == []
    monkeypatch.setattr(type(app), "recon_running", property(lambda self: False))
    press(app, "M")
    wait_for(lambda: screen.job.state == runner.RUNNING)
    monkeypatch.setattr(type(app), "fox_running", property(lambda self: True))
    finish(app, screen)
    assert app.tool.signals == [signal.SIGTERM], "a scan that starts ends the measurement"
    assert stick_screens.why_not(app) == "The fox hunt comes first. Check the stick after it"


def test_a_tool_that_missed_the_first_polite_stop_is_asked_again_and_never_killed(tmp_path):
    class Deaf(Tool):
        """Takes no notice of the first signal, as rtl_test does in the moment before it reads the stick."""

        def kill(self, pid, sig):
            self.signals.append(sig)
            if len(self.signals) > 1:
                self.procs[-1].returncode = 0
    tool = Deaf(said=V4)
    stick = broker(tmp_path, tool, wait=0.5)
    job = runner.Job("check", ["rtl_test"], seconds=0.01)
    stick.start(job)
    wait_for(lambda: job.over and stick.holder == "")
    assert tool.signals == [signal.SIGTERM, signal.SIGTERM]
    stick.close()
