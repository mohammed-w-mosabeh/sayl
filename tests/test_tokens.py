"""Tokens for other programs, and /v1: who gets in, what they learn, and what they are promised."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
import websockets
from typer.testing import CliRunner

from cli.main import app as cli
from daemon.config import Config
from daemon.models import ApiToken, Download, Status
from tests.origin import Origin
from tests.stack import Stack, running_stack

SCHEMA = json.loads(Path("docs/openapi.json").read_text())
SECRET = "https://user:hunter2@files.example/private/k9Xq2vLw7Rt4Zp1B?sig=abc"  # noqa: S105


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path / "home") as running:
        yield running


@pytest.fixture
async def origin() -> AsyncIterator[Origin]:
    server = Origin()
    await server.start()
    yield server
    await server.stop()


async def token(stack: Stack, scope: str = "read", name: str = "Hearth") -> dict[str, Any]:
    reply = await stack.client.post("/tokens", json={"name": name, "scope": scope})
    assert reply.status_code == 201, reply.text
    return dict(reply.json())


@asynccontextmanager
async def using(stack: Stack, value: str) -> AsyncIterator[httpx.AsyncClient]:
    headers = {"Authorization": f"Bearer {value}"}
    async with httpx.AsyncClient(base_url=stack.client.base_url, headers=headers) as client:
        yield client


def conforms(name: str, value: Any) -> None:
    """The answer is what docs/openapi.json promises, and holds nothing that it does not name."""
    schema = {"$ref": f"#/components/schemas/{name}", "components": SCHEMA["components"]}
    checker = jsonschema.Draft202012Validator.FORMAT_CHECKER
    jsonschema.Draft202012Validator(schema, format_checker=checker).validate(value)
    assert set(value) == set(SCHEMA["components"]["schemas"][name]["properties"])


# Who gets in


async def test_a_scoped_token_opens_only_v1(stack: Stack) -> None:
    read, control = await token(stack), await token(stack, "control", "Remote")
    seen = 0
    for path, operations in SCHEMA["paths"].items():
        for method, operation in operations.items():
            where = path.replace("{", "").replace("}", "")
            for one in (read, control):
                async with using(stack, one["token"]) as client:
                    code = (await client.request(method, where)).status_code
                if not path.startswith("/v1/") or (method != "get" and one is read):
                    assert code == 403, (method, path)
                else:
                    assert code in (200, 404, 422), (method, path, code)
            seen += 1
            assert operation["security"], path
    assert seen > 80
    async with using(stack, "sayl_wrong") as client:
        assert (await client.get("/v1/status")).status_code == 401
        assert (await client.get("/downloads")).status_code == 401
    async with httpx.AsyncClient(base_url=stack.client.base_url) as client:
        assert (await client.get("/v1/status")).status_code == 401
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 404


async def test_the_full_event_stream_is_closed_to_them(stack: Stack) -> None:
    value = (await token(stack, "control"))["token"]
    with pytest.raises(websockets.InvalidStatus):
        async with websockets.connect(
            f"ws://127.0.0.1:{stack.port}/ws",
            additional_headers={"Authorization": f"Bearer {value}"},
        ):
            pass


async def test_only_a_hash_is_stored_and_it_is_shown_once(stack: Stack, tmp_path: Path) -> None:
    made = await token(stack)
    assert made["token"].startswith("sayl_") and len(made["token"]) > 40
    listed = (await stack.client.get("/tokens")).json()
    assert [row["name"] for row in listed] == ["Hearth"]
    assert made["token"] not in json.dumps(listed) and "digest" not in listed[0]
    export = (await stack.client.get("/settings/export")).text
    assert "Hearth" not in export
    for file in (tmp_path / "home").rglob("*"):
        if file.is_file():
            assert made["token"].encode() not in file.read_bytes(), file


async def test_it_works_after_a_restart_until_it_is_revoked(tmp_path: Path) -> None:
    async with running_stack(tmp_path / "home") as stack:
        made = await token(stack)
    async with running_stack(tmp_path / "home") as stack:
        async with using(stack, made["token"]) as client:
            assert (await client.get("/v1/status")).status_code == 200
            assert (await stack.client.get("/tokens")).json()[0]["last_used"]
            assert (await stack.client.delete(f"/tokens/{made['id']}")).status_code == 204
            assert (await client.get("/v1/status")).status_code == 401
        assert (await stack.client.delete(f"/tokens/{made['id']}")).status_code == 404
        assert stack.daemon.services.store.all(ApiToken) == []


async def test_names_and_scopes_are_checked(stack: Stack) -> None:
    await token(stack)
    again = await stack.client.post("/tokens", json={"name": " Hearth "})
    assert again.status_code == 409
    for body in ({"name": ""}, {"name": "  "}, {"name": "a\nb"}, {"name": "x" * 61}, {}):
        assert (await stack.client.post("/tokens", json=body)).status_code == 422
    bad = await stack.client.post("/tokens", json={"name": "x", "scope": "admin"})
    assert bad.status_code == 422
    for number in range(49):
        await token(stack, name=str(number))
    full = await stack.client.post("/tokens", json={"name": "one more"})
    assert full.status_code == 409


# Only this computer, and no web page


def test_only_loopback() -> None:
    assert Config().host == "127.0.0.1"
    for host in ("0.0.0.0", "", "192.168.1.5", "::"):  # noqa: S104
        with pytest.raises(ValueError, match=r"127\.0\.0\.1"):
            Config(host=host)


async def test_the_network_side_does_not_answer(stack: Stack) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # Sends nothing: it only picks an address.
        except OSError:
            pytest.skip("no network")
        address = probe.getsockname()[0]
    if address.startswith("127."):
        pytest.skip("no network")
    with pytest.raises(OSError, match="Connect call failed"):
        await asyncio.open_connection(address, stack.port)


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:3000"},
        {"Host": "evil.example"},  # DNS rebinding: a page's own name leads here.
        {"Host": "localhost.evil.example:6971"},
    ],
)
async def test_web_pages_are_refused(stack: Stack, headers: dict[str, str]) -> None:
    value = (await token(stack, "control"))["token"]
    async with using(stack, value) as client:
        assert (await client.get("/v1/status", headers=headers)).status_code == 403
        assert (await client.post("/v1/downloads", headers=headers)).status_code == 403
    name = headers.get("Host", "127.0.0.1").partition(":")[0]
    extra = {"Authorization": f"Bearer {value}", "Origin": headers.get("Origin", "")}
    with pytest.raises(websockets.InvalidStatus) as refused:
        async with websockets.connect(
            f"ws://{name}:{stack.port}/v1/events",
            additional_headers={key: text for key, text in extra.items() if text},
            host="127.0.0.1",
            port=stack.port,
        ):
            pass
    assert refused.value.response.status_code == 403


# What they learn


async def test_the_answers_are_as_published_and_hold_no_secrets(stack: Stack) -> None:
    store = stack.daemon.services.store
    row = store.add(
        Download(
            url=SECRET,
            page_url="https://page.example/secret",
            dest_dir="/home/somebody/Private",
            status=Status.FAILED,
            error=f"cannot read {SECRET} into /home/somebody/Private/a.zip",
        )
    )
    await stack.client.post(
        "/schedules", json={"name": "Night", "cron": "0 2 * * *", "action": "start_queue"}
    )
    cut = {
        "name": "Cut",
        "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        "start": "03:00",
        "end": "04:00",
    }
    table = (await stack.client.get("/power")).json()["timetable"]
    saved = await stack.client.put("/power", json={**table, "cuts": [cut]})
    assert saved.status_code == 200, saved.text
    async with using(stack, (await token(stack))["token"]) as client:
        state = (await client.get("/v1/status")).json()
        conforms("StatusV1", state)
        assert state["counts"]["failed"] == 1 and set(state["counts"]) == {s.value for s in Status}
        assert state["schedule"]["next"][0]["name"] == "Night"
        assert state["schedule"]["next_cut"]
        listed = await client.get("/v1/downloads")
        one = await client.get(f"/v1/downloads/{row.id}")
        conforms("DownloadV1", one.json())
        assert listed.json() == [one.json()]
        assert one.json()["name"] == one.json()["site"] == "files.example"
        for text in (json.dumps(state), listed.text):
            for secret in ("hunter2", "k9Xq2", "sig=", "/home", "page.example"):
                assert secret not in text
        assert (await client.get("/v1/downloads", params={"state": "active"})).json() == []
        for params in ({"limit": 0}, {"limit": 501}, {"state": "x"}):
            assert (await client.get("/v1/downloads", params=params)).status_code == 422
        assert (await client.get("/v1/downloads/nope")).status_code == 404


async def test_control_adds_pauses_and_resumes(stack: Stack, origin: Origin) -> None:
    async with using(stack, (await token(stack, "control"))["token"]) as client:
        added = await client.post(
            "/v1/downloads", json={"url": origin.url("/slow/file.bin"), "filename": "../../x.bin"}
        )
        assert added.status_code == 201, added.text
        conforms("DownloadV1", added.json())
        key = added.json()["id"]

        async def reach(*states: str) -> dict[str, Any]:
            async with asyncio.timeout(20):
                while True:
                    found = (await client.get(f"/v1/downloads/{key}")).json()
                    if found["status"] in states:
                        return dict(found)
                    await asyncio.sleep(0.05)

        await reach("active")
        state = (await client.get("/v1/status")).json()
        conforms("StatusV1", state)
        assert [one["id"] for one in state["active"]] == [key]
        paused = await client.post(f"/v1/downloads/{key}/pause")
        assert paused.json()["status"] == "paused"
        assert (await client.post(f"/v1/downloads/{key}/resume")).status_code == 200
        done = await reach("completed")
        assert done["name"] == "x.bin" and done["eta"] is None and done["speed"] == 0
        assert (stack.downloads / "x.bin").exists()
        assert (await client.post("/v1/downloads/nope/pause")).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"url": ""},
        {"url": "file:///etc/passwd"},
        {"url": "/home/me/a.torrent"},
        {"url": "http://"},
        {"url": "http://a.example/\r\nX: y"},
        {"url": "http://a.example:99999/"},
        {"url": "http://a.example/" + "x" * 20000},
        {"url": "http://a.example/", "dest_dir": "/etc"},
        {"url": "http://a.example/", "cookies_from_browser": "firefox"},
        {"url": "http://a.example/", "filename": "x" * 256},
        [],
    ],
)
async def test_what_control_may_not_add(stack: Stack, body: Any) -> None:
    async with using(stack, (await token(stack, "control"))["token"]) as client:
        assert (await client.post("/v1/downloads", json=body)).status_code == 422
    assert (await stack.client.get("/downloads")).json() == []


async def test_events(stack: Stack) -> None:
    before = len(stack.daemon.services.bus.subscribers)
    made = await token(stack)
    connection = websockets.connect(
        f"ws://127.0.0.1:{stack.port}/v1/events",
        subprotocols=[f"bearer.{made['token']}"],  # type: ignore[list-item]
    )
    async with connection as feed, asyncio.timeout(20):
        first = json.loads(await feed.recv())
        assert first["event"] == "status"
        conforms("StatusV1", first["status"])
        await feed.send("whatever")  # Ignored.
        body = {"url": SECRET, "start_paused": True}
        key = (await stack.client.post("/downloads", json=body)).json()["id"]
        heard: list[dict[str, Any]] = []
        while not heard or heard[-1]["event"] != "status":
            heard.append(json.loads(await feed.recv()))
        assert {"event": "download.added", "id": key} in heard
        assert heard[-1]["status"]["counts"]["paused"] == 1
        await stack.client.put("/settings", json={"speed_limit": 5})
        await stack.client.delete(f"/downloads/{key}")
        while heard[-1]["event"] != "download.removed":
            heard.append(json.loads(await feed.recv()))
        assert not {one["event"] for one in heard} - {
            *("status", "download.added", "download.updated", "download.removed"),
        }
        await stack.client.delete(f"/tokens/{made['id']}")
        with pytest.raises(websockets.ConnectionClosed) as closed:
            while True:
                await feed.recv()
        assert closed.value.rcvd and closed.value.rcvd.code == 1008
    async with asyncio.timeout(5):
        while len(stack.daemon.services.bus.subscribers) > before:
            await asyncio.sleep(0.02)


# The rest of the API checks what it is given, too


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/downloads", {"url": "javascript:alert(1)"}),
        ("/downloads", {"url": "file:///etc/passwd"}),
        ("/downloads", {"url": "http://a.example/", "speed_limit": -1}),
        ("/downloads", {"url": "http://a.example/", "headers": {"X": "a\r\nCookie: b"}}),
        ("/downloads", {"url": "http://a.example/", "headers": {"X: y": "a"}}),
        ("/downloads", {"url": "http://a.example/", "cookies": "a\nb"}),
        ("/downloads", {"url": "http://a.example/", "referer": "a\rb"}),
        ("/batch", {"urls": ["http://a.example/"], "speed_limit": -1}),
        ("/batch", {"urls": ["http://a.example/", "http://"]}),
        ("/batch", {"urls": ["http://a.example/", "http://a.example:99999/"]}),
        ("/probe", {"url": "file:///etc/passwd"}),
        ("/downloads/attach", {"url": "ftp://a.example/"}),
    ],
)
async def test_the_whole_api_checks_links_and_headers(
    stack: Stack, path: str, body: dict[str, Any]
) -> None:
    reply = await stack.client.post(path, json=body)
    assert reply.status_code == 422, reply.text
    assert (await stack.client.get("/downloads")).json() == []


@pytest.mark.parametrize(
    "values",
    [
        {"capture_enabled": True},  # Needs the person's consent, and its own route.
        {"queue_running": False},
        {"no_such_setting": 1},
        {"speed_limit": -1},
        {"speed_limit": "fast"},
        {"clipboard_ignore": "x"},
        {"ui": {"x": "y" * 5000}},
    ],
)
async def test_settings_take_only_what_they_know(stack: Stack, values: dict[str, Any]) -> None:
    before = (await stack.client.get("/settings")).json()
    reply = await stack.client.put("/settings", json={"ytdlp_auto_update": False, **values})
    assert reply.status_code == 422
    assert (await stack.client.get("/settings")).json() == before


async def test_the_cli(stack: Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / ".config/sayl/config.toml").write_text(f"port = {stack.port}\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)

    async def sayl(*words: str) -> Any:
        return await asyncio.to_thread(CliRunner().invoke, cli, ["token", *words])

    assert "No tokens" in (await sayl()).output
    made = await sayl("create", "Hearth", "--control")
    value = made.stdout.strip()
    assert value.startswith("sayl_") and "\n" not in value
    async with using(stack, value) as client:
        assert (await client.post("/v1/downloads", json={})).status_code == 422
    assert "read and control" in (await sayl()).output
    assert (await sayl("create", "Hearth")).exit_code != 0
    assert (await sayl("revoke", "Other")).exit_code != 0
    assert (await sayl("revoke", "Hearth")).exit_code == 0
    assert (await stack.client.get("/tokens")).json() == []
