"""A real sayld on a real socket, in this event loop. Only the origin is a test double."""

import asyncio
import contextlib
import os
import random
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import uvicorn

from daemon.api import create_app
from daemon.config import Config, Paths
from daemon.main import Daemon, build
from daemon.phone.mdns import Discovery
from daemon.phone.transport import Lan, TlsTransport
from daemon.power.battery import UPower
from daemon.swarm.interfaces import Snapshot

_given: set[int] = set()


def free_port() -> int:
    """A port to listen on later. It is below the range the kernel gives to outgoing connections,
    where one could take it before the test does."""
    while True:
        port = random.randrange(20000, 32768)
        with socket.socket() as probe, contextlib.suppress(OSError):
            probe.bind(("127.0.0.1", port))
            if port not in _given:
                _given.add(port)
                return port


@dataclass
class Stack:
    daemon: Daemon
    client: httpx.AsyncClient
    port: int
    downloads: Path


async def _no_interfaces() -> Snapshot:
    return Snapshot()


@asynccontextmanager
async def running_stack(
    root: Path,
    look: Callable[[], Awaitable[Snapshot]] = _no_interfaces,
    lan: Callable[[], list[Lan]] = list,
    **overrides: object,
) -> AsyncIterator[Stack]:
    paths = Paths.from_env({"HOME": str(root)})
    values = {"connections": 4, "accelerate_min_bytes": 1024, "download_dir": str(root / "out")}
    port = free_port()
    values["port"], values["capture_port"] = port, free_port()  # Children dial config.port.
    values["phone_port"], values["guest_port"] = free_port(), free_port()
    # Children, trust stores, and the trash see only the test home.
    env = {**os.environ, "HOME": str(root), "XDG_DATA_HOME": str(root / ".local/share")}
    daemon = await build(paths, Config(**{**values, **overrides}), env)  # type: ignore[arg-type]
    if daemon.services.sources is not None:
        daemon.services.sources.look = look  # Never this machine's real connections.
    phones = daemon.services.phones
    if phones is not None:  # Neither this machine's network nor its Avahi.
        assert isinstance(phones.transport, TlsTransport)
        phones.transport.lan = lan
        phones.discovery = Discovery(f"unix:path={root}/no-bus")
    if daemon.services.power is not None:  # Nor this machine's battery.
        daemon.services.power.reader = UPower(f"unix:path={root}/no-bus")
    if daemon.services.guests is not None:
        daemon.services.guests.lan = lan
    await daemon.start()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(daemon.services),
            host="127.0.0.1",
            port=port,
            log_config=None,
            lifespan="off",
        )
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    headers = {"Authorization": f"Bearer {daemon.services.token}"}
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=30)
    try:
        yield Stack(daemon, client, port, root / "out")
    finally:
        await client.aclose()
        server.should_exit = True
        await serving
        await daemon.stop()
