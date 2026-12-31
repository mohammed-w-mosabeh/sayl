"""Two internet connections in a box: run by test_swarm_netns.py inside its own namespaces.

    this process: a0 10.1.0.2 ----(tc)---- b0 10.1.0.1  a child with its own network:
                  a1 10.2.0.2 ----(tc)---- b1 10.2.0.1  the web and DNS server on 10.9.0.1

`unshare -Urn` gives this process a network of its own and the right to configure it, so nothing
here can reach, or change, the network of the machine it runs on. No sudo.
"""

import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import os
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from daemon.models import Status
from daemon.phone.transport import Lan
from daemon.swarm import interfaces, netlink
from daemon.swarm.interfaces import Managed, Snapshot
from tests.fake_phone import FakePhone, Lender
from tests.stack import Stack, running_stack
from tests.swarm_fakes import MIB, content

HOST = "10.9.0.1"
# scripts/bench_swarm.py changes these; the tests use the defaults.
SIZE = int(os.environ.get("SAYL_LAB_MIB", "24")) * MIB
FAST = int(os.environ.get("SAYL_LAB_FAST", "40"))  # Mbit/s
SLOW = int(os.environ.get("SAYL_LAB_SLOW", "20"))


def ip(*arguments: str) -> None:
    subprocess.run(["ip", *arguments], check=True)


# The server, in the other namespace


class Server:
    """Files with ranges. What it does is in control.json, what it saw goes to seen.jsonl."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.data = content(SIZE)
        self.log = (folder / "seen.jsonl").open("a", buffering=1)

    def control(self) -> dict[str, Any]:
        return dict(json.loads((self.folder / "control.json").read_text()))

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")[0]
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                path = head[0].split()[1]
                headers = {
                    name.lower(): value.strip()
                    for name, _, value in (line.partition(":") for line in head[1:] if line)
                }
                await self.answer(peer, path, headers, writer)
        writer.close()

    async def answer(
        self, peer: str, path: str, headers: dict[str, str], writer: asyncio.StreamWriter
    ) -> None:
        control = self.control()
        entry = {"peer": peer, "path": path, "cookie": headers.get("cookie", "")}
        self.log.write(json.dumps({**entry, "range": headers.get("range", "")}) + "\n")
        if peer in control.get("refuse", []):
            writer.write(b"HTTP/1.1 403 No\r\nContent-Length: 0\r\n\r\n")
            return
        start, end, status = 0, SIZE, "200 OK"
        span = headers.get("range", "")
        if span and not control.get("no_ranges"):
            first, _, last = span.removeprefix("bytes=").partition("-")
            start, end = int(first), min(int(last) + 1 if last else SIZE, SIZE)
            status = "206 Partial Content"
        lines = [
            f"HTTP/1.1 {status}",
            f"Content-Length: {end - start}",
            f'ETag: "{control.get("etag", "v1")}"',
        ]
        if status.startswith("206"):
            lines += ["Accept-Ranges: bytes", f"Content-Range: bytes {start}-{end - 1}/{SIZE}"]
        if "digest" in control:
            stated = base64.b64encode(bytes.fromhex(control["digest"])).decode()
            lines.append(f"Repr-Digest: sha-256=:{stated}:")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        for offset in range(start, end, 32 * 1024):
            writer.write(self.data[offset : min(offset + 32 * 1024, end)])
            await writer.drain()


class Names(asyncio.DatagramProtocol):
    """Answers every question with the server's own address."""

    def __init__(self, server: Server) -> None:
        self.server = server

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.server.log.write(json.dumps({"dns": addr[0]}) + "\n")
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + bytes([10, 9, 0, 1])
        head = data[:2] + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0)
        self.transport.sendto(head + data[12:] + answer, addr)  # type: ignore[attr-defined]


async def serve(folder: Path) -> None:
    (folder / "child").write_text(str(os.getpid()))
    while not Path("/sys/class/net").exists() or netlink_names() != {"lo", "b0", "b1"}:
        await asyncio.sleep(0.01)
    ip("link", "set", "lo", "up")
    ip("addr", "add", f"{HOST}/32", "dev", "lo")
    for number, rate in ((0, FAST), (1, SLOW)):
        ip("addr", "add", f"10.{number + 1}.0.1/24", "dev", f"b{number}")
        ip("link", "set", f"b{number}", "up")
        shape = f"qdisc add dev b{number} root tbf rate {rate}mbit burst 64kb latency 60ms"
        subprocess.run(["tc", *shape.split()], check=True)
    server = Server(folder)
    await asyncio.start_server(server.client, HOST, 80)
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: Names(server), local_addr=(HOST, 53))
    (folder / "ready").touch()
    await asyncio.Event().wait()


def netlink_names() -> set[str]:
    return {link.name for link in netlink.links()}  # /sys may show another namespace.


# This side


async def look() -> Snapshot:
    """The real lookup, except that a veth pair stands for two network cards."""
    return interfaces.build(
        netlink.links(),
        netlink.addresses(),
        netlink.routes(),
        {name: Managed(None, (HOST,)) for name in ("a0", "a1", "a2")},
        kind_of=lambda link: "ethernet" if link.name.startswith("a") else "virtual",
    )


async def look_one() -> Snapshot:
    """a1 is the phone's mobile network here, which this computer cannot see."""
    found = await look()
    return Snapshot([item for item in found.interfaces if item.name != "a1"], found.vpn)


def received(name: str) -> int:
    found = json.loads(
        subprocess.run(
            ["ip", "-s", "-j", "link", "show", name], check=True, capture_output=True
        ).stdout
    )
    return int(found[0]["stats64"]["rx"]["bytes"])


class Lab:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.url = "http://files.example.test/file.bin"
        self.digest = hashlib.sha256(content(SIZE)).hexdigest()

    def control(self, **values: Any) -> None:
        fresh = self.folder / "control.new"
        fresh.write_text(json.dumps(values))
        fresh.replace(self.folder / "control.json")

    def seen(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in (self.folder / "seen.jsonl").read_text().splitlines()]

    @contextlib.asynccontextmanager
    async def stack(self) -> AsyncIterator[Stack]:
        async with running_stack(self.folder / "home", look, accelerate_min_bytes=MIB) as stack:
            yield stack

    @contextlib.asynccontextmanager
    async def with_phone(self) -> AsyncIterator[tuple[Stack, Lender, str]]:
        """One line here, and a paired phone that fetches over the other one."""
        near = Lan("lo", 1, ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("127.0.0.0/8"))
        async with running_stack(
            self.folder / "home", look_one, lan=lambda: [near], accelerate_min_bytes=MIB
        ) as stack:
            phone = FakePhone(self.folder / "phone")
            uri = (await stack.client.post("/phones/pairing")).json()["uri"]
            assert (await phone.pair(uri))["type"] == "paired"
            async with Lender(phone, "a1") as lender:
                async with asyncio.timeout(5):
                    while not (keys := await self.phones(stack)):
                        await asyncio.sleep(0.02)
                key = next(iter(keys))
                rule = {"enabled": True, "quota": 100 * MIB}
                reply = await stack.client.put("/sources", json={"rules": {key: rule}})
                assert reply.status_code == 200, reply.text
                yield stack, lender, key

    async def phones(self, stack: Stack) -> dict[str, str]:
        rows = (await stack.client.get("/sources")).json()["sources"]
        return {row["key"]: row["state"] for row in rows if row["kind"] == "phone"}

    async def add(self, stack: Stack, **body: Any) -> str:
        reply = await stack.client.post("/downloads", json={"url": self.url, **body})
        assert reply.status_code == 201, reply.text
        return str(reply.json()["id"])

    async def row(self, stack: Stack, key: str) -> dict[str, Any]:
        return dict((await stack.client.get(f"/downloads/{key}")).json())

    async def until(
        self, stack: Stack, key: str, test: Callable[[dict[str, Any]], bool], seconds: float = 30
    ) -> dict[str, Any]:
        async with asyncio.timeout(seconds):
            while True:
                row = await self.row(stack, key)
                if test(row):
                    return row
                assert row["status"] != Status.FAILED, row["error"]
                await asyncio.sleep(0.05)

    async def finish(self, stack: Stack, key: str) -> dict[str, Any]:
        row = await self.until(stack, key, lambda row: row["status"] == Status.COMPLETED)
        path = Path(row["dest_dir"]) / row["filename"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == self.digest
        assert not list(path.parent.glob(".*.part"))
        return row


async def speed(lab: Lab) -> None:
    """Both lines together, against the faster one alone. Names are asked on each line."""
    async with lab.stack() as stack:
        state = (await stack.client.get("/sources")).json()
        assert state["active"], state
        times = {}
        for mode in ("off", "on"):
            began = time.monotonic()
            row = await lab.finish(stack, await lab.add(stack, swarm=mode, cookies="k=v"))
            times[mode] = time.monotonic() - began
        used = {part["name"]: part["bytes"] for part in row["swarm"]["used"].values()}
        assert sum(used.values()) == SIZE, used
        assert used["a0"] > used["a1"] > SIZE / 5
        gain = times["off"] / times["on"]
        print(f"one line {times['off']:.2f} s, two lines {times['on']:.2f} s, {gain:.2f} times")
        assert gain > 1.2  # 1.5 is the limit of these lines.
    seen = lab.seen()
    assert {entry["dns"] for entry in seen if "dns" in entry} >= {"10.1.0.2", "10.2.0.2"}
    assert all(entry["cookie"] == "k=v" for entry in seen if "path" in entry)


async def unplug(lab: Lab) -> None:
    async with lab.stack() as stack:
        key = await lab.add(stack)
        await lab.until(stack, key, lambda row: row["done_bytes"] > 5 * MIB)
        ip("link", "set", "a1", "down")
        cut = time.monotonic()
        while (await stack.client.get("/sources")).json()["sources"][1]["state"] != "down":
            assert time.monotonic() - cut < 1
            await asyncio.sleep(0.02)
        row = await lab.finish(stack, key)
        assert len(row["swarm"]["used"]) == 2 and row["retries"] == 0


async def crash(lab: Lab) -> None:
    """SIGKILL in the middle, then a new start: only the missing parts are asked for."""
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "tests.netns_lab", "victim", str(lab.folder)
    )
    note = lab.folder / "half"
    async with asyncio.timeout(20):
        while not note.exists():
            await asyncio.sleep(0.02)
    child.send_signal(signal.SIGKILL)
    await child.wait()
    before = received("a0") + received("a1")
    with contextlib.closing(sqlite3.connect(lab.folder / "home/.local/share/sayl/sayl.db")) as base:
        saved = base.execute("SELECT sum(done_bytes) FROM segment").fetchone()[0]
    assert saved > 8 * MIB, f"only {saved} bytes were noted as done"
    async with lab.stack() as stack:
        row = await lab.finish(stack, note.read_text())
        assert sum(part["bytes"] for part in row["swarm"]["used"].values()) < SIZE
    again = received("a0") + received("a1") - before
    assert again < SIZE * 0.85, again  # At least the first save was kept.


async def victim(lab: Lab) -> None:
    async with lab.stack() as stack:
        key = await lab.add(stack)
        # A pause saves the segments, as the timer does every few seconds.
        await lab.until(stack, key, lambda row: row["done_bytes"] > 8 * MIB)
        for step in ("pause", "resume"):
            reply = await stack.client.post(f"/downloads/{key}/{step}")
            assert reply.is_success, reply.text
        await lab.until(stack, key, lambda row: row["done_bytes"] > 11 * MIB)
        (lab.folder / "half.new").write_text(key)
        (lab.folder / "half.new").rename(lab.folder / "half")
        await asyncio.Event().wait()


async def changed(lab: Lab) -> None:
    async with lab.stack() as stack:
        key = await lab.add(stack)
        await lab.until(stack, key, lambda row: row["done_bytes"] > 5 * MIB)
        await stack.client.post(f"/downloads/{key}/pause")
        await stack.client.post(f"/downloads/{key}/resume")  # Nothing changed: it goes on.
        await lab.until(stack, key, lambda row: row["done_bytes"] > 10 * MIB)
        await stack.client.post(f"/downloads/{key}/pause")
        lab.control(etag="v2")
        await stack.client.post(f"/downloads/{key}/resume")
        async with asyncio.timeout(10):
            while (row := await lab.row(stack, key))["status"] != Status.FAILED:
                await asyncio.sleep(0.05)
        assert "changed on the server" in row["error"], row


async def fallback(lab: Lab) -> None:
    """A server that is not fit for this gets an ordinary download, and the reason is kept."""
    async with lab.stack() as stack:
        for control, reason in (
            ({"refuse": ["10.2.0.2"]}, "refused"),
            ({"no_ranges": True}, "no_ranges"),
        ):
            lab.control(**control)
            row = await lab.finish(stack, await lab.add(stack))
            assert row["engine"] == "aria2", row
            assert row["swarm"]["reason"] == reason, row
            assert row["retries"] == 0


async def joins(lab: Lab) -> None:
    """A third connection appears in the middle, as a phone on USB would, and helps."""
    async with lab.stack() as stack:
        state = (await stack.client.get("/sources")).json()
        slow = next(row["key"] for row in state["sources"] if row["name"] == "a1")
        # Slow lines, so there is time for the newcomer to matter.
        await stack.client.put("/sources", json={"rules": {slow: {"cap": MIB // 2}}})
        key = await lab.add(stack, speed_limit=3 * MIB)
        await lab.until(stack, key, lambda row: row["done_bytes"] > 2 * MIB)
        pid = (lab.folder / "child").read_text()
        ip("link", "add", "a2", "type", "veth", "peer", "name", "b2", "netns", pid)
        ip("addr", "add", "10.3.0.2/24", "dev", "a2")
        ip("link", "set", "a2", "up")
        ip("route", "add", "default", "via", "10.3.0.1", "dev", "a2", "metric", "300")
        for words in ("addr add 10.3.0.1/24 dev b2", "link set b2 up"):
            subprocess.run(["nsenter", "-t", pid, "-n", "ip", *words.split()], check=True)
        row = await lab.finish(stack, key)
        used = {part["name"]: part["bytes"] for part in row["swarm"]["used"].values()}
        assert used.get("a2", 0) > MIB, used


async def verified(lab: Lab) -> None:
    """A hash the server publishes is checked without being asked for."""
    lab.control(digest=lab.digest)
    async with lab.stack() as stack:
        row = await lab.finish(stack, await lab.add(stack))
        assert row["checksum_expected"] == lab.digest, row
        row = await lab.until(stack, row["id"], lambda row: row["checksum_ok"] is not None)
        assert row["checksum_ok"] is True, row


async def quota(lab: Lab) -> None:
    """The kernel counts every byte of a1, headers and all. The quota has to hold there."""
    limit = 5 * MIB
    async with lab.stack() as stack:
        rows = (await stack.client.get("/sources")).json()["sources"]
        key = next(row["key"] for row in rows if row["name"] == "a1")
        rule = {"metered": True, "enabled": True, "quota": limit, "period": "none"}
        reply = await stack.client.put("/sources", json={"rules": {key: rule}})
        assert reply.status_code == 200, reply.text
        assert not reply.json()["active"]  # One free line and one paid one: not by itself.
        before = received("a1")
        row = await lab.finish(stack, await lab.add(stack, swarm="on"))
        used = {part["name"]: part["bytes"] for part in row["swarm"]["used"].values()}
        assert used["a1"] > MIB, used
        real = received("a1") - before
        print(f"quota {limit}, on the wire {real}, counted by Sayl {used['a1']}")
        assert real <= limit


async def phone_speed(lab: Lab) -> None:
    """The phone's mobile data adds to this computer's own line."""
    async with lab.with_phone() as (stack, _, key):
        times = {}
        for mode in ("off", "on"):
            began = time.monotonic()
            row = await lab.finish(stack, await lab.add(stack, swarm=mode))
            times[mode] = time.monotonic() - began
        used = row["swarm"]["used"]
        assert used[key]["bytes"] > SIZE / 6, used
        gain = times["off"] / times["on"]
        print(f"alone {times['off']:.2f} s, with the phone {times['on']:.2f} s, {gain:.2f} times")
        assert gain > 1.15


async def phone_leaves(lab: Lab) -> None:
    """Gone in the middle of its ranges: they go back, and the file is still right."""
    async with lab.with_phone() as (stack, lender, _):
        download = await lab.add(stack, swarm="on")
        async with asyncio.timeout(20):
            while lender.sent < MIB:
                await asyncio.sleep(0.02)
        assert lender.wire
        lender.wire.writer.transport.abort()
        row = await lab.finish(stack, download)
        assert len(row["swarm"]["used"]) == 2 and row["retries"] == 0, row
        assert not await lab.phones(stack)


async def phone_battery(lab: Lab) -> None:
    async with lab.with_phone() as (stack, lender, key):
        download = await lab.add(stack, swarm="on")
        async with asyncio.timeout(20):
            while lender.sent < MIB:
                await asyncio.sleep(0.02)
        lender.stopping = "battery"
        async with asyncio.timeout(5):
            while (await lab.phones(stack))[key] != "phone_battery":
                await asyncio.sleep(0.02)
        sent = lender.sent
        row = await lab.finish(stack, download)
        assert row["retries"] == 0
        assert lender.sent - sent < MIB, "it went on after saying it stopped"


async def phone_quota(lab: Lab) -> None:
    """The phone allows less than this computer does, and is never asked for more."""
    async with lab.with_phone() as (stack, lender, key):
        limit = 5 * MIB
        lender.left = limit
        await lender.say()
        await asyncio.sleep(0.2)
        before = received("a1")
        row = await lab.finish(stack, await lab.add(stack, swarm="on"))
        assert row["swarm"]["used"][key]["bytes"] > MIB, row["swarm"]
        assert received("a1") - before <= limit
        assert lender.left >= 0


SCENARIOS: dict[str, Callable[[Lab], Awaitable[None]]] = {
    "speed": speed,
    "unplug": unplug,
    "crash": crash,
    "changed": changed,
    "fallback": fallback,
    "quota": quota,
    "joins": joins,
    "verified": verified,
    "phone_speed": phone_speed,
    "phone_leaves": phone_leaves,
    "phone_battery": phone_battery,
    "phone_quota": phone_quota,
}


def main() -> None:
    name, folder = sys.argv[1], Path(sys.argv[2])
    if name == "serve":
        asyncio.run(serve(folder))
        return
    lab = Lab(folder)
    if name == "victim":
        asyncio.run(victim(lab))
        return
    lab.control()
    unshare = shutil.which("unshare")
    assert unshare
    child = subprocess.Popen(
        [unshare, "-n", sys.executable, "-m", "tests.netns_lab", "serve", str(folder)]
    )
    try:
        while not (folder / "child").exists() or not (folder / "child").read_text():
            assert child.poll() is None
            time.sleep(0.01)
        pid = (folder / "child").read_text()
        # aria2 asks the system for names. The mount namespace keeps this file to ourselves.
        hosts = folder / "hosts"
        hosts.write_text(f"127.0.0.1 localhost\n{HOST} files.example.test\n")
        subprocess.run(["mount", "--bind", str(hosts), "/etc/hosts"], check=True)
        ip("link", "set", "lo", "up")
        for number in (0, 1):
            near, far, net = f"a{number}", f"b{number}", f"10.{number + 1}.0"
            ip("link", "add", near, "type", "veth", "peer", "name", far, "netns", pid)
            ip("addr", "add", f"{net}.2/24", "dev", near)
            ip("link", "set", near, "up")
            metric = str(100 * (number + 1))
            ip("route", "add", "default", "via", f"{net}.1", "dev", near, "metric", metric)
        while not (folder / "ready").exists():
            assert child.poll() is None
            time.sleep(0.01)
        asyncio.run(SCENARIOS[name](lab))
    finally:
        child.kill()
        child.wait()


if __name__ == "__main__":
    main()
