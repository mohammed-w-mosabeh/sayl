import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cli.main import app
from daemon import doctor
from daemon.doctor import (
    Status,
    has_failures,
    install_hint,
    package_manager,
    run_checks,
    tool_version,
)
from tests.stack import free_port
from tests.test_capture_sysproxy import gnome_or_skip, gsettings

ALL = {"aria2c", "ffmpeg", "deno", "certutil", "wl-paste", "xclip"}


def which_from(available: set[str]) -> doctor.Which:
    return lambda name: f"/usr/bin/{name}" if name in available else None


def checks(available: set[str], env: dict[str, str], tmp_path: Path) -> dict[str, doctor.Check]:
    release = tmp_path / "os-release"
    release.write_text('ID=debian\nVERSION_ID="13"\n')
    result = run_checks(
        keyring_ok=lambda: True,
        ejs_ok=lambda: True,
        which=which_from(available),
        version_of=lambda _: "99.2.3",
        env=env,
        os_release_path=release,
    )
    return {check.name: check for check in result}


@pytest.mark.parametrize(
    ("release", "expected"),
    [
        ("ID=debian\n", "apt"),
        ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "apt"),
        ("ID=fedora\n", "dnf"),
        ('ID=rocky\nID_LIKE="rhel centos fedora"\n', "dnf"),
        ("ID=manjaro\nID_LIKE=arch\n", "pacman"),
        ("ID=void\n", None),
        ("", None),
    ],
)
def test_package_manager(release: str, expected: str | None) -> None:
    assert package_manager(release) == expected


def test_install_hint() -> None:
    assert install_hint("certutil", "apt") == "sudo apt install libnss3-tools"
    assert install_hint("certutil", "dnf") == "sudo dnf install nss-tools"
    assert "aria2c" in install_hint("aria2c", None)


def test_all_present_on_x11(tmp_path: Path) -> None:
    found = checks(ALL, {"XDG_SESSION_TYPE": "x11"}, tmp_path)
    assert {c.status for c in found.values()} == {Status.OK}
    assert "xclip" in found
    assert found["aria2c"].detail == "99.2.3"


def test_missing_required_tool_fails(tmp_path: Path) -> None:
    found = checks(ALL - {"aria2c"}, {"XDG_SESSION_TYPE": "x11"}, tmp_path)
    assert found["aria2c"].status is Status.FAIL
    assert found["aria2c"].fix == "sudo apt install aria2"
    assert has_failures(list(found.values()))


def test_missing_optional_tool_only_warns(tmp_path: Path) -> None:
    found = checks(ALL - {"certutil", "deno"}, {"XDG_SESSION_TYPE": "x11"}, tmp_path)
    assert found["certutil"].status is Status.WARN
    assert found["js runtime"].status is Status.WARN
    assert not has_failures(list(found.values()))


def test_node_runtime_notes_option(tmp_path: Path) -> None:
    found = checks((ALL - {"deno"}) | {"node"}, {"XDG_SESSION_TYPE": "x11"}, tmp_path)
    assert found["js runtime"].status is Status.OK
    assert "js_runtimes" in found["js runtime"].detail


def test_gnome_wayland_uses_xclip(tmp_path: Path) -> None:
    env = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    assert "xclip" in checks(ALL, env, tmp_path)


def test_kde_wayland_uses_wl_paste(tmp_path: Path) -> None:
    env = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}
    assert "wl-paste" in checks(ALL, env, tmp_path)


def test_unknown_session_warns(tmp_path: Path) -> None:
    assert checks(ALL, {}, tmp_path)["session"].status is Status.WARN


def test_tool_version_parses_output() -> None:
    assert tool_version(sys.executable).startswith("3.")


def test_tool_version_handles_missing_binary() -> None:
    assert tool_version("/nonexistent/tool") == ""


def test_cli_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    ok = doctor.Check("aria2c", Status.OK, "99.2.3")
    monkeypatch.setattr("cli.main.capture_checks", lambda **_: [])
    monkeypatch.setattr("cli.main.run_checks", lambda: [ok])
    assert runner.invoke(app, ["doctor"]).exit_code == 0
    bad = doctor.Check("aria2c", Status.FAIL, "missing", "sudo apt install aria2")
    monkeypatch.setattr("cli.main.run_checks", lambda: [bad])
    assert runner.invoke(app, ["doctor"]).exit_code == 1


def test_missing_keyring_is_a_warning_with_a_fix(tmp_path: Path) -> None:
    result = run_checks(
        which=lambda _: None,
        version_of=lambda _: "",
        env={},
        os_release_path=tmp_path / "none",
        keyring_ok=lambda: False,
    )
    found = {check.name: check for check in result}
    assert found["keyring"].status is Status.WARN
    assert "0600" in found["keyring"].detail
    assert found["keyring"].fix


def test_a_js_runtime_without_the_solver_is_a_warning(tmp_path: Path) -> None:
    result = run_checks(
        which=lambda name: name if name == "node" else None,
        version_of=lambda _: "22",
        env={},
        os_release_path=tmp_path / "none",
        keyring_ok=lambda: True,
        ejs_ok=lambda: False,
    )
    found = {check.name: check for check in result}
    assert found["js runtime"].status is Status.WARN
    assert "no solver" in found["js runtime"].detail


@pytest.mark.parametrize(
    ("versions", "status", "text"),
    [
        ({"node": "18.19.1"}, Status.WARN, "too old for YouTube (needs 22.0.0)"),
        ({"deno": "1.46.3", "node": "22.22.3"}, Status.OK, "node 22.22.3"),
        ({"deno": "2.3.0"}, Status.OK, "deno 2.3.0"),
        ({"qjs": "2025-04-26"}, Status.OK, "qjs"),
    ],
)
def test_a_js_runtime_yt_dlp_would_ignore(
    tmp_path: Path, versions: dict[str, str], status: Status, text: str
) -> None:
    result = run_checks(
        which=lambda name: name if name in versions else None,
        version_of=lambda path: versions[path],
        env={},
        os_release_path=tmp_path / "none",
        keyring_ok=lambda: True,
        ejs_ok=lambda: True,
    )
    found = next(check for check in result if check.name == "js runtime")
    assert found.status is status
    assert text in found.detail


def test_the_fix_flag_turns_off_a_leftover_proxy(tmp_path: Path) -> None:
    """The real command against a real (private) GNOME setting left by a deleted Sayl."""
    env = gnome_or_skip(tmp_path)
    schema = "org.gnome.system.proxy"
    gsettings(env, "set", f"{schema}.https", "host", "127.0.0.1")
    gsettings(env, "set", f"{schema}.https", "port", str(port := free_port()))
    gsettings(env, "set", schema, "mode", "manual")
    config = tmp_path / "config" / "sayl"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f"capture_port = {port}\n")

    def run_doctor(*flags: str) -> str:
        command = [sys.executable, "-m", "cli.main", "doctor", *flags]
        return subprocess.run(  # noqa: S603
            command, env={**env, "COLUMNS": "200"}, capture_output=True, text=True, check=False
        ).stdout

    assert "not running" in run_doctor()
    assert gsettings(env, "get", schema, "mode") == "'manual'"  # Checking changes nothing.
    assert "restore-proxy" in run_doctor("--fix")
    assert gsettings(env, "get", schema, "mode") == "'none'"
