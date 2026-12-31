"""Every message a phone may send, and nothing else. See docs/PHONE_PROTOCOL.md.

A phone never names a file or a folder here: only links, and ids that Sayl gave it.
"""

import base64
import binascii
import ipaddress
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

PROTOCOL = 1
MAX_LINK = 4096
MAX_LINKS = 100
SCHEMES = frozenset({"http", "https", "magnet"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]


class MessageError(ValueError):
    """Not a message this side understands."""


def clean_name(value: str) -> str:
    """A phone's name as people see it: no control or direction characters."""
    return _CONTROL.sub("", value).strip()[:60] or "Phone"


def check_link(value: str) -> str:
    """The link, if Sayl takes it from a phone. Raises ValueError with a short reason.

    Not this computer's own services: a phone must not reach through Sayl what listens only here.
    """
    if len(value) > MAX_LINK:
        raise ValueError("too_long")
    if not value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("not_a_link")
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".").lower()
        _ = parts.port
    except ValueError as error:
        raise ValueError("not_a_link") from error
    scheme = parts.scheme.lower()
    if scheme not in SCHEMES:
        raise ValueError("scheme")
    if scheme == "magnet":
        if "xt=" not in parts.query:
            raise ValueError("not_a_link")
        return value
    if not host:
        raise ValueError("not_a_link")
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("this_computer")
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        # inet_aton spellings of an address, such as 2130706433, 0x7f.1 or 127.1.
        if re.fullmatch(r"(0x[0-9a-f]*|\d+)(\.(0x[0-9a-f]*|\d+))*", host):
            raise ValueError("not_a_link") from None
        return value
    mapped = getattr(address, "ipv4_mapped", None) or address
    if mapped.is_loopback or mapped.is_unspecified or mapped.is_link_local or mapped.is_multicast:
        raise ValueError("this_computer")
    return value


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class Hello(_Message):
    type: Literal["hello"]
    v: int = Field(ge=1, le=1000)
    app: str = Field(default="", max_length=40)
    name: str = Field(default="", max_length=200)


class Pair(_Message):
    type: Literal["pair"]
    v: int = Field(ge=1, le=1000)
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    certificate: str = Field(min_length=1, max_length=8192)  # DER, base64.

    @field_validator("certificate")
    @classmethod
    def _base64(cls, value: str) -> str:
        try:
            base64.b64decode(value, validate=True)
        except binascii.Error as error:
            raise ValueError("certificate must be base64") from error
        return value

    @property
    def der(self) -> bytes:
        return base64.b64decode(self.certificate)


class Link(_Message):
    id: Id  # Made by the phone, once. Sending it again never adds the link again.
    url: str = Field(min_length=1, max_length=2 * MAX_LINK)  # check_link gives the reason.


class Add(_Message):
    type: Literal["add"]
    links: list[Link] = Field(min_length=1, max_length=MAX_LINKS)


class Control(_Message):
    type: Literal["pause", "resume"]
    download: Id


class Ping(_Message):
    type: Literal["ping"]


class SourceStatus(_Message):
    """Whether the phone lends its mobile data now, and if not, why."""

    type: Literal["source"]
    state: Literal["ok", "off", "battery", "hot", "roaming", "saver", "no_network", "quota"]
    battery: int | None = Field(default=None, ge=0, le=100)
    charging: bool = False
    hot: bool = False
    network: str = Field(default="", pattern=r"^[A-Za-z0-9 .+-]{0,12}$")  # Such as 4G.
    left: int | None = Field(default=None, ge=0, le=1 << 50)  # Bytes. None: no limit there.


class Line(_Message):
    """The first message on a line the phone opened because the computer asked."""

    type: Literal["line"]
    v: int = Field(ge=1, le=1000)


type Incoming = Hello | Pair | Add | Control | Ping | SourceStatus | Line
_ADAPTER: TypeAdapter[Incoming] = TypeAdapter(
    Annotated[
        Hello | Pair | Add | Control | Ping | SourceStatus | Line, Field(discriminator="type")
    ]
)


# On a line, from the phone


class Reply(_Message):
    type: Literal["reply"]
    status: int = Field(ge=100, le=599)
    headers: dict[str, str] = Field(default={}, max_length=200)

    @field_validator("headers")
    @classmethod
    def _lower(cls, value: dict[str, str]) -> dict[str, str]:
        if any(len(name) > 200 or len(text) > 16384 for name, text in value.items()):
            raise ValueError("a header is too long")
        return {name.lower(): text for name, text in value.items()}


class End(_Message):
    type: Literal["end"]


class Failed(_Message):
    type: Literal["failed"]
    code: str = Field(pattern=r"^[a-z_]{1,32}$")


_LINE: TypeAdapter[Reply | End | Failed] = TypeAdapter(
    Annotated[Reply | End | Failed, Field(discriminator="type")]
)


def parse(data: bytes) -> Incoming:
    return _validated(_ADAPTER, data)


def parse_line(data: bytes) -> Reply | End | Failed:
    return _validated(_LINE, data)


def _validated[T](adapter: TypeAdapter[T], data: bytes) -> T:
    try:
        return adapter.validate_json(data)
    except ValidationError as error:
        # Only where, never what: the value may be a link or a pairing code.
        where = ".".join(str(part) for part in error.errors(include_input=False)[0]["loc"])
        raise MessageError(f"invalid message: {where or 'not an object'}") from None


def encode(kind: str, **values: object) -> bytes:
    return json.dumps({"type": kind, **values}, ensure_ascii=False).encode()
