"""sayld's side of capture: run sayl-capture, own the CA, the system proxy, and video reports.

Settings: `capture_enabled`, `capture_system_proxy` (both default false), `capture_bypass`
(extra hosts), `capture_threshold` (bytes). The system proxy only ever points at a proxy that is
listening: it is switched on after the port answers, withdrawn when sayl-capture exits for any
reason, put back once it answers again, and restored when sayld stops. If sayld itself is killed,
systemd's ExecStopPost or the orphaned sayl-capture restores it, and so does the next start.
"""

import asyncio
import contextlib
import logging
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from daemon.capture import ca, detect, pac
from daemon.capture.sysproxy import SystemProxy
from daemon.capture.trust import Report, Trust
from daemon.config import Config, Paths
from daemon.events import EventBus
from daemon.i18n import language_of, t
from daemon.store import Store, run
from daemon.watchers.notify import Notifier

log = logging.getLogger(__name__)

ENABLED = "capture_enabled"
SYSTEM_PROXY = "capture_system_proxy"
BYPASS = "capture_bypass"
AUTO_BYPASS = detect.AUTO_BYPASS
RESTART_LIMIT = 5  # Crashes within RESTART_WINDOW before giving up.
RESTART_WINDOW = 60.0
READY_TIMEOUT = 20.0

# What the person sees. `dead`: the desktop still points at a proxy that is not listening.
Health = Literal["off", "on", "degraded", "dead"]
Problem = Literal["", "starting", "failed", "proxy", "untrusted"]
MEDIA_PAGES = 50  # Pages remembered for the video bar.

Spawner = Callable[..., Any]


@dataclass
class Media:
    page_url: str
    host: str
    items: list[dict[str, Any]] = field(default_factory=list)
    updated: float = field(default_factory=time.time)


class CaptureManager:
    def __init__(
        self,
        paths: Paths,
        config: Config,
        store: Store,
        bus: EventBus,
        env: Mapping[str, str],
        spawn: Spawner = asyncio.create_subprocess_exec,
    ) -> None:
        self.paths = paths
        self.directory = ca.ca_dir(paths.data)
        self.state_dir = paths.data / "capture"
        self.config = config
        self.store = store
        self.bus = bus
        self.env = dict(env)
        self.spawn = spawn
        self.trust = Trust(Path(self.env.get("HOME") or Path.home()))
        self.proxy = SystemProxy(self.state_dir, self.env)
        self.notifier = Notifier(self._no_action)
        self.process: Any = None
        self.supervisor: asyncio.Task[None] | None = None
        self.state = "off"
        self.error = ""
        self.crashes: list[float] = []
        self.enabled = False
        self.want_proxy = False  # The person's choice; proxy.active() is what is in place.
        self.arming: asyncio.Task[None] | None = None
        self.announced: tuple[str, str] = ("off", "")
        self.media: dict[str, Media] = {}
        self.lock = asyncio.Lock()

    @staticmethod
    async def _no_action(action: str, link: str) -> None:
        return None

    # Lifecycle

    async def start(self) -> None:
        await self.notifier.start(self.env)
        try:
            if fixed := await asyncio.to_thread(ca.harden, self.directory):
                log.warning("tightened permissions on %s", ", ".join(map(str, fixed)))
        except PermissionError as error:
            log.error("CA directory is unsafe, capture stays off: %s", error)
            self.state, self.error = "failed", str(error)
            await asyncio.to_thread(self.proxy.disable)
            return
        # Only a sayld that died without stopping leaves its setting: put the original back first.
        ports = self.config.port, self.config.capture_port
        result = await asyncio.to_thread(self.proxy.repair, *ports)
        if result.applied:
            log.warning("restored a stale system proxy setting")
        settings = await run(self.store.settings)
        if settings.get(ENABLED) is True:
            await self.apply(enabled=True, system_proxy=settings.get(SYSTEM_PROXY) is True)

    async def stop(self) -> None:
        """sayld is stopping: never leave the system proxy pointing at a dead port."""
        self.want_proxy = False
        await asyncio.to_thread(self.proxy.disable)
        await self._halt()
        await self.notifier.stop()

    async def apply(self, *, enabled: bool, system_proxy: bool) -> dict[str, Any]:
        async with self.lock:
            await run(
                self.store.put_settings, {ENABLED: enabled, SYSTEM_PROXY: enabled and system_proxy}
            )
            self.enabled, self.want_proxy = enabled, enabled and system_proxy
            if not enabled:
                await asyncio.to_thread(self.proxy.disable)
                await self._halt()
                self.state, self.error = "off", ""
                return await self._announce()
            await asyncio.to_thread(ca.ensure, self.directory)
            if self.supervisor is None or self.supervisor.done():
                self.crashes = []
                self.supervisor = asyncio.create_task(self._supervise())
            if await self._wait_ready():
                await self._point_proxy()
            return await self._announce()

    async def _point_proxy(self) -> None:
        """Make the desktop's proxy match the choice. Only called while the port answers."""
        if not self.want_proxy:
            await asyncio.to_thread(self.proxy.disable)
            return
        result = await asyncio.to_thread(self.proxy.enable, self.config.capture_port, self.pac_url)
        self.error = "" if result.applied else result.detail

    async def _rearm(self) -> None:
        """After a restart: point the desktop at the proxy again, once it really listens."""
        ready = await self._wait_ready()
        async with self.lock:
            if ready and self.enabled and self.state == "running":
                await self._point_proxy()
            await self._announce()

    async def _announce(self) -> dict[str, Any]:
        """The current status, published to every client when what the person sees changed."""
        status = await asyncio.to_thread(self.status)
        seen = status["health"], status["problem"]
        if seen != self.announced:
            self.announced = seen
            self.bus.publish("capture.state", health=seen[0], problem=seen[1])
        return status

    async def _disarm(self) -> None:
        if self.arming is not None:
            self.arming.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.arming
            self.arming = None

    async def _halt(self) -> None:
        await self._disarm()
        if self.supervisor is not None:
            self.supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.supervisor
            self.supervisor = None

    async def _supervise(self) -> None:
        restarted = False
        while True:
            trusted = await asyncio.to_thread(self._trusted)
            env = {
                **self.env,
                # The child must find this daemon's files, whatever its own defaults are.
                "XDG_CONFIG_HOME": str(self.paths.config.parent),
                "XDG_DATA_HOME": str(self.paths.data.parent),
                "XDG_CACHE_HOME": str(self.paths.cache.parent),
                ca.TRUSTED_ENV: "1" if trusted else "0",
            }
            self.state = "starting"
            self.process = await self.spawn(
                sys.executable, "-m", "daemon.capture.run",
                "--daemon-port", str(self.config.port), "--port", str(self.config.capture_port),
                env=env, stdin=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
            if restarted:  # The first start is awaited, and armed, by apply().
                await self._disarm()
                self.arming = asyncio.create_task(self._rearm())
            restarted = True
            try:
                code = await self.process.wait()
            except asyncio.CancelledError:
                await self._terminate()
                raise
            # The watchdog: nothing listens now, so the desktop must not point here.
            self.state = "starting"
            await asyncio.to_thread(self.proxy.disable)
            await self._announce()
            now = time.monotonic()
            self.crashes = [at for at in self.crashes if now - at < RESTART_WINDOW] + [now]
            log.warning("sayl-capture exited with %s", code)
            if len(self.crashes) >= RESTART_LIMIT:
                self.state = "failed"
                self.error = f"sayl-capture keeps exiting (last code {code}); see capture.log"
                await asyncio.to_thread(self.proxy.disable)
                await self._announce()
                return
            await asyncio.sleep(min(10.0, 0.5 * 2 ** len(self.crashes)))

    async def _terminate(self) -> None:
        process = self.process
        if process is None or process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def _wait_ready(self) -> bool:
        deadline = time.monotonic() + READY_TIMEOUT
        while time.monotonic() < deadline:
            if self.supervisor is None or self.supervisor.done():
                break
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", self.config.capture_port)
            except OSError:
                await asyncio.sleep(0.1)
                continue
            writer.close()
            self.state = "running"
            self.error = ""
            return True
        self.state = "failed"
        self.error = self.error or f"sayl-capture did not listen on {self.config.capture_port}"
        return False

    # Proxy auto-config

    @property
    def pac_secret(self) -> str:
        return pac.secret(self.state_dir)

    @property
    def pac_url(self) -> str:
        return pac.url(self.config.port, self.pac_secret)

    async def pac_script(self) -> str:
        settings = await run(self.store.settings)
        user = settings.get(BYPASS)
        entries = [str(item) for item in user] if isinstance(user, list) else []
        bypass = [*detect.builtin_bypass(settings), *self.config.capture_passthrough, *entries]
        return pac.script(self.config.capture_port, bypass)

    # Certificate authority

    def _trusted(self) -> bool:
        authority = ca.load(self.directory)
        return bool(authority and self.trust.status(authority)["stores"])

    async def install_ca(self, system: bool) -> Report:
        authority = await asyncio.to_thread(ca.ensure, self.directory)
        report = await asyncio.to_thread(self.trust.install, authority, system=system)
        if self.supervisor is not None and not self.supervisor.done() and self.process:
            await self._terminate()  # The supervisor restarts it, now knowing the CA is trusted.
        await self._announce()
        return report

    async def uninstall(self) -> Report:
        """Restore the proxy settings, stop capturing, and remove the CA from everywhere."""
        await self.apply(enabled=False, system_proxy=False)
        authority = await asyncio.to_thread(ca.load, self.directory)
        if authority is None:
            return Report()
        report = await asyncio.to_thread(self.trust.uninstall, authority)
        if report.ok:
            await asyncio.to_thread(ca.remove, self.directory)
        return report

    def status(self) -> dict[str, Any]:
        authority = ca.load(self.directory)
        trust = self.trust.status(authority) if authority else None
        active = self.proxy.active()
        health, problem = self._health(active, trust)
        return {
            "health": health,
            "problem": problem,
            "enabled": self.enabled,
            "state": self.state,
            "error": self.error,
            "port": self.config.capture_port,
            "system_proxy": active,
            "ca": trust,
        }

    def _health(self, proxied: bool, trust: Mapping[str, object] | None) -> tuple[Health, Problem]:
        if self.state != "running":
            problem: Problem = "starting" if self.state == "starting" else "failed"
            if proxied:
                return "dead", problem
            return ("degraded", problem) if self.enabled or self.state == "failed" else ("off", "")
        if self.want_proxy and not proxied:
            return "degraded", "proxy"
        if not trust or not (trust["stores"] or trust["system"]):
            return "degraded", "untrusted"
        return "on", ""

    # Passthrough list

    async def passthrough(self) -> dict[str, Any]:
        settings = await run(self.store.settings)
        user = settings.get(BYPASS)
        kept = detect.builtin_bypass(settings)
        return {
            "builtin": [
                {"host": host, "enabled": host in kept, "locked": host in detect.API_BYPASS}
                for host in detect.DEFAULT_BYPASS
            ],
            "config": list(self.config.capture_passthrough),
            "user": [str(item) for item in user] if isinstance(user, list) else [],
            "temporary": [
                {"host": host, "until": until}
                for host, until in sorted(detect.active_bypass(settings, time.time()).items())
            ],
        }

    async def set_passthrough(self, user: Sequence[str], off: Sequence[str]) -> dict[str, Any]:
        """Replace the person's own hosts and which built-in ones are off. Raises ValueError."""
        hosts = list(dict.fromkeys(detect.clean_bypass(item) for item in user if item.strip()))
        if len(hosts) > detect.USER_BYPASS_LIMIT:
            raise ValueError(f"at most {detect.USER_BYPASS_LIMIT} hosts")
        optional = set(detect.DEFAULT_BYPASS) - set(detect.API_BYPASS)
        if unknown := set(off) - optional:
            raise ValueError(f"cannot switch off: {', '.join(sorted(unknown))}")
        values = {BYPASS: hosts, detect.BYPASS_OFF: sorted(set(off))}
        await run(self.store.put_settings, values)
        self.bus.publish("settings.updated", keys=sorted(values))
        return await self.passthrough()

    async def forget_bypass(self, host: str) -> bool:
        """Capture a temporarily bypassed host again now."""
        settings = await run(self.store.settings)
        active = detect.active_bypass(settings, time.time())
        if active.pop(host.strip().lower(), None) is None:
            return False
        await run(self.store.put_settings, {AUTO_BYPASS: active})
        self.bus.publish("settings.updated", keys=[AUTO_BYPASS])
        return True

    # Reports from sayl-capture

    def report_media(self, report: Mapping[str, Any]) -> None:
        page = str(report.get("page_url") or report.get("url") or "")
        if not page:
            return
        host = page.split("/")[2] if "://" in page else page
        entry = self.media.get(page) or Media(page, host)
        item = {key: report[key] for key in ("kind", "url", "drm", "extractor") if key in report}
        if item in entry.items:
            return
        entry.items.append(item)
        entry.updated = time.time()
        self.media[page] = entry
        if len(self.media) > MEDIA_PAGES:
            oldest = min(self.media.values(), key=lambda media: media.updated)
            self.media.pop(oldest.page_url)
        self.bus.publish("capture.detected", page_url=page, host=host, **item)

    def media_list(self) -> list[dict[str, Any]]:
        pages = sorted(self.media.values(), key=lambda media: media.updated, reverse=True)
        return [
            {"page_url": m.page_url, "host": m.host, "items": m.items, "updated": m.updated}
            for m in pages
        ]

    async def add_bypass(self, host: str, reason: str = "tls") -> bool:
        """A client refused the CA for this host: pass it through for a while.

        One pinned site is left alone for a day, and said so once. A program without the CA
        refuses every host, so those come back after minutes and without a notification each.
        """
        host = host.strip().lower()
        settings = await run(self.store.settings)
        permanent = settings.get(BYPASS)
        if not host or (isinstance(permanent, list) and host in permanent):
            return False
        now = time.time()
        active = detect.active_bypass(settings, now)
        seconds = detect.BYPASS_SECONDS.get(reason, detect.BYPASS_SECONDS["untrusted"])
        known = host in active
        active[host] = max(active.get(host, 0.0), now + seconds)
        newest = sorted(active, key=lambda name: active[name])[-detect.BYPASS_HOSTS :]
        await run(self.store.put_settings, {AUTO_BYPASS: {name: active[name] for name in newest}})
        self.bus.publish("settings.updated", keys=[AUTO_BYPASS])
        if known or reason != "tls":
            return not known
        language = language_of(settings)
        await self.notifier.inform(
            t(language, "capture.bypass.summary", host=host), t(language, "capture.bypass.body")
        )
        return True
