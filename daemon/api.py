"""REST API and WebSocket events. Every route requires the bearer token, except the PAC file,
which browsers fetch without one and which a random secret in its path protects instead."""

import asyncio
import contextlib
import json
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from daemon import api_v1, batch, categories, checksum, cookies, history, settings_file, stats
from daemon.after.extract import SUFFIXES, missing
from daemon.after.rules import Options as AfterOptions
from daemon.after.rules import Rule
from daemon.after.service import PENDING as AFTER_PENDING
from daemon.after.service import SETTING as AFTER
from daemon.after.service import AfterError, AfterService, Outcome
from daemon.capture.doctor import capture_checks, repair
from daemon.capture.manager import CaptureManager, Health, Problem
from daemon.config import Config
from daemon.credentials import Credentials
from daemon.doctor import Check, run_checks
from daemon.doctor import Status as CheckStatus
from daemon.engines.base import Engine, EngineError, ProbeResult, StreamInfo
from daemon.engines.hybrid import may_resume
from daemon.events import EventBus
from daemon.filenames import filename_from_response, sanitize
from daemon.grabber import Grab, Grabber, GrabOptions
from daemon.guest.service import DEFAULT_QUOTA, GuestService
from daemon.inputs import (
    MAX_LINK,
    AnyLink,
    Headers,
    HeaderText,
    Rate,
    Text,
    WebLink,
    remote_link,
)
from daemon.models import (
    ApiToken,
    Category,
    Download,
    EngineName,
    PostAction,
    Schedule,
    ScheduleAction,
    Status,
)
from daemon.outbound import OutboundProxy
from daemon.phone.service import PhoneService
from daemon.power.files import MAX_BYTES as POWER_FILE_BYTES
from daemon.power.files import FileError
from daemon.power.service import SETTING as POWER
from daemon.power.service import PowerService
from daemon.power.timetable import Timetable
from daemon.queue import QueueManager
from daemon.router import route
from daemon.scheduler import Scheduler, validate
from daemon.store import Store, run
from daemon.swarm.manager import SETTING as SWARM_SETTING
from daemon.swarm.manager import USAGE as SWARM_USAGE
from daemon.swarm.manager import SourceManager
from daemon.tokens import ApiTokens, TokenError
from daemon.tokens import Scope as TokenScope
from daemon.vault import Vault
from daemon.watchers.service import ClipboardService
from daemon.ytdlp_update import Updater

VERSION = "1.1.0"
APP_ORIGINS = frozenset({"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"})
LOCAL_HOST = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d+)?", re.IGNORECASE)
bearer = HTTPBearer(auto_error=False)


class RejectWebOrigins:
    """Stops a web page from reaching the daemon, for HTTP and WebSocket alike."""

    def __init__(self, app: ASGIApp, allowed: frozenset[str] = APP_ORIGINS) -> None:
        self.app = app
        self.allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = dict(scope["headers"])
            origin = headers.get(b"origin", b"").decode("latin-1")
            host = headers.get(b"host", b"").decode("latin-1")
            # Another name for this computer is how a web page gets around the check of origins.
            if (origin and origin not in self.allowed) or not LOCAL_HOST.fullmatch(host):
                await self._refuse(scope, send)
                return
        await self.app(scope, receive, send)

    async def _refuse(self, scope: Scope, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        start: Message = {"type": "http.response.start", "status": 403, "headers": []}
        await send(start)
        await send({"type": "http.response.body", "body": b""})


SwarmMode = Literal["", "on", "off"]  # "" follows the setting.
SourceName = Annotated[str, Field(min_length=1, max_length=80)]  # A name, such as wlan0, or a key.


class AddDownload(BaseModel):
    url: AnyLink
    headers: Headers = {}
    cookies: HeaderText = ""
    referer: HeaderText = ""
    page_url: Text = ""
    filename: Text = ""
    dest_dir: Text = ""
    category: str | None = None
    format_id: Text = ""
    start_paused: bool = False
    speed_limit: Rate = 0
    audio_only: bool = False
    subtitles: list[str] = []
    playlist_items: Text = ""
    cookies_file: Text = ""
    cookies_from_browser: Text = ""
    checksum: str = ""  # algo:hex, or bare hex; checked when the download completes.
    swarm: SwarmMode = ""
    sources: list[SourceName] = Field(default=[], max_length=32)
    source_quotas: dict[SourceName, int] = Field(default={}, max_length=32)
    through: str = Field(default="", max_length=80)  # A phone, by name or key, for all of it.
    phone_link: str = Field(default="", max_length=64)  # The waiting link this answers.

    @field_validator("source_quotas")
    @classmethod
    def _quotas(cls, value: dict[str, int]) -> dict[str, int]:
        if any(size <= 0 for size in value.values()):
            raise ValueError("a source quota must be above 0 bytes")
        return value

    @field_validator("checksum")
    @classmethod
    def _checksum(cls, value: str) -> str:
        if value:
            checksum.parse(value)  # A ValueError becomes a 422.
        return value


class BatchIn(BaseModel):
    """Links taken as they are, patterns such as file[001-100].jpg that expand, or both."""

    urls: list[str] = []
    patterns: list[str] = []
    dest_dir: Text = ""
    category: str | None = None
    referer: HeaderText = ""
    cookies: HeaderText = ""
    headers: Headers = {}
    start_paused: bool = False
    speed_limit: Rate = 0
    cookies_from_browser: Text = ""
    swarm: SwarmMode = ""
    sources: list[SourceName] = Field(default=[], max_length=32)


class BatchOut(BaseModel):
    ids: list[str]


def downloadable(link: str) -> bool:
    try:
        return len(link) <= MAX_LINK and bool(remote_link(link))
    except ValueError:
        return False


class GrabIn(BaseModel):
    url: str
    depth: int = 2  # Links away from the start page; at most 5.
    extensions: list[str] = []  # Empty: every common download type.
    min_size: int = 0
    max_size: int = 0  # 0: no limit.
    max_pages: int = 200  # At most 2000.
    cookies: HeaderText = ""
    referer: HeaderText = ""
    cookies_from_browser: Text = ""


class GrabFile(BaseModel):
    url: str
    size: int | None
    page: str


class GrabOut(BaseModel):
    id: str
    url: str
    status: str  # running, done, failed, canceled
    error: str
    pages: int
    skipped_robots: int
    files: list[GrabFile]


class VerifyIn(BaseModel):
    checksum: str = ""  # Replaces the stored one; empty uses the stored one.


class VerifyOut(BaseModel):
    ok: bool
    algo: str
    expected: str
    actual: str


class AttachDownload(BaseModel):
    url: WebLink
    method: str = "GET"
    status: int = 200
    request_headers: dict[str, str] = {}
    response_headers: dict[str, str] = {}
    page_url: str = ""
    filename: str = ""
    dest_dir: str = ""


class PatchDownload(BaseModel):
    priority: Annotated[int, Field(ge=-1000, le=1000)] | None = None
    speed_limit: Rate | None = None
    filename: Text | None = None


class RefreshUrl(BaseModel):
    url: AnyLink
    headers: Headers = {}


class Probe(BaseModel):
    url: AnyLink
    headers: Headers = {}


class DownloadOut(BaseModel):
    """A download as clients see it. Stored headers never leave the daemon."""

    id: str
    url: str
    final_url: str
    page_url: str
    filename: str
    dest_dir: str
    category_id: str | None
    engine: EngineName
    engine_ref: str
    status: Status
    total_bytes: int
    done_bytes: int
    speed: int
    eta: int
    connections: int
    priority: int
    speed_limit: int
    format_id: str
    media_json: str
    etag: str
    last_modified: str
    resumable: bool
    retries: int
    checksum_algo: str
    checksum_expected: str
    checksum_ok: bool | None
    checksum_source: str  # "server", the link of the file it was in, or "": the person.
    error: str
    warnings: dict[str, Any]
    swarm: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TokenIn(BaseModel):
    name: Annotated[Text, Field(min_length=1, max_length=60)]
    scope: TokenScope = TokenScope.READ

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a token needs a name")
        return value.strip()


class TokenOut(BaseModel):
    id: str
    name: str
    scope: TokenScope
    created_at: datetime
    last_used: datetime | None


class NewTokenOut(TokenOut):
    token: str


class ProbeOut(BaseModel):
    url: str
    filename: str
    total: int | None
    resumable: bool
    extractor: str
    formats: list[dict[str, Any]]
    entries: list[dict[str, Any]]
    subtitles: list[str]
    duration: float | None
    thumbnail: str
    engine: EngineName


class CaptureUpdate(BaseModel):
    enabled: bool
    system_proxy: bool = False


class CaInstall(BaseModel):
    system: bool = True


class MediaReport(BaseModel):
    kind: str  # manifest or page
    page_url: str
    url: str
    drm: bool = False
    extractor: str = ""


class BypassReport(BaseModel):
    host: str = Field(max_length=253)
    reason: Literal["tls", "untrusted"] = "tls"


class CheckOut(BaseModel):
    name: str
    status: CheckStatus
    detail: str
    fix: str
    repair: str


class RepairedOut(BaseModel):
    repair: str
    ok: bool
    detail: str


class RepairOut(BaseModel):
    repaired: list[RepairedOut]
    checks: list[CheckOut]


class ScheduleIn(BaseModel):
    name: str
    cron: str  # Five crontab fields, or six with seconds first.
    action: ScheduleAction
    params: dict[str, Any] = {}  # speed_limit: {"limit": B/s}; command: {"command": [argv]}.
    post_action: PostAction = PostAction.NONE
    enabled: bool = True

    def row(self, key: str | None = None) -> Schedule:
        values: dict[str, Any] = {
            "name": self.name,
            "cron": self.cron,
            "action": self.action.value,
            "params_json": json.dumps(self.params),
            "post_action": self.post_action.value,
            "enabled": self.enabled,
        }
        return Schedule(**values) if key is None else Schedule(id=key, **values)


class ScheduleOut(BaseModel):
    id: str
    name: str
    cron: str
    action: ScheduleAction
    params: dict[str, Any]
    post_action: PostAction
    enabled: bool
    next_run: str | None  # ISO 8601 in local time, or None when disabled.


class QueueOut(BaseModel):
    running: bool
    waiting: bool  # For the timetable or the battery, even while it runs. GET /power says why.
    post_action: PostAction  # The one armed or counting down, else none.
    post_action_armed: bool  # A start_queue schedule's post action waits for the queue.
    post_action_pending: bool  # It is counting down and can still be cancelled.


class BuiltinHost(BaseModel):
    host: str
    enabled: bool
    locked: bool  # Never captured: the CA itself cannot sign for it.


class TemporaryHost(BaseModel):
    host: str
    until: float  # Unix seconds.


class PassthroughOut(BaseModel):
    builtin: list[BuiltinHost]
    config: list[str]  # From config.toml; read-only here.
    user: list[str]
    temporary: list[TemporaryHost]


class PassthroughIn(BaseModel):
    user: list[Annotated[str, Field(max_length=2048)]] = Field(max_length=1000)
    off: list[Annotated[str, Field(max_length=253)]] = Field(default=[], max_length=100)


class CaptureOut(BaseModel):
    health: Health
    problem: Problem  # Why it is degraded or dead.
    enabled: bool
    # off, starting, running, or failed.
    state: str
    error: str
    port: int
    system_proxy: bool
    ca: dict[str, Any] | None


class CredentialIn(BaseModel):
    username: str = Field(min_length=1, max_length=512)
    password: str = Field(max_length=4096)


class CredentialOut(BaseModel):
    """A stored login, without its password: that never leaves the daemon."""

    host: str
    username: str


class GuestOut(BaseModel):
    id: str
    key: str  # Its connection in GET /sources, while it is connected.
    name: str
    address: str
    connected: bool
    quota: int
    used: int


class GuestsOut(BaseModel):
    open: bool
    problem: str
    urls: list[str]  # With the code, for the QR code or by hand. Empty: no invitation is open.
    qr: list[str]
    expires_at: float | None
    quota: int
    guests: list[GuestOut]


class GuestsIn(BaseModel):
    """What each guest who comes by this invitation may bring, in bytes."""

    quota: int = Field(default=DEFAULT_QUOTA, ge=1024 * 1024, le=1 << 50)


class SourceRule(BaseModel):
    """null means as Sayl thinks best. See Rule in daemon/swarm/source.py."""

    enabled: bool | None = None
    metered: bool | None = None
    priority: int = 5
    cap: int = 0
    quota: int = 0
    period: str = "month"
    max_share: float = 0.5


class PhoneSourceOut(BaseModel):
    battery: int | None  # Percent.
    charging: bool
    hot: bool
    network: str  # Such as 4G; "" when the phone does not say.
    left: int | None  # Bytes the phone still allows. null: it sets no limit.


class SourceOut(BaseModel):
    key: str
    name: str
    kind: str
    state: str
    metered: bool
    enabled: bool
    primary: bool
    shares_line_with: str
    speed: int
    latency_ms: int
    bytes: int
    used: int
    rule: SourceRule
    phone: PhoneSourceOut | None = None


class SourcesOut(BaseModel):
    mode: str
    echo_url: str
    mirrors: bool  # Fetch from the mirrors a site names, too?
    active: bool  # Would an ordinary download use several sources now?
    reason: str  # If not, why.
    speed: int
    sources: list[SourceOut]


class SourcesIn(BaseModel):
    """What to change. A rule may name only some fields; the others stay."""

    mode: str | None = None
    echo_url: str | None = None
    mirrors: bool | None = None
    rules: dict[str, dict[str, Any]] = {}


class PhoneOut(BaseModel):
    id: str
    name: str
    auto_start: bool  # Its links start at once, instead of waiting for someone here.
    connected: bool
    paired_at: datetime
    last_seen: datetime | None


class PhoneLinkOut(BaseModel):
    id: str
    url: str
    phone: str
    created_at: datetime


class PhonesOut(BaseModel):
    port: int
    addresses: list[str]  # Where phones can reach Sayl now. Empty: it does not listen.
    problem: str  # "", port (in use), or no_network.
    announced: bool  # On the local network, through Avahi.
    pairing_until: float | None  # Unix seconds, while a phone may pair.
    phones: list[PhoneOut]
    links: list[PhoneLinkOut]  # Sent by a phone, waiting for someone here.


class PairingOut(BaseModel):
    """Whoever sees this can pair until it expires. Never logged or stored."""

    uri: str
    qr: list[str]  # Rows of 0 and 1, without the quiet zone.
    expires_at: float


class PhoneIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    auto_start: bool | None = None


class PhoneLinksIn(BaseModel):
    ids: list[Annotated[str, Field(max_length=64)]] = Field(max_length=1000)


class PhoneLinksOut(BaseModel):
    added: int


class PowerState(BaseModel):
    hold: str  # cut, power_out, low_battery, battery, window, connection, or "" to run.
    until: float | None  # Unix seconds. null: it depends on the power, not on the clock.
    anyway: bool  # The person chose to download all the same, until this hold is over.
    window: str  # The id of the download window that counts now, or "".
    speed_limit: int | None  # Of that window. null: the usual limit.
    next_cut: float | None
    on_battery: bool | None  # null: this computer cannot tell.
    battery_percent: int | None


class PowerProvider(BaseModel):
    name: str
    error: str
    valid_until: float | None
    cuts: int


class PowerCut(BaseModel):
    start: float
    end: float
    name: str
    provider: str  # The program it came from. "" for the person's own.


class PowerOut(BaseModel):
    state: PowerState
    timetable: Timetable
    providers: list[PowerProvider]
    upcoming: list[PowerCut]  # This week's.


class PowerImport(BaseModel):
    text: str = Field(max_length=POWER_FILE_BYTES)  # An .ics calendar, or Sayl's JSON.
    replace: bool = False


class PowerImportOut(BaseModel):
    added: int
    skipped: int  # Whole-day events, ones that are over, and ones already there.


class PowerAnyway(BaseModel):
    on: bool


class AfterWork(BaseModel):
    id: str
    stage: Literal["looking", "verifying", "moving", "unpacking"]


class AfterOut(BaseModel):
    options: AfterOptions
    formats: list[str]  # Endings that Sayl unpacks here, such as .zip.
    needs: dict[str, str]  # For the others: ending to what must be installed.
    now: AfterWork | None
    waiting: int  # Downloads with work left, including that one.


class PreviewIn(BaseModel):
    rules: list[Rule] | None = Field(default=None, max_length=200)  # null: the saved ones.


class PreviewRow(BaseModel):
    id: str
    filename: str
    folder: str
    outcome: Outcome
    rule: str  # Its name, or its folder. "" when none fits.
    to: str
    slow: list[str]  # Rules whose name pattern took too long, and so were passed over.


class SortIn(BaseModel):
    ids: list[Annotated[str, Field(max_length=64)]] = Field(max_length=1000)


class JournalOut(BaseModel):
    id: int
    download_id: str
    action: Literal["move", "extract", "trash"]
    state: Literal["planned", "done", "undone", "failed"]
    source: str
    target: str
    rule: str
    error: str
    created_at: datetime


class UndoOut(BaseModel):
    undone: list[int]  # The entry, after those that came later for the same download.


class SettingsImportOut(BaseModel):
    settings: int
    categories: int
    schedules: int
    switched_off: int  # Schedules that run a command arrive switched off.


class HistorySave(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class HistoryImportOut(BaseModel):
    added: int
    skipped: int


class DayBytes(BaseModel):
    day: str
    bytes: int


class HostBytes(BaseModel):
    host: str
    bytes: int


class CategoryBytes(BaseModel):
    category: str
    bytes: int


class StatsOut(BaseModel):
    by_status: dict[str, int]
    completed: int
    completed_bytes: int
    per_day: list[DayBytes]
    top_hosts: list[HostBytes]
    by_category: list[CategoryBytes]
    average_speed: int


class YtDlpOut(BaseModel):
    active: str
    bundled: str
    staged: str  # The version staged for sayld's next start; may equal active.
    restart_pending: bool
    checked_at: str  # ISO 8601 UTC of the last check by this sayld, or "".
    error: str


class InfoOut(BaseModel):
    version: str
    default_dir: str
    max_concurrent: int
    max_retries: int
    # off, unavailable, or the watcher in use: wayland, xwayland_poll, x11, or poll.
    clipboard: str
    ytdlp: YtDlpOut | None = None


@dataclass
class Services:
    store: Store
    vault: Vault
    queue: QueueManager
    bus: EventBus
    config: Config
    engines: dict[EngineName, Engine]
    token: str
    default_dir: str
    usual_dir: str  # The same while Settings names no other.
    clipboard: ClipboardService | None = None
    capture: CaptureManager | None = None
    scheduler: Scheduler | None = None
    grabber: Grabber | None = None
    outbound: OutboundProxy | None = None
    sources: SourceManager | None = None
    updater: Updater | None = None
    phones: PhoneService | None = None
    guests: GuestService | None = None
    power: PowerService | None = None
    after: AfterService | None = None
    tokens: ApiTokens | None = None


SETTINGS = {
    **settings_file.KEYS,
    "clear_host_policy": settings_file.flag,
    "download_dir": settings_file.folder,  # Not in a settings file: it belongs to one machine.
}


def apply_preferences(services: Services, settings: dict[str, Any]) -> None:
    """What the person chose in Settings, else what config.toml says."""
    config, queue = services.config, services.queue
    queue.max_concurrent = settings.get("max_concurrent", config.max_concurrent)
    queue.max_retries = settings.get("max_retries", config.max_retries)
    chosen = settings.get("download_dir", "")
    folder = str(Path(chosen).expanduser()) if chosen else services.usual_dir
    services.default_dir = queue.default_dir = folder
    if services.after is not None:
        services.after.default_dir = folder
    queue.poke()  # More may run now.


def checksum_fields(value: str) -> dict[str, str]:
    if not value:
        return {}
    algo, digest = checksum.parse(value)
    return {"checksum_algo": algo, "checksum_expected": digest}


async def create_download(services: Services, body: AddDownload) -> Download:
    """Queue a download, as `POST /downloads` and the clipboard notification both do."""
    headers = dict(body.headers)
    known = await run(services.store.all, Category)
    name = sanitize(body.filename) if body.filename else filename_from_response(body.url, {})
    category = categories.by_id(known, body.category) or (
        None if body.category else categories.match(known, name)
    )
    if body.cookies:
        headers["Cookie"] = body.cookies
    if body.referer:
        headers["Referer"] = body.referer
    if body.cookies_from_browser and not body.url.startswith("magnet:"):
        imported = await cookies.cookie_header(body.cookies_from_browser, body.url)
        if imported:
            headers["Cookie"] = cookies.merge(headers.get("Cookie", ""), imported)
    row = Download(
        url=body.url,
        page_url=body.page_url,
        filename=sanitize(body.filename) if body.filename else "",
        dest_dir=categories.folder(category, body.dest_dir, services.default_dir),
        category_id=category.id if category else body.category,
        format_id=body.format_id,
        speed_limit=body.speed_limit,
        media_json=body.model_dump_json(
            include={
                "audio_only",
                "subtitles",
                "playlist_items",
                "cookies_file",
                "cookies_from_browser",
            }
        ),
        headers_enc=services.vault.seal(headers),
        swarm_json=json.dumps(
            {
                name: value
                for name, value in (
                    ("mode", body.swarm),
                    ("sources", body.sources),
                    ("quotas", body.source_quotas),
                    ("through", body.through),
                )
                if value
            }
        ),
        status=Status.PAUSED if body.start_paused else Status.QUEUED,
    )
    if body.checksum:
        row.checksum_algo, row.checksum_expected = checksum.parse(body.checksum)
    await run(services.store.add, row)
    services.bus.publish("download.added", id=row.id)
    services.queue.poke()
    return row


def public(row: Download) -> DownloadOut:
    """Everything a client may see. Stored headers never leave the daemon."""
    fields = row.model_dump(exclude={"headers_enc", "warnings_json", "swarm_json"})
    return DownloadOut(
        **fields, warnings=json.loads(row.warnings_json), swarm=json.loads(row.swarm_json)
    )


def create_app(services: Services) -> FastAPI:
    # No /docs or /openapi.json: they would answer without a token. See docs/openapi.json.
    app = FastAPI(title="sayld", version=VERSION, openapi_url=None)
    allowed = APP_ORIGINS | frozenset(services.config.dev_origins)
    # The webview runs on its own origin, so it needs CORS; the outer check runs first.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["authorization", "content-type"],
        max_age=600,
    )
    app.add_middleware(RejectWebOrigins, allowed=allowed)
    store, queue = services.store, services.queue

    def authorized(token: str) -> bool:
        return secrets.compare_digest(token.encode(), services.token.encode())

    def require_token(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if credentials is None or not authorized(credentials.credentials):
            if credentials and services.tokens and services.tokens.scope(credentials.credentials):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "this token opens only /v1")
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")

    auth = [Depends(require_token)]

    async def found(download_id: str) -> Download:
        row = await run(store.download, download_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown download")
        return row

    Found = Annotated[Download, Depends(found)]

    def changed(row: Download) -> DownloadOut:
        """Tell every client, so a pause from the CLI shows up in the desktop app."""
        services.bus.publish("download.updated", id=row.id, status=row.status)
        return public(row)

    @app.post("/downloads", dependencies=auth, status_code=201)
    async def add_download(body: AddDownload) -> DownloadOut:
        try:
            row = await create_download(services, body)
        except cookies.CookieError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        if body.phone_link and services.phones is not None:
            await services.phones.added(body.phone_link, row.id)
        return public(row)

    async def create_v1(body: api_v1.AddV1) -> Download:
        return await create_download(services, AddDownload(**body.model_dump()))

    app.include_router(api_v1.routes(services, VERSION, authorized, create_v1))

    def tokens() -> ApiTokens:
        if services.tokens is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no token store")
        return services.tokens

    def token_out(row: ApiToken) -> TokenOut:
        return TokenOut(**row.model_dump(exclude={"digest"}))

    @app.get("/tokens", dependencies=auth)
    async def list_tokens() -> list[TokenOut]:
        """Other programs that may use /v1."""
        return [token_out(row) for row in tokens().rows()]

    @app.post("/tokens", dependencies=auth, status_code=201)
    async def create_token(body: TokenIn) -> NewTokenOut:
        """This answer is the only place the token ever appears."""
        try:
            row, token = await tokens().create(body.name, body.scope)
        except TokenError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
        return NewTokenOut(**token_out(row).model_dump(), token=token)

    @app.delete("/tokens/{key}", dependencies=auth, status_code=204)
    async def revoke_token(key: str) -> None:
        if not await tokens().revoke(key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such token")

    @app.get("/browsers", dependencies=auth)
    async def list_browsers() -> list[str]:
        """Browsers with a profile here, for cookies_from_browser."""
        return await asyncio.to_thread(cookies.browsers, Path.home())

    @app.post("/downloads/attach", dependencies=auth, status_code=201)
    async def attach_download(body: AttachDownload) -> DownloadOut:
        """Register a captured response. The origin is not contacted."""
        lower = {name.lower(): value for name, value in body.response_headers.items()}
        length = lower.get("content-length", "")
        info = StreamInfo(
            method=body.method.upper(),
            total=int(length) if length.isdigit() else None,
            accept_ranges=lower.get("accept-ranges", "").lower() == "bytes",
            etag=lower.get("etag", ""),
            last_modified=lower.get("last-modified", ""),
            content_encoding=lower.get("content-encoding", ""),
        )
        filename = sanitize(body.filename) if body.filename else ""
        filename = filename or filename_from_response(body.url, lower)
        category = categories.match(
            await run(store.all, Category), filename, lower.get("content-type", "")
        )
        row = Download(
            url=body.url,
            final_url=body.url,
            page_url=body.page_url,
            filename=filename,
            dest_dir=categories.folder(category, body.dest_dir, services.default_dir),
            category_id=category.id if category else None,
            engine=EngineName.HYBRID,
            status=Status.PROBING,
            total_bytes=info.total or 0,
            etag=info.etag,
            last_modified=info.last_modified,
            resumable=may_resume(info),
            headers_enc=services.vault.seal(body.request_headers),
        )
        row.engine_ref = row.id
        await run(store.add, row)
        services.bus.publish("capture.detected", kind="download", id=row.id, filename=row.filename)
        services.bus.publish("download.added", id=row.id)
        return public(row)

    @app.put("/downloads/{download_id}/stream", dependencies=auth)
    async def put_stream(row: Found, request: Request) -> DownloadOut:
        """Hand over the response body from offset 0. It may be used once."""
        if row.engine is not EngineName.HYBRID or row.status is not Status.PROBING:
            raise HTTPException(status.HTTP_409_CONFLICT, "this download takes no stream")

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in request.stream():
                    if chunk:
                        yield chunk
            except ClientDisconnect as error:
                raise EngineError("the stream closed early") from error

        await queue.run_attached(row, body())
        return public(await found(row.id))

    @app.get("/downloads", dependencies=auth)
    async def list_downloads(state: Status | None = None) -> list[DownloadOut]:
        return [public(row) for row in await run(store.downloads, state)]

    @app.get("/downloads/{download_id}", dependencies=auth)
    async def get_download(row: Found) -> DownloadOut:
        return public(row)

    @app.patch("/downloads/{download_id}", dependencies=auth)
    async def patch_download(row: Found, body: PatchDownload) -> DownloadOut:
        if body.speed_limit is not None:
            await queue.set_speed_limit(row, body.speed_limit)
        fields: dict[str, Any] = {}
        if body.priority is not None:
            fields["priority"] = body.priority
        if body.filename is not None:
            fields["filename"] = sanitize(body.filename)
        await run(store.update, row.id, **fields)
        return changed(await found(row.id))

    @app.delete("/downloads/{download_id}", dependencies=auth, status_code=204)
    async def delete_download(row: Found) -> None:
        await queue.cancel(row)
        await run(store.delete_download, row.id)
        services.bus.publish("download.removed", id=row.id)

    async def act(row: Download, action: Callable[[Download], Awaitable[None]]) -> DownloadOut:
        try:
            await action(row)
        except EngineError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
        return changed(await found(row.id))

    @app.post("/downloads/{download_id}/pause", dependencies=auth)
    async def pause(row: Found) -> DownloadOut:
        return await act(row, queue.pause)

    @app.post("/downloads/{download_id}/resume", dependencies=auth)
    async def resume(row: Found) -> DownloadOut:
        return await act(row, queue.resume)

    @app.post("/batch", dependencies=auth, status_code=201)
    async def add_batch(body: BatchIn) -> BatchOut:
        """Queue every link, in order, once each, with the same options."""
        links = [url.strip() for url in body.urls]
        try:
            for pattern in body.patterns:
                links += batch.expand(pattern.strip()) if pattern.strip() else []
                if len(links) > batch.MAX_ITEMS:
                    raise ValueError(f"more than {batch.MAX_ITEMS} links")
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        unique = list(dict.fromkeys(link for link in links if link))
        if not unique:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "no links")
        if len(unique) > batch.MAX_ITEMS:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"more than {batch.MAX_ITEMS} links"
            )
        refused = [link for link in unique if not downloadable(link)]
        if refused:  # Before the first is added: all of them, or none.
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"not a download link: {refused[0][:200]}"
            )
        shared = body.model_dump(exclude={"urls", "patterns"})
        try:
            ids = [
                (await create_download(services, AddDownload(url=link, **shared))).id
                for link in unique
            ]
        except cookies.CookieError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        return BatchOut(ids=ids)

    def grabber() -> Grabber:
        if services.grabber is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no site grabber")
        return services.grabber

    def grab_out(grab: Grab) -> GrabOut:
        return GrabOut(
            id=grab.id,
            url=grab.options.url,
            status=grab.status,
            error=grab.error,
            pages=grab.pages,
            skipped_robots=grab.skipped_robots,
            files=[GrabFile(url=f.url, size=f.size, page=f.page) for f in grab.files],
        )

    @app.post("/grab-site", dependencies=auth, status_code=202)
    async def grab_site(body: GrabIn) -> GrabOut:
        """Start crawling one site for files. Poll GET /grab-site/{id}, then queue with /batch."""
        if urlsplit(body.url).scheme not in ("http", "https"):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "an http(s) link is needed")
        headers: dict[str, str] = {"Referer": body.referer} if body.referer else {}
        try:
            imported = (
                await cookies.cookie_header(body.cookies_from_browser, body.url)
                if body.cookies_from_browser
                else ""
            )
        except cookies.CookieError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        if body.cookies or imported:
            headers["Cookie"] = cookies.merge(body.cookies, imported)
        options = GrabOptions(
            url=body.url,
            depth=body.depth,
            extensions=tuple(e.strip().lower().lstrip(".") for e in body.extensions if e.strip()),
            min_size=max(0, body.min_size),
            max_size=max(0, body.max_size),
            max_pages=body.max_pages,
            headers=headers,
        )
        grab = grabber().start(options)
        if grab.task is not None:
            grab.task.add_done_callback(
                lambda _: services.bus.publish("grab.updated", id=grab.id, status=grab.status)
            )
        return grab_out(grab)

    @app.get("/grab-site/{grab_id}", dependencies=auth)
    async def grab_status(grab_id: str) -> GrabOut:
        grab = grabber().grabs.get(grab_id)
        if grab is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such grab")
        return grab_out(grab)

    @app.delete("/grab-site/{grab_id}", dependencies=auth, status_code=204)
    async def grab_cancel(grab_id: str) -> None:
        if not await grabber().cancel(grab_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such grab")

    @app.post("/downloads/{download_id}/verify", dependencies=auth)
    async def verify(row: Found, body: VerifyIn) -> VerifyOut:
        """Hash the finished file and compare. The result is stored as checksum_ok."""
        if row.status is not Status.COMPLETED:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "only a completed download can be verified"
            )
        try:
            fields = checksum_fields(body.checksum) or {
                "checksum_algo": row.checksum_algo,
                "checksum_expected": row.checksum_expected,
            }
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        if not fields["checksum_expected"]:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "no checksum to compare with"
            )
        if body.checksum:
            fields["checksum_source"] = ""
        await run(store.update, row.id, **fields)
        try:
            result = await queue.verify(row.id)
        except OSError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"cannot read the file: {error}"
            ) from error
        return VerifyOut(
            ok=result.ok,
            algo=fields["checksum_algo"],
            expected=fields["checksum_expected"],
            actual=result.actual,
        )

    @app.post("/downloads/{download_id}/refresh-url", dependencies=auth)
    async def refresh_url(row: Found, body: RefreshUrl) -> DownloadOut:
        await queue.refresh_url(row, body.url, body.headers)
        return changed(await found(row.id))

    @app.post("/probe", dependencies=auth)
    async def probe(body: Probe) -> ProbeOut:
        name = await run(route, body.url)
        try:
            result: ProbeResult = await services.engines[name].probe(body.url, body.headers)
        except EngineError as error:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
        return ProbeOut(**result.__dict__, engine=name)

    @app.get("/info", dependencies=auth)
    async def info() -> InfoOut:
        return InfoOut(
            version=VERSION,
            default_dir=services.default_dir,
            max_concurrent=queue.max_concurrent,
            max_retries=queue.max_retries,
            clipboard=services.clipboard.state if services.clipboard else "off",
            ytdlp=YtDlpOut(**services.updater.status().__dict__) if services.updater else None,
        )

    @app.post("/ytdlp/update", dependencies=auth)
    async def ytdlp_update() -> YtDlpOut:
        """Check PyPI now. New downloads use a newer yt-dlp at once; running ones keep theirs."""
        if services.updater is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "the yt-dlp updater is not running")
        return YtDlpOut(**(await services.updater.check()).__dict__)

    @app.get("/settings", dependencies=auth)
    async def get_settings() -> dict[str, Any]:
        return await run(store.settings)

    @app.put("/settings", dependencies=auth)
    async def put_settings(values: dict[str, Any]) -> dict[str, Any]:
        if values.keys() & {SWARM_SETTING, SWARM_USAGE}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "use PUT /sources")
        if POWER in values:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "use PUT /power")
        if values.keys() & {AFTER, AFTER_PENDING}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "use PUT /after")
        for key, value in values.items():
            if key not in SETTINGS:  # Such as whether capture is on, which needs consent.
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, f"{key} is not a setting"
                )
            try:
                values[key] = SETTINGS[key](value)
            except ValueError as error:
                detail = f"{key}: {error}"
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail) from error
        await run(store.put_settings, values)
        if "outbound_proxy" in values and services.outbound is not None:
            await services.outbound.apply(str(values["outbound_proxy"] or ""))
        if isinstance(values.get("speed_limit"), int):
            await queue.set_global_speed_limit(values["speed_limit"])
        if values.get("clear_host_policy"):
            await run(store.clear_host_policy)
        settings = await run(store.settings)
        apply_preferences(services, settings)
        if services.clipboard is not None:
            await services.clipboard.apply(settings)
        services.bus.publish("settings.updated", keys=sorted(values))
        return settings

    def capture() -> CaptureManager:
        if services.capture is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "capture is not available")
        return services.capture

    def diagnose() -> list[Check]:
        manager = capture()
        return [
            *run_checks(env=manager.env),
            *capture_checks(
                paths=manager.paths, config=manager.config, env=manager.env, proxy=manager.proxy
            ),
        ]

    @app.get("/diagnostics", dependencies=auth)
    async def diagnostics() -> list[CheckOut]:
        """The checks behind `sayl doctor`, as sayld sees them."""
        return [CheckOut(**asdict(check)) for check in await run(diagnose)]

    @app.post("/diagnostics/repair", dependencies=auth)
    async def diagnostics_repair() -> RepairOut:
        """Undo what Sayl left behind. Never installs a certificate and needs no privileges."""
        manager = capture()

        def work() -> RepairOut:
            done = repair(
                diagnose(),
                paths=manager.paths,
                config=manager.config,
                env=manager.env,
                proxy=manager.proxy,
            )
            return RepairOut(
                repaired=[RepairedOut(**asdict(item)) for item in done],
                checks=[CheckOut(**asdict(check)) for check in diagnose()],
            )

        async with manager.lock:  # Never against a capture switch in progress.
            return await run(work)

    @app.get("/capture", dependencies=auth)
    async def capture_status() -> CaptureOut:
        return CaptureOut(**await run(capture().status))

    @app.put("/capture", dependencies=auth)
    async def capture_update(body: CaptureUpdate) -> CaptureOut:
        """Start or stop sayl-capture, and point the system proxy at it if asked."""
        await capture().apply(enabled=body.enabled, system_proxy=body.system_proxy)
        return CaptureOut(**await run(capture().status))

    @app.post("/capture/ca", dependencies=auth)
    async def capture_install_ca(body: CaInstall) -> dict[str, Any]:
        """Create the CA if needed and trust it. The system store asks for a password."""
        return (await capture().install_ca(body.system)).as_dict()

    @app.post("/capture/uninstall", dependencies=auth)
    async def capture_uninstall() -> dict[str, Any]:
        """Restore the proxy settings, stop capturing, remove the CA from every store."""
        return (await capture().uninstall()).as_dict()

    @app.get("/capture/passthrough", dependencies=auth)
    async def capture_passthrough() -> PassthroughOut:
        """Every host capture leaves alone, and why."""
        return PassthroughOut(**await capture().passthrough())

    @app.put("/capture/passthrough", dependencies=auth)
    async def capture_set_passthrough(body: PassthroughIn) -> PassthroughOut:
        try:
            return PassthroughOut(**await capture().set_passthrough(body.user, body.off))
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error

    @app.delete("/capture/passthrough/temporary/{host}", dependencies=auth, status_code=204)
    async def capture_forget_bypass(host: str) -> None:
        if not await capture().forget_bypass(host):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")

    @app.get("/capture/media", dependencies=auth)
    async def capture_media() -> list[dict[str, Any]]:
        return capture().media_list()

    @app.post("/capture/media", dependencies=auth, status_code=204)
    async def capture_report_media(body: MediaReport) -> None:
        capture().report_media(body.model_dump())

    @app.get("/capture/pac/{value}.pac", include_in_schema=False)
    async def capture_pac(value: str) -> PlainTextResponse:
        """The PAC file. Browsers send no token, so the secret in the path stands in for one."""
        manager = capture()
        if not secrets.compare_digest(value.encode(), manager.pac_secret.encode()):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        return PlainTextResponse(
            await manager.pac_script(),
            media_type="application/x-ns-proxy-autoconfig",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/capture/bypass", dependencies=auth, status_code=204)
    async def capture_bypass(body: BypassReport) -> None:
        await capture().add_bypass(body.host, body.reason)

    def crud(path: str, model: type[Category]) -> None:
        async def create(row: model) -> model:  # type: ignore[valid-type]
            await run(store.put, row)
            return row

        async def read_all() -> list[model]:  # type: ignore[valid-type]
            return await run(store.all, model)

        async def replace(key: str, row: model) -> model:  # type: ignore[valid-type]
            row.id = key  # type: ignore[attr-defined]
            await run(store.put, row)
            return row

        async def remove(key: str) -> None:
            if not await run(store.remove, model, key):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")

        app.post(path, dependencies=auth, status_code=201, operation_id=f"create{path}")(create)
        app.get(path, dependencies=auth, operation_id=f"list{path}")(read_all)
        app.put(path + "/{key}", dependencies=auth, operation_id=f"replace{path}")(replace)
        app.delete(
            path + "/{key}", dependencies=auth, status_code=204, operation_id=f"delete{path}"
        )(remove)

    crud("/categories", Category)

    def scheduler() -> Scheduler:
        if services.scheduler is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no scheduler")
        return services.scheduler

    def schedule_out(row: Schedule) -> ScheduleOut:
        return ScheduleOut(
            id=row.id,
            name=row.name,
            cron=row.cron,
            action=ScheduleAction(row.action),
            params=json.loads(row.params_json),
            post_action=PostAction(row.post_action),
            enabled=row.enabled,
            next_run=scheduler().next_run(row.id),
        )

    async def save_schedule(row: Schedule) -> ScheduleOut:
        try:
            validate(row)
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        await run(store.put, row)
        await scheduler().reload()
        services.bus.publish("schedules.updated", id=row.id)
        return schedule_out(row)

    @app.get("/schedules", dependencies=auth)
    async def list_schedules() -> list[ScheduleOut]:
        return [schedule_out(row) for row in await run(store.all, Schedule)]

    @app.post("/schedules", dependencies=auth, status_code=201)
    async def create_schedule(body: ScheduleIn) -> ScheduleOut:
        return await save_schedule(body.row())

    @app.put("/schedules/{key}", dependencies=auth)
    async def replace_schedule(key: str, body: ScheduleIn) -> ScheduleOut:
        if await run(store.get, Schedule, key) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        return await save_schedule(body.row(key))

    @app.delete("/schedules/{key}", dependencies=auth, status_code=204)
    async def delete_schedule(key: str) -> None:
        if not await run(store.remove, Schedule, key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        await scheduler().reload()
        services.bus.publish("schedules.updated", id=key)

    @app.post("/schedules/{key}/run", dependencies=auth, status_code=204)
    async def run_schedule(key: str) -> None:
        """Do what the schedule does now, post action included."""
        if await run(store.get, Schedule, key) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        await scheduler().fire(key)

    def queue_out() -> QueueOut:
        pending = scheduler().pending is not None
        armed = queue.post_action is not None
        return QueueOut(
            running=queue.running,
            waiting=queue.waiting,
            post_action=scheduler().armed if armed or pending else PostAction.NONE,
            post_action_armed=queue.post_action is not None,
            post_action_pending=pending,
        )

    @app.get("/queue", dependencies=auth)
    async def queue_state() -> QueueOut:
        return queue_out()

    @app.post("/queue/start", dependencies=auth)
    async def queue_start() -> QueueOut:
        await queue.start_queue()
        return queue_out()

    @app.post("/queue/stop", dependencies=auth)
    async def queue_stop() -> QueueOut:
        await queue.stop_queue()
        return queue_out()

    @app.post("/queue/post-action/cancel", dependencies=auth)
    async def cancel_post_action() -> QueueOut:
        """Cancel a shutdown, suspend, or command before it runs."""
        await scheduler().cancel_post_action()
        return queue_out()

    def credentials() -> Credentials:
        if queue.credentials is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no credential store")
        return queue.credentials

    @app.get("/credentials", dependencies=auth)
    async def list_credentials() -> list[CredentialOut]:
        return [CredentialOut(host=h, username=u) for h, u in credentials().hosts()]

    @app.put("/credentials/{host}", dependencies=auth)
    async def put_credential(host: str, body: CredentialIn) -> CredentialOut:
        """Store or replace the login for a host. The password can be set, never read."""
        try:
            key = await credentials().set(host, body.username, body.password)
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        return CredentialOut(host=key, username=body.username)

    @app.delete("/credentials/{host}", dependencies=auth, status_code=204)
    async def delete_credential(host: str) -> None:
        if not await credentials().remove(host):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")

    @app.get("/history/export", dependencies=auth)
    async def export_history() -> dict[str, Any]:
        """Every download, without headers, cookies, or credentials."""
        rows = await run(store.downloads)
        return history.export(rows, await run(store.all, Category))

    @app.post("/history/save", dependencies=auth, status_code=204)
    async def save_history(body: HistorySave) -> None:
        """Write the export to a file the user chose in a save dialog: an absolute .json path
        in an existing folder. The app's webview has no file access of its own."""
        document = history.export(await run(store.downloads), await run(store.all, Category))
        await save_json(body.path, document)

    async def save_json(path: str, document: dict[str, Any]) -> None:
        target = Path(path)
        if not target.is_absolute() or target.suffix.lower() != ".json":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "needs an absolute .json path"
            )
        text = json.dumps(document, indent=1, ensure_ascii=False) + "\n"
        try:
            await asyncio.to_thread(target.write_text, text)
        except OSError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error

    def source_manager() -> SourceManager:
        if services.sources is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "sources are not available")
        return services.sources

    @app.get("/sources", dependencies=auth)
    async def list_sources() -> SourcesOut:
        """The internet connections Sayl can use, and what each one does now."""
        return SourcesOut.model_validate(source_manager().describe())

    @app.put("/sources", dependencies=auth)
    async def put_sources(body: SourcesIn) -> SourcesOut:
        manager = source_manager()
        try:
            await manager.configure(body.model_dump(exclude_none=True, exclude_unset=True))
        except (ValueError, TypeError) as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        return SourcesOut.model_validate(manager.describe())

    @app.post("/sources/{key}/reset", dependencies=auth, status_code=204)
    async def reset_source(key: str) -> None:
        """Count this source's quota from zero again."""
        if not await source_manager().reset_usage(key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such source")

    def phones() -> PhoneService:
        if services.phones is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "phones are not available")
        return services.phones

    @app.get("/phones", dependencies=auth)
    async def list_phones() -> PhonesOut:
        """Paired phones, and the links they sent that wait for an answer."""
        return PhonesOut.model_validate(await phones().describe())

    @app.post("/phones/pairing", dependencies=auth)
    async def start_pairing() -> PairingOut:
        """Let one phone pair in the next five minutes. A new code replaces the old one."""
        try:
            return PairingOut.model_validate(await phones().start_pairing())
        except RuntimeError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @app.delete("/phones/pairing", dependencies=auth, status_code=204)
    async def stop_pairing() -> None:
        await phones().stop_pairing()

    @app.post("/phones/links/accept", dependencies=auth)
    async def accept_links(body: PhoneLinksIn) -> PhoneLinksOut:
        """Download these waiting links with the usual options."""
        return PhoneLinksOut(added=await phones().accept(body.ids))

    @app.delete("/phones/links/{link_id}", dependencies=auth, status_code=204)
    async def dismiss_link(link_id: str) -> None:
        if not await phones().dismiss(link_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such link")

    @app.patch("/phones/{key}", dependencies=auth)
    async def change_phone(key: str, body: PhoneIn) -> PhonesOut:
        if not await phones().change(key, name=body.name, auto_start=body.auto_start):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such phone")
        return await list_phones()

    @app.delete("/phones/{key}", dependencies=auth, status_code=204)
    async def forget_phone(key: str) -> None:
        """Unpair. The phone is disconnected now and cannot come back without a new code."""
        if not await phones().forget(key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such phone")

    def guests() -> GuestService:
        if services.guests is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "guests are not available")
        return services.guests

    @app.get("/guests", dependencies=auth)
    async def list_guests() -> GuestsOut:
        """The invitation, and the people whose browsers help."""
        return GuestsOut.model_validate(guests().describe())

    @app.post("/guests", dependencies=auth)
    async def invite_guests(body: GuestsIn) -> GuestsOut:
        """Open guest mode for ten minutes, or longer while somebody helps. Replaces the code."""
        try:
            return GuestsOut.model_validate(await guests().start(body.quota))
        except RuntimeError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @app.delete("/guests", dependencies=auth, status_code=204)
    async def stop_guests() -> None:
        """Everybody out, and stop listening."""
        await guests().stop()

    @app.patch("/guests/{key}", dependencies=auth)
    async def change_guest(key: str, body: GuestsIn) -> GuestsOut:
        if not guests().change(key, body.quota):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such guest")
        return await list_guests()

    @app.delete("/guests/{key}", dependencies=auth, status_code=204)
    async def kick_guest(key: str) -> None:
        """Out now. The open code is void too, so they need a new one to come back."""
        if not await guests().kick(key):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such guest")

    def power() -> PowerService:
        if services.power is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no power schedule")
        return services.power

    @app.get("/power", dependencies=auth)
    async def get_power() -> PowerOut:
        """Download windows, power cuts, and whether downloads wait for one of them now."""
        return PowerOut.model_validate(power().describe())

    @app.put("/power", dependencies=auth)
    async def put_power(body: Timetable) -> PowerOut:
        """Replace the timetable. It counts at once."""
        await power().configure(body)
        return await get_power()

    @app.post("/power/import", dependencies=auth)
    async def import_cuts(body: PowerImport) -> PowerImportOut:
        """Add the cuts of a calendar or JSON file. A file with a mistake changes nothing."""
        try:
            added, skipped = await power().add_cuts(body.text, replace=body.replace)
        except FileError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        return PowerImportOut(added=added, skipped=skipped)

    @app.post("/power/anyway", dependencies=auth)
    async def download_anyway(body: PowerAnyway) -> PowerOut:
        """Do not wait this time. The next cut or window counts again."""
        await power().go_anyway(body.on)
        return await get_power()

    @app.put("/power/providers/{name}", dependencies=auth, status_code=204)
    async def put_provider(name: str, document: dict[str, Any]) -> None:
        """For other programs: the cuts one of them knows. See docs/POWER_SCHEDULE.md."""
        try:
            await power().put_provider(name, document)
        except FileError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error

    @app.delete("/power/providers/{name}", dependencies=auth, status_code=204)
    async def remove_provider(name: str) -> None:
        if not await power().remove_provider(name):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such program")

    def after() -> AfterService:
        if services.after is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no after-download work")
        return services.after

    @app.get("/after", dependencies=auth)
    async def get_after() -> AfterOut:
        """What happens to a finished download, and what is being done now."""
        service = after()
        needs = {ending: needed for ending in SUFFIXES if (needed := missing(ending))}
        now = service.stage
        return AfterOut(
            options=service.options,
            formats=[ending for ending in SUFFIXES if ending not in needs],
            needs=needs,
            now=AfterWork.model_validate({"id": now[0], "stage": now[1]}) if now else None,
            waiting=len(service.waiting),
        )

    @app.put("/after", dependencies=auth)
    async def put_after(body: AfterOptions) -> AfterOut:
        """Replace the options and the sorting rules. See docs/RULES.md."""
        await after().configure(body)
        return await get_after()

    @app.post("/after/preview", dependencies=auth)
    async def preview_rules(body: PreviewIn) -> list[PreviewRow]:
        """What these rules would do to the finished downloads. Changes nothing."""
        return [
            PreviewRow(
                id=item.row.id,
                filename=item.row.filename,
                folder=item.row.dest_dir,
                outcome=item.outcome,
                rule=(item.rule.name or item.rule.move_to) if item.rule else "",
                to=str(item.folder or ""),
                slow=list(item.slow),
            )
            for item in await after().preview(body.rules)
        ]

    @app.post("/after/sort", dependencies=auth, status_code=202)
    async def sort_now(body: SortIn) -> None:
        """Move these finished downloads by the saved rules."""
        after().sort(body.ids)

    @app.get("/after/journal", dependencies=auth)
    async def get_journal(
        download_id: str = "", limit: Annotated[int, Query(ge=1, le=1000)] = 200
    ) -> list[JournalOut]:
        """What was done to finished files, newest first."""
        rows = await run(store.journal, download_id, limit)
        return [JournalOut.model_validate(row.model_dump()) for row in rows]

    @app.post("/after/journal/{key}/undo", dependencies=auth)
    async def undo(key: int) -> UndoOut:
        """Take this back, and first what was done to the same download after it."""
        try:
            return UndoOut(undone=await after().undo(key))
        except AfterError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @app.post("/downloads/{download_id}/extract", dependencies=auth, status_code=202)
    async def extract_download(row: Found) -> None:
        """Unpack a finished archive beside it, whatever the options say."""
        try:
            await after().unpack(row)
        except AfterError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error

    @app.get("/settings/export", dependencies=auth)
    async def export_settings() -> dict[str, Any]:
        """Preferences, categories, and schedules, without logins or a proxy password."""
        return settings_file.export(
            await run(store.settings),
            await run(store.all, Category),
            await run(store.all, Schedule),
        )

    @app.post("/settings/save", dependencies=auth, status_code=204)
    async def save_settings(body: HistorySave) -> None:
        """Write the export to a file the user chose in a save dialog, as `/history/save` does."""
        await save_json(body.path, await export_settings())

    @app.post("/settings/import", dependencies=auth)
    async def import_settings(document: dict[str, Any]) -> SettingsImportOut:
        """Add and update, never delete. A file with any mistake changes nothing."""
        try:
            plan = settings_file.parse(
                document, await run(store.all, Category), await run(store.all, Schedule)
            )
        except settings_file.SettingsError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        for row in (*plan.categories, *plan.schedules):
            await run(store.put, row)
        if plan.schedules:
            await scheduler().reload()
            services.bus.publish("schedules.updated", id="")
        timetable = plan.settings.get(POWER)
        if timetable is not None and services.power is not None:
            await services.power.configure(Timetable.model_validate(timetable))
        options = plan.settings.get(AFTER)
        if options is not None and services.after is not None:
            await services.after.configure(AfterOptions.model_validate(options))
        others = {key: value for key, value in plan.settings.items() if key not in (POWER, AFTER)}
        if others:
            await put_settings(others)
        return SettingsImportOut(
            settings=len(plan.settings),
            categories=len(plan.categories),
            schedules=len(plan.schedules),
            switched_off=plan.switched_off,
        )

    @app.post("/history/import", dependencies=auth)
    async def import_history(document: dict[str, Any]) -> HistoryImportOut:
        """Add the downloads of an export. Nothing starts; existing ids are skipped."""
        try:
            rows = history.parse(document, await run(store.all, Category))
        except history.HistoryError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        added = await run(store.import_downloads, rows)
        if added:
            services.bus.publish("history.imported", added=added)
        return HistoryImportOut(added=added, skipped=len(rows) - added)

    @app.get("/stats", dependencies=auth)
    async def statistics() -> StatsOut:
        rows = await run(store.downloads)
        today = datetime.now(UTC).date()
        result = stats.compute(rows, await run(store.all, Category), today)
        return StatsOut.model_validate(result)

    @app.websocket("/ws")
    async def events(socket: WebSocket) -> None:
        """Authenticate with the Authorization header or subprotocol `bearer.<token>`."""
        header = socket.headers.get("authorization", "").removeprefix("Bearer ")
        offered = next(
            (p for p in socket.scope.get("subprotocols", []) if p.startswith("bearer.")), ""
        )
        if not authorized(header or offered.removeprefix("bearer.")):
            await socket.close(status.WS_1008_POLICY_VIOLATION)
            return
        await socket.accept(subprotocol=offered or None)
        queue_ = services.bus.subscribe()
        window = "origin" in socket.headers  # Sent by the app's webview, not by `sayl watch`.
        services.bus.windows += window
        receiver = asyncio.create_task(socket.receive())
        try:
            while True:
                getter = asyncio.create_task(queue_.get())
                done, _ = await asyncio.wait(
                    {getter, receiver}, return_when=asyncio.FIRST_COMPLETED
                )
                if receiver in done:
                    getter.cancel()
                    return
                await socket.send_json(getter.result())
        except WebSocketDisconnect:
            return
        finally:
            receiver.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await receiver
            services.bus.windows -= window
            services.bus.unsubscribe(queue_)

    return app
