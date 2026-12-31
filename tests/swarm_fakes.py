"""Sources made of memory, with a speed and a will to fail."""

import asyncio
import random
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from daemon.swarm.source import Reply, Source, SourceError

MIB = 1 << 20


def content(size: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(size)


class FakeSource(Source):
    kind = "fake"
    trusted = True

    def __init__(self, name: str, data: bytes, rate: float = 20 * MIB, **headers: str) -> None:
        super().__init__(f"if:{name}", name)
        self.data = data
        self.rate = rate  # Of the whole line, shared by its connections.
        self.answer = {"etag": '"v1"', **headers}
        self.status = 0  # Anything else is answered instead of the file.
        self.dead = False  # Errors at once, also in the middle of an answer.
        self.stalled = False  # Accepts, then says nothing.
        self.requests: list[tuple[int, int]] = []
        self.seen: list[Mapping[str, str]] = []
        self.sent = 0
        self.free_at = 0.0

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[Reply]:
        await asyncio.sleep(0.002)
        self.stats.request(0.002)
        self.seen.append(headers)
        if self.dead:
            self.stats.failure()
            raise SourceError("unplugged")
        first, last = headers["Range"].removeprefix("bytes=").split("-")
        start, end = int(first), min(int(last) + 1, len(self.data))
        self.requests.append((start, end))
        if self.status:
            yield Reply(self.status, {}, self._nothing())
            return
        span = f"bytes {start}-{end - 1}/{len(self.data)}"
        yield Reply(206, {**self.answer, "content-range": span}, self._body(start, end))

    async def _nothing(self) -> AsyncIterator[bytes]:
        for item in ():
            yield item

    async def _body(self, start: int, end: int) -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        for offset in range(start, end, 64 * 1024):
            while self.stalled:
                await asyncio.sleep(0.05)
            if self.dead:
                self.stats.failure()
                raise SourceError("unplugged")
            piece = self.data[offset : min(offset + 64 * 1024, end)]
            self.free_at = max(self.free_at, loop.time()) + len(piece) / self.rate
            await asyncio.sleep(max(0, self.free_at - loop.time()))
            self.sent += len(piece)
            yield piece
