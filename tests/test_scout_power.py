"""Shared Scout supply lifetime using temporary files; no GPIO or serial I/O."""

from pathlib import Path
import threading

import pytest

from quartermaster.logbook.gnss import GPS
from quartermaster.system.power import Rails


@pytest.fixture
def supply(tmp_path):
    path = tmp_path / "top-power"
    path.write_text("0")
    return path


def test_scout_retains_gps_enabled_supply_until_its_own_disconnect(supply):
    rails = Rails([supply], keep=lambda _: False)
    gps = GPS(rails=rails)
    scout = object()
    assert rails.on("gps") and supply.read_text() == "1"
    assert rails.retain_on(scout, [supply])
    # USB GPS adoption calls this same release; the Scout still needs ext5V.
    gps.unpower()
    assert supply.read_text() == "1"
    rails.restore(scout)
    assert supply.read_text() == "0"
    assert not rails._users and not rails._original


def test_connect_failure_releases_only_scout_claim_leaving_gps_powered(supply):
    rails = Rails([supply], keep=lambda _: False)
    assert rails.on("gps")
    scout = object()
    assert rails.retain_on(scout, [supply])
    rails.restore(scout)
    rails.restore(scout)  # once-only connector cleanup remains safe if repeated
    assert supply.read_text() == "1" and rails._users[supply] == {"gps"}
    rails.restore("gps")
    assert supply.read_text() == "0"


@pytest.mark.parametrize("original", ["1", "255"])
def test_originally_on_supply_is_never_written_by_retain_or_release(supply, monkeypatch, original):
    supply.write_text(original)
    rails = Rails([supply], keep=lambda _: False)
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: pytest.fail("Passive ownership cannot write power"))
    assert rails.retain_on("scout", [supply])
    rails.restore("gps")
    assert supply.read_text() == original
    rails.restore("scout")
    rails.restore_all()
    assert supply.read_text() == original and not rails._users and not rails._original


@pytest.mark.parametrize("value", ["0", "", "-1", "not available"])
def test_off_or_invalid_supply_refuses_without_writing_or_registering(supply, monkeypatch, value):
    supply.write_text(value)
    rails = Rails([supply], keep=lambda _: False)
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: pytest.fail("Must not enable a refused supply"))
    assert not rails.retain_on("scout", [supply])
    rails.restore("scout")
    assert supply.read_text() == value and not rails._users and not rails._original


def test_missing_supply_is_not_created_or_claimed(tmp_path):
    missing = tmp_path / "absent"
    rails = Rails([missing])
    assert not rails.retain_on("scout", [missing])
    assert not missing.exists() and not rails._users


@pytest.mark.parametrize("error", [OSError("read failed"), TypeError("temporary sysfs failure")])
def test_unreadable_supply_refuses_without_claiming(supply, monkeypatch, error):
    rails = Rails([supply])
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(Path, "read_text", fail)
    assert not rails.retain_on("scout", [supply])
    assert not rails._users and not rails._original


def test_multiple_supplies_are_retained_atomically(supply, tmp_path):
    grove = tmp_path / "grove-power"
    grove.write_text("0")
    rails = Rails([supply, grove], keep=lambda _: False)
    assert rails.on("gps", [supply])
    assert not rails.retain_on("scout")  # Grove is off: no partial Scout claim.
    assert rails._users == {supply: {"gps"}}
    rails.restore("gps")
    assert supply.read_text() == grove.read_text() == "0"


def test_all_cleanup_restores_owned_off_state_and_preserves_external_on_state(supply, tmp_path):
    external = tmp_path / "external-on"
    external.write_text("255")
    rails = Rails([supply, external], keep=lambda _: False)
    assert rails.on("gps", [supply])
    assert rails.retain_on("scout", [supply, external])
    rails.restore_all()
    assert supply.read_text() == "0" and external.read_text() == "255"
    assert not rails._users and not rails._original


def test_retain_is_idempotent_and_does_not_delay_final_cleanup(supply):
    rails = Rails([supply], keep=lambda _: False)
    assert rails.on("gps")
    assert rails.retain_on("scout", [supply, supply])
    assert rails.retain_on("scout", [supply])
    rails.restore("gps")
    rails.restore("scout")
    assert supply.read_text() == "0" and not rails._users


def test_external_power_off_is_not_reenabled_by_passive_release(supply):
    supply.write_text("255")
    rails = Rails([supply], keep=lambda _: False)
    assert rails.retain_on("scout", [supply])
    supply.write_text("0")  # An external deliberate power action wins.
    rails.restore("scout")
    assert supply.read_text() == "0"


def test_existing_passive_claim_survives_later_normal_power_enable(supply):
    supply.write_text("1")
    rails = Rails([supply], keep=lambda _: False)
    assert rails.retain_on("scout", [supply])
    supply.write_text("0")
    assert rails.on("gps")  # Existing GPS policy, not retain_on(), enables it.
    rails.restore("gps")
    assert supply.read_text() == "1"
    rails.restore("scout")
    assert supply.read_text() == "0"


def test_existing_usb_keep_policy_is_preserved(supply):
    rails = Rails([supply], keep=lambda _: True)
    assert rails.on("gps") and rails.retain_on("scout", [supply])
    rails.restore("gps")
    rails.restore("scout")
    assert supply.read_text() == "1" and not rails._original and not rails._users


def test_retain_and_gps_release_share_one_lock(supply, monkeypatch):
    rails = Rails([supply], keep=lambda _: False)
    assert rails.on("gps")
    entered, proceed, release_started = threading.Event(), threading.Event(), threading.Event()
    real_read = Path.read_text
    results = []
    def read(path, *args, **kwargs):
        if path == supply and threading.current_thread().name == "retain-scout":
            entered.set()
            assert proceed.wait(2)
        return real_read(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", read)
    retain = threading.Thread(target=lambda: results.append(rails.retain_on("scout", [supply])), name="retain-scout")
    def release():
        release_started.set()
        rails.restore("gps")
    release_thread = threading.Thread(target=release, name="release-gps")
    retain.start()
    try:
        assert entered.wait(2)
        release_thread.start()
        assert release_started.wait(2)
    finally:
        proceed.set()
        retain.join(2)
        if release_thread.ident is not None:
            release_thread.join(2)
    assert not retain.is_alive() and not release_thread.is_alive()
    assert results == [True] and supply.read_text() == "1"
    rails.restore("scout")
    assert supply.read_text() == "0"


def test_release_first_makes_late_retain_refuse_without_reenable(supply):
    rails = Rails([supply], keep=lambda _: False)
    assert rails.on("gps")
    rails.restore("gps")
    assert not rails.retain_on("scout", [supply])
    assert supply.read_text() == "0" and not rails._users


def test_empty_request_and_reserved_cleanup_owner_are_refused(supply):
    supply.write_text("1")
    rails = Rails([supply])
    assert not rails.retain_on(None, [supply])
    assert not rails.retain_on("scout", [])
    assert not rails._users
