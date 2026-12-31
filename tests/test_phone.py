"""Pairing, the pinned channel, and what a phone may do, with a fake phone on a real socket."""

import asyncio
import ipaddress
import json
import logging
import ssl
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from jeepney import MatchRule, message_bus, new_method_return
from jeepney.io.asyncio import Proxy, open_dbus_router
from typer.testing import CliRunner
from websockets.asyncio.client import connect

import daemon.phone.service as service
from cli.main import app
from daemon.models import Download, Phone, Status
from daemon.phone import identity, messages, pairing
from daemon.phone.mdns import AVAHI, Discovery
from daemon.phone.messages import MessageError, check_link, clean_name
from daemon.phone.transport import Buckets, Lan, pick_lan
from daemon.store import run
from daemon.swarm.netlink import InterfaceAddress, Link
from tests.clipboard_env import FakeNotifications, private_bus
from tests.fake_phone import FakePhone, PinMismatch, make_certificate, rsa_key
from tests.origin import SHA256, SIZE, Origin
from tests.stack import Stack, running_stack

LOOPBACK = Lan("lo", 1, ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("127.0.0.0/8"))
REF = "link-0001"


@pytest.fixture
def lan() -> list[Lan]:
    return [LOOPBACK]


@pytest.fixture
async def stack(tmp_path: Path, lan: list[Lan]) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path / "home", lan=lambda: list(lan)) as running:
        yield running


@pytest.fixture
async def origin(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Origin]:
    """A server on this machine, which a phone may normally not reach."""
    monkeypatch.setattr(service, "check_link", lambda url: url)
    server = Origin()
    await server.start()
    yield server
    await server.stop()


async def offer(stack: Stack) -> str:
    reply = await stack.client.post("/phones/pairing")
    assert reply.status_code == 200, reply.text
    uri: str = reply.json()["uri"]
    return uri


async def paired(stack: Stack, folder: Path, name: str = "Pixel", auto: bool = False) -> FakePhone:
    phone = FakePhone(folder, name)
    answer = await phone.pair(await offer(stack))
    assert answer["type"] == "paired", answer
    if auto:
        key = (await phones(stack))["phones"][0]["id"]
        reply = await stack.client.patch(f"/phones/{key}", json={"auto_start": True})
        assert reply.status_code == 200
    return phone


async def phones(stack: Stack) -> dict[str, Any]:
    found: dict[str, Any] = (await stack.client.get("/phones")).json()
    return found


async def refused(phone: FakePhone) -> bool:
    """Whether the computer turns this phone's key away, in the handshake or right after."""
    try:
        async with await phone.connect() as wire:
            await wire.send("hello", v=1)
            return (await wire.receive()) == {"type": "error", "code": "not_paired"}
    except (OSError, ssl.SSLError, asyncio.IncompleteReadError):
        return True


# Links


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://example.org/a", "scheme"),
        ("file:///etc/passwd", "scheme"),
        ("javascript:alert(1)", "scheme"),
        ("sayl://pair?c=1", "scheme"),
        ("intent://x#Intent;end", "scheme"),
        ("https://", "not_a_link"),
        ("https://a b.org/", "not_a_link"),
        ("https://example.org/\nHost: x", "not_a_link"),
        ("https://[::1", "not_a_link"),
        ("https://example.org:99999/", "not_a_link"),
        ("magnet:?dn=name", "not_a_link"),
        ("http://127.0.0.1:6971/downloads", "this_computer"),
        ("http://localhost./", "this_computer"),
        ("http://api.localhost/", "this_computer"),
        ("http://[::1]/", "this_computer"),
        ("http://[::ffff:127.0.0.1]/", "this_computer"),
        ("http://0.0.0.0/", "this_computer"),
        ("http://169.254.169.254/latest", "this_computer"),
        ("http://2130706433/", "not_a_link"),
        ("http://0x7f.1/", "not_a_link"),
        ("http://127.1/", "not_a_link"),
        ("https://example.org/" + "a" * 5000, "too_long"),
    ],
)
def test_links_a_phone_may_not_send(url: str, reason: str) -> None:
    with pytest.raises(ValueError, match=f"^{reason}$"):
        check_link(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/a.iso?x=1#y",
        "HTTP://Example.org/",
        "http://192.168.1.20:8080/film.mkv",
        "magnet:?xt=urn:btih:abc",
        "https://مثال.إختبار/ملف",
    ],
)
def test_links_a_phone_may_send(url: str) -> None:
    assert check_link(url) == url


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"[]",
        b"\xff\xfe",
        b'{"type":"shutdown"}',
        b'{"type":"hello"}',
        b'{"type":"hello","v":"1"}',
        b'{"type":"add","links":[]}',
        b'{"type":"add","links":[{"id":"../../etc","url":"https://a.org"}]}',
        b'{"type":"pause","download":"a b"}',
        b'{"type":"pair","v":1,"code":"x","certificate":"***"}',
        json.dumps({"type": "add", "links": [{"id": REF, "url": "x"}] * 101}).encode(),
    ],
)
def test_messages_that_are_refused(data: bytes) -> None:
    with pytest.raises(MessageError) as raised:
        messages.parse(data)
    assert "etc" not in str(raised.value)


def test_a_path_from_the_phone_is_dropped() -> None:
    data = {"type": "add", "links": [{"id": REF, "url": "https://a.org", "dest_dir": "/etc"}]}
    parsed = messages.parse(json.dumps(data).encode())
    assert "/etc" not in parsed.model_dump_json()


def test_names_lose_what_could_mislead() -> None:
    assert clean_name("  Pix\u202eel\n\x1b[31m ") == "Pixel[31m"
    assert clean_name("\n") == "Phone"
    assert len(clean_name("a" * 500)) == 60


# Keys


def test_the_identity_is_kept_and_private(tmp_path: Path) -> None:
    first = identity.ensure(tmp_path)
    first.file.chmod(0o644)
    assert identity.ensure(tmp_path) == first
    assert first.file.stat().st_mode & 0o777 == 0o600
    assert len(first.fingerprint) == 43


def der(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.DER)


def test_only_a_sound_certificate_is_pinned() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    identity.phone_certificate(der(make_certificate(key)))
    for wrong in (
        make_certificate(rsa_key()),
        make_certificate(ec.generate_private_key(ec.SECP384R1())),
        make_certificate(key, days=-1),
    ):
        with pytest.raises(ValueError, match=r"certificate|key"):
            identity.phone_certificate(der(wrong))
    for junk in (b"", b"junk", bytes(5000)):
        with pytest.raises(ValueError):
            identity.phone_certificate(junk)


def test_a_code_works_once_and_not_for_long() -> None:
    now = [1000.0]
    made = pairing.Pairing(clock=lambda: now[0])
    assert not made.check("")
    code = made.start().code
    assert made.check(code)
    now[0] += pairing.SECONDS
    assert not made.check(code) and not made.open
    code = made.start().code
    assert not any(made.check("guess") for _ in range(pairing.GUESSES))
    assert not made.check(code)
    old = made.start().code
    assert made.start().code != old and not made.check(old)


def test_the_qr_code_is_a_square_of_modules() -> None:
    rows = pairing.qr_rows("sayl://pair?v=1")
    assert {len(row) for row in rows} == {len(rows)}
    assert rows[0].startswith("1111111") and set("".join(rows)) == {"0", "1"}


# The network


def test_only_private_addresses_of_real_cards() -> None:
    kinds = {"wlan0": "wifi", "eth0": "ethernet", "tun0": "vpn", "docker0": "virtual"}
    links = [Link(i, name, True, "", "") for i, name in enumerate(kinds, 1)]
    links.append(Link(9, "usb0", False, "", ""))
    kinds["usb0"] = "usb"

    def at(index: int, text: str) -> InterfaceAddress:
        address = ipaddress.ip_interface(text)
        return InterfaceAddress(index, address.ip, address.network)

    found = pick_lan(
        links,
        [
            at(1, "192.168.1.5/24"),
            at(1, "fd00::5/64"),
            at(1, "fe80::5/64"),
            at(1, "2001:db8::5/64"),
            at(2, "203.0.113.7/24"),
            at(2, "100.64.0.9/10"),
            at(3, "10.8.0.2/24"),
            at(4, "172.17.0.1/16"),
            at(9, "192.168.42.10/24"),
        ],
        lambda link: kinds[link.name],
    )
    assert [str(lan.address) for lan in found] == ["192.168.1.5", "fd00::5"]


def test_connections_are_rationed() -> None:
    now = [0.0]
    buckets = Buckets(3, 2.0, clock=lambda: now[0])
    assert [buckets.take("a") for _ in range(4)] == [True, True, True, False]
    assert buckets.take("b")
    now[0] = 2.0
    assert buckets.take("a") and not buckets.take("a")


async def test_nothing_listens_until_someone_pairs(stack: Stack, lan: list[Lan]) -> None:
    async def listening() -> bool:
        assert stack.daemon.services.phones is not None
        try:
            _, writer = await asyncio.open_connection(
                "127.0.0.1", stack.daemon.services.phones.port
            )
        except OSError:
            return False
        writer.close()
        return True

    assert not await listening()
    await offer(stack)
    assert (await phones(stack))["pairing_until"] is not None
    assert await listening()
    assert (await stack.client.delete("/phones/pairing")).status_code == 204
    assert not await listening()
    lan.clear()
    reply = await stack.client.post("/phones/pairing")
    assert (reply.status_code, reply.json()["detail"]) == (409, "no_network")
    assert (await phones(stack))["pairing_until"] is None


async def test_a_busy_port_is_said(stack: Stack) -> None:
    assert stack.daemon.services.phones is not None
    server = await asyncio.start_server(
        lambda *_: None, "127.0.0.1", stack.daemon.services.phones.port
    )
    async with server:
        reply = await stack.client.post("/phones/pairing")
    assert (reply.status_code, reply.json()["detail"]) == (409, "port")


async def test_someone_from_another_network_is_not_heard(stack: Stack, lan: list[Lan]) -> None:
    lan[:] = [Lan("eth0", 2, LOOPBACK.address, ipaddress.ip_network("10.0.0.0/8"))]
    phone = FakePhone(stack.downloads.parent / "phone")
    phone.scan(await offer(stack))
    with pytest.raises((OSError, ssl.SSLError)):
        await phone.connect(show_key=False)


# Pairing


async def test_pair_and_say_hello(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path)
    async with await phone.hello() as wire:
        assert wire.welcome["auto_start"] is False
        assert wire.welcome["addresses"] == ["127.0.0.1"]
        state = await phones(stack)
        assert [(p["name"], p["connected"]) for p in state["phones"]] == [("Pixel", True)]
        assert state["pairing_until"] is None
        await wire.send("ping")
        assert await wire.receive() == {"type": "pong"}


async def test_a_keystore_that_signs_with_a_dummy(stack: Stack, tmp_path: Path) -> None:
    phone = FakePhone(tmp_path, signer=ec.generate_private_key(ec.SECP256R1()))
    assert (await phone.pair(await offer(stack)))["type"] == "paired"
    async with await phone.hello() as wire:
        assert wire.welcome["type"] == "welcome"


async def test_a_code_pairs_one_phone(stack: Stack, tmp_path: Path) -> None:
    uri = await offer(stack)
    assert (await FakePhone(tmp_path, "one").pair(uri))["type"] == "paired"
    second = FakePhone(tmp_path, "two")
    assert await second.pair(uri) == {"type": "error", "code": "pairing_refused"}
    assert await refused(second)


async def test_guessing_closes_the_door(stack: Stack, tmp_path: Path) -> None:
    uri = await offer(stack)
    phone = FakePhone(tmp_path)
    wrong = uri.replace("c=", "c=x")
    for _ in range(pairing.GUESSES):
        assert (await phone.pair(wrong))["code"] == "pairing_refused"
    # The code is dead, although it is the right one. The port may stay open until it expires.
    assert (await phone.pair(uri))["code"] == "pairing_refused"


async def test_the_phone_notices_another_computer(stack: Stack, tmp_path: Path) -> None:
    phone = FakePhone(tmp_path)
    phone.scan(await offer(stack))
    phone.pin = "A" * 43
    with pytest.raises(PinMismatch):
        await phone.connect(show_key=False)


async def test_a_stranger_is_not_let_in(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path)
    stranger = FakePhone(tmp_path, "Stranger")
    stranger.pin, stranger.port, stranger.address = phone.pin, phone.port, phone.address
    assert await refused(stranger)
    async with await stranger.connect(show_key=False) as wire:  # No key at all.
        await wire.send("hello", v=1)
        assert (await wire.receive())["code"] == "not_paired"


async def test_a_removed_phone_is_out_at_once(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path)
    other = await paired(stack, tmp_path, "Other")
    async with await phone.hello() as wire:
        key = next(p["id"] for p in (await phones(stack))["phones"] if p["name"] == "Pixel")
        assert (await stack.client.delete(f"/phones/{key}")).status_code == 204
        assert (await wire.until("error"))["code"] == "not_paired"
        assert await wire.closed()
    assert await refused(phone)
    assert stack.daemon.services.phones is not None
    assert len(await run(stack.daemon.services.store.all, Phone)) == 1
    async with await other.hello():
        pass
    assert (await stack.client.delete(f"/phones/{key}")).status_code == 404


async def test_paired_phones_survive_a_restart(tmp_path: Path, lan: list[Lan]) -> None:
    home = tmp_path / "home"
    async with running_stack(home, lan=lambda: lan) as stack:
        phone = await paired(stack, tmp_path)
    async with running_stack(home, lan=lambda: lan) as stack:
        assert stack.daemon.services.phones is not None
        phone.port = stack.daemon.services.phones.port
        async with await phone.hello() as wire:
            assert wire.welcome["type"] == "welcome"


async def test_a_newer_phone_is_told_so(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path)
    async with await phone.connect() as wire:
        await wire.send("hello", v=2)
        assert await wire.receive() == {"type": "error", "code": "version", "v": 1}


async def test_broken_input_ends_or_is_refused(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path)
    for data, kind in ((b"x", 7), (b"x" * (1 << 18), 1)):
        async with await phone.connect() as wire:
            await wire.raw(data, kind)
            assert await wire.closed()
    async with await phone.connect() as wire:
        await wire.raw(b"{")
        assert (await wire.receive())["code"] == "bad_message"
    async with await phone.hello() as wire:
        await wire.raw(b'{"type":"add"}')
        assert (await wire.until("error"))["code"] == "bad_message"
        await wire.send("ping")  # Still there: a newer app may know more messages.
        assert (await wire.until("pong"))["type"] == "pong"


async def test_a_flood_is_cut_off(
    stack: Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = await paired(stack, tmp_path)
    assert stack.daemon.services.phones is not None
    monkeypatch.setattr(stack.daemon.services.phones, "buckets", Buckets(5, 1000))
    async with await phone.hello() as wire:
        for _ in range(8):
            await wire.send("ping")
        assert (await wire.until("error"))["code"] == "too_fast"


async def test_the_api_needs_the_token(stack: Stack) -> None:
    for method, path in (
        ("GET", "/phones"),
        ("POST", "/phones/pairing"),
        ("DELETE", "/phones/x"),
        ("POST", "/phones/links/accept"),
    ):
        reply = await stack.client.request(method, path, headers={"Authorization": "Bearer no"})
        assert reply.status_code == 401


async def test_secrets_stay_out_of_the_log(
    stack: Stack, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    phone = await paired(stack, tmp_path)
    async with await phone.hello() as wire:
        await wire.send("add", links=[{"id": REF, "url": "https://example.org/?token=hush"}])
        await wire.until("added")
        await wire.raw(b'{"type":"add","links":[{"id":"x","url":"https://a.org/?token=hush"}]}')
        await wire.until("error")
    assert phone.code not in caplog.text and "hush" not in caplog.text


# Links from the phone


async def finished(stack: Stack, download: str) -> Download:
    async with asyncio.timeout(30):
        while True:
            row = await run(stack.daemon.services.store.download, download)
            assert row is not None and row.status is not Status.FAILED, row
            if row.status is Status.COMPLETED:
                return row
            await asyncio.sleep(0.05)


async def test_a_shared_link_is_downloaded(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    phone = await paired(stack, tmp_path, auto=True)
    async with await phone.hello() as wire:
        assert wire.welcome["auto_start"] is True
        await wire.send("add", links=[{"id": REF, "url": origin.url("/range.bin")}])
        (result,) = (await wire.until("added"))["links"]
        assert (result["id"], result["status"]) == (REF, "added")
        while True:
            rows = (await wire.until("queue"))["downloads"]
            assert rows[0]["id"] == result["download"] and rows[0]["mine"]
            assert "http" not in json.dumps(rows)
            if rows[0]["status"] == "completed":
                break
        assert rows[0]["done"] == SIZE
    row = await finished(stack, result["download"])
    reply = await stack.client.post(
        f"/downloads/{row.id}/verify", json={"checksum": f"sha256:{SHA256}"}
    )
    assert reply.json()["ok"] is True


async def test_sending_again_adds_nothing(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    """The phone was cut off before it heard the answer, and sends the link again."""
    phone = await paired(stack, tmp_path, auto=True)
    link = {"id": REF, "url": origin.url("/range.bin")}
    answers = []
    for _ in range(2):
        async with await phone.hello() as wire:
            await wire.send("add", links=[link, link])
            answers += (await wire.until("added"))["links"]
    assert len(answers) == 4 and len({item["download"] for item in answers}) == 1
    assert len(await run(stack.daemon.services.store.downloads)) == 1


async def test_a_link_waits_for_the_desktop(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    phone = await paired(stack, tmp_path)
    events = stack.daemon.services.bus.subscribe()
    urls = [origin.url("/range.bin") + f"?{n}" for n in range(4)]
    async with await phone.hello() as wire:
        links = [{"id": f"link-000{n}", "url": url} for n, url in enumerate(urls)]
        await wire.send("add", links=links)
        results = (await wire.until("added"))["links"]
    assert [item["status"] for item in results] == ["waiting"] * 4
    seen = [events.get_nowait() for _ in range(events.qsize())]
    assert sum(event["event"] == "phone.link" for event in seen) == 4
    waiting = (await phones(stack))["links"]
    assert [(item["url"], item["phone"]) for item in waiting] == [(u, "Pixel") for u in urls]

    # One with choices made in the add dialog, one as it is, one not at all.
    body = {"url": urls[0], "filename": "mine.bin", "phone_link": waiting[0]["id"]}
    async with await phone.hello() as wire:  # It hears about each answer.
        chosen = (await stack.client.post("/downloads", json=body)).json()
        (told,) = (await wire.until("added"))["links"]
        assert told == {"id": "link-0000", "status": "added", "download": chosen["id"]}
        accept = {"ids": [waiting[1]["id"], "x"]}
        reply = await stack.client.post("/phones/links/accept", json=accept)
        assert reply.json() == {"added": 1}
        assert (await wire.until("added"))["links"][0]["id"] == "link-0001"
        path = f"/phones/links/{waiting[2]['id']}"
        assert (await stack.client.delete(path)).status_code == 204
        assert (await wire.until("added"))["links"][0]["status"] == "dismissed"
    assert (await stack.client.delete(path)).status_code == 404
    left = [item["url"] for item in (await phones(stack))["links"]]
    assert left == [urls[3]]

    async with await phone.hello() as wire:  # The phone knows both as its own now.
        mine = {row["id"] for row in wire.queue["downloads"] if row["mine"]}
        assert chosen["id"] in mine and len(mine) == 2
        await wire.send("add", links=[{"id": "link-0002", "url": urls[2]}])
        assert (await wire.until("added"))["links"][0]["status"] == "dismissed"


async def test_a_refused_link_says_why(stack: Stack, tmp_path: Path) -> None:
    phone = await paired(stack, tmp_path, auto=True)
    async with await phone.hello() as wire:
        await wire.send("add", links=[{"id": REF, "url": "http://127.0.0.1:1/"}])
        (result,) = (await wire.until("added"))["links"]
    assert result == {"id": REF, "status": "refused", "reason": "this_computer"}
    assert await run(stack.daemon.services.store.downloads) == []


async def test_pause_only_what_it_sent(stack: Stack, tmp_path: Path, origin: Origin) -> None:
    store = stack.daemon.services.store
    phone = await paired(stack, tmp_path, auto=True)
    await stack.daemon.services.queue.stop_queue()  # Nothing runs, so states hold still.
    body = {"url": origin.url("/range.bin"), "filename": "desk.bin"}
    desk = (await stack.client.post("/downloads", json=body)).json()["id"]
    async with await phone.hello() as wire:
        assert [(r["name"], r["mine"]) for r in wire.queue["downloads"]] == [("desk.bin", False)]
        await wire.send("pause", download=desk)
        assert (await wire.until("error"))["code"] == "not_yours"
        await wire.send("add", links=[{"id": REF, "url": origin.url("/range.bin?mine")}])
        mine = (await wire.until("added"))["links"][0]["download"]

        async def status_after(action: str) -> str:
            await wire.send(action, download=mine)
            await wire.send("ping")
            await wire.until("pong")
            row = await run(store.download, mine)
            assert row is not None
            return row.status.value

        assert await status_after("pause") == "paused"
        assert await status_after("resume") == "queued"
        await run(store.update, mine, status=Status.COMPLETED)
        assert await status_after("pause") == "completed"  # Finished stays finished.
    row = await run(store.download, desk)
    assert row is not None and row.status is Status.QUEUED


def test_an_error_in_the_queue_hides_its_link() -> None:
    row = Download(url="https://a.org/x?key=hush", error="GET https://a.org/x?key=hush failed")
    shown = service.row_for_phone(row, True)
    assert "hush" not in json.dumps(shown) and shown["name"] == "a.org"


async def test_only_the_app_counts_as_a_window(stack: Stack) -> None:
    bus = stack.daemon.services.bus
    protocol: Any = f"bearer.{stack.daemon.services.token}"
    uri = f"ws://127.0.0.1:{stack.port}/ws"
    origin: Any = "tauri://localhost"
    async with connect(uri, subprotocols=[protocol]):  # As `sayl watch` does.
        assert bus.windows == 0
        async with connect(uri, subprotocols=[protocol], origin=origin):
            assert bus.windows == 1
    async with asyncio.timeout(5):
        while bus.windows:
            await asyncio.sleep(0.01)


async def test_the_cli(stack: Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    folder = home / ".config/sayl"
    (folder / "config.toml").write_text(f"port = {stack.port}\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)

    async def sayl(*args: str, code: int = 0) -> str:
        result = await asyncio.to_thread(CliRunner().invoke, app, ["phone", *args])
        assert result.exit_code == code, result.output
        return result.output

    assert "No phone is paired" in await sayl()
    command = asyncio.create_task(sayl("pair"))
    found = stack.daemon.services.phones
    assert found is not None
    async with asyncio.timeout(10):
        while found.pairing.offer is None or not found.transport.addresses:
            await asyncio.sleep(0.01)
    uri = pairing.link(found.identity, found.pairing.offer, ["127.0.0.1"], found.port)
    phone = FakePhone(tmp_path)
    assert (await phone.pair(uri))["type"] == "paired"
    shown = await command
    assert "Paired with Pixel" in shown and "█▀▀▀" not in uri and "█" in shown
    await sayl("set", "Pixel", "--auto", "--name", "Work phone")
    async with await phone.hello() as wire:
        assert wire.welcome["auto_start"] is True
        assert "Work phone" in await sayl() and "connected" in await sayl()
        await sayl("set", "Work phone", "--ask")
        assert (await wire.until("welcome"))["auto_start"] is False
        await wire.send("add", links=[{"id": REF, "url": "https://sayl.invalid/a"}])
        await wire.until("added")
    assert "https://sayl.invalid/a" in await sayl()
    assert "1 added" in await sayl("accept")
    assert "no phone matches" in await sayl("rm", "Pixel", code=1)
    await sayl("rm", "Work phone")
    assert json.loads(await sayl("--json"))["phones"] == []


# The desktop's bus


@pytest.fixture
def bus() -> Iterator[str]:
    with private_bus() as address:
        yield address


async def test_a_notification_asks_when_the_app_is_closed(
    stack: Stack, tmp_path: Path, origin: Origin, bus: str
) -> None:
    desktop = FakeNotifications(bus)
    await desktop.start()
    found = stack.daemon.services.phones
    assert found is not None
    assert await found.notifier.start({"DBUS_SESSION_BUS_ADDRESS": bus})
    phone = await paired(stack, tmp_path)
    async with await phone.hello() as wire:
        await wire.send("add", links=[{"id": REF, "url": origin.url("/range.bin")}])
        await wire.until("added")
        ((number, body, _),) = desktop.calls
        assert body[3] == "A link from Pixel"
        await desktop.press(number, "download")
        while not (await wire.until("queue"))["downloads"]:
            pass
        stack.daemon.services.bus.windows = 1  # The app is open, and asks by itself.
        await wire.send("add", links=[{"id": "link-0002", "url": origin.url("/range.bin?2")}])
        await wire.until("added")
        assert len(desktop.calls) == 1
    await desktop.stop()


async def test_announced_through_avahi(bus: str) -> None:
    calls: list[tuple[str, Any]] = []
    ready = asyncio.Event()

    async def avahi() -> None:
        async with open_dbus_router(bus) as router:
            rule = MatchRule(type="method_call")
            with router.filter(rule, bufsize=16) as incoming:
                await Proxy(message_bus, router).RequestName(AVAHI, 0)
                ready.set()
                while True:
                    message = await incoming.get()
                    name = message.header.fields[3]
                    calls.append((name, message.body))
                    made = name == "EntryGroupNew"
                    answer = ("o", ("/group/1",)) if made else (None, ())
                    await router.send(new_method_return(message, *answer))

    discovery = Discovery(bus)
    assert not await discovery.publish("Sayl x", 6973, [2], {})  # No Avahi yet.
    assert not discovery.active
    server = asyncio.create_task(avahi())
    await asyncio.wait_for(ready.wait(), 10)
    assert await discovery.publish("Sayl x", 6973, [3, 2], {"id": "abc"})
    assert await discovery.publish("Sayl x", 6973, [2, 3], {"id": "abc"})  # Nothing new.
    assert [name for name, _ in calls] == ["EntryGroupNew", "AddService", "AddService", "Commit"]
    assert calls[1][1] == (2, -1, 0, "Sayl x", "_sayl._tcp", "", "", 6973, [b"id=abc"])
    await discovery.stop()
    assert not discovery.active
    server.cancel()
    await asyncio.gather(server, return_exceptions=True)
