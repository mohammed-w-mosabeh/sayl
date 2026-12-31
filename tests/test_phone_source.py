"""A paired phone as an internet connection: its lines, its limits, and whole files through it."""

import asyncio
import hashlib
import ipaddress
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from cli.main import app
from daemon.phone.messages import MessageError, SourceStatus, encode, parse, parse_line
from daemon.phone.source import HelperDevice, PhoneQuota
from daemon.phone.transport import DATA, Buckets, Channel, ChannelClosed, Lan
from daemon.swarm.engine import NOT_DIRECT
from daemon.swarm.source import Rule, SourceError
from tests.fake_phone import FakePhone, Lender
from tests.origin import BODY, SHA256, SIZE, Origin
from tests.stack import Stack, running_stack

LOOPBACK = Lan("lo", 1, ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("127.0.0.0/8"))
MIB = 1 << 20


@pytest.fixture
async def origin() -> AsyncIterator[Origin]:
    server = Origin()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path / "home", lan=lambda: [LOOPBACK]) as running:
        yield running


async def paired(stack: Stack, folder: Path) -> FakePhone:
    phone = FakePhone(folder)
    uri = (await stack.client.post("/phones/pairing")).json()["uri"]
    assert (await phone.pair(uri))["type"] == "paired"
    return phone


async def rows(stack: Stack) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = (await stack.client.get("/sources")).json()["sources"]
    return found


async def until(test: Callable[[], Any], seconds: float = 10) -> Any:
    async with asyncio.timeout(seconds):
        while not (found := await test()):
            await asyncio.sleep(0.02)
        return found


async def allow(stack: Stack, quota: int = 100 * MIB, **rule: Any) -> str:
    """Switch the phone on here, as its owner would in the app."""
    await until(lambda: rows(stack))
    key: str = (await rows(stack))[0]["key"]
    body = {"rules": {key: {"enabled": True, "quota": quota, **rule}}}
    reply = await stack.client.put("/sources", json=body)
    assert reply.status_code == 200, reply.text
    return key


async def add(stack: Stack, url: str, **body: Any) -> str:
    reply = await stack.client.post("/downloads", json={"url": url, "through": "Pixel", **body})
    assert reply.status_code == 201, reply.text
    return str(reply.json()["id"])


async def row(stack: Stack, key: str) -> dict[str, Any]:
    return dict((await stack.client.get(f"/downloads/{key}")).json())


async def reach(stack: Stack, key: str, status: str) -> dict[str, Any]:
    async def look() -> dict[str, Any] | None:
        found = await row(stack, key)
        return found if found["status"] == status else None

    return dict(await until(look, 20))


def digest(found: dict[str, Any]) -> str:
    return hashlib.sha256((Path(found["dest_dir"]) / found["filename"]).read_bytes()).hexdigest()


# Messages and limits


@pytest.mark.parametrize(
    "values",
    [
        {"state": "sleepy"},
        {"state": "ok", "battery": 101},
        {"state": "ok", "left": -1},
        {"state": "ok", "network": "<b>4G</b>"},
    ],
)
def test_a_status_that_is_refused(values: dict[str, Any]) -> None:
    with pytest.raises(MessageError):
        parse(encode("source", **values))


@pytest.mark.parametrize(
    "data",
    [
        encode("reply", status=99, headers={}),
        encode("reply", status=200, headers={"a": "x" * 20000}),
        encode("reply", status=200, headers={"a": 1}),
        encode("failed", code="Some text a phone made up"),
        encode("hello", v=1),
    ],
)
def test_line_messages_that_are_refused(data: bytes) -> None:
    with pytest.raises(MessageError):
        parse_line(data)


def test_the_lower_quota_wins() -> None:
    quota = PhoneQuota(limit=1000, period="none")
    assert quota.left == 961
    quota.ceiling = 104
    assert quota.left == 100
    quota.charge(100)
    assert quota.left == 0 and quota.spent and quota.used == 104
    quota.ceiling = None
    assert not quota.spent


def test_a_known_phone_does_not_use_up_the_ration() -> None:
    buckets = Buckets(2, 100, clock=lambda: 0.0)
    for _ in range(10):
        assert buckets.take("a")
        buckets.give_back("a")
    assert buckets.take("a") and buckets.take("a") and not buckets.take("a")


# Lines, without a network


class Script(Channel):
    """A line whose other end says what the test tells it to."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue()
        self.sent: list[bytes] = []

    async def send(self, data: bytes, kind: int = 0) -> None:
        self.sent.append(data)

    async def receive(self) -> tuple[int, bytes]:
        found = await self.queue.get()
        if found is None:
            raise ChannelClosed("the phone left")
        return found

    async def close(self) -> None:
        self.queue.put_nowait(None)

    def answer(self, size: int, sent: int | None = None, *, end: bool = True) -> None:
        self.queue.put_nowait(
            (0, encode("reply", status=206, headers={"Content-Length": str(size)}))
        )
        self.queue.put_nowait((DATA, bytes(size if sent is None else sent)))
        if end:
            self.queue.put_nowait((0, encode("end")))


class Bench:
    def __init__(self) -> None:
        self.asked = 0
        self.lines: list[Script] = []
        self.tasks: list[asyncio.Task[None]] = []
        self.device = HelperDevice("p" * 43, "Pixel", self.ask)
        self.device.apply(Rule(enabled=True, quota=100 * MIB))
        self.device.update(SourceStatus(type="source", state="ok"))
        self.prepare: Callable[[Script], None] = lambda line: line.answer(1000)

    async def ask(self, count: int) -> None:
        self.asked += count
        for _ in range(count):
            line = Script()
            self.prepare(line)
            self.lines.append(line)
            self.tasks.append(asyncio.create_task(self.device.serve(line)))

    async def fetch(self) -> int:
        async with self.device.get("https://example.test/f", {}) as reply:
            return sum([len(chunk) async for chunk in reply.body])


async def test_a_line_is_used_again() -> None:
    bench = Bench()
    assert await bench.fetch() == 1000
    bench.lines[0].answer(500)
    assert await bench.fetch() == 500
    assert bench.asked == 1


async def test_a_line_is_kept_when_the_reader_had_enough() -> None:
    """The scheduler stops at its last byte, just before the phone says that was all."""
    bench = Bench()
    async with bench.device.get("https://example.test/f", {}) as reply:
        assert len(await anext(reply.body)) == 1000
    bench.lines[0].answer(1)
    assert await bench.fetch() == 1 and bench.asked == 1


async def test_a_half_read_line_is_closed() -> None:
    bench = Bench()
    bench.prepare = lambda line: line.answer(1000, 400, end=False)
    async with bench.device.get("https://example.test/f", {}) as reply:
        assert len(await anext(reply.body)) == 400
    await asyncio.wait_for(bench.tasks[0], 1)
    assert not bench.device.idle and not bench.device.lines


async def test_a_line_that_died_while_idle_is_replaced() -> None:
    bench = Bench()
    await bench.fetch()
    await bench.lines[0].close()
    assert await bench.fetch() == 1000
    assert bench.asked == 2


async def test_too_much_data_is_an_error() -> None:
    bench = Bench()
    bench.prepare = lambda line: line.answer(1000, 1001)
    with pytest.raises(SourceError, match="too much"):
        await bench.fetch()


async def test_a_refused_request_leaves_the_line_usable() -> None:
    bench = Bench()
    bench.prepare = lambda line: line.queue.put_nowait((0, encode("failed", code="network")))
    with pytest.raises(SourceError, match="network"):
        await bench.fetch()
    bench.lines[0].answer(7)
    assert await bench.fetch() == 7 and bench.asked == 1


async def test_a_line_nobody_asked_for_is_refused() -> None:
    with pytest.raises(ChannelClosed):
        await Bench().device.serve(Script())


async def test_the_phone_leaving_ends_a_wait_at_once() -> None:
    bench = Bench()
    bench.prepare = lambda line: None  # Opens, and never answers.
    fetching = asyncio.create_task(bench.fetch())
    await asyncio.sleep(0.05)
    bench.device.gone()
    with pytest.raises(SourceError):
        await asyncio.wait_for(fetching, 1)


async def test_a_cancelled_request_does_not_leak_its_line() -> None:
    bench = Bench()
    bench.prepare = lambda line: None
    fetching = asyncio.create_task(bench.fetch())
    await asyncio.sleep(0.05)
    fetching.cancel()
    await asyncio.gather(fetching, return_exceptions=True)
    await asyncio.wait_for(asyncio.gather(*bench.tasks), 1)
    assert not bench.device.lines and not bench.device.idle


# With a real sayld


async def test_the_phone_shows_up_with_its_state(stack: Stack, tmp_path: Path) -> None:
    async with Lender(await paired(stack, tmp_path)) as lender:
        found = (await until(lambda: rows(stack)))[0]
        assert (found["kind"], found["name"]) == ("phone", "Pixel")
        assert found["metered"] and not found["enabled"] and found["state"] == "off"
        assert found["phone"]["battery"] == 80 and found["phone"]["network"] == "4G"
        await allow(stack)
        assert (await rows(stack))[0]["state"] == "ok"
        await lender.say(state="roaming")
        await until(lambda: _state(stack, "phone_roaming"))
    await until(lambda: _empty(stack))


async def _state(stack: Stack, wanted: str) -> bool:
    return bool((await rows(stack))[0]["state"] == wanted)


async def _empty(stack: Stack) -> bool:
    return not await rows(stack)


async def test_a_whole_file_through_the_phone(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    async with Lender(await paired(stack, tmp_path)) as lender:
        source = await allow(stack)
        key = await add(stack, origin.url("/once/file.bin"), cookies="k=v")
        found = await reach(stack, key, "completed")
        assert digest(found) == SHA256
        assert found["swarm"]["used"][source] == {"bytes": SIZE, "name": "Pixel", "kind": "phone"}
        assert origin.hits["/once/file.bin"] == 1  # Such a link works only once.
        assert lender.seen[0]["headers"]["Cookie"] == "k=v"  # It is the person's own phone.
        assert (await rows(stack))[0]["used"] >= SIZE
        assert not list(Path(found["dest_dir"]).glob(".*.part"))


async def test_a_relay_goes_on_after_the_line_broke(
    stack: Stack, tmp_path: Path, origin: Origin
) -> None:
    async with Lender(await paired(stack, tmp_path)) as lender:
        await allow(stack)
        lender.break_after = 2 * MIB
        found = await reach(stack, await add(stack, origin.url("/slow/file.bin")), "completed")
        assert digest(found) == SHA256
        assert found["retries"] == 1
        assert lender.sent < SIZE * 1.5  # Not from the start again.


async def test_a_relay_survives_the_phone_leaving(
    stack: Stack, tmp_path: Path, origin: Origin
) -> None:
    phone = await paired(stack, tmp_path)
    async with Lender(phone):
        await allow(stack)
        key = await add(stack, origin.url("/slow/file.bin"))

        async def some() -> bool:
            return bool((await row(stack, key))["done_bytes"] > MIB)

        await until(some)
    async with Lender(phone):
        found = await reach(stack, key, "completed")
        assert digest(found) == SHA256


async def test_the_phones_own_limit_wins(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    async with Lender(await paired(stack, tmp_path)) as lender:
        await allow(stack)
        lender.left = MIB
        await lender.say()
        key = await add(stack, origin.url("/file.bin"))

        async def refused() -> bool:
            return "quota" in (await row(stack, key))["error"]

        await until(refused)
        assert lender.sent < SIZE


async def test_no_way_around_the_phone(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    """What was asked to go through the phone waits for it. It never goes out another way."""
    key = await add(stack, origin.url("/file.bin"))

    async def told() -> bool:
        return "not connected" in (await row(stack, key))["error"]

    await until(told)
    assert not origin.hits
    magnet = await add(stack, "magnet:?xt=urn:btih:" + "a" * 40)
    assert (await reach(stack, magnet, "failed"))["error"] == NOT_DIRECT


async def test_the_body_is_what_the_server_sent(
    stack: Stack, tmp_path: Path, origin: Origin
) -> None:
    async with Lender(await paired(stack, tmp_path)):
        await allow(stack)
        found = await reach(stack, await add(stack, origin.url("/plain200.bin")), "completed")
        assert (Path(found["dest_dir"]) / found["filename"]).read_bytes() == BODY


async def test_a_file_whose_size_is_not_said(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    async with Lender(await paired(stack, tmp_path)):
        await allow(stack)
        key = await add(stack, origin.url("/nolength.bin"), checksum=f"sha256:{SHA256}")
        found = await reach(stack, key, "completed")
        assert digest(found) == SHA256 and found["total_bytes"] == SIZE


async def test_a_wrong_hash_is_noticed(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    async with Lender(await paired(stack, tmp_path)):
        await allow(stack)
        key = await add(stack, origin.url("/file.bin"), checksum="sha256:" + "0" * 64)

        async def checked() -> bool:
            return (await row(stack, key))["checksum_ok"] is not None

        await until(checked, 20)
        assert (await row(stack, key))["checksum_ok"] is False


async def test_removing_the_phone_takes_its_connection(stack: Stack, tmp_path: Path) -> None:
    async with Lender(await paired(stack, tmp_path)):
        await allow(stack)
        phones = (await stack.client.get("/phones")).json()["phones"]
        assert (await stack.client.delete(f"/phones/{phones[0]['id']}")).status_code == 204
        await until(lambda: _empty(stack))


async def test_the_cli(
    stack: Stack, tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".config/sayl/config.toml").write_text(f"port = {stack.port}\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", "200")

    async def sayl(*words: str) -> str:
        result = await asyncio.to_thread(CliRunner().invoke, app, list(words))
        assert result.exit_code == 0, result.output
        return result.output

    async with Lender(await paired(stack, tmp_path)) as lender:
        await allow(stack)
        shown = await sayl("sources")
        assert "Pixel" in shown and "4G" in shown and "battery 80%" in shown
        await sayl("add", origin.url("/file.bin"), "--through", "Pixel")
        key = (await stack.client.get("/downloads")).json()[0]["id"]
        await reach(stack, key, "completed")
        await lender.say(state="saver")
        await until(lambda: _state(stack, "phone_saver"))
        assert "Data Saver is on" in await sayl("sources")
