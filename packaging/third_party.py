"""Write THIRD_PARTY_LICENSES.md: what Sayl ships or runs, under which licence, and its source.

uv run python packaging/third_party.py            the copy in the repository
uv run python packaging/third_party.py --check    fail if that copy is out of date
uv run python packaging/third_party.py --full F   the copy inside the packages: also every
                                                  licence text, and the Rust crates (needs cargo)
"""

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from importlib.metadata import Distribution, distribution
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "THIRD_PARTY_LICENSES.md"
CRATES = ROOT / "desktop/src-tauri"
LICENCE_FILE = re.compile(r"(licen[cs]e|copying|notice|authors)", re.I)
# Packages whose metadata names no licence (or gives its whole text), and no source.
KNOWN = {
    "mitmproxy": "MIT",
    "mitmproxy-linux": "MIT",
    "mitmproxy-rs": "MIT",
    "socksio": "MIT",
}
SOURCES = {
    "mitmproxy-linux": "https://github.com/mitmproxy/mitmproxy_rs",
    "mitmproxy-rs": "https://github.com/mitmproxy/mitmproxy_rs",
}
HEAD = Path(__file__).with_name("linux") / "third_party_head.md"


@dataclass
class Item:
    name: str
    version: str
    licence: str
    source: str
    texts: list[str] = field(default_factory=list)


def run(*command: str, cwd: Path = ROOT) -> str:
    done = subprocess.run(  # noqa: S603 - argument list
        command, cwd=cwd, check=True, capture_output=True, text=True
    )
    return done.stdout


def texts(files: Iterable[Path]) -> list[str]:
    found = (file.read_text(errors="replace").strip() for file in sorted(files) if file.is_file())
    return [text for text in found if text]


def python_licence(dist: Distribution) -> str:
    meta = dist.metadata
    name = dist.name.lower().replace("_", "-")
    if name in KNOWN:
        return KNOWN[name]
    if expression := meta.get("License-Expression"):
        return expression
    classifiers = [
        line.rsplit("::", 1)[-1].strip()
        for line in meta.get_all("Classifier") or []
        if line.startswith("License ::")
    ]
    short = (meta.get("License") or "").strip()
    if short and "\n" not in short and short != "UNKNOWN":
        return short
    if classifiers:
        return ", ".join(classifiers)
    raise SystemExit(f"{dist.name}: no licence in its metadata; add it to KNOWN")


def python_source(dist: Distribution) -> str:
    if known := SOURCES.get(dist.name.lower().replace("_", "-")):
        return known
    links = {}
    for line in dist.metadata.get_all("Project-URL") or []:
        label, _, url = line.partition(",")
        links[label.strip().lower()] = url.strip()
    for label in ("source", "source code", "repository", "code", "github", "homepage", "home"):
        if label in links:
            return links[label]
    return dist.metadata.get("Home-page") or f"https://pypi.org/project/{dist.name}/"


def python_items() -> list[Item]:
    """What packaging/build_runtime.py installs, read from the packages in this environment."""
    exported = run(
        "uv", "export", "--frozen", "--no-dev", "--group", "capture", "--no-emit-project",
        "--no-hashes", "--no-annotate", "--no-header",
    )  # fmt: skip
    items = []
    for line in exported.splitlines():
        requirement = Requirement(line)
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        dist = distribution(requirement.name)
        files = [
            Path(str(dist.locate_file(file)))
            for file in dist.files or []
            if ".dist-info" in str(file) and LICENCE_FILE.search(file.name)
        ]
        items.append(
            Item(dist.name, dist.version, python_licence(dist), python_source(dist), texts(files))
        )
    return items


def npm_items() -> list[Item]:
    groups = json.loads(run("pnpm", "licenses", "list", "--prod", "--json", cwd=ROOT / "desktop"))
    items = []
    for licence, packages in groups.items():
        for package in packages:
            files = [
                file
                for path in package["paths"]
                for file in Path(path).glob("*")
                if LICENCE_FILE.match(file.name)
            ]
            # Not the homepage: which packages have one depends on the version of pnpm.
            source = f"https://www.npmjs.com/package/{package['name']}"
            version = ", ".join(sorted(package["versions"]))
            items.append(Item(package["name"], version, licence, source, texts(files)))
    return items


def crate_items(full: bool) -> list[Item]:
    if not full:
        lock = tomllib.loads((CRATES / "Cargo.lock").read_text())
        return [
            Item(row["name"], row["version"], "", f"https://crates.io/crates/{row['name']}")
            for row in lock["package"]
            if "source" in row
        ]
    data = json.loads(
        run(
            "cargo", "metadata", "--locked", "--format-version", "1",
            "--filter-platform", "x86_64-unknown-linux-gnu", cwd=CRATES,
        )
    )  # fmt: skip
    used = {node["id"] for node in data["resolve"]["nodes"]}
    items = []
    for row in data["packages"]:
        if row["id"] not in used or row["source"] is None:
            continue
        folder = Path(row["manifest_path"]).parent
        files = [file for file in folder.glob("*") if LICENCE_FILE.match(file.name)]
        licence = row["license"] or f"see {row['license_file']}"
        source = row["repository"] or f"https://crates.io/crates/{row['name']}"
        items.append(Item(row["name"], row["version"], licence, source, texts(files)))
    return items


def table(items: list[Item]) -> str:
    rows = [
        f"| {item.name} | {item.version} | {item.licence.replace('|', '/')} | {item.source} |"
        for item in sorted(items, key=lambda item: (item.name.lower(), item.version))
    ]
    return "\n".join(["| Package | Version | Licence | Source |", "|---|---|---|---|", *rows])


def document(full: bool) -> str:
    python, npm, crates = python_items(), npm_items(), crate_items(full)
    parts = [HEAD.read_text(), "## Python packages\n", table(python)]
    parts += ["\n## JavaScript packages the window is built with\n", table(npm)]
    parts.append("\n## Rust crates in the window\n")
    if full:
        parts.append(table(crates))
        seen: dict[str, tuple[str, list[str]]] = {}
        for item in [*python, *npm, *crates]:
            for text in item.texts:
                key = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()
                seen.setdefault(key, (text, []))[1].append(f"{item.name} {item.version}")
        parts.append("\n## Licence texts\n")
        for text, names in seen.values():
            fence = "`" * 6
            parts.append(f"### {', '.join(dict.fromkeys(names))}\n\n{fence}text\n{text}\n{fence}\n")
    else:
        parts.append(
            "The copy of this file inside the packages has the licence and the text of each crate\n"
            "that is really used on Linux. This is everything in `Cargo.lock`.\n"
        )
        names = sorted({f"[{item.name}]({item.source})" for item in crates})
        parts.append(", ".join(names))
    return "\n".join(parts).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--full", type=Path, metavar="FILE")
    options = parser.parse_args()
    text = document(full=options.full is not None)
    if options.check:
        if TARGET.read_text() == text:
            return 0
        print("THIRD_PARTY_LICENSES.md is out of date: uv run python packaging/third_party.py")
        return 1
    target = options.full or TARGET
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    print(f"{target}: {len(text) / 1e3:.0f} kB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
