from pathlib import Path
import shutil
import subprocess
import sys
import types
import threading
import time

from PIL import Image
import pytest

from quartermaster.ui import display, gfx, screens, splash
from tests.fakes import Display
from tests.test_ui import make_app, press


class Screen(Display):
    def __init__(self, delay=0.0):
        super().__init__()
        self.delay, self.lock, self.first = delay, threading.Lock(), None

    def show(self, image):
        with self.lock:
            if self.first is None:
                self.first = image.copy()
            super().show(image)
        time.sleep(self.delay)


class Typed:
    def __init__(self, *names):
        from quartermaster.ui.keys import Key
        self.queue, self.flushed = [Key(n, n) for n in names], 0

    def poll(self, timeout):
        return [self.queue.pop(0)] if self.queue else []

    def flush(self):
        self.queue.clear()
        self.flushed += 1

    def close(self):
        pass


def wait_for(test, seconds=5):
    deadline = time.monotonic() + seconds
    while not test() and time.monotonic() < deadline:
        time.sleep(0.005)
    return test()


def pictures():
    ramp = Image.new("RGB", (256, 3))
    ramp.putdata([(v, 255 - v, v * 7 % 256) for v in range(256)] + [(v, v, v) for v in range(256)] +
                 [(255 - v, v * 3 % 256, v) for v in range(256)])
    return [ramp, splash.frame(0.6), splash.frame(1.0).convert("RGBA")]


def test_the_screen_gets_the_same_bytes_as_numpy_would_make(monkeypatch):
    np = pytest.importorskip("numpy")

    def with_numpy(picture):
        a = np.asarray(picture.convert("RGB"), dtype=np.uint16)
        return (((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)).astype("<u2").tobytes()
    assert [display.to_rgb565(p) for p in pictures()] == [with_numpy(p) for p in pictures()]


def test_a_frame_drawn_while_an_alert_tone_is_still_loading_numpy_is_drawn(monkeypatch):
    half_loaded = types.ModuleType("numpy")
    monkeypatch.setitem(sys.modules, "numpy", half_loaded)
    assert [display.to_rgb565(p) for p in pictures()]


def test_drawing_the_screen_does_not_load_numpy(monkeypatch):
    for name in [name for name in sys.modules if name == "numpy" or name.startswith("numpy.")]:
        monkeypatch.delitem(sys.modules, name)
    display.to_rgb565(splash.frame(0.5))
    assert "numpy" not in sys.modules


def test_no_frame_waits_for_a_sail_or_the_name_once_warmed():
    splash.warm()
    made = splash._sail.cache_info().misses, splash._hull.cache_info().misses, gfx.font.cache_info().misses
    for i in range(76):
        splash.frame(i / 75)
    assert (splash._sail.cache_info().misses, splash._hull.cache_info().misses,
            gfx.font.cache_info().misses) == made


def test_a_missing_logo_leaves_a_plain_sail_and_the_ship_still_sails(monkeypatch):
    def broken(name, size=None):
        raise OSError("gone")
    splash._sail.cache_clear()
    monkeypatch.setattr(splash, "image", broken)
    try:
        assert splash.frame(1.0).size == (gfx.W, gfx.H)
    finally:
        splash._sail.cache_clear()


def test_the_intro_draws_at_once_and_the_app_carries_on_from_where_it_got_to(tmp_path):
    screen = Screen()
    intro = splash.Intro(screen)
    assert wait_for(lambda: screen.first is not None and intro.started is not None)
    assert screen.first.tobytes() == splash.frame(0.0).tobytes()
    assert wait_for(lambda: screen.frames >= 5)
    began = intro.started
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro)
    app.compose()
    drawn = screen.frames
    time.sleep(0.15)
    assert screen.frames == drawn and app.screen.started == began and not intro._thread.is_alive()


def test_the_intro_holds_the_last_frame_until_the_app_takes_over():
    screen = Screen()
    intro = splash.Intro(screen)
    assert wait_for(lambda: intro.started is not None)
    intro.started -= splash.SECONDS + 1
    assert wait_for(lambda: screen.last.tobytes() == splash.frame(1.0).tobytes())
    drawn = screen.frames
    time.sleep(0.15)
    assert screen.frames == drawn
    assert intro.stop() is not None and not intro._thread.is_alive()


def test_on_a_square_screen_the_intro_draws_what_the_square_menus_draw(tmp_path):
    screen = Screen()
    intro = splash.Intro(screen, 128)
    assert wait_for(lambda: screen.first is not None)
    intro.stop()
    assert screen.first.size == (128, 128)
    assert screen.first.tobytes() == splash.fit_square(splash.frame(0.0), 128).tobytes()


@pytest.mark.parametrize("flags", [[], ["--no-splash"]])
def test_r36max_launcher_enables_animation_unless_asked_to_skip(tmp_path, monkeypatch, flags):
    source = Path(__file__).resolve().parents[1] / "packaging/r36max/Quartermaster.sh"
    launcher = tmp_path / "Quartermaster.sh"
    shutil.copyfile(source, launcher)
    package = tmp_path / "quartermaster-r36max/quartermaster"
    package.mkdir(parents=True)
    (package / "__main__.py").touch()
    python = tmp_path / "python"
    python.write_text('#!/bin/sh\n[ "$2" = "-" ] || printf "%s\\n" "$@"\n')
    python.chmod(0o755)
    monkeypatch.setenv("QUARTERMASTER_PYTHON", str(python))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    subprocess.run(["sh", str(launcher), "-Pports", *flags], check=True)

    log = (tmp_path / "quartermaster-r36max/launch.log").read_text()
    assert log.splitlines() == ["-B", "-m", "quartermaster", "--display", "r36max", *flags]


def test_handheld_discards_the_input_that_started_it(tmp_path, monkeypatch):
    monkeypatch.setattr(Display, "profile", "r36max", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    app = make_app(tmp_path, splash=True)
    app.keyboard = Typed("ENTER")
    app.running = False

    app.run()

    assert app.keyboard.flushed == 1


def test_a_screen_that_cannot_be_drawn_on_ends_the_intro_quietly():
    class Broken:
        def show(self, image):
            raise OSError("gone")
    intro = splash.Intro(Broken())
    assert intro.stop() is None and not intro._thread.is_alive()


def test_an_animation_that_fails_goes_quietly_to_the_menu(tmp_path, monkeypatch):
    def broken(t):
        raise MemoryError()
    monkeypatch.setattr(splash, "frame", broken)
    app = make_app(tmp_path, splash=True)
    app.compose()
    app.step(0)
    assert isinstance(app.screen, screens.Home) and "problem" not in app.toast_text


def test_keys_pressed_while_the_app_loads_do_not_skip_the_animation(tmp_path):
    screen = Screen()
    intro = splash.Intro(screen)
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro)
    app._intro, app.keyboard = intro, Typed("ENTER")
    app.running = False
    app.run()
    assert app.keyboard.flushed == 1 and not intro._thread.is_alive()
    app = make_app(tmp_path / "after", splash=True)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Home)


def test_skipping_the_animation_stops_the_intro(tmp_path):
    intro = splash.Intro(Screen())
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Home) and not intro._thread.is_alive()


def test_the_animation_off_in_settings_stops_an_intro(tmp_path):
    intro = splash.Intro(Screen())
    from quartermaster.system import config
    from quartermaster.ui.app import App
    from quartermaster.ui.keys import ScriptedInput
    from tests.fakes import Boards, FIX, Gps
    cfg = config.load(tmp_path / "config.json")
    cfg["splash"] = False
    app = App(Display(), ScriptedInput(), Gps(FIX), cfg, root=tmp_path, hw=Boards(), intro=intro,
              accounts_path=tmp_path / "accounts.json", config_path=tmp_path / "config.json")
    assert isinstance(app.screen, screens.Home) and not intro._thread.is_alive()
    app.shutdown()


def test_the_ship_is_on_screen_before_the_rest_of_the_app_loads(tmp_path, monkeypatch):
    from quartermaster import __main__ as entry
    from quartermaster.system import config, faults
    from quartermaster.logbook import gnss, wigle
    from quartermaster.ui import app as app_module, keys
    screen, seen = Screen(), {}

    class Gps:
        def __init__(self, source, candidates=None, rails=None, power=True):
            pass

        def run(self, stopped):
            stopped.wait()

    class App:
        def __init__(self, *args, intro=None, **kwargs):
            seen["intro"], seen["shown"] = intro, screen.frames
            self.logs_dir = tmp_path

        def run(self):
            seen["started"] = seen["intro"] and seen["intro"].stop()

    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(display, "FramebufferDisplay", lambda: screen)
    monkeypatch.setattr(keys, "EvdevInput", Typed)
    monkeypatch.setattr(entry.signal, "signal", lambda *_: None)
    monkeypatch.setattr(gnss, "GPS", Gps)
    monkeypatch.setattr(app_module, "App", App)
    monkeypatch.setattr(app_module, "HardwareWatch", lambda **kwargs: None)
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS))
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(wigle, "prune_empty", lambda logs: None)
    monkeypatch.setattr(screen, "delay", 0.05)
    real = splash.Intro

    def intro(*args):
        made = real(*args)
        assert wait_for(lambda: screen.frames > 0)
        return made
    monkeypatch.setattr(splash, "Intro", intro)
    assert entry.main([]) == 0
    assert seen["shown"] > 0 and seen["started"] is not None and not seen["intro"]._thread.is_alive()
    seen.clear()
    assert entry.main(["--no-splash"]) == 0
    assert seen["intro"] is None
