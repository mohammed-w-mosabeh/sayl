"""Swarm over two real network interfaces, in namespaces of their own. See netns_lab.py."""

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

SCENARIOS = (
    *("speed", "unplug", "crash", "changed", "fallback", "quota", "joins", "verified"),
    *("phone_speed", "phone_leaves", "phone_battery", "phone_quota"),
)
UNSHARE = shutil.which("unshare")


def _possible() -> bool:
    if UNSHARE is None or not shutil.which("tc") or not shutil.which("aria2c"):
        return False
    return (
        subprocess.run([UNSHARE, "-Urn", "true"], capture_output=True, check=False).returncode == 0
    )


@pytest.fixture
def lab_dir(scenario: str, tmp_path: Path) -> Iterator[Path]:
    """In memory for the speed tests: Swarm syncs a finished file and aria2 does not, so a busy
    disk would decide the result."""
    if not scenario.endswith("speed"):
        yield tmp_path
        return
    with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
        yield Path(folder)


@pytest.mark.timing
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_two_connections(scenario: str, lab_dir: Path) -> None:
    if not _possible():
        assert not os.environ.get("SAYL_REQUIRE_TOOLS"), "namespaces, tc and aria2 must work here"
        pytest.skip("needs unprivileged user namespaces, tc, and aria2")
    assert UNSHARE
    done = subprocess.run(
        [
            *(UNSHARE, "-Urn", "--fork", "--kill-child", "--pid", "--mount-proc"),
            *(sys.executable, "-m", "tests.netns_lab", scenario, str(lab_dir)),
        ],
        cwd=Path(__file__).parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    print(done.stdout)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
