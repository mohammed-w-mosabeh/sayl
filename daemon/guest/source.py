"""GuestSource: a friend's browser, which fetches ranges from the website and pushes them here.

A guest is a stranger. It is told only the link and the range, never a header, and what it
brings counts only once the finished file matches a hash the server or the person stated.
"""

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

from daemon.guest.messages import End, Failed, GuestError, Reply, message
from daemon.swarm.source import Reply as SourceReply
from daemon.swarm.source import Rule, Source, SourceError

READ_SECONDS = 20.0
WINDOW = 2 * 1024 * 1024  # Bytes a request may have on the way before they are acknowledged.
ACK_EVERY = 256 * 1024
MAX_FETCHES = 4  # Browsers allow six connections to one host.
_RANGE = re.compile(r"bytes=(\d+)-(\d+)")

Send = Callable[[dict[str, Any]], Awaitable[None]]


class _Fetch:
    def __init__(self, size: int) -> None:
        self.size = size
        self.got = 0
        self.acknowledged = 0
        self.items: asyncio.Queue[bytes | Reply | End | Failed | None] = asyncio.Queue()

    def take(self, data: bytes) -> None:
        self.got += len(data)
        if self.got > self.size or self.got - self.acknowledged > WINDOW:
            raise GuestError("more data than asked for")
        self.items.put_nowait(data)


class GuestSource(Source):
    kind = "guest"
    verify = True
    temporary = True
    max_connections = MAX_FETCHES

    def __init__(self, guest_id: str, name: str, origin: str, quota: int) -> None:
        super().__init__(f"guest:{guest_id}", name)
        self.origin = origin  # The page's, which the website has to allow.
        self.apply(Rule(enabled=True, quota=quota, period="none"))
        self.problem = "gone"
        self.fetches: dict[int, _Fetch] = {}
        self.last = 0
        self.send: Send | None = None
        self.cast_out: Callable[[], None] = lambda: None

    def arrive(self, send: Send, origin: str) -> None:
        self.send, self.origin, self.problem = send, origin, ""

    def leave(self) -> None:
        self.problem, self.send = "gone", None
        for fetch in self.fetches.values():
            fetch.items.put_nowait(None)

    def distrust(self) -> None:
        self.cast_out()

    # From the page

    def data(self, number: int, data: bytes) -> None:
        fetch = self._fetch(number)
        if fetch is not None:
            fetch.take(data)

    def said(self, found: Reply | End | Failed) -> None:
        fetch = self._fetch(found.id)
        if fetch is not None:
            fetch.items.put_nowait(found)

    def _fetch(self, number: int) -> _Fetch | None:
        """None for one that was canceled here while its bytes were on the way."""
        if number > self.last:
            raise GuestError("an answer to nothing")
        return self.fetches.get(number)

    # For Swarm

    async def _say(self, kind: str, **values: Any) -> None:
        if self.send is None:
            raise SourceError("the guest left")
        await self.send(message(kind, **values))

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[SourceReply]:
        match = _RANGE.fullmatch(headers.get("Range", ""))
        if match is None:
            raise SourceError("a guest fetches ranges only")
        start, end = map(int, match.groups())
        self.last += 1
        number, fetch = self.last, _Fetch(end - start + 1)
        self.fetches[number] = fetch
        began, finished = time.monotonic(), False

        async def body() -> AsyncIterator[bytes]:
            nonlocal finished
            owed = 0
            while True:
                item = await self._next(fetch)
                if isinstance(item, End):
                    finished = True
                    return
                if not isinstance(item, bytes):
                    finished = isinstance(item, Failed)
                    raise SourceError("the guest stopped")
                yield item
                owed += len(item)
                if owed >= ACK_EVERY:
                    fetch.acknowledged += owed
                    await self._say("ack", id=number, bytes=owed)
                    owed = 0

        try:
            await self._say("get", id=number, url=url, start=start, end=end)
            first = await self._next(fetch)
            if not isinstance(first, Reply):
                finished = isinstance(first, Failed)
                raise SourceError("the guest could not reach the server")
            self.stats.request(time.monotonic() - began)
            yield SourceReply(first.status, {}, body())
        except SourceError:
            self.stats.failure()
            raise
        finally:
            del self.fetches[number]
            if not finished:
                with contextlib.suppress(SourceError):
                    await self._say("cancel", id=number)

    async def _next(self, fetch: _Fetch) -> bytes | Reply | End | Failed:
        try:
            async with asyncio.timeout(READ_SECONDS):
                item = await fetch.items.get()
        except TimeoutError as error:
            raise SourceError("the guest went quiet") from error
        if item is None:
            raise SourceError("the guest left")
        return item
