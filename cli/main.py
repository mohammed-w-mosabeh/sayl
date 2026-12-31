"""Sayl command line interface."""

import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from cli.client import Client, ClientError
from cli.service import Service, ServiceError, default_service, target
from daemon.batch import pattern_ranges
from daemon.capture.cleanup import clean
from daemon.capture.doctor import INSTALL_CA, capture_checks, repair
from daemon.config import Paths, load_config
from daemon.credentials import normalize_host
from daemon.doctor import Status, has_failures, run_checks

app = typer.Typer(no_args_is_help=True, add_completion=False)
console = Console()
ID_LENGTH = 8
FINISHED = ("download.completed", "download.failed", "download.needs_refresh")
_STYLES = {Status.OK: "green", Status.WARN: "yellow", Status.FAIL: "red"}
AsJson = Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")]
DownloadId = Annotated[str, typer.Argument(help="A download id, or any unique start of one.")]


@app.callback()
def root() -> None:
    """Sayl download manager."""


def _client() -> Client:
    return Client()


def _fail(error: ClientError) -> typer.Exit:
    Console(stderr=True).print(f"[red]error:[/red] {escape(str(error))}")
    return typer.Exit(code=1)


def _guarded[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except ClientError as error:
        raise _fail(error) from error


def parse_size(text: str) -> int:
    """500M, 1.5G, 2 GB, or plain bytes."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?", text.strip().lower())
    if match is None:
        raise typer.BadParameter(f"not a size: {text!r} (try 500M or 2G)")
    return int(float(match[1]) * 1024 ** " kmgt".index(match[2] or " "))


def size(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if amount < 1024 or unit == "GB":
            return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return ""


def progress(row: dict[str, Any]) -> str:
    total = row["total_bytes"]
    if not total:
        return size(row["done_bytes"])
    return f"{size(row['done_bytes'])} / {size(total)} ({row['done_bytes'] * 100 // total}%)"


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2))


@app.command()
def add(
    url: str,
    dest: Annotated[str, typer.Option(help="Destination directory.")] = "",
    filename: Annotated[str, typer.Option(help="Save under this name.")] = "",
    format_id: Annotated[str, typer.Option("--format", help="yt-dlp format selector.")] = "",
    audio_only: Annotated[bool, typer.Option(help="Extract audio only.")] = False,
    subtitles: Annotated[str, typer.Option(help="Languages to embed, such as ar,en.")] = "",
    items: Annotated[str, typer.Option(help="Playlist items, such as 1,3,5-7.")] = "",
    limit: Annotated[int, typer.Option(help="Speed limit in bytes per second.")] = 0,
    referer: Annotated[str, typer.Option(help="Referer header.")] = "",
    paused: Annotated[bool, typer.Option(help="Add without starting.")] = False,
    checksum: Annotated[
        str, typer.Option(help="Expected checksum, as sha256:HEX or bare hex; checked at the end.")
    ] = "",
    cookies_from_browser: Annotated[
        str,
        typer.Option(help="Send the cookies this browser holds for the site: firefox, chrome, ..."),
    ] = "",
    swarm: Annotated[
        bool | None,
        typer.Option("--swarm/--no-swarm", help="Use several internet connections, or only one."),
    ] = None,
    sources: Annotated[
        str, typer.Option(help="Only these connections, such as wlan0,usb0 (see `sayl sources`).")
    ] = "",
    source_quota: Annotated[
        list[str] | None,
        typer.Option(help="Most this download may take from one, such as usb0=500M. Repeatable."),
    ] = None,
    through: Annotated[
        str, typer.Option(help="Let this paired phone fetch the whole file over its mobile data.")
    ] = "",
    as_json: AsJson = False,
) -> None:
    """Add a download: a link, a magnet, or a .torrent file on this machine."""
    quotas = {}
    for item in source_quota or []:
        name, _, amount = item.rpartition("=")
        if not name:
            raise typer.BadParameter("--source-quota needs NAME=SIZE")
        quotas[name] = parse_size(amount)
    local = Path(url).expanduser()
    if not url.startswith(("http://", "https://", "ftp://", "magnet:")) and local.is_file():
        url = local.resolve().as_uri()  # The daemon may run in another directory.
    body = {
        "url": url,
        "dest_dir": dest,
        "filename": filename,
        "format_id": format_id,
        "audio_only": audio_only,
        "subtitles": [code for code in subtitles.split(",") if code],
        "playlist_items": items,
        "speed_limit": limit,
        "referer": referer,
        "start_paused": paused,
        "checksum": checksum,
        "cookies_from_browser": cookies_from_browser,
        "swarm": {None: "on" if sources else "", True: "on", False: "off"}[swarm],
        "sources": [name for name in sources.split(",") if name],
        "source_quotas": quotas,
        "through": through,
    }
    row = _guarded(lambda: _client().call("POST", "/downloads", json=body))
    if as_json:
        _print_json(row)
    else:
        console.print(f"added {row['id'][:ID_LENGTH]}", highlight=False)


@app.command("ls")
def list_downloads(
    status: Annotated[str, typer.Option(help="Show only this status.")] = "",
    as_json: AsJson = False,
) -> None:
    """List downloads."""
    params = {"state": status} if status else {}
    rows = _guarded(lambda: _client().call("GET", "/downloads", params=params))
    if as_json:
        _print_json(rows)
        return
    table = Table("ID", "Status", "Name", "Progress", "Speed", "Engine")
    for row in rows:
        status_text = row["status"] + (" (warning)" if row["warnings"] else "")
        table.add_row(
            row["id"][:ID_LENGTH],
            status_text,
            escape(row["filename"] or row["url"]),
            progress(row),
            f"{size(row['speed'])}/s" if row["speed"] else "",
            row["engine"],
        )
    console.print(table)


def _act(download_id: str, action: str) -> dict[str, Any]:
    client = _client()
    result: dict[str, Any] = client.call(
        "POST", f"/downloads/{client.resolve(download_id)}/{action}"
    )
    return result


@app.command()
def pause(download_id: DownloadId) -> None:
    """Pause a download."""
    row = _guarded(lambda: _act(download_id, "pause"))
    console.print(f"{row['id'][:ID_LENGTH]} {row['status']}", highlight=False)


@app.command()
def resume(download_id: DownloadId) -> None:
    """Resume a paused download."""
    row = _guarded(lambda: _act(download_id, "resume"))
    console.print(f"{row['id'][:ID_LENGTH]} {row['status']}", highlight=False)


@app.command()
def refresh(download_id: DownloadId, url: str) -> None:
    """Give a download a new link. It continues from the same offset."""

    def run() -> dict[str, Any]:
        client = _client()
        path = f"/downloads/{client.resolve(download_id)}/refresh-url"
        result: dict[str, Any] = client.call("POST", path, json={"url": url})
        return result

    row = _guarded(run)
    console.print(f"{row['id'][:ID_LENGTH]} {row['status']}", highlight=False)


@app.command()
def batch(
    links: Annotated[
        list[str] | None,
        typer.Argument(help="Links, or patterns such as 'https://h/f[001-100].jpg'."),
    ] = None,
    file: Annotated[
        str, typer.Option(help="Read links from this file, one per line; - for stdin.")
    ] = "",
    dest: Annotated[str, typer.Option(help="Destination directory.")] = "",
    referer: Annotated[str, typer.Option(help="Referer header.")] = "",
    limit: Annotated[int, typer.Option(help="Speed limit per download, in bytes per second.")] = 0,
    paused: Annotated[bool, typer.Option(help="Add without starting.")] = False,
    cookies_from_browser: Annotated[
        str,
        typer.Option(help="Send the cookies this browser holds for the site: firefox, chrome, ..."),
    ] = "",
) -> None:
    """Add many downloads at once. A [1-10], [01-10], or [a-z] range expands."""
    items = list(links or [])
    if file:
        text = sys.stdin.read() if file == "-" else Path(file).expanduser().read_text()
        items += [line.strip() for line in text.splitlines()]
    items = [item for item in items if item and not item.startswith("#")]
    patterns = [item for item in items if pattern_ranges(item)]
    body = {
        "urls": [item for item in items if not pattern_ranges(item)],
        "patterns": patterns,
        "dest_dir": dest,
        "referer": referer,
        "speed_limit": limit,
        "start_paused": paused,
        "cookies_from_browser": cookies_from_browser,
    }
    result = _guarded(lambda: _client().call("POST", "/batch", json=body))
    console.print(f"added {len(result['ids'])} downloads", highlight=False)


@app.command()
def grab(
    url: str,
    depth: Annotated[int, typer.Option(help="Links away from the start page, at most 5.")] = 2,
    ext: Annotated[
        str, typer.Option(help="Only these types, such as pdf,zip. Default: common downloads.")
    ] = "",
    min_size: Annotated[int, typer.Option(help="Smallest file in bytes.")] = 0,
    max_size: Annotated[int, typer.Option(help="Largest file in bytes, 0 = no limit.")] = 0,
    max_pages: Annotated[int, typer.Option(help="Pages to read at most.")] = 200,
    queue: Annotated[bool, typer.Option("--queue", help="Download every file found.")] = False,
    dest: Annotated[str, typer.Option(help="Destination directory, with --queue.")] = "",
    as_json: AsJson = False,
) -> None:
    """Crawl one site for files. Shows what it finds; --queue downloads them."""
    body = {
        "url": url,
        "depth": depth,
        "extensions": [item for item in ext.split(",") if item.strip()],
        "min_size": min_size,
        "max_size": max_size,
        "max_pages": max_pages,
    }

    def run() -> dict[str, Any]:
        client = _client()
        result: dict[str, Any] = client.call("POST", "/grab-site", json=body)
        while result["status"] == "running":
            time.sleep(0.5)
            result = client.call("GET", f"/grab-site/{result['id']}")
        return result

    result = _guarded(run)
    if as_json:
        _print_json(result)
    else:
        table = Table("size", "file")
        for item in result["files"]:
            table.add_row(
                size(item["size"]) if item["size"] is not None else "?", escape(item["url"])
            )
        console.print(table)
        console.print(
            f"{len(result['files'])} files on {result['pages']} pages ({result['status']})",
            highlight=False,
        )
    if result["status"] == "failed":
        raise _fail(ClientError(result["error"] or "the grab failed"))
    if queue and result["files"]:
        links = [item["url"] for item in result["files"]]
        added = _guarded(
            lambda: _client().call("POST", "/batch", json={"urls": links, "dest_dir": dest})
        )
        console.print(f"added {len(added['ids'])} downloads", highlight=False)


@app.command()
def verify(
    download_id: DownloadId,
    checksum: Annotated[
        str, typer.Argument(help="sha256:HEX, or bare hex. Default: the stored one.")
    ] = "",
) -> None:
    """Check a finished file against a checksum. Exits 1 on a mismatch."""

    def run() -> dict[str, Any]:
        client = _client()
        path = f"/downloads/{client.resolve(download_id)}/verify"
        result: dict[str, Any] = client.call("POST", path, json={"checksum": checksum})
        return result

    result = _guarded(run)
    if result["ok"]:
        console.print(f"[green]ok[/green] {result['algo']} {result['actual']}", highlight=False)
        return
    console.print(f"[red]mismatch[/red] {result['algo']}", highlight=False)
    console.print(
        f"  expected {result['expected']}\n  actual   {result['actual']}", highlight=False
    )
    raise typer.Exit(code=1)


@app.command()
def rm(download_id: DownloadId) -> None:
    """Cancel a download and forget it. Finished files stay on disk."""

    def run() -> str:
        client = _client()
        full = client.resolve(download_id)
        client.call("DELETE", f"/downloads/{full}")
        return full

    console.print(f"removed {_guarded(run)[:ID_LENGTH]}", highlight=False)


def _print_warnings(row: dict[str, Any]) -> None:
    warning = row["warnings"].get("quality_degraded")
    if warning is None:
        return
    console.print("[yellow]quality_degraded[/yellow]")
    for item in warning["items"]:
        console.print(f"  {escape(item['title'] or row['filename'])}", highlight=False)
        console.print(f"    requested: {_describe(item['requested'])}", highlight=False)
        console.print(f"    delivered: {_describe(item['delivered'])}", highlight=False)
        for reason in item["reasons"]:
            console.print(f"    {escape(reason)}", highlight=False)
    for failure in warning["solver_failures"]:
        console.print(f"  solver: {escape(failure)}", highlight=False)


def _describe(media: dict[str, Any]) -> str:
    audio = {True: "audio", False: "no audio", None: "audio not specified"}[media["has_audio"]]
    height = f"{media['height']}p" if media["height"] else "any height"
    codecs = "/".join(codec for codec in (media["vcodec"], media["acodec"]) if codec)
    return ", ".join(part for part in (height, codecs, audio) if part)


@app.command()
def info(download_id: DownloadId, as_json: AsJson = False) -> None:
    """Show one download, including any warning."""

    def run() -> dict[str, Any]:
        client = _client()
        row: dict[str, Any] = client.call("GET", f"/downloads/{client.resolve(download_id)}")
        return row

    row = _guarded(run)
    if as_json:
        _print_json(row)
        return
    fields = ("id", "url", "status", "engine", "filename", "dest_dir", "connections")
    for name in fields:
        console.print(f"{name}: {escape(str(row[name]))}", highlight=False)
    console.print(f"progress: {progress(row)}", highlight=False)
    if row["error"]:
        console.print(f"error: {escape(row['error'])}", highlight=False)
    _print_swarm(row)
    _print_warnings(row)


def _print_swarm(row: dict[str, Any]) -> None:
    found = row.get("swarm") or {}
    for key, part in found.get("used", {}).items():
        kind = " (mirror)" if part.get("kind") == "mirror" else ""
        now = part.get("speed", 0) if row["status"] == "active" else 0
        rate = f", {size(now)}/s" if now else ""
        console.print(
            f"via {escape(part.get('name', key))}{kind}: {size(part['bytes'])}{rate}",
            highlight=False,
        )
    if found.get("reason"):
        why = SWARM_REASONS.get(found["reason"], found["reason"])
        console.print(f"one connection only: {escape(why)}", highlight=False)


SWARM_REASONS = {
    "no_hash": "guests cannot help: the server states no hash to check them by",
    "cors": "guests cannot help: the website does not let other pages read this file",
    "private_link": "guests cannot help: the link is private",
    "one_source": "no second connection qualifies",
    "shared_line": "the connections share one internet line",
    "vpn": "a VPN carries all traffic",
    "proxy": "a proxy is set",
    "single_use": "the link works only once",
    "small": "the file is small",
    "no_ranges": "the server cannot send parts of the file",
    "no_validator": "the server does not say which version the file is",
    "differs": "the connections see different files",
    "refused": "the server refused a connection",
    "redirect": "the link redirects too often",
    "unreachable": "a connection could not reach the server",
    "off": "switched off",
}
SOURCE_STATES = {
    "ok": "ready",
    "off": "off",
    "not_now": "not at this hour",
    "no_quota": "needs a quota",
    "quota_used": "quota used up",
    "failing": "unstable",
    "down": "not connected",
    "no_address": "no address",
    "no_route": "no internet route",
    "strict_filter": "blocked by rp_filter=1",
    "gone": "gone",
    "phone_off": "switched off on the phone",
    "phone_battery": "battery low",
    "phone_hot": "the phone is hot",
    "phone_roaming": "roaming",
    "phone_saver": "Data Saver is on",
    "phone_no_network": "no mobile data",
    "phone_quota": "the phone's limit is used up",
}


def _event_line(event: dict[str, Any]) -> str:
    short = str(event.get("id", ""))[:ID_LENGTH]
    name = event["event"].removeprefix("download.")
    if name == "progress":
        total = f" / {size(event['total'])}" if event["total"] else ""
        return f"{short} {size(event['done'])}{total} {size(event['speed'])}/s"
    return f"{short} {name} {event.get('error', '')}".rstrip()


@app.command()
def watch(
    download_id: Annotated[str, typer.Argument(help="Follow only this download.")] = "",
) -> None:
    """Follow live events. With an id, stop when that download finishes."""

    def run() -> None:
        client = _client()
        target = client.resolve(download_id) if download_id else ""
        if target:
            row = client.call("GET", f"/downloads/{target}")
            if row["status"] in ("completed", "failed", "canceled", "needs_refresh"):
                console.print(f"{target[:ID_LENGTH]} {row['status']}", highlight=False)
                return
        for event in client.events():
            if target and event.get("id") != target:
                continue
            console.print(escape(_event_line(event)), highlight=False)
            if target and event["event"] in FINISHED:
                return

    try:
        _guarded(run)
    except KeyboardInterrupt:
        raise typer.Exit from None


def _parse_value(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


@app.command()
def config(
    key: Annotated[str, typer.Argument(help="Setting name.")] = "",
    value: Annotated[str, typer.Argument(help="New value. Numbers parse as numbers.")] = "",
) -> None:
    """Show all settings, show one, or set one."""

    def run() -> dict[str, Any]:
        client = _client()
        if key and value:
            client.call("PUT", "/settings", json={key: _parse_value(value)})
        result: dict[str, Any] = client.call("GET", "/settings")
        return result

    settings = _guarded(run)
    if key and key not in settings:
        raise _fail(ClientError(f"no setting named '{key}'"))
    for name in [key] if key else sorted(settings):
        console.print(f"{name} = {json.dumps(settings[name])}", highlight=False, markup=False)


sources_app = typer.Typer(
    no_args_is_help=False, invoke_without_command=True, help="Internet connections for Swarm."
)
app.add_typer(sources_app, name="sources")


def _source_key(state: dict[str, Any], name: str) -> str:
    for row in state["sources"]:
        if name in (row["name"], row["key"]):
            return str(row["key"])
    raise _fail(ClientError(f"no connection named '{name}'"))


@sources_app.callback()
def sources_list(context: typer.Context, as_json: AsJson = False) -> None:
    """List the connections, and whether downloads use more than one now."""
    if context.invoked_subcommand is not None:
        return
    state: dict[str, Any] = _guarded(lambda: _client().call("GET", "/sources"))
    if as_json:
        _print_json(state)
        return
    table = Table("name", "kind", "state", "speed", "used", "quota")
    for row in state["sources"]:
        notes = [SOURCE_STATES.get(row["state"], row["state"])]
        notes += ["main"] if row["primary"] else []
        notes += ["metered"] if row["metered"] else []
        phone = row.get("phone") or {}
        notes += [phone["network"]] if phone.get("network") else []
        notes += [f"battery {phone['battery']}%"] if phone.get("battery") is not None else []
        notes += [f"same line as {row['shares_line_with']}"] if row["shares_line_with"] else []
        rule = row["rule"]
        quota = f"{size(rule['quota'])} per {rule['period']}" if rule["quota"] else "-"
        table.add_row(
            escape(row["name"]),
            row["kind"],
            escape(", ".join(notes)),
            f"{size(row['speed'])}/s",
            size(row["used"]),
            quota,
        )
    console.print(table)
    why = SWARM_REASONS.get(state["reason"], state["reason"])
    console.print(f"mode {state['mode']}: " + ("several connections" if state["active"] else why))
    console.print("mirrors: " + ("used when a site names them" if state["mirrors"] else "off"))


@sources_app.command("mode")
def sources_mode(mode: Annotated[str, typer.Argument(help="auto, always, or off.")]) -> None:
    """auto: two unmetered lines or more. always: any two you allow. off: never."""
    _guarded(lambda: _client().call("PUT", "/sources", json={"mode": mode}))


@sources_app.command("mirrors")
def sources_mirrors(mode: Annotated[str, typer.Argument(help="on or off.")]) -> None:
    """Fetch large files from the mirrors a site names, too, when a hash can prove them."""
    if mode not in ("on", "off"):
        raise _fail(ClientError("use on or off"))
    _guarded(lambda: _client().call("PUT", "/sources", json={"mirrors": mode == "on"}))


@sources_app.command("set")
def sources_set(
    name: str,
    enabled: Annotated[bool | None, typer.Option("--on/--off")] = None,
    metered: Annotated[bool | None, typer.Option("--metered/--unmetered")] = None,
    quota: Annotated[str, typer.Option(help="Such as 5G; 0 for none.")] = "",
    period: Annotated[str, typer.Option(help="day, month, or none.")] = "",
    cap: Annotated[str, typer.Option(help="Most per second, such as 2M; 0 for none.")] = "",
    priority: Annotated[int | None, typer.Option(help="0-9; lower ones only help out.")] = None,
    max_share: Annotated[
        float | None, typer.Option(help="Share of one file for a metered one, 0-1.")
    ] = None,
) -> None:
    """Change the rules of one connection. They follow the device, not its name."""
    given = {
        "enabled": enabled,
        "metered": metered,
        "quota": parse_size(quota) if quota else None,
        "period": period or None,
        "cap": parse_size(cap) if cap else None,
        "priority": priority,
        "max_share": max_share,
    }
    rule = {key: value for key, value in given.items() if value is not None}
    if not rule:
        raise typer.BadParameter("nothing to change")

    def work() -> None:
        client = _client()
        key = _source_key(client.call("GET", "/sources"), name)
        client.call("PUT", "/sources", json={"rules": {key: rule}})

    _guarded(work)


@sources_app.command("reset")
def sources_reset(name: str) -> None:
    """Count this connection's quota from zero again."""

    def work() -> None:
        client = _client()
        client.call("POST", f"/sources/{_source_key(client.call('GET', '/sources'), name)}/reset")

    _guarded(work)


token_app = typer.Typer(
    invoke_without_command=True, help="Tokens for other programs, such as a dashboard."
)
app.add_typer(token_app, name="token")


@token_app.callback()
def token_list(context: typer.Context, as_json: AsJson = False) -> None:
    """List the tokens. They open only /v1, described in docs/API.md."""
    if context.invoked_subcommand:
        return
    rows: list[dict[str, Any]] = _guarded(lambda: _client().call("GET", "/tokens"))
    if as_json:
        _print_json(rows)
        return
    if not rows:
        console.print("No tokens. Make one with `sayl token create NAME`.")
        return
    table = Table("name", "may", "created", "last used")
    for row in rows:
        may = "read and control" if row["scope"] == "control" else "read"
        table.add_row(
            escape(row["name"]), may, row["created_at"][:10], (row["last_used"] or "never")[:10]
        )
    console.print(table)


@token_app.command("create")
def token_create(
    name: Annotated[str, typer.Argument(help="Which program it is for.")],
    control: Annotated[
        bool, typer.Option("--control", help="Also let it add, pause and resume downloads.")
    ] = False,
) -> None:
    """Make a token and print it, once. Without --control it may only read."""
    body = {"name": name, "scope": "control" if control else "read"}
    row = _guarded(lambda: _client().call("POST", "/tokens", json=body))
    print(row["token"])  # Alone on stdout, for scripts.
    typer.echo("Copy it now: it cannot be shown again.", err=True)


@token_app.command("revoke")
def token_revoke(name: str) -> None:
    """Make a token stop working, at once."""

    def work() -> None:
        client = _client()
        found = [row["id"] for row in client.call("GET", "/tokens") if row["name"] == name]
        if not found:
            raise ClientError(f"no token named '{name}'")
        client.call("DELETE", f"/tokens/{found[0]}")

    _guarded(work)


phone_app = typer.Typer(invoke_without_command=True, help="Paired phones, and the links they send.")
app.add_typer(phone_app, name="phone")
PHONE_PROBLEMS = {
    "no_network": "This computer is not on a local network a phone could join.",
    "port": "Another program uses the port for phones (phone_port in config.toml).",
    "too_many_phones": "Too many phones are paired. Remove one first.",
}


def _phone_id(state: dict[str, Any], name: str) -> str:
    hits = [p["id"] for p in state["phones"] if p["id"].startswith(name) or p["name"] == name]
    if len(hits) != 1:
        raise ClientError(f"{'no' if not hits else 'more than one'} phone matches {name}")
    return str(hits[0])


@phone_app.callback()
def phone_list(context: typer.Context, as_json: AsJson = False) -> None:
    """Paired phones, and the links that wait for an answer."""
    if context.invoked_subcommand:
        return
    state: dict[str, Any] = _guarded(lambda: _client().call("GET", "/phones"))
    if as_json:
        print(json.dumps(state, indent=2))
        return
    if not state["phones"]:
        console.print("No phone is paired. Pair one with `sayl phone pair`.")
    for phone in state["phones"]:
        console.print(
            f"[bold]{escape(phone['name'])}[/]  {phone['id'][:8]}  "
            f"{'connected' if phone['connected'] else 'not connected'}, links "
            f"{'start at once' if phone['auto_start'] else 'ask here first'}"
        )
    if state["phones"] and state["problem"]:
        console.print(PHONE_PROBLEMS.get(state["problem"], state["problem"]))
    for link in state["links"]:
        console.print(f"waiting  {link['id'][:8]}  {escape(link['phone'])}  {escape(link['url'])}")


@phone_app.command("pair")
def phone_pair() -> None:
    """Show a QR code for the Sayl Helper app, and wait until a phone used it."""

    def begin() -> dict[str, Any]:
        try:
            offer: dict[str, Any] = _client().call("POST", "/phones/pairing")
            return offer
        except ClientError as error:
            raise ClientError(PHONE_PROBLEMS.get(str(error), str(error))) from error

    offer = _guarded(begin)
    print(_qr_text(offer["qr"]))
    console.print("Scan this with Sayl Helper within five minutes. Ctrl+C cancels.")

    def wait() -> dict[str, Any] | None:
        client = _client()
        try:
            while True:
                time.sleep(1)
                state = _phones(client)
                if state["pairing_until"] is None:
                    newest = max(state["phones"], key=lambda p: p["paired_at"], default=None)
                    fresh = newest and _seconds(newest["paired_at"]) >= offer["expires_at"] - 300
                    return newest if fresh else None
        except KeyboardInterrupt:
            client.call("DELETE", "/phones/pairing")
            raise typer.Exit(130) from None

    phone = _guarded(wait)
    if phone is None:
        Console(stderr=True).print("No phone was paired. Run it again for a new code.")
        raise typer.Exit(1)
    console.print(f"Paired with {escape(phone['name'])}.")


guest_app = typer.Typer(invoke_without_command=True, help="Friends whose browsers help.")
app.add_typer(guest_app, name="guest")
GUEST_PROBLEMS = {
    "no_network": "This computer is not on a local network a guest could join.",
    "port": "Another program uses the port for guests (guest_port in config.toml).",
}


def _guest_id(state: dict[str, Any], name: str) -> str:
    hits = [g["id"] for g in state["guests"] if g["id"] == name or g["name"] == name]
    if len(hits) != 1:
        raise ClientError(f"no guest is called {name}")
    return str(hits[0])


@guest_app.callback()
def guest_list(context: typer.Context, as_json: AsJson = False) -> None:
    """Who is helping now."""
    if context.invoked_subcommand:
        return
    state: dict[str, Any] = _guarded(lambda: _client().call("GET", "/guests"))
    if as_json:
        print(json.dumps(state, indent=2))
        return
    if not state["open"]:
        console.print("Guest mode is off. Start it with `sayl guest invite`.")
        return
    for guest in state["guests"]:
        console.print(
            f"[bold]{escape(guest['name'])}[/]  {guest['address']}  "
            f"{'connected' if guest['connected'] else 'away'}, "
            f"{size(guest['used'])} of {size(guest['quota'])}"
        )
    if not state["guests"]:
        console.print("Nobody is helping yet.")
    for url in state["urls"]:
        console.print(f"invitation  {url}", soft_wrap=True)


@guest_app.command("invite")
def guest_invite(
    quota: Annotated[str, typer.Option(help="What each guest may bring, such as 500M.")] = "1G",
) -> None:
    """Show a QR code. Whoever opens it within ten minutes can help from their browser."""

    def begin() -> dict[str, Any]:
        try:
            state: dict[str, Any] = _client().call(
                "POST", "/guests", json={"quota": parse_size(quota)}
            )
            return state
        except ClientError as error:
            raise ClientError(GUEST_PROBLEMS.get(str(error), str(error))) from error

    state = _guarded(begin)
    print(_qr_text(state["qr"]))
    for url in state["urls"]:
        console.print(url, soft_wrap=True)
    console.print("Guests must be on this network. They see the links they help with.")


@guest_app.command("quota")
def guest_quota(name: str, quota: str) -> None:
    """Change what a guest may bring in all."""

    def work() -> None:
        client = _client()
        key = _guest_id(client.call("GET", "/guests"), name)
        client.call("PATCH", f"/guests/{key}", json={"quota": parse_size(quota)})

    _guarded(work)


@guest_app.command("kick")
def guest_kick(name: str) -> None:
    """Send a guest away. The open invitation ends too."""

    def work() -> None:
        client = _client()
        client.call("DELETE", f"/guests/{_guest_id(client.call('GET', '/guests'), name)}")

    _guarded(work)


@guest_app.command("stop")
def guest_stop() -> None:
    """Everybody out, and stop listening."""
    _guarded(lambda: _client().call("DELETE", "/guests"))


def _phones(client: Client) -> dict[str, Any]:
    state: dict[str, Any] = client.call("GET", "/phones")
    return state


def _seconds(moment: str) -> float:
    """The API's times are UTC, with or without saying so."""
    value = datetime.fromisoformat(moment)
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


def _qr_text(rows: list[str]) -> str:
    """Two rows per line, light on dark, with the empty border scanners need."""
    side = len(rows) + 8
    padded = ["0" * side] * 4 + [f"0000{row}0000" for row in rows] + ["0" * side] * 5
    blocks = {"00": "█", "01": "▀", "10": "▄", "11": " "}
    return "\n".join(
        "".join(blocks[a + b] for a, b in zip(padded[i], padded[i + 1], strict=True))
        for i in range(0, len(padded) - 1, 2)
    )


@phone_app.command("set")
def phone_set(
    phone: Annotated[str, typer.Argument(help="Its name, or the start of its id.")],
    auto: Annotated[
        bool | None, typer.Option("--auto/--ask", help="Start its links at once, or ask first.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Call it something else.")] = None,
) -> None:
    """Change what a paired phone is called, and whether its links start at once."""

    def change() -> None:
        client = _client()
        body = {"auto_start": auto, "name": name}
        client.call("PATCH", f"/phones/{_phone_id(_phones(client), phone)}", json=body)

    _guarded(change)


@phone_app.command("rm")
def phone_remove(phone: Annotated[str, typer.Argument(help="Its name or id.")]) -> None:
    """Unpair a phone. It is disconnected at once."""

    def remove() -> None:
        client = _client()
        client.call("DELETE", f"/phones/{_phone_id(_phones(client), phone)}")

    _guarded(remove)


@phone_app.command("accept")
def phone_accept() -> None:
    """Download every link that waits."""

    def accept() -> int:
        client = _client()
        ids = [link["id"] for link in _phones(client)["links"]]
        return int(client.call("POST", "/phones/links/accept", json={"ids": ids})["added"])

    console.print(f"{_guarded(accept)} added")


settings_app = typer.Typer(no_args_is_help=True, help="Export or import your settings.")
app.add_typer(settings_app, name="settings")


def _write_export(document: dict[str, Any], file: Path | None, done: str) -> None:
    text = json.dumps(document, indent=1, ensure_ascii=False)
    if file is None:
        print(text)
        return
    file.write_text(text + "\n")
    console.print(done, highlight=False)


def _read_json(file: Path) -> Any:
    try:
        return json.loads(file.read_text())
    except (OSError, ValueError) as error:
        raise _fail(ClientError(f"cannot read {file}: {error}")) from error


@settings_app.command("export")
def settings_export(
    file: Annotated[Path | None, typer.Argument(help="Write here instead of stdout.")] = None,
) -> None:
    """Export preferences, categories, and schedules, without logins or passwords."""
    document = _guarded(lambda: _client().call("GET", "/settings/export"))
    _write_export(document, file, "exported your settings")


@settings_app.command("import")
def settings_import(file: Path) -> None:
    """Apply an export: adds and updates, never deletes."""
    document = _read_json(file)
    done = _guarded(lambda: _client().call("POST", "/settings/import", json=document))
    console.print(
        f"applied {done['settings']} settings, {done['categories']} categories, "
        f"{done['schedules']} schedules",
        highlight=False,
    )
    if done["switched_off"]:
        console.print(
            f"[yellow]{done['switched_off']} schedules run a command and arrived switched off. "
            "Check them with `sayl schedule ls`.[/yellow]"
        )


queue_app = typer.Typer(no_args_is_help=True, help="Start or stop the queue.")
app.add_typer(queue_app, name="queue")


def _print_queue(state: dict[str, Any]) -> None:
    console.print("running" if state["running"] else "stopped", highlight=False)
    if state["running"] and state["waiting"]:
        console.print("waiting for the timetable or the power: `sayl power` says why")
    if state["post_action_pending"]:
        console.print("a post action is counting down: `sayl queue cancel` stops it")
    elif state["post_action_armed"]:
        console.print("a post action runs when the queue is empty")


@queue_app.command("status")
def queue_status() -> None:
    """Show whether the queue runs, and any post action."""
    _print_queue(_guarded(lambda: _client().call("GET", "/queue")))


@queue_app.command("start")
def queue_start() -> None:
    """Start queued downloads, and resume the ones `sayl queue stop` paused."""
    _print_queue(_guarded(lambda: _client().call("POST", "/queue/start")))


@queue_app.command("stop")
def queue_stop() -> None:
    """Start nothing new and pause running downloads. Captured streams keep going."""
    _print_queue(_guarded(lambda: _client().call("POST", "/queue/stop")))


@queue_app.command("cancel")
def queue_cancel() -> None:
    """Cancel a shutdown, suspend, or command before it runs."""
    _print_queue(_guarded(lambda: _client().call("POST", "/queue/post-action/cancel")))


schedule_app = typer.Typer(no_args_is_help=True, help="Cron schedules for the queue.")
app.add_typer(schedule_app, name="schedule")


@schedule_app.command("ls")
def schedule_list(as_json: AsJson = False) -> None:
    """List schedules and when each runs next."""
    rows: list[dict[str, Any]] = _guarded(lambda: _client().call("GET", "/schedules"))
    if as_json:
        _print_json(rows)
        return
    table = Table("id", "name", "cron", "action", "after", "next run")
    for row in rows:
        action = row["action"]
        if action == "speed_limit":
            action += f" {size(row['params'].get('limit', 0))}/s"
        table.add_row(
            row["id"][:ID_LENGTH],
            escape(row["name"]),
            row["cron"],
            action,
            row["post_action"],
            row["next_run"] or "disabled",
        )
    console.print(table)


@schedule_app.command("add")
def schedule_add(
    name: str,
    cron: Annotated[str, typer.Argument(help="Five crontab fields, such as '0 2 * * *'.")],
    action: Annotated[str, typer.Argument(help="start_queue, stop_queue, or speed_limit.")],
    limit: Annotated[int, typer.Option(help="For speed_limit: bytes per second, 0 = none.")] = 0,
    after: Annotated[
        str,
        typer.Option(
            help="For start_queue, once the queue is empty: shutdown, suspend, or command."
        ),
    ] = "none",
    command: Annotated[
        str, typer.Option(help="For --after command: the program and arguments.")
    ] = "",
) -> None:
    """Add a schedule."""
    params: dict[str, Any] = {}
    if action == "speed_limit":
        params["limit"] = limit
    if command:
        params["command"] = command
    body = {"name": name, "cron": cron, "action": action, "params": params, "post_action": after}
    row = _guarded(lambda: _client().call("POST", "/schedules", json=body))
    console.print(f"added {row['id'][:ID_LENGTH]}, next run {row['next_run']}", highlight=False)


def _schedule_id(client: Client, prefix: str) -> str:
    matches = [r["id"] for r in client.call("GET", "/schedules") if r["id"].startswith(prefix)]
    if len(matches) != 1:
        raise ClientError(f"{len(matches)} schedules start with {prefix!r}")
    return str(matches[0])


@schedule_app.command("rm")
def schedule_remove(schedule_id: str) -> None:
    """Delete a schedule."""

    def run() -> str:
        client = _client()
        full = _schedule_id(client, schedule_id)
        client.call("DELETE", f"/schedules/{full}")
        return full

    console.print(f"removed {_guarded(run)[:ID_LENGTH]}", highlight=False)


@schedule_app.command("run")
def schedule_run(schedule_id: str) -> None:
    """Do what a schedule does, now."""

    def run() -> str:
        client = _client()
        full = _schedule_id(client, schedule_id)
        client.call("POST", f"/schedules/{full}/run")
        return full

    console.print(f"ran {_guarded(run)[:ID_LENGTH]}", highlight=False)


power_app = typer.Typer(
    invoke_without_command=True, help="Download windows, power cuts, and the battery."
)
app.add_typer(power_app, name="power")
cuts_app = typer.Typer(no_args_is_help=True, help="When the power is cut.")
power_app.add_typer(cuts_app, name="cut")
windows_app = typer.Typer(no_args_is_help=True, help="Hours with rules of their own.")
power_app.add_typer(windows_app, name="window")

POWER_HOLDS = {
    "": "downloads may run",
    "cut": "waiting: power cut",
    "power_out": "waiting: the power is not back yet",
    "low_battery": "waiting: the battery is low",
    "battery": "waiting: on battery",
    "window": "waiting: outside the download windows",
    "connection": "waiting: the main connection may not be used at this hour",
}
WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Days = Annotated[
    str, typer.Option(help="Such as mon,wed or sun-thu. Every day if left out.", show_default=False)
]
Hours = Annotated[str, typer.Argument(help="From-to on the clock, such as 18:00-20:00.")]


def parse_days(text: str) -> list[str]:
    """mon,wed or sun-thu, which may run through the weekend."""
    if not text:
        return list(WEEK)
    days: list[str] = []
    for part in text.lower().split(","):
        first, _, last = part.strip().partition("-")
        last = last or first
        if first not in WEEK or last not in WEEK:
            raise typer.BadParameter(f"not a day: {part.strip()!r} (try mon,wed or sun-thu)")
        start = WEEK.index(first)
        days += [WEEK[(start + n) % 7] for n in range((WEEK.index(last) - start) % 7 + 1)]
    return [day for day in WEEK if day in days]


def parse_hours(text: str) -> dict[str, str]:
    match = re.fullmatch(r"(\d{1,2}:\d\d)\s*-\s*(\d{1,2}:\d\d)", text.strip())
    if match is None:
        raise typer.BadParameter(f"not a time from-to: {text!r} (try 18:00-20:00)")
    return {"start": match[1].zfill(5), "end": match[2].zfill(5)}


def _clock(stamp: float) -> str:
    when = datetime.fromtimestamp(stamp).astimezone()
    return (
        f"{when:%H:%M}" if when.date() == datetime.now().astimezone().date() else f"{when:%a %H:%M}"
    )


def _rules(row: dict[str, Any]) -> str:
    if not row["downloads"]:
        return "no downloads"
    limit = row["speed_limit"]
    speed = "usual speed" if limit is None else f"{size(limit)}/s" if limit else "full speed"
    sources = row["sources"]
    return f"{speed}, " + (
        f"{sources} connections" if isinstance(sources, str) else "only " + ", ".join(sources)
    )


def _change_power(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    def work() -> dict[str, Any]:
        client = _client()
        timetable = client.call("GET", "/power")["timetable"]
        change(timetable)
        result: dict[str, Any] = client.call("PUT", "/power", json=timetable)
        return result

    return _guarded(work)


def _print_power(state: dict[str, Any]) -> None:
    now = state["state"]
    line = POWER_HOLDS.get(now["hold"], now["hold"])
    if now["hold"] and now["until"]:
        line += f", until {_clock(now['until'])}"
    if now["anyway"]:
        line += " (downloading anyway)"
    console.print(line, highlight=False)
    if now["next_cut"]:
        console.print(f"next cut: {_clock(now['next_cut'])}", highlight=False)
    if now["on_battery"] is not None:
        charge = "" if now["battery_percent"] is None else f", {now['battery_percent']}%"
        console.print(
            f"{'on battery' if now['on_battery'] else 'on mains'}{charge}", highlight=False
        )


@power_app.callback()
def power_status(context: typer.Context, as_json: AsJson = False) -> None:
    """Show whether downloads wait, and the windows and cuts."""
    if context.invoked_subcommand is not None:
        return
    state: dict[str, Any] = _guarded(lambda: _client().call("GET", "/power"))
    if as_json:
        _print_json(state)
        return
    _print_power(state)
    timetable = state["timetable"]
    table = Table("id", "what", "name", "when", "rules")
    for kind, rows in (("window", timetable["windows"]), ("cut", timetable["cuts"])):
        for row in rows:
            days = row.get("date") or (
                "every day" if len(row["days"]) == 7 else ",".join(row["days"])
            )
            table.add_row(
                row["id"][:ID_LENGTH],
                kind if row["enabled"] else f"{kind} (off)",
                escape(row["name"]),
                f"{days} {row['start']}-{row['end']}",
                escape(_rules(row)) if kind == "window" else "",
            )
    if table.row_count:
        console.print(table)
    if timetable["windows"]:
        console.print(f"outside the windows: {_rules(timetable['outside'])}", highlight=False)
    for provider in state["providers"]:
        what = provider["error"] or f"{provider['cuts']} cuts"
        console.print(f"from {provider['name']}: {what}", highlight=False, markup=False)


@power_app.command("set")
def power_set(
    before: Annotated[int | None, typer.Option(help="Minutes to pause before a cut.")] = None,
    after: Annotated[int | None, typer.Option(help="Minutes to wait after a cut.")] = None,
    on_battery: Annotated[bool | None, typer.Option("--pause-on-battery/--run-on-battery")] = None,
    low_battery: Annotated[
        bool | None, typer.Option("--pause-on-low-battery/--run-on-low-battery")
    ] = None,
    low_percent: Annotated[int | None, typer.Option(help="What counts as low.")] = None,
    outside: Annotated[
        str, typer.Option(help="Outside the windows: run or pause.", show_default=False)
    ] = "",
    outside_limit: Annotated[
        str, typer.Option(help="Speed outside the windows, such as 500K, 0, or usual.")
    ] = "",
    outside_sources: Annotated[
        str, typer.Option(help="Outside the windows: all, unmetered, or keys with commas.")
    ] = "",
) -> None:
    """Change how Sayl acts around cuts, on battery, and outside the windows."""
    given = {
        "before_minutes": before,
        "after_minutes": after,
        "pause_on_battery": on_battery,
        "pause_on_low_battery": low_battery,
        "low_battery_percent": low_percent,
    }
    changes = {key: value for key, value in given.items() if value is not None}
    rules: dict[str, Any] = {}
    if outside:
        if outside not in ("run", "pause"):
            raise typer.BadParameter("--outside is run or pause")
        rules["downloads"] = outside == "run"
    if outside_limit:
        rules["speed_limit"] = parse_limit(outside_limit)
    if outside_sources:
        rules["sources"] = parse_sources(outside_sources)
    if not changes and not rules:
        raise typer.BadParameter("nothing to change")

    def change(timetable: dict[str, Any]) -> None:
        timetable.update(changes)
        timetable["outside"].update(rules)

    _print_power(_change_power(change))


def parse_limit(text: str) -> int | None:
    return None if text == "usual" else parse_size(text)


def parse_sources(text: str) -> str | list[str]:
    return text if text in ("all", "unmetered") else [part.strip() for part in text.split(",")]


@power_app.command("anyway")
def power_anyway(
    off: Annotated[bool, typer.Option("--off", help="Wait again after all.")] = False,
) -> None:
    """Download now although Sayl waits. The next cut or window counts again."""
    _print_power(_guarded(lambda: _client().call("POST", "/power/anyway", json={"on": not off})))


@cuts_app.command("add")
def cut_add(
    hours: Hours,
    days: Days = "",
    date: Annotated[str, typer.Option(help="Only on this date, YYYY-MM-DD.")] = "",
    name: str = "",
) -> None:
    """Add a cut, every week or on one date."""
    if days and date:
        raise typer.BadParameter("give --days or --date, not both")
    cut = {
        **parse_hours(hours),
        "name": name,
        "date": date,
        "days": [] if date else parse_days(days),
    }
    _print_power(_change_power(lambda timetable: timetable["cuts"].append(cut)))


@cuts_app.command("import")
def cut_import(
    file: Annotated[Path, typer.Argument(help="A calendar (.ics) or Sayl's JSON.")],
    replace: Annotated[bool, typer.Option("--replace", help="Drop the present cuts.")] = False,
) -> None:
    """Add the cuts in a file. A file with a mistake changes nothing."""

    def work() -> dict[str, Any]:
        try:
            text = file.read_text()
        except (OSError, UnicodeDecodeError) as error:
            raise ClientError(f"cannot read {file}") from error
        body = {"text": text, "replace": replace}
        result: dict[str, Any] = _client().call("POST", "/power/import", json=body)
        return result

    done = _guarded(work)
    console.print(f"added {done['added']}, passed over {done['skipped']}", highlight=False)


def _remove_entry(kind: str, prefix: str) -> None:
    def change(timetable: dict[str, Any]) -> None:
        found = [row for row in timetable[kind] if row["id"].startswith(prefix)]
        if len(found) != 1:
            raise ClientError(f"{len(found)} {kind} start with {prefix!r}")
        timetable[kind].remove(found[0])

    _print_power(_change_power(change))


@cuts_app.command("rm")
def cut_remove(cut_id: str) -> None:
    """Remove a cut."""
    _remove_entry("cuts", cut_id)


@cuts_app.command("clear")
def cut_clear() -> None:
    """Remove every cut of your own. Those from other programs stay."""
    _print_power(_change_power(lambda timetable: timetable["cuts"].clear()))


@windows_app.command("add")
def window_add(
    hours: Hours,
    days: Days = "",
    name: str = "",
    limit: Annotated[str, typer.Option(help="Such as 2M, 0 for full speed, or usual.")] = "usual",
    sources: Annotated[
        str, typer.Option(help="all, unmetered, or keys from `sayl sources --json`, with commas.")
    ] = "all",
    no_downloads: Annotated[bool, typer.Option("--no-downloads", help="Pause in it.")] = False,
) -> None:
    """Add a window, such as a night bundle. The first one that fits counts."""
    window = {
        **parse_hours(hours),
        "days": parse_days(days),
        "name": name,
        "downloads": not no_downloads,
        "speed_limit": parse_limit(limit),
        "sources": parse_sources(sources),
    }
    _print_power(_change_power(lambda timetable: timetable["windows"].append(window)))


@windows_app.command("rm")
def window_remove(window_id: str) -> None:
    """Remove a window."""
    _remove_entry("windows", window_id)


after_app = typer.Typer(
    invoke_without_command=True, help="After a download: checksums, unpacking, and sorting."
)
app.add_typer(after_app, name="after")
rules_app = typer.Typer(no_args_is_help=True, help="Which folder a finished file belongs in.")
after_app.add_typer(rules_app, name="rule")
RULES_FORMAT = "sayl-rules"
OUTCOMES = {
    "move": "",
    "no_rule": "no rule fits",
    "chosen": "stays: its folder was chosen for it",
    "there": "already there",
    "missing": "no longer on the disk",
    "not_one_file": "stays: not a single file",
    "torrent": "stays: a torrent may still share it",
}


def _change_after(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    def work() -> dict[str, Any]:
        client = _client()
        options = client.call("GET", "/after")["options"]
        change(options)
        result: dict[str, Any] = client.call("PUT", "/after", json=options)
        return result

    return _guarded(work)


def _conditions(when: dict[str, Any]) -> str:
    parts = [", ".join(when["types"]), ", ".join(when["sites"])]
    parts += [f"name ~ {when['name']}" if when["name"] else ""]
    parts += [f"from {size(when['min_size'])}" if when["min_size"] else ""]
    parts += [f"up to {size(when['max_size'])}" if when["max_size"] else ""]
    return "; ".join(part for part in parts if part)


def _print_after(state: dict[str, Any]) -> None:
    options = state["options"]
    for name, on in (
        ("look for published checksums", options["find_checksums"]),
        ("unpack archives", options["extract"]),
        ("then put the archive into the trash", options["trash_archive"]),
    ):
        console.print(f"{name}: {'on' if on else 'off'}", highlight=False)
    if state["needs"]:
        needed = ", ".join(f"{ending} ({what})" for ending, what in state["needs"].items())
        console.print(f"cannot unpack: {needed}", highlight=False, markup=False)
    if state["waiting"]:
        console.print(f"working: {state['waiting']} left", highlight=False)
    if options["rules"]:
        table = Table("id", "name", "when", "folder")
        for row in options["rules"]:
            table.add_row(
                row["id"][:ID_LENGTH] + ("" if row["enabled"] else " (off)"),
                escape(row["name"]),
                escape(_conditions(row["when"])),
                escape(row["move_to"]),
            )
        console.print(table)


@after_app.callback()
def after_status(context: typer.Context, as_json: AsJson = False) -> None:
    """Show what Sayl does with a finished download."""
    if context.invoked_subcommand is not None:
        return
    state: dict[str, Any] = _guarded(lambda: _client().call("GET", "/after"))
    if as_json:
        _print_json(state)
    else:
        _print_after(state)


@after_app.command("set")
def after_set(
    find_checksums: Annotated[
        bool | None, typer.Option("--find-checksums/--no-find-checksums")
    ] = None,
    unpack: Annotated[bool | None, typer.Option("--unpack/--no-unpack")] = None,
    trash: Annotated[bool | None, typer.Option("--trash-archive/--keep-archive")] = None,
) -> None:
    """Switch the steps on or off."""
    given = {"find_checksums": find_checksums, "extract": unpack, "trash_archive": trash}
    changes = {key: value for key, value in given.items() if value is not None}
    if not changes:
        raise typer.BadParameter("nothing to change")
    _print_after(_change_after(lambda options: options.update(changes)))


@rules_app.command("add")
def rule_add(
    folder: Annotated[str, typer.Argument(help="Such as ~/ISOs.")],
    types: Annotated[str, typer.Option("--type", help="File endings, such as iso,img.")] = "",
    sites: Annotated[str, typer.Option("--site", help="Such as debian.org,kernel.org.")] = "",
    pattern: Annotated[str, typer.Option(help="A regular expression for the name.")] = "",
    min_size: Annotated[str, typer.Option(help="Such as 500M.")] = "",
    max_size: Annotated[str, typer.Option(help="Such as 2G.")] = "",
    name: str = "",
    first: Annotated[bool, typer.Option("--first", help="Before the other rules.")] = False,
) -> None:
    """Add a sorting rule. The first one that fits counts."""
    when = {
        "types": [item for item in types.split(",") if item.strip()],
        "sites": [item for item in sites.split(",") if item.strip()],
        "name": pattern,
        "min_size": parse_size(min_size) if min_size else 0,
        "max_size": parse_size(max_size) if max_size else 0,
    }
    # The shell has already made ~ into the home folder; a folder without either is from here.
    chosen = folder if folder.startswith(("~/", "/")) else str(Path(folder).absolute())
    rule = {"name": name, "when": when, "move_to": chosen}

    def change(options: dict[str, Any]) -> None:
        options["rules"].insert(0 if first else len(options["rules"]), rule)

    _print_after(_change_after(change))


@rules_app.command("rm")
def rule_remove(rule_id: str) -> None:
    """Remove a rule. Files that it moved stay where they are."""

    def change(options: dict[str, Any]) -> None:
        found = [row for row in options["rules"] if row["id"].startswith(rule_id)]
        if len(found) != 1:
            raise ClientError(f"{len(found)} rules start with {rule_id!r}")
        options["rules"].remove(found[0])

    _print_after(_change_after(change))


def _read_rules(file: Path) -> list[Any]:
    try:
        document = json.loads(file.read_text())
    except (OSError, ValueError) as error:
        raise ClientError(f"cannot read {file}") from error
    if not isinstance(document, dict) or document.get("format") != RULES_FORMAT:
        raise ClientError("not a Sayl rules file")
    if document.get("version") != 1 or not isinstance(document.get("rules"), list):
        raise ClientError("unsupported rules file")
    return list(document["rules"])


@rules_app.command("import")
def rule_import(
    file: Annotated[Path, typer.Argument(help="See docs/RULES.md.")],
    replace: Annotated[bool, typer.Option("--replace", help="Drop the present rules.")] = False,
) -> None:
    """Add the rules in a file after the present ones. A mistake in it changes nothing."""

    def change(options: dict[str, Any]) -> None:
        options["rules"] = ([] if replace else options["rules"]) + _read_rules(file)

    _print_after(_change_after(change))


@rules_app.command("export")
def rule_export() -> None:
    """Print the rules as a file for `import`."""
    options = _guarded(lambda: _client().call("GET", "/after"))["options"]
    rules = [{key: value for key, value in row.items() if key != "id"} for row in options["rules"]]
    _print_json({"format": RULES_FORMAT, "version": 1, "rules": rules})


@after_app.command("preview")
def after_preview(
    file: Annotated[
        Path | None, typer.Argument(help="A rules file to try. Default: the saved rules.")
    ] = None,
    as_json: AsJson = False,
) -> None:
    """Show what the rules would do to finished downloads. Nothing moves."""

    def work() -> list[dict[str, Any]]:
        rules = None if file is None else _read_rules(file)
        rows: list[dict[str, Any]] = _client().call("POST", "/after/preview", json={"rules": rules})
        return rows

    rows = _guarded(work)
    if as_json:
        _print_json(rows)
        return
    table = Table("id", "file", "rule", "result")
    for row in rows:
        table.add_row(
            row["id"][:ID_LENGTH],
            escape(row["filename"]),
            escape(row["rule"]),
            escape(row["to"] if row["outcome"] == "move" else OUTCOMES[row["outcome"]]),
        )
    console.print(table)
    slow = sorted({name for row in rows for name in row["slow"]})
    if slow:
        console.print(f"passed over, too slow: {', '.join(slow)}", highlight=False, markup=False)


@after_app.command("sort")
def after_sort() -> None:
    """Move the finished downloads that `preview` lists."""

    def work() -> int:
        client = _client()
        rows = client.call("POST", "/after/preview", json={})
        ids = [row["id"] for row in rows if row["outcome"] == "move"]
        client.call("POST", "/after/sort", json={"ids": ids})
        return len(ids)

    console.print(f"moving {_guarded(work)} files; see `sayl after log`", highlight=False)


@after_app.command("log")
def after_log(as_json: AsJson = False) -> None:
    """What was done to finished files, newest first."""
    rows: list[dict[str, Any]] = _guarded(lambda: _client().call("GET", "/after/journal"))
    if as_json:
        _print_json(rows)
        return
    table = Table("id", "what", "state", "from", "to")
    for row in rows:
        table.add_row(
            str(row["id"]),
            row["action"],
            row["state"],
            escape(row["source"]),
            escape(row["error"] or row["target"]),
        )
    console.print(table)


@after_app.command("undo")
def after_undo(
    entry: Annotated[int, typer.Argument(help="An id from `sayl after log`.")],
) -> None:
    """Take a step back, and first what was done to the same download after it."""
    done = _guarded(lambda: _client().call("POST", f"/after/journal/{entry}/undo"))
    console.print(f"undone: {len(done['undone'])}", highlight=False)


@app.command()
def unpack(download_id: DownloadId) -> None:
    """Unpack a finished archive beside it."""

    def work() -> str:
        client = _client()
        full = client.resolve(download_id)
        client.call("POST", f"/downloads/{full}/extract")
        return full

    console.print(f"unpacking {_guarded(work)[:ID_LENGTH]}; see `sayl after log`", highlight=False)


creds_app = typer.Typer(no_args_is_help=True, help="Logins for sites that need HTTP auth.")
app.add_typer(creds_app, name="creds")


@creds_app.command("ls")
def creds_list(as_json: AsJson = False) -> None:
    """List the hosts with a stored login. Passwords are never shown."""
    rows: list[dict[str, Any]] = _guarded(lambda: _client().call("GET", "/credentials"))
    if as_json:
        _print_json(rows)
        return
    table = Table("host", "username")
    for row in rows:
        table.add_row(escape(row["host"]), escape(row["username"]))
    console.print(table)


@creds_app.command("set")
def creds_set(
    host: Annotated[str, typer.Argument(help="A host name, or a URL on that host.")],
    username: str,
    password_stdin: Annotated[
        bool, typer.Option("--password-stdin", help="Read the password from standard input.")
    ] = False,
) -> None:
    """Store the login for a host. The password is asked for, never taken as an argument."""
    if password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = typer.prompt("Password", hide_input=True)
    body = {"username": username, "password": password}
    path = f"/credentials/{quote(normalize_host(host) or host, safe='')}"
    row = _guarded(lambda: _client().call("PUT", path, json=body))
    console.print(f"saved the login for {escape(row['host'])}", highlight=False)


@creds_app.command("rm")
def creds_remove(host: str) -> None:
    """Delete the login for a host."""
    path = f"/credentials/{quote(normalize_host(host) or host, safe='')}"
    _guarded(lambda: _client().call("DELETE", path))
    console.print(f"removed the login for {escape(host)}", highlight=False)


history_app = typer.Typer(no_args_is_help=True, help="Export or import the download history.")
app.add_typer(history_app, name="history")


@history_app.command("export")
def history_export(
    file: Annotated[Path | None, typer.Argument(help="Write here instead of stdout.")] = None,
) -> None:
    """Export every download, without headers, cookies, or logins."""
    document = _guarded(lambda: _client().call("GET", "/history/export"))
    _write_export(document, file, f"exported {len(document['downloads'])} downloads")


@history_app.command("import")
def history_import(file: Path) -> None:
    """Add the downloads of an export. Nothing starts; known ids are skipped."""
    document = _read_json(file)
    result = _guarded(lambda: _client().call("POST", "/history/import", json=document))
    console.print(f"added {result['added']}, skipped {result['skipped']}", highlight=False)


@app.command()
def stats(as_json: AsJson = False) -> None:
    """Totals, the last 30 days, and the busiest hosts."""
    body: dict[str, Any] = _guarded(lambda: _client().call("GET", "/stats"))
    if as_json:
        _print_json(body)
        return
    counts = ", ".join(f"{name} {count}" for name, count in body["by_status"].items())
    console.print(f"downloads: {counts or 'none'}", highlight=False)
    console.print(
        f"completed: {body['completed']} ({size(body['completed_bytes'])}), "
        f"average {size(body['average_speed'])}/s",
        highlight=False,
    )
    month = sum(day["bytes"] for day in body["per_day"])
    console.print(f"last 30 days: {size(month)}", highlight=False)
    if body["top_hosts"]:
        table = Table("host", "downloaded")
        for row in body["top_hosts"]:
            table.add_row(escape(row["host"]), size(row["bytes"]))
        console.print(table)


capture_app = typer.Typer(
    no_args_is_help=True, help="Capture browser downloads through the local proxy."
)
app.add_typer(capture_app, name="capture")
PROMPT_TIMEOUT = 180  # pkexec waits for a person to type a password.


_HEALTH = {
    "degraded": "degraded: capture is on, but not everything it needs is in place",
    "dead": "dead target: the desktop's proxy points at Sayl, and nothing is listening",
}
CONSENT = """\
Sayl will create a certificate authority for this computer and add it to your browsers.

What it lets Sayl do, while capture is on:
  - open the HTTPS connections of your browsers, on this computer only, to spot downloads
  - see the addresses, headers and content of those pages as they pass through
What Sayl does not do:
  - store or send any of it anywhere; only a download you start is kept
  - open Anthropic, sign-in and payment sites, or any host on your passthrough list
The private key never leaves this computer. Anyone who copied it could impersonate web sites
to your browsers, so remove it when you stop using capture: sayl capture uninstall
"""


def _print_capture(status: dict[str, Any]) -> None:
    style = {"running": "green", "failed": "red"}.get(status["state"], "yellow")
    console.print(f"state         [{style}]{status['state']}[/{style}]")
    if status["health"] in _HEALTH:
        console.print(f"[yellow]{_HEALTH[status['health']]}[/yellow]")
    console.print(f"proxy         127.0.0.1:{status['port']}", highlight=False)
    console.print(f"system proxy  {'on' if status['system_proxy'] else 'off'}")
    authority = status["ca"]
    if authority is None:
        console.print("CA            not created yet")
    else:
        stores = ", ".join(sorted({item["store"] for item in authority["stores"]})) or "none"
        console.print(f"CA            {escape(authority['name'])}", highlight=False)
        console.print(f"fingerprint   {authority['fingerprint']}", highlight=False)
        console.print(f"trusted by    {stores}{', system' if authority['system'] else ''}")
    if status["error"]:
        console.print(f"[yellow]{escape(status['error'])}[/yellow]")


def _print_report(report: dict[str, Any]) -> None:
    table = Table("Store", "Target", "Result", "Detail")
    for step in report["steps"]:
        outcome = step["outcome"]
        style = "red" if outcome == "failed" else "green"
        table.add_row(
            step["store"], step["target"], f"[{style}]{outcome}[/{style}]", escape(step["detail"])
        )
    console.print(table)
    if not report["ok"]:
        raise typer.Exit(code=1)


@capture_app.command("status")
def capture_status(as_json: AsJson = False) -> None:
    """Show whether capture runs, the system proxy, and where the CA is trusted."""
    status: dict[str, Any] = _guarded(lambda: _client().call("GET", "/capture"))
    if as_json:
        _print_json(status)
        return
    _print_capture(status)


@capture_app.command("enable")
def capture_enable(
    system_proxy: Annotated[
        bool, typer.Option(help="Point the desktop's proxy setting at Sayl.")
    ] = True,
) -> None:
    """Start the capture proxy. The previous proxy settings are saved first."""
    status: dict[str, Any] = _guarded(
        lambda: _client().call(
            "PUT", "/capture", json={"enabled": True, "system_proxy": system_proxy}
        )
    )
    _print_capture(status)
    if status["state"] != "running":
        raise typer.Exit(code=1)
    if status["ca"] and not status["ca"]["stores"] and not status["ca"]["system"]:
        console.print(
            "[yellow]No browser trusts the Sayl CA yet. Run: sayl capture install-ca[/yellow]"
        )


@capture_app.command("disable")
def capture_disable() -> None:
    """Stop the capture proxy and restore the previous proxy settings."""
    _print_capture(_guarded(lambda: _client().call("PUT", "/capture", json={"enabled": False})))


@capture_app.command("install-ca")
def capture_install_ca(
    system: Annotated[
        bool, typer.Option(help="Also add it to the system store (asks for a password).")
    ] = True,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask first.")] = False,
) -> None:
    """Create this machine's CA if needed, and trust it in Chrome, Firefox, and the system."""
    console.print(CONSENT, highlight=False)
    if not yes and sys.stdin.isatty() and not typer.confirm("Add the certificate?"):
        raise typer.Exit(code=1)
    report: dict[str, Any] = _guarded(
        lambda: _client().call(
            "POST", "/capture/ca", json={"system": system}, timeout=PROMPT_TIMEOUT
        )
    )
    _print_report(report)


@capture_app.command("uninstall")
def capture_uninstall() -> None:
    """Restore the proxy settings, stop capturing, and remove the CA from every store."""
    report: dict[str, Any] = _guarded(
        lambda: _client().call("POST", "/capture/uninstall", timeout=PROMPT_TIMEOUT)
    )
    _print_report(report)


@capture_app.command("passthrough")
def capture_passthrough(
    add: Annotated[list[str] | None, typer.Option(help="Never capture this host.")] = None,
    remove: Annotated[
        list[str] | None, typer.Option(help="Capture this host again (built-in ones too).")
    ] = None,
    as_json: AsJson = False,
) -> None:
    """Show or change the hosts Sayl never opens. A host covers its subdomains; * is a wildcard."""
    listed: dict[str, Any] = _guarded(lambda: _client().call("GET", "/capture/passthrough"))
    if add or remove:
        added, removed = [h.lower() for h in add or []], {h.lower() for h in remove or []}
        builtin = {item["host"]: item for item in listed["builtin"]}
        temporary = {item["host"] for item in listed["temporary"]}
        off = {host for host, item in builtin.items() if not item["enabled"]}
        off = (off | (removed & builtin.keys())) - set(added)
        user = [host for host in listed["user"] if host not in removed]
        user += [host for host in added if host not in builtin]
        for unknown in sorted(removed - builtin.keys() - temporary - set(listed["user"])):
            console.print(f"[red]{escape(unknown)} is not on the list[/red]")
            raise typer.Exit(code=1)
        for host in sorted(removed & temporary):
            path = f"/capture/passthrough/temporary/{quote(host, safe='')}"
            _guarded(lambda path=path: _client().call("DELETE", path))  # type: ignore[misc]
        body = {"user": user, "off": sorted(off)}
        listed = _guarded(lambda: _client().call("PUT", "/capture/passthrough", json=body))
    if as_json:
        _print_json(listed)
        return
    table = Table("Host", "Source")
    for item in listed["builtin"]:
        table.add_row(item["host"], "built in" if item["enabled"] else "[dim]built in, off[/dim]")
    for host in listed["config"]:
        table.add_row(escape(host), "config.toml")
    for host in listed["user"]:
        table.add_row(escape(host), "yours")
    for item in listed["temporary"]:
        minutes = max(1, round((item["until"] - time.time()) / 60))
        table.add_row(escape(item["host"]), f"refused the certificate, {minutes} min left")
    console.print(table)


@app.command()
def doctor(
    fix: Annotated[
        bool, typer.Option("--fix", help="Repair what Sayl left behind, then check again.")
    ] = False,
) -> None:
    """Check tools, the session, and capture: listener, system proxy, CA, passthrough."""
    paths = Paths.from_env()
    config = load_config(paths)
    checks = [*run_checks(), *capture_checks(paths=paths, config=config)]
    if fix:
        for done in repair(checks, paths=paths, config=config):
            mark = "[green]fixed[/green]" if done.ok else "[red]failed[/red]"
            Console().print(f"{mark}  {escape(done.repair)}: {escape(done.detail)}")
        if any(check.repair == INSTALL_CA for check in checks) and typer.confirm(
            "No browser trusts Sayl's certificate. Add it to your browsers now?"
        ):
            capture_install_ca(system=False, yes=True)
        checks = [*run_checks(), *capture_checks(paths=paths, config=config)]
    table = Table("Check", "Status", "Detail", "Fix")
    for check in checks:
        style = _STYLES[check.status]
        table.add_row(
            check.name, f"[{style}]{check.status.value}[/{style}]", check.detail, check.fix
        )
    Console().print(table)
    if has_failures(checks):
        raise typer.Exit(code=1)


service_app = typer.Typer(
    no_args_is_help=True, help="Run sayld as a systemd user service, started at login."
)
app.add_typer(service_app, name="service")


def _service() -> Service:
    return default_service(load_config(Paths.from_env()).port)


def _service_guarded[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except ServiceError as error:
        console.print(f"[red]{escape(str(error))}[/red]")
        raise typer.Exit(1) from error


@service_app.command("install")
def service_install(
    start: Annotated[bool, typer.Option(help="Start it now as well as at login.")] = True,
) -> None:
    """Enable sayld at login and start it. Safe to run again; it repairs a stale unit."""
    for step in _service_guarded(lambda: _service().install(start=start)):
        console.print(step, highlight=False)


@service_app.command("uninstall")
def service_uninstall() -> None:
    """Stop sayld, disable it at login, remove its unit, and undo capture completely.

    Capture is undone even without systemd: no browser may be left on a dead proxy.
    """
    paths = Paths.from_env()
    service = _service()
    failure = ""
    try:
        for step in service.uninstall():
            console.print(step, highlight=False)
    except ServiceError as error:
        failure = str(error)
    if service.listening():  # A sayld outside systemd: it must let go of the proxy itself.
        try:
            _client().call("POST", "/capture/uninstall", timeout=PROMPT_TIMEOUT)
        except ClientError as error:
            failure = failure or str(error)
    report = clean(paths, load_config(paths), os.environ)
    if failure:
        console.print(f"[red]{escape(failure)}[/red]", highlight=False)
    _print_report(report.as_dict())
    if failure:
        raise typer.Exit(1)


@service_app.command("status")
def service_status() -> None:
    """Show whether the unit is enabled and running, and which sayld it starts."""
    service = _service()
    enabled, active = _service_guarded(lambda: (service.enabled(), service.active()))
    console.print(f"enabled  {'yes' if enabled else 'no'}")
    console.print(f"running  {'yes' if active else 'no'}")
    console.print(f"starts   {' '.join(target(service.env).command)}", highlight=False)


@service_app.command("restart")
def service_restart() -> None:
    """Restart sayld, for example to use a yt-dlp the updater staged."""
    _service_guarded(lambda: _service().restart())
    console.print("restarted")


ytdlp_app = typer.Typer(no_args_is_help=True, help="The yt-dlp sayld uses, and its updates.")
app.add_typer(ytdlp_app, name="ytdlp")


def _print_ytdlp(state: dict[str, Any]) -> None:
    console.print(f"active   {state['active']}", highlight=False)
    console.print(f"bundled  {state['bundled']}", highlight=False)
    if state["restart_pending"]:
        console.print(
            f"staged   {state['staged']}: run `sayl service restart` to use it", highlight=False
        )
    if state["error"]:
        console.print(f"[red]{escape(state['error'])}[/red]")


@ytdlp_app.command("status")
def ytdlp_status() -> None:
    """Show the active, bundled, and staged yt-dlp versions."""
    info: dict[str, Any] = _guarded(lambda: _client().call("GET", "/info"))
    if not info.get("ytdlp"):
        raise _fail(ClientError("this sayld does not report yt-dlp"))
    _print_ytdlp(info["ytdlp"])


@ytdlp_app.command("update")
def ytdlp_update() -> None:
    """Check PyPI now; a newer yt-dlp is verified, and new downloads use it at once."""
    state: dict[str, Any] = _guarded(lambda: _client().call("POST", "/ytdlp/update"))
    if not state["restart_pending"] and not state["error"]:
        console.print(f"yt-dlp {state['active']} is in use, the latest", highlight=False)
        return
    _print_ytdlp(state)


if __name__ == "__main__":
    app(prog_name="sayl")
