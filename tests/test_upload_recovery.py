"""Damaged upload history and manual queued-job follow-up, without radios or network calls."""

import errno
import json
import os
from pathlib import Path

import pytest

from quartermaster.online import accounts, uploads


FIRST = "quartermaster_20261118-110640.wigle.csv"
SECOND = "quartermaster_20261118-120640.wigle.csv"
THIRD = "quartermaster_20261118-130640.wigle.csv"


def make_uploader(root, sender=None, cfg=None, names=(FIRST, SECOND)):
    folder = root / "logs"
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_text("synthetic saved recording\n")
    key_path = root / "accounts.json"
    accounts.save({"wdgwars_key": "f" * 64}, key_path)
    up = uploads.Uploader(root, cfg if cfg is not None else {"auto_upload": False}, accounts_path=key_path,
                          sender=sender or (lambda *args, **kwargs: uploads.Outcome(uploads.DONE)))
    up._has_rows = lambda path: True
    return up


def loop_passes(up, passes, before=None):
    """Drive the real scheduler deterministically without a thread or real delays."""
    delays = []

    class Wake:
        def wait(self, delay):
            delays.append(delay)
            if len(delays) > passes:
                up._stop.set()
            elif before:
                before(len(delays))

        def set(self):
            pass

        def clear(self):
            pass

    up._wake = Wake()
    up._stop.clear()
    up._loop()
    return delays[:-1]


@pytest.mark.parametrize("broken", [None, [], "damaged", 4, True])
def test_damaged_file_history_is_held_without_losing_other_receipts(tmp_path, broken):
    receipt = {"state": uploads.DONE, "detail": "Confirmed", "ref": "receipt-1", "tries": 1, "time": 1}
    original = json.dumps({FIRST: broken, SECOND: {"wdgwars": receipt}}).encode()
    path = tmp_path / "uploads.json"
    path.write_bytes(original)
    calls = []
    up = make_uploader(tmp_path, lambda *args, **kwargs: calls.append(args) or uploads.Outcome(uploads.DONE))
    assert up.ledger.entry(SECOND, "wdgwars") == receipt
    assert up.ledger.entry(FIRST, "wdgwars")["review"] is True
    assert up.run_pass() is False and calls == []
    backups = list(tmp_path.glob(".uploads.json.recovery-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    if os.name != "nt":
        assert backups[0].stat().st_mode & 0o777 == 0o600
    restored = uploads.Ledger(path)
    assert not restored.unsaved and restored.entry(SECOND, "wdgwars") == receipt
    restored.reopen()  # A global retry must not resend the archive with damaged history.
    assert restored.entry(FIRST, "wdgwars")["review"] is True
    restored.reopen(FIRST)  # A deliberate retry of this file is possible after checking the site.
    assert restored.entry(FIRST, "wdgwars") == {}


@pytest.mark.parametrize("broken", [None, [], "damaged", 4, True])
def test_damaged_service_receipt_does_not_hide_valid_other_sites(tmp_path, broken):
    path = tmp_path / "uploads.json"
    receipt = {"state": uploads.DUPLICATE, "ref": "old", "detail": "Already received"}
    path.write_text(json.dumps({FIRST: {"wigle": receipt, "wdgwars": broken}}))
    ledger = uploads.Ledger(path)
    assert ledger.entry(FIRST, "wigle") == receipt
    assert ledger.entry(FIRST, "wdgwars")["review"] is True
    assert ledger.record(SECOND, "wdgwars", uploads.Outcome(uploads.DONE), 10)
    assert uploads.Ledger(path).entry(FIRST, "wigle") == receipt
    ledger.reopen()
    assert ledger.state(FIRST, "wdgwars") == uploads.REJECTED


@pytest.mark.parametrize("counter", [None, [], {}, "broken", True, -1, 2.5])
def test_attempt_counters_recover_without_invalidating_success_or_pending_job(tmp_path, counter):
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({FIRST: {"wdgwars": {"state": uploads.DONE, "tries": counter}},
                               SECOND: {"wdgwars": {"state": uploads.RETRY, "job": 7, "tries": counter}}}))
    ledger = uploads.Ledger(path)
    assert ledger.state(FIRST, "wdgwars") == uploads.DONE
    assert ledger.entry(SECOND, "wdgwars")["job"] == 7
    assert ledger.record(SECOND, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), 10)
    assert ledger.entry(SECOND, "wdgwars")["tries"] == 1
    assert ledger.entry(SECOND, "wdgwars")["job"] == 7


@pytest.mark.parametrize("fields", [
    {"sent": "broken"}, {"sent": []}, {"sent": True}, {"sent": -1},
    {"sent": 1, "counts": []}, {"sent": 1, "counts": {"new": "broken"}},
    {"job": []}, {"job": "7"}, {"job": True}, {"job": 0}, {"state": []},
])
def test_unsafe_progress_is_held_instead_of_resetting_and_reposting(tmp_path, fields):
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({FIRST: {"wdgwars": dict({"state": uploads.RETRY}, **fields)}}))
    calls = []
    up = make_uploader(tmp_path, lambda *args, **kwargs: calls.append(args), names=(FIRST,))
    assert up.run_pass() is False and calls == []
    entry = uploads.Ledger(path).entry(FIRST, "wdgwars")
    assert entry["state"] == uploads.REJECTED and entry["review"] is True


@pytest.mark.parametrize("job", [[], "bad", "7", True, 0, -1])
def test_targeted_retry_clears_an_invalid_job_only_after_review(tmp_path, job):
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({FIRST: {"wdgwars": {"state": uploads.RETRY, "job": job}}}))
    ledger = uploads.Ledger(path)
    assert ledger.entry(FIRST, "wdgwars")["review"] is True
    ledger.reopen()
    assert ledger.entry(FIRST, "wdgwars")["job"] == job
    ledger.reopen(FIRST)
    assert ledger.entry(FIRST, "wdgwars") == {}
    assert uploads.Ledger(path).entry(FIRST, "wdgwars") == {}


def test_targeted_retry_keeps_a_valid_job_when_only_its_state_needed_review(tmp_path):
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({FIRST: {"wdgwars": {"state": [], "job": 7}}}))
    ledger = uploads.Ledger(path)
    ledger.reopen(FIRST)
    assert ledger.entry(FIRST, "wdgwars")["job"] == 7
    assert ledger.state(FIRST, "wdgwars") == uploads.RETRY


@pytest.mark.parametrize("original", [b"[", b"[]", b"null", b'"broken"', b"\xff", b""])
def test_unreadable_history_holds_existing_files_but_new_files_can_upload(tmp_path, original):
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw: calls.append(path.name) or
                       uploads.Outcome(uploads.DONE))
    path = tmp_path / "uploads.json"
    path.write_bytes(original)
    up.ledger = uploads.Ledger(path)
    (up.logs_dir / THIRD).write_text("new synthetic recording")
    assert up.run_pass() is False and calls == [THIRD]
    assert up.ledger.state(FIRST, "wdgwars") == uploads.REJECTED
    assert up.ledger.state(SECOND, "wdgwars") == uploads.REJECTED
    assert list(tmp_path.glob(".uploads.json.recovery-*"))[0].read_bytes() == original


def test_original_history_must_be_preserved_before_any_repair_or_upload(tmp_path, monkeypatch):
    calls = []
    up = make_uploader(tmp_path, lambda *a, **kw: calls.append(a) or uploads.Outcome(uploads.DONE))
    original = json.dumps({FIRST: None}).encode()
    up.ledger.path.write_bytes(original)
    up.ledger = uploads.Ledger(up.ledger.path)
    real_open = os.open

    def full(path, *args, **kwargs):
        if ".recovery-" in str(path):
            raise OSError(errno.ENOSPC, "storage full")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(uploads.os, "open", full)
        assert up.run_pass() is True and calls == []
        assert up.ledger.path.read_bytes() == original
    assert up.run_pass() is False and len(calls) == 1
    assert list(tmp_path.glob(".uploads.json.recovery-*"))[0].read_bytes() == original


def test_failed_read_does_not_overwrite_or_resend_until_history_is_readable(tmp_path, monkeypatch):
    up = make_uploader(tmp_path, names=(FIRST,))
    original = json.dumps({FIRST: {"wdgwars": {"state": uploads.DONE}}}).encode()
    up.ledger.path.write_bytes(original)
    read = Path.read_bytes

    def blocked(path):
        if path == up.ledger.path:
            raise PermissionError("upload history unavailable")
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", blocked)
        up.ledger = uploads.Ledger(up.ledger.path)
        assert up.run_pass() is True
    assert up.run_pass() is False
    assert up.ledger.state(FIRST, "wdgwars") == uploads.DONE and up.ledger.path.read_bytes() == original


def test_repair_keeps_confirmed_mesh_progress_and_valid_rejection_reasons(tmp_path):
    name = "quartermaster_20261118-110640.mesh.json.gz"
    counts = dict(new=1, seen=0, merged=0, refused=1, skipped=0, reasons={"bad_position": 1, "broken": []})
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({name: {"wdgwars": dict(state=uploads.RETRY, sent=2, counts=counts)}, FIRST: []}))
    ledger = uploads.Ledger(path)
    entry = ledger.entry(name, "wdgwars")
    assert entry["state"] == uploads.RETRY and entry["sent"] == 2
    assert entry["counts"] == dict(counts, reasons={"bad_position": 1})
    assert ledger.save()
    assert uploads.Ledger(path).entry(name, "wdgwars") == entry


def test_manual_upload_follows_accepted_job_without_sending_later_files(tmp_path):
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append((service, path.name, kwargs.get("job")))
        if len(calls) < 3:
            return uploads.Outcome(uploads.RETRY, "Queued / processing", job=7)
        return uploads.Outcome(uploads.DONE, "Finished processing")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    delays = loop_passes(up, 5)
    assert calls == [("wdgwars", FIRST, None), ("wdgwars", FIRST, 7), ("wdgwars", FIRST, 7)]
    assert delays[1:3] == list(uploads.JOB_POLL_BACKOFF[:2])
    assert up.ledger.state(FIRST, "wdgwars") == uploads.DONE
    assert up.ledger.entry(SECOND, "wdgwars") == {} and up.status()["next_try"] is None


def test_manual_pending_job_resumes_after_restart_without_new_upload_permission(tmp_path):
    up = make_uploader(tmp_path)
    up.ledger.record(FIRST, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), 1)
    calls = []
    restarted = make_uploader(tmp_path, lambda service, path, *a, **kw: calls.append((path.name, kw.get("job"))) or
                              uploads.Outcome(uploads.DONE))
    loop_passes(restarted, 3)
    assert calls == [(FIRST, 7)]
    assert restarted.ledger.entry(SECOND, "wdgwars") == {}


def test_automatic_checks_of_manual_job_are_bounded_and_one_press_resumes_the_same_job(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "JOB_POLL_LIMIT", 3)
    calls = []

    def queued(service, path, *args, **kwargs):
        calls.append(kwargs.get("job"))
        return uploads.Outcome(uploads.RETRY, "Still processing", job=7)

    up = make_uploader(tmp_path, queued, names=(FIRST,))
    up.kick(manual=True)
    loop_passes(up, 7)
    assert calls == [None, 7, 7, 7]
    assert up.ledger.entry(FIRST, "wdgwars")["job"] == 7 and up.status()["next_try"] is None
    assert "Press Upload" in up.last["wdgwars"][1]
    up.kick(manual=True)
    loop_passes(up, 1)
    assert calls == [None, 7, 7, 7, 7]


def test_turning_auto_off_keeps_polling_accepted_work_and_manual_offline_attempt_is_not_repeated(tmp_path):
    cfg, calls = {"auto_upload": True}, []

    def sender(service, path, *args, **kwargs):
        calls.append((path.name, kwargs.get("job")))
        return uploads.Outcome(uploads.DONE) if kwargs.get("job") else uploads.Outcome(uploads.RETRY, job=7)

    up = make_uploader(tmp_path, sender, cfg)
    loop_passes(up, 4, before=lambda step: cfg.update(auto_upload=False) if step == 2 else None)
    assert calls == [(FIRST, None), (FIRST, 7)]
    up.sender = lambda service, path, *a, **kw: calls.append((path.name, kw.get("job"))) or \
        uploads.Outcome(uploads.RETRY, "No internet")
    up.kick(manual=True)
    loop_passes(up, 4)
    assert calls == [(FIRST, None), (FIRST, 7), (SECOND, None)]


def test_pending_auth_failure_waits_for_key_repair_without_posting_other_files(tmp_path):
    up = make_uploader(tmp_path)
    up.ledger.record(FIRST, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), 1)
    calls = []

    def sender(service, path, saved, *args, **kwargs):
        calls.append((path.name, kwargs.get("job"), saved["wdgwars_key"]))
        return uploads.Outcome(uploads.AUTH, "Key refused", job=7) if len(calls) == 1 else uploads.Outcome(uploads.DONE)

    up.sender = sender
    loop_passes(up, 3)
    assert len(calls) == 1 and up.ledger.entry(FIRST, "wdgwars")["job"] == 7
    accounts.save({"wdgwars_key": "a" * 64}, up.accounts_path)
    loop_passes(up, 3)
    assert calls == [(FIRST, 7, "f" * 64), (FIRST, 7, "a" * 64)]


def test_stopping_the_worker_does_not_drop_pending_job_or_start_a_request(tmp_path):
    calls = []
    up = make_uploader(tmp_path, lambda *a, **kw: calls.append(a))
    up.ledger.record(FIRST, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), 1)
    loop_passes(up, 0)
    assert not calls and uploads.Ledger(up.ledger.path).entry(FIRST, "wdgwars")["job"] == 7
