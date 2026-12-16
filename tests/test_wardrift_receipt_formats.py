"""Wardrift's aircraft credits and signal acceptance are distinct receipt fields."""

import gzip
import json
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.online import uploads
from tests.test_uploads import KEYS, make_aircraft, make_log


@pytest.mark.parametrize("aircraft,answer,state,words", [
    (True, {"adsb_count": 2, "adsb_exp": 4}, uploads.DONE, "2 aircraft credited"),
    (True, {"adsb_count": 0}, uploads.DONE, "0 aircraft credited"),
    (True, {"adsb_count": True}, uploads.RETRY, "unconfirmed"),
    (True, {"adsb_count": -1}, uploads.RETRY, "unconfirmed"),
    (True, {"adsb_exp": 2, "adsb_currency": 3}, uploads.RETRY, "unconfirmed"),
    (True, {"adsb_count": 2, "error": "invalid aircraft"}, uploads.REJECTED, "invalid aircraft"),
    (True, {"item_count": None, "adsb_count": 2}, uploads.RETRY, "unconfirmed"),
    (False, {"accepted": 2, "awarded_exp": 3}, uploads.DONE, "2 signals"),
    (False, {"accepted": True}, uploads.DONE, "accepted the upload"),
    (False, {"accepted": 0}, uploads.REJECTED, "accepted no signals"),
    (False, {"accepted": "2"}, uploads.RETRY, "unconfirmed"),
    (False, {"accepted": -1}, uploads.RETRY, "unconfirmed"),
    (False, {"awarded_exp": 3}, uploads.RETRY, "unconfirmed"),
    (False, {"accepted": 2, "error": "invalid file"}, uploads.REJECTED, "invalid file"),
])
def test_signal_and_aircraft_receipt_variants(tmp_path, monkeypatch, aircraft, answer, state, words):
    path = make_aircraft(tmp_path, time.time()) if aircraft else make_log(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    outcome = uploads.upload("wardrift", path, KEYS)
    assert outcome.state == state and words in outcome.detail and path.read_bytes() == before


def test_credited_aircraft_totals_resume_after_interruption(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time(), count=5)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    calls = []

    def request(method, url, headers, parts, **kwargs):
        count = len(json.loads(gzip.decompress(parts[0]))["aircraft"])
        calls.append(count)
        return (200, b"{}") if len(calls) == 2 else (200, json.dumps({"adsb_count": count}).encode())

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wardrift", path, KEYS)
    assert outcome.state == uploads.RETRY and outcome.sent == 1 and outcome.counts["credited"] == 2
    outcome = uploads.upload("wardrift", path, KEYS, sent=outcome.sent, counts=outcome.counts)
    assert outcome.state == uploads.DONE and outcome.detail == "Wardrift confirmed upload (5 aircraft credited)"
    assert calls == [2, 2, 2, 1]
