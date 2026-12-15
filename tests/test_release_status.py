import base64
import copy
import hashlib
import io
import json
from urllib.error import URLError

import pytest

from tools import release_status as rs


class FakeClient:
    def __init__(self):
        self.data = {}
        self.downloaded = []

    def json(self, url):
        value = self.data[url]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)

    def text(self, url):
        return self.data[url]

    def digest(self, url, size):
        self.downloaded.append(url)
        data = self.data[url]
        rs.require(len(data) == size, "Download size does not match metadata")
        return hashlib.sha256(data).hexdigest()


@pytest.fixture
def distribution():
    repo, version, commit = "owner/Quartermaster", "1.5.4", "a" * 40
    client = FakeClient()
    root = rs.API + repo + "/"
    packages = {}
    for target, tag, name in (("cardputer", "v1.5.4", "quartermaster"), ("pi", "pi-v1.5.4", "quartermaster-pi")):
        assets = []
        def asset(filename, content):
            url = "https://github.com/%s/releases/download/%s/%s" % (repo, tag, filename)
            data = content.encode() if isinstance(content, str) else content
            client.data[url] = content
            digest = hashlib.sha256(data).hexdigest()
            assets.append({"name": filename, "browser_download_url": url, "size": len(data), "digest": "sha256:" + digest,
                           "state": "uploaded"})
            return url, digest
        filename = name + "_" + version + "_all.deb"
        content = target.encode()
        url, digest = asset(filename, content)
        checksum = digest + "  " + filename + "\n"
        packages[target] = {"size": len(content), "sha256": digest, "content": content}
        if target == "cardputer":
            asset("quartermaster.deb", content)
            checksum += digest + "  quartermaster.deb\n"
        else:
            entries = []
            for hat in rs.HATS:
                image = "quartermaster-pi-%s-waveshare-%s-lcd-hat.img.xz" % (version, hat)
                url, digest = asset(image, hat.encode())
                asset(image + ".sha256", digest + "  " + image + "\n")
                entries.append({"url": url, "image_download_size": len(hat), "image_download_sha256": digest,
                                "extract_size": 4096, "extract_sha256": "b" * 64})
            list_url, _ = asset("quartermaster-imager.json", json.dumps({"os_list": entries}))
            asset("quartermaster.rpi-imager-manifest", json.dumps({"os_list": [{"subitems_url": list_url}]}))
        asset("SHA256SUMS", checksum)
        client.data[root + "releases/tags/" + tag] = {"tag_name": tag, "draft": False, "prerelease": target == "pi", "assets": assets}
        client.data[root + "git/ref/tags/" + tag] = {"object": {"type": "tag", "sha": tag}}
        client.data[root + "git/tags/" + tag] = {"object": {"type": "commit", "sha": commit}}
    client.data[root + "releases/latest"] = {"tag_name": "v1.5.4"}
    client.data[root + "contents/app-builder.json?ref=" + commit] = {"content": base64.b64encode(b'{"version":"1.5.4"}').decode()}
    client.data[root + "actions/runs?head_sha=" + commit + "&per_page=100"] = {"workflow_runs": [
        {"name": name, "head_sha": commit, "id": index, "status": "completed", "conclusion": "success"}
        for index, name in enumerate(("Tests", "Release", "Raspberry Pi prerelease", "Raspberry Pi images"))]}
    stock_url = "https://github.com/CardputerZero/packages/releases/download/apt-pool/quartermaster_1.5.4_all.deb"
    client.data[stock_url] = packages["cardputer"]["content"]
    client.data[rs.STOCK] = {"catalog": {"apps": [{"share_code": "WARD", "version": version, "download": {
        "package": "quartermaster", "url": stock_url, "size": packages["cardputer"]["size"],
        "sha256": packages["cardputer"]["sha256"]}}]}}
    client.data[rs.GHOST] = "\t".join(["app", "quartermaster", version, str(packages["cardputer"]["size"]),
                                     packages["cardputer"]["sha256"], "Radio", "hardware", "Quartermaster", "Summary",
                                     "Author", "GPL-3.0-only", stock_url, "https://mirror.example/package", "WARD", "quartermaster"])
    client.data[rs.M5_REGISTRY] = copy.deepcopy(client.data[rs.STOCK])
    return rs.Audit(repo, version, client), client, root


def row(report, name):
    return next(item for item in report["checks"] if item["name"] == name)


def test_verified_releases_can_report_an_external_refresh_pending(distribution):
    audit, client, _ = distribution
    client.data[rs.GHOST] = client.data[rs.GHOST].replace("\t1.5.4\t", "\t1.5.3\t")
    report = audit.run()
    assert rs.exit_code(report) == 0
    assert row(report, "Legacy Gh0st catalog")["status"] == "pending"
    assert row(report, "Gh0st OS 0.6.0+ store")["status"] == "pass"
    assert all(item["status"] == "pass" for item in report["checks"] if not item["external"])
    assert "PENDING" in rs.markdown(report)
    assert not any(url.endswith(".img.xz") for url in client.downloaded)
    assert not report["physical_hardware_tested"]


def test_full_image_mode_verifies_downloaded_bytes(distribution):
    audit, client, _ = distribution
    audit.download_images = True
    report = audit.run()
    assert rs.exit_code(report) == 0
    assert len([url for url in client.downloaded if url.endswith(".img.xz")]) == 2
    assert row(report, "Legacy Gh0st catalog")["status"] == "pass"
    assert row(report, "Gh0st OS 0.6.0+ store")["status"] == "pass"


def test_direct_ghost_registry_can_lag_independently_of_stock_and_legacy(distribution):
    audit, client, _ = distribution
    client.data[rs.M5_REGISTRY]["catalog"]["apps"][0]["version"] = "1.5.3"
    report = audit.run()
    assert rs.exit_code(report) == 0
    assert row(report, "Gh0st OS 0.6.0+ store")["status"] == "pending"
    assert row(report, "Stock store")["status"] == "pass"
    assert row(report, "Legacy Gh0st catalog")["status"] == "pass"


def test_direct_ghost_registry_hash_must_match_the_release(distribution):
    audit, client, _ = distribution
    client.data[rs.M5_REGISTRY]["catalog"]["apps"][0]["download"]["sha256"] = "f" * 64
    report = audit.run()
    assert rs.exit_code(report) == 1
    assert row(report, "Gh0st OS 0.6.0+ store")["status"] == "fail"
    assert row(report, "Stock store")["status"] == "pass"


def test_wrong_image_bytes_fail_even_when_metadata_agrees(distribution):
    audit, client, _ = distribution
    audit.download_images = True
    url = next(url for url in client.data if url.endswith(".img.xz"))
    client.data[url] = b"x" * len(client.data[url])
    report = audit.run()
    assert rs.exit_code(report) == 1
    assert row(report, "Waveshare images and Imager")["status"] == "fail"


def test_image_replacement_in_progress_is_pending(distribution):
    audit, client, root = distribution
    assets = client.data[root + "releases/tags/pi-v1.5.4"]["assets"]
    assets.append({"name": "image.img.xz.next"})
    report = audit.run()
    assert rs.exit_code(report) == 2
    assert row(report, "DIY package")["status"] == "pending"


def test_mismatched_tag_sources_block_the_release(distribution):
    audit, client, root = distribution
    client.data[root + "git/tags/pi-v1.5.4"]["object"]["sha"] = "c" * 40
    report = audit.run()
    assert rs.exit_code(report) == 1
    assert row(report, "Source and workflows")["status"] == "fail"


def test_success_on_a_different_commit_does_not_qualify(distribution):
    audit, client, root = distribution
    runs = client.data[root + "actions/runs?head_sha=" + "a" * 40 + "&per_page=100"]["workflow_runs"]
    runs[0]["head_sha"] = "b" * 40
    report = audit.run()
    assert rs.exit_code(report) == 2
    assert row(report, "Source and workflows")["status"] == "pending"


def test_store_version_alone_cannot_mask_wrong_package_hash(distribution):
    audit, client, _ = distribution
    client.data[rs.STOCK]["catalog"]["apps"][0]["download"]["sha256"] = "f" * 64
    report = audit.run()
    assert rs.exit_code(report) == 1
    assert row(report, "Stock store")["status"] == "fail"


def test_imager_cannot_point_to_another_release(distribution):
    audit, client, _ = distribution
    url = next(url for url in client.data if url.endswith("quartermaster.rpi-imager-manifest"))
    client.data[url] = client.data[url].replace("pi-v1.5.4", "pi-v1.5.3")
    report = audit.run()
    assert row(report, "Waveshare images and Imager")["status"] == "fail"


def test_unreachable_source_is_unknown_not_a_pass(distribution):
    audit, client, root = distribution
    client.data[root + "git/ref/tags/v1.5.4"] = URLError("timed out")
    report = audit.run()
    assert rs.exit_code(report) == 2
    assert row(report, "Source and workflows")["status"] == "unknown"


@pytest.mark.parametrize("content", ["bad checksum", "a" * 64 + "  ../package.deb", ("a" * 64 + "  x.deb\n") * 2])
def test_invalid_or_ambiguous_checksum_lists_are_rejected(content):
    with pytest.raises(rs.IntegrityError):
        rs.sums(content)


def test_credentials_are_only_sent_to_the_api_and_removed_on_host_redirect(monkeypatch):
    seen = []
    class Opener:
        def open(self, req, timeout):
            seen.append(req)
            return io.BytesIO(b"{}")
    monkeypatch.setattr(rs, "build_opener", lambda *args: Opener())
    client = rs.Client("test-credential")
    client.json("https://api.github.com/repos/o/r")
    client.json(rs.STOCK)
    assert seen[0].get_header("Authorization") == "Bearer test-credential"
    assert seen[1].get_header("Authorization") is None
    redirected = rs.SafeRedirect().redirect_request(seen[0], None, 302, "Found", {}, "https://example.com/asset")
    assert redirected.get_header("Authorization") is None
    with pytest.raises(rs.IntegrityError):
        rs.SafeRedirect().redirect_request(seen[0], None, 302, "Found", {}, "http://example.com/asset")


def test_cli_rejects_shell_text_as_a_version_before_network_access():
    with pytest.raises(SystemExit) as exc:
        rs.main(["--version", "1.5.4; echo wrong"])
    assert exc.value.code == 2


def test_downloads_reject_oversized_and_truncated_responses(monkeypatch):
    client = rs.Client()
    monkeypatch.setattr(client, "open", lambda url: io.BytesIO(b"abc"))
    for size in (2, 4):
        with pytest.raises(rs.IntegrityError):
            client.digest("https://example.com/package", size)


def test_draft_release_cannot_be_reported_live(distribution):
    audit, client, root = distribution
    client.data[root + "releases/tags/v1.5.4"]["draft"] = True
    report = audit.run()
    assert row(report, "CardputerZero package")["status"] == "fail"
    assert rs.exit_code(report) == 1
