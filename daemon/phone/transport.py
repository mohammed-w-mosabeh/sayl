"""How bytes get to a phone and back. Features see only Channel and Transport, so another
transport (Naseej, on iroh) can take the place of TLS over the local network.

A frame is a 4-byte length, a kind, and that many bytes. Kind 0 is a JSON message, kind 1 is data.
Something big gets a channel of its own, so TCP's flow control is all there is to manage.
"""

import asyncio
import contextlib
import ipaddress
import logging
import socket
import ssl
import struct
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from cryptography import x509

from daemon.phone.identity import Identity, fingerprint
from daemon.swarm import interfaces, netlink

log = logging.getLogger(__name__)

MESSAGE, DATA = 0, 1
_FRAME = struct.Struct(">IB")
LIMITS = {MESSAGE: 1 << 20, DATA: 1 << 18}
HANDSHAKE_SECONDS = 10.0
SEND_SECONDS = 20.0
MAX_CONNECTIONS = 32
PER_ADDRESS_BURST, PER_ADDRESS_SECONDS = 20, 3.0  # Then one connection every 3 s.
LAN_KINDS = {"wifi", "ethernet", "usb", "hotspot"}


class ChannelClosed(Exception):
    """The other side left, or broke the framing."""


class Channel(ABC):
    """One two-way stream of frames with one peer, whose key the transport has proven."""

    peer: str = ""  # Its fingerprint; "" for one that showed no key.
    address: str = ""

    @abstractmethod
    async def send(self, data: bytes, kind: int = MESSAGE) -> None: ...

    @abstractmethod
    async def receive(self) -> tuple[int, bytes]: ...

    @abstractmethod
    async def close(self) -> None: ...


Handler = Callable[[Channel], Awaitable[None]]


class Transport(ABC):
    """Accepts channels while open. `trust` lists the certificates that may authenticate."""

    problem: str = ""  # "", or why nothing listens: port, no_network.

    @abstractmethod
    async def open(self, handler: Handler, trust: Iterable[bytes]) -> None:
        """Start, or apply a new trust list or network. Channels already open stay open."""

    @abstractmethod
    async def close(self) -> None: ...

    @property
    @abstractmethod
    def addresses(self) -> list[str]: ...


class StreamChannel(Channel):
    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: str, address: str
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.address = address
        self.sending = asyncio.Lock()

    async def send(self, data: bytes, kind: int = MESSAGE) -> None:
        if len(data) > LIMITS[kind]:
            raise ValueError("the frame is too large")
        async with self.sending:
            try:
                self.writer.write(_FRAME.pack(len(data), kind) + data)
                async with asyncio.timeout(SEND_SECONDS):
                    await self.writer.drain()
            except (OSError, TimeoutError) as error:
                raise ChannelClosed("the phone does not take data") from error

    async def receive(self) -> tuple[int, bytes]:
        try:
            size, kind = _FRAME.unpack(await self.reader.readexactly(_FRAME.size))
            if size > LIMITS.get(kind, -1):
                raise ChannelClosed("a frame of the wrong kind or size")
            return kind, await self.reader.readexactly(size)
        except (OSError, asyncio.IncompleteReadError) as error:
            raise ChannelClosed("the phone left") from error

    async def close(self) -> None:
        self.writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(2):
                await self.writer.wait_closed()


@dataclass(frozen=True)
class Lan:
    """One of this computer's addresses that a phone nearby can reach."""

    name: str
    index: int
    address: ipaddress.IPv4Address | ipaddress.IPv6Address
    network: ipaddress.IPv4Network | ipaddress.IPv6Network


PRIVATE = [
    ipaddress.ip_network(item)
    for item in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
]


def pick_lan(
    links: Iterable[netlink.Link],
    addresses: Iterable[netlink.InterfaceAddress],
    kind_of: Callable[[netlink.Link], str] = interfaces.classify,
) -> list[Lan]:
    """Private addresses of real network cards. Never a public address, a VPN, or a container."""
    cards = {link.index: link.name for link in links if link.up and kind_of(link) in LAN_KINDS}
    found = [
        Lan(cards[item.index], item.index, item.address, item.network)
        for item in addresses
        if item.index in cards
        and any(
            item.address.version == private.version and item.address in private
            for private in PRIVATE
        )
    ]
    return sorted(found, key=lambda lan: (lan.address.version, lan.index))


def lan_addresses() -> list[Lan]:
    return pick_lan(netlink.links(), netlink.addresses())


class Buckets:
    """A small allowance per address, refilled slowly."""

    def __init__(
        self, burst: float, seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.burst, self.seconds, self.clock = burst, seconds, clock
        self.levels: dict[str, tuple[float, float]] = {}

    def take(self, key: str) -> bool:
        now = self.clock()
        if len(self.levels) > 1000:
            full = self.burst * self.seconds
            self.levels = {k: v for k, v in self.levels.items() if now - v[1] < full}
        level, at = self.levels.get(key, (self.burst, now))
        level = min(self.burst, level + (now - at) / self.seconds)
        allowed = level >= 1
        self.levels[key] = (level - 1 if allowed else level, now)
        return allowed

    def give_back(self, key: str) -> None:
        level, at = self.levels.get(key, (self.burst, self.clock()))
        self.levels[key] = (min(self.burst, level + 1), at)


class TlsTransport(Transport):
    """TLS 1.3 on every LAN address. A phone proves its pinned key with a client certificate; one
    that shows none gets a channel with no peer, which is only good for pairing."""

    def __init__(
        self,
        identity: Identity,
        port: int,
        lan: Callable[[], list[Lan]] = lan_addresses,
    ) -> None:
        self.identity = identity
        self.port = port
        self.lan = lan
        self.handler: Handler | None = None
        self.context: ssl.SSLContext | None = None
        self.listeners: dict[Lan, tuple[socket.socket, asyncio.Task[None]]] = {}
        self.connections: set[asyncio.Task[None]] = set()
        self.buckets = Buckets(PER_ADDRESS_BURST, PER_ADDRESS_SECONDS)

    @property
    def addresses(self) -> list[str]:
        return [str(lan.address) for lan in self.listeners]

    @property
    def interfaces(self) -> set[int]:
        return {lan.index for lan in self.listeners}

    def _context(self, trust: Iterable[bytes]) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.num_tickets = 0  # Every connection proves the key again.
        context.load_cert_chain(self.identity.file)
        context.verify_mode = ssl.CERT_OPTIONAL
        for certificate in trust:
            context.load_verify_locations(cadata=certificate)
        return context

    async def open(self, handler: Handler, trust: Iterable[bytes]) -> None:
        self.handler = handler
        self.context = self._context(trust)
        try:
            wanted = await asyncio.to_thread(self.lan)
        except OSError as error:
            log.warning("cannot read the network addresses: %s", error)
            wanted = []
        for lan in [lan for lan in self.listeners if lan not in wanted]:
            await self._drop(lan)
        self.problem = "" if wanted else "no_network"
        for lan in wanted:
            if lan in self.listeners:
                continue
            try:
                listener = self._listen(lan)
            except OSError as error:
                log.warning("cannot listen for phones on %s: %s", lan.name, error)
                continue
            task = asyncio.create_task(self._accept(lan, listener))
            self.listeners[lan] = (listener, task)
        if wanted and not self.listeners:
            self.problem = "port"

    def _listen(self, lan: Lan) -> socket.socket:
        family = socket.AF_INET if lan.address.version == 4 else socket.AF_INET6
        listener = socket.socket(family, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.setblocking(False)
            listener.bind((str(lan.address), self.port))
            listener.listen(16)
        except OSError:
            listener.close()
            raise
        return listener

    async def _drop(self, lan: Lan) -> None:
        listener, task = self.listeners.pop(lan)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        listener.close()

    async def close(self) -> None:
        for lan in list(self.listeners):
            await self._drop(lan)
        for task in list(self.connections):
            task.cancel()
        await asyncio.gather(*self.connections, return_exceptions=True)
        self.problem = ""

    async def _accept(self, lan: Lan, listener: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                connection, name = await loop.sock_accept(listener)
            except OSError as error:
                log.warning("accepting a phone failed: %s", error)
                await asyncio.sleep(1)
                continue
            address = str(name[0]).split("%")[0]
            # Before any TLS work. The kernel would also take packets routed from elsewhere.
            if (
                ipaddress.ip_address(address) not in lan.network
                or len(self.connections) >= MAX_CONNECTIONS
                or not self.buckets.take(address)
            ):
                connection.close()
                continue
            task = asyncio.create_task(self._serve(connection, address))
            self.connections.add(task)
            task.add_done_callback(self.connections.discard)

    async def _serve(self, connection: socket.socket, address: str) -> None:
        assert self.handler is not None and self.context is not None  # noqa: S101 - set by open()
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=1 << 18)
        protocol = asyncio.StreamReaderProtocol(reader)
        try:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            transport, _ = await loop.connect_accepted_socket(
                lambda: protocol,
                connection,
                ssl=self.context,
                ssl_handshake_timeout=HANDSHAKE_SECONDS,
                ssl_shutdown_timeout=2,
            )
        except (OSError, ssl.SSLError) as error:
            log.info("a phone connection failed: %s", getattr(error, "reason", None) or error)
            connection.close()
            return
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        peer = fingerprint(x509.load_der_x509_certificate(der)) if der else ""
        if peer:
            self.buckets.give_back(address)  # The ration is for strangers.
        channel = StreamChannel(reader, writer, peer, address)
        try:
            await self.handler(channel)
        except ChannelClosed:
            pass
        except Exception:
            log.exception("a phone connection broke")
        finally:
            await channel.close()
