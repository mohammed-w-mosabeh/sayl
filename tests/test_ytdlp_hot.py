"""A yt-dlp staged while sayld runs: new jobs use it, running ones do not notice."""

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import yt_dlp

from daemon import ytdlp_overlay
from daemon.engines.base import Job
from daemon.engines.ytdlp import YtDlpEngine
from daemon.models import Status

NEW = "2099.1.1"
CHUNK = b"\0" * 32 * 1024
CHUNKS = 40


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ytdlp_overlay.STATE, "__dict__", dict(vars(ytdlp_overlay.Overlay())))


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """/slow.mp4 takes about two seconds, /fast.mp4 none, anything else is a 404. With Range."""
    try:
        while request := await reader.readuntil(b"\r\n\r\n"):
            path = request.split()[1].decode()
            size = len(CHUNK) * CHUNKS
            start = 0
            for line in request.decode().lower().splitlines():
                if line.startswith("range: bytes="):
                    start = int(line.removeprefix("range: bytes=").split("-")[0])
            if path not in ("/slow.mp4", "/fast.mp4"):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                continue
            status = f"206 Partial\r\nContent-Range: bytes {start}-{size - 1}/{size}"
            head = f"HTTP/1.1 {status if start else '200 OK'}\r\nContent-Type: video/mp4\r\n"
            head += f"Accept-Ranges: bytes\r\nContent-Length: {size - start}\r\n\r\n"
            writer.write(head.encode())
            if request.startswith(b"HEAD"):
                continue
            left = size - start
            while left > 0:
                writer.write(CHUNK[:left])
                await writer.drain()
                left -= len(CHUNK)
                if path == "/slow.mp4":
                    await asyncio.sleep(0.05)
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


@pytest.fixture
async def site() -> AsyncIterator[str]:
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    server.close()


def stage(tmp_path: Path, broken: bool = False) -> Path:
    """The real yt-dlp under a newer version number, noting each process that imports it."""
    folder = tmp_path / "yt-dlp" / NEW
    shutil.copytree(Path(yt_dlp.__file__).parent, folder / "yt_dlp", copy_function=os.symlink)
    seen = tmp_path / "pids"
    version = folder / "yt_dlp/version.py"
    text = version.read_text()
    version.unlink()
    note = f"import os\nopen({str(seen)!r}, 'a').write(f'{{os.getpid()}}\\n')\n"
    version.write_text(
        "raise RuntimeError('broken')\n" if broken else f"{text}\n{note}__version__ = {NEW!r}\n"
    )
    ytdlp_overlay.use_hot(NEW, folder)
    return seen


def job(url: str, tmp_path: Path, **options: str) -> Job:
    return Job(id="d1", url=url, dest_dir=str(tmp_path / "out"), **options)  # type: ignore[arg-type]


async def finish(engine: YtDlpEngine, key: str) -> Status:
    for _ in range(300):
        progress = await engine.status(key)
        if progress.status not in (Status.ACTIVE, Status.QUEUED):
            return progress.status
        await asyncio.sleep(0.05)
    raise AssertionError("never finished")


async def until_moving(engine: YtDlpEngine, key: str) -> None:
    for _ in range(300):
        if (await engine.status(key)).done > 0:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("never started")


async def test_new_jobs_use_it_and_a_running_one_goes_on(site: str, tmp_path: Path) -> None:
    engine = YtDlpEngine()
    old = await engine.add(job(f"{site}/slow.mp4", tmp_path))
    await until_moving(engine, old)
    seen = stage(tmp_path)

    new = await engine.add(job(f"{site}/fast.mp4", tmp_path))
    assert await finish(engine, new) is Status.COMPLETED, (await engine.status(new)).error
    pids = seen.read_text().split()
    assert len(pids) == 1 and pids != [str(os.getpid())]
    progress = await engine.status(new)
    assert progress.done == progress.total == len(CHUNK) * CHUNKS
    assert (tmp_path / "out" / progress.filename).stat().st_size == progress.total

    assert await finish(engine, old) is Status.COMPLETED
    assert engine.runs[old].stop.is_set() is False  # Never paused or restarted.
    assert len(seen.read_text().split()) == 1

    found = await engine.probe(f"{site}/fast.mp4", {})
    assert found.formats and len(seen.read_text().split()) == 2


async def test_pause_ends_the_worker_and_resume_finishes(site: str, tmp_path: Path) -> None:
    seen = stage(tmp_path)
    engine = YtDlpEngine()
    options = {"username": "me", "password": "correct-horse"}
    key = await engine.add(job(f"{site}/slow.mp4", tmp_path, **options))
    await until_moving(engine, key)
    process = Path("/proc") / seen.read_text().split()[0]
    command = (process / "cmdline").read_text()
    assert "ytdlp_worker" in command and "correct-horse" not in command

    await engine.pause(key)
    assert not process.exists()
    assert (await engine.status(key)).status is Status.PAUSED
    await engine.resume(key)
    assert await finish(engine, key) is Status.COMPLETED, (await engine.status(key)).error
    progress = await engine.status(key)
    assert (tmp_path / "out" / progress.filename).stat().st_size == len(CHUNK) * CHUNKS


async def test_one_that_does_not_load_falls_back(site: str, tmp_path: Path) -> None:
    stage(tmp_path, broken=True)
    engine = YtDlpEngine()
    key = await engine.add(job(f"{site}/fast.mp4", tmp_path))
    assert await finish(engine, key) is Status.COMPLETED
    state = ytdlp_overlay.STATE
    assert (state.hot, state.failed) == ("", NEW)
    assert "broken" in state.error


async def test_a_download_error_is_reported_not_retried(site: str, tmp_path: Path) -> None:
    seen = stage(tmp_path)
    engine = YtDlpEngine()
    key = await engine.add(job(f"{site}/missing.mp4", tmp_path))
    assert await finish(engine, key) is Status.FAILED
    assert "404" in (await engine.status(key)).error
    assert ytdlp_overlay.STATE.hot == NEW
    assert len(seen.read_text().split()) == 1
