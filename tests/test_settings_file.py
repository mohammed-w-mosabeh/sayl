"""Settings export and import: nothing secret leaves, and a bad file changes nothing."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.stack import running_stack

NIGHT = {
    "name": "Night",
    "cron": "0 2 * * *",
    "action": "start_queue",
    "params": {},
    "post_action": "suspend",
    "enabled": True,
}


def document(**changes: Any) -> dict[str, Any]:
    base = {"format": "sayl-settings", "version": 1, "settings": {}}
    return {**base, "categories": [], "schedules": [], **changes}


async def test_a_round_trip_to_another_machine(tmp_path: Path) -> None:
    async with running_stack(tmp_path / "a") as stack:
        api = stack.client
        values = {
            "speed_limit": 5000,
            "clipboard_ignore": ["bank.test"],
            "capture_bypass": ["corp.test"],
            "outbound_proxy": "http://me:hunter2@proxy.test:8080",
            "ui": {"language": "ar"},
        }
        assert (await api.put("/settings", json=values)).status_code == 200
        await api.put("/credentials/site.test", json={"username": "u", "password": "s3cret"})
        books = {"name": "Books", "extensions": ".epub", "dest_dir": "/books"}
        assert (await api.post("/categories", json=books)).status_code == 201
        assert (await api.post("/schedules", json=NIGHT)).status_code == 201
        exported = (await api.get("/settings/export")).json()
        target = tmp_path / "settings.json"
        assert (await api.post("/settings/save", json={"path": str(target)})).status_code == 204
        assert json.loads(target.read_text()) == exported

    text = json.dumps(exported)
    for secret in ("hunter2", "s3cret", "site.test", "capture_enabled", "outbound_proxy"):
        assert secret not in text

    async with running_stack(tmp_path / "b") as stack:
        api = stack.client
        before = len((await api.get("/categories")).json())
        result = (await api.post("/settings/import", json=exported)).json()
        assert (result["settings"], result["schedules"]) == (4, 1)
        settings = (await api.get("/settings")).json()
        assert (settings["speed_limit"], settings["ui"]) == (5000, {"language": "ar"})
        assert settings["capture_bypass"] == ["corp.test"]
        rows = (await api.get("/categories")).json()
        assert len(rows) == before + 1  # The defaults were matched by name, not doubled.
        assert next(row for row in rows if row["name"] == "Books")["dest_dir"] == "/books"
        schedule = (await api.get("/schedules")).json()[0]
        assert schedule["name"] == "Night" and schedule["next_run"]
        again = (await api.post("/settings/import", json=exported)).json()
        assert again["schedules"] == 0
        assert len((await api.get("/schedules")).json()) == 1


async def test_a_command_never_arrives_switched_on(tmp_path: Path) -> None:
    evil = {**NIGHT, "post_action": "command", "params": {"command": ["touch", "marker"]}}
    async with running_stack(tmp_path) as stack:
        file = document(schedules=[evil])
        result = (await stack.client.post("/settings/import", json=file)).json()
        assert (result["schedules"], result["switched_off"]) == (1, 1)
        assert (await stack.client.get("/schedules")).json()[0]["enabled"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {"format": "sayl-history"},
        document(version=2),
        document(settings=[]),
        document(settings={"speed_limit": -1}),
        document(settings={"speed_limit": True}),
        document(settings={"clipboard_enabled": "yes"}),
        document(settings={"capture_bypass": ["*"]}),
        document(settings={"outbound_proxy": "ftp://x"}),
        document(settings={"ui": {"x": "y" * 5000}}),
        document(categories=[{"name": " "}]),
        document(categories=[{"name": "A", "dest_dir": 5}]),
        document(categories=["x"]),
        document(schedules=[{**NIGHT, "cron": "nonsense"}]),
        document(schedules=[{**NIGHT, "action": "explode"}]),
        document(schedules=[{**NIGHT, "params": [1]}]),
        document(schedules=[NIGHT] * 501),
    ],
)
async def test_a_bad_file_changes_nothing(tmp_path: Path, bad: dict[str, Any]) -> None:
    async with running_stack(tmp_path) as stack:
        api = stack.client
        before = [(await api.get(path)).json() for path in ("/settings", "/categories")]
        if isinstance(bad.get("settings"), dict):
            bad = {**bad, "settings": {"clipboard_ignore": ["x.test"], **bad["settings"]}}
        assert (await api.post("/settings/import", json=bad)).status_code == 422
        assert [(await api.get(path)).json() for path in ("/settings", "/categories")] == before
        assert (await api.get("/schedules")).json() == []


async def test_unknown_and_private_keys_are_ignored(tmp_path: Path) -> None:
    values = {"capture_enabled": True, "capture_system_proxy": True, "from_the_future": 1}
    async with running_stack(tmp_path) as stack:
        result = (
            await stack.client.post("/settings/import", json=document(settings=values))
        ).json()
        assert result["settings"] == 0
        settings = (await stack.client.get("/settings")).json()
        assert not values.keys() & settings.keys()


async def test_download_defaults_count_at_once_and_after_a_restart(tmp_path: Path) -> None:
    folder = tmp_path / "elsewhere"
    values = {"max_concurrent": 7, "max_retries": 0, "download_dir": str(folder)}
    async with running_stack(tmp_path) as stack:
        usual = (await stack.client.get("/info")).json()["default_dir"]
        assert (await stack.client.put("/settings", json=values)).status_code == 200
        queue = stack.daemon.services.queue
        assert (queue.max_concurrent, queue.max_retries) == (7, 0)
        body = {"url": "http://127.0.0.1:9/a.bin", "start_paused": True}
        assert (await stack.client.post("/downloads", json=body)).json()["dest_dir"] == str(folder)
        exported = (await stack.client.get("/settings/export")).json()["settings"]
        assert "download_dir" not in exported
        for bad in (
            {"max_concurrent": 0},
            {"max_concurrent": True},
            {"max_retries": 101},
            {"download_dir": "~/.config/autostart"},
            {"download_dir": "Downloads"},
            {"download_dir": 3},
        ):
            assert (await stack.client.put("/settings", json=bad)).status_code == 422
    async with running_stack(tmp_path) as stack:
        info = (await stack.client.get("/info")).json()
        assert (info["default_dir"], info["max_concurrent"]) == (str(folder), 7)
        await stack.client.put("/settings", json={"download_dir": ""})
        assert (await stack.client.get("/info")).json()["default_dir"] == usual
