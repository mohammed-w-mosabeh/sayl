"""The aria2c process: what sayld does when it does not behave."""

import signal
import socket
import time
from pathlib import Path

import pytest

from daemon.engines.aria2 import Aria2Engine
from tests.stack import free_port


async def test_stopping_does_not_wait_for_a_stuck_aria2(tmp_path: Path) -> None:
    """A busy disk can hold aria2c up for long. sayld must still stop, and not leave it behind."""
    engine = Aria2Engine(tmp_path)
    await engine.start()
    process = engine.process
    assert process is not None
    process.send_signal(signal.SIGSTOP)
    started = time.monotonic()
    await engine.stop()
    assert time.monotonic() - started < 12
    assert process.poll() is not None


@pytest.mark.parametrize("listening", [True, False], ids=["a server", "a connection"])
async def test_a_port_taken_meanwhile_is_not_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listening: bool
) -> None:
    """aria2c does not exit when its port is gone, it runs on without one."""
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        if listening:
            other.listen()
        ports = iter([other.getsockname()[1], free_port()])
        monkeypatch.setattr("daemon.engines.aria2._free_port", lambda: next(ports))
        monkeypatch.setattr("daemon.engines.aria2.CONNECT_SECONDS", 2.0)
        engine = Aria2Engine(tmp_path)
        await engine.start()
        try:
            assert "version" in await engine.rpc("aria2.getVersion")
        finally:
            await engine.stop()
