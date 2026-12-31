"""The list of sources: finds them, applies the person's rules, counts their bytes, and decides
which ones a download gets."""

import asyncio
import contextlib
import ipaddress
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from daemon.engines.base import SwarmOptions
from daemon.events import EventBus
from daemon.store import Store, run
from daemon.swarm import interfaces, netlink
from daemon.swarm.interfaces import Snapshot, same_upstream
from daemon.swarm.local import LocalInterface
from daemon.swarm.source import Rule, Source, SourceError

log = logging.getLogger(__name__)

MODES = ("auto", "always", "off")
SETTING, USAGE = "swarm", "swarm_usage"
REFRESH_SECONDS = 30.0  # NetworkManager's metered flag has no kernel event.
SETTLE_SECONDS = 1.0
TICK_SECONDS = 1.0
ECHO_SECONDS = 3600.0
_KEY = re.compile(r"(mac:([0-9a-f]{2}:){5}[0-9a-f]{2}|if:[^\s/]{1,15}|[a-z]+:[A-Za-z0-9_-]{1,64})")


@dataclass
class Settings:
    mode: str = "auto"
    echo_url: str = ""  # Opt-in: asked through each source for its public address.
    rules: dict[str, Rule] = field(default_factory=dict)
    mirrors: bool = True  # Fetch from the mirrors a site names, too.


def parse_settings(value: Any) -> Settings:
    """From the database or a person. Raises ValueError with a sentence."""
    if not isinstance(value, Mapping):
        raise ValueError("swarm must be an object")
    mode, echo = value.get("mode", "auto"), value.get("echo_url", "")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if not isinstance(echo, str) or (echo and not echo.startswith(("https://", "http://"))):
        raise ValueError("echo_url must be a web address")
    rules, mirrors = value.get("rules", {}), value.get("mirrors", True)
    if not isinstance(rules, Mapping) or len(rules) > 200:
        raise ValueError("rules must be an object")
    if not isinstance(mirrors, bool):
        raise ValueError("mirrors must be true or false")
    parsed = {key: parse_rule(key, rule) for key, rule in rules.items()}
    return Settings(mode, echo, parsed, mirrors)


def parse_rule(key: str, value: Any) -> Rule:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError(f"not a source: {key!r}")
    if not isinstance(value, Mapping):
        raise ValueError("a rule must be an object")
    known = {item.name for item in fields(Rule)}
    rule = Rule(**{name: item for name, item in value.items() if name in known})
    for name in ("enabled", "metered"):
        if getattr(rule, name) not in (None, True, False):
            raise ValueError(f"{name} must be true, false, or null")
    for name, top in (("priority", 9), ("cap", 1 << 50), ("quota", 1 << 50)):
        number = getattr(rule, name)
        if not isinstance(number, int) or isinstance(number, bool) or not 0 <= number <= top:
            raise ValueError(f"{name} must be a whole number from 0 to {top}")
    if rule.period not in ("day", "month", "none"):
        raise ValueError("period must be day, month, or none")
    if not isinstance(rule.max_share, int | float) or not 0 < rule.max_share <= 1:
        raise ValueError("max_share must be above 0 and at most 1")
    return rule


async def look() -> Snapshot:
    def read() -> tuple[list[netlink.Link], list[netlink.InterfaceAddress], list[netlink.Route]]:
        return netlink.links(), netlink.addresses(), netlink.routes()

    links, addresses, routes = await asyncio.to_thread(read)
    names = [link.name for link in links if interfaces.classify(link) != "virtual"]
    managed = await interfaces.network_manager(names)
    return await asyncio.to_thread(interfaces.build, links, addresses, routes, managed)


class SourceManager:
    def __init__(
        self,
        store: Store,
        bus: EventBus,
        *,
        look: Callable[[], Awaitable[Snapshot]] = look,
        proxied: Callable[[], bool] = lambda: False,
        busy: Callable[[], bool] = lambda: False,
    ) -> None:
        self.store = store
        self.bus = bus
        self.look = look
        self.proxied = proxied  # An outbound proxy is set: every byte belongs in it.
        self.busy = busy
        self.settings = Settings()
        self.snapshot = Snapshot()
        self.local: dict[str, LocalInterface] = {}
        self.others: dict[str, Source] = {}  # Phones and guests register here.
        self.public: dict[str, str] = {}
        self.usage: dict[str, Any] = {}
        self.saved_usage: dict[str, Any] = {}
        self.tasks: list[asyncio.Task[None]] = []
        self.allowed: str | list[str] = "all"  # What the timetable allows now.

    @property
    def sources(self) -> list[Source]:
        ordered = sorted(
            self.local.values(), key=lambda s: (not s.interface.primary, s.interface.metric)
        )
        return [*ordered, *self.others.values()]

    async def start(self) -> None:
        stored = await run(self.store.settings)
        try:
            self.settings = parse_settings(stored.get(SETTING, {}))
        except (ValueError, TypeError) as error:
            log.warning("swarm settings ignored: %s", error)
        usage = stored.get(USAGE, {})
        self.usage = dict(usage) if isinstance(usage, Mapping) else {}
        await self.refresh()
        self.tasks = [
            asyncio.create_task(self._follow_kernel()),
            asyncio.create_task(self._tick()),
        ]

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        await self._save_usage()
        for source in self.sources:
            await source.close()

    async def refresh(self) -> None:
        try:
            self.snapshot = await self.look()
        except OSError as error:
            log.warning("cannot read the network interfaces: %s", error)
            return
        present = {}
        for interface in self.snapshot.interfaces:
            source = self.local.get(interface.key)
            if source is None:
                source = LocalInterface(interface)
                self._adopt(source)
            source.update(interface)
            present[interface.key] = source
        for key, source in self.local.items():
            if key not in present:
                source.problem = "gone"  # A download may still hold it.
        self.local = present
        self.announce()

    def permits(self, source: Source, allowed: str | list[str] | None = None) -> bool:
        """May it be used at this hour? Guests only help, so they follow the others."""
        rule = self.allowed if allowed is None else allowed
        if rule == "all" or source.temporary:
            return True
        return not source.metered if rule == "unmetered" else source.key in rule

    def permit(self, allowed: str | list[str]) -> None:
        if allowed != self.allowed:
            self.allowed = allowed
            self.announce()

    def main_allowed(self, allowed: str | list[str]) -> bool:
        """Most downloads take the main connection, whatever Swarm does."""
        main = next((s for s in self.local.values() if s.interface.primary), None)
        return main is None or self.permits(main, allowed)

    def _adopt(self, source: Source) -> None:
        source.permitted = self.permits
        if source.temporary:
            return
        source.apply(self.settings.rules.get(source.key, Rule()))
        kept = self.usage.get(source.key)
        if isinstance(kept, Mapping):
            source.quota.name = str(kept.get("name", ""))
            source.quota.used = int(kept.get("used", 0))
        source.quota.roll()

    def register(self, source: Source) -> None:
        self._adopt(source)
        self.others[source.key] = source
        self.announce()

    def unregister(self, key: str) -> None:
        source = self.others.pop(key, None)
        if source is not None:
            source.problem = "gone"
            self._count(source)  # It may come back before the next save.
            self.announce()

    def find(self, name: str) -> Source | None:
        return next((item for item in self.sources if name in (item.key, item.label)), None)

    def _count(self, source: Source) -> None:
        if source.temporary:
            return
        source.quota.roll()
        self.usage[source.key] = {"name": source.quota.name, "used": source.quota.used}

    async def _follow_kernel(self) -> None:
        events = netlink.changes()
        pending = asyncio.ensure_future(anext(events))
        try:
            while True:
                finished, _ = await asyncio.wait({pending}, timeout=REFRESH_SECONDS)
                if finished:
                    pending = asyncio.ensure_future(anext(events))
                    await self.refresh()  # At once: a cable that is out stops serving now.
                    await asyncio.sleep(SETTLE_SECONDS)
                await self.refresh()
                await self._ask_public()
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            await events.aclose()  # type: ignore[attr-defined]

    async def _tick(self) -> None:
        count = 0
        while True:
            await asyncio.sleep(TICK_SECONDS)
            count += 1
            if self.busy():
                self.announce()
                if count % 5 == 0:
                    await self._save_usage()

    async def _save_usage(self) -> None:
        for source in self.sources:
            self._count(source)
        if self.usage != self.saved_usage:
            self.saved_usage = dict(self.usage)
            await run(self.store.put_settings, {USAGE: self.usage})

    async def _ask_public(self) -> None:
        """Two lines with one public address are one line, whatever the routers look like."""
        url = self.settings.echo_url
        if not url:
            self.public.clear()
            return
        for source in self.local.values():
            if source.key in self.public or not source.usable:
                continue
            with contextlib.suppress(SourceError, ValueError, TimeoutError):
                async with asyncio.timeout(10), source.get(url, {}) as reply:
                    data = b""
                    async for chunk in reply.body:
                        data += chunk
                        if len(data) > 256:
                            break
                    self.public[source.key] = str(ipaddress.ip_address(data.decode().strip()))

    def one_line(self, one: Source, other: Source) -> bool:
        mine, theirs = self.public.get(one.key), self.public.get(other.key)
        if mine and theirs:
            return mine == theirs
        if isinstance(one, LocalInterface) and isinstance(other, LocalInterface):
            return same_upstream(one.upstream, other.upstream)
        return bool(one.upstream) and one.upstream == other.upstream

    def choose(
        self, options: SwarmOptions, headers: Mapping[str, str], resuming: bool = False
    ) -> tuple[list[Source], str]:
        """The sources for a download, the main one first, or none and a short reason."""
        mode = {"on": "always", "off": "off"}.get(options.mode, self.settings.mode)
        everyone = [s for s in self.sources if s.usable and s.may_carry(headers)]
        # Guests only help: somebody of our own has to say what the file is.
        usable = [s for s in everyone if not s.verify]
        guests = [
            s
            for s in everyone
            if s.verify
            and (not options.sources or s.label in options.sources or s.key in options.sources)
        ]
        named = [s for s in usable if s.label in options.sources or s.key in options.sources]
        if resuming:  # It has to go on with whatever is there.
            pool = named or usable
            if self.snapshot.vpn or self.proxied():
                return [], "vpn" if self.snapshot.vpn else "proxy"
            helpers = guests if pool and mode != "off" else []
            return [*pool, *helpers], "" if pool else "one_source"
        if mode == "off":
            return [], "off"
        if self.proxied():
            return [], "proxy"
        if self.snapshot.vpn:
            return [], "vpn"
        if options.sources:
            several = named and len(named) + len(guests) > 1
            return ([*named, *guests], "") if several else ([], "one_source")
        if mode == "always":
            several = usable and len(usable) + len(guests) > 1
            return ([*usable, *guests], "") if several else ([], "one_source")
        distinct: list[Source] = []
        for source in usable:
            if not source.metered and not any(self.one_line(source, one) for one in distinct):
                distinct.append(source)
        if len(distinct) < 2 and guests and usable:  # Inviting them was asking for their help.
            return [*(distinct or usable[:1]), *guests], ""
        if len(distinct) < 2:
            plain = [source for source in usable if not source.metered]
            return [], "shared_line" if len(plain) > 1 else "one_source"
        # Metered ones here were switched on by hand and have a quota: they are boosters.
        return [*distinct, *(source for source in usable if source.metered), *guests], ""

    def mirror_line(self, options: SwarmOptions) -> Source | None:
        """The connection to reach mirrors over. None when mirrors are not to be used. A metered
        line, or one with a quota for this download, is left alone: which server sends the bytes
        does not make them cheaper."""
        if not self.settings.mirrors or options.mode == "off" or options.through:
            return None
        if self.proxied() or self.snapshot.vpn:
            return None  # A bound socket would go around it.
        named = options.sources
        for source in self.sources:
            wanted = not named or source.label in named or source.key in named
            capped = source.label in options.quotas or source.key in options.quotas
            if wanted and source.trusted and source.usable and not (source.metered or capped):
                return source
        return None

    # For the API

    async def configure(self, changes: Mapping[str, Any]) -> None:
        """Merge a change into the settings. Raises ValueError and changes nothing."""
        current: dict[str, Any] = asdict(self.settings)
        rules = changes.get("rules", {})
        if not isinstance(rules, Mapping):
            raise ValueError("rules must be an object")
        merged = {
            **current,
            **{k: v for k, v in changes.items() if k in ("mode", "echo_url", "mirrors")},
        }
        merged["rules"] = dict(current["rules"])
        passing: list[tuple[Source, Rule]] = []
        for key, rule in rules.items():
            if not isinstance(rule, Mapping):
                raise ValueError("a rule must be an object")
            guest = self.others.get(key)
            if guest is not None and guest.temporary:
                passing.append((guest, parse_rule(key, {**asdict(guest.rule), **rule})))
                continue
            merged["rules"][key] = {**merged["rules"].get(key, {}), **rule}
        settings = parse_settings(merged)
        await run(self.store.put_settings, {SETTING: asdict(settings)})
        if settings.echo_url != self.settings.echo_url:
            self.public.clear()
        self.settings = settings
        for guest, changed in passing:
            guest.apply(changed)
        for source in self.sources:
            if source.temporary:
                continue
            source.apply(settings.rules.get(source.key, Rule()))
            if isinstance(source, LocalInterface):
                source.update(source.interface)
        self.announce()

    async def reset_usage(self, key: str) -> bool:
        source = next((item for item in self.sources if item.key == key), None)
        if source is None:
            return False
        source.quota.used = 0
        await self._save_usage()
        self.announce()
        return True

    def describe(self) -> dict[str, Any]:
        rows = []
        for source in self.sources:
            shared = next(
                (o.label for o in self.sources if o is not source and self.one_line(source, o)), ""
            )
            rows.append(
                {
                    "key": source.key,
                    "name": source.label,
                    "kind": source.interface.kind
                    if isinstance(source, LocalInterface)
                    else source.kind,
                    "state": source.state,
                    "metered": source.metered,
                    "enabled": source.enabled,
                    "primary": isinstance(source, LocalInterface) and source.interface.primary,
                    "shares_line_with": shared,
                    "speed": int(source.stats.rate.now),
                    "latency_ms": int(source.stats.latency * 1000),
                    "bytes": source.stats.total,
                    "used": source.quota.used,
                    "rule": asdict(source.rule),
                    "phone": source.describe(),
                }
            )
        chosen, reason = self.choose(SwarmOptions(), {})
        return {
            "mode": self.settings.mode,
            "echo_url": self.settings.echo_url,
            "mirrors": self.settings.mirrors,
            "active": bool(chosen),
            "reason": reason,
            "speed": sum(row["speed"] for row in rows),
            "sources": rows,
        }

    def announce(self) -> None:
        self.bus.publish("sources.updated", **self.describe())
