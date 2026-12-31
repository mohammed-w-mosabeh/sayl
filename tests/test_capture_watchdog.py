"""Nothing may stay pointed at a dead proxy: real processes, real (private) GNOME settings."""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from daemon.capture.manager import CaptureManager
from tests.stack import free_port, running_stack
from tests.test_capture_manager import FakeProxy, fake_proxy, listening, manager, until
from tests.test_capture_sysproxy import gnome_or_skip, gsettings

__all__ = ["fake_proxy"]
SCHEMA = "org.gnome.system.proxy"


async def test_a_dead_listener_takes_the_proxy_down_until_it_answers_again(
    tmp_path: Path, fake_proxy: type[FakeProxy]
) -> None:
    async with running_stack(tmp_path) as stack:
        await stack.client.put("/capture", json={"enabled": True, "system_proxy": True})
        capture = manager(stack)
        first = capture.process
        fake_proxy.calls.clear()
        first.kill()

        async def back() -> bool:
            return capture.process is not first and capture.proxy.active()

        await until(back)
        assert [call.split()[0] for call in fake_proxy.calls] == ["disable", "enable"]
        assert await listening(stack)
        status = (await stack.client.get("/capture")).json()
        assert (status["state"], status["system_proxy"]) == ("running", True)


async def test_switching_off_wins_over_a_restart(
    tmp_path: Path, fake_proxy: type[FakeProxy]
) -> None:
    async with running_stack(tmp_path) as stack:
        await stack.client.put("/capture", json={"enabled": True, "system_proxy": True})
        manager(stack).process.kill()
        await stack.client.put("/capture", json={"enabled": False})
        await asyncio.sleep(2)  # Longer than the first restart delay.
        assert manager(stack).proxy.active() is False
        assert (await stack.client.get("/capture")).json()["health"] == "off"


async def test_a_listener_that_never_stays_up_leaves_the_proxy_off(
    tmp_path: Path, fake_proxy: type[FakeProxy], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("daemon.capture.manager.RESTART_LIMIT", 1)
    async with running_stack(tmp_path) as stack:
        await stack.client.put("/capture", json={"enabled": True, "system_proxy": True})
        manager(stack).process.kill()

        async def failed() -> bool:
            return (await stack.client.get("/capture")).json()["state"] == "failed"

        await until(failed)
        status = (await stack.client.get("/capture")).json()
        assert (status["health"], status["problem"]) == ("degraded", "failed")
        assert status["system_proxy"] is False


def health(capture: CaptureManager, trusted: bool, proxied: bool) -> tuple[str, str]:
    stores = [{"store": "chrome", "target": "x"}] if trusted else []
    return capture._health(proxied, {"stores": stores, "system": False})


async def test_health(tmp_path: Path, fake_proxy: type[FakeProxy]) -> None:
    async with running_stack(tmp_path) as stack:
        capture = manager(stack)
        assert health(capture, True, False) == ("off", "")
        capture.enabled = capture.want_proxy = True
        capture.state = "running"
        assert health(capture, True, True) == ("on", "")
        assert health(capture, False, True) == ("degraded", "untrusted")
        assert health(capture, True, False) == ("degraded", "proxy")
        capture.state = "starting"
        assert health(capture, True, False) == ("degraded", "starting")
        assert health(capture, True, True) == ("dead", "starting")


def wait_for(check: Callable[[], bool], what: str, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(what)


def test_killing_either_process_restores_the_real_setting(tmp_path: Path) -> None:
    """Without systemd: SIGKILL sayl-capture, then sayld. The person's own proxy comes back."""
    env = {**gnome_or_skip(tmp_path), "PYTHONPATH": str(Path(__file__).parent.parent)}
    gsettings(env, "set", SCHEMA, "mode", "manual")
    gsettings(env, "set", f"{SCHEMA}.http", "host", "corp-proxy.test")
    config = tmp_path / "config" / "sayl"
    config.mkdir(parents=True)
    port, capture_port = free_port(), free_port()
    (config / "config.toml").write_text(
        f'port = {port}\ncapture_port = {capture_port}\nytdlp_index = "http://127.0.0.1:9"\n'
    )
    base = f"http://127.0.0.1:{port}"

    def mode() -> str:
        return gsettings(env, "get", SCHEMA, "mode")

    def child(sayld: int) -> int | None:
        found = subprocess.run(  # noqa: S603
            ["pgrep", "-P", str(sayld), "-f", "daemon.capture.run"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        return int(found[0]) if found else None

    sayld = subprocess.Popen([sys.executable, "-m", "daemon.launch"], env=env)
    orphan = None
    try:

        def up() -> bool:
            try:
                return bool(httpx.get(f"{base}/info", trust_env=False).status_code)
            except httpx.TransportError:
                return False

        wait_for(up, "sayld did not start")
        headers = {"Authorization": f"Bearer {(config / 'token').read_text().strip()}"}
        body = {"enabled": True, "system_proxy": True}
        client = httpx.Client(base_url=base, headers=headers, timeout=30, trust_env=False)
        assert client.put("/capture", json=body).json()["system_proxy"] is True
        assert mode() == "'auto'"

        first = child(sayld.pid)
        assert first
        os.kill(first, signal.SIGKILL)
        wait_for(lambda: mode() == "'manual'", "the setting was not restored")
        wait_for(lambda: mode() == "'auto'", "capture did not come back")

        orphan = child(sayld.pid)
        sayld.kill()
        sayld.wait(10)
        wait_for(lambda: mode() == "'manual'", "nothing restored it after sayld died")
        assert gsettings(env, "get", f"{SCHEMA}.http", "host") == "'corp-proxy.test'"
        client.close()
    finally:
        sayld.kill()
        if orphan:
            wait_for(lambda: not Path(f"/proc/{orphan}").exists(), "sayl-capture outlived sayld")
