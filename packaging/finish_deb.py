"""Give the .deb's desktop file its application id, which Tauri cannot do.

Tauri names it after the product (Sayl.desktop) and allows no underscore in its own identifier.
The metainfo, and desktops that match a window or a notification to an application, need
<app id>.desktop.

python3 packaging/finish_deb.py <file.deb>
"""

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

APP_ID = "io.github.mohammed_w_mosabeh.Sayl"
FOLDER = "usr/share/applications"


def dpkg_deb(*arguments: str | Path) -> None:
    tool = shutil.which("dpkg-deb")
    if tool is None:
        raise SystemExit("needs dpkg-deb")
    subprocess.run([tool, *map(str, arguments)], check=True)  # noqa: S603 - argument list


def finish(deb: Path) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "root"
        dpkg_deb("-R", deb, root)
        source, target = root / FOLDER / "Sayl.desktop", root / FOLDER / f"{APP_ID}.desktop"
        source.rename(target)
        sums = root / "DEBIAN/md5sums"
        kept = [line for line in sums.read_text().splitlines() if not line.endswith(source.name)]
        digest = hashlib.md5(target.read_bytes(), usedforsecurity=False).hexdigest()
        sums.write_text("\n".join([*kept, f"{digest}  {FOLDER}/{target.name}"]) + "\n")
        # xz: every supported system reads it, and it is smaller than Tauri's gzip.
        made = Path(scratch) / deb.name
        dpkg_deb("--root-owner-group", "-Zxz", "-b", root, made)
        deb.write_bytes(made.read_bytes())


if __name__ == "__main__":
    finish(Path(sys.argv[1]))
