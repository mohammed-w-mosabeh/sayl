"""Find a compositor that told systemd nothing, and make Sayl's floating windows float on sway.

GNOME and KDE export their display to systemd before they start graphical-session.target. sway
and most wlroots compositors do neither, so there sayld starts with the login (default.target)
and looks for the compositor's socket itself. Only the systemd unit asks for that, with
SAYL_FIND_DISPLAY: a sayld started any other way uses the environment it was given and nothing
else, which also keeps tests and sandboxes away from the real session.
"""

import asyncio
import logging
import os
import shutil
import socket
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger(__name__)

FIND = "SAYL_FIND_DISPLAY"
SEARCH_SECONDS = 5.0
# The titles the desktop shell gives these windows (desktop/src-tauri/src/lib.rs).
FLOATING = ("Sayl drop target", "Sayl video bar")


def _answers(path: Path) -> bool:
    """A compositor that crashed leaves its socket file behind; only a live one accepts."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except OSError:
            return False
    return True


def complete(env: Mapping[str, str]) -> dict[str, str]:
    """`env` with the running Wayland session filled in, if the unit asked and one is there."""
    found = dict(env)
    runtime = env.get("XDG_RUNTIME_DIR", "")
    if env.get(FIND) != "1" or not runtime:
        return found
    root = Path(runtime)
    named = env.get("WAYLAND_DISPLAY", "")
    if named and _answers(root / named):  # An absolute path stays absolute.
        display = named
    else:
        sockets = sorted(root.glob("wayland-[0-9]*"))
        live = (path.name for path in sockets if path.suffix != ".lock" and _answers(path))
        display = next(live, "")
        if not display:
            return found
        found["WAYLAND_DISPLAY"] = display
    found.setdefault("XDG_SESSION_TYPE", "wayland")
    if found["XDG_SESSION_TYPE"] in ("tty", "unspecified", ""):
        found["XDG_SESSION_TYPE"] = "wayland"
    if not _answers(Path(env.get("SWAYSOCK") or "/nonexistent")):
        found.pop("SWAYSOCK", None)
        sway = next((path for path in sorted(root.glob("sway-ipc.*.sock")) if _answers(path)), None)
        if sway is not None:
            found["SWAYSOCK"] = str(sway)
            found.setdefault("XDG_CURRENT_DESKTOP", "sway")
    return found


def rules() -> list[str]:
    """Runtime rules, never written to the person's sway config. One action each: over IPC a comma
    ends the for_window, unlike in the config file."""
    return [
        f'for_window [title="^{title}$"] {action}'
        for title in FLOATING
        for action in ("floating enable", "sticky enable", "border none")
    ]


async def _apply(sway: str) -> bool:
    for rule in rules():
        process = await asyncio.create_subprocess_exec(
            "swaymsg", "--quiet", "--socket", sway, "--", rule,
            stdin=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        if await process.wait() != 0:
            return False
    return True


class Compositor:
    """Gives each sway session the rules once, for as long as sayld runs."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)
        self.task: asyncio.Task[None] | None = None
        self.done = ""  # The sway socket that has the rules.

    async def start(self) -> None:
        wanted = self.env.get("SWAYSOCK") or self.env.get(FIND) == "1"
        if wanted and shutil.which("swaymsg", path=self.env.get("PATH", os.defpath)):
            self.task = asyncio.create_task(self._follow())

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def _follow(self) -> None:
        while True:
            env = await asyncio.to_thread(complete, self.env)
            sway = env.get("SWAYSOCK", "")
            if sway and sway != self.done:
                try:
                    if await _apply(sway):
                        self.done = sway
                        log.info("sway: Sayl's floating windows stay on top")
                except OSError as error:
                    log.warning("swaymsg failed: %s", error)
                    return
            await asyncio.sleep(SEARCH_SECONDS)
