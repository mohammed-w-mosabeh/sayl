"""Downloads with mirrors, from the link to the file, against several servers on this computer."""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from cli.main import app
from daemon.models import EngineName
from daemon.swarm import engine, mirrors
from daemon.swarm.engine import SwarmEngine
from daemon.swarm.interfaces import Interface, Snapshot
from tests.fake_guest import CONTENT, MIB, SHA256, Website, digest_header
from tests.stack import Stack, running_stack

CARD = Interface("lo", 1, "ethernet", "", primary=True, upstream="r", families=frozenset({4}))
PIECE = 256 * 1024
BAD_FROM = 512 * 1024  # After what a probe sees: only the hash can tell.


class Host(Website):
    """The site itself, or a mirror of it."""

    def __init__(self, rate: float = 8 * MIB) -> None:
        super().__init__(rate=rate)
        self.data = CONTENT
        self.small: dict[str, bytes] = {}  # Other files: metalinks, hashes.
        self.said: list[str] = []  # Header lines with the file.
        self.sent = 0

    async def _answer(
        self, writer: asyncio.StreamWriter, method: str, path: str, headers: dict[str, str]
    ) -> None:
        def head(status: str, size: int, *lines: str) -> None:
            text = [f"HTTP/1.1 {status}", f"Content-Length: {size}", *lines]
            writer.write("\r\n".join(text).encode() + b"\r\n\r\n")

        if not path.endswith((".iso", ".bin")):
            body = self.small.get(path.split("?")[0])
            head("200 OK" if body is not None else "404 Not Found", len(body or b""))
            writer.write(b"" if method == "HEAD" else body or b"")
            return
        lines = ['ETag: "v1"', "Accept-Ranges: bytes", *self.said]
        size = len(self.data)
        asked = headers.get("range")
        first, _, last = (asked or "bytes=0-").removeprefix("bytes=").partition("-")
        start, end = int(first), min(int(last or size), size - 1) + 1
        if asked:
            lines.append(f"Content-Range: bytes {start}-{end - 1}/{size}")
        head("206 Partial Content" if asked else "200 OK", end - start, *lines)
        if method == "HEAD":
            return
        for at in range(start, end, 64 * 1024):
            piece = self.data[at : min(at + 64 * 1024, end)]
            writer.write(piece)
            await writer.drain()
            self.sent += len(piece)
            await asyncio.sleep(len(piece) / self.rate)

    @property
    def asked(self) -> list[str]:
        return [path for _, path, _ in self.requests]

    @property
    def name(self) -> str:
        return f"{self.host}:{self.port}"


def corrupted() -> bytes:
    return CONTENT[:BAD_FROM] + bytes(255 - byte for byte in CONTENT[BAD_FROM:])


def meta4(*hosts: Host, digest: str = SHA256, pieces_of: bytes = b"") -> bytes:
    urls = "".join(f"<url>{host.url('/pub/a.iso')}</url>" for host in hosts)
    known = f'<hash type="sha-256">{digest}</hash>' if digest else ""
    if pieces_of:
        parts = [pieces_of[at : at + PIECE] for at in range(0, len(pieces_of), PIECE)]
        listed = "".join(f"<hash>{hashlib.sha256(part).hexdigest()}</hash>" for part in parts)
        known += f'<pieces type="sha-256" length="{PIECE}">{listed}</pieces>'
    return (
        '<metalink xmlns="urn:ietf:params:xml:ns:metalink"><file name="a.iso">'
        f"<size>{len(CONTENT)}</size>{known}{urls}</file></metalink>"
    ).encode()


@pytest.fixture(autouse=True)
def _local_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "check_link", lambda url: url)


@pytest.fixture
async def host() -> AsyncIterator[Callable[..., Any]]:
    async with AsyncExitStack() as running:

        async def start(rate: float = 8 * MIB, data: bytes = CONTENT) -> Host:
            server = Host(rate)
            server.data = data
            await running.enter_async_context(server)
            return server

        yield start


async def look() -> Snapshot:
    return Snapshot([CARD])


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path / "home", look) as running:
        yield running


async def add(stack: Stack, url: str, **body: Any) -> str:
    reply = await stack.client.post("/downloads", json={"url": url, **body})
    assert reply.status_code == 201, reply.text
    return str(reply.json()["id"])


async def row(stack: Stack, key: str) -> dict[str, Any]:
    return dict((await stack.client.get(f"/downloads/{key}")).json())


async def finish(stack: Stack, key: str) -> dict[str, Any]:
    async with asyncio.timeout(40):
        while (found := await row(stack, key))["status"] != "completed":
            assert found["status"] != "failed", found["error"]
            await asyncio.sleep(0.02)
    data = await asyncio.to_thread((Path(found["dest_dir"]) / found["filename"]).read_bytes)
    assert hashlib.sha256(data).hexdigest() == SHA256
    return found


def used(found: dict[str, Any]) -> dict[str, int]:
    """Bytes by mirror."""
    parts = found["swarm"].get("used", {}).values()
    return {part["name"]: part["bytes"] for part in parts if part.get("kind") == "mirror"}


def liars(stack: Stack) -> set[str]:
    swarm = stack.daemon.services.queue.engines[EngineName.SWARM]
    assert isinstance(swarm, SwarmEngine)
    return swarm.liars


async def test_several_mirrors_and_a_corrupted_one(stack: Stack, host: Callable[..., Any]) -> None:
    home, fast = await host(MIB // 4), await host(MIB // 2)
    bad = await host(MIB // 2, corrupted())
    other = await host(data=CONTENT[:-1])  # Another version.
    home.small["/a.iso.meta4"] = meta4(fast, bad, other, pieces_of=CONTENT)
    key = await add(stack, home.url("/a.iso"), headers={"Referer": "http://p/", "X-Mine": "1"})
    speeds: dict[str, int] = {}
    async with asyncio.timeout(40):
        while (found := await row(stack, key))["status"] != "completed":
            assert found["status"] != "failed", found["error"]
            parts = found["swarm"].get("used", {}).values()
            for part in parts:
                speeds[part["name"]] = max(speeds.get(part["name"], 0), part.get("speed", 0))
            await asyncio.sleep(0.02)
    found = await finish(stack, key)
    assert used(found)[fast.name] > MIB and bad.sent > BAD_FROM, found["swarm"]
    assert other.name not in used(found) and speeds[fast.name] > 0
    # Four connections of 256 KiB/s, and not also what the mirrors bring over the same card.
    assert 0 < speeds["lo"] < 2 * MIB < sum(speeds.values()), speeds
    assert liars(stack) == {bad.url("/pub/a.iso")}
    assert found["checksum_expected"] == SHA256
    for _, _, headers in fast.requests + bad.requests:
        assert "referer" not in headers

    before = len(bad.requests)  # And it is not asked again.
    await finish(stack, await add(stack, home.url("/a.iso")))
    assert len(bad.requests) == before


@pytest.mark.parametrize("pieces", [b"", corrupted()], ids=["no pieces", "pieces that mislead"])
async def test_only_the_whole_hash_shows_the_lie(
    stack: Stack, host: Callable[..., Any], pieces: bytes
) -> None:
    """With pieces made from the bad file, the good parts are doubted first, then the rest."""
    home, bad, good = await host(MIB), await host(data=corrupted()), await host()
    home.small["/a.iso.meta4"] = meta4(bad, good, pieces_of=pieces)
    await finish(stack, await add(stack, home.url("/a.iso")))
    assert bad.sent > BAD_FROM
    assert liars(stack) == {bad.url("/pub/a.iso")}


async def test_link_headers_and_a_hash_beside_the_file(
    stack: Stack, host: Callable[..., Any]
) -> None:
    home, mirror = await host(MIB), await host()
    home.said = [f"Link: <{mirror.url('/pub/a.iso')}>; rel=duplicate; pri=1"]
    home.small["/a.iso.sha256"] = f"{SHA256}  a.iso\n".encode()
    found = await finish(stack, await add(stack, home.url("/a.iso")))
    assert used(found)[mirror.name] > MIB
    assert "/a.iso.meta4" not in home.asked  # The answer was there already.


async def test_a_weak_hash_proves_nothing(stack: Stack, host: Callable[..., Any]) -> None:
    home, mirror = await host(50 * MIB), await host()
    home.said = [f"Link: <{mirror.url('/pub/a.iso')}>; rel=duplicate"]
    md5 = hashlib.md5(CONTENT, usedforsecurity=False).hexdigest()
    home.small["/a.iso.md5"] = f"{md5}  a.iso\n".encode()
    found = await finish(stack, await add(stack, home.url("/a.iso")))
    assert "/a.iso.md5" in home.asked and not mirror.requests
    assert found["engine"] == "aria2"


async def test_the_older_metalink(stack: Stack, host: Callable[..., Any]) -> None:
    home, mirror = await host(MIB), await host()
    home.said = [f"Digest: {digest_header()}"]
    home.small["/a.iso.metalink"] = (
        '<metalink version="3.0" xmlns="http://www.metalinker.org/"><files><file name="a.iso">'
        f'<resources><url type="http">{mirror.url("/pub/a.iso")}</url></resources>'
        "</file></files></metalink>"
    ).encode()
    assert used(await finish(stack, await add(stack, home.url("/a.iso"))))[mirror.name] > MIB


async def test_a_project_with_a_list(
    stack: Stack, host: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, mirror = await host(MIB), await host()
    where = "iso/2026.12.01/archlinux-2026.12.01-x86_64.iso"
    monkeypatch.setattr(mirrors, "ARCH_LIST", home.url("/mirrorlist/"))
    monkeypatch.setattr(
        mirrors, "from_list", lambda data, path, origin: (mirrors.Mirror(mirror.url(f"/{path}")),)
    )
    home.small["/iso/2026.12.01/sha256sums.txt"] = f"{SHA256}  {where.split('/')[-1]}\n".encode()
    found = await finish(stack, await add(stack, home.url(f"/{where}")))
    assert "/mirrorlist/" in home.asked and used(found)[mirror.name] > MIB
    assert f"/{where}" in mirror.asked


@pytest.mark.parametrize(
    ("digest", "path", "body"),
    [
        ("", "/a.iso", {}),  # Nothing could prove what a mirror brings.
        (SHA256, "/a.iso", {"cookies": "k=v"}),
        (SHA256, "/a.iso", {"swarm": "off"}),
        (SHA256, "/a.iso", {"source_quotas": {"lo": 100 * MIB}}),  # Mirrors would go around it.
        (SHA256, "/a.bin", {}),  # Not a kind that has mirrors.
        (None, "/a.iso", {}),  # No metalink at all.
    ],
)
async def test_an_ordinary_download_stays_one(
    stack: Stack, host: Callable[..., Any], digest: str | None, path: str, body: dict[str, Any]
) -> None:
    home, mirror = await host(50 * MIB), await host()
    if digest is not None:
        home.small[f"{path}.meta4"] = meta4(mirror, digest=digest)
    found = await finish(stack, await add(stack, home.url(path), **body))
    assert found["engine"] == "aria2" and not mirror.requests
    assert "reason" not in found["swarm"] and not used(found)  # Nor a word about it.


async def test_switched_off(
    stack: Stack, host: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, mirror = await host(50 * MIB), await host()
    home.small["/a.iso.meta4"] = meta4(mirror)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "home/.config/sayl/config.toml").write_text(f"port = {stack.port}\n")

    async def sayl(*words: str) -> Any:
        return await asyncio.to_thread(CliRunner().invoke, app, list(words))

    assert (await sayl("sources", "mirrors", "perhaps")).exit_code != 0
    assert (await sayl("sources", "mirrors", "off")).exit_code == 0
    assert "mirrors: off" in (await sayl("sources")).output
    assert (await stack.client.get("/sources")).json()["mirrors"] is False
    assert (await stack.client.put("/sources", json={"mirrors": "maybe"})).status_code == 422
    found = await finish(stack, await add(stack, home.url("/a.iso")))
    assert found["engine"] == "aria2" and not mirror.requests


async def test_a_lie_is_found_out_after_a_restart(tmp_path: Path, host: Callable[..., Any]) -> None:
    """What came from mirrors, and the hash to prove it by, have to outlive sayld."""
    home, bad = await host(MIB // 2), await host(2 * MIB, corrupted())
    home.small["/a.iso.meta4"] = meta4(bad)
    async with running_stack(tmp_path / "home", look) as stack:
        key = await add(stack, home.url("/a.iso"))
        async with asyncio.timeout(20):
            while bad.sent < 2 * MIB:
                await asyncio.sleep(0.02)
        assert (await stack.client.post(f"/downloads/{key}/pause")).status_code == 200
        assert (await row(stack, key))["status"] == "paused"
    home.small.clear()
    home.rate = 50 * MIB
    async with running_stack(tmp_path / "home", look) as stack:
        await stack.client.post(f"/downloads/{key}/resume")
        await finish(stack, key)
