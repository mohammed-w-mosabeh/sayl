"""AfterService: what happens to a download once it is complete. See docs/RULES.md.

First the checksum, then the sorting rules, then unpacking, one download at a time. A file that
does not match its checksum is left alone. Every change to the disk is written into the journal
before it is made, so a crash in between is noticed at the next start, and Undo knows the way back.
"""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from daemon import checksum
from daemon.after import files
from daemon.after.extract import ExtractError, Stopped, extract, missing, suffix
from daemon.after.files import FileMoveError, Interrupted
from daemon.after.published import MIN_BYTES, Finder
from daemon.after.rules import Choice, File, Options, Rule, choose, hosts
from daemon.engines.aria2 import Aria2Engine, local_torrent
from daemon.engines.base import EngineError
from daemon.events import EventBus
from daemon.filenames import unique_path
from daemon.models import (
    Category,
    Download,
    EngineName,
    JournalAction,
    JournalEntry,
    JournalState,
    Status,
)
from daemon.queue import QueueManager, swarm_options
from daemon.store import Store, run

log = logging.getLogger(__name__)

SETTING = "after"
PENDING = "after_pending"  # Ids whose work a stop or a crash cut short.
KEEP = 2000  # Journal entries.
PREVIEW = 500
GRACE_SECONDS = 3.0
SECRET_HEADERS = ("cookie", "authorization")

Work = Literal["all", "sort", "extract"]
# Why a file would stay: no rule fits, someone chose its folder, it is there already, it is gone,
# it is not one single file, or it is still being shared as a torrent.
Outcome = Literal["move", "no_rule", "chosen", "there", "missing", "not_one_file", "torrent"]


class AfterError(Exception):
    """Why something could not be done, in words for the person."""


@dataclass(frozen=True)
class Planned:
    row: Download
    outcome: Outcome
    rule: Rule | None = None
    folder: Path | None = None
    slow: tuple[str, ...] = ()


def _torrent(row: Download) -> bool:
    return row.url.startswith("magnet:") or local_torrent(row.url) is not None


def _file_of(row: Download) -> Path:
    return Path(row.dest_dir) / row.filename


def _expanded(folder: str) -> Path:
    return Path(folder).expanduser()


def _obstacle(row: Download) -> Outcome | None:
    """Why no rule may move this download, whatever the rules are."""
    path = _file_of(row)
    if not row.filename or not path.exists():
        return "missing"
    if _torrent(row):
        return "torrent"
    playlist = row.engine is EngineName.YTDLP and json.loads(row.media_json).get("playlist_items")
    if path.is_symlink() or not path.is_file() or playlist:
        return "not_one_file"
    return None


def plan(
    rows: Sequence[Download], rules: Sequence[Rule], automatic: frozenset[Path]
) -> list[Planned]:
    """Where each download would go. Reads the disk and changes nothing. Blocking."""
    movable: list[tuple[int, File]] = []
    result: list[Planned] = []
    for index, row in enumerate(rows):
        size = 0
        try:
            obstacle = _obstacle(row)
            if obstacle is None:
                size = _file_of(row).stat().st_size
        except OSError:  # A folder that may not be read, or a file that just went away.
            obstacle = "missing"
        result.append(Planned(row, obstacle or "no_rule"))
        if obstacle is None:
            movable.append(
                (index, File(row.filename, size, hosts(row.url, row.final_url, row.page_url)))
            )
    choices: list[Choice] = choose(rules, [file for _, file in movable])
    for (index, _), choice in zip(movable, choices, strict=True):
        row = rows[index]
        if choice.rule is None:
            result[index] = Planned(row, "no_rule", slow=choice.slow)
            continue
        folder = choice.rule.folder()
        outcome: Outcome = "move" if Path(row.dest_dir) in automatic else "chosen"
        if folder.resolve() == Path(row.dest_dir).resolve():
            outcome = "there"
        result[index] = Planned(row, outcome, choice.rule, folder, choice.slow)
    return result


class AfterService:
    def __init__(
        self,
        store: Store,
        bus: EventBus,
        queue: QueueManager,
        default_dir: str,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.store = store
        self.bus = bus
        self.queue = queue
        self.default_dir = default_dir
        self.env = dict(os.environ if env is None else env)
        self.options = Options()
        self.finder = Finder()
        self.jobs: asyncio.Queue[tuple[Work, str]] = asyncio.Queue()
        self.waiting: list[tuple[Work, str]] = []  # Including the one at work.
        self.stage: tuple[str, str] | None = None  # The download at work, and what is done to it.
        self.stopping = threading.Event()
        self.lock = asyncio.Lock()  # One change to the files at a time.
        self.saving = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None

    # Life

    async def load(self) -> None:
        """Before the queue starts: from then on downloads may complete."""
        settings = await run(self.store.settings)
        stored = settings.get(SETTING)
        if stored is not None:
            try:
                self.options = Options.model_validate(stored)
            except ValidationError as error:
                log.warning("the sorting rules are ignored: %d mistakes", error.error_count())
        await run(self._resolve_planned)
        for download_id in settings.get(PENDING, []):
            self._enqueue("all", str(download_id))

    async def start(self) -> None:
        await self.load()
        self.task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self.stopping.set()
        if self.task is not None:
            self.jobs.put_nowait(("all", ""))  # Wakes it up.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self.task), GRACE_SECONDS)
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    @property
    def busy(self) -> bool:
        return bool(self.waiting)

    async def configure(self, options: Options) -> None:
        self.options = options
        await run(self.store.put_settings, {SETTING: options.model_dump()})
        self.bus.publish("after.changed")

    # Work

    def _enqueue(self, work: Work, download_id: str) -> None:
        if (work, download_id) not in self.waiting:
            self.waiting.append((work, download_id))
            self.jobs.put_nowait((work, download_id))

    async def completed(self, download_id: str) -> None:
        """The queue calls this for each download that completes."""
        self._enqueue("all", download_id)
        await self._remember()

    async def _remember(self) -> None:
        async with self.saving:  # So that an older list never replaces a newer one.
            ids = [download_id for work, download_id in self.waiting if work == "all"]
            await run(self.store.put_settings, {PENDING: ids})

    async def _loop(self) -> None:
        while True:
            item = await self.jobs.get()
            if self.stopping.is_set():
                return
            work, download_id = item
            try:
                async with self.lock:
                    await self._work(work, download_id)
            except (Stopped, Interrupted, checksum.StoppedError):
                return  # It is still in `waiting`, so the next start does it.
            except Exception:
                log.exception("after-download work failed", extra={"fields": {"id": download_id}})
            self.waiting.remove(item)
            self._show("", download_id)
            if work == "all":
                await self._remember()
            self.queue.poke()  # A shutdown may be waiting for this.

    def _show(self, stage: str, download_id: str) -> None:
        self.stage = (download_id, stage) if stage else None
        self.bus.publish("after.updated", id=download_id, stage=stage)

    async def _row(self, download_id: str) -> Download | None:
        """The download, if it is complete. Read again before each step: the last one moved it."""
        row = await run(self.store.download, download_id)
        return row if row is not None and row.status is Status.COMPLETED else None

    async def _work(self, work: Work, download_id: str) -> None:
        if work == "all" and not await self._verify(download_id):
            return
        if work in ("all", "sort"):
            await self._sort(download_id, again=work == "sort")
        if work == "extract" or (work == "all" and self.options.extract):
            await self._extract(download_id, again=work == "extract")

    async def _verify(self, download_id: str) -> bool:
        """False when the file is not what it should be."""
        row = await self._row(download_id)
        if row is None:
            return False
        if not row.checksum_expected and self.options.find_checksums:
            row = await self._find_checksum(row)
        if row.checksum_expected and row.checksum_ok is None:
            self._show("verifying", row.id)
            try:
                return (await self.queue.verify(row.id, self.stopping)).ok
            except (EngineError, OSError) as error:
                log.warning("could not verify %s: %s", row.id, type(error).__name__)
                return False
        return row.checksum_ok is not False

    def _may_ask(self, row: Download) -> bool:
        """Is this a plain public file, so that asking for its checksum is harmless and useful?"""
        if row.engine is EngineName.YTDLP or not row.url.startswith(("http://", "https://")):
            return False
        if max(row.total_bytes, row.done_bytes) < MIN_BYTES or swarm_options(row).through:
            return False
        headers = self.queue.vault.open(row.headers_enc)
        if any(name.lower() in SECRET_HEADERS for name in headers):
            return False
        credentials = self.queue.credentials
        return credentials is None or credentials.for_url(row.url) is None

    async def _find_checksum(self, row: Download) -> Download:
        aria2 = self.queue.engines.get(EngineName.ARIA2)
        if not isinstance(aria2, Aria2Engine) or not self._may_ask(row):
            return row
        self._show("looking", row.id)
        # aria2's client follows the outbound proxy. A captured link is never requested again.
        captured = row.engine is EngineName.HYBRID
        found = await self.finder.find(aria2.client, row.url, ask_again=not captured)
        if found is None:
            return row
        algo, digest = checksum.parse(found.value)
        updated = await run(
            self.store.update,
            row.id,
            checksum_algo=algo,
            checksum_expected=digest,
            checksum_source=found.source,
        )
        return updated or row

    async def automatic(self) -> frozenset[Path]:
        """The folders that Sayl chooses by itself. A download elsewhere stays there."""
        folders = [self.default_dir]
        folders += [c.dest_dir for c in await run(self.store.all, Category) if c.dest_dir]
        return frozenset(_expanded(folder) for folder in folders)

    async def _did(self, download_id: str, action: JournalAction) -> bool:
        """Before a stop or a crash, or by hand. What was undone is not done again either."""
        states = (JournalState.DONE.value, JournalState.UNDONE.value)
        return any(
            entry.action == action.value and entry.state in states
            for entry in await run(self.store.journal, download_id)
        )

    async def _sort(self, download_id: str, *, again: bool) -> None:
        row = await self._row(download_id)
        if row is None or not self.options.rules:
            return
        if not again and await self._did(row.id, JournalAction.MOVE):
            return
        [planned] = await run(plan, [row], self.options.rules, await self.automatic())
        if planned.slow:
            log.warning("a sorting rule took too long and was passed over")
        if planned.outcome != "move" or planned.rule is None or planned.folder is None:
            return
        self._show("moving", row.id)
        source = _file_of(row)
        target = await run(unique_path, planned.folder, row.filename)
        name = planned.rule.name or planned.rule.move_to
        key = await self._begin(row.id, JournalAction.MOVE, source, target, name)
        try:
            placed = await run(files.move, source, target, self.stopping)
        except Interrupted:
            await run(self.store.journal_drop, key)
            raise
        except FileMoveError as error:
            await self._fail(key, row.id, error)
            return
        await self._end(key, placed)
        await self._moved(row.id, source, placed)

    async def _extract(self, download_id: str, *, again: bool) -> None:
        row = await self._row(download_id)
        if row is None or not suffix(row.filename) or not _file_of(row).is_file():
            return
        if not again and await self._did(row.id, JournalAction.EXTRACT):
            return
        self._show("unpacking", row.id)
        archive = _file_of(row)
        key = await self._begin(row.id, JournalAction.EXTRACT, archive)

        def note(hidden: Path) -> None:
            self.store.journal_update(key, target=str(hidden))

        try:
            folder = await run(extract, archive, None, self.stopping, note)
        except Stopped:
            await run(self.store.journal_drop, key)
            raise
        except ExtractError as error:
            await self._fail(key, row.id, error)
            return
        await self._end(key, folder)
        if self.options.trash_archive and row.checksum_ok is not False and not _torrent(row):
            await self._trash(row.id, archive)

    async def _trash(self, download_id: str, archive: Path) -> None:
        key = await self._begin(download_id, JournalAction.TRASH, archive)
        try:
            await self._end(key, await run(files.trash, archive, self.env))
        except FileMoveError as error:
            await self._fail(key, download_id, error)

    # Journal

    async def _begin(
        self,
        download_id: str,
        action: JournalAction,
        source: Path,
        target: Path | None = None,
        rule: str = "",
    ) -> int:
        entry = JournalEntry(
            download_id=download_id,
            action=action.value,
            source=str(source),
            target=str(target or ""),
            rule=rule,
        )
        key: int | None = (await run(self.store.add, entry)).id
        assert key is not None  # noqa: S101 - set by the database
        await run(self.store.journal_trim, KEEP)
        return key

    async def _end(self, key: int, target: Path) -> None:
        await run(self.store.journal_update, key, state=JournalState.DONE.value, target=str(target))

    async def _fail(self, key: int, download_id: str, error: Exception) -> None:
        await run(
            self.store.journal_update,
            key,
            state=JournalState.FAILED.value,
            target="",
            error=str(error),
        )
        log.warning("after-download step failed", extra={"fields": {"id": download_id}})
        self.bus.publish("after.failed", id=download_id, error=str(error))

    async def _moved(self, download_id: str, source: Path, target: Path) -> None:
        """The download's own record follows its file, if it was about that file."""
        row = await run(self.store.download, download_id)
        if row is not None and _file_of(row) == source:
            await run(self.store.update, row.id, dest_dir=str(target.parent), filename=target.name)
            self.bus.publish("download.updated", id=row.id, status=row.status)

    def _resolve_planned(self) -> None:
        """Entries that a crash left open: find out what became of them. Blocking."""
        for entry in self.store.journal_planned():
            assert entry.id is not None  # noqa: S101 - from the database
            source, target = Path(entry.source), Path(entry.target)
            if entry.action == JournalAction.EXTRACT.value:
                if target.name.startswith(".sayl-unpack-"):
                    shutil.rmtree(target, ignore_errors=True)
            elif entry.action == JournalAction.MOVE.value and entry.target:
                if target.is_file() and not source.exists():
                    self.store.journal_update(entry.id, state=JournalState.DONE.value)
                    row = self.store.download(entry.download_id)
                    if row is not None and _file_of(row) == source:
                        self.store.update(row.id, dest_dir=str(target.parent), filename=target.name)
                    continue
                if source.exists() and target.parent.is_dir():
                    for half in target.parent.glob(".sayl-move-*"):
                        half.unlink(missing_ok=True)
            self.store.journal_update(
                entry.id,
                state=JournalState.FAILED.value,
                target="",
                error="Sayl was stopped in the middle of this",
            )

    # For the person

    async def preview(self, rules: Sequence[Rule] | None = None) -> list[Planned]:
        """What the rules would do to the downloads that are already here, newest first."""
        rows = await run(self.store.downloads, Status.COMPLETED)
        rows.sort(key=lambda row: row.finished_at or row.created_at, reverse=True)
        chosen = self.options.rules if rules is None else rules
        return await run(plan, rows[:PREVIEW], chosen, await self.automatic())

    def sort(self, ids: Sequence[str]) -> None:
        """Move these by the rules, although they completed long ago."""
        for download_id in ids:
            self._enqueue("sort", download_id)

    async def unpack(self, row: Download) -> None:
        ending = suffix(row.filename)
        if row.status is not Status.COMPLETED:
            raise AfterError("only a completed download can be unpacked")
        if not ending:
            raise AfterError("this is not an archive that Sayl unpacks")
        if needed := await run(missing, ending):
            raise AfterError(f"to unpack this, install {needed}")
        if not await run(_file_of(row).is_file):
            raise AfterError("the file is no longer there")
        self._enqueue("extract", row.id)

    async def undo(self, key: int) -> list[int]:
        """Take one step back, and first whatever was done to the same download after it."""
        if self.lock.locked():
            raise AfterError("Sayl is working on another file; try again in a moment")
        async with self.lock:
            entry = await run(self.store.journal_entry, key)
            if entry is None:
                raise AfterError("no such entry")
            if entry.state != JournalState.DONE.value:
                raise AfterError("there is nothing to undo")
            undone = []
            for step in [*await run(self.store.journal_later, entry), entry]:
                assert step.id is not None  # noqa: S101 - from the database
                try:
                    await self._undo(step)
                except FileMoveError as error:
                    raise AfterError(str(error)) from error
                await run(self.store.journal_update, step.id, state=JournalState.UNDONE.value)
                undone.append(step.id)
                self.bus.publish("after.updated", id=step.download_id, stage="")
            return undone

    async def _undo(self, entry: JournalEntry) -> None:
        source, target = Path(entry.source), Path(entry.target)
        if entry.action == JournalAction.EXTRACT.value:
            await run(files.trash, target, self.env)  # Someone may have worked in that folder.
            return
        if entry.action == JournalAction.TRASH.value:
            await self._moved(entry.download_id, source, await run(files.restore, target, source))
            return
        await self._moved(entry.download_id, target, await run(files.move, target, source))
