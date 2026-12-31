"""Types for what comes in over the API: checked once, here, whoever sends it."""

from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field

from daemon.engines.aria2 import local_torrent

MAX_LINK = 16 * 1024
WEB = ("http", "https")
REMOTE = (*WEB, "ftp", "sftp")


def _plain(text: str) -> str:
    if any(ord(letter) < 32 or ord(letter) == 127 for letter in text):
        raise ValueError("control characters are not allowed")
    return text


def _split(text: str) -> tuple[str, str]:
    parts = urlsplit(text)
    _ = parts.port  # Raises for nonsense.
    return parts.scheme.lower(), parts.hostname or ""


def web_link(text: str) -> str:
    scheme, host = _split(_plain(text.strip()))
    if scheme not in WEB or not host:
        raise ValueError("this is not an http or https link")
    return text.strip()


def remote_link(text: str) -> str:
    """Something to download from elsewhere."""
    text = _plain(text.strip())
    if text.lower().startswith("magnet:?"):
        return text
    scheme, host = _split(text)
    if scheme not in REMOTE or not host:
        raise ValueError("this is not a link Sayl can download")
    return text


def any_link(text: str) -> str:
    """The same, or a .torrent file on this computer."""
    text = _plain(text.strip())
    return text if local_torrent(text) is not None else remote_link(text)


def _headers(value: dict[str, str]) -> dict[str, str]:
    for name, text in value.items():
        if not name or _plain(name) != name.strip() or ":" in name:
            raise ValueError("a header has no valid name")
        _plain(text.replace("\t", " "))
    return value


WebLink = Annotated[str, Field(max_length=MAX_LINK), AfterValidator(web_link)]
RemoteLink = Annotated[str, Field(max_length=MAX_LINK), AfterValidator(remote_link)]
AnyLink = Annotated[str, Field(max_length=MAX_LINK), AfterValidator(any_link)]
HeaderText = Annotated[str, Field(max_length=64 * 1024), AfterValidator(_plain)]
Headers = Annotated[dict[str, str], Field(max_length=100), AfterValidator(_headers)]
Text = Annotated[str, Field(max_length=4096), AfterValidator(_plain)]
Rate = Annotated[int, Field(ge=0, le=1 << 50)]  # B/s. 0: no limit.
