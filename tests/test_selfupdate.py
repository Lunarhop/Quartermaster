import os

from quartermaster.system import selfupdate
from quartermaster.system.selfupdate import CHECK_EVERY, SETTLE, Watch


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def install(path, version, mtime):
    tmp = path.with_name(path.name + ".dpkg-new")
    tmp.write_text('"""Quartermaster."""\n\n__version__ = "%s"\nAPP_NAME = "Quartermaster"\n' % version)
    os.utime(tmp, ns=(mtime, mtime))
    os.replace(tmp, path)


def wait(watch, clock, seconds):
    found, end = None, clock.now + seconds
    while clock.now < end and found is None:
        clock.now += CHECK_EVERY
        found = watch.ready()
    return found


def test_a_newer_install_is_found_once_it_has_settled(tmp_path):
    init, clock = tmp_path / "__init__.py", Clock()
    install(init, "1.4.15", 1)
    watch = Watch(init, "1.4.15", clock, enabled=True)
    assert wait(watch, clock, 60) is None
    install(init, "1.4.16", 2)
    clock.now += CHECK_EVERY
    assert watch.ready() is None
    clock.now += SETTLE - 1
    assert watch.ready() is None
    assert wait(watch, clock, SETTLE + CHECK_EVERY) == "1.4.16"
    assert watch.ready() == "1.4.16"


def test_files_still_changing_wait_until_they_stay_put(tmp_path):
    init, clock = tmp_path / "__init__.py", Clock()
    install(init, "1.4.15", 1)
    watch = Watch(init, "1.4.15", clock, enabled=True)
    for step in range(2, 8):
        install(init, "1.4.16", step)
        clock.now += CHECK_EVERY
        assert watch.ready() is None
    assert wait(watch, clock, SETTLE + 2 * CHECK_EVERY) == "1.4.16"


def test_the_same_version_written_again_or_a_missing_file_never_restarts(tmp_path):
    init, clock = tmp_path / "__init__.py", Clock()
    install(init, "1.4.15", 1)
    watch = Watch(init, "1.4.15", clock, enabled=True)
    install(init, "1.4.15", 2)
    assert wait(watch, clock, 60) is None
    init.unlink()
    assert wait(watch, clock, 60) is None
    init.write_text("not python")
    assert wait(watch, clock, 60) is None


def test_a_copy_outside_usr_is_never_watched(tmp_path):
    init, clock = tmp_path / "__init__.py", Clock()
    install(init, "1.4.15", 1)
    watch = Watch(init, "1.4.15", clock)
    install(init, "1.4.16", 2)
    assert wait(watch, clock, 60) is None
    assert selfupdate.installed("/usr/share/APPLaunch/apps/quartermaster/quartermaster/__init__.py")
    assert selfupdate.installed("/usr/lib/quartermaster/app/quartermaster/__init__.py")
    assert not selfupdate.installed(str(init))


def test_the_restarted_copy_hears_once_what_it_replaced(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "execv", lambda exe, args: calls.append((exe, args)))
    monkeypatch.setattr(os, "chdir", lambda path: calls.append(path))
    monkeypatch.delenv(selfupdate.NOTICE, raising=False)
    selfupdate.restart(["--no-splash"])
    assert calls[0] == os.path.dirname(os.path.dirname(os.path.dirname(selfupdate.__file__)))
    assert calls[1][1][1:] == ["-m", "quartermaster", "--no-splash"]
    assert selfupdate.updated_from() == selfupdate.__version__
    assert selfupdate.updated_from() is None
