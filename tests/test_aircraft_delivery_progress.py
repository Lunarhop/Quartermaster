"""Aircraft receipt totals survive interruption without repeating confirmed parts."""

import gzip
import json
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.online import accounts, uploads
from tests.test_uploads import KEYS, make_aircraft


@pytest.mark.parametrize("duplicate_first", [False, True])
def test_aircraft_resume_retains_accepted_count_and_duplicate_parts(tmp_path, monkeypatch, duplicate_first):
    path = make_aircraft(tmp_path / "logs", time.time(), count=5)
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({"wardrift_key": KEYS["wardrift_key"]}, key_path)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        records = json.loads(gzip.decompress(parts[0]))["aircraft"]
        requests.append([record["hex"] for record in records])
        if len(requests) == 2:
            return 200, b"{}"
        answer = {"duplicate": True} if len(requests) == 1 and duplicate_first else {"item_count": len(records)}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True
    entry = up.ledger.entry(path.name, "wardrift")
    assert entry["sent"] == 1 and entry["counts"] == {
        "accepted": 0 if duplicate_first else 2, "parts": 1, "duplicates": int(duplicate_first),
        "credited": 0, "credited_parts": 0}
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is False
    entry = up.ledger.entry(path.name, "wardrift")
    assert entry["state"] == uploads.DONE
    assert entry["detail"] == "Wardrift has it (%d aircraft)" % (3 if duplicate_first else 5)
    assert len(requests) == 4 and requests[1] == requests[2] and requests.count(requests[0]) == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize("duplicates", [False, True])
def test_completed_aircraft_checkpoint_recovers_total_without_resending(tmp_path, monkeypatch, duplicates):
    path = make_aircraft(tmp_path, time.time(), count=5)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    requests = []

    def request(method, url, headers, parts, **kwargs):
        count = len(json.loads(gzip.decompress(parts[0]))["aircraft"])
        requests.append(count)
        return 200, json.dumps({"duplicate": True} if duplicates else {"item_count": count}).encode()

    def progress(outcome):
        ledger.record(path.name, "wardrift", outcome, time.time())
        return outcome.sent < 3

    monkeypatch.setattr(uploads, "_request", request)
    result = uploads.upload("wardrift", path, KEYS, progress=progress)
    assert result.state == uploads.RETRY and result.sent == 3
    saved = uploads.Ledger(ledger.path).entry(path.name, "wardrift")
    result = uploads.upload("wardrift", path, KEYS, sent=saved["sent"], counts=saved["counts"])
    assert result.state == (uploads.DUPLICATE if duplicates else uploads.DONE)
    assert result.detail == ("Wardrift already had it" if duplicates else "Wardrift has it (5 aircraft)")
    assert requests == [2, 2, 1]


def test_legacy_aircraft_progress_does_not_invent_missing_totals(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time(), count=2)
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: pytest.fail("confirmed part was resent"))
    result = uploads.upload("wardrift", path, KEYS, sent=1)
    assert result.state == uploads.DONE and "acceptance count unavailable" in result.detail
