"""Signed aircraft batches keep service receipts and the original capture separately."""

import base64
import json
import time

import pytest

from quartermaster.online import accounts, uploads
from tests.test_uploads import KEYS, make_aircraft


def body_records(parts):
    return json.loads(base64.b64decode(json.loads(parts[0])["data"]))["aircraft"]


@pytest.mark.parametrize("failure", [b"{}", TimeoutError(), 401, 503])
def test_signed_aircraft_resumes_after_confirmed_batch(tmp_path, monkeypatch, failure):
    path = make_aircraft(tmp_path / "logs", time.time(), count=5)
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    monkeypatch.setattr(uploads, "WDGWARS_AIRCRAFT_BATCH", 2)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        records = body_records(parts)
        requests.append([record["icao"] for record in records])
        assert method == "POST" and url.endswith("/api/upload")
        if len(requests) == 2:
            if isinstance(failure, Exception):
                raise failure
            return (200, failure) if isinstance(failure, bytes) else (failure, b"{}")
        return 200, json.dumps({"ok": True, "aircraft_imported": len(records)}).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is (failure != 401)
    entry = up.ledger.entry(path.name, "wdgwars")
    assert entry["sent"] == 2 and entry["counts"]["new"] == 2
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is False
    assert up.ledger.entry(path.name, "wdgwars")["detail"] == "WDGWars confirmed 5 new, 0 already-seen aircraft"
    assert requests[1] == requests[2] and requests.count(requests[0]) == 1 and len(requests) == 4
    assert path.read_bytes() == before


@pytest.mark.parametrize("answer,state", [
    ({"ok": True, "aircraft_imported": 0}, uploads.REJECTED),
    ({"ok": True, "aircraft_imported": 0, "aircraft_already_seen": 2}, uploads.DUPLICATE),
    ({"ok": True, "aircraft_imported": 1, "aircraft_already_seen": 1}, uploads.DONE),
    ({"ok": True, "aircraft_imported": 1}, uploads.REJECTED),
    ({"ok": True}, uploads.RETRY), ({"ok": True, "aircraft_imported": True}, uploads.RETRY),
    ({"ok": True, "aircraft_imported": -1}, uploads.RETRY),
    ({"ok": True, "aircraft_imported": 3}, uploads.RETRY),
    ({"ok": True, "aircraft_imported": "2"}, uploads.RETRY),
    ({"ok": True, "aircraft_imported": 2, "aircraft_already_seen": 1}, uploads.RETRY),
    ({"ok": True, "aircraft_imported": 2, "error": "invalid records"}, uploads.REJECTED),
])
def test_signed_aircraft_requires_real_count_receipts(tmp_path, monkeypatch, answer, state):
    path = make_aircraft(tmp_path, time.time())
    before = path.read_bytes()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    outcome = uploads.upload("wdgwars", path, KEYS)
    assert outcome.state == state and path.read_bytes() == before
    if state == uploads.REJECTED and answer == {"ok": True, "aircraft_imported": 1}:
        assert "1 not confirmed" in outcome.detail


def test_queued_signed_batch_finishes_before_later_batches_are_sent(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path / "logs", time.time(), count=3)
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    monkeypatch.setattr(uploads, "WDGWARS_AIRCRAFT_BATCH", 2)
    requests = []

    def request(method, url, headers, parts=(), **kwargs):
        requests.append(method)
        if len(requests) == 1:
            assert len(body_records(parts)) == 2
            return 202, b'{"ok":true,"job_id":9}'
        if len(requests) == 2:
            return 200, b'{"ok":true,"status":"processing"}'
        if len(requests) == 3:
            assert url.endswith("/api/v2/upload-job/9")
            return 200, b'{"ok":true,"status":"done","result":{"aircraft_imported":2}}'
        assert len(body_records(parts)) == 1
        return 200, b'{"ok":true,"aircraft_imported":1}'

    monkeypatch.setattr(uploads, "_request", request)
    for expected in (True, True, False):
        up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
        assert up.run_pass() is expected
    assert requests == ["POST", "GET", "GET", "POST"]
    assert up.ledger.entry(path.name, "wdgwars")["detail"] == "WDGWars confirmed 3 new, 0 already-seen aircraft"


@pytest.mark.parametrize("duplicate", [False, True])
def test_signed_aircraft_recovers_final_checkpoint_without_resending(tmp_path, monkeypatch, duplicate):
    path = make_aircraft(tmp_path, time.time(), count=3)
    monkeypatch.setattr(uploads, "WDGWARS_AIRCRAFT_BATCH", 2)
    requests, saved = [], []

    def request(method, url, headers, parts, **kwargs):
        count = len(body_records(parts))
        requests.append(count)
        field = "aircraft_already_seen" if duplicate else "aircraft_imported"
        return 200, json.dumps({"ok": True, field: count}).encode()

    def progress(outcome):
        saved.append(outcome)
        return outcome.sent < 3

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wdgwars", path, KEYS, progress=progress)
    assert outcome.state == uploads.RETRY and outcome.sent == 3
    outcome = uploads.upload("wdgwars", path, KEYS, sent=saved[-1].sent, counts=saved[-1].counts)
    assert outcome.state == (uploads.DUPLICATE if duplicate else uploads.DONE) and requests == [2, 1]


@pytest.mark.parametrize("pending", [None, True, 0, -1, 3, 1001, "2", {}, []])
def test_invalid_saved_aircraft_batch_never_submits_or_polls(tmp_path, monkeypatch, pending):
    path = make_aircraft(tmp_path, time.time())
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: pytest.fail("invalid saved batch caused a request"))
    outcome = uploads.upload("wdgwars", path, KEYS, job=7,
                             counts={"new": 0, "seen": 0, "unconfirmed": 0, "pending": pending})
    assert outcome.state == uploads.RETRY and outcome.job == 7 and "invalid" in outcome.detail


@pytest.mark.parametrize("pending", [2, "2", True, [], None, -1])
def test_pending_aircraft_batch_without_its_job_never_resubmits(tmp_path, monkeypatch, pending):
    path = make_aircraft(tmp_path, time.time())
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: pytest.fail("missing job caused a new submission"))
    outcome = uploads.upload("wdgwars", path, KEYS,
                             counts={"new": 0, "seen": 0, "unconfirmed": 0, "pending": pending})
    assert outcome.state == uploads.RETRY and outcome.job is None and "invalid" in outcome.detail
