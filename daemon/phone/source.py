"""HelperDevice: a source that is a paired phone, which fetches over its own mobile data.

The computer cannot dial a phone, so it asks on the phone's message channel for lines, and the
phone opens them. A line carries one request at a time, then waits for the next. See "The phone as
an internet connection" in docs/PHONE_PROTOCOL.md.
"""

import asyncio
import contextlib
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from daemon.phone.messages import End, Failed, MessageError, Reply, SourceStatus, encode, parse_line
from daemon.phone.transport import DATA, Channel, ChannelClosed
from daemon.swarm.source import OVERHEAD, Quota, Rule, Source, SourceError
from daemon.swarm.source import Reply as SourceReply

LINE_SECONDS = 8.0  # For the phone to open one.
READ_SECONDS = 20.0  # Mobile data can be slow to wake.
IDLE_SECONDS = 30.0
END_SECONDS = 2.0
MAX_LINES = 4  # One mobile connection gains little from more, and each costs battery.


@dataclass
class PhoneQuota(Quota):
    """This computer's quota, and under it what the phone itself still allows."""

    ceiling: int | None = None

    @property
    def left(self) -> int | None:
        mine = super().left
        if self.ceiling is None:
            return mine
        theirs = max(0, int((self.ceiling - self.reserved) / OVERHEAD))
        return theirs if mine is None else min(mine, theirs)

    @property
    def spent(self) -> bool:
        return self.ceiling == 0 or super().spent

    def charge(self, size: int) -> None:
        super().charge(size)
        if self.ceiling is not None:  # Until the phone next says so itself.
            self.ceiling = max(0, self.ceiling - math.ceil(size * OVERHEAD))


class _Line:
    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.closed = asyncio.Event()
        self.idle_since = time.monotonic()
        self.busy = False
        self.fresh = True  # Has not carried a request yet.


class HelperDevice(Source):
    kind = "phone"
    trusted = True  # The person's own phone. Guests are another kind.
    max_connections = MAX_LINES

    def __init__(self, phone_id: str, name: str, ask: Callable[[int], Awaitable[None]]) -> None:
        super().__init__(f"phone:{phone_id}", name)
        self.ask = ask
        self.metered = True
        self.quota: PhoneQuota = PhoneQuota()
        self.status = SourceStatus(type="source", state="off")
        self.problem = "gone"
        self.lines: set[_Line] = set()
        self.idle: deque[_Line] = deque()
        self.waiting: deque[asyncio.Future[_Line]] = deque()
        self.expected = 0  # Lines asked for and not here yet: nobody may bring more.

    def apply(self, rule: Rule) -> None:
        super().apply(rule)
        self.metered = True if rule.metered is None else rule.metered

    @property
    def state(self) -> str:
        found = super().state
        if found == "no_quota" and self.quota.ceiling is not None:  # The phone's own is enough.
            if self.quota.spent:
                return "quota_used"
            return "ok" if self.stats.errors < 0.6 else "failing"
        return found

    def update(self, status: SourceStatus) -> None:
        """What the phone says about itself. Its limits win over this computer's."""
        self.status = status
        self.quota.ceiling = status.left
        self.problem = "" if status.state == "ok" else f"phone_{status.state}"
        if self.problem:
            self.drop_lines()

    def gone(self) -> None:
        self.problem = "gone"
        self.drop_lines()

    def drop_lines(self) -> None:
        for line in self.lines:
            line.closed.set()
        self.idle.clear()
        self.expected = 0
        while self.waiting:
            future = self.waiting.popleft()
            if not future.done():
                future.set_exception(SourceError("the phone left"))

    def describe(self) -> dict[str, Any]:
        said = self.status
        return {
            "battery": said.battery,
            "charging": said.charging,
            "hot": said.hot,
            "network": said.network,
            "left": self.quota.ceiling,
        }

    # Lines

    async def serve(self, channel: Channel) -> None:
        """Keep a line the phone opened until it is of no more use."""
        if self.expected <= 0:
            raise ChannelClosed("nobody asked for this line")
        self.expected -= 1
        line = _Line(channel)
        self.lines.add(line)
        self._offer(line)
        try:
            while not line.closed.is_set():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(IDLE_SECONDS / 2):
                        await line.closed.wait()
                if not line.busy and time.monotonic() - line.idle_since > IDLE_SECONDS:
                    break
        finally:
            line.closed.set()
            self.lines.discard(line)
            with contextlib.suppress(ValueError):
                self.idle.remove(line)

    def _offer(self, line: _Line) -> None:
        line.idle_since = time.monotonic()
        while self.waiting:
            future = self.waiting.popleft()
            if not future.done():
                line.busy = True
                future.set_result(line)
                return
        line.busy = False
        self.idle.append(line)

    async def _line(self) -> _Line:
        while self.idle:
            line = self.idle.pop()
            if not line.closed.is_set():
                line.busy = True
                return line
        future: asyncio.Future[_Line] = asyncio.get_running_loop().create_future()
        self.waiting.append(future)
        try:
            self.expected += 1
            await self.ask(1)
            async with asyncio.timeout(LINE_SECONDS):
                return await future
        except (ChannelClosed, TimeoutError) as error:
            self.expected = max(0, self.expected - 1)
            raise SourceError("the phone did not open a line") from error
        except asyncio.CancelledError:
            if future.done() and not future.cancelled() and future.exception() is None:
                self._offer(future.result())  # It came just as nobody wanted it any more.
            raise
        finally:
            future.cancel()  # Changes nothing when it is done.

    async def _start(self, url: str, headers: Mapping[str, str]) -> tuple[_Line, Reply]:
        request = encode("get", url=url, headers=dict(headers))
        while True:
            line = await self._line()
            retry = not line.fresh  # The phone may have closed a line that waited.
            line.fresh = False
            try:
                await line.channel.send(request)
                kind, data = await self._receive(line)
                found = parse_line(data) if kind != DATA else None
            except ChannelClosed as error:
                line.closed.set()
                if retry:
                    continue
                raise SourceError(str(error)) from error
            except MessageError as error:
                line.closed.set()
                raise SourceError(str(error)) from error
            except BaseException:
                line.closed.set()
                raise
            if isinstance(found, Reply):
                return line, found
            if isinstance(found, Failed):
                self._offer(line)
                raise SourceError(f"the phone could not fetch it ({found.code})")
            line.closed.set()
            raise SourceError("the phone gave no answer")

    async def _receive(self, line: _Line, seconds: float = READ_SECONDS) -> tuple[int, bytes]:
        """The next frame, or an error as soon as the line is given up elsewhere."""
        reading = asyncio.ensure_future(line.channel.receive())
        closing = asyncio.ensure_future(line.closed.wait())
        try:
            await asyncio.wait(
                {reading, closing}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if reading.done():
                return reading.result()
            raise SourceError("the phone left" if closing.done() else "the phone went quiet")
        finally:
            for task in (reading, closing):
                task.cancel()
            await asyncio.gather(reading, closing, return_exceptions=True)

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[SourceReply]:
        began = time.monotonic()
        try:
            line, head = await self._start(url, headers)
        except SourceError:
            self.stats.failure()
            raise
        self.stats.request(time.monotonic() - began)
        body = _Body(self, line, head.headers.get("content-length", ""))
        try:
            yield SourceReply(head.status, head.headers, body.read())
        except SourceError:
            self.stats.failure()
            raise
        finally:
            await body.finish()


class _Body:
    """The bytes of one answer. A line is used again only when it was read to its end."""

    def __init__(self, device: HelperDevice, line: _Line, length: str) -> None:
        self.device = device
        self.line = line
        self.expected = int(length) if length.isdigit() else -1
        self.got = 0
        self.ended = False

    async def read(self) -> AsyncIterator[bytes]:
        while not self.ended:
            data = await self._next(READ_SECONDS)
            if data:
                yield data

    async def _next(self, seconds: float) -> bytes:
        try:
            kind, data = await self.device._receive(self.line, seconds)
            if kind == DATA:
                self.got += len(data)
                if 0 <= self.expected < self.got:
                    raise SourceError("the phone sent too much")
                return data
            found = parse_line(data)
        except (ChannelClosed, MessageError) as error:
            raise SourceError(str(error)) from error
        if isinstance(found, Failed):
            raise SourceError(f"the phone stopped ({found.code})")
        if not isinstance(found, End):
            raise SourceError("the phone broke the order of messages")
        self.ended = True
        return b""

    async def finish(self) -> None:
        # Whoever had enough bytes stopped reading just before the end was said.
        if not self.ended and self.got == self.expected and not self.line.closed.is_set():
            with contextlib.suppress(SourceError):
                await self._next(END_SECONDS)
        if self.ended and not self.line.closed.is_set():
            self.device._offer(self.line)
        else:
            self.line.closed.set()
