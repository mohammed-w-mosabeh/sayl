"""Print one version's section of CHANGELOG.md, and refuse a tag that does not match the code.

python3 packaging/release_notes.py v1.1.0
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def versions(root: Path) -> dict[str, str]:
    """Every place that states the version."""
    cargo = tomllib.loads((root / "desktop/src-tauri/Cargo.toml").read_text())
    return {
        "pyproject.toml": tomllib.loads((root / "pyproject.toml").read_text())["project"][
            "version"
        ],
        "Cargo.toml": cargo["package"]["version"],
        "tauri.conf.json": json.loads((root / "desktop/src-tauri/tauri.conf.json").read_text())[
            "version"
        ],
        "package.json": json.loads((root / "desktop/package.json").read_text())["version"],
        "metainfo": max(
            re.findall(
                r'<release version="([^"]+)"',
                next((root / "packaging/linux").glob("*.metainfo.xml")).read_text(),
            ),
            key=lambda text: [int(part) for part in text.split(".")],
        ),
    }


def notes(root: Path, tag: str) -> str:
    version = tag.removeprefix("v")
    wrong = {name: found for name, found in versions(root).items() if found != version}
    if wrong:
        raise SystemExit(f"{tag} does not match {wrong}")
    text = (root / "CHANGELOG.md").read_text()
    match = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S)
    if match is None or not match[1].strip():
        raise SystemExit(f"CHANGELOG.md has nothing about {version}")
    return match[1].strip() + "\n"


if __name__ == "__main__":
    print(notes(ROOT, sys.argv[1]), end="")
