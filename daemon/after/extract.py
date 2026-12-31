"""Unpack an archive that a stranger made. See "Unpacking" in docs/RULES.md.

Everything is unpacked into a hidden folder beside the archive, checked, and only then renamed
to its final name, so a refused or broken archive leaves nothing behind. zip and tar are written
by this module, entry by entry. 7z and rar go through a program: bsdtar, whose tar output takes
the same way, or else 7z, whose listing is checked before and whose result is checked after.

Links are created last, so no file can be written through one. No link is created through another
one either, and each must lead to a place inside the folder. Devices, sockets and anything else
that is not a file, folder or link are
refused, and so are set-user-ID bits. The limits count bytes really written, not those promised.
"""

import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from lzma import LZMAError
from pathlib import Path, PurePosixPath
from typing import IO

from daemon.filenames import unique_path

BLOCK = 256 * 1024
MB = 1024 * 1024
GB = 1024 * MB
LIST_LIMIT = 64 * MB  # What a listing by 7z may take.
HEADER_LIMIT = MB  # Of the long names and extra fields of one entry in a tar.

TAR = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz", ".txz")
ZSTD = (".tar.zst", ".tzst")
SUFFIXES = (".zip", *TAR, *ZSTD, ".7z", ".rar")
HEADERS = (
    tarfile.XHDTYPE,
    tarfile.XGLTYPE,
    tarfile.SOLARIS_XHDTYPE,
    tarfile.GNUTYPE_LONGNAME,
    tarfile.GNUTYPE_LONGLINK,
)


class ExtractError(Exception):
    """Why an archive was not unpacked, in words for the person."""


class Stopped(ExtractError):
    pass


@dataclass(frozen=True)
class Limits:
    bytes: int = 100 * GB
    files: int = 100_000
    # An archive may always grow to `free_growth`. Beyond that, `ratio` times its own size.
    ratio: int = 200
    free_growth: int = GB
    keep_free: int = GB  # Disk space that stays free.
    seconds: int = 6 * 3600


@dataclass
class Budget:
    """Counts what is written, and stops at the limit."""

    limits: Limits
    allowed: int
    stop: threading.Event
    deadline: float
    written: int = 0
    entries: int = 0

    def check(self) -> None:
        if self.stop.is_set():
            raise Stopped("unpacking was stopped")
        if time.monotonic() > self.deadline:
            raise ExtractError("unpacking takes too long")

    def entry(self) -> None:
        self.check()
        self.entries += 1
        if self.entries > self.limits.files:
            raise ExtractError(f"the archive has more than {self.limits.files} files")

    def add(self, count: int) -> None:
        self.check()
        self.written += count
        if self.written > self.allowed:
            raise ExtractError(f"the archive unpacks to more than {self.allowed // MB} MB")


@dataclass
class Tree:
    """A folder being filled. Every path that reaches the disk goes through here."""

    root: Path
    budget: Budget
    links: list[tuple[Path, str]] = field(default_factory=list)

    def place(self, name: str) -> Path | None:
        """Where an entry goes, or None for the top folder itself."""
        if "\0" in name or name.startswith("/"):
            raise ExtractError(f"the archive has a file outside its folder: {name[:200]!r}")
        parts = [part for part in name.split("/") if part not in ("", ".")]
        if ".." in parts:
            raise ExtractError(f"the archive has a file outside its folder: {name[:200]!r}")
        return self.root.joinpath(*parts) if parts else None

    def folder(self, name: str) -> None:
        path = self.place(name)
        if path is not None:
            path.mkdir(parents=True, exist_ok=True)

    def file(self, name: str, source: IO[bytes], executable: bool) -> None:
        path = self.place(name)
        if path is None:
            raise ExtractError("the archive has a file without a name")
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open(os.open(path, flags, 0o777 if executable else 0o666), "wb") as out:  # noqa: PTH123 - a descriptor
            while block := source.read(BLOCK):
                self.budget.add(len(block))
                out.write(block)

    def link(self, name: str, target: str) -> None:
        path = self.place(name)
        if path is None or not target or target.startswith("/") or "\0" in target:
            raise ExtractError(f"the archive has a link that leads out of it: {name[:200]!r}")
        self.links.append((path, target))

    def copy(self, name: str, original: str) -> None:
        """A hard link, kept as a copy: the two files then have nothing to do with each other."""
        source, path = self.place(original), self.place(name)
        if source is None or path is None or not source.is_file():
            raise ExtractError(f"the archive has a link to a file it lacks: {name[:200]!r}")
        with source.open("rb") as stream:
            self.file(name, stream, bool(source.stat().st_mode & stat.S_IXUSR))

    def finish(self) -> None:
        for path, target in self.links:
            # Looked at now, before anything is created: an earlier link may lead anywhere.
            above = path.parents[: len(path.relative_to(self.root).parts) - 1]
            if any(folder.is_symlink() for folder in above):
                raise ExtractError(f"the archive has a link inside a link: {path.name[:200]!r}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)
        self.confine()

    def confine(self) -> None:
        """Every link must lead inside, whatever the other links do on the way."""
        root = self.root.resolve()
        for folder, folders, files in os.walk(self.root):
            for name in (*folders, *files):
                path = Path(folder, name)
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode):
                    try:
                        inside = path.resolve().is_relative_to(root)
                    except (OSError, RuntimeError):  # Links in a circle.
                        inside = False
                    if not inside:
                        raise ExtractError(
                            f"the archive has a link that leads out of it: {name[:200]!r}"
                        )
                elif not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                    raise ExtractError(f"the archive has a special file: {name[:200]!r}")


def suffix(name: str) -> str:
    """The archive ending of a name, or "" when it is not one that Sayl unpacks."""
    lower = name.lower()
    return max(
        (s for s in SUFFIXES if lower.endswith(s) and len(lower) > len(s)), key=len, default=""
    )


def tool(*names: str) -> str | None:
    return next((found for name in names if (found := shutil.which(name))), None)


def missing(ending: str) -> str:
    """What to install before this kind can be unpacked, or ""."""
    if ending in ZSTD and tool("zstd") is None:
        return "zstd"
    if ending in (".7z", ".rar") and tool("bsdtar", "7zz", "7z") is None:
        return "bsdtar (libarchive-tools) or 7z"
    return ""


def _zip(archive: Path, tree: Tree) -> None:
    with zipfile.ZipFile(archive) as opened:
        for info in opened.infolist():
            tree.budget.entry()
            name = info.filename.replace("\\", "/")  # Some Windows programs write these.
            mode = info.external_attr >> 16
            if info.flag_bits & 0x1:
                raise ExtractError("the archive has a password")
            if info.is_dir() or name.endswith("/"):
                tree.folder(name)
            elif stat.S_ISLNK(mode):
                if info.file_size > 4096:
                    raise ExtractError(f"the archive has a broken link: {name[:200]!r}")
                with opened.open(info) as stream:
                    tree.link(name, os.fsdecode(stream.read(4097)))
            elif stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                raise ExtractError(f"the archive has a special file: {name[:200]!r}")
            else:
                with opened.open(info) as stream:
                    tree.file(name, stream, bool(mode & stat.S_IXUSR))


class _Entry(tarfile.TarInfo):
    """tarfile reads these headers into memory whole, however large they say they are."""

    def _proc_member(self, tarfile_: tarfile.TarFile) -> tarfile.TarInfo:
        if self.type in HEADERS and self.size > HEADER_LIMIT:
            raise ExtractError("the archive has a file with too long a name")
        member: tarfile.TarInfo = super()._proc_member(tarfile_)  # type: ignore[misc]
        return member


def _tar(opened: tarfile.TarFile, tree: Tree) -> None:
    for info in opened:
        tree.budget.entry()
        if info.isdir():
            tree.folder(info.name)
        elif info.issym():
            tree.link(info.name, info.linkname)
        elif info.islnk():
            tree.copy(info.name, info.linkname)
        elif info.isfile():
            stream = opened.extractfile(info)
            if stream is None:
                raise ExtractError("the archive is damaged")
            tree.file(info.name, stream, bool(info.mode & stat.S_IXUSR))
        else:
            raise ExtractError(f"the archive has a special file: {info.name[:200]!r}")


@contextmanager
def _program(command: list[str], budget: Budget, stdout: int) -> Iterator[subprocess.Popen[bytes]]:
    """Run a program that ends when the budget does, whatever this thread is waiting for."""
    child = subprocess.Popen(  # noqa: S603 - argument list, path from shutil.which
        command, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=stdout
    )
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.2):
            if budget.stop.is_set() or time.monotonic() > budget.deadline:
                child.kill()
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield child
    finally:
        done.set()
        if child.poll() is None:
            child.kill()
        if child.stdout is not None:
            child.stdout.close()
        child.wait()
        watcher.join()


def _piped(command: list[str], tree: Tree) -> None:
    """Unpack the tar that a program writes to its output."""
    with _program(command, tree.budget, stdout=subprocess.PIPE) as child:
        assert child.stdout is not None  # noqa: S101 - for mypy
        with tarfile.open(fileobj=child.stdout, mode="r|", tarinfo=_Entry) as opened:
            _tar(opened, tree)
        while child.stdout.read(BLOCK):  # The padding, so that the program can end well.
            tree.budget.check()
        code = child.wait()
    tree.budget.check()
    if code != 0:
        raise ExtractError("the archive is damaged or has a password")


def _listing(program: str, archive: Path, tree: Tree) -> None:
    """Refuse a 7z or rar by its table of contents, before anything is written."""
    # An empty password: without one, 7z would ask for it.
    command = [program, "l", "-slt", "-ba", "-sccUTF-8", "-p", "--", str(archive)]
    with _program(command, tree.budget, stdout=subprocess.PIPE) as child:
        assert child.stdout is not None  # noqa: S101 - for mypy
        text = child.stdout.read(LIST_LIMIT + 1)
        code = 0 if len(text) > LIST_LIMIT else child.wait()
    tree.budget.check()
    if len(text) > LIST_LIMIT:
        raise ExtractError("the archive has too many files")
    if code != 0:
        raise ExtractError("the archive is damaged or has a password")
    total = 0
    for line in text.decode(errors="surrogateescape").splitlines():
        key, _, value = line.partition(" = ")
        if key == "Path":
            tree.budget.entry()
            tree.place(value)
        elif key == "Size" and value.isdecimal():
            total += int(value)
        elif key == "Encrypted" and value == "+":
            raise ExtractError("the archive has a password")
        elif (key in ("Symbolic Link", "Hard Link") and value) or (
            key == "Attributes" and any(part.startswith("l") for part in value.split()[1:])
        ):
            raise ExtractError("Sayl does not unpack links with 7z; install bsdtar")
    if total > tree.budget.allowed:
        raise ExtractError(f"the archive unpacks to more than {tree.budget.allowed // MB} MB")


def _size(root: Path) -> int:
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                total += Path(folder, name).lstat().st_size
            except FileNotFoundError:
                continue
    return total


def _seven(program: str, archive: Path, tree: Tree) -> None:
    _listing(program, archive, tree)
    command = [program, "x", "-y", "-p", "-bd", f"-o{tree.root}", "--", str(archive)]
    with _program(command, tree.budget, stdout=subprocess.DEVNULL) as child:
        while child.poll() is None:  # The listing may lie, so look at the disk too.
            tree.budget.written = 0
            tree.budget.add(_size(tree.root))
            try:
                child.wait(0.5)
            except subprocess.TimeoutExpired:
                continue
        code = child.returncode
    tree.budget.written = 0
    tree.budget.add(_size(tree.root))
    if code != 0:
        raise ExtractError("the archive is damaged, has a password, or 7z cannot read its kind")
    for folder, _, files in os.walk(tree.root):
        for name in files:
            path = Path(folder, name)
            if not path.is_symlink():
                path.chmod(path.stat().st_mode & 0o777)


def _unpack(archive: Path, ending: str, tree: Tree) -> None:
    if ending == ".zip":
        _zip(archive, tree)
    elif ending in TAR:
        with tarfile.open(archive, "r:*", tarinfo=_Entry) as opened:
            _tar(opened, tree)
    elif ending in ZSTD:
        program = tool("zstd")
        assert program is not None  # noqa: S101 - missing() was asked
        _piped([program, "-dcq", "--", str(archive)], tree)
    elif (program := tool("bsdtar")) is not None:
        # "@archive" makes bsdtar turn any archive it can read into a tar.
        _piped([program, "-cf", "-", "--format", "pax", f"@{archive}"], tree)
    else:
        program = tool("7zz", "7z")
        assert program is not None  # noqa: S101 - missing() was asked
        _seven(program, archive, tree)


def _allowed(archive: Path, limits: Limits) -> int:
    growth = max(limits.free_growth, archive.stat().st_size * limits.ratio)
    room = shutil.disk_usage(archive.parent).free - limits.keep_free
    if room <= 0:
        raise ExtractError("the disk is almost full")
    return min(limits.bytes, growth, room)


def _settle(root: Path, archive: Path, ending: str) -> Path:
    """Give the folder its name. An archive with one folder at the top keeps that name."""
    inside = list(root.iterdir())
    if not inside:
        raise ExtractError("the archive is empty")
    only = inside[0]
    if len(inside) == 1 and only.is_dir() and not only.is_symlink():
        source, name = only, only.name
    else:
        source, name = root, archive.name[: -len(ending)]
    target = unique_path(archive.parent, PurePosixPath(name).name.lstrip(".") or "archive")
    source.chmod(0o777 & ~_umask())
    source.rename(target)
    return target


def _umask() -> int:
    """The process's umask, read without changing it for the other threads."""
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("Umask:"):
            return int(line.split()[1], 8)
    return 0o022


def extract(
    archive: Path,
    limits: Limits | None = None,
    stop: threading.Event | None = None,
    started: Callable[[Path], None] | None = None,
) -> Path:
    """Unpack beside the archive and return the new folder. Blocking: call it in a thread.

    `started` gets the hidden folder before anything is written to it, so that a caller can
    note it and clean up after a crash.
    """
    limits = limits or Limits()
    ending = suffix(archive.name)
    if not ending:
        raise ExtractError("this is not an archive that Sayl unpacks")
    if needed := missing(ending):
        raise ExtractError(f"to unpack this, install {needed}")
    archive = archive.absolute()
    budget = Budget(
        limits,
        _allowed(archive, limits),
        stop or threading.Event(),
        time.monotonic() + limits.seconds,
    )
    root = Path(tempfile.mkdtemp(prefix=".sayl-unpack-", dir=archive.parent))
    try:
        if started is not None:
            started(root)
        tree = Tree(root, budget)
        _unpack(archive, ending, tree)
        tree.finish()
        return _settle(root, archive, ending)
    except FileExistsError as error:
        raise ExtractError("the archive has two files with the same name") from error
    except (zipfile.BadZipFile, tarfile.TarError, zlib.error, LZMAError, EOFError) as error:
        budget.check()  # A program that was stopped looks like a damaged archive.
        # Of a zip or a tar the reason is known. bsdtar only stops in the middle.
        locked = "" if ending in {".zip", *TAR, *ZSTD} else " or has a password"
        raise ExtractError(f"the archive is damaged{locked}") from error
    except (NotImplementedError, RuntimeError) as error:
        raise ExtractError("the archive is of a kind that Sayl cannot unpack") from error
    except OSError as error:
        raise ExtractError(f"could not unpack: {error.strerror or 'read error'}") from error
    finally:
        shutil.rmtree(root, ignore_errors=True)
