"""A phone made of Python: its own key, a pin on the computer's key, and the real protocol.

It follows docs/PHONE_PROTOCOL.md and shares no code with the daemon, so a change on one side
that breaks the other shows up here. By hand, with a code from `POST /phones/pairing`:

    python -m tests.fake_phone 'sayl://pair?...' https://example.org/file.iso
"""

import asyncio
import base64
import contextlib
import datetime
import hashlib
import json
import socket
import ssl
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID


class PinMismatch(Exception):
    pass


def make_certificate(key: Any, *, days: int = 3650, signer: Any = None) -> x509.Certificate:
    """Like the one Android's keystore makes: self-signed, with no extensions at all."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Sayl Helper")])
    start = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    end = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=days)
    builder = x509.CertificateBuilder().subject_name(name).issuer_name(name)
    builder = builder.public_key(key.public_key()).serial_number(1)
    return builder.not_valid_before(start).not_valid_after(end).sign(signer or key, hashes.SHA256())


class FakePhone:
    def __init__(self, folder: Path, name: str = "Pixel", signer: Any = None) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.certificate = make_certificate(self.key, signer=signer)
        self.file = folder / f"{name}.pem"
        self.file.write_bytes(
            self.key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + self.certificate.public_bytes(serialization.Encoding.PEM)
        )
        self.pin = ""
        self.code = ""
        self.port = 0
        self.address = ""

    @property
    def der(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.DER)

    def scan(self, uri: str) -> None:
        parts = urlsplit(uri)
        assert (parts.scheme, parts.netloc) == ("sayl", "pair")
        values = {key: value[0] for key, value in parse_qs(parts.query).items()}
        assert values["v"] == "1"
        self.pin, self.code = values["k"], values["c"]
        self.port, self.address = int(values["p"]), values["a"].split(",")[0]

    async def connect(self, *, show_key: bool = True) -> "Wire":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # The pin below is the check.
        if show_key:
            context.load_cert_chain(self.file)
        reader, writer = await asyncio.open_connection(self.address, self.port, ssl=context)
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        key = x509.load_der_x509_certificate(der).public_key()
        spki = key.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        seen = base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).rstrip(b"=").decode()
        if seen != self.pin:
            writer.close()
            raise PinMismatch(seen)
        return Wire(reader, writer)

    async def pair(self, uri: str) -> dict[str, Any]:
        self.scan(uri)
        async with await self.connect(show_key=False) as wire:
            await wire.send(
                "pair",
                v=1,
                code=self.code,
                name=self.name,
                certificate=base64.b64encode(self.der).decode(),
            )
            return await wire.receive()

    async def hello(self) -> "Wire":
        """Connected and welcomed, with the first queue already read into `wire.queue`."""
        wire = await self.connect()
        await wire.send("hello", v=1, app="test", name=self.name)
        wire.welcome = await wire.receive()
        assert wire.welcome["type"] == "welcome", wire.welcome
        wire.queue = await wire.until("queue")
        return wire


class Wire:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.welcome: dict[str, Any] = {}
        self.queue: dict[str, Any] = {}

    async def __aenter__(self) -> "Wire":
        return self

    async def __aexit__(self, *_: object) -> None:
        self.writer.close()

    async def raw(self, data: bytes, kind: int = 0) -> None:
        self.writer.write(struct.pack(">IB", len(data), kind) + data)
        await self.writer.drain()

    async def send(self, kind: str, **values: Any) -> None:
        await self.raw(json.dumps({"type": kind, **values}).encode())

    async def receive(self) -> dict[str, Any]:
        async with asyncio.timeout(10):
            size, kind = struct.unpack(">IB", await self.reader.readexactly(5))
            assert kind == 0
            found: dict[str, Any] = json.loads(await self.reader.readexactly(size))
            return found

    async def until(self, kind: str) -> dict[str, Any]:
        while True:
            message = await self.receive()
            if message["type"] == kind:
                return message

    async def closed(self) -> bool:
        """Nothing but the end is left to read."""
        async with asyncio.timeout(10):
            try:
                return await self.reader.read() == b""
            except (ConnectionError, ssl.SSLError):
                return True


class Lender:
    """A phone that lends its mobile data: opens the lines it is asked for and fetches on them.

    `card` ties its requests to one network card, which then plays the mobile network.
    """

    def __init__(self, phone: FakePhone, card: str = "") -> None:
        self.phone = phone
        self.card = card
        self.left: int | None = None  # Bytes its own quota still allows.
        self.seen: list[dict[str, Any]] = []
        self.sent = 0
        self.opened = 0
        self.break_after = 0  # Hang up a line after this many bytes, once.
        self.refuse_lines = False
        self.stopping = ""  # A reason to stop in the middle, such as "battery".
        self.tasks: set[asyncio.Task[None]] = set()
        self.wire: Wire | None = None
        self.state: dict[str, Any] = {"state": "ok", "battery": 80, "network": "4G"}

    async def __aenter__(self) -> "Lender":
        self.wire = await self.phone.hello()
        await self.say()
        self._run(self._listen(self.wire))
        return self

    async def __aexit__(self, *_: object) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        assert self.wire
        self.wire.writer.close()

    def _run(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def say(self, **changes: Any) -> None:
        self.state |= changes
        assert self.wire
        await self.wire.send("source", **self.state, left=self.left)

    async def _listen(self, wire: Wire) -> None:
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                size, _ = struct.unpack(">IB", await wire.reader.readexactly(5))
                message = json.loads(await wire.reader.readexactly(size))
                if message["type"] == "lines" and not self.refuse_lines:
                    for _ in range(message["count"]):
                        self._run(self._line())

    async def _line(self) -> None:
        self.opened += 1
        async with await self.phone.connect() as wire:
            await wire.send("line", v=1)
            with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
                while True:
                    size, _ = struct.unpack(">IB", await wire.reader.readexactly(5))
                    request = json.loads(await wire.reader.readexactly(size))
                    assert request["type"] == "get"
                    self.seen.append(request)
                    if not await self._fetch(wire, request):
                        return

    async def _fetch(self, wire: Wire, request: dict[str, Any]) -> bool:
        parts = urlsplit(request["url"])
        link = socket.socket()
        link.setblocking(False)
        if self.card:
            link.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.card.encode())
        try:
            address = (parts.hostname or "", parts.port or 80)
            await asyncio.get_running_loop().sock_connect(link, address)
        except OSError:
            link.close()
            await wire.send("failed", code="network")
            return True
        reader, writer = await asyncio.open_connection(sock=link)
        try:
            path = parts.path + (f"?{parts.query}" if parts.query else "")
            head = [f"GET {path} HTTP/1.1", f"Host: {parts.netloc}", "Connection: close"]
            head += [f"{name}: {value}" for name, value in request["headers"].items()]
            writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
            answer = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            headers = dict(line.split(": ", 1) for line in answer[1:] if line)
            await wire.send("reply", status=int(answer[0].split()[1]), headers=headers)
            length = headers.get("Content-Length")
            missing = int(length or 1 << 50)
            while missing:
                data = await reader.read(min(missing, 64 * 1024))
                if not data and length is None:
                    break
                if not data:
                    await wire.send("failed", code="network")
                    return True
                missing -= len(data)
                self.sent += len(data)
                if self.left is not None:
                    self.left -= len(data)
                    if self.left < 0:
                        await wire.send("failed", code="quota")
                        await self.say(state="quota")
                        return True
                if self.stopping:
                    await wire.send("failed", code=self.stopping)
                    await self.say(state=self.stopping)
                    return True
                await wire.raw(data, 1)
                if self.break_after and self.sent >= self.break_after:
                    self.break_after = 0
                    return False
            await wire.send("end")
            return True
        finally:
            writer.close()


async def share(uri: str, links: list[str], folder: Path) -> list[dict[str, Any]]:
    """Pair, send the links, and give back what became of them."""
    phone = FakePhone(folder)
    answer = await phone.pair(uri)
    if answer["type"] != "paired":
        raise SystemExit(f"not paired: {answer}")
    async with await phone.hello() as wire:
        rows = [{"id": f"link-{n:04}", "url": url} for n, url in enumerate(links)]
        await wire.send("add", links=rows)
        results: list[dict[str, Any]] = (await wire.until("added"))["links"]
        return results


def rsa_key() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


async def lend(uri: str, folder: Path) -> None:
    """Pair and lend until the caller closes our input."""
    phone = FakePhone(folder)
    assert (await phone.pair(uri))["type"] == "paired"
    async with Lender(phone) as lender:
        lender.left = 800_000_000
        await lender.say()
        await asyncio.to_thread(sys.stdin.read)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        if sys.argv[1] == "--lend":
            asyncio.run(lend(sys.argv[2], Path(directory)))
            raise SystemExit
        print(json.dumps(asyncio.run(share(sys.argv[1], sys.argv[2:], Path(directory)))))
