import json
from pathlib import Path
import socket
import subprocess
import sys
import urllib.error

from quartermaster.online import updates_check
from quartermaster.online.updates_check import GITHUB, LATEST, OFFLINE, REGISTRY, RELEASES, STORE, UNKNOWN, check


class Web:
    """Answers each address with its body, or raises what it is given for it. Anything else is not reachable."""

    def __init__(self, **answers):
        self.answers = {REGISTRY: answers.get("store"), RELEASES: answers.get("github")}
        self.asked = []

    def __call__(self, url, current):
        self.asked.append((url, current))
        answer = self.answers.get(url)
        if answer is None:
            raise urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution"))
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()


def registry(*apps):
    return {"generated": "2026-11-20", "apps": list(apps)}


OURS = {"id": "quartermaster", "title": "Quartermaster", "package": "quartermaster", "share_code": "WARD"}
OTHER = {"id": "snake", "title": "Snake", "package": "cpz-snake", "version": "9.9.9"}


def test_a_newer_version_in_the_store_says_to_press_7_in_the_appstore():
    web = Web(store=registry(OTHER, dict(OURS, version="1.1.1")), github={"tag_name": "v1.1.2"})
    assert check("1.1.0", web) == (STORE, "1.1.1", "1.1.1 is ready. Open the AppStore and press 7 to update it.")
    assert web.asked == [(REGISTRY, "1.1.0")]


def test_a_newer_release_only_on_github_says_it_reaches_the_store_after_review():
    web = Web(store=registry(OTHER), github={"tag_name": "v1.1.1", "name": "Quartermaster 1.1.1"})
    assert check("1.1.0", web) == (GITHUB, "1.1.1", "1.1.1 is on GitHub. It reaches the AppStore after review.")
    web = Web(store=registry(dict(OURS, version="1.1.0")), github={"tag_name": "v1.2.0"})
    assert check("1.1.0", web)[:2] == (GITHUB, "1.2.0")
    assert check("1.1.0", Web(github={"tag_name": "1.1.1"}))[:2] == (GITHUB, "1.1.1")


def test_the_same_or_an_older_version_everywhere_is_the_latest():
    web = Web(store=registry(dict(OURS, version="1.1.0")), github={"tag_name": "v1.0.4"})
    assert check("1.1.0", web) == (LATEST, "1.1.0", "You have the latest version (1.1.0).")
    assert check("1.1.0", Web(github={"tag_name": "v1.1.0"}))[0] == LATEST
    assert check("1.1.0", Web(store=registry(dict(OURS, version="1.0.9"))))[0] == LATEST


def test_without_a_network_it_asks_whether_wifi_is_connected():
    assert check("1.1.0", Web()) == (OFFLINE, None, "Could not check. Is Wi-Fi connected?")
    timeout = Web(store=socket.timeout("timed out"), github=OSError(101, "Network is unreachable"))
    assert check("1.1.0", timeout)[0] == OFFLINE


def test_answers_that_make_no_sense_are_never_taken_for_a_version():
    for body in (b"<html>Rate limit</html>", b"\xff\xfe", b"[1, 2", b"null", b'"1.2.0"', b"{}",
                 json.dumps({"apps": "quartermaster"}).encode(), json.dumps({"apps": [5, None]}).encode(),
                 json.dumps(registry(dict(OURS, version="latest"))).encode(),
                 json.dumps(registry(dict(OURS, version=["9.0"]))).encode()):
        assert check("1.1.0", Web(store=body, github=body)) == (UNKNOWN, None, "Could not check. Try again later.")
    assert check("1.1.0", Web(store=b"{", github={"tag_name": "v1.1.1"}))[0] == GITHUB
    huge = b'{"tag_name": "v9.0.0"}' + b" " * updates_check.LARGEST
    assert check("1.1.0", Web(store=huge, github=huge))[0] == UNKNOWN


def test_github_with_no_release_yet_is_an_answer_not_a_missing_network():
    missing = urllib.error.HTTPError(RELEASES, 404, "Not Found", {}, None)
    assert check("1.1.0", Web(github=missing))[0] == UNKNOWN
    assert check("1.1.0", Web(store=registry(dict(OURS, version="1.1.0")), github=missing))[0] == LATEST


def test_the_app_is_found_in_the_registry_by_any_name_the_appstore_accepts():
    for entry in ({"download": {"package": "quartermaster"}}, {"deb_package": "quartermaster"},
                  {"package": " Quartermaster "}, {"id": "quartermaster"}, {"uuid": "quartermaster"},
                  {"share_code": "ward"}, {"title": "Quartermaster"}):
        assert updates_check.store_version(registry(OTHER, dict(entry, version="v2.0.1"))) == "2.0.1", entry
    assert updates_check.store_version([dict(OURS, version="2.0")]) == "2.0"
    assert updates_check.store_version(registry(OTHER, {"title": "Quartermaster Lite", "version": "5"})) is None
    named, packaged = {"title": "Quartermaster", "version": "7.0"}, {"package": "quartermaster", "version": "1.2"}
    assert updates_check.store_version(registry(named, packaged)) == "1.2"


def test_versions_compare_in_debian_order():
    newer = updates_check.newer
    assert newer("1.10.0", "1.9.9") and newer("1.1.0", "1.1") and newer("v1.0.5", "1.0.4")
    assert newer("1.1.0-2", "1.1.0-1") and newer("1:0.1", "9.9") and newer("1.1.0-1.1", "1.1.0-1")
    assert not newer("1.1.0", "1.1.0") and not newer("1.1.0", "v1.1.0-0") and not newer("1.0.9", "1.1.0")
    assert not newer("1.2.0-beta", "1.1.0") and not newer("", "1.0") and not newer(None, "1.0")
    assert updates_check.version_key("v1.0.4") == (0, (1, 0, 4), (0,))


def test_an_installed_preview_can_upgrade_to_stable_but_is_never_offered_as_an_update():
    preview = "1.5.5~rc1"
    prior = registry(dict(OURS, version="1.5.4"))
    assert check(preview, Web(store=prior, github={"tag_name": "v1.5.4"}))[:2] == (LATEST, preview)
    assert check(preview, Web(store=prior, github={"tag_name": "v1.5.5"}))[:2] == (GITHUB, "1.5.5")
    stable = registry(dict(OURS, version="1.5.5"))
    assert check(preview, Web(store=stable))[:2] == (STORE, "1.5.5")
    assert updates_check.newer("1.5.5-1", "1.5.5~rc12")
    assert not updates_check.newer("1.5.5", "1.5.5~rc")
    assert not updates_check.newer("1.5.4-2", preview)
    assert not updates_check.newer("1.5.5~rc2", preview)
    assert check("1.5.4", Web(store=registry(dict(OURS, version=preview)),
                              github={"tag_name": "v" + preview}))[0] == UNKNOWN


def test_the_request_names_quartermaster_and_nothing_else(monkeypatch):
    seen = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def read(self, size):
            seen.append(size)
            return b"{}"

    def urlopen(request, timeout):
        seen.append((request.full_url, dict(request.header_items()), timeout, request.data))
        return Answer()
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert updates_check.fetch(RELEASES, "1.1.0") == b"{}"
    assert seen == [(RELEASES, {"User-agent": "Quartermaster/1.1.0", "Accept": "application/json"}, 6.0, None),
                    updates_check.LARGEST + 1]


def test_the_store_is_called_by_one_name_everywhere():
    root = Path(__file__).resolve().parent.parent
    files = [root / "README.md", root / "CHANGELOG.md"] + sorted((root / "quartermaster").rglob("*.py"))
    assert [path.name for path in files if "App Store" in path.read_text(encoding="utf-8")] == []


def test_a_start_leaves_the_network_and_worker_modules_unloaded_until_they_are_used():
    heavy = ("ssl", "http.client", "urllib.request", "http.server", "multiprocessing", "email.parser")
    code = "import sys, quartermaster.ui.app; print(' '.join(m for m in %r if m in sys.modules))" % (heavy,)
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent,
                          capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.split() == []


def test_on_gh0st_os_a_newer_store_version_says_to_refresh_the_store_first(tmp_path):
    web = Web(store=registry(dict(OURS, version="1.1.1")))
    assert check("1.1.0", web, gh0st=True) == (
        STORE, "1.1.1", "1.1.1 is ready. Open the Store, press R to refresh, then 7 to update.")
    assert check("1.1.0", web, gh0st=False)[2] == "1.1.1 is ready. Open the AppStore and press 7 to update it."
    assert updates_check.on_gh0st(str(tmp_path)) is True
    assert updates_check.on_gh0st(str(tmp_path / "none")) is False
