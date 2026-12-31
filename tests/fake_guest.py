"""A website that lets other pages read its files, and a guest's page without a browser."""

import asyncio
import base64
import contextlib
import hashlib
import json
import random
import struct
import sys
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

MIB = 1 << 20
CONTENT = random.Random(8).randbytes(12 * MIB)
SHA256 = hashlib.sha256(CONTENT).hexdigest()


@dataclass
class Website:
    """Like Hugging Face: /resolve/ says the hash and leads to /file/, open to every page."""

    cors: str = "*"
    hashed: bool = True
    rate: float = 8 * MIB  # Of each connection.
    host: str = "127.0.0.1"
    port: int = 0
    requests: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    server: asyncio.Server | None = None

    async def __aenter__(self) -> "Website":
        self.server = await asyncio.start_server(self._serve, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self.server
        self.server.close()

    def url(self, path: str = "/resolve/model.bin") -> str:
        return f"http://{self.host}:{self.port}{path}"

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                method, path = head[0].split()[:2]
                headers = {
                    name.lower(): value
                    for name, _, value in (line.partition(": ") for line in head[1:] if line)
                }
                self.requests.append((method, path, headers))
                await self._answer(writer, method, path, headers)
        writer.close()

    async def _answer(
        self, writer: asyncio.StreamWriter, method: str, path: str, headers: dict[str, str]
    ) -> None:
        def head(status: str, size: int, *lines: str) -> None:
            shared = [f"Access-Control-Allow-Origin: {self.cors}"] if self.cors else []
            text = [f"HTTP/1.1 {status}", f"Content-Length: {size}", *shared, *lines]
            writer.write("\r\n".join(text).encode() + b"\r\n\r\n")

        if method == "OPTIONS":
            head("204 No Content", 0, "Access-Control-Allow-Headers: range")
            return
        if path.startswith("/resolve/"):
            linked = [f'X-Linked-ETag: "{SHA256}"'] if self.hashed else []
            target = f"http://localhost:{self.port}/file/{path.removeprefix('/resolve/')}"
            head("302 Found", 0, f"Location: {target}", *linked)
            return
        first, _, last = headers.get("range", "bytes=0-").removeprefix("bytes=").partition("-")
        start, end = int(first), min(int(last or len(CONTENT)), len(CONTENT) - 1)
        head(
            "206 Partial Content",
            end - start + 1,
            f"Content-Range: bytes {start}-{end}/{len(CONTENT)}",
            'ETag: "v1"',
        )
        for at in range(start, end + 1, 64 * 1024):
            writer.write(CONTENT[at : min(at + 64 * 1024, end + 1)])
            await writer.drain()
            await asyncio.sleep(64 * 1024 / self.rate)


def digest_header() -> str:
    return "sha-256=" + base64.b64encode(bytes.fromhex(SHA256)).decode()


class FakeGuest:
    """Speaks the page's side. `lies` changes the bytes it brings after the first ones."""

    def __init__(self, url: str, name: str = "Sara") -> None:
        parts = urlsplit(url)
        self.origin, self.code = f"http://{parts.netloc}", parts.fragment
        self.address = f"ws://{parts.netloc}/ws"
        self.name = name
        self.session = ""
        self.lies = False
        self.seen: list[dict[str, Any]] = []
        self.heard: list[dict[str, Any]] = []
        self.sent = 0
        self.leave_after = 0
        self.wire: ClientConnection | None = None
        self.credit: dict[int, int] = {}
        self.tasks: set[asyncio.Task[None]] = set()
        self.http = httpx.AsyncClient(follow_redirects=True)

    async def dial(self) -> ClientConnection:
        return await connect(self.address, origin=self.origin, max_size=None)  # type: ignore[arg-type]

    async def __aenter__(self) -> "FakeGuest":
        self.wire = await self.dial()
        if self.session:
            await self.say("back", session=self.session)
        else:
            await self.say("look", code=self.code)
            assert (await self.hear())["type"] == "offer"
            await self.say("join", code=self.code, name=self.name)
        joined = await self.hear()
        assert joined["type"] == "joined", joined
        self.session = joined["session"]
        self._run(self._listen())
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self.wire
        await self.wire.close()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.http.aclose()

    def _run(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def say(self, kind: str, **values: Any) -> None:
        assert self.wire
        await self.wire.send(json.dumps({"type": kind, **values}))

    async def hear(self) -> dict[str, Any]:
        assert self.wire
        return dict(json.loads(await self.wire.recv()))

    async def _listen(self) -> None:
        with contextlib.suppress(ConnectionClosed):
            while True:
                message = await self.hear()
                self.heard.append(message)
                if message["type"] == "get":
                    self.seen.append(message)
                    self.credit[message["id"]] = 2 * MIB
                    self._run(self._fetch(message))
                elif message["type"] == "ack" and message["id"] in self.credit:
                    self.credit[message["id"]] += message["bytes"]
                elif message["type"] == "cancel":
                    self.credit.pop(message["id"], None)

    async def _fetch(self, asked: dict[str, Any]) -> None:
        assert self.wire
        number = asked["id"]
        headers = {"Range": f"bytes={asked['start']}-{asked['end']}", "Origin": self.origin}
        with contextlib.suppress(ConnectionClosed, httpx.HTTPError):
            async with self.http.stream("GET", asked["url"], headers=headers) as reply:
                await self.say("reply", id=number, status=reply.status_code)
                async for chunk in reply.aiter_bytes(64 * 1024):
                    while self.credit.get(number, 1) <= 0:
                        await asyncio.sleep(0.005)
                    if number not in self.credit:
                        return
                    data = bytes(len(chunk)) if self.lies and asked["start"] else chunk
                    self.credit[number] -= len(data)
                    await self.wire.send(struct.pack(">I", number) + data)
                    self.sent += len(data)
                    if self.leave_after and self.sent > self.leave_after:
                        self.wire.transport.abort()
                        return
            await self.say("end", id=number)


async def main(url: str) -> None:
    """Help until the caller closes our input."""
    async with FakeGuest(url):
        await asyncio.to_thread(sys.stdin.read)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
