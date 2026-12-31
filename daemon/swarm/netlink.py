"""The kernel's list of links, addresses, and routes, read over rtnetlink. Needs no privilege."""

import asyncio
import ipaddress
import socket
import struct
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

_HEADER = struct.Struct("=IHHII")
_ATTRIBUTE = struct.Struct("=HH")
_LINK = struct.Struct("=BxHiII")
_ADDRESS = struct.Struct("=BBBBi")
_ROUTE = struct.Struct("=BBBBBBBBI")

RTM_GETLINK, RTM_GETADDR, RTM_GETROUTE = 18, 22, 26
NLMSG_ERROR, NLMSG_DONE = 2, 3
REQUEST_DUMP = 0x301  # NLM_F_REQUEST | NLM_F_DUMP
# RTMGRP_LINK, IPV4_IFADDR, IPV4_ROUTE, IPV6_IFADDR, IPV6_ROUTE
GROUPS = 0x1 | 0x10 | 0x40 | 0x100 | 0x400
IFF_UP, IFF_RUNNING = 0x1, 0x40
UNICAST = 1

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Link:
    index: int
    name: str
    up: bool
    mac: str
    kind: str  # "wireguard", "bridge", "veth"...; "" for hardware.


@dataclass(frozen=True)
class InterfaceAddress:
    index: int
    address: Address
    network: Network


@dataclass(frozen=True)
class Route:
    index: int
    destination: Network
    gateway: Address | None
    metric: int
    table: int


def _attributes(data: bytes) -> dict[int, bytes]:
    found: dict[int, bytes] = {}
    offset = 0
    while offset + _ATTRIBUTE.size <= len(data):
        length, kind = _ATTRIBUTE.unpack_from(data, offset)
        if length < _ATTRIBUTE.size:
            break
        found[kind & 0x3FFF] = data[offset + _ATTRIBUTE.size : offset + length]
        offset += (length + 3) & ~3
    return found


def _dump(request: int) -> Iterator[bytes]:
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as link:
        link.settimeout(5)
        link.bind((0, 0))
        body = bytes(16)
        link.send(_HEADER.pack(_HEADER.size + len(body), request, REQUEST_DUMP, 1, 0) + body)
        while True:
            data = link.recv(1 << 18)
            offset = 0
            while offset + _HEADER.size <= len(data):
                length, kind, *_ = _HEADER.unpack_from(data, offset)
                if kind == NLMSG_DONE:
                    return
                if kind == NLMSG_ERROR:
                    raise OSError("the kernel refused a netlink request")
                yield data[offset + _HEADER.size : offset + length]
                offset += (length + 3) & ~3


def links() -> list[Link]:
    found = []
    for body in _dump(RTM_GETLINK):
        _, _, index, flags, _ = _LINK.unpack_from(body)
        values = _attributes(body[_LINK.size :])
        info = _attributes(values.get(18, b""))  # IFLA_LINKINFO
        # The permanent address (54): Wi-Fi cards may show a different one to each network.
        mac = values.get(54) or values.get(1, b"")
        found.append(
            Link(
                index,
                values.get(3, b"").rstrip(b"\0").decode(),
                flags & (IFF_UP | IFF_RUNNING) == IFF_UP | IFF_RUNNING,
                mac.hex(":") if len(mac) == 6 else "",
                info.get(1, b"").rstrip(b"\0").decode(),  # IFLA_INFO_KIND
            )
        )
    return found


def addresses() -> list[InterfaceAddress]:
    found = []
    for body in _dump(RTM_GETADDR):
        family, prefix, _, _, index = _ADDRESS.unpack_from(body)
        values = _attributes(body[_ADDRESS.size :])
        raw = values.get(2) or values.get(1)  # IFA_LOCAL, IFA_ADDRESS
        if raw is None or family not in (socket.AF_INET, socket.AF_INET6):
            continue
        address = ipaddress.ip_address(raw)
        network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        found.append(InterfaceAddress(index, address, network))
    return found


def routes() -> list[Route]:
    found = []
    for body in _dump(RTM_GETROUTE):
        family, prefix, _, _, table, _, _, kind, _ = _ROUTE.unpack_from(body)
        if kind != UNICAST or family not in (socket.AF_INET, socket.AF_INET6):
            continue
        values = _attributes(body[_ROUTE.size :])
        if 4 not in values:  # RTA_OIF. Multipath routes have none and are not used here.
            continue
        empty = bytes(4 if family == socket.AF_INET else 16)
        destination = ipaddress.ip_address(values.get(1) or empty)
        gateway = ipaddress.ip_address(values[5]) if 5 in values else None
        found.append(
            Route(
                int.from_bytes(values[4], "little"),
                ipaddress.ip_network(f"{destination}/{prefix}", strict=False),
                gateway,
                int.from_bytes(values.get(6, b"\0"), "little"),
                int.from_bytes(values[15], "little") if 15 in values else table,
            )
        )
    return found


async def changes() -> AsyncIterator[None]:
    """Yields when a link, address, or route changed. Bursts are for the caller to join."""
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as link:
        link.setblocking(False)
        link.bind((0, GROUPS))
        while True:
            try:
                await loop.sock_recv(link, 1 << 16)
            except OSError:  # ENOBUFS: many at once were lost, so something did change.
                await asyncio.sleep(0.1)
            yield None
