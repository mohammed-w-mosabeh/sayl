"""LocalInterface: a source that is a network interface of this computer.

Each socket is tied to its interface with SO_BINDTODEVICE before it connects. Since Linux 5.7 a
normal user may do that once per socket, so Sayl needs no root, no capability, and no routing
rules. httpcore sets socket options only after connecting, hence the backend here.
"""

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from ssl import SSLContext
from typing import Any

import anyio
import httpcore
from anyio.abc import ByteStream, SocketStream
from anyio.streams.tls import TLSAttribute, TLSStream

from daemon.net import ssl_context
from daemon.swarm.dns import AAAA, A, Resolver
from daemon.swarm.interfaces import Interface
from daemon.swarm.source import Reply, Source, SourceError

CONNECT_SECONDS = 10.0
READ_SECONDS = 15.0
ADDRESSES = 3  # Tried in turn when a host has many.


def bound_socket(interface: str, family: int, kind: int) -> socket.socket:
    link = socket.socket(family, kind)
    try:
        link.setblocking(False)
        link.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
    except OSError:
        link.close()
        raise
    return link


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, stream: ByteStream) -> None:
        self.stream = stream

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        try:
            with anyio.fail_after(timeout):
                return await self.stream.receive(max_bytes)
        except anyio.EndOfStream:
            return b""
        except TimeoutError as error:
            raise httpcore.ReadTimeout("no data arrived") from error
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, OSError) as error:
            raise httpcore.ReadError(str(error)) from error

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if not buffer:
            return
        try:
            with anyio.fail_after(timeout):
                await self.stream.send(buffer)
        except TimeoutError as error:
            raise httpcore.WriteTimeout("the request could not be sent") from error
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, OSError) as error:
            raise httpcore.WriteError(str(error)) from error

    async def aclose(self) -> None:
        await self.stream.aclose()

    async def start_tls(
        self,
        ssl_context: SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            with anyio.fail_after(timeout):
                wrapped = await TLSStream.wrap(
                    self.stream,
                    server_side=False,
                    hostname=server_hostname,
                    ssl_context=ssl_context,
                    standard_compatible=False,
                )
        except TimeoutError as error:
            await self.aclose()
            raise httpcore.ConnectTimeout("the TLS handshake took too long") from error
        except (anyio.BrokenResourceError, anyio.EndOfStream, OSError) as error:
            await self.aclose()  # ssl.SSLError is an OSError.
            raise httpcore.ConnectError(str(error)) from error
        return _Stream(wrapped)

    def get_extra_info(self, info: str) -> Any:
        if info == "ssl_object" and isinstance(self.stream, TLSStream):
            return self.stream.extra(TLSAttribute.ssl_object, None)  # noqa: S610 - anyio, not Django
        return None


class BoundBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, interface: Interface) -> None:
        self.interface = interface
        self.resolver = Resolver(
            interface.dns, lambda family, kind: bound_socket(interface.name, family, kind)
        )

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        kinds = [kind for family, kind in ((4, A), (6, AAAA)) if family in self.interface.families]
        last = "the name has no address"
        try:
            async with asyncio.timeout(timeout):
                for address in (await self.resolver.resolve(host, kinds))[:ADDRESSES]:
                    try:
                        return await self._connect(address, port)
                    except OSError as error:
                        last = str(error)
        except TimeoutError as error:
            raise httpcore.ConnectTimeout("connecting took too long") from error
        except OSError as error:
            raise httpcore.ConnectError(str(error)) from error
        raise httpcore.ConnectError(last)

    async def _connect(self, address: str, port: int) -> httpcore.AsyncNetworkStream:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        link = bound_socket(self.interface.name, family, socket.SOCK_STREAM)
        try:
            link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            await asyncio.get_running_loop().sock_connect(link, (address, port))
            return _Stream(await SocketStream.from_socket(link))
        except BaseException:
            link.close()
            raise

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("not a network interface")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class LocalInterface(Source):
    kind = "interface"
    trusted = True  # The same computer.

    def __init__(self, interface: Interface) -> None:
        super().__init__(interface.key, interface.name)
        self.pool: httpcore.AsyncConnectionPool | None = None
        self._stale: list[httpcore.AsyncConnectionPool] = []
        self.interface = interface
        self.update(interface)

    def update(self, interface: Interface) -> bool:
        """Follow the kernel. True when connections made before are of no use now."""
        moved = (
            interface.index != self.interface.index
            or interface.upstream != self.interface.upstream
            or bool(interface.problem)
        )
        renewed = moved or interface.dns != self.interface.dns
        self.interface = interface
        self.label = interface.name
        self.problem = interface.problem
        self.upstream = interface.upstream
        said = self.rule.metered
        self.metered = interface.metered if said is None else said
        if renewed:
            if self.pool is not None:
                self._stale.append(self.pool)  # May still carry a request.
            self.pool = None
        return moved

    def _pool(self) -> httpcore.AsyncConnectionPool:
        if self.pool is None:
            self.pool = httpcore.AsyncConnectionPool(
                ssl_context=ssl_context(),
                max_connections=64,
                keepalive_expiry=15,
                network_backend=BoundBackend(self.interface),
            )
        return self.pool

    @asynccontextmanager
    async def get(self, url: str, headers: Mapping[str, str]) -> AsyncIterator[Reply]:
        timeouts = {"connect": CONNECT_SECONDS, "read": READ_SECONDS, "write": 10, "pool": 30}
        began = time.monotonic()
        try:
            async with self._pool().stream(
                "GET", url, headers=list(headers.items()), extensions={"timeout": timeouts}
            ) as response:
                self.stats.request(time.monotonic() - began)
                names = {
                    name.decode("latin-1").lower(): value.decode("latin-1")
                    for name, value in response.headers
                }
                yield Reply(response.status, names, self._body(response))
        except (
            httpcore.NetworkError,
            httpcore.TimeoutException,
            httpcore.ProtocolError,
            httpcore.UnsupportedProtocol,
        ) as error:
            self.stats.failure()
            raise SourceError(str(error) or type(error).__name__) from error

    async def _body(self, response: httpcore.Response) -> AsyncIterator[bytes]:
        async for chunk in response.aiter_stream():
            yield chunk

    async def close(self) -> None:
        pools, self._stale = [*self._stale, *([self.pool] if self.pool else [])], []
        self.pool = None
        for pool in pools:
            await pool.aclose()
