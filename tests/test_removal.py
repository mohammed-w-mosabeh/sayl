"""Removing Sayl: `sayl service uninstall` and the .deb's prerm leave nothing behind."""

import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from daemon.capture import ca
from daemon.capture.sysproxy import SystemProxy
from daemon.capture.trust import Trust
from daemon.db import migrate
from tests.clipboard_env import need
from tests.stack import free_port
from tests.test_capture_sysproxy import gnome_or_skip, gsettings

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = "org.gnome.system.proxy"


def tool(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / name
    file.write_text(f"#!/bin/sh\n{body}\n")
    file.chmod(file.stat().st_mode | stat.S_IXUSR)
    return file


def nicknames(database: Path) -> str:
    return subprocess.run(  # noqa: S603
        ["certutil", "-L", "-d", f"sql:{database}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def installed(tmp_path: Path) -> tuple[dict[str, str], ca.Authority, list[Path]]:
    """A home where a killed sayld left its proxy, and Chrome and Firefox trust the CA."""
    need("certutil")
    env = gnome_or_skip(tmp_path)
    config, data = tmp_path / "config/sayl", tmp_path / ".local/share/sayl"
    config.mkdir(parents=True)
    data.mkdir(parents=True)
    port = free_port()
    (config / "config.toml").write_text(f"port = {port}\ncapture_port = {free_port()}\n")
    migrate(data / "sayl.db")
    profile = tmp_path / ".mozilla/firefox/x.default"
    profile.mkdir(parents=True)
    subprocess.run(  # noqa: S603
        ["certutil", "-N", "-d", f"sql:{profile}", "--empty-password"],  # noqa: S607
        check=True,
    )
    authority = ca.ensure(ca.ca_dir(data))
    assert Trust(tmp_path).install(authority, system=False).ok
    databases = [tmp_path / ".pki/nssdb", profile]
    assert all(authority.name in nicknames(database) for database in databases)
    pac = f"http://127.0.0.1:{port}/capture/pac/x.pac"
    assert SystemProxy(data / "capture", env).enable(1, pac).applied
    # systemctl must never reach the real user manager from a test.
    tool(tmp_path / "bin", "systemctl", "exit 1")
    env["PATH"] = f"{tmp_path / 'bin'}:{env['PATH']}"
    env["PYTHONPATH"] = str(ROOT)
    return env, authority, databases


def assert_clean(env: dict[str, str], authority: ca.Authority, databases: list[Path]) -> None:
    assert gsettings(env, "get", SCHEMA, "mode") == "'none'"
    assert not any(authority.name in nicknames(database) for database in databases)
    assert not any(authority.directory.glob("*.pem"))


def test_service_uninstall_undoes_capture_without_a_daemon(tmp_path: Path) -> None:
    env, authority, databases = installed(tmp_path)
    command = [sys.executable, "-m", "cli.main", "service", "uninstall"]
    done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == 0, done.stdout + done.stderr
    assert_clean(env, authority, databases)
    again = subprocess.run(command, env=env, capture_output=True, text=True, check=False)  # noqa: S603
    assert again.returncode == 0, again.stdout + again.stderr


def prerm(tmp_path: Path, env: dict[str, str], action: str) -> subprocess.CompletedProcess[str]:
    """The shipped script with its absolute paths moved into tmp_path, and no root needed."""
    text = (ROOT / "packaging/deb/prerm").read_text()
    sayl = tool(tmp_path / "bin", "sayl", f'exec {sys.executable} -m cli.main "$@"')
    for old, new in {
        "SAYL=/usr/bin/sayl": f"SAYL={sayl}",
        "/usr/local/share/ca-certificates": str(tmp_path / "anchors"),
        "RUNTIME=/run/user": f"RUNTIME={tmp_path / 'run'}",
        # The script clears the environment; the test's private settings must survive that.
        "PATH=/usr/bin:/bin": " ".join(f'"{key}={env[key]}"' for key in env if key != "HOME"),
    }.items():
        assert old in text
        text = text.replace(old, new)
    fake = tmp_path / "bin"
    tool(fake, "update-ca-certificates", f"echo updated >> {tmp_path / 'updated'}")
    tool(fake, "runuser", 'echo "$2" >> "$0.users"; shift 3; exec "$@"')
    passwd = f"root:x:0:0::/root-does-not-exist:/bin/sh\\nme:x:1000:1000:Me,,,:{tmp_path}:/bin/sh"
    tool(fake, "getent", f"printf '{passwd}\\n'")
    script = tmp_path / "prerm"
    script.write_text(text)
    return subprocess.run(  # noqa: S603
        ["/bin/sh", str(script), action], env=env, capture_output=True, text=True, check=False
    )


def test_prerm_cleans_every_user_and_the_system_store(tmp_path: Path) -> None:
    env, authority, databases = installed(tmp_path)
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    ours = anchors / f"sayl-{authority.fingerprint[:16]}.crt"
    other = anchors / "sayl-notes.crt"  # Not a name Sayl writes.
    ours.touch()
    other.touch()

    upgraded = prerm(tmp_path, env, "upgrade")
    assert (upgraded.returncode, upgraded.stdout) == (0, "")
    assert ours.exists() and authority.name in nicknames(databases[0])

    removed = prerm(tmp_path, env, "remove")
    assert removed.returncode == 0, removed.stderr
    assert "could not undo" not in removed.stdout, removed.stdout + removed.stderr
    assert_clean(env, authority, databases)
    assert not ours.exists() and other.exists()
    assert (tmp_path / "updated").read_text() == "updated\n"
    assert (tmp_path / "bin/runuser.users").read_text() == "me\n"


def test_prerm_never_blocks_the_removal(tmp_path: Path) -> None:
    env, _, _ = installed(tmp_path)
    broken = {**env}
    script_env = prerm(tmp_path, broken, "remove")
    assert script_env.returncode == 0
    tool(tmp_path / "bin", "runuser", "exit 1")
    done = subprocess.run(  # noqa: S603
        ["/bin/sh", str(tmp_path / "prerm"), "remove"],
        env=broken,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert "could not undo everything for me" in done.stdout


# install-sayl.sh

DEB = b"not really a package"


def install(
    tmp_path: Path, sums: str | None, page: str = "/releases/tag/v9.9.9", *args: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    need("dpkg")
    fake, release = tmp_path / "bin", tmp_path / "release"
    release.mkdir()
    (release / "Sayl_9.9.9_amd64.deb").write_bytes(DEB)
    if sums is not None:
        (release / "SHA256SUMS").write_text(sums)
    tool(
        fake,
        "curl",
        f"""for url; do :; done
case "$url" in
  */releases/latest) printf 'https://github.com/x/sayl{page}' ;;
  */releases/download/v9.9.9/*)
    while [ "$1" != --output ]; do shift; done
    cp "{release}/${{url##*/}}" "$2" 2>/dev/null || exit 22 ;;
  *) exit 22 ;;
esac""",
    )
    tool(fake, "dpkg", "echo amd64")
    tool(fake, "sudo", f'echo "$@" > {tmp_path / "sudo.txt"}; test -f "$4"')
    cache = tmp_path / "cache"
    env = {"PATH": f"{fake}:{os.environ['PATH']}", "HOME": str(tmp_path), "XDG_CACHE_HOME": ""}
    env["XDG_CACHE_HOME"] = str(cache)
    done = subprocess.run(  # noqa: S603
        [str(ROOT / "scripts/install-sayl.sh"), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    work = cache / "sayl/install"
    assert not work.exists() or not any(work.iterdir()), "the download was left behind"
    return done, tmp_path / "sudo.txt"


GOOD = f"{hashlib.sha256(DEB).hexdigest()}  Sayl_9.9.9_amd64.deb\n"
LATEST = "/releases/tag/v9.9.9"


def test_install_checks_then_installs_then_deletes(tmp_path: Path) -> None:
    done, sudo = install(tmp_path, GOOD)
    assert done.returncode == 0, done.stderr
    called = sudo.read_text()
    assert called.startswith("apt-get install --yes ")
    assert str(tmp_path / "cache/sayl/install") in called


@pytest.mark.parametrize(
    ("sums", "page", "args", "message"),
    [
        (GOOD, "/releases", (), "no build found"),
        (GOOD.replace("amd64", "arm64"), LATEST, (), "does not list one .deb for amd64"),
        (GOOD.replace("Sayl_", "../Sayl_"), LATEST, (), "does not list one .deb for amd64"),
        (None, LATEST, (), "has no SHA256SUMS"),
        (GOOD, LATEST, ("v0.0.1",), "does not exist"),
        (GOOD.replace(GOOD[:4], "0000", 1), LATEST, (), "does not match SHA256SUMS"),
        ("", LATEST, (), "does not list"),
        (GOOD, LATEST, ("--help",), "not a version tag"),
    ],
)
def test_install_refuses_with_a_reason(
    tmp_path: Path, sums: str | None, page: str, args: tuple[str, ...], message: str
) -> None:
    done, sudo = install(tmp_path, sums, page, *args)
    assert done.returncode == 1
    assert message in done.stderr
    assert not sudo.exists()
