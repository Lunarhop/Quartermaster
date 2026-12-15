import ssl
import time

import pytest

from quartermaster.online import accounts, uploads
from quartermaster.ui import gfx
from quartermaster.ui.screens.uploads import headline
from tests.test_uploads import KEYS, make_log


@pytest.mark.parametrize("code,message", [(9, "certificate verification failed"),
                                          (10, "certificate verification failed"),
                                          (None, "certificate is not yet valid"),
                                          (None, "certificate has expired")])
def test_date_failure_is_retryable_for_uploads_and_key_checks(tmp_path, monkeypatch, code, message):
    attempts = []

    def request(method, url, *args, **kwargs):
        attempts.append((method, url))
        error = ssl.SSLCertVerificationError(message)
        if code is not None:
            error.verify_code = code
        raise error

    monkeypatch.setattr(uploads, "_request", request)
    path = make_log(tmp_path)
    before = path.read_bytes()
    for outcome in (uploads.test("wigle", KEYS), uploads.upload("wigle", path, KEYS)):
        assert outcome.state == uploads.RETRY
        assert outcome.detail == uploads.CERTIFICATE_DATE
        assert "site may need to renew" in outcome.detail
    assert [method for method, url in attempts] == ["GET", "POST"]
    assert all(url.startswith("https://api.wigle.net/") for method, url in attempts)
    assert path.read_bytes() == before


def test_untrusted_certificate_is_not_misdiagnosed_as_a_clock_error():
    def fail():
        error = ssl.SSLCertVerificationError("unable to get local issuer certificate")
        error.verify_code = 20
        raise error

    outcome = uploads._guarded(fail)
    assert outcome.state == uploads.RETRY
    assert outcome.detail == "Secure connection failed. Will try again"


@pytest.mark.parametrize("detail", [uploads.CERTIFICATE_DATE, "The clock is not set yet. Will try again"])
def test_date_warning_survives_restart_and_success_clears_it_without_losing_data(tmp_path, detail):
    path = make_log(tmp_path / "logs")
    key_path = tmp_path / "accounts.json"
    accounts.save({key: value for key, value in KEYS.items() if key.startswith("wigle_")}, key_path)
    before = (path.read_bytes(), key_path.read_bytes())
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    up.ledger.record(path.name, "wigle", uploads.Outcome(uploads.RETRY, detail), time.time())
    calls = []

    def accepted(service, file, saved, endpoints):
        calls.append((service, file))
        return uploads.Outcome(uploads.DONE, "WiGLE has it", "T-1")

    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path, sender=accepted)
    status = restarted.status()
    assert status["services"]["wigle"]["clock_check"]
    assert status["waiting"] == 1
    assert headline(status, time.time()) == ("Check date/time for secure uploads", gfx.AMBER)
    assert restarted.marks(path.name)["wigle"] == "waiting"
    assert not restarted.blocked
    assert restarted.run_pass() is False
    assert not restarted.status()["services"]["wigle"]["clock_check"]
    assert restarted.marks(path.name)["wigle"] == "done"
    assert restarted.run_pass() is False and calls == [("wigle", path)]
    assert (path.read_bytes(), key_path.read_bytes()) == before


def test_insecure_certificates_never_get_a_second_unverified_attempt(tmp_path, monkeypatch):
    contexts = []

    class Connection:
        def __init__(self, host, port, *, timeout, context):
            contexts.append(context)

        def putrequest(self, *args, **kwargs):
            raise ssl.SSLCertVerificationError("certificate has expired")

        def close(self):
            pass

    import http.client
    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    outcome = uploads.upload("wigle", make_log(tmp_path), KEYS)
    assert outcome.state == uploads.RETRY and len(contexts) == 1
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED and contexts[0].check_hostname
