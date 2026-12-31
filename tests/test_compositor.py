"""sway and other compositors that tell systemd nothing."""

import asyncio
import os
import socket
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from daemon.watchers import compositor, service
from daemon.watchers.compositor import FIND, FLOATING, Compositor, complete
from daemon.watchers.session import Backend, detect
from tests.clipboard_env import headless_sway

ROOT = Path(__file__).parent.parent


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.chdir(tmp_path)  # Short socket paths.
    yield tmp_path


def listen(path: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(os.path.relpath(path))
    server.listen()
    return server


def test_only_the_unit_makes_it_look(runtime: Path) -> None:
    with closing(listen(runtime / "wayland-1")):
        env = {"XDG_RUNTIME_DIR": str(runtime)}
        assert complete(env) == env
        assert complete({FIND: "1"}) == {FIND: "1"}


def test_the_live_compositor_is_found(runtime: Path) -> None:
    listen(runtime / "wayland-0").close()  # Crashed: the file is left, nobody answers.
    (runtime / "wayland-1.lock").touch()
    env = {FIND: "1", "XDG_RUNTIME_DIR": str(runtime), "XDG_SESSION_TYPE": "tty"}
    assert complete(env) == env
    assert detect(env) is Backend.NONE
    with (
        closing(listen(runtime / "wayland-1")),
        closing(listen(runtime / "sway-ipc.1000.7.sock")),
    ):
        found = complete(env)
        assert found["WAYLAND_DISPLAY"] == "wayland-1"
        assert found["XDG_SESSION_TYPE"] == "wayland"
        assert found["SWAYSOCK"] == str(runtime / "sway-ipc.1000.7.sock")
        assert detect(found) is not Backend.NONE
        stale = {**env, "WAYLAND_DISPLAY": "wayland-0", "SWAYSOCK": "/gone"}
        assert complete(stale)["WAYLAND_DISPLAY"] == "wayland-1"
        assert complete(stale)["SWAYSOCK"] == found["SWAYSOCK"]


def test_a_working_environment_is_not_changed(runtime: Path) -> None:
    with closing(listen(runtime / "wayland-0")), closing(listen(runtime / "wayland-1")):
        env = {
            FIND: "1",
            "XDG_RUNTIME_DIR": str(runtime),
            "WAYLAND_DISPLAY": "wayland-1",
            "XDG_SESSION_TYPE": "wayland",
            "XDG_CURRENT_DESKTOP": "GNOME",
        }
        assert complete(env) == env


async def test_each_sway_session_gets_the_rules_once(
    runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compositor, "SEARCH_SECONDS", 0.05)
    log = runtime / "log"
    tool = runtime / "bin/swaymsg"
    tool.parent.mkdir()
    tool.write_text(f'#!/bin/sh\nprintf "%s\\n" "$3 $5" >> "{log}"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")
    env = {FIND: "1", "XDG_RUNTIME_DIR": str(runtime), "PATH": os.environ["PATH"]}
    watcher = Compositor(env)
    await watcher.start()
    try:
        await asyncio.sleep(0.2)
        assert not log.exists()
        for pid in (1, 2):  # The second one is a new login.
            with (
                closing(listen(runtime / "wayland-1")),
                closing(listen(runtime / f"sway-ipc.0.{pid}.sock")),
            ):
                await asyncio.sleep(0.5)
            (runtime / "wayland-1").unlink()
        lines = log.read_text().splitlines()
        assert [line.split()[0].split(".")[-2] for line in lines] == [
            *["1"] * len(compositor.rules()),
            *["2"] * len(compositor.rules()),
        ]
        assert not any("," in line for line in lines)  # Over IPC a comma ends the rule.
    finally:
        await watcher.stop()


async def test_without_sway_nothing_runs() -> None:
    watcher = Compositor({"PATH": os.environ["PATH"]})
    await watcher.start()
    assert watcher.task is None
    await watcher.stop()


def test_the_shell_uses_the_titles_the_rules_name() -> None:
    source = (ROOT / "desktop/src-tauri/src/lib.rs").read_text()
    for title in FLOATING:
        assert f'.title("{title}")' in source


async def test_real_sway_accepts_the_rules_and_is_found() -> None:
    with headless_sway() as env:
        bare = {key: env[key] for key in ("PATH", "HOME", "XDG_RUNTIME_DIR")}
        found = await asyncio.to_thread(complete, {**bare, FIND: "1"})
        assert found["WAYLAND_DISPLAY"] == env["WAYLAND_DISPLAY"]
        assert await compositor._apply(found["SWAYSOCK"])
        assert service.CHAINS[detect(found)]
