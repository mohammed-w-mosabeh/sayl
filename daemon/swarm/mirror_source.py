"""A mirror as a source for the scheduler, and the choice of the fastest ones."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from daemon.swarm.mirrors import MAX_METALINK, Mirror, allowed
from daemon.swarm.scheduler import REDIRECTS, Dropped, follow, redirected
from daemon.swarm.source import SECRET_HEADERS, Reply, Source, SourceError

log = logging.getLogger(__name__)

PROBE = 256 * 1024  # Enough to tell a slow mirror from a fast one, and little to waste.
PROBE_SECONDS = 5.0
ASKED = 12  # Mirrors that are tried, the best ranked first.
AT_ONCE = 4  # More would share the line and all look slow.
USED = 4
PER_MIRROR = 4  # Connections. Mirrors are run by volunteers.


class MirrorSource(Source):
    """Another server, reached over one of the person's connections: `line`. That connection's
    limit, quota and state count, and what arrives is charged to it."""

    kind = "mirror"
    verify = True
    temporary = True
    max_connections = PER_MIRROR

    def __init__(self, mirror: Mirror, line: Source, origin: str) -> None:
        host = urlsplit(mirror.url).netloc
        super().__init__(f"mirror:{mirror.url}", host)
        self.mirror = mirror
        self.line = line
        self.home = origin
        self.limiter = line.limiter
        self.quota = line.quota
        self.rule = line.rule
        self.metered = line.metered
        self.upstream = line.upstream

    @property
    def state(self) -> str:
        if self.problem:
            return self.problem
        return self.line.state if not self.line.usable else super().state

    def received(self, size: int) -> None:
        self.stats.rate.add(size)
        self.stats.total += size
        self.line.received(size)  # Counts for the quota too.

    def distrust(self) -> None:
        self.problem = "differs"
        log.warning("mirror %s served other bytes and is not used again", self.label)

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[Reply]:
        if not allowed(url, self.home):  # Also where a mirror redirects to.
            raise Dropped("redirect")
        hidden = SECRET_HEADERS | {"referer"}  # Where the person was is not its business.
        plain = {k: v for k, v in headers.items() if k.lower() not in hidden}
        began = time.monotonic()
        try:
            async with self.line.get(url, plain) as reply:
                self.stats.request(time.monotonic() - began)
                yield reply
        except SourceError:
            self.stats.failure()
            raise


@dataclass(frozen=True)
class Tried:
    source: MirrorSource
    url: str  # After redirects.
    latency: float
    rate: float  # B/s

    def seconds(self, size: int) -> float:
        return self.latency + size / max(self.rate, 1.0)


async def _try(source: MirrorSource, total: int, sample: bytes) -> Tried | None:
    """None when it cannot be reached, or has another file."""
    began = time.monotonic()
    end = min(PROBE, total)
    try:
        async with asyncio.timeout(PROBE_SECONDS):
            url, _, who, data, _ = await follow(source, source.mirror.url, {}, 0, end)
    except (Dropped, SourceError, TimeoutError) as error:
        log.info("mirror %s is not used: %s", source.label, error or "too slow")
        return None
    if who.total != total or len(data) != end or not data.startswith(sample[:end]):
        log.info("mirror %s has another file", source.label)
        return None
    took = max(time.monotonic() - began, 1e-3)
    latency = min(source.stats.latency, took)
    return Tried(source, url, latency, len(data) / max(took - latency, 1e-3))


async def small_file(line: Source, url: str) -> bytes:
    """A metalink, from the site itself. b"" when there is none."""
    home = url
    asked = {"Accept-Encoding": "identity"}
    for _ in range(REDIRECTS + 1):
        if not allowed(url, home) or (home.startswith("https:") and not url.startswith("https:")):
            return b""
        async with line.get(url, asked) as reply:
            step = redirected(url, {}, reply)
            if step is not None:
                url = step[0]
                continue
            size = reply.headers.get("content-length", "")
            if reply.status != 200 or (size.isdigit() and int(size) > MAX_METALINK):
                return b""
            data = bytearray()
            async for chunk in reply.body:
                line.received(len(chunk))
                data += chunk
                if len(data) > MAX_METALINK:
                    return b""
            return bytes(data)
    return b""


async def fastest(
    mirrors: Iterable[Mirror], line: Source, origin: str, total: int, sample: bytes
) -> list[Tried]:
    """The mirrors worth using for a file of this size, the fastest first."""
    host = urlsplit(origin).netloc
    hosts = {host}
    chosen: list[MirrorSource] = []
    for mirror in mirrors:
        where = urlsplit(mirror.url).netloc
        if where in hosts or len(chosen) >= ASKED:
            continue  # One server is one mirror, under whatever paths.
        hosts.add(where)
        chosen.append(MirrorSource(mirror, line, origin))
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(source: MirrorSource) -> Tried | None:
        async with gate:
            return await _try(source, total, sample)

    found = [tried for tried in await asyncio.gather(*map(one, chosen)) if tried is not None]
    found.sort(key=lambda tried: tried.seconds(total))
    return found[:USED]
