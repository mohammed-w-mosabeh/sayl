"""Reads power cuts from a file: Sayl's JSON, which other programs also write, or a calendar.

The calendar part covers what outage calendars use: single events, and daily or weekly ones.
Nothing here is trusted: sizes are bounded and an error is one sentence.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from daemon.power.timetable import DAYS, MAX_CUTS, Clock, Cut, Day

MAX_BYTES = 1024 * 1024
MAX_EVENTS = 2000
YEAR = timedelta(days=366)  # How far a repeating event with an end is written out.
WEEKDAYS = dict(zip(("MO", "TU", "WE", "TH", "FR", "SA", "SU"), range(7), strict=True))


class FileError(ValueError):
    """Not a file of power cuts. The message is for the person."""


class _Weekly(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=100)
    days: list[Day] = Field(min_length=1, max_length=7)
    start: Clock
    end: Clock


class _Once(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=100)
    start: AwareDatetime
    end: AwareDatetime


class Document(BaseModel):
    """docs/POWER_SCHEDULE.md describes it. Unknown fields are ignored, for later versions."""

    model_config = ConfigDict(extra="ignore")
    format: Literal["sayl-power"]
    version: Literal[1]
    valid_until: AwareDatetime | None = None
    cuts: Annotated[list[_Weekly | _Once], Field(max_length=MAX_CUTS)]


@dataclass(frozen=True)
class Cuts:
    cuts: list[Cut]
    valid_until: float | None = None
    skipped: int = 0  # Events of whole days, or already over.


def wall(moment: datetime) -> datetime:
    """The time on the wall here."""
    return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment


def _pieces(name: str, start: datetime, end: datetime) -> Iterator[Cut]:
    """Whole minutes, never shorter than given, in entries of a day at most."""
    if end <= start:
        raise FileError("a cut ends before it starts")
    if end - start > timedelta(days=31):
        raise FileError("a cut is longer than a month")
    start = start.replace(second=0, microsecond=0)
    if end.second or end.microsecond:
        end = end.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while start < end:
        stop = min(end, start + timedelta(days=1))
        yield Cut(
            name=name,
            date=start.date().isoformat(),
            start=f"{start:%H:%M}",
            end=f"{stop:%H:%M}",
        )
        start = stop


def _limited(cuts: list[Cut]) -> list[Cut]:
    if len(cuts) > MAX_CUTS:
        raise FileError(f"more than {MAX_CUTS} cuts")
    return cuts


def read_document(value: Any) -> Cuts:
    try:
        found = Document.model_validate(value)
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise FileError(f"{where or 'file'}: {first['msg']}") from None
    cuts: list[Cut] = []
    for item in found.cuts:
        if isinstance(item, _Weekly):
            cuts.append(Cut(name=item.name, days=item.days, start=item.start, end=item.end))
        else:
            cuts.extend(_pieces(item.name, wall(item.start), wall(item.end)))
        _limited(cuts)
    until = found.valid_until.timestamp() if found.valid_until else None
    return Cuts(cuts, until)


def read(text: str, now: datetime | None = None) -> Cuts:
    if len(text.encode()) > MAX_BYTES:
        raise FileError("the file is larger than 1 MB")
    text = text.removeprefix("\ufeff").strip()
    if text[:15].upper() == "BEGIN:VCALENDAR":
        return read_calendar(text, now or datetime.now())
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise FileError("neither a calendar (.ics) nor JSON") from None
    return read_document(value)


# iCalendar, RFC 5545


type _Properties = dict[str, tuple[dict[str, str], str]]


def _events(text: str) -> Iterator[_Properties]:
    lines: list[str] = []
    for line in text.splitlines():
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]  # A folded line.
        else:
            lines.append(line)
    event: _Properties | None = None
    inner = 0  # Alarms inside an event have properties of the same names.
    for line in lines:
        head, _, value = line.partition(":")
        name, *parameters = head.split(";")
        name = name.strip().upper()
        if name == "BEGIN" and value.strip().upper() == "VEVENT":
            event, inner = {}, 0
        elif event is None:
            continue
        elif name == "BEGIN":
            inner += 1
        elif name == "END" and inner:
            inner -= 1
        elif name == "END":
            yield event
            event = None
        elif not inner:
            pairs = (item.partition("=") for item in parameters)
            given = {key.upper(): text.strip('"') for key, _, text in pairs}
            if name == "EXDATE" and name in event:
                value = f"{event[name][1]},{value}"
            event[name] = (given, value.strip())


def _moment(parameters: dict[str, str], value: str) -> datetime | None:
    """None for a whole day."""
    if parameters.get("VALUE", "").upper() == "DATE" or (len(value) == 8 and value.isdecimal()):
        return None
    try:
        if value.endswith("Z"):
            return wall(datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC))
        moment = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError:
        raise FileError("an event has a date that cannot be read") from None
    if zone := parameters.get("TZID"):
        try:
            return wall(moment.replace(tzinfo=ZoneInfo(zone)))
        except (OSError, ValueError, KeyError):
            return moment  # Outlook has names of its own; most such calendars are local.
    return moment


def _duration(value: str) -> timedelta:
    units = {"W": "weeks", "D": "days", "H": "hours", "M": "minutes", "S": "seconds"}
    total, digits = timedelta(), ""
    if not value.startswith(("P", "+P")) or len(value) > 40:
        raise FileError("an event has a duration that cannot be read")
    for letter in value.lstrip("+")[1:]:
        if letter in "0123456789":
            digits += letter
        elif letter == "T" and not digits:
            continue
        elif letter in units and 0 < len(digits) < 7:
            total += timedelta(**{units[letter]: int(digits)})
            digits = ""
        else:
            raise FileError("an event has a duration that cannot be read")
    return total


def _repeats(
    rule: str, start: datetime, given: tuple[dict[str, str], str], now: datetime
) -> tuple[list[Day], list[datetime]]:
    """The days of an endless weekly entry, or the starts of one that ends or skips weeks."""
    parts = dict(item.upper().split("=", 1) for item in rule.split(";") if "=" in item)
    every = parts.pop("FREQ", "")
    parts.pop("WKST", None)
    until, count = parts.pop("UNTIL", ""), parts.pop("COUNT", "")
    interval, by_day = parts.pop("INTERVAL", "1"), parts.pop("BYDAY", "")
    names = [name for name in by_day.split(",") if name]
    if (
        parts
        or every not in ("DAILY", "WEEKLY")
        or any(name not in WEEKDAYS for name in names)
        or not (interval.isdecimal() and 0 < int(interval) < 1000)
        or (count and not (count.isdecimal() and int(count) < 100_000))
    ):
        raise FileError("an event repeats in a way Sayl cannot read: only daily and weekly ones")
    # The rule counts days where the event was written; the wall here may be on another one.
    if now - start > 20 * YEAR:
        raise FileError("an event began more than 20 years ago")
    written = datetime.strptime(given[1][:8], "%Y%m%d").date()
    shift = (start.date() - written).days
    if names:
        days = {(WEEKDAYS[name] + shift) % 7 for name in names}
    else:
        days = set(range(7)) if every == "DAILY" else {start.weekday()}
    step = int(interval)
    if step == 1 and not until and not count and start <= now + timedelta(days=7):
        return [DAYS[day] for day in sorted(days)], []
    last = now + YEAR
    if until:
        ends = _moment({}, until if "T" in until else f"{until}T235959")
        assert ends is not None  # noqa: S101 - it has a time.
        last = min(last, ends)
    left = int(count) if count else 1 << 30
    monday = start.date() - timedelta(days=start.weekday())
    found: list[datetime] = []
    day: date = start.date()
    while left and datetime.combine(day, start.time()) <= last:
        passed = (day - start.date()).days if every == "DAILY" else (day - monday).days // 7
        if passed % step == 0 and day.weekday() in days:
            found.append(datetime.combine(day, start.time()))
            left -= 1
        day += timedelta(days=1)
    return [], found


def read_calendar(text: str, now: datetime) -> Cuts:
    cuts: list[Cut] = []
    skipped = 0
    for number, event in enumerate(_events(text)):
        if number >= MAX_EVENTS:
            raise FileError(f"more than {MAX_EVENTS} events")
        if "DTSTART" not in event or event.get("STATUS", ({}, ""))[1].upper() == "CANCELLED":
            continue
        start = _moment(*event["DTSTART"])
        if start is None:
            skipped += 1
            continue
        end = _moment(*event["DTEND"]) if "DTEND" in event else None
        if end is None and "DURATION" in event:
            end = start + _duration(event["DURATION"][1])
        if end is None or end <= start:
            skipped += 1
            continue
        name = event.get("SUMMARY", ({}, ""))[1]
        name = name.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")[:100].strip()
        days: list[Day] = []
        starts = [start]
        if "RRULE" in event:
            days, starts = _repeats(event["RRULE"][1], start, event["DTSTART"], now)
        except_for: set[datetime | None] = set()
        if "EXDATE" in event:
            given, values = event["EXDATE"]
            except_for = {_moment(given, value.strip()) for value in values.split(",") if value}
        length = end - start
        if days and (length > timedelta(days=1) or except_for):
            weeks = range((now - start).days if now > start else 0, 366)
            days, starts = (
                [],
                [
                    start + timedelta(days=n)
                    for n in weeks
                    if DAYS[(start + timedelta(days=n)).weekday()] in days
                ],
            )
        if days:
            cuts.append(Cut(name=name, days=days, start=f"{start:%H:%M}", end=f"{end:%H:%M}"))
        for one in starts if not days else []:
            if one in except_for or one + length <= now:
                skipped += one + length <= now
                continue
            cuts.extend(_pieces(name, one, one + length))
            _limited(cuts)
        _limited(cuts)
    if not cuts and not skipped:
        raise FileError("the calendar has no events")
    return Cuts(cuts, skipped=skipped)
