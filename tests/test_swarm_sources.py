"""Finding the connections, judging them, and speaking through them."""

import asyncio
import json
import socket
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from daemon.engines.base import SwarmOptions
from daemon.events import EventBus
from daemon.swarm import netlink
from daemon.swarm.dns import AAAA, A, DnsError, Resolver, answers, question
from daemon.swarm.interfaces import (
    Interface,
    Managed,
    Snapshot,
    build,
    classify,
    same_upstream,
    strict_filter,
)
from daemon.swarm.local import LocalInterface
from daemon.swarm.manager import SourceManager, parse_settings
from daemon.swarm.scheduler import Dropped, follow
from daemon.swarm.source import OVERHEAD, Quota, Reply, SourceError
from tests.stack import running_stack
from tests.swarm_fakes import MIB, FakeSource, content


def card(name: str, **changes: Any) -> Interface:
    number = sum(name.encode())
    base = Interface(
        name,
        number,
        "ethernet",
        f"02:00:00:00:{number // 256:02x}:{number % 256:02x}",
        upstream=f"10.0.{number % 200}.1@10.0.{number % 200}.0/24@",
        families=frozenset({4}),
    )
    return replace(base, **changes)


# Rules and quotas


def test_a_quota_counts_reserves_and_starts_again(monkeypatch: pytest.MonkeyPatch) -> None:
    quota = Quota()
    quota.limit, quota.period = 1000, "day"
    first = quota.reserve(500)
    assert first == 520  # With the packet headers.
    assert quota.left == int(480 / OVERHEAD)
    quota.release(first)
    quota.charge(1000)
    assert quota.spent and quota.left == 0
    quota.name = "2001-01-01"  # Yesterday, at the latest.
    assert not quota.spent and quota.used == 0


@pytest.mark.parametrize(
    "value",
    [
        [],
        {"mode": "sometimes"},
        {"echo_url": "file:///etc/passwd"},
        {"rules": {"../x": {}}},
        {"rules": {"if:eth0": {"quota": -1}}},
        {"rules": {"if:eth0": {"priority": True}}},
        {"rules": {"if:eth0": {"max_share": 0}}},
        {"rules": {"if:eth0": {"period": "hour"}}},
        {"rules": {"if:eth0": {"enabled": "yes"}}},
    ],
)
def test_bad_settings_are_refused(value: Any) -> None:
    with pytest.raises(ValueError):
        parse_settings(value)


# Interfaces


def test_kinds_of_interface(tmp_path: Path) -> None:
    def link(name: str, **values: Any) -> netlink.Link:
        known = dict.fromkeys(netlink.Link.__dataclass_fields__)
        filled = {**known, "name": name, "index": 1, "mac": "", "up": True, "kind": "", "type": 1}
        return netlink.Link(**{key: values.get(key, filled.get(key)) for key in known})

    for name, driver, folders in (
        ("wlan0", "iwlwifi", ["wireless"]),
        ("enp3s0", "r8169", []),
        ("enx1234", "rndis_host", []),
        ("usb0", "cdc_ether", []),
    ):
        device = tmp_path / name / "device"
        device.mkdir(parents=True)
        for folder in folders:
            (tmp_path / name / folder).mkdir()
        (tmp_path / "drivers" / driver).mkdir(parents=True, exist_ok=True)
        (device / "driver").symlink_to(tmp_path / "drivers" / driver)
    assert classify(link("wlan0"), tmp_path) == "wifi"
    assert classify(link("enp3s0"), tmp_path) == "ethernet"
    assert classify(link("enx1234"), tmp_path) == "usb"
    assert classify(link("usb0"), tmp_path) == "usb"
    for name, kind in (("br0", "bridge"), ("docker0", "bridge"), ("veth1", "veth")):
        assert classify(link(name, kind=kind), tmp_path) == "virtual"
    for name, kind in (("wg0", "wireguard"), ("tun0", "tun")):
        assert classify(link(name, kind=kind), tmp_path) == "vpn"


def test_strict_filtering_is_noticed(tmp_path: Path) -> None:
    for name, value in (("all", "0"), ("eth0", "1"), ("eth1", "2")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "rp_filter").write_text(value)
    assert strict_filter("eth0", tmp_path) and not strict_filter("eth1", tmp_path)


def test_which_lines_are_one() -> None:
    router = "192.168.1.1@192.168.1.0/24@"
    assert same_upstream(router + "aa", router + "aa")
    assert same_upstream(router + "aa", router)  # Not known: be careful.
    assert not same_upstream(router + "aa", router + "bb")  # Two routers, one address.
    assert not same_upstream(router, "10.0.0.1@10.0.0.0/24@")
    assert not same_upstream(router, "") and not same_upstream("", "")


def test_the_real_machine_can_be_read() -> None:
    snapshot = build(netlink.links(), netlink.addresses(), netlink.routes(), {"lo": Managed()})
    assert all(item.kind != "virtual" and item.name != "lo" for item in snapshot.interfaces)


# Names


def test_dns_answers_are_checked() -> None:
    asked = question("Files.example.test", A, 7)
    head = struct.pack("!HHHHHH", 7, 0x8180, 1, 1, 0, 0)
    body = b"\xc0\x0c" + struct.pack("!HHIH", A, 1, 60, 4) + bytes([1, 2, 3, 4])
    good = head + asked[12:] + body
    assert answers(good, asked, A) == ["1.2.3.4"]
    assert answers(good, asked, AAAA) == []
    for bad in (good[:-2], b"\0\x08" + good[2:], good[:3] + b"\x83" + good[4:], good[:20], b""):
        with pytest.raises(DnsError):
            answers(bad, asked, A)
    with pytest.raises((DnsError, UnicodeError)):
        question("a..b", A, 1)


async def test_local_names_come_from_the_system() -> None:
    def never(family: int, kind: int) -> socket.socket:
        raise AssertionError("asked the network")

    resolver = Resolver(("192.0.2.1",), never)
    assert await resolver.resolve("localhost") == ["127.0.0.1"]
    assert await resolver.resolve("10.1.2.3") == ["10.1.2.3"]


async def test_a_socket_stays_on_its_interface() -> None:
    """Bound to lo, it reaches this computer; the same address is nowhere on another card."""

    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(client, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    source = LocalInterface(card("lo"))
    async with source.get(url, {}) as reply:
        assert reply.status == 200 and b"".join([part async for part in reply.body]) == b"hi"
    missing = LocalInterface(card("nosuch0"))
    with pytest.raises(SourceError):
        async with missing.get(url, {}):
            pass
    await source.close()
    await missing.close()
    server.close()


async def test_secrets_stay_with_their_host() -> None:
    class Moved(FakeSource):
        def get(self, url: str, headers: Any) -> Any:
            if url.startswith("http://a/"):
                self.seen.append(headers)
                return _reply(Reply(302, {"location": self.answer["to"]}, _empty()))
            return super().get(url, headers)

    data = content(MIB)
    secrets = {"Cookie": "a=b", "Authorization": "Basic x", "User-Agent": "u"}
    source = Moved("one", data, to="http://b/file")
    url, headers, file, _, _ = await follow(source, "http://a/file", secrets, 0, 100)
    assert url == "http://b/file" and file.total == MIB
    assert "Cookie" not in headers and "Authorization" not in headers and headers["User-Agent"]
    assert "Cookie" in source.seen[0] and "Cookie" not in source.seen[1]
    for target in ("http://a/again", "ftp://b/x"):
        with pytest.raises(Dropped):
            await follow(Moved("two", data, to=target), "http://a/file", {}, 0, 100)


async def _empty() -> Any:
    for item in ():
        yield item


class _reply:
    def __init__(self, reply: Reply) -> None:
        self.reply = reply

    async def __aenter__(self) -> Reply:
        return self.reply

    async def __aexit__(self, *_: object) -> None:
        return None


# Which sources a download gets


async def manager(tmp_path: Path, *cards: Interface, vpn: bool = False) -> SourceManager:
    class Memory:
        def __init__(self) -> None:
            self.kept: dict[str, Any] = {}

        def settings(self) -> dict[str, Any]:
            return dict(self.kept)

        def put_settings(self, values: dict[str, Any]) -> None:
            self.kept.update(json.loads(json.dumps(values)))

    async def look() -> Snapshot:
        return Snapshot(list(cards), vpn)

    made = SourceManager(Memory(), EventBus(), look=look)  # type: ignore[arg-type]
    await made.refresh()
    return made


def names(chosen: tuple[list[Any], str]) -> tuple[list[str], str]:
    return [source.label for source in chosen[0]], chosen[1]


async def test_auto_needs_two_free_lines(tmp_path: Path) -> None:
    wifi, cable = card("wlan0", primary=True), card("eth0")
    phone = card("usb0", kind="usb", metered=True)
    twin = replace(cable, upstream=wifi.upstream)
    ask = SwarmOptions()

    async def auto(*cards: Interface, vpn: bool = False) -> tuple[list[str], str]:
        return names((await manager(tmp_path, *cards, vpn=vpn)).choose(ask, {}))

    assert await auto(wifi, cable) == (["wlan0", "eth0"], "")
    assert await auto(wifi) == ([], "one_source")
    assert await auto(wifi, twin) == ([], "shared_line")
    assert await auto(wifi, phone) == ([], "one_source")
    assert await auto(wifi, replace(cable, problem="down")) == ([], "one_source")
    assert await auto(wifi, cable, vpn=True) == ([], "vpn")


async def test_metered_ones_need_a_yes_and_a_quota(tmp_path: Path) -> None:
    phone = card("usb0", kind="usb", metered=True)
    made = await manager(tmp_path, card("wlan0"), card("eth0"), phone)
    assert made.local[phone.key].state == "off"
    await made.configure({"rules": {phone.key: {"enabled": True}}})
    assert made.local[phone.key].state == "no_quota"
    await made.configure({"rules": {phone.key: {"quota": 100 * MIB}}})
    assert made.settings.rules[phone.key].enabled  # The change before it was kept.
    assert names(made.choose(SwarmOptions(), {})) == (["wlan0", "eth0", "usb0"], "")
    made.local[phone.key].quota.charge(100 * MIB)
    assert names(made.choose(SwarmOptions(), {})) == (["wlan0", "eth0"], "")
    assert await made.reset_usage(phone.key) and made.local[phone.key].state == "ok"
    assert not await made.reset_usage("if:none")
    with pytest.raises(ValueError):
        await made.configure({"mode": "off", "rules": {phone.key: {"quota": "lots"}}})
    assert made.settings.mode == "auto"  # All or nothing.


async def test_a_download_can_ask(tmp_path: Path) -> None:
    made = await manager(tmp_path, card("wlan0"), card("eth0"), card("eth1"))
    assert names(made.choose(SwarmOptions("off"), {})) == ([], "off")
    pick = SwarmOptions("on", ("eth0", "eth1"))
    assert names(made.choose(pick, {})) == (["eth0", "eth1"], "")
    assert names(made.choose(SwarmOptions("on", ("eth0",)), {})) == ([], "one_source")
    await made.configure({"mode": "off"})
    assert names(made.choose(SwarmOptions(), {})) == ([], "off")
    assert names(made.choose(SwarmOptions("on"), {}))[1] == ""
    made.proxied = lambda: True
    assert names(made.choose(pick, {})) == ([], "proxy")
    assert names(made.choose(pick, {}, True)) == ([], "proxy")


async def test_a_guest_never_carries_a_secret(tmp_path: Path) -> None:
    made = await manager(tmp_path, card("wlan0"), card("eth0"))
    guest = FakeSource("guest", b"")
    guest.trusted = False
    made.register(guest)
    chosen, _ = made.choose(SwarmOptions("on"), {})
    assert guest in chosen
    for header in ("Cookie", "authorization", "Proxy-Authorization"):
        assert guest not in made.choose(SwarmOptions("on"), {header: "x"})[0]
        assert guest not in made.choose(SwarmOptions("on"), {header: "x"}, True)[0]
    made.unregister(guest.key)
    assert guest not in made.sources and not guest.usable


async def test_rules_follow_the_card_and_use_survives_a_restart(tmp_path: Path) -> None:
    made = await manager(tmp_path, card("eth0"))
    key = card("eth0").key
    await made.configure({"rules": {key: {"quota": 10 * MIB, "period": "none"}}})
    made.local[key].quota.charge(MIB)
    await made._save_usage()
    again = SourceManager(made.store, EventBus(), look=made.look)
    await again.start()
    assert again.local[key].quota.used == made.local[key].quota.used > MIB
    assert again.local[key].quota.limit == 10 * MIB
    await again.stop()


# The API


async def test_the_sources_endpoint(tmp_path: Path) -> None:
    async def look() -> Snapshot:
        return Snapshot([card("wlan0", kind="wifi", primary=True), card("eth0")])

    async with running_stack(tmp_path, look) as stack:
        client: httpx.AsyncClient = stack.client
        state = (await client.get("/sources")).json()
        assert [row["name"] for row in state["sources"]] == ["wlan0", "eth0"]
        assert state["active"] and state["mode"] == "auto"
        key = state["sources"][1]["key"]
        changed = await client.put("/sources", json={"rules": {key: {"enabled": False}}})
        assert not changed.json()["active"] and changed.json()["reason"] == "one_source"
        for body in ({"mode": "x"}, {"rules": {key: {"cap": -1}}}, {"rules": {"nonsense": {}}}):
            assert (await client.put("/sources", json=body)).status_code == 422
        assert (await client.post(f"/sources/{key}/reset")).status_code == 204
        assert (await client.post("/sources/if:none/reset")).status_code == 404
        assert (await client.put("/settings", json={"swarm": {}})).status_code == 422
        anonymous = httpx.AsyncClient(base_url=client.base_url)
        assert (await anonymous.get("/sources")).status_code == 401
        await anonymous.aclose()
        body = {"url": "http://127.0.0.1:9/f", "start_paused": True, "swarm": "on"}
        row = (await client.post("/downloads", json={**body, "sources": ["eth0"]})).json()
        assert row["swarm"] == {"mode": "on", "sources": ["eth0"]}
        for wrong in ({"swarm": "maybe"}, {"source_quotas": {"eth0": 0}}, {"sources": [""]}):
            assert (await client.post("/downloads", json={**body, **wrong})).status_code == 422


async def test_the_timetable_says_which_connections_may_be_used(tmp_path: Path) -> None:
    wifi, cable = card("wlan0", primary=True), card("eth0")
    phone = card("usb0", kind="usb", metered=True)
    made = await manager(tmp_path, wifi, cable, phone)
    key = f"mac:{phone.mac}"
    await made.configure({"rules": {key: {"enabled": True, "quota": 10 * MIB}}})
    assert names(made.choose(SwarmOptions(), {}))[0] == ["wlan0", "eth0", "usb0"]

    made.permit("unmetered")
    assert names(made.choose(SwarmOptions(), {}))[0] == ["wlan0", "eth0"]
    assert made.describe()["sources"][-1]["state"] == "not_now"
    assert made.main_allowed("unmetered")
    made.permit([key])
    assert [source.label for source in made.sources if source.usable] == ["usb0"]
    assert not made.main_allowed([key])  # Ordinary downloads would take the Wi-Fi.
    made.permit("all")
    assert names(made.choose(SwarmOptions(), {}))[0] == ["wlan0", "eth0", "usb0"]
