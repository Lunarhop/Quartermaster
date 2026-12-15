"""Disk failures cannot masquerade as successful checkpoints or discard recovery evidence."""

import errno
import json
import os
import stat
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb
from quartermaster.logbook import recovery, wigle
from quartermaster.lora import mesh
from quartermaster.modes import engine
from quartermaster.online import uploads
from tests.fakes import plane
from tests.test_core import NOW
from tests.test_engine import closest_and_furthest, hear, long_drive, summary_of
from tests.test_lora import heard_store
from tests.test_ui import make_app


@pytest.fixture(params=["aircraft", "mesh"])
def journal_case(request, tmp_path):
    kind = request.param
    module = adsb if kind == "aircraft" else mesh
    store = adsb.Sky() if kind == "aircraft" else heard_store()
    if kind == "aircraft":
        store.update({"aircraft": [plane("a1b2c3", 25.1, -77.3)]}, NOW)
    target = tmp_path / ("quartermaster_20261118-110640.%s.json.gz" % kind)
    journal = module.journal_path(target)
    module.save_journal(journal, store, target.name, NOW)
    return SimpleNamespace(module=module, store=store, target=target, journal=journal, root=tmp_path,
                           kind=kind, key="aircraft" if kind == "aircraft" else "nodes")


def test_complete_temporary_journal_recovers_when_primary_missing(journal_case):
    case = journal_case
    tmp = case.journal.with_name(case.journal.name + ".tmp")
    case.journal.rename(tmp)
    assert case.module.recover(case.root) == [case.target]
    assert case.module.load(case.target)[case.key] and not tmp.exists()
    assert case.module.recover(case.root) == []


def test_startup_recovers_an_orphan_temporary_companion_before_uploads(journal_case, monkeypatch):
    case = journal_case
    app = make_app(case.root / "app")
    target = app.logs_dir / case.target.name
    tmp = app.logs_dir / (case.journal.name + ".tmp")
    tmp.write_bytes(case.journal.read_bytes())
    started = []

    def start_uploads():
        assert case.module.load(target)[case.key] and not tmp.exists()
        started.append(True)

    monkeypatch.setattr(app.uploader, "start", start_uploads)
    assert engine.leftovers(app.logs_dir)
    app.finish_last()
    assert started == [True] and not engine.leftovers(app.logs_dir)


def test_damaged_primary_is_retained_and_complete_temporary_journal_recovers(journal_case):
    case = journal_case
    tmp = case.journal.with_name(case.journal.name + ".tmp")
    tmp.write_bytes(case.journal.read_bytes())
    damaged = b'{"interrupted":'
    case.journal.write_bytes(damaged)
    assert case.module.recover(case.root) == [case.target]
    assert [p.read_bytes() for p in (case.root / ".recovery").iterdir()] == [damaged]
    assert uploads.log_paths(case.root) == [case.target]


def test_existing_final_file_is_never_overwritten_and_journal_is_preserved(journal_case):
    case = journal_case
    before = case.journal.read_bytes()
    case.target.write_bytes(b"existing user file")
    assert case.module.recover(case.root) == []
    assert case.target.read_bytes() == b"existing user file"
    assert [p.read_bytes() for p in (case.root / ".recovery").iterdir()] == [before]


@pytest.mark.parametrize("data", [None, [], True, {"now": 1, "aircraft": [], "nodes": {}},
                                 {"now": float("nan"), "aircraft": [], "nodes": []}])
def test_invalid_journal_shapes_never_disappear(journal_case, data):
    case = journal_case
    # A shape valid for one family is deliberately made invalid for both.
    if isinstance(data, dict) and data.get("now") == 1:
        data = dict(data, **{case.key: {}})
    raw = json.dumps(data).encode()
    case.journal.write_bytes(raw)
    assert case.module.recover(case.root) == []
    assert [p.read_bytes() for p in (case.root / ".recovery").iterdir()] == [raw]


def test_failed_recovery_write_keeps_journal_for_retry(journal_case, monkeypatch):
    case = journal_case
    before = case.journal.read_bytes()
    with monkeypatch.context() as patch:
        def full(*args):
            raise OSError(errno.ENOSPC, "full")
        patch.setattr(case.module, "write", full)
        assert case.module.recover(case.root) == []
    assert case.journal.read_bytes() == before and not case.target.exists()
    assert case.module.recover(case.root) == [case.target]


def test_symlink_recovery_directory_is_not_followed(journal_case, tmp_path):
    case = journal_case
    outside = tmp_path / "outside"
    outside.mkdir()
    (case.root / ".recovery").symlink_to(outside, target_is_directory=True)
    case.journal.write_bytes(b"broken")
    assert case.module.recover(case.root) == []
    assert case.journal.read_bytes() == b"broken" and list(outside.iterdir()) == []


def test_existing_shared_recovery_directory_does_not_receive_private_logs(journal_case):
    case = journal_case
    folder = case.root / ".recovery"
    folder.mkdir()
    folder.chmod(0o755)
    case.journal.write_bytes(b"private interrupted data")
    assert case.module.recover(case.root) == []
    assert case.journal.read_bytes() == b"private interrupted data" and list(folder.iterdir()) == []


def test_valid_subset_recovers_but_original_partial_journal_is_retained(journal_case):
    case = journal_case
    data = json.loads(case.journal.read_text())
    data[case.key].append([])
    before = json.dumps(data).encode()
    case.journal.write_bytes(before)
    assert case.module.recover(case.root) == [case.target]
    assert len(case.module.load(case.target)[case.key]) == len(case.store)
    assert [p.read_bytes() for p in (case.root / ".recovery").iterdir()] == [before]


def test_recovery_preserves_each_attempt_under_a_distinct_name(tmp_path):
    path = tmp_path / "interrupted"
    path.write_bytes(b"first")
    one = recovery.preserve(path, "damaged")
    path.write_bytes(b"second")
    two = recovery.preserve(path, "damaged")
    assert one != two and one.read_bytes() == b"first" and two.read_bytes() == b"second"
    assert stat.S_IMODE(one.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("number", [errno.EIO, errno.EROFS, errno.ENOSPC])
def test_directory_flush_errors_leave_radio_journal_dirty_and_retryable(journal_case, monkeypatch, number):
    case = journal_case
    case.store.changed = True
    real = os.fsync
    with monkeypatch.context() as patch:
        def fail_directory(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(number, "directory flush failed")
            return real(fd)
        patch.setattr(os, "fsync", fail_directory)
        with pytest.raises(OSError):
            case.module.save_journal(case.journal, case.store, case.target.name, NOW)
        assert case.store.changed and case.journal.exists()
    case.module.save_journal(case.journal, case.store, case.target.name, NOW)
    assert not case.store.changed


@pytest.mark.parametrize("number", [errno.EINVAL, errno.ENOTSUP])
def test_unsupported_directory_flush_remains_compatible(tmp_path, monkeypatch, number):
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(number, "unsupported")))
    wigle.sync_folder(tmp_path)


def test_failed_main_checkpoint_reports_failure_then_recovers(tmp_path, monkeypatch):
    drive, clock = closest_and_furthest(tmp_path)
    hear(drive, clock, -70)
    with monkeypatch.context() as patch:
        patch.setattr(engine, "_settle", lambda path: (_ for _ in ()).throw(OSError(errno.EIO, "flush failed")))
        assert drive.checkpoint() is False
        assert drive.write_fault == "failed" and "log folder" in drive.error
    assert drive.checkpoint() is True and not drive.error
    assert drive.failed  # Keep the failed-write history in the final drive result.
    drive.stop()


def test_failed_final_summary_retains_earlier_fragments_for_retry(tmp_path, monkeypatch):
    drive, aside = long_drive(tmp_path, monkeypatch)
    before = aside.read_bytes()
    real = engine.os.replace
    with monkeypatch.context() as patch:
        def fail_summary(source, target):
            if str(target).endswith(".summary.csv"):
                raise OSError(errno.ENOSPC, "full")
            return real(source, target)
        patch.setattr(engine.os, "replace", fail_summary)
        assert drive._write_summary() is False
        assert aside.read_bytes() == before and drive.write_fault == "full"
    assert drive._write_summary(final=False) is True and aside.exists()
    assert len(summary_of(drive.log_path)) == 30
    drive.stop()
    assert not aside.exists() and len(summary_of(drive.log_path)) == 30


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
def test_periodic_radio_storage_error_reaches_the_drive_warning(tmp_path, kind):
    drive, _ = closest_and_furthest(tmp_path)
    side = SimpleNamespace(write_error=OSError(errno.EROFS, "read-only"))
    setattr(drive, kind, side)
    drive._sync()
    assert drive.write_fault == "readonly" and kind + " log" in drive.failed
    setattr(drive, kind, None)
    drive.stop()
