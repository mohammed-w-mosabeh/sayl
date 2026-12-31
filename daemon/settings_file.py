"""Settings export and import: preferences, categories, and schedules in one JSON file.

An export never carries secrets or state: no token, no logins, no proxy password, and not whether
capture is on, because that needs this machine's certificate and the person's consent. An import
adds and updates, never deletes. A schedule that runs a command arrives switched off: a settings
file from someone else must not be able to start programs.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from daemon.after.rules import Options, visible_folder
from daemon.capture.detect import USER_BYPASS_LIMIT, clean_bypass
from daemon.models import Category, PostAction, Schedule
from daemon.power.timetable import Timetable
from daemon.proxy import ProxyError
from daemon.proxy import parse as parse_proxy
from daemon.scheduler import validate

FORMAT = "sayl-settings"
VERSION = 1
MAX_ROWS = 500
CATEGORY_FIELDS = ("name", "extensions", "mime_prefixes", "dest_dir", "icon")


class SettingsError(ValueError):
    pass


def flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


def _size(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("must be a number, 0 or more")
    return value


def between(least: int, most: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if not least <= _size(value) <= most:
            raise ValueError(f"must be from {least} to {most}")
        return int(value)

    return check


def folder(value: Any) -> str:
    """ "" is the usual Downloads folder."""
    if not isinstance(value, str) or len(value) > 1024:
        raise ValueError("must be a text")
    return visible_folder(value) if value.strip() else ""


def _texts(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > USER_BYPASS_LIMIT:
        raise ValueError(f"must be a list of at most {USER_BYPASS_LIMIT} entries")
    if not all(isinstance(item, str) and len(item) <= 2048 for item in value):
        raise ValueError("must be a list of texts")
    return list(value)


def _hosts(value: Any) -> list[str]:
    return [clean_bypass(item) for item in _texts(value)]


def _proxy(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a text")
    try:
        parse_proxy(value)
    except ProxyError as error:
        raise ValueError(str(error)) from error
    return value


def _ui(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or len(json.dumps(value)) > 4096:
        raise ValueError("must be a small object")
    return value


def _after(value: Any) -> dict[str, Any]:
    return _checked(Options, value)


def _timetable(value: Any) -> dict[str, Any]:
    return _checked(Timetable, value)


def _checked(model: type[BaseModel], value: Any) -> dict[str, Any]:
    try:
        return model.model_validate(value).model_dump()
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        where = ".".join(map(str, first["loc"]))
        raise ValueError(f"{where} {first['msg']}".strip()) from None


# What a file may carry, and what each value has to be. Anything else stays home.
KEYS: Mapping[str, Callable[[Any], Any]] = {
    "speed_limit": _size,
    "max_concurrent": between(1, 20),
    "max_retries": between(0, 100),
    "clipboard_enabled": flag,
    "clipboard_ignore": _texts,
    "ytdlp_auto_update": flag,
    "capture_threshold": _size,
    "capture_bypass": _hosts,
    "capture_bypass_off": _hosts,
    "outbound_proxy": _proxy,
    "ui": _ui,
    "power": _timetable,
    "after": _after,
}


def _has_login(proxy: Any) -> bool:
    return isinstance(proxy, str) and "@" in urlsplit(proxy).netloc


def export(
    settings: Mapping[str, Any], categories: Sequence[Category], schedules: Sequence[Schedule]
) -> dict[str, Any]:
    kept = {key: settings[key] for key in KEYS if key in settings}
    if _has_login(kept.get("outbound_proxy")):
        del kept["outbound_proxy"]
    return {
        "format": FORMAT,
        "version": VERSION,
        "settings": kept,
        "categories": [{key: getattr(row, key) for key in CATEGORY_FIELDS} for row in categories],
        "schedules": [
            {
                "name": row.name,
                "cron": row.cron,
                "action": row.action,
                "params": json.loads(row.params_json),
                "post_action": row.post_action,
                "enabled": row.enabled,
            }
            for row in schedules
        ],
    }


@dataclass
class Plan:
    settings: dict[str, Any] = field(default_factory=dict)
    categories: list[Category] = field(default_factory=list)
    schedules: list[Schedule] = field(default_factory=list)
    switched_off: int = 0  # Schedules that run a command.


def _rows(document: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    rows = document.get(name, [])
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise SettingsError(f"{name} must be a list of at most {MAX_ROWS} entries")
    if not all(isinstance(row, dict) for row in rows):
        raise SettingsError(f"{name} holds something that is not an object")
    return rows


def _text(row: Mapping[str, Any], name: str, where: str) -> str:
    value = row.get(name, "")
    if not isinstance(value, str) or len(value) > 4096:
        raise SettingsError(f"{where}: {name} must be a text")
    return value


def _same(row: Schedule) -> tuple[str, ...]:
    return row.name, row.cron, row.action, row.params_json, row.post_action


def parse(document: Any, categories: Sequence[Category], schedules: Sequence[Schedule]) -> Plan:
    """What to store, checked completely first: a bad file changes nothing."""
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise SettingsError("not a Sayl settings file")
    if document.get("version") != VERSION:
        raise SettingsError(f"unsupported settings version {document.get('version')!r}")
    settings = document.get("settings", {})
    if not isinstance(settings, dict):
        raise SettingsError("settings must be an object")
    plan = Plan()
    for key, value in settings.items():
        if key not in KEYS:
            continue  # From a newer Sayl, or never meant to travel.
        try:
            plan.settings[key] = KEYS[key](value)
        except ValueError as error:
            raise SettingsError(f"{key}: {error}") from error

    ids = {row.name: row.id for row in categories}
    for row in _rows(document, "categories"):
        fields = {name: _text(row, name, "a category") for name in CATEGORY_FIELDS}
        if not fields["name"].strip():
            raise SettingsError("a category has no name")
        category = Category(**fields)
        category.id = ids.setdefault(category.name, category.id)  # Same name: update it.
        plan.categories.append(category)

    known = {_same(row) for row in schedules}
    for row in _rows(document, "schedules"):
        name = _text(row, "name", "a schedule")
        schedule = Schedule(
            name=name,
            cron=_text(row, "cron", name),
            action=_text(row, "action", name),
            params_json=json.dumps(row.get("params", {})),
            post_action=_text(row, "post_action", name) or PostAction.NONE.value,
            enabled=row.get("enabled") is not False,
        )
        try:
            validate(schedule)
        except ValueError as error:
            raise SettingsError(f"schedule {name!r}: {error}") from error
        if _same(schedule) in known:
            continue
        known.add(_same(schedule))
        if schedule.post_action == PostAction.COMMAND.value and schedule.enabled:
            schedule.enabled = False
            plan.switched_off += 1
        plan.schedules.append(schedule)
    return plan
