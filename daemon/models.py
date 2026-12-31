"""Database models. See "Data model" in docs/SPEC.md. Change them through Alembic only."""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid4().hex


class Status(StrEnum):
    QUEUED = "queued"
    PROBING = "probing"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    NEEDS_REFRESH = "needs_refresh"


class EngineName(StrEnum):
    ARIA2 = "aria2"
    YTDLP = "ytdlp"
    HYBRID = "hybrid"
    SWARM = "swarm"


class SegmentSource(StrEnum):
    STREAM = "stream"
    RANGE = "range"
    GUEST = "guest"  # From a stranger: not proven until the whole file matches its hash.


class SegmentStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    DONE = "done"


class PolicyReason(StrEnum):
    AUTH = "auth"
    GONE = "gone"
    VALIDATOR_CHANGED = "validator_changed"
    NOT_206 = "not_206"


class Category(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    name: str = Field(unique=True)
    extensions: str = ""
    mime_prefixes: str = ""
    dest_dir: str = ""
    icon: str = ""


class Download(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    url: str
    final_url: str = ""
    page_url: str = ""
    filename: str = ""
    dest_dir: str = ""
    category_id: str | None = Field(default=None, foreign_key="category.id")
    engine: EngineName = EngineName.ARIA2
    engine_ref: str = ""
    status: Status = Field(default=Status.QUEUED, index=True)
    total_bytes: int = 0
    done_bytes: int = 0
    speed: int = 0
    eta: int = 0
    connections: int = 0
    priority: int = 0
    speed_limit: int = 0
    format_id: str = ""
    media_json: str = "{}"
    etag: str = ""
    last_modified: str = ""
    resumable: bool = False
    retries: int = 0
    headers_enc: bytes = b""
    checksum_algo: str = ""
    checksum_expected: str = ""
    checksum_ok: bool | None = None
    checksum_source: str = ""  # "server", or the link of the file it was in. "": the person.
    error: str = ""
    warnings_json: str = "{}"
    swarm_json: str = "{}"  # What was asked for, bytes by source, or why there is only one.
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Segment(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    download_id: str = Field(foreign_key="download.id", index=True)
    start: int
    end: int
    done_bytes: int = 0
    source: SegmentSource = SegmentSource.RANGE
    status: SegmentStatus = SegmentStatus.PENDING


class HostPolicy(SQLModel, table=True):
    host: str = Field(primary_key=True)
    accelerate: bool = False
    reason: PolicyReason
    updated_at: datetime = Field(default_factory=utcnow)


class Credential(SQLModel, table=True):
    host: str = Field(primary_key=True)  # Lowercase host name, no port.
    username: str
    secret_enc: bytes  # The password, sealed by the Vault. Never returned or logged.
    updated_at: datetime = Field(default_factory=utcnow)


class ScheduleAction(StrEnum):
    START_QUEUE = "start_queue"
    STOP_QUEUE = "stop_queue"
    SPEED_LIMIT = "speed_limit"


class PostAction(StrEnum):
    NONE = "none"
    SHUTDOWN = "shutdown"
    SUSPEND = "suspend"
    COMMAND = "command"


class Schedule(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    name: str
    cron: str  # Five crontab fields, or six with seconds first.
    action: str  # A ScheduleAction.
    params_json: str = "{}"  # speed_limit: {"limit": B/s}; command: {"command": [argv...]}.
    post_action: str = "none"  # A PostAction, run once the queue a start_queue began is empty.
    enabled: bool = True


class Phone(SQLModel, table=True):
    """A paired phone. Its key is the only thing that lets it in."""

    id: str = Field(primary_key=True)  # The fingerprint of its key: phone/identity.py.
    name: str
    certificate: bytes  # DER.
    auto_start: bool = False  # Its links start at once, instead of asking on the desktop.
    paired_at: datetime = Field(default_factory=utcnow)
    last_seen: datetime | None = None


class PhoneLinkStatus(StrEnum):
    WAITING = "waiting"  # For someone at the desktop.
    ADDED = "added"
    DISMISSED = "dismissed"


class PhoneLink(SQLModel, table=True):
    """A link a phone sent, remembered so that sending it again changes nothing."""

    __table_args__ = (UniqueConstraint("phone_id", "ref"),)

    id: str = Field(default_factory=new_id, primary_key=True)
    phone_id: str = Field(foreign_key="phone.id", index=True)
    ref: str  # The phone's own id for it.
    url: str
    status: PhoneLinkStatus = PhoneLinkStatus.WAITING
    download_id: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class JournalAction(StrEnum):
    MOVE = "move"
    EXTRACT = "extract"
    TRASH = "trash"


class JournalState(StrEnum):
    PLANNED = "planned"  # Written before the files are touched, so a crash is noticed.
    DONE = "done"
    UNDONE = "undone"
    FAILED = "failed"


class JournalEntry(SQLModel, table=True):
    """One thing Sayl did to a finished file, with what it takes to undo it."""

    id: int | None = Field(default=None, primary_key=True)  # In the order they happened.
    download_id: str = Field(index=True)  # Not a foreign key: Undo outlives the list entry.
    action: str  # A JournalAction.
    state: str = "planned"  # A JournalState.
    source: str
    target: str = ""  # Where it went: a file, an unpacked folder, or a place in the trash.
    rule: str = ""  # The name of the sorting rule.
    error: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class ApiToken(SQLModel, table=True):
    """Lets another program use /v1. See daemon/tokens.py."""

    id: str = Field(default_factory=new_id, primary_key=True)
    name: str = Field(unique=True)
    scope: str  # A tokens.Scope.
    digest: str  # SHA-256 of the token. The token itself is stored nowhere.
    created_at: datetime = Field(default_factory=utcnow)
    last_used: datetime | None = None


class Setting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value_json: str = "null"
