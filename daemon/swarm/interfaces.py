"""Which network interfaces lead to the internet, what they are, and which ones share a line."""

import ipaddress
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jeepney import DBusAddress, MessageType, Properties, new_method_call
from jeepney.io.asyncio import DBusRouter, open_dbus_router

from daemon.swarm import netlink

log = logging.getLogger(__name__)

SYS = Path("/sys/class/net")
MAIN_TABLE = 254
USB_DRIVERS = {"rndis_host", "cdc_ether", "cdc_ncm", "cdc_eem", "ipheth"}
CELLULAR_DRIVERS = {"qmi_wwan", "cdc_mbim", "mhi_net", "iosm"}
TUNNELS = {"wireguard", "tun", "ppp", "ipip", "sit", "gre", "ip6tnl", "vti", "vti6", "xfrm"}
IFF_TAP = 0x2
# The addresses phones give themselves as a hotspot: Android's old default, and iOS.
HOTSPOT_GATEWAYS = {ipaddress.ip_address("192.168.43.1"), ipaddress.ip_address("172.20.10.1")}
METERED_KINDS = {"usb", "hotspot", "cellular"}
EVERYTHING = {ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")}
HALVES = {ipaddress.ip_network("0.0.0.0/1"), ipaddress.ip_network("128.0.0.0/1")}


@dataclass(frozen=True)
class Interface:
    name: str
    index: int
    kind: str  # wifi, ethernet, usb, hotspot, cellular, vpn, virtual
    mac: str
    problem: str = ""  # "", or why it cannot be a source: down, no_address, no_route, virtual...
    metered: bool = False
    primary: bool = False  # What the system uses for everything else.
    metric: int = 0
    upstream: str = ""  # The same for two interfaces that lead to the same router.
    families: frozenset[int] = frozenset()  # 4, 6
    dns: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"mac:{self.mac}" if self.mac else f"if:{self.name}"


@dataclass
class Snapshot:
    interfaces: list[Interface] = field(default_factory=list)
    vpn: bool = False  # Everything goes through a tunnel. Going around it would betray it.


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def classify(link: netlink.Link, sys: Path = SYS) -> str:
    """wifi, ethernet, usb, cellular, vpn, or virtual (bridges, containers, machines)."""
    folder = sys / link.name
    if link.kind in TUNNELS:
        flags = _read(folder / "tun_flags")
        return "virtual" if flags and int(flags, 16) & IFF_TAP else "vpn"
    if link.kind or link.name == "lo" or not (folder / "device").exists():
        return "virtual"
    driver = ""
    if (folder / "device/driver").exists():
        driver = (folder / "device/driver").resolve().name
    if driver in CELLULAR_DRIVERS or link.name.startswith("wwan"):
        return "cellular"
    if (folder / "wireless").exists() or (folder / "phy80211").exists():
        return "wifi"
    return "usb" if driver in USB_DRIVERS else "ethernet"


def strict_filter(name: str, proc: Path = Path("/proc/sys/net/ipv4/conf")) -> bool:
    """rp_filter 1 drops the answers on any interface that is not the best route."""
    values = [_read(proc / which / "rp_filter") for which in ("all", name)]
    return max((int(value) for value in values if value.isdigit()), default=0) == 1


def neighbours(table: Path = Path("/proc/net/arp")) -> dict[tuple[str, str], str]:
    """(interface, address) -> hardware address."""
    found = {}
    for line in _read(table).splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 6 and fields[3] != "00:00:00:00:00:00":
            found[fields[5], fields[0]] = fields[3]
    return found


def upstream_of(
    name: str,
    gateway: netlink.Address,
    networks: Iterable[netlink.Network],
    macs: Mapping[Any, str],
) -> str:
    """Two interfaces on one router have the same gateway in the same network. Two different
    routers often do too (192.168.1.1), and then their hardware addresses differ."""
    network = next((str(net) for net in networks if gateway in net), "")
    return f"{gateway}@{network}@{macs.get((name, str(gateway)), '')}"


def same_upstream(one: str, other: str) -> bool:
    if not one or not other:
        return False  # One of them has no router.
    (gateway, network, mac), (gateway2, network2, mac2) = one.split("@"), other.split("@")
    if (gateway, network) != (gateway2, network2):
        return False
    return not (mac and mac2 and mac != mac2)


def build(
    links: Iterable[netlink.Link],
    addresses: Iterable[netlink.InterfaceAddress],
    routes: Iterable[netlink.Route],
    managed: Mapping[str, "Managed"],
    *,
    kind_of: Callable[[netlink.Link], str] = classify,
    strict: Callable[[str], bool] = strict_filter,
    macs: Mapping[Any, str] | None = None,
) -> Snapshot:
    macs = neighbours() if macs is None else macs
    addresses, routes = list(addresses), list(routes)
    snapshot = Snapshot()
    defaults = [route for route in routes if route.destination in EVERYTHING]
    main = [route for route in defaults if route.table == MAIN_TABLE]
    best = min(main, key=lambda route: (route.destination.version == 6, route.metric), default=None)
    for link in links:
        kind = kind_of(link)
        own = [item for item in addresses if item.index == link.index]
        # is_global is wrong for private IPv4, which nearly every home line uses.
        usable = [item for item in own if not item.address.is_link_local]
        via = [route for route in main if route.index == link.index and route.gateway is not None]
        gateway = min(
            via, key=lambda route: (route.destination.version, route.metric), default=None
        )
        if kind == "vpn" and link.up:
            mine = {route.destination for route in routes if route.index == link.index}
            if mine & EVERYTHING or mine >= HALVES:
                snapshot.vpn = True
        if kind == "virtual":
            continue
        if kind == "wifi" and gateway is not None and gateway.gateway in HOTSPOT_GATEWAYS:
            kind = "hotspot"
        problem = ""
        if not link.up:
            problem = "down"
        elif not usable:
            problem = "no_address"
        elif gateway is None:
            problem = "no_route"
        elif strict(link.name) and best is not None and best.index != link.index:
            problem = "strict_filter"
        said = managed.get(link.name, Managed())
        snapshot.interfaces.append(
            Interface(
                link.name,
                link.index,
                kind,
                link.mac,
                problem,
                said.metered if said.metered is not None else kind in METERED_KINDS,
                best is not None and best.index == link.index,
                gateway.metric if gateway else 0,
                upstream_of(link.name, gateway.gateway, (item.network for item in own), macs)
                if gateway and gateway.gateway
                else "",
                frozenset(route.destination.version for route in via),
                said.dns,
            )
        )
    return snapshot


# NetworkManager


NM = "org.freedesktop.NetworkManager"
METERED = {1: True, 2: False, 3: True}  # NM_METERED: yes, no, guess yes. 0 and 4 say little.


@dataclass(frozen=True)
class Managed:
    metered: bool | None = None
    dns: tuple[str, ...] = ()


async def _properties(router: DBusRouter, path: str, interface: str) -> dict[str, Any]:
    address = DBusAddress(path, NM, interface)
    reply = await router.send_and_get_reply(Properties(address).get_all())
    if reply.header.message_type is MessageType.error:
        return {}
    return {name: value for name, (_, value) in reply.body[0].items()}


async def network_manager(names: Iterable[str]) -> dict[str, Managed]:
    """What NetworkManager knows. {} without it: Sayl then goes by the kind of interface."""
    found: dict[str, Managed] = {}
    try:
        async with open_dbus_router("SYSTEM") as router:
            for name in names:
                call = new_method_call(
                    DBusAddress(f"/{NM.replace('.', '/')}", NM, NM),
                    "GetDeviceByIpIface",
                    "s",
                    (name,),
                )
                reply = await router.send_and_get_reply(call)
                if reply.header.message_type is MessageType.error:
                    continue
                device = await _properties(router, reply.body[0], f"{NM}.Device")
                servers: list[str] = []
                for version in ("4", "6"):
                    path = device.get(f"Ip{version}Config", "/")
                    if path != "/":
                        config = await _properties(router, path, f"{NM}.IP{version}Config")
                        servers += [
                            row["address"][1]
                            for row in config.get("NameserverData", [])
                            if "address" in row
                        ]
                found[name] = Managed(METERED.get(device.get("Metered", 0)), tuple(servers))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
        log.info("NetworkManager is not available: %s", error)
    return found
