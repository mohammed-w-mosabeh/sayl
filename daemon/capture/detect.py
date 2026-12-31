"""What the capture proxy intercepts. Pure functions: no mitmproxy, easy to test.

See "Addon logic" in docs/SPEC.md. Decisions happen on response headers, never on bodies.
"""

import fnmatch
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

DEFAULT_THRESHOLD = 2 * 1024 * 1024

DOWNLOAD_EXTENSIONS = frozenset(
    {
        ".7z", ".aab", ".apk", ".appimage", ".bin", ".bz2", ".cab", ".deb", ".dmg", ".epub",
        ".exe", ".flatpak", ".gz", ".img", ".iso", ".jar", ".lz", ".lzma", ".msi", ".msix",
        ".pkg", ".rar", ".rpm", ".run", ".snap", ".tar", ".tbz2", ".tgz", ".torrent", ".txz",
        ".vhd", ".vmdk", ".xz", ".zip", ".zst",
    }
)  # fmt: skip
_NOT_BINARY = (
    "text/",
    "font/",
    "application/json",
    "application/javascript",
    "application/xml",
    "application/xhtml+xml",
    "application/x-javascript",
    "application/font",
    "application/x-font",
    "application/vnd.ms-fontobject",
)
_MANIFEST_EXTENSIONS = (".m3u8", ".mpd")
_MANIFEST_TYPES = frozenset(
    {"application/dash+xml", "application/vnd.apple.mpegurl", "application/x-mpegurl"}
)

# Never intercepted: mitmproxy reads the SNI from the ClientHello and splices the raw TCP stream
# to the real server, so the client sees the real certificate. Hosts include their subdomains.
# Deliberately small: every host here is a host Sayl cannot capture downloads from, so no code
# host, package registry or container registry belongs in it. More hosts are opt-in, through
# `capture_passthrough` in config.toml or the `capture_bypass` setting, or added for a while when
# a client rejects Sayl's CA.
API_BYPASS = ("anthropic.com", "claude.ai")  # The CA itself is constrained against these.
DEFAULT_BYPASS = (
    *API_BYPASS,
    # Sign-in and payment: nothing to capture, and nobody should decrypt them.
    "accounts.google.com",
    "login.microsoftonline.com",
    "login.live.com",
    "appleid.apple.com",
    "idmsa.apple.com",
    "paypal.com",
    "stripe.com",
    "*bank*",
    # Pinned: these clients refuse any CA but their own.
    "aus5.mozilla.org",
    "update.googleapis.com",
    "signal.org",
    "whatsapp.net",
)  # Loopback needs no entry: the PAC file sends it DIRECT and never reaches the proxy.


# Hosts a client refused our CA for, as {host: expiry in Unix seconds}, in sayld's settings.
AUTO_BYPASS = "capture_bypass_auto"
BYPASS_SECONDS = {
    "tls": 24 * 3600.0,  # One pinned site.
    "untrusted": 10 * 60.0,  # A program that does not have the CA at all refuses everything.
}
BYPASS_HOSTS = 500  # The most recent ones are kept.

# Built-in hosts the person switched off, and the longest list they can write.
BYPASS_OFF = "capture_bypass_off"
USER_BYPASS_LIMIT = 500
_LABEL = r"[a-z0-9_*]([a-z0-9_*-]{0,61}[a-z0-9_*])?"
_ENTRY = re.compile(rf"{_LABEL}(\.{_LABEL})*(/[^\s\"'<>\\]*)?")


def builtin_bypass(settings: Mapping[str, object]) -> tuple[str, ...]:
    """The built-in list without what the person switched off. The API hosts always stay."""
    value = settings.get(BYPASS_OFF)
    off = {str(item) for item in value} if isinstance(value, list) else set()
    return tuple(host for host in DEFAULT_BYPASS if host in API_BYPASS or host not in off)


def clean_bypass(entry: str) -> str:
    """One passthrough entry as stored: a host, a glob, or host/path. A pasted URL is accepted.

    Raises ValueError for anything else, and for a glob that would switch capture off entirely.
    """
    value = entry.strip().lower()
    if "://" in value:
        parts = urlsplit(value)
        value = (parts.hostname or "") + parts.path.rstrip("/")
    value = value.rstrip(".")
    if len(value) > 253 or not _ENTRY.fullmatch(value):
        raise ValueError(f"not a host name: {entry.strip()[:80]!r}")
    if not re.search(r"[a-z0-9]", value.split("/")[0]):
        raise ValueError(f"{value!r} would cover every site; turn capture off instead")
    return value


def active_bypass(settings: Mapping[str, object], now: float) -> dict[str, float]:
    """The temporary passthrough hosts that have not expired. Malformed entries are dropped."""
    value = settings.get(AUTO_BYPASS)
    if not isinstance(value, dict):
        return {}
    return {
        str(host): float(until)
        for host, until in value.items()
        if isinstance(until, int | float) and until > now
    }


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    fetch_mode: str | None
    fetch_dest: str | None = None
    accept: str = ""


def mime_of(headers: Mapping[str, str]) -> str:
    return headers.get("content-type", "").split(";")[0].strip().lower()


def is_interceptable(request: Request) -> bool:
    """Top-level navigations, or requests with no Sec-Fetch headers that ask for a page.

    Browsers omit Sec-Fetch headers on plain http://, where a navigation still asks for HTML.
    Anything else without them is browser-internal or non-browser traffic and is left alone.
    """
    if request.fetch_mode is None:
        return urlsplit(request.url).scheme == "http" and "text/html" in request.accept
    return request.fetch_mode == "navigate"


def content_length(headers: Mapping[str, str]) -> int | None:
    value = headers.get("content-length", "")
    return int(value) if value.isdigit() else None


def is_download(
    request: Request, headers: Mapping[str, str], threshold: int = DEFAULT_THRESHOLD
) -> bool:
    """Attachment, a known download extension, or a large binary body."""
    if headers.get("content-disposition", "").strip().lower().startswith("attachment"):
        return True
    suffix = PurePosixPath(unquote(urlsplit(request.url).path)).suffix.lower()
    if suffix in DOWNLOAD_EXTENSIONS:
        return True
    mime = mime_of(headers)
    if not mime or mime.startswith(_NOT_BINARY) or mime in _MANIFEST_TYPES:
        return False
    length = content_length(headers)
    return length is not None and length > threshold


def is_media_manifest(url: str, headers: Mapping[str, str]) -> bool:
    path = urlsplit(url).path.lower()
    return path.endswith(_MANIFEST_EXTENSIONS) or mime_of(headers) in _MANIFEST_TYPES


def is_media(headers: Mapping[str, str]) -> bool:
    mime = mime_of(headers)
    return mime.startswith(("video/", "audio/")) and mime != "video/mp2t"  # Not HLS segments.


def bypass_pattern(entry: str) -> str | None:
    """A mitmproxy `ignore_hosts` regex for one bypass entry, matched against `host:port`.

    Path-qualified entries (github.com/login) cannot be bypassed at the TLS layer, where only
    the host is known; they are checked per request by `bypassed` instead.
    """
    value = entry.strip().lower()
    if not value or "/" in value:
        return None
    if any(char in value for char in "*?["):
        body = fnmatch.translate(value).removeprefix("(?s:").removesuffix(r")\Z")
        return rf"^{body}(:\d+)?$"
    return rf"^(.+\.)?{re.escape(value)}(:\d+)?$"


def ignore_hosts(entries: Iterable[str]) -> list[str]:
    return [pattern for entry in entries if (pattern := bypass_pattern(entry))]


def bypassed(url: str, entries: Iterable[str]) -> bool:
    """For a request that was already decrypted: does any entry, including paths, cover it?"""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    target = f"{host}{parts.path}".lower()
    for entry in entries:
        value = entry.strip().lower()
        if not value:
            continue
        if "/" in value:
            prefix = value.rstrip("/")
            if target == prefix or target.startswith(prefix + "/"):
                return True
        elif (pattern := bypass_pattern(value)) and re.match(pattern, host):
            return True
    return False
