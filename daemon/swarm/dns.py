"""A small DNS client that asks the name servers of one interface, through that interface.

The system's resolver would send the question over the main connection, and content networks
answer with servers near the asker: the other line would then be sent to a distant one.
"""

import asyncio
import ipaddress
import secrets
import socket
import struct
import time
from collections.abc import Callable, Sequence

A, AAAA = 1, 28
TIMEOUT = 2.0
CACHE_SECONDS = 60.0


class DnsError(Exception):
    pass


def question(name: str, kind: int, number: int) -> bytes:
    labels = name.rstrip(".").encode("idna").split(b".")
    if any(not 0 < len(label) < 64 for label in labels):
        raise DnsError("not a host name")
    encoded = b"".join(bytes([len(label)]) + label for label in labels) + b"\0"
    return (
        struct.pack("!HHHHHH", number, 0x0100, 1, 0, 0, 0) + encoded + struct.pack("!HH", kind, 1)
    )


def _skip_name(data: bytes, offset: int) -> int:
    while True:
        length = data[offset]
        if length & 0xC0:
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def answers(data: bytes, asked: bytes, kind: int) -> list[str]:
    """The addresses in a reply, which has to repeat the number and the question."""
    try:
        number, flags, questions, count, _, _ = struct.unpack_from("!HHHHHH", data)
        if (
            number != int.from_bytes(asked[:2])
            or not flags & 0x8000
            or questions != 1
            or data[12 : len(asked)].lower() != asked[12:].lower()
        ):
            raise DnsError("not the answer to this question")
        if flags & 0xF:
            raise DnsError("the name server found nothing")
        offset = len(asked)
        found = []
        for _ in range(count):
            offset = _skip_name(data, offset)
            type_, class_, _, length = struct.unpack_from("!HHIH", data, offset)
            offset += 10
            if type_ == kind and class_ == 1:
                found.append(str(ipaddress.ip_address(data[offset : offset + length])))
            offset += length
        return found
    except (struct.error, IndexError, ValueError) as error:
        raise DnsError("a damaged DNS answer") from error


class Resolver:
    def __init__(
        self, servers: Sequence[str], open_socket: Callable[[int, int], socket.socket]
    ) -> None:
        self.servers = servers
        self.open_socket = open_socket  # (family, type) -> a socket bound to the interface.
        self.cache: dict[str, tuple[float, list[str]]] = {}

    async def _ask(self, server: str, name: str, kind: int) -> list[str]:
        loop = asyncio.get_running_loop()
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        asked = question(name, kind, secrets.randbelow(1 << 16))
        with self.open_socket(family, socket.SOCK_DGRAM) as link:
            await loop.sock_connect(link, (server, 53))
            await loop.sock_sendall(link, asked)
            async with asyncio.timeout(TIMEOUT):
                while True:
                    data = await loop.sock_recv(link, 4096)
                    if data[:2] == asked[:2]:
                        return answers(data, asked, kind)

    async def resolve(self, host: str, kinds: Sequence[int] = (A,)) -> list[str]:
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        kept = self.cache.get(host)
        if kept is not None and kept[0] > time.monotonic():
            return kept[1]
        found: list[str] = []
        if "." in host.rstrip(".") and not host.endswith((".local", ".localhost")):
            for server in self.servers:
                for kind in kinds:
                    try:
                        found += await self._ask(server, host, kind)
                    except (OSError, TimeoutError, DnsError):
                        continue
                if found:
                    break
        if not found:  # Local names, /etc/hosts, encrypted DNS: the system knows more.
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            wanted = {socket.AF_INET: A, socket.AF_INET6: AAAA}
            found = [str(info[4][0]) for info in infos if wanted.get(info[0]) in kinds]
        found = list(dict.fromkeys(found))
        self.cache[host] = (time.monotonic() + CACHE_SECONDS, found)
        return found
