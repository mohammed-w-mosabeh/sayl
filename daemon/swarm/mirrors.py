"""Reads where else a file can be had: metalink files and Link headers (RFC 5854, RFC 6249).

Both come from the internet, so nothing here is believed: sizes and counts are limited, XML with
a DTD is refused, and a mirror may not point into the person's own network. What a mirror then
serves is still a stranger's, and has to match a hash.
"""

import ipaddress
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree

from daemon import checksum

MAX_METALINK = 2 * 1024 * 1024
MAX_MIRRORS = 100
MAX_PIECES = 100_000
LAST = 999_999  # The lowest priority there is, in both formats.
V4 = "{urn:ietf:params:xml:ns:metalink}"
V3 = "{http://www.metalinker.org/}"
STRONGEST = ("sha512", "sha384", "sha256")  # Weaker ones do not prove a stranger's bytes.
_LINK = re.compile(
    r"<([^<>]*)>"
    r"((?:\s*;\s*[\w!#$&+.^`|~*-]+(?:\s*=\s*(?:\"[^\"]*\"|[^\s\",;]+))?)*)"
)
_PARAM = re.compile(r";\s*([\w!#$&+.^`|~*-]+)(?:\s*=\s*(?:\"([^\"]*)\"|([^\s\",;]+)))?")


# Files that projects put on mirrors. Asking about every other download would be a waste.
MIRRORED = re.compile(
    r"\.(iso|img|raw|qcow2|vdi|vmdk|ova|deb|rpm|apk|flatpak|snap|appimage|run|exe|msi|dmg|pkg|jar"
    r"|zip|7z|tgz|tbz2|txz|tzst|(tar|img|iso|raw|cpio)\.(gz|bz2|xz|zst))$",
    re.IGNORECASE,
)


def likely(url: str) -> bool:
    """Is this the kind of link that has mirrors?"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return not parts.query and bool(MIRRORED.search(unquote(parts.path)))


# Arch Linux names its mirrors in one list, the best first, and all have the same folders.
ARCH_LIST = "https://archlinux.org/mirrorlist/?protocol=https&use_mirror_status=on"
_ARCH_FILE = re.compile(
    r"/(iso/(?:latest|[\d.]{10})/archlinux-(?:bootstrap-)?[\d.]{10}-x86_64\.(?:iso|tar\.zst))$"
)
_ARCH_SERVER = re.compile(r"^#?\s*Server\s*=\s*(https://\S+/)\$repo/os/\$arch\s*$", re.MULTILINE)


class MetalinkError(ValueError):
    """This is not a metalink that can be used."""


@dataclass(frozen=True)
class Mirror:
    url: str
    priority: int = LAST  # 1 is the best.
    country: str = ""


@dataclass(frozen=True)
class Pieces:
    algo: str
    length: int
    hashes: tuple[str, ...]


@dataclass(frozen=True)
class Listing:
    """What is said about one file."""

    name: str = ""
    size: int = 0
    checksum: str = ""  # algo:hex, of the whole file.
    pieces: Pieces | None = None
    mirrors: tuple[Mirror, ...] = ()
    metalinks: tuple[str, ...] = field(default=())  # Files that say more.


def _private(host: str) -> bool:
    """A name or an address that only means something in the person's own network."""
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan")):
        return True
    try:
        return not ipaddress.ip_address(host.split("%")[0]).is_global
    except ValueError:
        return "." not in host


def allowed(url: str, origin: str) -> bool:
    """May this be a mirror of `origin`? Plain web links only, without a login. A site on the
    internet may not send Sayl into the person's own network."""
    try:
        parts, home = urlsplit(url), urlsplit(origin)
        host, own = parts.hostname or "", home.hostname or ""
        _ = parts.port  # Raises for nonsense.
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return False
    if any(ord(letter) <= 32 or ord(letter) == 127 for letter in url):
        return False
    return not _private(host) or _private(own)


def _chosen(found: Iterable[Mirror], origin: str) -> tuple[Mirror, ...]:
    """Usable ones, each once, the best first."""
    best: dict[str, Mirror] = {}
    for mirror in found:
        kept = best.get(mirror.url)
        if allowed(mirror.url, origin) and (kept is None or mirror.priority < kept.priority):
            best[mirror.url] = mirror
    return tuple(sorted(best.values(), key=lambda mirror: mirror.priority)[:MAX_MIRRORS])


def _priority(text: str) -> int:
    return min(max(int(text), 1), LAST) if text.isascii() and text.isdigit() else LAST


def from_headers(headers: Mapping[str, str], origin: str) -> Listing:
    """RFC 6249: rel=duplicate is a mirror, rel=describedby a metalink. Lowercase names."""
    mirrors, metalinks = [], []
    for target, rest in _LINK.findall(headers.get("link", "")[: 64 * 1024]):
        said: dict[str, str] = {}
        for name, quoted, plain in _PARAM.findall(rest):
            said.setdefault(name.lower(), quoted or plain)
        try:
            url = urljoin(origin, target.strip())
        except ValueError:
            continue
        kinds = said.get("rel", "").lower().split()
        if "duplicate" in kinds:
            mirrors.append(Mirror(url, _priority(said.get("pri", "")), said.get("geo", "").lower()))
            continue
        described = "describedby" in kinds and "metalink" in said.get("type", "").lower()
        if described and allowed(url, origin):
            metalinks.append(url)
    return Listing(
        checksum=checksum.from_headers(headers),
        mirrors=_chosen(mirrors, origin),
        metalinks=tuple(dict.fromkeys(metalinks))[:4],
    )


def project_list(url: str) -> tuple[str, str] | None:
    """The project's list of mirrors, and where this file is on each of them."""
    found = _ARCH_FILE.search(urlsplit(url).path)
    return (ARCH_LIST, found[1]) if found else None


def from_list(data: bytes, path: str, origin: str) -> tuple[Mirror, ...]:
    servers = _ARCH_SERVER.findall(data.decode(errors="replace"))
    found = [Mirror(server + path, rank) for rank, server in enumerate(servers, 1)]
    return _chosen(found, origin)


def _digest(algo: str, text: str | None) -> str:
    """As algo:hex, or "" for one that proves nothing."""
    try:
        name, value = checksum.parse(f"{algo}:{(text or '').strip()}")
    except ValueError:
        return ""
    return f"{name}:{value}" if name in STRONGEST else ""


def _strongest(found: Iterable[ElementTree.Element]) -> str:
    known = [_digest(item.get("type", ""), item.text) for item in found]
    return next((one for algo in STRONGEST for one in known if one.startswith(f"{algo}:")), "")


def _pieces(found: Iterable[ElementTree.Element], tag: str, size: int) -> Pieces | None:
    best: Pieces | None = None
    for group in found:
        length = group.get("length", "")
        parts = group.findall(tag)
        if not (length.isascii() and length.isdigit() and int(length) and size):
            continue
        count = -(-size // int(length))
        if len(parts) != count or count > MAX_PIECES:
            continue
        hashes = [_digest(group.get("type", ""), part.text) for part in parts]
        if not all(hashes):
            continue
        algo = hashes[0].partition(":")[0]
        if best is None or STRONGEST.index(algo) < STRONGEST.index(best.algo):
            plain = tuple(one.partition(":")[2] for one in hashes)
            best = Pieces(algo, int(length), plain)
    return best


def _size(text: str | None) -> int:
    text = (text or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) < 19 else 0


def _version4(entry: ElementTree.Element, origin: str) -> Listing:
    size = _size(entry.findtext(f"{V4}size"))
    mirrors = [
        Mirror(
            (link.text or "").strip(),
            _priority(link.get("priority", "")),
            link.get("location", "").lower(),
        )
        for link in entry.findall(f"{V4}url")
    ]
    return Listing(
        entry.get("name", ""),
        size,
        _strongest(entry.findall(f"{V4}hash")),
        _pieces(entry.findall(f"{V4}pieces"), f"{V4}hash", size),
        _chosen(mirrors, origin),
    )


def _version3(entry: ElementTree.Element, origin: str) -> Listing:
    size = _size(entry.findtext(f"{V3}size"))
    mirrors = []
    for link in entry.findall(f"{V3}resources/{V3}url"):
        if link.get("type", "http").lower() not in ("http", "https"):
            continue  # Such as the web address of a torrent.
        liked = link.get("preference", "")  # 100 is the best here.
        rank = 101 - min(int(liked), 100) if liked.isascii() and liked.isdigit() else LAST
        where = link.get("location", "").lower()
        mirrors.append(Mirror((link.text or "").strip(), rank, where))
    return Listing(
        entry.get("name", ""),
        size,
        _strongest(entry.findall(f"{V3}verification/{V3}hash")),
        _pieces(entry.findall(f"{V3}verification/{V3}pieces"), f"{V3}hash", size),
        _chosen(mirrors, origin),
    )


def parse(data: bytes, origin: str) -> list[Listing]:
    """The files in a metalink, version 4 (.meta4) or 3 (.metalink). `origin`: where it is from."""
    if len(data) > MAX_METALINK:
        raise MetalinkError("the metalink is too large")
    plain = data.replace(b"\0", b"")  # Also in UTF-16.
    if b"<!DOCTYPE" in plain or b"<!ENTITY" in plain:
        raise MetalinkError("the metalink has a DTD")  # Entities can grow without end.
    try:
        root = ElementTree.fromstring(data)  # noqa: S314 - no DTD, so no entities.
    except (ElementTree.ParseError, ValueError, LookupError) as error:
        raise MetalinkError("the metalink is damaged") from error
    if root.tag == f"{V4}metalink":
        found = [_version4(entry, origin) for entry in root.findall(f"{V4}file")]
    elif root.tag == f"{V3}metalink":
        found = [_version3(entry, origin) for entry in root.findall(f"{V3}files/{V3}file")]
    else:
        raise MetalinkError("this is not a metalink")
    return [replace(one, name=unquote(one.name).rsplit("/", 1)[-1]) for one in found]


def about(listings: Iterable[Listing], name: str, size: int) -> Listing | None:
    """The entry for one file: by its name, and never one of another size."""
    for one in listings:
        if one.name == name and (not one.size or not size or one.size == size):
            return one
    return None
