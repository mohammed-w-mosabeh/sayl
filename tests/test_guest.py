"""Guest mode: who gets in, what they are told, and what happens to what they bring."""

import asyncio
import hashlib
import ipaddress
import json
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from cli.main import app
from daemon.guest import service as guest_service
from daemon.guest.messages import GuestError, parse
from daemon.guest.source import WINDOW, GuestSource
from daemon.phone.transport import Lan
from daemon.swarm import engine
from daemon.swarm.interfaces import Interface, Snapshot
from daemon.swarm.source import SourceError
from tests.fake_guest import CONTENT, MIB, SHA256, FakeGuest, Website
from tests.stack import Stack, running_stack

LOOPBACK = Lan("lo", 1, ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("127.0.0.0/8"))
CARD = Interface("lo", 1, "ethernet", "", primary=True, upstream="r", families=frozenset({4}))


@pytest.fixture(autouse=True)
def _local_website(monkeypatch: pytest.MonkeyPatch) -> None:
    """The website of these tests is on this computer, which a real guest is never sent to."""
    monkeypatch.setattr(engine, "check_link", lambda url: url)


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async def look() -> Snapshot:
        return Snapshot([CARD])

    async with running_stack(tmp_path / "home", look, lan=lambda: [LOOPBACK]) as running:
        yield running


@pytest.fixture
async def website() -> AsyncIterator[Website]:
    async with Website() as running:
        yield running


async def invite(stack: Stack, quota: int = 100 * MIB) -> dict[str, Any]:
    reply = await stack.client.post("/guests", json={"quota": quota})
    assert reply.status_code == 200, reply.text
    return dict(reply.json())


async def state(stack: Stack) -> dict[str, Any]:
    return dict((await stack.client.get("/guests")).json())


async def until(test: Callable[[], Awaitable[Any]], seconds: float = 20) -> Any:
    async with asyncio.timeout(seconds):
        while not (found := await test()):
            await asyncio.sleep(0.02)
        return found


async def add(stack: Stack, url: str, **body: Any) -> str:
    reply = await stack.client.post("/downloads", json={"url": url, **body})
    assert reply.status_code == 201, reply.text
    return str(reply.json()["id"])


async def row(stack: Stack, key: str) -> dict[str, Any]:
    return dict((await stack.client.get(f"/downloads/{key}")).json())


async def finish(stack: Stack, key: str) -> dict[str, Any]:
    async def done() -> dict[str, Any] | None:
        found = await row(stack, key)
        assert found["status"] != "failed", found["error"]
        return found if found["status"] == "completed" else None

    found = dict(await until(done, 30))
    data = await asyncio.to_thread((Path(found["dest_dir"]) / found["filename"]).read_bytes)
    assert hashlib.sha256(data).hexdigest() == SHA256
    return found


def brought(found: dict[str, Any]) -> int:
    used = found["swarm"].get("used", {})
    return sum(part["bytes"] for part in used.values() if part.get("kind") == "guest")


# Who gets in


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"type": "join", "code": "", "name": "x"}',
        '{"type": "reply", "id": 0, "status": 206}',
        '{"type": "reply", "id": 1, "status": "206"}',
        '{"type": "shutdown"}',
    ],
)
def test_messages_that_are_refused(text: str) -> None:
    with pytest.raises(GuestError):
        parse(text)


async def test_nothing_listens_before_and_after(stack: Stack) -> None:
    assert not (await state(stack))["open"]
    offer = await invite(stack)
    base = offer["urls"][0].partition("#")[0]
    async with httpx.AsyncClient() as web:
        page = await web.get(base)
        assert (
            page.status_code == 200
            and "script-src 'self'" in page.headers["content-security-policy"]
        )
        for name in ("guest.js", "guest.css", "en.json", "ar.json"):
            assert (await web.get(base + name)).status_code == 200
        assert (await web.get(base + "messages.py")).status_code == 404
        assert (await stack.client.delete("/guests")).status_code == 204
        with pytest.raises(httpx.ConnectError):
            await web.get(base)
    assert not (await state(stack))["urls"]


async def test_no_lan_no_guests(tmp_path: Path) -> None:
    async with running_stack(tmp_path / "home") as running:
        reply = await running.client.post("/guests", json={})
        assert (reply.status_code, reply.json()["detail"]) == (409, "no_network")


async def test_only_by_its_own_address_and_page(stack: Stack) -> None:
    offer = await invite(stack)
    base = offer["urls"][0].partition("#")[0]
    async with httpx.AsyncClient() as web:
        assert (await web.get(base, headers={"Host": "evil.example"})).status_code == 403
    guest = FakeGuest(offer["urls"][0])
    for origin in ("http://evil.example", None):
        with pytest.raises(InvalidStatus):
            await connect(guest.address, origin=origin)  # type: ignore[arg-type]


async def test_another_network_is_turned_away(stack: Stack) -> None:
    services = stack.daemon.services
    assert services.guests
    far = Lan("lo", 1, LOOPBACK.address, ipaddress.ip_network("10.0.0.0/8"))
    services.guests.lan = lambda: [far]
    base = (await invite(stack))["urls"][0].partition("#")[0]
    async with httpx.AsyncClient() as web:
        assert (await web.get(base)).status_code == 403


async def test_a_wrong_or_old_code(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    offer = await invite(stack)
    first = FakeGuest(offer["urls"][0])

    async def answer(code: str) -> dict[str, Any]:
        async with await first.dial() as wire:
            await wire.send(json.dumps({"type": "look", "code": code}))
            return dict(json.loads(await wire.recv()))

    assert (await answer("wrong"))["reason"] == "expired"
    assert (await answer("é"))["reason"] == "expired"
    assert (await answer(first.code))["type"] == "offer"
    await invite(stack)  # A new code replaces it.
    assert (await answer(first.code))["reason"] == "expired"


async def test_a_page_that_talks_nonsense(stack: Stack) -> None:
    offer = await invite(stack)
    guest = FakeGuest(offer["urls"][0])
    async with await guest.dial() as wire:
        await wire.send(b"\x00" * 100)
        with pytest.raises(ConnectionClosed):
            await wire.recv()
    async with guest:
        assert guest.wire
        await guest.wire.send(struct.pack(">I", 7) + b"nobody asked")
        await asyncio.wait_for(guest.wire.wait_closed(), 5)


async def test_kicked_and_the_code_is_void(stack: Stack) -> None:
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0], "<b>Omar</b>") as guest:
        found = (await state(stack))["guests"][0]
        assert found["name"] == "<b>Omar</b>" and found["connected"]
        assert (await stack.client.delete(f"/guests/{found['id']}")).status_code == 204

        async def told() -> bool:
            return {"type": "bye", "reason": "kicked"} in guest.heard

        await until(told)
    assert not (await state(stack))["guests"]
    for again in (guest.session, ""):
        late = FakeGuest(offer["urls"][0])
        late.session = again
        with pytest.raises(AssertionError):
            await late.__aenter__()
    assert (await stack.client.delete(f"/guests/{found['id']}")).status_code == 404


async def test_back_after_a_break_with_the_same_quota(stack: Stack) -> None:
    offer = await invite(stack, 50 * MIB)
    async with FakeGuest(offer["urls"][0]) as guest:
        pass

    async def away() -> bool:
        return not (await state(stack))["guests"][0]["connected"]

    await until(away)
    services = stack.daemon.services
    assert services.guests
    next(iter(services.guests.guests.values())).source.quota.used = 5
    guest.http = httpx.AsyncClient()
    async with guest:
        found = (await state(stack))["guests"]
        assert len(found) == 1 and found[0]["connected"] and found[0]["used"] == 5


async def test_the_door_closes_by_itself(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guest_service, "CHECK_SECONDS", 0.05)
    services = stack.daemon.services
    assert services.guests
    now = 1000.0
    services.guests.clock = lambda: now
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]):
        now += 10_000
        await asyncio.sleep(0.3)
        assert (await state(stack))["open"] and not (await state(stack))["urls"]
    await asyncio.sleep(0.2)
    now += 200

    async def closed() -> bool:
        return not (await state(stack))["open"]

    await until(closed)


# What they bring


async def test_guests_help_and_learn_only_the_link(stack: Stack, website: Website) -> None:
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]) as sara, FakeGuest(offer["urls"][0]) as other:
        names = {one["name"] for one in (await state(stack))["guests"]}
        assert names == {"Sara", "Sara 2"}
        key = await add(stack, website.url(), headers={"X-Private": "mine", "Referer": "http://p/"})
        found = await finish(stack, key)
        assert brought(found) > MIB and sara.sent and other.sent
        for asked in sara.seen + other.seen:
            assert set(asked) == {"type", "id", "url", "start", "end"}
        assert "mine" not in json.dumps(sara.heard) and "http://p/" not in json.dumps(sara.heard)
        sources = (await stack.client.get("/sources")).json()
        assert {s["kind"] for s in sources["sources"]} == {"ethernet", "guest"}
    settings = (await stack.client.get("/settings/export")).json()
    assert "guest:" not in json.dumps(settings)


@pytest.mark.parametrize(
    ("change", "body"),
    [
        ({"cors": ""}, {}),
        ({"cors": "https://elsewhere.example"}, {}),
        ({"hashed": False}, {}),
        ({}, {"cookies": "k=v"}),
        ({}, {"swarm": "off"}),
    ],
)
async def test_when_guests_are_not_asked(
    stack: Stack, website: Website, change: dict[str, Any], body: dict[str, Any]
) -> None:
    for name, value in change.items():
        setattr(website, name, value)
    website.rate = 100 * MIB
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]) as guest:
        await finish(stack, await add(stack, website.url(), **body))
        assert not guest.seen


async def test_a_hash_the_person_typed_is_enough(stack: Stack, website: Website) -> None:
    website.hashed = False
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]):
        key = await add(stack, website.url(), checksum=f"sha256:{SHA256}")
        assert brought(await finish(stack, key)) > 0


@pytest.mark.parametrize(
    ("url", "good"),
    [
        ("https://a.example/x", True),
        ("https://me:secret@a.example/x", False),
        ("https://a.example/x?X-Amz-Signature=abc", False),
        ("https://a.example/get/k9Xq2vLw7Rt4Zp1Bn6Ys/x", False),
        ("http://127.0.0.1/x", False),
        ("http://localhost:80/x", False),
        ("ftp://a.example/x", False),
    ],
)
def test_links_a_stranger_may_see(url: str, good: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    from daemon.phone.messages import check_link

    monkeypatch.setattr(engine, "check_link", check_link)
    assert engine.shareable(url) is good


async def test_a_liar_is_found_out(stack: Stack, website: Website) -> None:
    """The file is right all the same, the liar is shown out, and the honest guest stays."""
    offer = await invite(stack)
    async with (
        FakeGuest(offer["urls"][0], "Liar") as liar,
        FakeGuest(offer["urls"][0], "Honest") as honest,
    ):
        liar.lies = True
        await finish(stack, await add(stack, website.url()))
        assert liar.sent and honest.sent

        async def out() -> bool:
            return [one["name"] for one in (await state(stack))["guests"]] == ["Honest"]

        await until(out)
        assert {"type": "bye", "reason": "bad_data"} in liar.heard


async def test_lies_are_remembered_over_a_restart(tmp_path: Path, website: Website) -> None:
    async def look() -> Snapshot:
        return Snapshot([CARD])

    website.rate = 2 * MIB
    async with running_stack(tmp_path / "home", look, lan=lambda: [LOOPBACK]) as stack:
        offer = await invite(stack)
        async with FakeGuest(offer["urls"][0]) as liar:
            liar.lies = True
            key = await add(stack, website.url())

            async def some() -> bool:
                return liar.sent > MIB

            await until(some)
            assert (await stack.client.post(f"/downloads/{key}/pause")).status_code == 200
    async with running_stack(tmp_path / "home", look, lan=lambda: [LOOPBACK]) as stack:
        website.rate = 50 * MIB
        await stack.client.post(f"/downloads/{key}/resume")
        await finish(stack, key)


async def test_a_guest_who_leaves_in_the_middle(stack: Stack, website: Website) -> None:
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]) as guest:
        guest.leave_after = MIB
        found = await finish(stack, await add(stack, website.url()))
        assert found["retries"] == 0 and guest.sent > MIB


async def test_a_guest_who_comes_during_the_download(stack: Stack, website: Website) -> None:
    website.rate = MIB // 2
    key = await add(stack, website.url(), swarm="on")
    offer = await invite(stack)
    async with FakeGuest(offer["urls"][0]) as guest:
        key = await add(stack, website.url()) if await _gone_single(stack, key) else key
        website.rate = 6 * MIB
        found = await finish(stack, key)
        assert guest.sent and brought(found)


async def _gone_single(stack: Stack, key: str) -> bool:
    return bool((await row(stack, key))["engine"] != "swarm")


async def test_the_quota_holds(stack: Stack, website: Website) -> None:
    offer = await invite(stack, 2 * MIB)
    async with FakeGuest(offer["urls"][0]) as guest:
        await finish(stack, await add(stack, website.url()))
        assert MIB / 2 < guest.sent <= 2 * MIB
        one = (await state(stack))["guests"][0]
        assert one["used"] <= 2 * MIB + 1024  # Each piece is rounded up.
        more = await stack.client.patch(f"/guests/{one['id']}", json={"quota": 80 * MIB})
        assert more.json()["guests"][0]["quota"] == 80 * MIB
        rules = {"rules": {one["key"]: {"enabled": False}}}
        assert (await stack.client.put("/sources", json=rules)).status_code == 200
        shown = (await stack.client.get("/sources")).json()["sources"]
        assert next(s for s in shown if s["key"] == one["key"])["state"] == "off"
    services = stack.daemon.services
    assert services.sources and one["key"] not in services.sources.settings.rules


# The source alone


async def test_a_flood_is_an_error() -> None:
    source = GuestSource("a", "A", "http://x", 0)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    source.arrive(send, "http://x")

    async def ask() -> None:
        async with source.get("http://f/", {"Range": f"bytes=0-{WINDOW * 2}"}) as reply:
            async for _ in reply.body:
                pass

    asking = asyncio.create_task(ask())
    await asyncio.sleep(0)
    with pytest.raises(GuestError):
        for _ in range(WINDOW // MIB + 1):
            source.data(1, bytes(MIB))
    source.leave()
    with pytest.raises(SourceError):
        await asking
    assert sent[0]["type"] == "get"
    with pytest.raises(GuestError):
        source.data(2, b"x")


async def test_the_cli(stack: Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / ".config/sayl/config.toml").write_text(f"port = {stack.port}\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)

    async def sayl(*words: str) -> str:
        result = await asyncio.to_thread(CliRunner().invoke, app, ["guest", *words])
        assert result.exit_code == 0, result.output
        return result.output

    assert "Guest mode is off" in await sayl()
    shown = await sayl("invite", "--quota", "20M")
    assert "█" in shown and "http://127.0.0.1:" in shown
    async with FakeGuest((await state(stack))["urls"][0]):
        assert "Sara" in await sayl()
        await sayl("quota", "Sara", "30M")
        assert (await state(stack))["guests"][0]["quota"] == 30 * MIB
        await sayl("kick", "Sara")
        assert not (await state(stack))["guests"]
    await sayl("stop")
    assert not (await state(stack))["open"]


def test_the_page_has_every_word_in_both_languages() -> None:
    words = [json.loads((guest_service.PAGE / f"{name}.json").read_text()) for name in ("en", "ar")]
    assert words[0].keys() == words[1].keys()
    assert len(CONTENT) == 12 * MIB
