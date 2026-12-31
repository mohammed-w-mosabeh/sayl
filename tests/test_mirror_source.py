"""Mirrors as sources: which are chosen, and what they are never given."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import pytest

from daemon.swarm.intervals import Intervals
from daemon.swarm.mirror_source import PROBE, MirrorSource, fastest
from daemon.swarm.mirrors import Mirror
from daemon.swarm.scheduler import Dropped, Identity, Member, Swarm
from daemon.swarm.source import Reply
from tests.swarm_fakes import MIB, FakeSource, content

HOME = "https://home.example/a.iso"
DATA = content(8 * MIB)
SAMPLE = DATA[: 64 * 1024]


class Line(FakeSource):
    """One connection to the internet, with a server behind each host name."""

    def __init__(self, **servers: FakeSource) -> None:
        super().__init__("wlan0", b"")
        self.servers = {f"{name}.example": server for name, server in servers.items()}
        self.moved: dict[str, str] = {}
        self.given: list[tuple[str, Mapping[str, str]]] = []

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[Reply]:
        self.given.append((url, headers))
        if url in self.moved:
            yield Reply(302, {"location": self.moved[url]}, self._nothing())
            return
        async with self.servers[url.split("/")[2]].get(url, headers) as reply:
            yield reply


def mirror(name: str) -> Mirror:
    return Mirror(f"https://{name}.example/a.iso")


async def test_the_fastest_come_first_and_wrong_ones_are_left_out() -> None:
    line = Line(
        slow=FakeSource("slow", DATA, rate=2 * MIB),
        fast=FakeSource("fast", DATA, rate=40 * MIB),
        other=FakeSource("other", content(8 * MIB, seed=2)),
        short=FakeSource("short", DATA[:-1]),
        gone=FakeSource("gone", DATA),
        dead=FakeSource("dead", DATA),
    )
    line.servers["gone.example"].status = 404
    line.servers["dead.example"].dead = True
    names = ("slow", "other", "short", "gone", "dead", "fast", "home")
    found = await fastest(map(mirror, names), line, HOME, len(DATA), SAMPLE)
    assert [tried.source.label for tried in found] == ["fast.example", "slow.example"]
    assert line.stats.total >= 2 * PROBE  # Charged to the connection.


async def test_a_mirror_gets_no_cookie_and_cannot_lead_home() -> None:
    line = Line(m=FakeSource("m", DATA))
    source = MirrorSource(mirror("m"), line, HOME)
    asked = {"Range": "bytes=0-9", "Cookie": "a=b", "Authorization": "x", "Referer": HOME}
    async with source.get("https://m.example/a.iso", asked):
        pass
    assert dict(line.given[0][1]) == {"Range": "bytes=0-9"}
    line.moved["https://m.example/a.iso"] = "http://192.168.1.1/admin"
    assert await fastest([mirror("m")], line, HOME, len(DATA), SAMPLE) == []
    assert not any("192.168" in url for url, _ in line.given)
    with pytest.raises(Dropped):
        async with source.get("http://127.0.0.1/", {}):
            pass


async def test_it_stops_with_its_line_or_when_it_lied() -> None:
    line = Line()
    source = MirrorSource(mirror("m"), line, HOME)
    assert source.usable
    line.problem = "down"
    assert source.state == "down"
    line.problem = ""
    source.distrust()
    assert not source.usable and line.usable


async def test_parts_come_from_several_mirrors() -> None:
    line = Line(a=FakeSource("a", DATA), b=FakeSource("b", DATA))
    found = await fastest(map(mirror, "ab"), line, HOME, len(DATA), SAMPLE)
    members = [Member(one.source, one.url, {}, 2, ready=True) for one in found]
    got = bytearray(len(DATA))

    async def write(data: bytes, offset: int) -> None:
        got[offset : offset + len(data)] = data

    swarm = Swarm(members, Identity(len(DATA), "", ""), Intervals(), write)
    await swarm.run()
    assert got == DATA
    assert all(member.bytes > MIB for member in members)
    assert sum(part.size for part in swarm.unproven.values()) == len(DATA)  # To be proven yet.
