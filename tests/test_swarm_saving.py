"""Swarm's notes of what it has: a restart fetches again whatever they miss."""

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from daemon.engines.base import Job
from daemon.engines.hybrid import SegmentState
from daemon.swarm import engine as module
from daemon.swarm.engine import SwarmEngine, _Run


class Notes:
    """A store that can fail, and that can be slow."""

    def __init__(self) -> None:
        self.saved: list[int] = []
        self.failures = 0
        self.begun = asyncio.Event()
        self.go_on = asyncio.Event()
        self.go_on.set()

    async def save_segments(self, download_id: str, segments: Sequence[SegmentState]) -> None:
        size = sum(segment.done for segment in segments)
        self.begun.set()
        await self.go_on.wait()
        if self.failures:
            self.failures -= 1
            raise OSError("the disk is busy")
        self.saved.append(size)

    async def remember(self, *_: Any, **__: Any) -> None: ...


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> Notes:
    monkeypatch.setattr(module, "SAVE_AGAIN_SECONDS", 0.001)
    return Notes()


def a_run(notes: Notes, folder: Path) -> _Run:
    run = _Run(SwarmEngine(notes, lambda *_: ([], "")), Job("one", "http://a.io/f", str(folder)))
    run.fd = os.open(folder / "part", os.O_RDWR | os.O_CREAT)
    run.total = 1000
    return run


async def test_the_last_save_is_tried_again(notes: Notes, tmp_path: Path) -> None:
    run = a_run(notes, tmp_path)
    run.done.add(0, 500)
    notes.failures = 2
    await run._save_last()
    assert notes.saved == [500]
    notes.failures = 3  # And given up without spoiling the pause.
    await run._save_last()
    assert notes.saved == [500]


async def test_one_failure_does_not_end_the_saving(
    notes: Notes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "SAVE_SECONDS", 0.001)
    run = a_run(notes, tmp_path)
    run.done.add(0, 500)
    notes.failures = 1
    saver = asyncio.create_task(run._keep_saving())
    async with asyncio.timeout(5):
        while not notes.saved:
            await asyncio.sleep(0.001)
    saver.cancel()


async def test_an_older_save_never_lands_after_a_newer_one(notes: Notes, tmp_path: Path) -> None:
    run = a_run(notes, tmp_path)
    run.done.add(0, 100)
    notes.go_on.clear()
    timer = asyncio.create_task(run._save())
    await notes.begun.wait()
    timer.cancel()  # As a pause does, while the save is under way.
    await asyncio.gather(timer, return_exceptions=True)
    run.done.add(100, 500)
    last = asyncio.create_task(run._save_last())
    await asyncio.sleep(0.01)
    notes.go_on.set()
    await last
    assert notes.saved == [100, 500]
