"""Delivery requires an application receipt, including every aircraft batch."""

import json
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.online import uploads
from tests.test_uploads import KEYS, make_aircraft, make_log


@pytest.mark.parametrize("answer,state", [
    ({}, uploads.RETRY), ({"item_count": None}, uploads.RETRY),
    ({"item_count": True}, uploads.RETRY), ({"item_count": "2"}, uploads.RETRY),
    ({"item_count": -1}, uploads.RETRY), ({"item_count": 0}, uploads.REJECTED),
    ({"error": "unsupported format", "item_count": 2}, uploads.REJECTED),
    ({"success": False, "duplicate": True}, uploads.REJECTED),
    ({"ok": False}, uploads.REJECTED), ({"duplicate": True}, uploads.DUPLICATE),
    ({"item_count": 2}, uploads.DONE),
])
@pytest.mark.parametrize("aircraft", [False, True])
def test_wardrift_requires_a_valid_receipt(tmp_path, monkeypatch, answer, state, aircraft):
    path = make_aircraft(tmp_path, time.time()) if aircraft else make_log(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    outcome = uploads.upload("wardrift", path, KEYS)
    assert outcome.state == state
    assert path.read_bytes() == before
    if state in (uploads.RETRY, uploads.REJECTED):
        assert "has it" not in outcome.detail


def test_aircraft_html_success_is_not_delivery(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time())
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, b"<html>service unavailable</html>"))
    assert uploads.upload("wardrift", path, KEYS).state == uploads.RETRY


def test_later_aircraft_batch_failure_does_not_settle_whole_file(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time(), count=5)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    replies = iter([{"item_count": 2}, {}])
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(next(replies)).encode()))
    result = uploads.upload("wardrift", path, KEYS)
    assert result.state == uploads.RETRY and "Part 2" in result.detail
    assert path.exists()
    # A retry may receive duplicate receipts for earlier batches; all batches must still confirm.
    replies = iter([{"duplicate": True}, {"item_count": 2}, {"item_count": 1}])
    result = uploads.upload("wardrift", path, KEYS)
    assert result.state == uploads.DONE and "3 aircraft" in result.detail


@pytest.mark.parametrize("failure,state", [(503, uploads.RETRY), (401, uploads.AUTH), (400, uploads.REJECTED),
                                          (TimeoutError(), uploads.RETRY)])
def test_later_http_or_connection_failure_reports_the_partial_upload(tmp_path, monkeypatch, failure, state):
    path = make_aircraft(tmp_path, time.time(), count=5)
    before = path.read_bytes()
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    replies = iter([(200, b'{"item_count": 2}'), failure])
    def request(*args, **kwargs):
        answer = next(replies)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (answer, b'{}')
    monkeypatch.setattr(uploads, "_request", request)
    result = uploads.upload("wardrift", path, KEYS)
    assert result.state == state and "Part 2 not completed; earlier parts may be accepted" in result.detail
    assert path.read_bytes() == before
