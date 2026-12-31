"""What the packages say about themselves, and the scripts that finish and release them."""

import json
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packaging"))

import check_bundle  # noqa: E402
import finish_deb  # noqa: E402
import release_notes  # noqa: E402

APP_ID = "io.github.mohammed_w_mosabeh.Sayl"
METAINFO = ROOT / f"packaging/linux/{APP_ID}.metainfo.xml"


def config(name: str) -> dict[str, object]:
    loaded: dict[str, object] = json.loads((ROOT / "desktop/src-tauri" / name).read_text())
    return loaded


def test_the_application_id_is_the_same_everywhere() -> None:
    root = ET.parse(METAINFO).getroot()  # noqa: S314 - our own file
    assert root.findtext("id") == APP_ID
    assert root.findtext("launchable") == f"{APP_ID}.desktop"
    assert finish_deb.APP_ID == check_bundle.APP_ID == APP_ID
    # Tauri accepts no underscore: its identifier is the same name with hyphens.
    assert config("tauri.conf.json")["identifier"] == APP_ID.replace("_", "-")
    assert f"/usr/share/metainfo/{METAINFO.name}" in json.dumps(config("tauri.bundle.json"))


def test_the_licence_is_the_same_everywhere() -> None:
    licence = "GPL-3.0-or-later"
    assert "GNU GENERAL PUBLIC LICENSE" in (ROOT / "LICENSE").read_text()
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["license"] == licence
    cargo = tomllib.loads((ROOT / "desktop/src-tauri/Cargo.toml").read_text())
    assert cargo["package"]["license"] == licence
    assert json.loads((ROOT / "desktop/package.json").read_text())["license"] == licence
    assert f"<project_license>{licence}</project_license>" in METAINFO.read_text()


@pytest.mark.skipif(shutil.which("appstreamcli") is None, reason="needs appstreamcli")
def test_the_metainfo_validates() -> None:
    done = subprocess.run(  # noqa: S603
        ["appstreamcli", "validate", "--no-net", str(METAINFO)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout


def test_versions_agree_and_the_notes_come_from_the_changelog() -> None:
    version = release_notes.versions(ROOT)["pyproject.toml"]
    assert release_notes.notes(ROOT, f"v{version}").startswith("- ")
    with pytest.raises(SystemExit, match="does not match"):
        release_notes.notes(ROOT, "v0.0.1")


@pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="needs dpkg-deb")
def test_the_deb_gets_the_application_id(tmp_path: Path) -> None:
    root = tmp_path / "root"
    for name, text in {
        "DEBIAN/control": "Package: sayl\nVersion: 1\nArchitecture: all\n"
        "Maintainer: x\nDescription: x\n",
        "DEBIAN/md5sums": "0  usr/share/applications/Sayl.desktop\n1  usr/bin/sayl\n",
        "usr/share/applications/Sayl.desktop": "[Desktop Entry]\n",
        "usr/bin/sayl": "x",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    deb = tmp_path / "sayl.deb"
    finish_deb.dpkg_deb("--root-owner-group", "-b", root, deb)
    finish_deb.finish(deb)
    out = tmp_path / "out"
    finish_deb.dpkg_deb("-R", deb, out)
    assert [path.name for path in (out / finish_deb.FOLDER).iterdir()] == [f"{APP_ID}.desktop"]
    sums = (out / "DEBIAN/md5sums").read_text()
    assert f"usr/share/applications/{APP_ID}.desktop" in sums
    assert "Sayl.desktop" not in sums.replace(f"{APP_ID}.desktop", "")
    assert "usr/bin/sayl" in sums


def test_a_bundle_without_the_licences_is_refused(tmp_path: Path) -> None:
    found = check_bundle.problems("appimage", tmp_path)
    assert "missing: usr/share/doc/sayl/LICENSE" in found
    assert "missing: usr/share/doc/sayl/THIRD_PARTY_LICENSES.md" in found
