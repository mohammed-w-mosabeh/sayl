"""Put Sayl's hook into the AppImage's AppRun, which Tauri cannot do.

Tauri copies only usr/ of the extra files into an AppImage, and linuxdeploy writes AppRun itself.
The hook lets `Sayl.AppImage sayl` run without a display (packaging/appimage/00-sayl-cli.sh). It
has to come before the other hooks: those prepare a window.

python3 packaging/finish_appimage.py <file.AppImage>
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "appimage/00-sayl-cli.sh"
SOURCE = f'source "$this_dir"/apprun-hooks/"{HOOK.name}"\n'


def run(name: str, *arguments: str | Path) -> str:
    tool = shutil.which(name)
    if tool is None:
        raise SystemExit(f"needs {name}")
    command = [tool, *map(str, arguments)]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603


def add_hook(root: Path) -> None:
    apprun = root / "AppRun"
    text = apprun.read_text()
    first = re.search(r'^(source|exec) "\$this_dir"/', text, re.MULTILINE)
    if first is None or SOURCE in text:
        raise SystemExit("AppRun is not the script linuxdeploy writes")
    apprun.write_text(text[: first.start()] + SOURCE + text[first.start() :])
    hooks = root / "apprun-hooks"
    hooks.mkdir(exist_ok=True)
    shutil.copyfile(HOOK, hooks / HOOK.name)


def image_offset(appimage: Path) -> int:
    """Where the runtime, an ELF file, ends: the file system is appended right after it."""
    with appimage.open("rb") as file:
        header = file.read(64)
    if header[:6] != b"\x7fELF\x02\x01":
        raise SystemExit("not a 64-bit AppImage")
    sections = int.from_bytes(header[40:48], "little")
    size, count = (int.from_bytes(header[at : at + 2], "little") for at in (58, 60))
    return sections + size * count


def finish(appimage: Path) -> None:
    offset = image_offset(appimage)
    about = run("unsquashfs", "-s", "-o", str(offset), appimage)
    compression = re.search(r"^Compression (\w+)", about, re.MULTILINE)
    if compression is None:
        raise SystemExit("no file system after the runtime")
    with tempfile.TemporaryDirectory(dir=appimage.parent) as scratch:
        root, image, made = (Path(scratch) / name for name in ("root", "image", "made"))
        run("unsquashfs", "-no-progress", "-o", str(offset), "-d", root, appimage)
        add_hook(root)
        run(
            "mksquashfs", root, image, "-root-owned", "-noappend", "-no-progress",
            "-comp", compression[1],
        )  # fmt: skip
        with appimage.open("rb") as old, made.open("wb") as new:
            new.write(old.read(offset))
            with image.open("rb") as body:
                shutil.copyfileobj(body, new)
        made.chmod(appimage.stat().st_mode)
        made.replace(appimage)


if __name__ == "__main__":
    finish(Path(sys.argv[1]))
