"""Finds the checksum that a site publishes for a file: in the server's answer, or beside it.

Nothing here carries a cookie or a login, and a link that may work only once is never asked for
again. What is found proves that the file arrived as the site offers it. It is no proof against
someone who controls the site, who would change the checksum too.
"""

import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from daemon import checksum
from daemon.capture.hints import looks_single_use

log = logging.getLogger(__name__)

MIN_BYTES = 1024 * 1024  # Not worth five questions to the server below this.
MAX_LISTING = 2 * 1024 * 1024  # For a folder. Debian's lists are about 1 MB.
MAX_ONE = 64 * 1024  # For one file, with room for a signature around it.
TIMEOUT = 10.0
REMEMBER = 600.0  # Seconds that a folder's list, or its absence, is kept.
REMEMBER_MAX = 64
FOR_ONE = ((".sha256", "sha256"), (".sha512", "sha512"), (".md5", "md5"))
FOR_FOLDER = (("SHA256SUMS", "sha256"), ("SHA512SUMS", "sha512"), ("sha256sums.txt", "sha256"))
_LINE = re.compile(r"^\\?([0-9A-Fa-f]{32,128}) [ *](.+)$")  # sha256sum
_TAGGED = re.compile(r"^(MD5|SHA256|SHA512) ?\((.+)\) ?= ?([0-9A-Fa-f]{32,128})$")  # BSD


@dataclass(frozen=True)
class Found:
    value: str  # algo:hex
    source: str  # "server", or the link of the file it was in.


def read(text: str, name: str, algo: str, *, alone: bool) -> str:
    """The checksum of `name` in the text of a checksum file, as algo:hex, or "".

    `alone`: the file is about one download only, so a bare checksum is that download's.
    """
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith(("#", "-----"))]
    for line in lines:
        if plain := _LINE.match(line):
            digest, listed = plain[1], plain[2]
        elif tagged := _TAGGED.match(line):
            if tagged[1].lower() != algo:
                continue
            digest, listed = tagged[3], tagged[2]
        else:
            continue
        if listed.removeprefix("./") == name:
            return _checked(algo, digest)
    if alone and len(lines) == 1:
        return _checked(algo, lines[0])
    return ""


def _checked(algo: str, digest: str) -> str:
    try:
        checksum.parse(f"{algo}:{digest}")
    except ValueError:
        return ""
    return f"{algo}:{digest.lower()}"


def _safe(link: str, answer: httpx.Response) -> bool:
    """A checksum for something that came over https must come that way too."""
    return not link.lower().startswith("https:") or answer.url.scheme == "https"


class _NotAChecksum(Exception):
    """The site answers any question with something large, so more questions only cost data."""


@dataclass
class Finder:
    folders: dict[str, tuple[float, str]] = field(default_factory=dict)  # Link: until, text.

    async def find(
        self, client: httpx.AsyncClient, url: str, *, ask_again: bool = True
    ) -> Found | None:
        """What the site says about the file behind this link. None: nothing, or no answer.

        Without `ask_again` the link itself is left alone, and only its neighbours are asked for.
        """
        try:
            parts = urlsplit(url)
            name = unquote(parts.path.rsplit("/", 1)[-1])
        except ValueError:
            return None
        if parts.scheme not in ("http", "https") or "@" in parts.netloc or looks_single_use(url):
            return None
        try:
            stated = await self._stated(client, url) if ask_again else ""
            if stated:
                return Found(stated, "server")
            if not name or parts.query:  # A script's answer has no neighbours.
                return None
            return await self._beside(client, url, name)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, _NotAChecksum) as error:
            log.info("no checksum found: %s", type(error).__name__)
            return None

    async def _stated(self, client: httpx.AsyncClient, url: str) -> str:
        answer = await client.head(url, follow_redirects=True, timeout=TIMEOUT)
        if answer.status_code != 200 or not _safe(url, answer):
            return ""
        # A store such as Hugging Face says it on the redirect, not where it leads.
        for reply in (answer, *reversed(answer.history)):
            if value := checksum.from_headers(reply.headers):
                return value
        return ""

    async def _beside(self, client: httpx.AsyncClient, url: str, name: str) -> Found | None:
        for ending, algo in FOR_ONE:
            link = url.split("#")[0] + ending
            if value := read(await self._text(client, link, MAX_ONE), name, algo, alone=True):
                return Found(value, link)
        for listing, algo in FOR_FOLDER:
            link = urljoin(url, listing)
            if value := read(await self._listing(client, link), name, algo, alone=False):
                return Found(value, link)
        return None

    async def _listing(self, client: httpx.AsyncClient, link: str) -> str:
        """Kept for a while: a batch asks for the same folder again and again."""
        now = time.monotonic()
        kept = self.folders.get(link)
        if kept is not None and kept[0] > now:
            return kept[1]
        text = await self._text(client, link, MAX_LISTING)
        self.folders = {key: item for key, item in self.folders.items() if item[0] > now}
        while len(self.folders) >= REMEMBER_MAX:
            del self.folders[next(iter(self.folders))]
        self.folders[link] = (now + REMEMBER, text)
        return text

    async def _text(self, client: httpx.AsyncClient, link: str, most: int) -> str:
        async with client.stream("GET", link, follow_redirects=True, timeout=TIMEOUT) as answer:
            if answer.status_code != 200 or not _safe(link, answer):
                return ""
            size = answer.headers.get("content-length", "")
            if size.isdigit() and int(size) > most:
                raise _NotAChecksum  # Before its body arrives.
            body = b""
            async for chunk in answer.aiter_bytes():
                body += chunk
                if len(body) > most:
                    raise _NotAChecksum
        return body.decode(errors="replace").removeprefix("\ufeff")
