"""Moving and trashing files so that each step can be taken back. Everything here blocks.

Nothing is ever overwritten. A move to another disk is written under a hidden name first, so a
half-written copy never looks like the file. Trashing follows the FreeDesktop trash
specification, so the desktop's own trash shows the files and can restore them too.
"""

import errno
import os
import shutil
import stat
import threading
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from daemon.filenames import unique_path

BLOCK = 1024 * 1024


class FileMoveError(Exception):
    """Why a file stayed where it was, in words for the person."""


class Interrupted(FileMoveError):
    pass


def _reason(error: OSError) -> str:
    return error.strerror or "disk error"


def _copy(source: Path, target: Path, stop: threading.Event) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with source.open("rb") as given, open(os.open(target, flags, 0o600), "wb") as out:  # noqa: PTH123 - a descriptor
        while block := given.read(BLOCK):
            if stop.is_set():
                raise Interrupted("moving was stopped")
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    shutil.copystat(source, target)


def _place(source: Path, target: Path) -> Path:
    """Give a file its name, or a free one like it, without ever replacing another file."""
    while True:
        target = unique_path(target.parent, target.name)
        try:
            os.link(source, target, follow_symlinks=False)  # Fails if the name is taken.
        except FileExistsError:
            continue
        except OSError:  # FAT, and some network disks, have no links.
            source.rename(target)
            return target
        source.unlink()
        return target


def move(source: Path, target: Path, stop: threading.Event | None = None) -> Path:
    """Move one regular file. Returns where it is, which may be `target (1)`."""
    stop = stop or threading.Event()
    try:
        if not stat.S_ISREG(source.lstat().st_mode):
            raise FileMoveError("only a single file can be moved")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.stat().st_dev == target.parent.stat().st_dev:
            return _place(source, target)
        room = shutil.disk_usage(target.parent).free
        if room < source.stat().st_size:
            raise FileMoveError("there is not enough room in the other folder")
        hidden = target.parent / f".sayl-move-{os.urandom(8).hex()}"
        try:
            _copy(source, hidden, stop)
            placed = _place(hidden, target)
        finally:
            hidden.unlink(missing_ok=True)
        source.unlink()
        return placed
    except FileNotFoundError as error:
        raise FileMoveError("the file is no longer there") from error
    except OSError as error:
        raise FileMoveError(f"could not move the file: {_reason(error)}") from error


def _mount(path: Path) -> Path:
    """The top folder of the disk that a path is on."""
    top = path.parent.resolve()
    device = top.stat().st_dev
    while top != top.parent and top.parent.stat().st_dev == device:
        top = top.parent
    return top


def _bin(path: Path, env: Mapping[str, str]) -> tuple[Path, Path | None]:
    """The trash for a path, and the disk's top folder if it is not the one at home."""
    home = Path(env.get("HOME") or Path.home())
    data = env.get("XDG_DATA_HOME", "")
    own = (Path(data) if data.startswith("/") else home / ".local/share") / "Trash"
    own.mkdir(mode=0o700, parents=True, exist_ok=True)
    if own.stat().st_dev == path.lstat().st_dev:
        return own, None
    top = _mount(path)
    shared = top / ".Trash"  # Made by an administrator, for everybody.
    if shared.is_dir() and not shared.is_symlink() and shared.stat().st_mode & stat.S_ISVTX:
        return shared / str(os.getuid()), top
    return top / f".Trash-{os.getuid()}", top


def trash(path: Path, env: Mapping[str, str] | None = None) -> Path:
    """Put a file or folder into the trash. Returns where it is there, for `restore`."""
    path = path.absolute()
    try:
        folder, top = _bin(path, os.environ if env is None else env)
        if folder.is_symlink():
            raise FileMoveError("the trash of that disk is not safe to use")
        for part in (folder, folder / "files", folder / "info"):
            part.mkdir(mode=0o700, exist_ok=True)
        shown = str(path if top is None else path.parent.resolve().relative_to(top) / path.name)
        when = datetime.now().isoformat(timespec="seconds")
        text = f"[Trash Info]\nPath={quote(os.fsencode(shown))}\nDeletionDate={when}\n"
        number, name = 1, path.name
        while True:
            note = folder / "info" / f"{name}.trashinfo"
            try:
                descriptor = os.open(note, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                target = folder / "files" / name
                if not os.path.lexists(target):
                    break
                os.close(descriptor)  # A file without a note: leave both alone.
                note.unlink()
            number += 1
            name = f"{path.stem} {number}{path.suffix}"
        with open(descriptor, "w") as out:  # noqa: PTH123 - a descriptor
            out.write(text)
        try:
            path.rename(target)
        except OSError:
            note.unlink(missing_ok=True)
            raise
        return target
    except FileNotFoundError as error:
        raise FileMoveError("it is no longer there") from error
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            raise FileMoveError("its name is too long for the trash") from error
        raise FileMoveError(f"could not use the trash: {_reason(error)}") from error


def restore(trashed: Path, target: Path) -> Path:
    """Take something out of the trash again."""
    try:
        if not os.path.lexists(trashed):
            raise FileMoveError("it is no longer in the trash")
        target.parent.mkdir(parents=True, exist_ok=True)
        placed = unique_path(target.parent, target.name)
        trashed.rename(placed)
        (trashed.parent.parent / "info" / f"{trashed.name}.trashinfo").unlink(missing_ok=True)
        return placed
    except OSError as error:
        raise FileMoveError(f"could not take it out of the trash: {_reason(error)}") from error
