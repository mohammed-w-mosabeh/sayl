"""/v1: the part of the API for other programs, described in docs/API.md.

It says little on purpose. Links can hold secrets and folders say who somebody is, so neither is in
an answer, and a token for this part opens nothing else. Fields may be added; none is renamed or
removed within v1.
"""

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketDisconnect

from daemon.engines.base import EngineError
from daemon.inputs import RemoteLink, Text
from daemon.models import Download, Schedule, ScheduleAction, Status
from daemon.store import run
from daemon.tokens import Scope

if TYPE_CHECKING:
    from daemon.api import Services

MOST_ACTIVE = 50
NEXT_SCHEDULES = 5
STATUS_SECONDS = 1.0  # The least time between two status messages.
CHECK_SECONDS = 5.0
FORWARDED = frozenset(
    f"download.{what}"
    for what in ("added", "updated", "completed", "failed", "needs_refresh", "removed")
)
_PRIVATE = re.compile(r"[a-z][a-z0-9+.-]*:(?://|\?)\S+|(?<![\w/])/[^\s:'\"]+", re.IGNORECASE)
bearer = HTTPBearer(auto_error=False)


class DownloadV1(BaseModel):
    id: str
    name: str  # The file's, or the site's while the file has none.
    site: str  # The host of the link. "" for a magnet or a local torrent.
    status: Status
    total_bytes: int  # 0: not known yet.
    done_bytes: int
    speed: int  # B/s
    eta: int | None  # Seconds. null: not known.
    error: str  # Links and folders in it are left out.
    created_at: datetime
    finished_at: datetime | None


class QueueV1(BaseModel):
    running: bool  # false: the person stopped it.
    hold: str  # Why downloads wait: cut, power_out, low_battery, battery, window, connection, "".
    hold_until: datetime | None  # null with a hold: it depends on the power, not on the clock.


class SourceV1(BaseModel):
    name: str  # Such as wlan0, or a phone's name.
    kind: str
    state: str  # "ok", or why it is not used.
    metered: bool
    speed: int


class NextV1(BaseModel):
    name: str
    action: ScheduleAction
    at: datetime


class ScheduleV1(BaseModel):
    speed_limit: int | None  # B/s, of the download window that counts now. null: the usual one.
    next_cut: datetime | None  # The next power cut that was entered.
    next: list[NextV1]  # What the schedules do next, the soonest first; at most five.


class StatusV1(BaseModel):
    version: str
    speed: int  # B/s, of all downloads together.
    queue: QueueV1
    counts: dict[Status, int]  # Every status, also those with 0.
    active: list[DownloadV1]  # At most 50.
    sources: list[SourceV1]
    schedule: ScheduleV1


class AddV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: RemoteLink
    filename: Annotated[Text, Field(max_length=255)] = ""
    start_paused: bool = False


def _aware(moment: datetime | None) -> datetime | None:
    return moment.replace(tzinfo=UTC) if moment and moment.tzinfo is None else moment


def _moment(seconds: float | None) -> datetime | None:
    return datetime.fromtimestamp(seconds, UTC) if seconds is not None else None


def view(row: Download) -> DownloadV1:
    try:
        site = urlsplit(row.url).hostname or ""
    except ValueError:
        site = ""
    speed = row.speed if row.status is Status.ACTIVE else 0
    left = row.total_bytes - row.done_bytes
    created = _aware(row.created_at)
    assert created is not None  # noqa: S101 - every row has one.
    return DownloadV1(
        id=row.id,
        name=row.filename or site or "download",
        site=site,
        status=row.status,
        total_bytes=row.total_bytes,
        done_bytes=row.done_bytes,
        speed=speed,
        eta=left // speed if speed > 0 and row.total_bytes and left >= 0 else None,
        error=_PRIVATE.sub("[hidden]", row.error),
        created_at=created,
        finished_at=_aware(row.finished_at),
    )


async def snapshot(services: "Services", version: str) -> StatusV1:
    counts = await run(services.store.status_counts)
    active = [view(row) for row in await run(services.store.downloads, Status.ACTIVE)]
    power: dict[str, Any] = services.power.state() if services.power else {}
    coming = []
    if services.scheduler is not None:
        for row in await run(services.store.all, Schedule):
            when = services.scheduler.next_run(row.id)
            if row.enabled and when:
                at = datetime.fromisoformat(when)
                coming.append(NextV1(name=row.name, action=ScheduleAction(row.action), at=at))
    coming.sort(key=lambda one: one.at)
    return StatusV1(
        version=version,
        speed=sum(one.speed for one in active),
        queue=QueueV1(
            running=services.queue.running,
            hold=power.get("hold", ""),
            hold_until=_moment(power.get("until")),
        ),
        counts={each: counts.get(each, 0) for each in Status},
        active=active[:MOST_ACTIVE],
        sources=[
            SourceV1(**{name: one[name] for name in SourceV1.model_fields})
            for one in (services.sources.describe()["sources"] if services.sources else [])
        ],
        schedule=ScheduleV1(
            speed_limit=power.get("speed_limit"),
            next_cut=_moment(power.get("next_cut")),
            next=coming[:NEXT_SCHEDULES],
        ),
    )


def routes(
    services: "Services",
    version: str,
    is_owner: Callable[[str], bool],
    create: Callable[[AddV1], Awaitable[Download]],
) -> APIRouter:
    """`is_owner`: is this the app's own token? It may do here what it may do everywhere."""
    router = APIRouter(prefix="/v1", tags=["v1"])
    store, queue = services.store, services.queue

    def scope_of(token: str) -> Scope | None:
        if is_owner(token):
            return Scope.CONTROL
        return services.tokens.scope(token) if services.tokens else None

    async def allowed(token: str) -> Scope | None:
        scope = scope_of(token)
        if scope is not None and services.tokens is not None:
            await services.tokens.used(token)
        return scope

    async def reader(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Scope:
        scope = await allowed(credentials.credentials) if credentials else None
        if scope is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
        return scope

    def controller(scope: Annotated[Scope, Depends(reader)]) -> None:
        if scope is not Scope.CONTROL:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "this token may only read")

    read, control = [Depends(reader)], [Depends(controller)]

    async def found(download_id: str) -> Download:
        row = await run(store.download, download_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown download")
        return row

    @router.get("/status", dependencies=read)
    async def get_status() -> StatusV1:
        """All a dashboard card needs, in one answer."""
        return await snapshot(services, version)

    @router.get("/downloads", dependencies=read)
    async def list_downloads(
        state: Status | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[DownloadV1]:
        """The newest first."""
        rows = await run(store.downloads, state)
        rows.sort(key=lambda row: row.created_at, reverse=True)
        return [view(row) for row in rows[:limit]]

    @router.get("/downloads/{download_id}", dependencies=read)
    async def get_download(download_id: str) -> DownloadV1:
        return view(await found(download_id))

    @router.post("/downloads", dependencies=control, status_code=201)
    async def add_download(body: AddV1) -> DownloadV1:
        """Add a link. The file goes where Sayl puts files of its type."""
        return view(await create(body))

    async def act(download_id: str, action: Callable[[Download], Awaitable[None]]) -> DownloadV1:
        row = await found(download_id)
        try:
            await action(row)
        except EngineError as error:
            detail = _PRIVATE.sub("[hidden]", str(error))
            raise HTTPException(status.HTTP_409_CONFLICT, detail) from error
        row = await found(download_id)
        services.bus.publish("download.updated", id=row.id, status=row.status)
        return view(row)

    @router.post("/downloads/{download_id}/pause", dependencies=control)
    async def pause(download_id: str) -> DownloadV1:
        return await act(download_id, queue.pause)

    @router.post("/downloads/{download_id}/resume", dependencies=control)
    async def resume(download_id: str) -> DownloadV1:
        """Also tries a failed download again."""
        return await act(download_id, queue.resume)

    async def feed(socket: WebSocket, token: str) -> None:
        async def until_closed() -> None:
            while (await socket.receive())["type"] != "websocket.disconnect":
                pass  # Nothing is expected from the other side.

        events = services.bus.subscribe()
        closed = asyncio.create_task(until_closed())
        getter = asyncio.create_task(events.get())
        last: StatusV1 | None = None
        due, stale = 0.0, True
        try:
            while True:
                wait = max(0.0, due - time.monotonic()) if stale else CHECK_SECONDS
                await asyncio.wait(
                    {getter, closed}, timeout=wait, return_when=asyncio.FIRST_COMPLETED
                )
                if closed.done():
                    return
                if scope_of(token) is None:  # Revoked: not one message more.
                    await socket.close(status.WS_1008_POLICY_VIOLATION)
                    return
                if getter.done():
                    event = getter.result()
                    getter = asyncio.create_task(events.get())
                    stale = True
                    if event["event"] in FORWARDED:
                        await socket.send_json({"event": event["event"], "id": event["id"]})
                if stale and time.monotonic() >= due:
                    now = await snapshot(services, version)
                    due, stale = time.monotonic() + STATUS_SECONDS, False
                    if now != last:
                        last = now
                        message = {"event": "status", "status": now.model_dump(mode="json")}
                        await socket.send_json(message)
        finally:
            services.bus.unsubscribe(events)
            for task in (getter, closed):
                task.cancel()
            await asyncio.gather(getter, closed, return_exceptions=True)

    @router.websocket("/events")
    async def events(socket: WebSocket) -> None:
        """The status at once and after every change, and what happens to each download."""
        header = socket.headers.get("authorization", "").removeprefix("Bearer ")
        offered = next(
            (p for p in socket.scope.get("subprotocols", []) if p.startswith("bearer.")), ""
        )
        token = header or offered.removeprefix("bearer.")
        if await allowed(token) is None:
            await socket.close(status.WS_1008_POLICY_VIOLATION)
            return
        await socket.accept(subprotocol=offered or None)
        with contextlib.suppress(WebSocketDisconnect):
            await feed(socket, token)

    return router
