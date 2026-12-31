"""The AppImage's command line without a display: AppRun's hook becomes the bundled Python."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packaging"))

import finish_appimage

# What linuxdeploy writes: source the hooks, then start the window.
APPRUN = """#! /usr/bin/env bash
set -e
this_dir="$(readlink -f "$(dirname "$0")")"
source "$this_dir"/apprun-hooks/"linuxdeploy-plugin-gtk.sh"
exec "$this_dir"/AppRun.wrapped "$@"
"""
PYTHON = """#!/usr/bin/env python3
import json, os, sys
print(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}))
"""


def script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def appdir(tmp_path: Path) -> Path:
    root = tmp_path / "my app"  # A space, as in a folder name someone chose.
    script(root / "AppRun", APPRUN)
    script(root / "AppRun.wrapped", '#!/bin/sh\necho window "$@"\n')
    script(root / "apprun-hooks/linuxdeploy-plugin-gtk.sh", "export GTK_HOOK=1\n")
    script(root / "usr/lib/sayl/runtime/bin/python3", PYTHON)
    finish_appimage.add_hook(root)
    return root


def launch(appdir: Path, *args: str, **env: str) -> str:
    done = subprocess.run(  # noqa: S603
        [str(appdir / "AppRun"), *args],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize(("name", "module"), [("sayl", "cli.main"), ("sayld", "daemon.launch")])
def test_a_command_never_reaches_the_window(appdir: Path, name: str, module: str) -> None:
    result = json.loads(launch(appdir, name, "add", "a b", "", "*"))
    assert result["args"] == ["-I", "-m", module, "add", "a b", "", "*"]
    assert "GTK_HOOK" not in result["env"]


def test_the_window_opens_otherwise(appdir: Path) -> None:
    assert launch(appdir) == "window\n"
    assert launch(appdir, "magnet:?x") == "window magnet:?x\n"


def test_host_programs_do_not_see_the_appimage(appdir: Path) -> None:
    env = {
        "APPIMAGE": "/home/me/Sayl.AppImage",
        "LD_LIBRARY_PATH": f"{appdir}/usr/lib",
        "XDG_DATA_DIRS": f"{appdir}/usr/share:/usr/share:/opt/x y",
        "GSETTINGS_SCHEMA_DIR": f"{appdir}//usr/share/glib-2.0/schemas",
        "PYTHONHOME": f"{appdir}/usr",
        "KEEP": "a\nb",
    }
    seen = json.loads(launch(appdir, "sayl", **env))["env"]
    assert seen["APPDIR"] == str(appdir)
    assert seen["APPIMAGE"] == env["APPIMAGE"]
    assert seen["XDG_DATA_DIRS"] == "/usr/share:/opt/x y"
    assert seen["KEEP"] == "a\nb"
    assert not {"LD_LIBRARY_PATH", "GSETTINGS_SCHEMA_DIR", "PYTHONHOME"} & seen.keys()


@pytest.mark.skipif(
    not (shutil.which("mksquashfs") and shutil.which("unsquashfs")), reason="needs squashfs-tools"
)
def test_a_built_appimage_gets_the_hook(tmp_path: Path) -> None:
    root = tmp_path / "root"
    script(root / "AppRun", APPRUN)
    script(root / "apprun-hooks/linuxdeploy-plugin-gtk.sh", "")
    # A runtime that is only an ELF header: 64-bit, little-endian, and no sections after it.
    runtime = bytearray(64)
    runtime[:6] = b"\x7fELF\x02\x01"
    runtime[40:48] = (64).to_bytes(8, "little")
    finish_appimage.run("mksquashfs", root, tmp_path / "image", "-comp", "gzip", "-no-progress")
    appimage = tmp_path / "Sayl.AppImage"
    appimage.write_bytes(bytes(runtime) + (tmp_path / "image").read_bytes())
    appimage.chmod(0o755)

    finish_appimage.finish(appimage)

    assert appimage.read_bytes()[:64] == runtime
    assert os.access(appimage, os.X_OK)
    out = tmp_path / "out"
    finish_appimage.run("unsquashfs", "-no-progress", "-o", "64", "-d", out, appimage)
    text = (out / "AppRun").read_text()
    assert 0 < text.index(finish_appimage.SOURCE) < text.index("linuxdeploy-plugin-gtk.sh")
    assert (out / "apprun-hooks/00-sayl-cli.sh").read_bytes() == finish_appimage.HOOK.read_bytes()
