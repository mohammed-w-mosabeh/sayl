"""Splits one file over several sources. See "The scheduler" in DESIGN.md.

Each connection claims a chunk sized for a few seconds of its own speed. When nothing is left to
claim, it takes the tail of the slowest chunk, or races for it when the rest is too small to
split. A chunk that fails goes back at once, for whoever asks next.
"""

import asyncio
import contextlib
import logging
import math
import random
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from daemon.swarm.intervals import Intervals
from daemon.swarm.source import OVERHEAD, SECRET_HEADERS, Rate, Reply, Source, SourceError

log = logging.getLogger(__name__)

MIB = 1 << 20
MIN_CHUNK, MAX_CHUNK = MIB, 32 * MIB
METERED_CHUNK = 4 * MIB
IN_FLIGHT = 512 * 1024  # What may still arrive on a connection closed early.
CHUNK_SECONDS = 4.0
WRITE_SIZE = 256 * 1024
SMALLEST = 64 * 1024  # Not worth a request below this.
ASSUMED_RATE = float(MIB)
LONG_SECONDS = 10.0  # A source of lower priority joins when the others need longer than this.
SAMPLE = 64 * 1024
REDIRECTS = 5
GIVE_UP_SECONDS = 120.0
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)$")
REFUSED = (401, 403, 404, 410)
SAID_ONCE = ("x-linked-etag", "link", "digest", "repr-digest")  # Also on a redirect.


class FileChanged(Exception):
    """The server has another version of the file now."""


class Dropped(Exception):
    """This source cannot serve this file. The code says why."""


class SwarmFailed(Exception):
    """No source can go on. What was fetched is kept."""


@dataclass(frozen=True)
class Identity:
    """What makes two answers the same file."""

    total: int
    etag: str
    last_modified: str


def identity(status: int, headers: Mapping[str, str], start: int, end: int) -> Identity:
    """The file behind a Range answer. Raises Dropped when the range was not honoured."""
    if status in REFUSED:
        raise Dropped("refused")
    match = _CONTENT_RANGE.fullmatch(headers.get("content-range", ""))
    encoded = headers.get("content-encoding", "identity") not in ("", "identity")
    if status != 206 or match is None or encoded:
        raise Dropped("no_ranges")
    first, last, total = map(int, match.groups())
    if first != start or last != min(end, total) - 1:
        raise Dropped("no_ranges")
    return Identity(total, headers.get("etag", ""), headers.get("last-modified", ""))


def strong(who: Identity) -> bool:
    """Enough to tell a changed file from the same one."""
    return bool(who.etag and not who.etag.startswith("W/")) or bool(who.last_modified)


@dataclass
class Member:
    """One source in one download."""

    source: Source
    url: str
    headers: dict[str, str]
    limit: int  # Connections it may use now. The server can lower it.
    quota: int = 0  # Bytes it may bring to this download, 0 for no limit.
    bytes: int = 0
    dropped: str = ""
    ready: bool = False  # It has answered one range of this download.
    failures: int = 0
    not_before: float = 0.0


@dataclass(eq=False)
class Claim:
    member: Member
    start: int
    end: int
    reserved: int
    asked: int = 0  # Where the request ends, also after `end` was moved.
    position: int = 0
    rate: Rate = field(default_factory=Rate)
    task: asyncio.Task[None] | None = None
    lost: bool = False  # Another connection finished this part first.
    raced: bool = False

    @property
    def left(self) -> int:
        return self.end - self.position

    @property
    def seconds(self) -> float:
        return self.left / max(self.rate.now, 1.0)


def redirected(
    url: str, headers: dict[str, str], reply: Reply
) -> tuple[str, dict[str, str]] | None:
    """Where an answer sends us, and with which headers. None when it is not a redirect.

    A cookie or login goes only to the host it was meant for.
    """
    if reply.status not in (301, 302, 303, 307, 308) or "location" not in reply.headers:
        return None
    target = urljoin(url, reply.headers["location"])
    here, there = urlsplit(url), urlsplit(target)
    if there.scheme not in ("http", "https"):
        raise Dropped("redirect")
    if (here.scheme, here.netloc) != (there.scheme, there.netloc):
        headers = {name: v for name, v in headers.items() if name.lower() not in SECRET_HEADERS}
    return target, headers


@contextlib.asynccontextmanager
async def whole(
    source: Source, url: str, headers: Mapping[str, str]
) -> AsyncIterator[tuple[str, Reply]]:
    """All of a file in one request, which is all a link that works once allows."""
    current = dict(headers)
    for _ in range(REDIRECTS + 1):
        asked = {**current, "Range": "bytes=0-", "Accept-Encoding": "identity"}
        async with source.get(url, asked) as reply:
            step = redirected(url, current, reply)
            if step is None:
                yield url, reply
                return
            url, current = step
    raise Dropped("redirect")


async def follow(
    source: Source, url: str, headers: Mapping[str, str], start: int, end: int
) -> tuple[str, dict[str, str], Identity, bytes, Mapping[str, str]]:
    """Ask for [start, end) and follow redirects as this source sees them."""
    current = dict(headers)
    published: dict[str, str] = {}  # Hashes and mirrors named on the way: the first word counts.
    for _ in range(REDIRECTS + 1):
        asked = {**current, "Range": f"bytes={start}-{end - 1}", "Accept-Encoding": "identity"}
        async with source.get(url, asked) as reply:
            step = redirected(url, current, reply)
            if step is not None:
                for name in SAID_ONCE:
                    if name in reply.headers:
                        published.setdefault(name, reply.headers[name])
                url, current = step
                continue
            who = identity(reply.status, reply.headers, start, end)
            data = bytearray()
            async for chunk in reply.body:
                data += chunk
            source.received(len(data))
            return url, current, who, bytes(data), {**reply.headers, **published}
    raise Dropped("redirect")


class Swarm:
    def __init__(
        self,
        members: list[Member],
        file: Identity,
        done: Intervals,
        write: Callable[[bytes, int], Awaitable[None]],
        *,
        give_up_seconds: float = GIVE_UP_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.members = members
        self.file = file
        self.done = done
        self.free = Intervals([(0, file.total)])
        for start, end in done:
            self.free.remove(start, end)
        self.write = write
        self.give_up_seconds = give_up_seconds
        self.clock = clock
        self.claims: set[Claim] = set()
        self.moved = asyncio.Event()
        self.progress_at = clock()
        self.began = clock()
        self.wasted = 0
        self.unproven: dict[Source, Intervals] = {}  # What came from strangers.
        self.tasks: set[asyncio.Task[None]] = set()  # While run() is going.

    @property
    def complete(self) -> bool:
        return self.done.covers(0, self.file.total)

    @property
    def left(self) -> int:
        return self.file.total - self.done.size

    def _wake(self) -> None:
        self.moved.set()

    # Who may take what

    def _wanted(self, member: Member) -> bool:
        """A lower priority helps only while the higher ones would need long on their own."""
        priority = member.source.rule.priority
        higher = [
            other
            for other in self.members
            if other.source.rule.priority > priority and self._alive(other)
        ]
        if not higher:
            return True
        rate = sum(other.source.stats.rate.now for other in higher)
        if self.clock() - self.began < 2.0 and rate == 0:
            return False  # Give them a moment to show what they can do.
        return self.left > rate * LONG_SECONDS

    def _alive(self, member: Member) -> bool:
        return (
            not member.dropped
            and member.source.usable
            and member.failures < 3
            and self._allowance(member) > 0
        )

    def _allowance(self, member: Member) -> int:
        """How many bytes this member may still take on."""
        allowed = self.file.total
        left = member.source.quota.left
        if left is not None:
            allowed = min(allowed, left)
        flying = sum(claim.left for claim in self.claims if claim.member is member)
        if member.quota:
            allowed = min(allowed, member.quota - member.bytes - flying)
        if member.source.metered and any(
            not other.source.metered and not other.dropped and other.source.usable
            for other in self.members
        ):
            share = int(self.file.total * member.source.rule.max_share)
            allowed = min(allowed, share - member.bytes - flying)
        return allowed

    def _rate(self, member: Member) -> float:
        """What one more connection of this member brings, from what its others do."""
        mine = [claim.rate.now for claim in self.claims if claim.member is member]
        mine = [rate for rate in mine if rate > 0]
        if mine:
            return sum(mine) / len(mine)
        return member.source.stats.rate.now / max(1, member.limit) or ASSUMED_RATE

    def _take(self, member: Member, start: int, end: int) -> Claim:
        self.free.remove(start, end)
        claim = Claim(member, start, end, member.source.quota.reserve(end - start), end, start)
        self.claims.add(claim)
        return claim

    def claim(self, member: Member) -> Claim | None:
        allowed = self._allowance(member)
        if not self._wanted(member):
            return None
        rate = self._rate(member)
        largest = METERED_CHUNK if member.source.metered else MAX_CHUNK
        size = int(min(largest, max(MIN_CHUNK, rate * CHUNK_SECONDS)))
        # Near the end, smaller chunks keep every connection busy to the last second.
        size = max(MIN_CHUNK, min(size, self.free.size // max(1, self._connections())))
        first = self.free.first(min(size, allowed)) if allowed > 0 else None
        if first is not None:
            return self._take(member, *first) if min(size, allowed) >= SMALLEST else None
        return self._steal(member, rate, allowed)

    def _connections(self) -> int:
        return sum(member.limit for member in self.members if self._alive(member))

    def _steal(self, member: Member, rate: float, allowed: int) -> Claim | None:
        others = [claim for claim in self.claims if not claim.lost and claim.left > 0]
        victim = max(others, key=lambda claim: claim.seconds, default=None)
        if victim is None or allowed < SMALLEST:
            return None
        if victim.left >= 2 * MIN_CHUNK and victim.seconds > 1.0:
            theirs = max(victim.rate.now, 1.0)
            split = victim.position + max(MIN_CHUNK, int(victim.left * theirs / (theirs + rate)))
            split = max(split, victim.end - min(allowed, MAX_CHUNK))
            if victim.end - split >= SMALLEST:
                end, victim.end = victim.end, split
                return self._take(member, split, end)
            return None
        mine = member.source.stats.latency + victim.left / max(rate, 1.0)
        if (
            victim.member is not member
            and not victim.raced
            and not member.source.metered
            and victim.left <= allowed
            and victim.seconds > 2 * mine + 0.2
        ):
            victim.raced = True
            racer = self._take(member, victim.position, victim.end)
            racer.raced = True
            return racer
        return None

    def _give_back(self, claim: Claim) -> None:
        self.claims.discard(claim)
        quota = claim.member.source.quota
        quota.release(claim.reserved)
        if quota.limit and claim.position < claim.asked:
            quota.charge(min(IN_FLIGHT, claim.asked - claim.position))
        if claim.position < claim.end:
            self.free.add(claim.position, claim.end)
            for start, end in self.done:
                self.free.remove(start, end)
            for other in self.claims:
                self.free.remove(other.position, other.end)
        self._wake()

    # The connections

    async def _connection(self, member: Member, number: int) -> None:
        """One of a member's connections, until the file is complete or the member is out."""
        while not self.complete and not member.dropped:
            wait = member.not_before - self.clock()
            waiting = number > 0 and not member.ready
            claim = None
            if wait <= 0 and not waiting and number < member.limit and member.source.usable:
                claim = self.claim(member)
            if claim is None:
                self.moved.clear()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(min(max(wait, 0.05), 0.5) if wait > 0 else 0.5):
                        await self.moved.wait()
                continue
            claim.task = asyncio.create_task(self._fetch(claim))
            try:
                await asyncio.wait({claim.task})
                if not claim.task.cancelled():  # Cancelled: it was lost, and that is fine.
                    self._judge(member, claim.task.exception())
            finally:  # Also when this connection itself is cancelled.
                claim.task.cancel()
                await asyncio.gather(claim.task, return_exceptions=True)
                self._give_back(claim)

    def _judge(self, member: Member, error: BaseException | None) -> None:
        if error is None:
            member.failures = 0
        elif isinstance(error, SourceError):
            member.failures += 1
            delay = min(30.0, 0.25 * 2.0**member.failures) * random.uniform(0.5, 1)  # noqa: S311
            member.not_before = max(member.not_before, self.clock() + delay)
            log.info("swarm: %s lost a connection: %s", member.source.label, error)
        elif isinstance(error, Dropped):
            member.dropped = str(error)
            log.info("swarm: %s dropped: %s", member.source.label, error)
        else:
            raise error

    async def _fetch(self, claim: Claim) -> None:
        member, source = claim.member, claim.member.source
        start, end = claim.start, claim.end
        headers = {
            **member.headers,
            "Range": f"bytes={start}-{end - 1}",
            "Accept-Encoding": "identity",
        }
        async with source.get(member.url, headers) as reply:
            if reply.status in (429, 503):
                # The server wants fewer connections, not none.
                member.limit = max(1, member.limit // 2)
                after = reply.headers.get("retry-after", "")
                member.not_before = self.clock() + (min(float(after), 60) if after.isdigit() else 1)
                raise SourceError(f"the server said {reply.status}")
            if reply.status >= 500:
                raise SourceError(f"the server said {reply.status}")
            if source.verify:  # A browser hides most headers. A hash says it all in the end.
                if reply.status != 206:
                    raise Dropped("refused" if reply.status in REFUSED else "no_ranges")
            elif identity(reply.status, reply.headers, start, end) != self.file:
                raise FileChanged
            if not member.ready:
                member.ready = True
                self._wake()
            held = bytearray()
            async for chunk in reply.body:
                await source.limiter.acquire(len(chunk))
                source.received(len(chunk))
                paid = min(claim.reserved, math.ceil(len(chunk) * OVERHEAD))
                claim.reserved -= paid
                source.quota.release(paid)
                claim.rate.add(len(chunk))
                held += chunk
                if len(held) >= WRITE_SIZE or claim.position + len(held) >= claim.end:
                    await self._store(claim, held)
                    held = bytearray()
                    if claim.position >= claim.end:
                        return
            await self._store(claim, held)
        if claim.position < claim.end:
            raise SourceError("the connection closed early")

    async def _store(self, claim: Claim, data: bytearray) -> None:
        position = claim.position
        useful = bytes(data[: max(0, claim.end - position)])
        if not useful:
            return
        if claim.member.source.verify:  # First: a pause may come in the middle of the write.
            strange = self.unproven.setdefault(claim.member.source, Intervals())
            strange.add(position, position + len(useful))
        await self.write(useful, position)
        claim.position = position + len(useful)
        new = self.done.add(position, position + len(useful))
        claim.member.bytes += new
        self.wasted += len(useful) - new
        self.progress_at = self.clock()
        if claim.raced:
            for other in self.claims:
                if (
                    other is not claim
                    and other.task is not None
                    and self.done.covers(other.position, other.end)
                ):
                    other.lost = True
                    other.position = other.end
                    other.task.cancel()

    async def _watch(self) -> None:
        """Let go of a source the moment it is gone, and give up when nothing moves."""
        while not self.complete:
            await asyncio.sleep(0.25)
            for claim in list(self.claims):
                if not claim.member.source.usable and claim.task is not None and not claim.lost:
                    claim.lost = True
                    claim.task.cancel()
            if all(member.dropped for member in self.members):
                raise SwarmFailed(self.members[0].dropped)
            if self.clock() - self.progress_at > self.give_up_seconds:
                raise SwarmFailed("the network dropped")

    def _connect(self, member: Member) -> None:
        self.tasks.update(
            asyncio.create_task(self._connection(member, number)) for number in range(member.limit)
        )

    def join(self, member: Member) -> None:
        """Add a source, also while the download runs."""
        self.members.append(member)
        if self.tasks:
            self._connect(member)
        self._wake()

    async def run(self) -> None:
        """Returns when every byte is written."""
        if self.complete:
            return
        self.tasks = {asyncio.create_task(self._watch())}
        for member in self.members:
            self._connect(member)
        try:
            while not self.complete:
                # The timeout is for connections that joined after the wait began.
                finished, _ = await asyncio.wait(
                    self.tasks, timeout=0.5, return_when=asyncio.FIRST_COMPLETED
                )
                for task in finished:
                    self.tasks.discard(task)
                    task.result()
        finally:
            tasks, self.tasks = self.tasks, set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
