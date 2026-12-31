"""What the scheduler knows about a way to reach the internet. It never sees an interface."""

import math
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from daemon.engines.limiter import Limiter

SECRET_HEADERS = frozenset({"cookie", "authorization", "proxy-authorization"})
RATE_SECONDS = 3.0
OVERHEAD = 1.04  # Bytes a provider counts for each byte of a file: TCP, IP and TLS headers.
PERIODS = ("day", "month", "none")


class SourceError(Exception):
    """This source could not deliver: a network problem, not an answer from the server."""


@dataclass
class Rule:
    """What the person decided about one source. None means "as Sayl thinks best"."""

    enabled: bool | None = None
    metered: bool | None = None
    priority: int = 5  # 0-9. A lower one joins only when the higher ones need long.
    cap: int = 0  # B/s, 0 for none.
    quota: int = 0  # Bytes per period, 0 for none. A metered source needs one.
    period: str = "month"
    max_share: float = 0.5  # Of one file, for a metered source.


class Rate:
    """An exponentially weighted average of bytes per second."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.value = 0.0
        self.at = clock()
        self.started: float | None = None

    def _decay(self) -> None:
        now = self.clock()
        self.value *= math.exp((self.at - now) / RATE_SECONDS)
        self.at = now

    def add(self, size: int) -> None:
        self._decay()
        if self.started is None or self.value < 1.0:
            self.started = self.at
        self.value += size / RATE_SECONDS

    @property
    def now(self) -> float:
        self._decay()
        if self.started is None:
            return 0.0
        # Young averages are too low by a known factor.
        age = max(self.at - self.started, 0.25)
        return self.value / (1.0 - math.exp(-age / RATE_SECONDS))


def period_name(period: str, now: datetime) -> str:
    return {"day": f"{now:%Y-%m-%d}", "month": f"{now:%Y-%m}"}.get(period, "always")


@dataclass
class Quota:
    """Bytes used in the current period. What is asked for is reserved first, so the limit is
    never passed by requests already on their way."""

    limit: int = 0
    period: str = "month"
    used: int = 0
    name: str = ""
    reserved: int = 0

    def roll(self, now: datetime | None = None) -> None:
        current = period_name(self.period, now or datetime.now().astimezone())
        if current != self.name:
            self.name, self.used = current, 0

    @property
    def left(self) -> int | None:
        """File bytes that may still be asked for. None without a limit."""
        if self.limit <= 0:
            return None
        self.roll()
        return max(0, int((self.limit - self.used - self.reserved) / OVERHEAD))

    @property
    def spent(self) -> bool:
        self.roll()
        return 0 < self.limit <= self.used

    def reserve(self, size: int) -> int:
        amount = math.ceil(size * OVERHEAD)
        self.reserved += amount
        return amount

    def release(self, amount: int) -> None:
        self.reserved = max(0, self.reserved - amount)

    def charge(self, size: int) -> None:
        self.roll()
        self.used += math.ceil(size * OVERHEAD)


@dataclass
class Reply:
    status: int
    headers: Mapping[str, str]  # Lowercase names.
    body: AsyncIterator[bytes]


@dataclass
class Stats:
    rate: Rate = field(default_factory=Rate)
    latency: float = 0.0
    errors: float = 0.0  # The recent share of requests that failed, 0 to 1.
    total: int = 0  # Bytes since sayld started.

    def request(self, seconds: float) -> None:
        self.latency = seconds if self.latency == 0 else 0.7 * self.latency + 0.3 * seconds
        self.errors *= 0.8

    def failure(self) -> None:
        self.errors = 0.8 * self.errors + 0.2


class Source(ABC):
    kind = "source"
    trusted = False  # May it carry the person's cookies and logins?
    verify = False  # A stranger's: what it brings has to match a hash of the whole file.
    temporary = False  # Its rules and usage end with it.
    origin = ""  # Of a guest's page: websites decide by it.
    max_connections = 64  # In one download, whatever the settings say.

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label
        self.rule = Rule()
        self.metered = False
        self.stats = Stats()
        self.limiter = Limiter()
        self.quota = Quota()
        self.problem = ""  # Why it cannot be used now, as a short code. "" when it can.
        self.permitted: Callable[[Source], bool] = lambda source: True  # By the timetable.
        self.upstream = key  # Sources with the same value share one internet connection.

    def apply(self, rule: Rule) -> None:
        self.rule = rule
        self.limiter.set_rate(rule.cap)
        self.quota.limit, self.quota.period = rule.quota, rule.period

    @property
    def enabled(self) -> bool:
        if self.rule.enabled is None:
            return not self.metered
        return self.rule.enabled

    @property
    def state(self) -> str:
        """A short code for the interface: ok, off, no_quota, quota_used, or the problem."""
        if self.problem:
            return self.problem
        if not self.enabled:
            return "off"
        if not self.permitted(self):
            return "not_now"
        if self.metered and self.rule.quota <= 0:
            return "no_quota"
        if self.quota.spent:
            return "quota_used"
        return "ok" if self.stats.errors < 0.6 else "failing"

    @property
    def usable(self) -> bool:
        return self.state in ("ok", "failing")

    def received(self, size: int) -> None:
        self.stats.rate.add(size)
        self.stats.total += size
        self.quota.charge(size)

    def distrust(self) -> None:  # noqa: B027 - nothing to do for most.
        """It brought bytes that are not the file's."""

    def may_carry(self, headers: Mapping[str, str]) -> bool:
        return self.trusted or not any(name.lower() in SECRET_HEADERS for name in headers)

    def describe(self) -> dict[str, Any] | None:
        """What a phone knows about itself. None for other kinds."""
        return None

    @abstractmethod
    def get(self, url: str, headers: Mapping[str, str]) -> AbstractAsyncContextManager[Reply]:
        """One GET, without following redirects. Raises SourceError for a network problem."""

    async def close(self) -> None:
        """Drop idle connections."""
        return None
