"""SwarmEngine: an ordinary download that uses several sources, or steps aside for aria2."""

import asyncio
import hashlib
import logging
import os
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from daemon import checksum
from daemon.capture.hints import looks_single_use
from daemon.engines.base import Engine, EngineError, Job, ProbeResult, Progress, SwarmOptions
from daemon.engines.hybrid import SegmentState
from daemon.engines.limiter import Limiter
from daemon.filenames import filename_from_response, sanitize, unique_path
from daemon.models import EngineName, SegmentSource, Status
from daemon.phone.messages import check_link
from daemon.swarm import mirrors
from daemon.swarm.intervals import Intervals
from daemon.swarm.mirror_source import MirrorSource, fastest, small_file
from daemon.swarm.mirrors import Listing, Mirror
from daemon.swarm.scheduler import (
    REDIRECTS,
    SAMPLE,
    WRITE_SIZE,
    Dropped,
    FileChanged,
    Identity,
    Member,
    Swarm,
    SwarmFailed,
    follow,
    identity,
    redirected,
    strong,
    whole,
)
from daemon.swarm.source import SECRET_HEADERS, Source, SourceError

log = logging.getLogger(__name__)

PROBE_SECONDS = 10.0
SAVE_SECONDS = 5.0
SAVE_AGAIN_SECONDS = 0.5
JOIN_SECONDS = 2.0  # How often to look for a connection that has appeared.
LOOK_SECONDS = 8.0  # To find out about mirrors and the hash, before the download begins.
RETRY_SECONDS = 60.0  # For one that could not serve the file.
CHANGED = "the file changed on the server: delete this download and add it again"


NOT_DIRECT = "only a direct link to a file can go through the phone"


class SingleSource(EngineError):
    """Nothing to gain here: download it the ordinary way. The code says why."""


class SwarmStore(Protocol):
    async def save_segments(self, download_id: str, segments: Sequence[SegmentState]) -> None: ...

    async def remember(
        self,
        download_id: str,
        file: Identity,
        filename: str,
        published: str = "",
        resumable: bool = True,
    ) -> None: ...


Choose = Callable[[SwarmOptions, Mapping[str, str], bool], tuple[list[Source], str]]


@dataclass
class _Probe:
    url: str
    headers: dict[str, str]
    file: Identity
    data: bytes
    reply: Mapping[str, str]


def shareable(url: str) -> bool:
    """May a stranger see this link? Not with a login or a signature in it, nor to this computer."""
    try:
        check_link(url)
        parts = urlsplit(url)
    except ValueError:
        return False
    secret = "@" in parts.netloc or looks_single_use(url)
    return parts.scheme in ("http", "https") and not secret


async def allows_origin(source: Source, url: str, origin: str) -> bool:
    """Would a browser let a page from `origin` read this file? Asked exactly as it would be:
    without the person's headers, so a file that needs them is not offered either."""
    for _ in range(REDIRECTS + 1):
        asked = {"Range": "bytes=0-0", "Accept-Encoding": "identity", "Origin": origin}
        async with source.get(url, asked) as reply:
            if reply.headers.get("access-control-allow-origin", "") not in ("*", origin):
                return False
            step = redirected(url, {}, reply)
            if step is None:
                return reply.status == 206
        here, there = urlsplit(url), urlsplit(step[0])
        if (here.scheme, here.netloc) != (there.scheme, there.netloc):
            origin = "null"  # As browsers do after a redirect to another site.
        url = step[0]
    return False


def part_file(dest_dir: str, download_id: str) -> Path:
    return Path(dest_dir) / f".{download_id}.part"


class _Run:
    def __init__(self, engine: "SwarmEngine", job: Job) -> None:
        self.engine = engine
        self.job = job
        self.limiter = Limiter(job.speed_limit)
        self.status = Status.ACTIVE
        self.error = ""
        self.reason = ""  # Set when this should be an ordinary download instead.
        self.filename = job.filename
        self.total = job.stream.total or 0
        self.file = Identity(self.total, job.stream.etag, job.stream.last_modified)
        self.done = Intervals()
        self.earlier: dict[str, int] = {}  # Bytes by source, before the last pause.
        self.swarm: Swarm | None = None
        self.relay: Source | None = None  # The phone that fetches all of it.
        self.expected = job.checksum
        self.sample = b""
        self.open_to: dict[str, bool] = {}  # Whether the website lets a page's origin read it.
        self.unproven = Intervals()  # Brought by guests before sayld started.
        self.brought: dict[Source, Intervals] = {}  # And since, by whom.
        self.alone = False  # Guests or mirrors brought something wrong: go on without them.
        self.mirrors: list[Mirror] = []  # Named by the site, not tried yet.
        self.pieces: mirrors.Pieces | None = None
        self.names: dict[str, tuple[str, str]] = {}  # Of sources that may be gone by now.
        self.ranged = job.stream.accept_ranges  # A relay that broke off can go on.
        self.task: asyncio.Task[None] | None = None
        self.fd = -1
        self.saving = asyncio.Lock()
        self.last: tuple[float, int] = (0.0, 0)

    @property
    def part(self) -> Path:
        return part_file(self.job.dest_dir, self.job.id)

    def begin(self) -> None:
        self.status, self.error = Status.ACTIVE, ""
        self.task = asyncio.create_task(self._run())

    async def halt(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    @property
    def connections(self) -> int:
        if self.status is not Status.ACTIVE:
            return 0
        return len(self.swarm.claims) if self.swarm else int(self.relay is not None)

    def speed_of(self, source: Source) -> int:
        """In this download, and without what mirrors bring over the same connection."""
        if self.swarm is None:
            return int(source.stats.rate.now)
        mine = [claim for claim in self.swarm.claims if claim.member.source is source]
        return int(sum(claim.rate.now for claim in mine))

    def bytes_by_source(self) -> dict[str, int]:
        found = dict(self.earlier)
        for member in self.swarm.members if self.swarm else ():
            found[member.source.key] = found.get(member.source.key, 0) + member.bytes
        return found

    async def _write(self, data: bytes, offset: int) -> None:
        await self.limiter.acquire(len(data))
        await self.engine.limiter.acquire(len(data))
        await asyncio.to_thread(os.pwrite, self.fd, data, offset)

    async def _save(self) -> None:
        """One at a time, and to the end even if nobody waits any more: a thread cannot be
        canceled, and an older map must not land on top of a newer one."""

        async def save() -> None:
            async with self.saving:
                await self._save_now()

        await asyncio.shield(asyncio.create_task(save()))

    async def _save_last(self) -> None:
        """Before a pause or the end. What is not saved is fetched again after a restart."""
        for wait in (SAVE_AGAIN_SECONDS, SAVE_AGAIN_SECONDS, None):
            try:
                await self._save()
                return
            except Exception:  # Of the disk or the database.
                log.warning("swarm: the progress could not be saved", exc_info=True)
            if wait is not None:
                await asyncio.sleep(wait)

    async def _save_now(self) -> None:
        """The data first, then the note that says it is there: also right after a power cut."""
        strange, own = self._from_guests(), Intervals(self.done)
        for start, end in strange:
            own.remove(start, end)
        segments = [
            SegmentState(start, end - 1, kind, end - start)
            for kind, part in ((SegmentSource.RANGE, own), (SegmentSource.GUEST, strange))
            for start, end in part
        ]
        if self.fd >= 0:
            await asyncio.to_thread(os.fdatasync, self.fd)
        await self.engine.store.save_segments(self.job.id, segments)

    def _from_guests(self) -> Intervals:
        """What came from guests and is not proven. Only what is written counts."""
        found = Intervals(self.unproven)
        for part in self.brought.values():
            for start, end in part:
                found.add(start, end)
        missing = Intervals([(0, self.total)])
        for start, end in self.done:
            missing.remove(start, end)
        for start, end in missing:
            found.remove(start, end)
        return found

    async def _keep_saving(self) -> None:
        while True:
            await asyncio.sleep(SAVE_SECONDS)
            try:
                await self._save()
            except Exception:  # The next one may work.
                log.warning("swarm: the progress could not be saved", exc_info=True)

    async def _run(self) -> None:
        try:
            await self._download()
        except SingleSource as reason:
            self.reason = str(reason)
        except FileChanged:
            self.status, self.error = Status.FAILED, CHANGED
        except (EngineError, SwarmFailed, OSError) as error:
            self.status, self.error = Status.FAILED, str(error)
        finally:
            async with self.saving:  # A save may still need it.
                pass
            if self.fd >= 0:
                os.close(self.fd)
                self.fd = -1

    async def _probe(self, source: Source) -> _Probe | str:
        try:
            async with asyncio.timeout(PROBE_SECONDS):
                found = await follow(source, self.job.url, self.job.headers, 0, SAMPLE)
            return _Probe(*found)
        except Dropped as reason:
            return str(reason)
        except (SourceError, TimeoutError) as error:
            log.info("swarm: %s could not reach the server: %s", source.label, error)
            return "unreachable"

    async def _members(self, resuming: bool) -> tuple[list[Member], _Probe]:
        """The sources that see the same file. The first one sets the measure."""
        options = self.job.swarm
        chosen, reason = self.engine.choose(options, self.job.headers, resuming)
        sources = [source for source in chosen if not source.verify]
        # One connection is enough if the file has mirrors. If not, the reason stays the one
        # there was before anybody looked for them.
        single = "" if sources or resuming else reason
        if single and (line := self.engine.may_mirror(self.job)):
            sources = [line]
        if not sources:
            raise EngineError("no connection is available") if resuming else SingleSource(reason)
        probes = await asyncio.gather(*(self._probe(source) for source in sources))
        good: list[tuple[Source, _Probe]] = []
        for source, probe in zip(sources, probes, strict=True):
            if isinstance(probe, str):
                reason = reason or probe
                if not good and not resuming:
                    raise SingleSource(single or probe)
                continue
            measure = self.file if resuming else good[0][1].file if good else probe.file
            same = probe.file == measure and (not good or probe.data == good[0][1].data)
            if resuming and not same:
                raise FileChanged
            if not same or not strong(probe.file):
                reason = reason or ("differs" if strong(probe.file) else "no_validator")
                continue
            good.append((source, probe))
        if not good:
            if resuming:
                raise EngineError(f"the server cannot be reached ({reason})")
            raise SingleSource(single or reason)
        if not resuming and good[0][1].file.total < self.engine.min_bytes:
            raise SingleSource(single or "small")
        probe = good[0][1]
        self.sample = probe.data
        self.expected = self.expected or checksum.from_headers(probe.reply)
        members = [self._member(source, found) for source, found in good]
        guests = [source for source in chosen if source.verify]
        helpers, why = await self._guests(guests, good[0][0], probe.file.total)
        members += helpers
        await self._find_mirrors(probe)
        if not resuming and len(members) < 2 and not self.mirrors:
            raise SingleSource(reason or why or "one_source")
        return members, probe

    async def _find_mirrors(self, probe: _Probe) -> None:
        """Ask the site which mirrors it has, and for the hash to check them by."""
        self.mirrors = []
        line = None if self.alone else self.engine.may_mirror(self.job)
        if line is None:
            return
        try:
            async with asyncio.timeout(LOOK_SECONDS):
                found = await self._listing(line, probe)
                if not found.mirrors:
                    found = replace(found, mirrors=await self._project_list(line))
                if not found.mirrors:
                    return
                expected = self.expected or found.checksum
                expected = expected or await self.engine.published(self.job.url)
        except (SourceError, Dropped, TimeoutError) as error:
            log.info("no mirrors found: %s", error or "too slow")
            return
        try:
            proven = checksum.parse(expected)[0] in mirrors.STRONGEST
        except ValueError:
            proven = False
        if proven:
            self.expected = expected
            self.pieces = found.pieces
            self.mirrors = [m for m in found.mirrors if m.url not in self.engine.liars]

    async def _listing(self, line: Source, probe: _Probe) -> Listing:
        url, total = self.job.url, probe.file.total
        said = mirrors.from_headers(probe.reply, url)
        name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
        plain = url.split("#")[0]
        guesses = [] if said.mirrors else [f"{plain}.meta4", f"{plain}.metalink"]
        for link in said.metalinks or guesses:
            data = await small_file(line, link)
            if not data:
                continue
            try:
                listed = mirrors.about(mirrors.parse(data, url), name, total)
            except mirrors.MetalinkError as error:
                log.info("metalink ignored: %s", error)
                continue
            if listed is not None:
                every = listed.mirrors or said.mirrors
                return replace(listed, mirrors=every, checksum=said.checksum or listed.checksum)
        return said

    async def _project_list(self, line: Source) -> tuple[Mirror, ...]:
        """For a project that says nothing with the file, but keeps a list of its mirrors."""
        found = mirrors.project_list(self.job.url)
        if found is None:
            return ()
        link, path = found
        return mirrors.from_list(await small_file(line, link), path, self.job.url)

    async def _bring_mirrors(self, swarm: Swarm) -> None:
        """While the download runs already: a slow mirror must not hold up the start."""
        line = self.engine.may_mirror(self.job)
        if not self.mirrors or line is None:
            return
        own = {urlsplit(member.url).netloc for member in swarm.members}
        others = [m for m in self.mirrors if urlsplit(m.url).netloc not in own]
        for tried in await fastest(others, line, self.job.url, self.total, self.sample):
            swarm.join(self._member(tried.source, _Probe(tried.url, {}, self.file, b"", {})))
        self.engine.changed()

    async def _guests(
        self, guests: Sequence[Source], own: Source, total: int
    ) -> tuple[list[Member], str]:
        """The guests who can help here, or a short reason. They get the link and nothing else."""
        if not guests or self.alone:
            return [], ""
        if not self.expected:
            return [], "no_hash"
        if not shareable(self.job.url):
            return [], "private_link"
        found, reason = [], ""
        for guest in guests:
            if guest.origin not in self.open_to:
                try:
                    async with asyncio.timeout(PROBE_SECONDS):
                        allowed = await allows_origin(own, self.job.url, guest.origin)
                except (SourceError, Dropped, TimeoutError):
                    allowed = False
                self.open_to[guest.origin] = allowed
            if self.open_to[guest.origin]:
                found.append(guest)
            else:
                reason = "cors"
        answers = await asyncio.gather(*(self._sees_the_same(guest) for guest in found))
        members = [
            self._member(guest, _Probe(self.job.url, {}, self.file, b"", {}))
            for guest, same in zip(found, answers, strict=True)
            if same
        ]
        return members, "" if members else reason or "unreachable"

    async def _sees_the_same(self, guest: Source) -> bool:
        data = bytearray()
        asked = {"Range": f"bytes=0-{len(self.sample) - 1}"}
        try:
            async with (
                asyncio.timeout(PROBE_SECONDS),
                guest.get(self.job.url, asked) as reply,
            ):
                if reply.status != 206:
                    return False
                async for chunk in reply.body:
                    data += chunk
        except (SourceError, TimeoutError):
            return False
        guest.received(len(data))
        return bytes(data) == self.sample

    def _member(self, source: Source, probe: _Probe) -> Member:
        quotas = self.job.swarm.quotas
        connections = min(self.engine.connections, source.max_connections)
        return Member(
            source,
            probe.url,
            probe.headers,
            connections,
            quotas.get(source.label, quotas.get(source.key, 0)),
            ready=True,
        )

    async def _welcome(self, swarm: Swarm) -> None:
        """Take in a connection that appears during the download: a cable, a phone."""
        clock = asyncio.get_running_loop().time
        later: dict[Source, float] = {}
        while True:
            await asyncio.sleep(JOIN_SECONDS)
            # The same choice as at the start: an unplugged and returned card is a new source.
            sources, _ = self.engine.choose(self.job.swarm, self.job.headers, False)
            members = {member.source for member in swarm.members}
            for source in sources:
                if source in members or clock() < later.get(source, 0):
                    continue
                if source.verify:
                    own = next(m.source for m in swarm.members if not m.source.verify)
                    helpers, _ = await self._guests([source], own, self.total)
                    if helpers:
                        swarm.join(helpers[0])
                        self.engine.changed()
                    else:
                        later[source] = clock() + RETRY_SECONDS
                    continue
                probe = await self._probe(source)
                if isinstance(probe, str) or probe.file != self.file:
                    later[source] = clock() + RETRY_SECONDS
                    continue
                # What it gave bytes before stays counted under the same key.
                swarm.join(self._member(source, probe))
                self.engine.changed()

    async def _open_part(self) -> None:
        directory = Path(self.job.dest_dir)
        missing = self.total - self.done.size

        def prepare() -> int:
            directory.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(directory).free < missing:
                raise EngineError("not enough free space")
            descriptor = os.open(self.part, os.O_RDWR | os.O_CREAT, 0o600)
            os.ftruncate(descriptor, self.total)  # Sparse: no space is used before it is filled.
            return descriptor

        self.fd = await asyncio.to_thread(prepare)

    def _name(self, url: str, reply: Mapping[str, str]) -> str:
        own = sanitize(self.job.filename) if self.job.filename else ""
        return own or filename_from_response(url, reply)

    async def _open(self, probe: _Probe, resuming: bool) -> None:
        self.total = probe.file.total
        await self._open_part()
        if resuming:
            return
        self.filename = self._name(probe.url, probe.reply)
        await asyncio.to_thread(os.pwrite, self.fd, probe.data, 0)
        self.done.add(0, len(probe.data))
        self.file = probe.file
        # Also a hash that was looked up for the mirrors: what strangers bring needs it.
        await self.engine.store.remember(self.job.id, probe.file, self.filename, self.expected)
        await self._save()

    def _phone(self) -> Source:
        source = self.engine.find(self.job.swarm.through)
        if source is None:
            raise EngineError("the phone is not connected")
        if not source.usable:
            raise EngineError(f"the phone cannot be used now ({source.state})")
        return source

    def _afford(self, source: Source, size: int) -> None:
        left = source.quota.left
        if left is not None and size > left:
            raise EngineError("the file is larger than what is left of the phone's quota")

    async def _through_phone(self) -> None:
        """The phone fetches everything: first in one request, then by ranges if that broke off."""
        source = self.relay = self._phone()
        resuming = self.ranged and bool(self.done) and await asyncio.to_thread(self.part.exists)
        if not resuming:
            self.done = Intervals()
            self.earlier, self.swarm = {}, None
            await self._relay_whole(source)
            return
        probe = await self._probe(source)
        if isinstance(probe, str):
            raise EngineError(f"the phone cannot reach the server ({probe})")
        if probe.file != self.file:
            raise FileChanged
        self._afford(source, self.file.total - self.done.size)
        await self._open(probe, True)
        self.earlier, self.swarm = self.bytes_by_source(), None
        self.swarm = Swarm([self._member(source, probe)], self.file, self.done, self._write)
        await self._run_swarm(self.swarm, [])
        await self._complete()

    async def _relay_whole(self, source: Source) -> None:
        try:
            async with whole(source, self.job.url, self.job.headers) as (url, reply):
                if reply.status not in (200, 206):
                    raise EngineError(f"the server answered the phone with {reply.status}")
                if reply.headers.get("content-encoding", "identity") not in ("", "identity"):
                    raise EngineError("the server sends this file only compressed")
                length = reply.headers.get("content-length", "")
                self.file = Identity(int(length) if length.isdigit() else 0, "", "")
                if reply.status == 206:
                    total = reply.headers.get("content-range", "").rpartition("/")[2]
                    size = int(total) if total.isdigit() else 0
                    self.file = identity(206, reply.headers, 0, size)
                self.ranged = reply.status == 206 and strong(self.file)
                self.total = self.file.total
                self._afford(source, self.total)
                await self._open_part()
                self.filename = self._name(url, reply.headers)
                published = checksum.from_headers(reply.headers)
                await self.engine.store.remember(
                    self.job.id, self.file, self.filename, published, self.ranged
                )
                self.engine.changed()
                saver = asyncio.create_task(self._keep_saving())
                try:
                    await self._pour(source, reply.body)
                finally:
                    saver.cancel()
                    await asyncio.gather(saver, return_exceptions=True)
                    await asyncio.shield(self._save_last())
        except Dropped as reason:
            raise EngineError(f"the server did not give the phone the file ({reason})") from reason
        except SourceError as error:
            raise EngineError(str(error)) from error
        if self.total and not self.done.covers(0, self.total):
            raise EngineError("the connection closed early")
        self.total = self.done.size  # Not every server says it first.
        await self._complete()

    async def _pour(self, source: Source, body: AsyncIterator[bytes]) -> None:
        held, position = bytearray(), 0

        async def write() -> None:
            nonlocal position
            data = bytes(held)
            held.clear()
            await self._write(data, position)
            position += len(data)
            self.earlier[source.key] = self.earlier.get(source.key, 0) + self.done.add(
                position - len(data), position
            )

        try:
            async for chunk in body:
                await source.limiter.acquire(len(chunk))
                source.received(len(chunk))
                held += chunk
                if self.total and position + len(held) > self.total:
                    raise EngineError("the server sent more than it announced")
                if len(held) >= WRITE_SIZE:
                    await write()
                if not source.usable:
                    raise EngineError(f"the phone cannot be used now ({source.state})")
        finally:
            if held and not (self.total and position + len(held) > self.total):
                await write()

    async def _download(self) -> None:
        if self.job.swarm.through:
            await self._through_phone()
            return
        resuming = bool(self.done) and await asyncio.to_thread(self.part.exists)
        if not resuming:
            self.done = Intervals()
            self.unproven, self.brought = Intervals(), {}
        members, probe = await self._members(resuming)
        await self._open(probe, resuming)
        self.earlier, self.swarm = self.bytes_by_source(), None
        if not resuming:
            members[0].bytes = len(probe.data)  # It brought the sample.
        self.swarm = Swarm(members, probe.file, self.done, self._write)
        self.swarm.unproven = self.brought
        helpers = [self._welcome(self.swarm), self._bring_mirrors(self.swarm)]
        await self._run_swarm(self.swarm, helpers)
        await self._prove()
        await self._complete()

    async def _matches(self) -> bool:
        algo, digest = checksum.parse(self.expected)
        return await checksum.digest(self.part, algo) == digest

    async def _prints(self, parts: Mapping[Source, Intervals]) -> dict[Source, str]:
        def read() -> dict[Source, str]:
            found = {}
            for source, part in parts.items():
                hasher = hashlib.sha256()
                for start, end in part:
                    for at in range(start, end, checksum.BLOCK):
                        size = min(checksum.BLOCK, end - at)
                        hasher.update(os.pread(self.fd, size, at))
                found[source] = hasher.hexdigest()
            return found

        return await asyncio.to_thread(read)

    async def _prove(self) -> None:
        """Guests or mirrors helped, so the file has to match its hash. If not, their parts are
        fetched again without them, and whoever brought something else is shown out."""
        strange = self._from_guests()
        if not strange or await self._matches():
            return
        log.warning("swarm: the file does not match its hash, fetching strangers' parts again")
        wrong = await self._wrong_pieces(strange)
        rest = Intervals(strange)
        for start, end in wrong:
            rest.remove(start, end)
        brought, self.brought = self.brought, {}
        before = await self._prints(brought)
        self.alone = True
        for parts, left in ((wrong, rest), (rest, Intervals())):  # The proven liars' parts first.
            if not parts:
                continue
            self.unproven = left  # Also after a restart.
            await self._fetch_again(parts)
            if await self._matches():
                self.unproven = Intervals()
                await self._blame(brought, before)
                return
        # Then the hash itself is wrong, and nobody is to blame.

    async def _fetch_again(self, parts: Intervals) -> None:
        self.earlier, self.swarm = self.bytes_by_source(), None
        for start, end in parts:
            self.done.remove(start, end)
        await self._save()
        members, probe = await self._members(True)
        self.swarm = Swarm(members, probe.file, self.done, self._write)
        self.swarm.unproven = self.brought
        await self._run_swarm(self.swarm, [self._welcome(self.swarm)])

    async def _blame(self, brought: Mapping[Source, Intervals], before: dict[Source, str]) -> None:
        after = await self._prints(brought)
        for source, print_ in after.items():
            if print_ != before[source]:
                source.distrust()
                if isinstance(source, MirrorSource):
                    self.engine.liars.add(source.mirror.url)

    async def _wrong_pieces(self, strange: Intervals) -> Intervals:
        """The strangers' share of the pieces that do not match, when the site lists pieces."""
        pieces, found = self.pieces, Intervals()
        if pieces is None:
            return found

        def look() -> None:
            for number, expected in enumerate(pieces.hashes):
                start = number * pieces.length
                end = min(start + pieces.length, self.total)
                hasher = hashlib.new(pieces.algo)
                for at in range(start, end, checksum.BLOCK):
                    hasher.update(os.pread(self.fd, min(checksum.BLOCK, end - at), at))
                if hasher.hexdigest() != expected:
                    for first, last in strange:
                        if max(first, start) < min(last, end):
                            found.add(max(first, start), min(last, end))

        await asyncio.to_thread(look)
        return found

    async def _run_swarm(
        self, swarm: Swarm, others: Sequence[Coroutine[object, object, None]]
    ) -> None:
        self.engine.changed()
        helpers = [asyncio.create_task(work) for work in (self._keep_saving(), *others)]
        try:
            await swarm.run()
        finally:
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            await asyncio.shield(self._save_last())
            self.engine.changed()

    async def _complete(self) -> None:
        target = await asyncio.to_thread(self._finish)
        self.filename = target.name
        self.status = Status.COMPLETED

    def _finish(self) -> Path:
        os.fsync(self.fd)
        target = unique_path(Path(self.job.dest_dir), self.filename)
        self.part.rename(target)
        return target


async def _nothing_published(url: str) -> str:
    return ""


class SwarmEngine(Engine):
    name = EngineName.SWARM

    def __init__(
        self,
        store: SwarmStore,
        choose: Choose,
        *,
        connections: int = 16,
        min_bytes: int = 20 * 1024 * 1024,
        limiter: Limiter | None = None,
        changed: Callable[[], None] = lambda: None,
        segments: Callable[[str], Awaitable[list[SegmentState]]] | None = None,
    ) -> None:
        self.store = store
        self.choose = choose
        self.connections = connections
        self.min_bytes = min_bytes
        self.limiter = limiter or Limiter()
        self.changed = changed
        self.segments = segments
        self.runs: dict[str, _Run] = {}
        self.find: Callable[[str], Source | None] = lambda name: None  # Set by the daemon.
        # So are these: the connection mirrors are reached over, and a site's checksum for a link.
        self.mirror_line: Callable[[SwarmOptions], Source | None] = lambda options: None
        self.published: Callable[[str], Awaitable[str]] = _nothing_published
        self.liars: set[str] = set()  # Mirrors that served other bytes, until sayld ends.

    @property
    def active(self) -> list[_Run]:
        return [
            run
            for run in self.runs.values()
            if (run.swarm or run.relay) and run.status is Status.ACTIVE
        ]

    def may_mirror(self, job: Job) -> Source | None:
        """The connection to use when this download may take parts from mirrors. A private file
        has none, and nobody else should hear of it."""
        secret = any(name.lower() in SECRET_HEADERS for name in job.headers)
        if secret or not mirrors.likely(job.url) or not shareable(job.url):
            return None
        return self.mirror_line(job.swarm)

    async def stop(self) -> None:
        for run in list(self.runs.values()):
            await run.halt()

    async def probe(self, url: str, headers: dict[str, str]) -> ProbeResult:
        raise EngineError("aria2 probes ordinary links")

    async def add(self, job: Job) -> str:
        run = _Run(self, job)
        if self.segments is not None:
            for segment in await self.segments(job.id):
                run.done.add(segment.start, segment.start + segment.done)
                if segment.source is SegmentSource.GUEST:
                    run.unproven.add(segment.start, segment.start + segment.done)
        self.runs[job.id] = run
        run.begin()
        return job.id

    def _find(self, engine_id: str) -> _Run:
        run = self.runs.get(engine_id)
        if run is None:
            raise EngineError("unknown download")
        return run

    async def pause(self, engine_id: str) -> None:
        run = self._find(engine_id)
        await run.halt()
        if run.status is Status.ACTIVE:
            run.status = Status.PAUSED

    async def resume(self, engine_id: str) -> None:
        run = self._find(engine_id)
        if run.status is Status.PAUSED:
            run.begin()

    async def cancel(self, engine_id: str) -> None:
        run = self._find(engine_id)
        await run.halt()
        run.status = Status.CANCELED
        await asyncio.to_thread(run.part.unlink, missing_ok=True)
        self.runs.pop(engine_id, None)

    async def set_speed_limit(self, engine_id: str, limit: int) -> None:
        self._find(engine_id).limiter.set_rate(limit)

    async def refresh_url(self, engine_id: str, new_url: str) -> None:
        run = self._find(engine_id)
        run.job.url = new_url
        if run.status is Status.ACTIVE:
            await run.halt()
            run.begin()

    async def status(self, engine_id: str) -> Progress:
        run = self._find(engine_id)
        if run.reason:
            self.runs.pop(engine_id, None)
            raise SingleSource(run.reason)
        now, done = asyncio.get_running_loop().time(), run.done.size
        before, bytes_before = run.last
        run.last = (now, done)
        speed = int(max(0, done - bytes_before) / (now - before)) if before else 0
        sources: dict[str, Any] = {}
        labels = {m.source.key: m.source for m in (run.swarm.members if run.swarm else ())}
        if run.relay is not None:
            labels[run.relay.key] = run.relay
        run.names |= {key: (source.label, source.kind) for key, source in labels.items()}
        for key, size in run.bytes_by_source().items():
            sources[key] = {"bytes": size}
            if key in run.names:
                sources[key] |= dict(zip(("name", "kind"), run.names[key], strict=True))
            if key in labels and run.status is Status.ACTIVE:
                sources[key]["speed"] = run.speed_of(labels[key])
        progress = Progress(
            run.status,
            run.total,
            done,
            speed if run.status is Status.ACTIVE else 0,
            run.connections,
            run.filename,
            run.error,
            sources=sources,
        )
        if run.status in (Status.COMPLETED, Status.FAILED):
            self.runs.pop(engine_id, None)
        return progress
