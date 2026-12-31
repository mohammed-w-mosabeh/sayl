"""The scheduler, against sources that are slow, that fail, that lie, and that run out."""

import asyncio
import itertools
import random
import time

import pytest

from daemon.swarm.intervals import Intervals
from daemon.swarm.scheduler import (
    Dropped,
    FileChanged,
    Identity,
    Member,
    Swarm,
    SwarmFailed,
    identity,
)
from daemon.swarm.source import OVERHEAD, Rule
from tests.swarm_fakes import MIB, FakeSource, content


def test_intervals_agree_with_a_set() -> None:
    chance = random.Random(7)
    for _ in range(300):
        real: set[int] = set()
        ours = Intervals()
        for _ in range(25):
            start = chance.randrange(60)
            end = start + chance.randrange(15)
            if chance.random() < 0.6:
                assert ours.add(start, end) == len(set(range(start, end)) - real)
                real |= set(range(start, end))
            else:
                ours.remove(start, end)
                real -= set(range(start, end))
            pairs = list(ours)
            assert {n for low, high in pairs for n in range(low, high)} == real
            assert all(one[1] < two[0] for one, two in itertools.pairwise(pairs))
            assert ours.size == len(real)
            assert ours.covers(start, end) == (set(range(start, end)) <= real)


class Sink:
    def __init__(self, size: int) -> None:
        self.data = bytearray(size)

    async def write(self, data: bytes, offset: int) -> None:
        self.data[offset : offset + len(data)] = data


def build(
    sources: list[FakeSource],
    *,
    connections: int = 4,
    give_up: float = 5,
    done: Intervals | None = None,
) -> tuple[Swarm, Sink]:
    data = sources[0].data
    sink = Sink(len(data))
    members = [Member(source, "http://x/f", {}, connections, ready=True) for source in sources]
    file = Identity(len(data), '"v1"', "")
    swarm = Swarm(members, file, done or Intervals(), sink.write, give_up_seconds=give_up)
    return swarm, sink


async def finish(swarm: Swarm, sink: Sink, seconds: float = 20) -> float:
    began = time.monotonic()
    async with asyncio.timeout(seconds):
        await swarm.run()
    assert bytes(sink.data) == swarm.members[0].source.data  # type: ignore[attr-defined]
    assert not swarm.claims
    assert all(member.source.quota.reserved == 0 for member in swarm.members)
    return time.monotonic() - began


async def test_two_lines_add_up() -> None:
    data = content(48 * MIB)
    fast, slow = FakeSource("fast", data, 24 * MIB), FakeSource("slow", data, 8 * MIB)
    took = await finish(*build([fast, slow]))
    assert took < 48 / 32 * 1.25  # Within a quarter of the ideal, the tail included.
    share = fast.sent / (fast.sent + slow.sent)
    assert 0.6 < share < 0.85  # By speed, not half and half.


async def test_a_line_that_dies_costs_nothing_already_there() -> None:
    data = content(32 * MIB)
    one, two = FakeSource("one", data, 16 * MIB), FakeSource("two", data, 16 * MIB)
    swarm, sink = build([one, two])
    asyncio.get_running_loop().call_later(0.4, lambda: setattr(two, "dead", True))
    took = await finish(swarm, sink)
    assert took < 2.6
    assert swarm.members[1].bytes > MIB
    assert swarm.wasted == 0


async def test_an_unplugged_source_is_dropped_within_a_moment() -> None:
    data = content(24 * MIB)
    one, two = FakeSource("one", data, 16 * MIB), FakeSource("two", data, 16 * MIB)
    swarm, sink = build([one, two])

    def unplug() -> None:
        two.stalled, two.problem = True, "gone"

    asyncio.get_running_loop().call_later(0.3, unplug)
    assert await finish(swarm, sink) < 2.5


async def test_a_source_that_joins_late_takes_its_share() -> None:
    data = content(48 * MIB)
    one, two = FakeSource("one", data, 16 * MIB), FakeSource("two", data, 16 * MIB)
    swarm, sink = build([one])
    member = Member(two, "http://x/f", {}, 4, ready=True)
    asyncio.get_running_loop().call_later(0.5, swarm.join, member)
    took = await finish(swarm, sink)
    assert took < 2.6  # One alone needs 3 s.
    assert member.bytes > 8 * MIB
    assert swarm.wasted <= MIB  # Only a raced tail is fetched twice.


async def test_a_stalled_tail_is_taken_over() -> None:
    data = content(12 * MIB)
    one, two = FakeSource("one", data, 12 * MIB), FakeSource("two", data, 12 * MIB)
    swarm, sink = build([one, two], connections=2)
    asyncio.get_running_loop().call_later(0.25, lambda: setattr(two, "stalled", True))
    assert await finish(swarm, sink) < 5


async def test_resuming_asks_only_for_what_is_missing() -> None:
    data = content(20 * MIB)
    source, other = FakeSource("one", data), FakeSource("two", data)
    done = Intervals([(0, 5 * MIB), (9 * MIB, 16 * MIB)])
    swarm, sink = build([source, other], done=done)
    sink.data[:] = data
    await finish(swarm, sink)
    assert source.sent + other.sent == 8 * MIB
    for start, end in source.requests + other.requests:
        assert not (start < 5 * MIB or (start < 16 * MIB and end > 9 * MIB))


async def test_a_quota_is_never_passed() -> None:
    data = content(40 * MIB)
    line, phone = FakeSource("line", data, 6 * MIB), FakeSource("phone", data, 40 * MIB)
    phone.metered = True
    limit = 6 * MIB
    phone.apply(Rule(enabled=True, quota=limit, period="none"))
    swarm, sink = build([line, phone])
    await finish(swarm, sink)
    assert 4 * MIB < phone.sent * OVERHEAD <= limit
    assert phone.quota.used <= limit * 1.0001


async def test_a_metered_source_keeps_to_its_share_and_its_download_quota() -> None:
    data = content(24 * MIB)
    line, phone = FakeSource("line", data, 8 * MIB), FakeSource("phone", data, 40 * MIB)
    phone.metered = True
    phone.apply(Rule(enabled=True, quota=1000 * MIB, max_share=0.25))
    swarm, sink = build([line, phone])
    await finish(swarm, sink)
    assert 2 * MIB < phone.sent <= 6 * MIB

    phone.sent = 0
    swarm, sink = build([line, phone])
    swarm.members[1].quota = 2 * MIB
    await finish(swarm, sink)
    assert phone.sent <= 2 * MIB


async def test_only_metered_sources_can_still_finish() -> None:
    data = content(6 * MIB)
    one, two = FakeSource("one", data), FakeSource("two", data)
    for source in (one, two):
        source.metered = True
        source.apply(Rule(enabled=True, quota=100 * MIB, max_share=0.1))
    await finish(*build([one, two]))


async def test_a_low_priority_waits_until_it_is_needed() -> None:
    data = content(24 * MIB)
    main, spare = FakeSource("main", data, 40 * MIB), FakeSource("spare", data, 40 * MIB)
    spare.apply(Rule(priority=1))
    await finish(*build([main, spare]))
    assert spare.sent == 0  # The main line needs less than ten seconds.
    main.dead = True
    swarm, sink = build([main, spare])
    await finish(swarm, sink)
    assert spare.sent >= 23 * MIB


async def test_a_speed_cap_holds() -> None:
    data = content(16 * MIB)
    one, two = FakeSource("one", data, 16 * MIB), FakeSource("two", data, 16 * MIB)
    two.apply(Rule(cap=2 * MIB))
    swarm, sink = build([one, two])
    took = await finish(swarm, sink)
    assert swarm.members[1].bytes <= 2 * MIB * (took + 0.5)


async def test_a_changed_file_stops_everything() -> None:
    data = content(24 * MIB)
    one, two = FakeSource("one", data, 8 * MIB), FakeSource("two", data, 8 * MIB)
    swarm, _ = build([one, two])
    asyncio.get_running_loop().call_later(0.3, lambda: two.answer.update(etag='"v2"'))
    with pytest.raises(FileChanged):
        async with asyncio.timeout(5):
            await swarm.run()
    assert not swarm.claims


async def test_a_refusal_drops_one_source_and_all_refusals_fail() -> None:
    data = content(8 * MIB)
    one, two = FakeSource("one", data), FakeSource("two", data)
    two.status = 403
    swarm, sink = build([one, two])
    await finish(swarm, sink)
    assert swarm.members[1].dropped == "refused"
    one.status = 403
    swarm, _ = build([one, two])
    with pytest.raises(SwarmFailed, match="refused"):
        async with asyncio.timeout(5):
            await swarm.run()


async def test_a_busy_server_gets_fewer_connections() -> None:
    data = content(8 * MIB)
    one, two = FakeSource("one", data, 4 * MIB), FakeSource("two", data, 4 * MIB)
    two.status = 503
    swarm, sink = build([one, two], connections=8)
    asyncio.get_running_loop().call_later(0.5, lambda: setattr(two, "status", 0))
    await finish(swarm, sink)
    assert swarm.members[1].limit < 8 and not swarm.members[1].dropped


async def test_it_gives_up_when_nothing_moves() -> None:
    data = content(4 * MIB)
    one, two = FakeSource("one", data), FakeSource("two", data)
    one.dead = two.dead = True
    swarm, _ = build([one, two], give_up=1)
    with pytest.raises(SwarmFailed, match="network"):
        async with asyncio.timeout(5):
            await swarm.run()


@pytest.mark.parametrize("seed", range(6))
async def test_any_mix_of_trouble_ends_in_the_right_bytes(seed: int) -> None:
    chance = random.Random(seed)
    data = content(16 * MIB, seed)
    sources = [
        FakeSource(f"s{n}", data, chance.uniform(4, 24) * MIB) for n in range(chance.randint(2, 4))
    ]
    swarm, sink = build(sources, connections=chance.randint(1, 6))
    loop = asyncio.get_running_loop()
    for source in sources[1:]:
        what = chance.choice(["dead", "stalled"])
        at = chance.uniform(0, 0.6)
        loop.call_later(at, lambda s=source, w=what: setattr(s, w, True))
        loop.call_later(
            at + chance.uniform(0.1, 0.6), lambda s=source, w=what: setattr(s, w, False)
        )
    await finish(swarm, sink)


def test_which_answers_count_as_the_file() -> None:
    good = {"content-range": "bytes 0-9/100", "etag": '"x"'}
    assert identity(206, good, 0, 10) == Identity(100, '"x"', "")
    assert identity(206, {"content-range": "bytes 0-4/5"}, 0, 10).total == 5
    for status, headers in [
        (200, good),
        (206, {}),
        (206, {"content-range": "bytes 1-10/100"}),
        (206, {"content-range": "bytes 0-8/100"}),
        (206, {"content-range": "bytes 0-9/*"}),
        (206, {**good, "content-encoding": "gzip"}),
        (403, good),
    ]:
        with pytest.raises(Dropped):
            identity(status, headers, 0, 10)
