"""Installed hardware profiles follow the target platform without changing ordinary node firmware."""

import io
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest

from tools import build_deb, build_r36max


ROOT = Path(__file__).resolve().parents[1]
NODE_ASSETS = ROOT / "quartermaster/assets/node"


def assert_node_assets(files, *, cardputer):
    standard = sorted(path for path in NODE_ASSETS.iterdir() if path.is_file())
    assert len([path for path in standard if path.suffix == ".bin"]) == 4
    for path in standard:
        assert files[path.name] == path.read_bytes(), path.name
    scout = {"scout/" + path.relative_to(NODE_ASSETS / "scout").as_posix(): path.read_bytes()
             for path in (NODE_ASSETS / "scout").rglob("*") if path.is_file()}
    assert scout and any(name.endswith(".bin") for name in scout)
    shipped = {name: data for name, data in files.items() if name.startswith("scout/")}
    assert shipped == (scout if cardputer else {})


@pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="dpkg-deb is needed to build packages")
@pytest.mark.parametrize("target", ["cardputer", "pi"])
def test_debian_package_keeps_standard_node_images_and_limits_scout_to_cardputer(tmp_path, target):
    package = build_deb.build(tmp_path / "out", target)
    archive = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(package)])
    app = "usr/share/APPLaunch/apps/quartermaster" if target == "cardputer" else "usr/lib/quartermaster/app"
    prefix = app + "/quartermaster/assets/node/"
    with tarfile.open(fileobj=io.BytesIO(archive)) as contents:
        files = {member.name.lstrip("./")[len(prefix):]: contents.extractfile(member).read()
                 for member in contents if member.isfile() and member.name.lstrip("./").startswith(prefix)}
    assert_node_assets(files, cardputer=target == "cardputer")


def test_r36max_zip_keeps_standard_node_images_and_omits_cardputer_scout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["build_r36max.py", "--out", str(tmp_path)])
    build_r36max.main()
    prefix = "quartermaster-r36max/quartermaster/assets/node/"
    with ZipFile(tmp_path / "quartermaster-r36max.zip") as bundle:
        files = {name[len(prefix):]: bundle.read(name) for name in bundle.namelist() if name.startswith(prefix)}
    assert_node_assets(files, cardputer=False)
