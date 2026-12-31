"""PowerService: decides every few seconds whether downloads may run, and tells the queue.

It holds the queue; it never starts or stops it. So a cut that ends does not start a queue the
person stopped, and a download the person paused stays paused.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from daemon.events import EventBus
from daemon.power import files
from daemon.power.battery import UNKNOWN, Reader, UPower
from daemon.power.files import Cuts, FileError
from daemon.power.timetable import (
    MAX_CUTS,
    Cut,
    Rules,
    Span,
    Timetable,
    around,
    next_change,
    spans,
    upcoming,
    window_at,
)
from daemon.queue import QueueManager
from daemon.store import Store, run
from daemon.swarm.manager import SourceManager

log = logging.getLogger(__name__)

SETTING = "power"
TICK_SECONDS = 5.0
UPOWER_SECONDS = 3.0
LATE = timedelta(hours=2)  # How long a cut may run over before the battery is just a battery.
SAVE_EVERY = timedelta(minutes=1)
MAX_PROVIDERS = 20
PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


@dataclass(frozen=True)
class Decision:
    hold: str = ""  # cut, power_out, low_battery, battery, window, connection; "" to run.
    until: datetime | None = None
    rules: Rules = field(default_factory=Rules)
    window: str = ""  # The id of the one that counts now.


@dataclass
class Provider:
    name: str
    stamp: tuple[int, int]
    found: Cuts
    error: str = ""


@dataclass
class _Outage:
    """The power is out, or came back early in a cut."""

    since: datetime
    ends: datetime  # By the timetable.
    back: datetime | None = None


def _sync() -> None:
    os.sync()


class PowerService:
    def __init__(
        self,
        store: Store,
        bus: EventBus,
        queue: QueueManager,
        folder: Path,
        *,
        sources: SourceManager | None = None,
        battery: Reader | None = None,
        clock: Callable[[], datetime] = datetime.now,  # The time on the wall.
        sync: Callable[[], None] = _sync,
        save: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.store = store
        self.bus = bus
        self.queue = queue
        self.folder = folder
        self.sources = sources
        self.reader = battery or UPower()
        self.clock = clock
        self.sync = sync
        self.save = save
        self.table = Timetable()
        self.providers: dict[str, Provider] = {}
        self.battery = UNKNOWN
        self.decision = Decision()
        self.outage: _Outage | None = None
        self.started: datetime | None = None
        self.anyway = ""  # The reason the person chose to ignore, until it is over.
        self.saved_at: datetime | None = None
        self.shown: dict[str, Any] = {}
        self.lock = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None

    # Life

    async def start(self) -> None:
        """Before the queue starts, so that nothing runs for a moment in a cut."""
        stored = (await run(self.store.settings)).get(SETTING)
        if stored is not None:
            try:
                self.table = Timetable.model_validate(stored)
            except ValidationError as error:
                log.warning("the timetable is ignored: %d mistakes", error.error_count())
        self.started = self.clock()
        await self.look()
        self.task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.reader.close()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                await self.look()
            except Exception:
                log.exception("the timetable could not be followed")

    async def look(self) -> None:
        """One round: read the battery and the providers, decide, act."""
        async with self.lock:
            try:
                async with asyncio.timeout(UPOWER_SECONDS):
                    self.battery = await self.reader.read()
            except TimeoutError:
                await self.reader.close()
                self.battery = UNKNOWN
            await asyncio.to_thread(self._read_providers)
            await self._act(self.decide())

    # What to do

    def cuts(self, now: datetime) -> list[Span]:
        found = list(spans(self.table.cuts, now))
        for name, provider in self.providers.items():
            until = provider.found.valid_until
            if until is None or now.timestamp() < until:
                found += spans(provider.found.cuts, now, provider=name)
        return upcoming(found, now - timedelta(minutes=self.table.after_minutes))

    def _in_cut(self, now: datetime) -> tuple[bool, datetime | None]:
        """Is it a cut now, and until when: by the timetable, corrected by the battery."""
        after = timedelta(minutes=self.table.after_minutes)
        cuts = self.cuts(now)
        inside = next((cut for cut in cuts if cut.start <= now < cut.end), None)
        out = self.battery.on_battery
        if out and inside:
            if self.outage is None or self.outage.back is not None:
                self.outage = _Outage(now, inside.end)
            self.outage.ends = max(self.outage.ends, inside.end)
        elif (
            out is False
            and inside
            and self.outage is None
            and self.started is not None
            and self.started >= inside.start
        ):  # This computer came on during the cut, so the power did too.
            self.outage = _Outage(self.started, inside.end, self.started)
        outage = self.outage
        if outage is None:
            pause = around(cuts, now, timedelta(minutes=self.table.before_minutes), after)
            return pause is not None, pause.end if pause else None
        if out is False and outage.back is None:
            outage.back = now
        if out is None:  # It cannot be asked any more, so the timetable counts.
            self.outage = None
            return self._in_cut(now)
        if outage.back is None:
            if now < outage.ends + LATE:
                return True, outage.ends + after if now < outage.ends else None
            self.outage = None
            return False, None
        if now < outage.back + after:
            return True, outage.back + after
        later = [cut for cut in cuts if cut.start > outage.back]
        pause = around(later, now, timedelta(minutes=self.table.before_minutes), after)
        if now >= outage.ends + after:
            self.outage = None
        return pause is not None, pause.end if pause else None

    def decide(self) -> Decision:
        now = self.clock()
        table = self.table
        window = window_at(table, now)
        rules: Rules = window or table.outside
        key = window.id if window else ""
        low = self.battery.on_battery is True and (
            self.battery.low
            or (
                self.battery.percent is not None
                and self.battery.percent <= table.low_battery_percent
            )
        )
        if low and (self.saved_at is None or now - self.saved_at >= SAVE_EVERY):
            self.saved_at = now
            self._save_soon()
        elif not low:
            self.saved_at = None
        cut, until = self._in_cut(now)
        if cut:
            return Decision("cut" if until else "power_out", until, rules, key)
        if low and table.pause_on_low_battery:
            return Decision("low_battery", None, rules, key)
        if self.battery.on_battery and table.pause_on_battery:
            return Decision("battery", None, rules, key)
        if not rules.downloads:
            return Decision("window", next_change(table, now, to_downloads=True), rules, key)
        if self.sources is not None and not self.sources.main_allowed(rules.sources):
            return Decision("connection", next_change(table, now), rules, key)
        return Decision("", None, rules, key)

    def _save_soon(self) -> None:
        self.queue.background(self.keep_safe())

    async def keep_safe(self) -> None:
        """What was downloaded survives a sudden end only once it is on the disk."""
        if self.save is not None:
            with contextlib.suppress(Exception):
                await self.save()
        await asyncio.to_thread(self.sync)

    async def _act(self, decision: Decision) -> None:
        if decision.hold != self.anyway:
            self.anyway = ""
        before, self.decision = self.decision, decision
        ignored = bool(self.anyway)
        if self.sources is not None:
            every = ignored and decision.hold == "connection"
            self.sources.permit("all" if every else decision.rules.sources)
        await self.queue.set_window_limit(decision.rules.speed_limit)
        if decision.hold and not ignored:
            if await self.queue.hold():
                log.info("downloads wait: %s", decision.hold)
                await self.keep_safe()
        elif await self.queue.release():
            log.info("downloads go on after: %s", before.hold)
        state = self.state()
        if state != self.shown:
            self.shown = state
            self.bus.publish("power.updated", **state)

    # For the API

    def state(self) -> dict[str, Any]:
        def stamp(moment: datetime | None) -> float | None:
            return moment.timestamp() if moment else None

        now = self.clock()
        coming = next((cut for cut in self.cuts(now) if cut.start > now), None)
        decision = self.decision
        return {
            "hold": decision.hold,
            "until": stamp(decision.until),
            "anyway": bool(self.anyway),
            "window": decision.window,
            "speed_limit": decision.rules.speed_limit,
            "next_cut": stamp(coming.start) if coming else None,
            "on_battery": self.battery.on_battery,
            "battery_percent": self.battery.percent,
        }

    def describe(self) -> dict[str, Any]:
        now = self.clock()
        return {
            "state": self.state(),
            "timetable": self.table.model_dump(),
            "providers": [
                {
                    "name": provider.name,
                    "error": provider.error,
                    "valid_until": provider.found.valid_until,
                    "cuts": len(provider.found.cuts),
                }
                for provider in self.providers.values()
            ],
            "upcoming": [
                {
                    "start": cut.start.timestamp(),
                    "end": cut.end.timestamp(),
                    "name": cut.name,
                    "provider": cut.provider,
                }
                for cut in self.cuts(now)
                if cut.end > now and cut.start < now + timedelta(days=7)
            ],
        }

    async def configure(self, table: Timetable) -> None:
        await run(self.store.put_settings, {SETTING: table.model_dump()})
        self.table = table
        await self.look()
        self.bus.publish("power.changed")

    async def add_cuts(self, text: str, *, replace: bool) -> tuple[int, int]:
        """From a file. Returns how many were added and how many passed over."""
        found = await asyncio.to_thread(files.read, text, self.clock())
        kept = [] if replace else list(self.table.cuts)
        known = {_same(cut) for cut in kept}
        fresh = []
        for cut in found.cuts:
            if _same(cut) not in known:
                known.add(_same(cut))
                fresh.append(cut)
        if len(kept) + len(fresh) > MAX_CUTS:
            raise FileError(f"more than {MAX_CUTS} cuts")
        await self.configure(self.table.model_copy(update={"cuts": [*kept, *fresh]}))
        return len(fresh), found.skipped + len(found.cuts) - len(fresh)

    async def go_anyway(self, on: bool) -> None:
        self.anyway = self.decision.hold if on else ""
        await self.look()

    # Other programs

    def _read_providers(self) -> None:
        """One file for each program, read again when it changes."""
        found: dict[str, Provider] = {}
        try:
            paths = sorted(self.folder.glob("*.json"))
        except OSError:
            paths = []
        for path in paths:
            name = path.stem
            if not PROVIDER.fullmatch(name) or len(found) >= MAX_PROVIDERS:
                continue
            try:
                status = path.stat()
                stamp = (status.st_mtime_ns, status.st_size)
                known = self.providers.get(name)
                if known is not None and known.stamp == stamp:
                    found[name] = known
                    continue
                if not path.is_file() or status.st_size > files.MAX_BYTES:
                    raise FileError("the file is larger than 1 MB")
                found[name] = Provider(name, stamp, files.read(path.read_text()))
            except (OSError, UnicodeDecodeError):
                continue  # Gone, or half written: it is looked at again.
            except FileError as error:
                log.warning("the power schedule of %s is ignored: %s", name, error)
                found[name] = Provider(name, stamp, Cuts([]), str(error))
        self.providers = found

    async def put_provider(self, name: str, document: dict[str, Any]) -> None:
        """What a program may also do by writing the file itself. Raises FileError."""
        if not PROVIDER.fullmatch(name):
            raise FileError("a name has letters, digits, dots, dashes and underscores")
        if name not in self.providers and len(self.providers) >= MAX_PROVIDERS:
            raise FileError(f"more than {MAX_PROVIDERS} programs")
        files.read_document(document)
        await asyncio.to_thread(self._write, name, document)
        await self.look()
        self.bus.publish("power.changed")

    def _write(self, name: str, document: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile("w", dir=self.folder, delete=False) as stream:
            json.dump(document, stream)
        Path(stream.name).replace(self.folder / f"{name}.json")

    async def remove_provider(self, name: str) -> bool:
        if name not in self.providers:
            return False
        await asyncio.to_thread((self.folder / f"{name}.json").unlink, missing_ok=True)
        await self.look()
        self.bus.publish("power.changed")
        return True


def _same(cut: Cut) -> tuple[Any, ...]:
    return cut.name, tuple(cut.days), cut.date, cut.start, cut.end
