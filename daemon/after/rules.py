"""Sorting rules: which folder a finished file belongs in. The format is in docs/RULES.md.

The first rule that is switched on and fits counts. A rule only ever names a folder: it cannot
rename, delete, or run anything, and it never leads into a hidden folder, so a settings file from
someone else cannot put a download where the desktop would start it.
"""

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from daemon.models import new_id

MAX_RULES = 200
PATTERN_SECONDS = 5.0

Key = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
Size = Annotated[int, Field(ge=0, le=1 << 50)]


def visible_folder(value: str) -> str:
    """A folder files may be put into. Never a hidden one: the desktop starts things from those."""
    text = value.strip()
    if not text.startswith(("/", "~/")) or "\0" in text:
        raise ValueError("a folder starts with / or ~/")
    if any(part.startswith(".") for part in PurePosixPath(text).parts):
        raise ValueError("files cannot go into a hidden folder")
    return text


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class When(_Strict):
    """Everything given has to fit. A list fits when one of its entries does."""

    types: list[Annotated[str, Field(max_length=32)]] = Field(default=[], max_length=100)
    sites: list[Annotated[str, Field(max_length=253)]] = Field(default=[], max_length=100)
    name: str = Field(default="", max_length=500)  # A regular expression, anywhere in the name.
    min_size: Size = 0
    max_size: Size = 0  # 0: no limit.

    @field_validator("types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip().lower().lstrip("*.") for item in value]
        if any("/" in item or any(c.isspace() for c in item) for item in cleaned):
            raise ValueError("a type is a file ending, such as pdf or tar.gz")
        return list(dict.fromkeys(item for item in cleaned if item))

    @field_validator("sites")
    @classmethod
    def _sites(cls, value: list[str]) -> list[str]:
        found = []
        for item in value:
            text = item.strip().lower()
            if not text:
                continue
            try:
                host = urlsplit(text if "://" in text else f"//{text}").hostname
            except ValueError:
                host = None
            host = (host or "").removeprefix("*.").strip(".")
            if not host or any(c.isspace() or c in "*@" for c in host):
                raise ValueError(f"not a site: {item[:80]!r}")
            found.append(host)
        return list(dict.fromkeys(found))

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        try:
            re.compile(value)
        except (re.error, OverflowError, RecursionError) as error:
            raise ValueError(f"not a regular expression: {error}") from None
        return value

    @model_validator(mode="after")
    def _something(self) -> "When":
        if self.max_size and self.max_size < self.min_size:
            raise ValueError("the largest size is below the smallest")
        if not (self.types or self.sites or self.name or self.min_size or self.max_size):
            raise ValueError("a rule needs at least one condition")
        return self


class Rule(_Strict):
    id: Key = Field(default_factory=new_id)
    name: str = Field(default="", max_length=100)
    enabled: bool = True
    when: When
    move_to: str = Field(min_length=1, max_length=1024)

    @field_validator("move_to")
    @classmethod
    def _folder(cls, value: str) -> str:
        return visible_folder(value)

    def folder(self) -> Path:
        return Path(self.move_to).expanduser()


class Options(_Strict):
    """What happens after a download."""

    find_checksums: bool = True  # Look for one that the site publishes.
    extract: bool = False
    trash_archive: bool = False  # After it was unpacked without a fault.
    rules: list[Rule] = Field(default=[], max_length=MAX_RULES)

    @model_validator(mode="after")
    def _ids(self) -> "Options":
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError("two rules have the same id")
        return self


@dataclass(frozen=True)
class File:
    name: str
    size: int
    hosts: frozenset[str]  # Of the link, of where it led, and of the page it was on.


def hosts(*urls: str) -> frozenset[str]:
    found = set()
    for url in urls:
        try:
            host = urlsplit(url).hostname
        except ValueError:
            continue
        if host:
            found.add(host.rstrip("."))
    return frozenset(found)


def _fits(when: When, file: File) -> bool:
    """Everything but the name pattern."""
    name = file.name.lower()
    if when.types and not any(name.endswith(f".{kind}") for kind in when.types):
        return False
    if when.sites and not any(
        host == site or host.endswith(f".{site}") for host in file.hosts for site in when.sites
    ):
        return False
    return file.size >= when.min_size and (not when.max_size or file.size <= when.max_size)


# A pattern such as (a+)+$ can take for ever on a name that a server chose, and Python cannot
# interrupt it. So patterns run in a process of their own, which can be stopped.
_SEARCH = """
import json, re, sys
patterns, names = json.load(sys.stdin)
for pattern in patterns:
    found = re.compile(pattern)
    print(json.dumps([bool(found.search(name)) for name in names]), flush=True)
"""


def search(
    patterns: Sequence[str], names: Sequence[str], seconds: float = PATTERN_SECONDS
) -> dict[str, list[bool]]:
    """For each pattern, which names it is found in. One that takes too long is left out, and so
    are those after it."""
    if not patterns or not names:
        return {}
    command = [sys.executable, "-I", "-c", _SEARCH]
    given = json.dumps([list(patterns), list(names)])
    try:
        done = subprocess.run(  # noqa: S603 - argument list, our own interpreter
            command, input=given.encode(), capture_output=True, timeout=seconds, check=False
        )
        output = done.stdout
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
    lines = output.split(b"\n")[:-1]  # What follows the last newline is unfinished.
    return {pattern: json.loads(line) for pattern, line in zip(patterns, lines, strict=False)}


@dataclass(frozen=True)
class Choice:
    rule: Rule | None = None
    slow: tuple[str, ...] = ()  # Names of rules whose pattern took too long.


def choose(rules: Sequence[Rule], files: Sequence[File]) -> list[Choice]:
    """The rule for each file. Blocking: call it in a thread."""
    active = [rule for rule in rules if rule.enabled]
    wanted = [
        rule.when.name
        for rule in active
        if rule.when.name and any(_fits(rule.when, file) for file in files)
    ]
    patterns = list(dict.fromkeys(wanted))
    names = [file.name for file in files]
    results: dict[str, list[bool]] = {}
    slow: set[str] = set()
    left = patterns
    while left:  # Each round ends all patterns, or finds one more that is too slow.
        found = search(left, names)
        results.update(found)
        left = left[len(found) :]
        if left:
            slow.add(left[0])
            left = left[1:]
        if len(slow) >= 3:  # Enough waiting.
            slow.update(left)
            break
    choices = []
    for index, file in enumerate(files):
        chosen, late = None, []
        for rule in active:
            if not _fits(rule.when, file):
                continue
            if rule.when.name in slow:
                late.append(rule.name or rule.move_to)
            elif not rule.when.name or results[rule.when.name][index]:
                chosen = rule
                break
        choices.append(Choice(chosen, tuple(late)))
    return choices
