"""sayld entry point: wires the services and serves the API until SIGTERM or SIGINT."""

import asyncio
import logging
import os
import signal
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from daemon import categories
from daemon.after.service import AfterService
from daemon.api import AddDownload, Services, apply_preferences, create_app, create_download
from daemon.capture.manager import CaptureManager
from daemon.config import Config, Paths, ensure_token, load_config
from daemon.credentials import Credentials
from daemon.db import make_engine, migrate
from daemon.engines.aria2 import Aria2Engine, Seeding
from daemon.engines.base import Engine
from daemon.engines.hybrid import HybridEngine
from daemon.engines.ytdlp import YtDlpEngine
from daemon.events import EventBus
from daemon.grabber import Grabber
from daemon.guest.service import GuestService
from daemon.logs import setup_logging
from daemon.models import Download, EngineName
from daemon.net import PROXY_VARIABLES
from daemon.outbound import OutboundProxy
from daemon.phone import identity as phone_identity
from daemon.phone.service import PhoneService
from daemon.power.service import PowerService
from daemon.proxy import ProxyError
from daemon.queue import QueueManager
from daemon.scheduler import Scheduler
from daemon.store import Store
from daemon.store import run as in_thread
from daemon.swarm.engine import SwarmEngine
from daemon.swarm.manager import SourceManager
from daemon.tokens import ApiTokens
from daemon.vault import Vault, load_key
from daemon.watchers.compositor import Compositor
from daemon.watchers.service import ClipboardService
from daemon.ytdlp_overlay import STATE as YTDLP
from daemon.ytdlp_update import Updater

log = logging.getLogger(__name__)

SHUTDOWN_GRACE_SECONDS = 5


class _Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        """The daemon owns SIGTERM, so shutdown stops the engines as well."""
        yield


def default_download_dir(config: Config) -> str:
    if config.download_dir:
        return config.download_dir
    try:
        found = subprocess.run(
            ["xdg-user-dir", "DOWNLOAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return str(Path.home() / "Downloads")
    return found.stdout.strip() or str(Path.home() / "Downloads")


@dataclass
class Daemon:
    services: Services
    aria2: Aria2Engine
    hybrid: HybridEngine
    compositor: Compositor
    swarm: SwarmEngine

    async def start(self) -> None:
        await self.compositor.start()
        if self.services.tokens is not None:
            await self.services.tokens.start()
        await self.aria2.start()
        apply_preferences(self.services, await in_thread(self.services.store.settings))
        if self.services.outbound is not None:
            saved = (await in_thread(self.services.store.settings)).get("outbound_proxy", "")
            try:
                await self.services.outbound.apply(str(saved or ""))
            except ProxyError as error:
                log.warning("outbound proxy ignored: %s", error)
        if self.services.sources is not None:
            await self.services.sources.start()
        if self.services.power is not None:
            await self.services.power.start()  # Before the queue: it may have to wait.
        if self.services.after is not None:
            await self.services.after.start()  # Before the queue: downloads may complete at once.
        await self.services.queue.start()
        if self.services.scheduler is not None:
            await self.services.scheduler.start()
        if self.services.clipboard is not None:
            await self.services.clipboard.start()
        if self.services.capture is not None:
            await self.services.capture.start()
        if self.services.updater is not None:
            await self.services.updater.start()
        if self.services.phones is not None:
            await self.services.phones.start()

    async def stop(self) -> None:
        if self.services.capture is not None:
            await self.services.capture.stop()  # First: it restores the system proxy.
        if self.services.phones is not None:
            await self.services.phones.stop()
        if self.services.guests is not None:
            await self.services.guests.stop()
        if self.services.power is not None:
            await self.services.power.stop()
        await self.compositor.stop()
        if self.services.updater is not None:
            await self.services.updater.stop()
        if self.services.clipboard is not None:
            await self.services.clipboard.stop()
        if self.services.scheduler is not None:
            await self.services.scheduler.stop()
        if self.services.grabber is not None:
            await self.services.grabber.stop()
        await self.services.queue.stop()
        if self.services.after is not None:
            await self.services.after.stop()
        await self.swarm.stop()
        if self.services.sources is not None:
            await self.services.sources.stop()
        await self.aria2.stop()
        await self.hybrid.client.aclose()
        if self.services.outbound is not None:
            await self.services.outbound.stop()


async def build(paths: Paths, config: Config, env: Mapping[str, str] | None = None) -> Daemon:
    """`env` is the environment sayld runs in, passed on to its watchers and children."""
    environment = dict(os.environ if env is None else env)
    paths.create()
    token = await asyncio.to_thread(ensure_token, paths)
    await asyncio.to_thread(migrate, paths.database)
    key = await asyncio.to_thread(load_key, paths.data / "headers.key")
    store = Store(make_engine(paths.database))
    await asyncio.to_thread(store.seed_categories, categories.defaults())
    vault = Vault(key)
    bus = EventBus()
    hybrid = HybridEngine(
        store,
        connections=config.connections,
        min_bytes=config.accelerate_min_bytes,
        spool_max=config.capture_spool_max_bytes,
    )
    aria2 = Aria2Engine(paths.data, seeding=Seeding(config.bt_seed_ratio, config.bt_seed_minutes))
    engines: dict[EngineName, Engine] = {
        EngineName.ARIA2: aria2,
        EngineName.YTDLP: YtDlpEngine(),
        EngineName.HYBRID: hybrid,
    }
    sources = SourceManager(store, bus)
    swarm = SwarmEngine(
        store,
        sources.choose,
        connections=config.connections,
        min_bytes=config.accelerate_min_bytes,
        changed=sources.announce,
        segments=lambda key: in_thread(store.segments, key),
    )
    sources.busy = lambda: bool(swarm.active)
    swarm.find = sources.find
    swarm.mirror_line = sources.mirror_line
    engines[EngineName.SWARM] = swarm
    queue = QueueManager(store, vault, engines, bus, config)
    queue.credentials = Credentials(store, vault)
    await queue.credentials.load()
    default_dir = await asyncio.to_thread(default_download_dir, config)
    queue.default_dir = default_dir
    services = Services(store, vault, queue, bus, config, engines, token, default_dir, default_dir)

    async def add(link: str) -> None:
        await create_download(services, AddDownload(url=link))

    services.clipboard = ClipboardService(store, bus, add, environment)

    async def add_from_phone(link: str) -> Download:
        return await create_download(services, AddDownload(url=link))

    services.phones = PhoneService(
        store,
        bus,
        queue,
        await asyncio.to_thread(phone_identity.ensure, paths.data),
        config.phone_port,
        add_from_phone,
        environment,
    )
    services.capture = CaptureManager(paths, config, store, bus, environment)
    services.scheduler = Scheduler(store, queue, bus)
    services.grabber = Grabber()
    ytdlp = engines[EngineName.YTDLP]
    assert isinstance(ytdlp, YtDlpEngine)  # noqa: S101 - built just above
    services.outbound = OutboundProxy(aria2, ytdlp, hybrid, services.grabber)
    services.sources = sources
    services.phones.sources = sources
    services.power = PowerService(
        store, bus, queue, paths.config / "power", sources=sources, save=aria2.save
    )
    services.after = AfterService(store, bus, queue, default_dir, environment)
    finder = services.after.finder

    async def published(link: str) -> str:
        found = await finder.find(aria2.client, link, ask_again=False)
        return found.value if found else ""

    swarm.published = published
    queue.completed = services.after.completed
    queue.finishing = lambda: services.after is not None and services.after.busy
    services.tokens = ApiTokens(store, bus)
    services.guests = GuestService(bus, sources, config.guest_port)
    outbound = services.outbound
    # Binding to an interface would go around a proxy, set here or in the environment.
    by_environment = any(environment.get(name) for name in PROXY_VARIABLES)
    sources.proxied = lambda: by_environment or outbound.current is not None

    async def auto_update() -> bool:
        return (await in_thread(store.settings)).get("ytdlp_auto_update", True) is not False

    services.updater = Updater(paths.data, auto_update, index=config.ytdlp_index)
    services.outbound.updater = services.updater
    return Daemon(services, aria2, hybrid, Compositor(environment), swarm)


async def run(stop: asyncio.Event, paths: Paths | None = None) -> int:
    """Serve until the stop event, then shut everything down cleanly."""
    where = paths or Paths.from_env()
    where.create()
    setup_logging(where.log)
    if YTDLP.error:
        log.warning("%s", YTDLP.error)
    config = await asyncio.to_thread(load_config, where)
    daemon = await build(where, config)
    await daemon.start()
    server = _Server(
        uvicorn.Config(
            create_app(daemon.services),
            host=config.host,
            port=config.port,
            log_config=None,
            access_log=False,
            lifespan="off",
            # A captured download's PUT /stream lasts as long as its body. Past this, uvicorn
            # cancels it, and HybridEngine keeps the partial file for crash recovery.
            timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        )
    )
    serving = asyncio.create_task(server.serve())
    await stop.wait()
    server.should_exit = True
    await serving
    await daemon.stop()
    return 0


async def _serve() -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    return await run(stop)


def main() -> None:
    raise SystemExit(asyncio.run(_serve()))
