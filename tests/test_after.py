"""What happens after a download: rules, files, published checksums, the journal, and undo."""

import asyncio
import hashlib
import io
import os
import re
import tarfile
import threading
import zipfile
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from daemon.after import files, rules
from daemon.after.files import FileMoveError, Interrupted
from daemon.after.published import Finder, read
from daemon.after.rules import File, Options, Rule, When, choose, hosts
from daemon.after.service import AfterService, plan
from daemon.models import Download, JournalEntry, Status
from daemon.store import Store
from tests.stack import Stack, running_stack

# Rules


def rule(to: str = "~/Sorted", label: str = "", **when: Any) -> Rule:
    return Rule(name=label, when=When(**when), move_to=to)


def file(name: str = "a.iso", size: int = 10, *urls: str) -> File:
    return File(name, size, hosts(*urls))


@pytest.mark.parametrize(
    ("when", "given", "fits"),
    [
        ({"types": ["ISO"]}, file("Debian.iso"), True),
        ({"types": [".tar.gz"]}, file("a.tar.gz"), True),
        ({"types": ["tar.gz"]}, file("a.gz"), False),
        ({"types": ["iso"]}, file("iso"), False),
        ({"sites": ["debian.org"]}, file("a", 1, "https://cdimage.debian.org/x"), True),
        ({"sites": ["https://debian.org/cd"]}, file("a", 1, "https://debian.org/x"), True),
        ({"sites": ["debian.org"]}, file("a", 1, "https://notdebian.org/x"), False),
        ({"sites": ["b.example"]}, file("a", 1, "https://cdn.a/x", "https://b.example/p"), True),
        ({"min_size": 10, "max_size": 20}, file(size=10), True),
        ({"min_size": 10, "max_size": 20}, file(size=21), False),
        ({"name": r"^report-\d{4}"}, file("report-2026.pdf"), True),
        ({"name": r"^report-\d{4}"}, file("my-report-2026.pdf"), False),
        ({"types": ["pdf"], "name": "report"}, file("report.iso"), False),
    ],
)
def test_a_rule_fits(when: dict[str, Any], given: File, fits: bool) -> None:
    [choice] = choose([rule(**when)], [given])
    assert (choice.rule is not None) is fits


def test_the_first_rule_that_is_on_counts() -> None:
    off = rule("/off", types=["iso"]).model_copy(update={"enabled": False})
    [choice] = choose([off, rule("/one", types=["iso"]), rule("/two", types=["iso"])], [file()])
    assert choice.rule is not None
    assert choice.rule.move_to == "/one"


def test_a_pattern_that_never_ends_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "search", lambda p, n: real(p, n, seconds=1.0))
    evil = rule("/evil", "evil", name=r"(a+)+$")
    choices = choose(
        [evil, rule("/good", name="b$"), rule("/size", min_size=1)],
        [file("a" * 60 + "b"), file("c")],
    )
    assert [c.rule.move_to if c.rule else "" for c in choices] == ["/good", "/size"]
    assert choices[0].slow == ("evil",)


real = rules.search


@pytest.mark.parametrize(
    "bad",
    [
        {"when": {}, "move_to": "/a"},
        {"when": {"name": "("}, "move_to": "/a"},
        {"when": {"types": ["a/b"]}, "move_to": "/a"},
        {"when": {"sites": ["a b"]}, "move_to": "/a"},
        {"when": {"sites": ["http://[x"]}, "move_to": "/a"},
        {"when": {"min_size": 5, "max_size": 4}, "move_to": "/a"},
        {"when": {"types": ["iso"]}, "move_to": "relative"},
        {"when": {"types": ["iso"]}, "move_to": "~/.config/autostart"},
        {"when": {"types": ["iso"]}, "move_to": "/a/../b"},
        {"when": {"types": ["iso"]}, "move_to": "/a", "run": "rm"},
    ],
)
def test_bad_rules_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Rule.model_validate(bad)


def test_two_rules_cannot_share_an_id() -> None:
    one = rule(types=["iso"])
    with pytest.raises(ValidationError, match="same id"):
        Options(rules=[one, one])


# Files


def test_a_move_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("new")
    target = tmp_path / "deep/er/a.txt"
    target.parent.mkdir(parents=True)
    target.write_text("old")
    (target.parent / "a (1).txt").symlink_to("nowhere")
    placed = files.move(tmp_path / "a.txt", target)
    assert (placed.name, placed.read_text(), target.read_text()) == ("a (2).txt", "new", "old")
    assert not (tmp_path / "a.txt").exists()


def test_a_disk_without_links_still_gets_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise PermissionError

    monkeypatch.setattr(files.os, "link", refuse)
    (tmp_path / "a").write_text("x")
    assert files.move(tmp_path / "a", tmp_path / "b/a").read_text() == "x"


@pytest.fixture
def other_disk(tmp_path: Path) -> Any:
    """A folder on another file system, if there is one."""
    shm = Path("/dev/shm")  # noqa: S108
    if not shm.is_dir() or shm.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second file system")
    folder = shm / f"sayl-test-{os.urandom(6).hex()}"
    folder.mkdir()
    yield folder
    files.shutil.rmtree(folder)


def test_a_move_to_another_disk(tmp_path: Path, other_disk: Path) -> None:
    source = tmp_path / "a"
    source.write_text("x")
    source.chmod(0o640)
    placed = files.move(source, other_disk / "a")
    assert (placed.read_text(), placed.stat().st_mode & 0o777) == ("x", 0o640)
    assert [p.name for p in other_disk.iterdir()] == ["a"]
    assert not source.exists()


def test_a_stopped_move_leaves_the_file_where_it_was(tmp_path: Path, other_disk: Path) -> None:
    (tmp_path / "a").write_text("x")
    stop = threading.Event()
    stop.set()
    with pytest.raises(Interrupted):
        files.move(tmp_path / "a", other_disk / "a", stop)
    assert (tmp_path / "a").exists()
    assert not list(other_disk.iterdir())


def test_only_a_file_that_is_there_moves(tmp_path: Path) -> None:
    with pytest.raises(FileMoveError, match="no longer there"):
        files.move(tmp_path / "a", tmp_path / "b")
    (tmp_path / "link").symlink_to("/etc/passwd")
    with pytest.raises(FileMoveError, match="single file"):
        files.move(tmp_path / "link", tmp_path / "b")


def test_trash_and_back(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path / "home")}
    names = []
    for text in ("one", "two"):
        (tmp_path / "ä b.txt").write_text(text)
        names.append(files.trash(tmp_path / "ä b.txt", env))
    info = tmp_path / "home/.local/share/Trash/info"
    assert [n.name for n in names] == ["ä b.txt", "ä b 2.txt"]
    note = (info / "ä b.txt.trashinfo").read_text()
    assert note.startswith("[Trash Info]\nPath=/")
    assert "%C3%A4%20b.txt\nDeletionDate=20" in note
    (tmp_path / "ä b.txt").write_text("three")
    back = files.restore(names[0], tmp_path / "ä b.txt")
    assert (back.name, back.read_text()) == ("ä b (1).txt", "one")
    assert [p.name for p in info.iterdir()] == ["ä b 2.txt.trashinfo"]
    with pytest.raises(FileMoveError, match="no longer in the trash"):
        files.restore(names[0], tmp_path / "x")
    with pytest.raises(FileMoveError, match="no longer there"):
        files.trash(tmp_path / "gone", env)


def test_another_disk_has_a_trash_of_its_own(tmp_path: Path, other_disk: Path) -> None:
    top = files._mount(other_disk / "a")
    mine = top / f".Trash-{os.getuid()}"
    existed = mine.exists()
    (other_disk / "a").write_text("x")
    trashed = files.trash(other_disk / "a", {"HOME": str(tmp_path)})
    assert trashed.parent == mine / "files"
    note = mine / "info" / f"{trashed.name}.trashinfo"
    assert f"Path={other_disk.relative_to(top)}/a\n" in note.read_text()
    files.restore(trashed, other_disk / "a")
    if not existed:
        files.shutil.rmtree(mine)


# Published checksums

SHA = hashlib.sha256(b"x").hexdigest()
OTHER = hashlib.sha256(b"y").hexdigest()


@pytest.mark.parametrize(
    ("text", "alone", "found"),
    [
        (f"{OTHER}  b.iso\n{SHA}  a.iso\n", False, True),
        (f"{SHA} *./a.iso\r\n", False, True),
        (f"SHA256 (a.iso) = {SHA.upper()}\n", False, True),
        (f"SHA512 (a.iso) = {SHA}\n", False, False),
        (f"{SHA}\n", True, True),
        (f"{SHA}\n", False, False),
        (f"{SHA}  b.iso\n", True, False),  # About another file.
        ("<html>not found</html>", True, False),
        (f"{SHA[:-2]}  a.iso", True, False),
        ("", True, False),
    ],
)
def test_reading_a_checksum_file(text: str, alone: bool, found: bool) -> None:
    assert read(text, "a.iso", "sha256", alone=alone) == (f"sha256:{SHA}" if found else "")


class Site:
    """Answers from a table, and counts the questions."""

    def __init__(self, pages: dict[str, httpx.Response]) -> None:
        self.pages = pages
        self.asked: Counter[str] = Counter()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked[f"{request.method} {request.url.path}"] += 1
        return self.pages.get(str(request.url), httpx.Response(404))


async def test_a_list_is_fetched_once_for_a_folder() -> None:
    site = Site({"https://s.example/d/SHA256SUMS": httpx.Response(200, text=f"{SHA}  a b.iso\n")})
    finder = Finder()
    found = await finder.find(site.client, "https://s.example/d/a%20b.iso")
    assert found is not None
    assert (found.value, found.source) == (f"sha256:{SHA}", "https://s.example/d/SHA256SUMS")
    assert await finder.find(site.client, "https://s.example/d/c.iso") is None
    assert site.asked["GET /d/SHA256SUMS"] == site.asked["GET /d/SHA512SUMS"] == 1


async def test_the_answer_of_a_store_counts_on_its_redirect() -> None:
    there = httpx.Response(302, headers={"location": "https://cdn.example/x", "x-linked-etag": SHA})
    site = Site({"https://s.example/a": there, "https://cdn.example/x": httpx.Response(200)})
    found = await Finder().find(site.client, "https://s.example/a")
    assert found is not None
    assert (found.value, found.source) == (f"sha256:{SHA}", "server")


@pytest.mark.parametrize("stated", [True, False])
async def test_a_site_that_answers_everything_is_asked_once(stated: bool) -> None:
    async def body() -> AsyncIterator[bytes]:
        for _ in range(100):
            sent.append(1)
            yield b"x" * 10_000

    sent: list[int] = []
    headers = {"content-length": "1000000"} if stated else {}
    page = httpx.Response(200, content=body(), headers=headers)
    site = Site({"https://s.example/a.sha256": page})
    assert await Finder().find(site.client, "https://s.example/a") is None
    assert dict(site.asked) == {"HEAD /a": 1, "GET /a.sha256": 1}
    assert len(sent) == (0 if stated else 7)  # 64 KB, and the piece that went over it.


async def test_a_captured_link_is_not_asked_for_again() -> None:
    site = Site({"https://s.example/a.sha256": httpx.Response(200, text=SHA)})
    found = await Finder().find(site.client, "https://s.example/a", ask_again=False)
    assert found is not None
    assert found.source == "https://s.example/a.sha256"
    assert not site.asked["HEAD /a"]


@pytest.mark.parametrize(
    "url",
    [
        "https://s.example/a?token=1",
        "https://u:p@s.example/a",
        "ftp://s.example/a",
        "magnet:?xt=urn:btih:abc",
        "https://[bad/a",
    ],
)
async def test_some_links_are_never_asked_about(url: str) -> None:
    site = Site({})
    assert await Finder().find(site.client, url) is None
    assert not site.asked


async def test_a_checksum_does_not_come_down_from_https_to_http() -> None:
    down = httpx.Response(302, headers={"location": "http://s.example/plain"})
    plain = httpx.Response(200, text=SHA, headers={"x-linked-etag": SHA})
    site = Site(
        {
            "https://s.example/a": down,
            "https://s.example/a.sha256": down,
            "http://s.example/plain": plain,
        }
    )
    assert await Finder().find(site.client, "https://s.example/a") is None


async def test_no_answer_is_no_checksum() -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
    assert await Finder().find(client, "https://s.example/a") is None


# All together, in a real sayld

BIG = os.urandom(1024 * 1024 + 7)


def zipped(**members: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in members.items():
            archive.writestr(name.replace("__", "."), body)
    return out.getvalue()


class Shop:
    """A site with files and, for some, a checksum beside them."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []
        self.port = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                method, path = head.split()[:2]
                self.asked.append(f"{method} {path}")
                body = self.files.get(path)
                asked = re.search(r"(?i)^range: bytes=(\d+)-(\d*)", head, re.MULTILINE)
                line, extra = ("200 OK", "") if body is not None else ("404 Not Found", "")
                body = body or b""
                if asked and body:
                    first, last = int(asked[1]), int(asked[2] or len(body) - 1)
                    extra = f"Content-Range: bytes {first}-{last}/{len(body)}\r\n"
                    line, body = "206 Partial Content", body[first : last + 1]
                writer.write(
                    f"HTTP/1.1 {line}\r\nAccept-Ranges: bytes\r\n{extra}"
                    f"Content-Length: {len(body)}\r\n\r\n".encode()
                )
                if method != "HEAD":
                    writer.write(body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


@pytest.fixture
async def shop() -> AsyncIterator[Shop]:
    made = Shop()
    server = await asyncio.start_server(made.serve, "127.0.0.1", 0)
    made.port = server.sockets[0].getsockname()[1]
    yield made
    server.close()


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path) as running:
        yield running


def service(stack: Stack) -> AfterService:
    found = stack.daemon.services.after
    assert found is not None
    return found


async def finished(stack: Stack, url: str, **options: Any) -> dict[str, Any]:
    """Download it and wait until everything after it is done as well."""
    created = await stack.client.post("/downloads", json={"url": url, **options})
    key = created.json()["id"]
    for _ in range(1200):
        row: dict[str, Any] = (await stack.client.get(f"/downloads/{key}")).json()
        assert row["status"] != "failed", row["error"]
        if row["status"] == "completed" and not service(stack).busy:
            return dict((await stack.client.get(f"/downloads/{key}")).json())
        await asyncio.sleep(0.05)
    raise AssertionError(row["status"])


async def set_options(stack: Stack, **options: Any) -> None:
    answer = await stack.client.put("/after", json=options)
    assert answer.status_code == 200, answer.text


async def journal(stack: Stack, key: str = "") -> list[dict[str, Any]]:
    rows = await stack.client.get("/after/journal", params={"download_id": key})
    return list(rows.json())


async def test_a_checksum_beside_the_file_is_found(stack: Stack, shop: Shop) -> None:
    shop.files = {
        "/d/good.bin": BIG,
        "/d/bad.bin": BIG,
        "/d/SHA256SUMS": f"{hashlib.sha256(BIG).hexdigest()}  good.bin\n{SHA}  bad.bin\n".encode(),
    }
    good = await finished(stack, shop.url("/d/good.bin"))
    assert (good["checksum_ok"], good["checksum_source"]) == (True, shop.url("/d/SHA256SUMS"))
    bad = await finished(stack, shop.url("/d/bad.bin"))
    assert bad["checksum_ok"] is False


async def test_it_is_not_looked_for_with_a_login_or_when_off(stack: Stack, shop: Shop) -> None:
    shop.files = {"/a.bin": BIG, "/small.bin": b"x"}
    await finished(stack, shop.url("/a.bin"), cookies="a=1")
    await finished(stack, shop.url("/small.bin"))
    await set_options(stack, find_checksums=False)
    await finished(stack, shop.url("/a.bin"))
    assert not [line for line in shop.asked if "SUMS" in line or ".sha256" in line]


async def test_a_file_that_does_not_match_is_left_alone(
    stack: Stack, shop: Shop, tmp_path: Path
) -> None:
    shop.files = {"/a.zip": zipped(a__txt=b"a")}
    await set_options(
        stack,
        extract=True,
        rules=[{"when": {"types": ["zip"]}, "move_to": str(tmp_path / "zips")}],
    )
    row = await finished(stack, shop.url("/a.zip"), checksum=SHA)
    assert (row["checksum_ok"], row["dest_dir"]) == (False, str(stack.downloads))
    assert await journal(stack) == []


async def test_sorted_unpacked_trashed_and_all_undone(
    stack: Stack, shop: Shop, tmp_path: Path
) -> None:
    shop.files = {"/a.zip": zipped(a__txt=b"a", b__txt=b"b")}
    zips = tmp_path / "zips"
    await set_options(
        stack,
        extract=True,
        trash_archive=True,
        rules=[{"name": "Archives", "when": {"types": ["zip"]}, "move_to": str(zips)}],
    )
    row = await finished(stack, shop.url("/a.zip"))
    assert row["dest_dir"] == str(zips)
    assert [p.name for p in zips.iterdir()] == ["a"]
    assert (zips / "a/a.txt").read_bytes() == b"a"
    steps = await journal(stack, row["id"])
    assert [(s["action"], s["state"]) for s in steps] == [
        ("trash", "done"),
        ("extract", "done"),
        ("move", "done"),
    ]
    assert steps[2]["rule"] == "Archives"
    assert Path(steps[0]["target"]).is_relative_to(tmp_path)  # Never the real trash.

    undone = await stack.client.post(f"/after/journal/{steps[2]['id']}/undo")
    assert undone.json() == {"undone": [s["id"] for s in steps]}
    assert (stack.downloads / "a.zip").read_bytes() == shop.files["/a.zip"]
    assert not list(zips.iterdir())
    after = (await stack.client.get(f"/downloads/{row['id']}")).json()
    assert (after["dest_dir"], after["filename"]) == (str(stack.downloads), "a.zip")
    again = await stack.client.post(f"/after/journal/{steps[2]['id']}/undo")
    assert again.status_code == 409


async def test_a_hostile_archive_is_reported_and_leaves_nothing(stack: Stack, shop: Shop) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        info = tarfile.TarInfo("../evil.txt")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    shop.files = {"/evil.tar.gz": out.getvalue()}
    await set_options(stack, extract=True, trash_archive=True)
    row = await finished(stack, shop.url("/evil.tar.gz"))
    [entry] = await journal(stack, row["id"])
    assert (entry["state"], entry["target"]) == ("failed", "")
    assert "outside its folder" in entry["error"]
    assert [p.name for p in stack.downloads.iterdir()] == ["evil.tar.gz"]


async def test_unpacking_by_hand(stack: Stack, shop: Shop) -> None:
    shop.files = {"/a.zip": zipped(a__txt=b"a"), "/b.bin": b"b"}
    row = await finished(stack, shop.url("/a.zip"))
    assert await journal(stack) == []  # Not asked for.
    answer = await stack.client.post(f"/downloads/{row['id']}/extract")
    assert answer.status_code == 202
    while service(stack).busy:
        await asyncio.sleep(0.02)
    assert (stack.downloads / "a/a.txt").exists()
    assert (stack.downloads / "a.zip").exists()
    other = await finished(stack, shop.url("/b.bin"))
    assert (await stack.client.post(f"/downloads/{other['id']}/extract")).status_code == 409
    (stack.downloads / "a.zip").unlink()
    assert (await stack.client.post(f"/downloads/{row['id']}/extract")).status_code == 409


async def test_preview_then_sort(stack: Stack, shop: Shop, tmp_path: Path) -> None:
    shop.files = {f"/{name}": b"x" for name in ("a.iso", "b.txt", "c.iso", "d.iso", "e.iso")}
    keys = {}
    for name in ("a.iso", "b.txt", "d.iso", "e.iso"):
        keys[name] = (await finished(stack, shop.url(f"/{name}")))["id"]
    mine = tmp_path / "mine"
    keys["c.iso"] = (await finished(stack, shop.url("/c.iso"), dest_dir=str(mine)))["id"]
    (stack.downloads / "d.iso").unlink()
    (stack.downloads / "e.iso").unlink()
    (stack.downloads / "e.iso").mkdir()
    isos = tmp_path / "isos"
    draft = [{"when": {"types": ["iso"]}, "move_to": str(isos)}]
    shown = (await stack.client.post("/after/preview", json={"rules": draft})).json()
    assert {row["filename"]: row["outcome"] for row in shown} == {
        "a.iso": "move",
        "b.txt": "no_rule",
        "c.iso": "chosen",
        "d.iso": "missing",
        "e.iso": "not_one_file",
    }
    assert not isos.exists()

    await set_options(stack, rules=draft)
    sent = await stack.client.post("/after/sort", json={"ids": list(keys.values())})
    assert sent.status_code == 202
    while service(stack).busy:
        await asyncio.sleep(0.02)
    assert [p.name for p in isos.iterdir()] == ["a.iso"]
    assert (mine / "c.iso").exists()
    saved = (await stack.client.post("/after/preview", json={})).json()
    assert {r["filename"]: r["outcome"] for r in saved}["a.iso"] == "there"


def test_a_folder_that_may_not_be_read_does_not_stop_the_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.iso").write_bytes(b"x")
    exists = Path.exists

    def refuse(path: Path, **options: Any) -> bool:
        if path.parent.name == "locked":
            raise PermissionError
        return exists(path, **options)

    monkeypatch.setattr(Path, "exists", refuse)
    rows = [
        Download(url="", filename="a.iso", dest_dir=str(folder))
        for folder in (tmp_path / "locked", tmp_path)
    ]
    shown = plan(rows, [rule("/isos", types=["iso"])], frozenset([tmp_path]))
    assert [item.outcome for item in shown] == ["missing", "move"]


async def test_a_move_that_fails_is_told(stack: Stack, shop: Shop, tmp_path: Path) -> None:
    shop.files = {"/a.iso": b"x"}
    (tmp_path / "blocked").write_text("a file, not a folder")
    await set_options(
        stack, rules=[{"when": {"types": ["iso"]}, "move_to": str(tmp_path / "blocked/x")}]
    )
    row = await finished(stack, shop.url("/a.iso"))
    [entry] = await journal(stack, row["id"])
    assert entry["state"] == "failed"
    assert (stack.downloads / "a.iso").exists()


async def test_undo_says_when_it_cannot(stack: Stack, shop: Shop, tmp_path: Path) -> None:
    shop.files = {"/a.iso": b"x"}
    await set_options(stack, rules=[{"when": {"types": ["iso"]}, "move_to": str(tmp_path / "i")}])
    row = await finished(stack, shop.url("/a.iso"))
    [entry] = await journal(stack, row["id"])
    (tmp_path / "i/a.iso").unlink()
    answer = await stack.client.post(f"/after/journal/{entry['id']}/undo")
    assert (answer.status_code, answer.json()["detail"]) == (409, "the file is no longer there")
    assert (await journal(stack))[0]["state"] == "done"
    assert (await stack.client.post("/after/journal/999/undo")).status_code == 409


async def test_a_shutdown_waits_for_unpacking(stack: Stack) -> None:
    calls = []

    async def action() -> None:
        calls.append(1)

    queue = stack.daemon.services.queue
    queue.arm_post_action(action)
    queue.post_seen = True  # As if something had been downloaded.
    service(stack).waiting.append(("all", "x"))  # Before the queue's own loop can look.
    await asyncio.sleep(1.2)
    assert not calls
    service(stack).waiting.clear()
    for _ in range(100):
        if calls:
            break
        await asyncio.sleep(0.05)
    assert calls == [1]


async def test_the_options_travel_with_the_settings(stack: Stack) -> None:
    await set_options(stack, extract=True, rules=[{"when": {"types": ["iso"]}, "move_to": "~/I"}])
    document = (await stack.client.get("/settings/export")).json()
    assert document["settings"]["after"]["rules"][0]["move_to"] == "~/I"
    assert "after_pending" not in document["settings"]
    await set_options(stack)
    assert (await stack.client.post("/settings/import", json=document)).status_code == 200
    shown = (await stack.client.get("/after")).json()
    assert shown["options"]["extract"] is True
    assert ".zip" in shown["formats"]
    document["settings"]["after"]["rules"][0]["move_to"] = "~/.config/autostart"
    refused = await stack.client.post("/settings/import", json=document)
    assert refused.status_code == 422
    for key in ("after", "after_pending"):
        assert (await stack.client.put("/settings", json={key: {}})).status_code == 422


async def test_a_crash_is_noticed_at_the_next_start(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "to").mkdir()
    for name in ("moved.iso", ".sayl-move-half"):
        (tmp_path / "to" / name).write_bytes(b"x")
    (out / "stays.iso").write_bytes(b"x")
    (out / "late.zip").write_bytes(zipped(a__txt=b"a"))
    hidden = out / ".sayl-unpack-1"
    hidden.mkdir()

    def fill(store: Store) -> dict[str, str]:
        ids = {}
        for name in ("moved.iso", "stays.iso", "late.zip"):
            row = Download(url="", filename=name, dest_dir=str(out), status=Status.COMPLETED)
            ids[name] = store.add(row).id
        for name in ("moved.iso", "stays.iso"):
            to = str(tmp_path / "to" / name)
            source = str(out / name)
            store.add(JournalEntry(download_id=ids[name], action="move", source=source, target=to))
        store.add(
            JournalEntry(
                download_id=ids["late.zip"],
                action="extract",
                source=str(out / "late.zip"),
                target=str(hidden),
            )
        )
        store.put_settings({"after": {"extract": True}, "after_pending": [ids["late.zip"], "gone"]})
        return ids

    async with running_stack(tmp_path) as first:
        ids = await asyncio.to_thread(fill, first.daemon.services.store)
    async with running_stack(tmp_path) as second:
        while service(second).busy:
            await asyncio.sleep(0.02)
        moved = (await second.client.get(f"/downloads/{ids['moved.iso']}")).json()
        assert moved["dest_dir"] == str(tmp_path / "to")
        states = [(e["action"], e["state"]) for e in await journal(second)]
        assert states == [
            ("extract", "done"),
            ("extract", "failed"),
            ("move", "failed"),
            ("move", "done"),
        ]
        assert not hidden.exists()
        assert (out / "late/a.txt").exists()
        assert [p.name for p in (tmp_path / "to").iterdir()] == ["moved.iso"]


async def test_a_stop_in_the_middle_goes_on_at_the_next_start(
    tmp_path: Path, shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.files = {"/a.zip": zipped(a__txt=b"a")}
    working = threading.Event()
    from daemon.after import service as module

    unpack = module.extract

    def slow(archive: Path, limits: Any, stop: threading.Event, started: Any) -> Path:
        working.set()
        stop.wait(20)
        return unpack(archive, limits, stop, started)

    monkeypatch.setattr(module, "extract", slow)
    async with running_stack(tmp_path) as first:
        await set_options(first, extract=True)
        await first.client.post("/downloads", json={"url": shop.url("/a.zip")})
        assert await asyncio.to_thread(working.wait, 30)
        now = (await first.client.get("/after")).json()
        assert (now["now"]["stage"], now["waiting"]) == ("unpacking", 1)
        busy = await first.client.post("/after/journal/1/undo")
        assert "another file" in busy.json()["detail"]
    monkeypatch.setattr(module, "extract", unpack)
    async with running_stack(tmp_path) as second:
        while service(second).busy:
            await asyncio.sleep(0.02)
        assert (second.downloads / "a/a.txt").exists()
        assert [e["state"] for e in await journal(second)] == ["done"]
        assert not list(second.downloads.glob(".sayl-*"))
