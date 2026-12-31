"""What a guest's page says. See "Guest mode" in docs/DESIGN.md. Guests are strangers: everything
is checked, and an error never repeats what they sent."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError


class GuestError(Exception):
    """The page broke the protocol. The connection ends."""


class _Message(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class Look(_Message):
    """Is this code good? Nothing starts before the person agrees."""

    type: Literal["look"]
    code: str = Field(min_length=1, max_length=64)


class Join(_Message):
    type: Literal["join"]
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(max_length=100)


class Back(_Message):
    """After a reload or a break in the Wi-Fi."""

    type: Literal["back"]
    session: str = Field(min_length=1, max_length=64)


class Reply(_Message):
    type: Literal["reply"]
    id: int = Field(ge=1)
    status: int = Field(ge=100, le=599)


class End(_Message):
    type: Literal["end"]
    id: int = Field(ge=1)


class Failed(_Message):
    type: Literal["failed"]
    id: int = Field(ge=1)


class Ping(_Message):
    type: Literal["ping"]


type Incoming = Look | Join | Back | Reply | End | Failed | Ping
_ADAPTER: TypeAdapter[Incoming] = TypeAdapter(
    Annotated[Look | Join | Back | Reply | End | Failed | Ping, Field(discriminator="type")]
)


def parse(text: str) -> Incoming:
    try:
        return _ADAPTER.validate_json(text)
    except ValidationError:
        raise GuestError("not a message") from None


def message(kind: str, **values: Any) -> dict[str, Any]:
    return {"type": kind, **values}
