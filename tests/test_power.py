"""Download windows, power cuts and the battery, with a clock and a battery of our own."""

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from jeepney import DBusAddress, HeaderFields, MatchRule, message_bus, new_method_return
from jeepney.io.asyncio import Proxy, open_dbus_router
from pydantic import ValidationError

from daemon.power import files
from daemon.power.battery import ROOT, UNKNOWN, UPOWER, Battery, UPower
from daemon.power.files import FileError
from daemon.power.service import PowerService
from daemon.power.timetable import Cut, Rules, Timetable, Window, next_change, window_at
from tests.clipboard_env import private_bus
from tests.origin import SHA256, Origin
from tests.stack import Stack, running_stack

EVERY: list[Any] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAINS, BATTERY = Battery(False, 90), Battery(True, 80)


def at(text: str, day: int = 28) -> datetime:
    """December 2026; the 28th is a Monday."""
    hour, minute = map(int, text.split(":"))
    return datetime(2026, 12, day, hour, minute)


class FakeBattery:
    def __init__(self) -> None:
        self.now = UNKNOWN

    async def read(self) -> Battery:
        return self.now

    async def close(self) -> None:
        return None


class FakeQueue:
    def __init__(self) -> None:
        self.held = False
        self.limit: int | None = None
        self.tasks: list[asyncio.Task[None]] = []

    async def hold(self) -> bool:
        was, self.held = self.held, True
        return not was

    async def release(self) -> bool:
        was, self.held = self.held, False
        return was

    async def set_window_limit(self, limit: int | None) -> None:
        self.limit = limit

    def background(self, work: Any) -> None:
        self.tasks.append(asyncio.create_task(work))


class Memory:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def settings(self) -> dict[str, Any]:
        return dict(self.values)

    def put_settings(self, values: dict[str, Any]) -> None:
        self.values.update(values)


class Bus:
    def __init__(self) -> None:
        self.events: list[str] = []

    def publish(self, event: str, **_: Any) -> None:
        self.events.append(event)


class World:
    """A PowerService in a day of our own making."""

    def __init__(self, folder: Path, table: Timetable, start: datetime, battery: Battery) -> None:
        self.time = start
        self.battery = FakeBattery()
        self.battery.now = battery
        self.queue = FakeQueue()
        self.bus = Bus()
        self.synced = 0
        self.service = PowerService(
            Memory(),  # type: ignore[arg-type]
            self.bus,  # type: ignore[arg-type]
            self.queue,  # type: ignore[arg-type]
            folder,
            battery=self.battery,
            clock=lambda: self.time,
            sync=self._sync,
        )
        self.service.table = table
        self.service.started = start

    def _sync(self) -> None:
        self.synced += 1

    async def go(self, when: datetime, battery: Battery | None = None) -> str:
        self.time = when
        if battery is not None:
            self.battery.now = battery
        await self.service.look()
        await asyncio.gather(*self.queue.tasks)
        assert self.queue.held == bool(self.service.decision.hold and not self.service.anyway)
        return self.service.decision.hold

    @property
    def until(self) -> datetime | None:
        return self.service.decision.until


CUT = Cut(name="Evening", days=EVERY, start="18:00", end="20:00")


# The timetable


@pytest.mark.parametrize(
    "value",
    [
        {"cuts": [{"start": "18:00", "end": "20:00"}]},  # Neither days nor a date.
        {"cuts": [{"start": "18:00", "end": "20:00", "days": ["mon"], "date": "2026-12-28"}]},
        {"cuts": [{"start": "18:00", "end": "20:00", "date": "2026-13-28"}]},
        {"cuts": [{"start": "24:00", "end": "20:00", "days": ["mon"]}]},
        {"windows": [{"start": "01:00", "end": "07:00"}]},
        {"windows": [{"start": "01:00", "end": "07:00", "days": ["funday"]}]},
        {"windows": [{"start": "1:00", "end": "07:00", "days": ["mon"], "speed_limit": -1}]},
        {"windows": [{"start": "01:00", "end": "07:00", "days": ["mon"], "sources": "none"}]},
        {"before_minutes": 500},
        {"nonsense": 1},
        {
            "windows": [
                {"id": "a", "start": "01:00", "end": "07:00", "days": ["mon"]},
                {"id": "a", "start": "08:00", "end": "09:00", "days": ["mon"]},
            ]
        },
    ],
)
def test_impossible_timetables_are_refused(value: Any) -> None:
    with pytest.raises(ValidationError):
        Timetable.model_validate(value)


def test_the_first_window_that_fits_counts_also_after_midnight() -> None:
    night = Window(id="night", days=["mon"], start="23:00", end="07:00")
    all_day = Window(id="day", days=["tue"], start="00:00", end="00:00", speed_limit=5)
    off = Window(id="off", days=EVERY, start="00:00", end="00:00", enabled=False)
    table = Timetable(windows=[off, night, all_day])

    def which(moment: datetime) -> str:
        window = window_at(table, moment)
        return window.id if window else ""

    assert which(at("22:59")) == ""
    assert which(at("23:00")) == "night"
    assert which(at("06:59", 29)) == "night"
    assert which(at("07:00", 29)) == "day"
    assert which(at("00:00", 30)) == ""
    assert next_change(table, at("12:00")) == at("23:00")
    assert next_change(table, at("06:00", 29)) == at("07:00", 29)
    assert next_change(Timetable(), at("12:00")) is None


# Windows


async def test_downloads_only_run_in_the_bundle_hours(tmp_path: Path) -> None:
    night = Window(id="night", days=EVERY, start="01:00", end="07:00", speed_limit=0)
    peak = Window(id="peak", days=EVERY, start="06:00", end="08:00", downloads=False)
    table = Timetable(windows=[night, peak], outside=Rules(downloads=False, speed_limit=1000))
    world = World(tmp_path, table, at("12:00"), UNKNOWN)

    assert await world.go(at("12:00")) == "window"
    assert (world.until, world.queue.limit) == (at("01:00", 29), 1000)
    assert await world.go(at("01:00", 29)) == ""
    assert (world.queue.limit, world.service.state()["window"]) == (0, "night")
    assert await world.go(at("07:00", 29)) == "window"  # The other window says no.
    assert world.until == at("01:00", 30)


async def test_download_anyway_lasts_until_the_next_start(tmp_path: Path) -> None:
    night = Window(days=EVERY, start="01:00", end="07:00")
    table = Timetable(windows=[night], outside=Rules(downloads=False))
    world = World(tmp_path, table, at("12:00"), UNKNOWN)
    await world.go(at("12:00"))
    await world.service.go_anyway(True)
    assert not world.queue.held
    assert await world.go(at("12:30")) == "window"
    assert not world.queue.held
    await world.service.go_anyway(False)
    assert world.queue.held
    await world.service.go_anyway(True)
    await world.go(at("01:00", 29))
    await world.go(at("07:00", 29))
    assert world.queue.held  # The choice was for that one time.


# Cuts


async def test_a_cut_pauses_before_and_starts_after(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(cuts=[CUT]), at("12:00"), UNKNOWN)
    assert await world.go(at("17:54")) == ""
    assert world.service.state()["next_cut"] == at("18:00").timestamp()
    assert await world.go(at("17:55")) == "cut"
    assert (world.until, world.synced) == (at("20:02"), 1)
    assert await world.go(at("20:01")) == "cut"
    assert await world.go(at("20:02")) == ""
    assert world.synced == 1


async def test_cuts_without_time_between_them_are_one_pause(tmp_path: Path) -> None:
    second = Cut(date="2026-12-28", start="20:05", end="21:00")
    later = Cut(date="2026-12-28", start="22:00", end="23:00")
    world = World(tmp_path, Timetable(cuts=[later, second, CUT]), at("12:00"), UNKNOWN)
    assert await world.go(at("18:30")) == "cut"
    assert world.until == at("21:02")
    assert await world.go(at("20:03")) == "cut"
    assert await world.go(at("21:02")) == ""


async def test_the_power_comes_back_early(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(cuts=[CUT]), at("12:00"), MAINS)
    assert await world.go(at("18:00"), MAINS) == "cut"  # Late: it is not out yet.
    assert await world.go(at("18:10"), BATTERY) == "cut"
    assert await world.go(at("19:00"), MAINS) == "cut"
    assert world.until == at("19:02")  # The router starts first.
    assert await world.go(at("19:02")) == ""
    assert await world.go(at("19:20"), BATTERY) == "cut"  # Out again.
    assert await world.go(at("19:30"), MAINS) == "cut"
    assert await world.go(at("19:32")) == ""
    assert await world.go(at("20:01")) == ""
    assert await world.go(at("20:30")) == ""
    assert await world.go(at("17:56", 29)) == "cut"  # Tomorrow's counts as usual.


async def test_the_power_comes_back_late(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(cuts=[CUT]), at("12:00"), MAINS)
    await world.go(at("18:01"), BATTERY)
    assert await world.go(at("20:10")) == "power_out"
    assert world.until is None
    assert await world.go(at("20:40"), MAINS) == "cut"
    assert await world.go(at("20:42")) == ""


async def test_a_laptop_that_stays_unplugged_does_not_wait_for_ever(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(cuts=[CUT]), at("12:00"), BATTERY)
    await world.go(at("18:01"))
    assert await world.go(at("21:59")) == "power_out"
    assert await world.go(at("22:00")) == ""


async def test_a_computer_that_starts_in_a_cut_has_power(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(cuts=[CUT]), at("19:00"), MAINS)
    assert await world.go(at("19:01")) == "cut"
    assert await world.go(at("19:02")) == ""
    unknown = World(tmp_path, Timetable(cuts=[CUT]), at("19:00"), UNKNOWN)
    assert await unknown.go(at("19:30")) == "cut"  # Nobody can say, so the timetable counts.
    lost = World(tmp_path, Timetable(cuts=[CUT]), at("12:00"), BATTERY)
    await lost.go(at("18:30"))
    assert await lost.go(at("20:30"), UNKNOWN) == ""


# The battery


async def test_the_battery(tmp_path: Path) -> None:
    world = World(tmp_path, Timetable(), at("12:00"), Battery(True, 21))
    assert await world.go(at("12:00")) == ""
    assert world.synced == 0
    assert await world.go(at("12:01"), Battery(True, 20)) == "low_battery"
    saved = world.synced
    assert saved > 0
    assert await world.go(at("12:01")) == "low_battery"
    assert world.synced == saved
    await world.go(at("12:02"))
    assert world.synced == saved + 1  # Once a minute, whatever else happens.
    assert await world.go(at("12:03"), MAINS) == ""
    assert await world.go(at("12:04"), Battery(True, 0)) == "low_battery"

    world.service.table = Timetable(pause_on_low_battery=False)
    assert await world.go(at("12:10"), Battery(True, 60, low=True)) == ""
    assert world.synced > saved + 1  # Not paused, but saved.
    world.service.table = Timetable(pause_on_battery=True)
    assert await world.go(at("12:11"), BATTERY) == "battery"
    assert await world.go(at("12:12"), MAINS) == ""


@pytest.fixture
def bus() -> Iterator[str]:
    with private_bus() as address:
        yield address


async def test_upower_is_read_over_dbus(bus: str) -> None:
    said: dict[str, dict[str, Any]] = {
        ROOT: {"OnBattery": ("b", True)},
        f"{ROOT}/devices/DisplayDevice": {
            "IsPresent": ("b", True),
            "Percentage": ("d", 14.6),
            "WarningLevel": ("u", 3),
        },
    }
    ready = asyncio.Event()

    async def serve() -> None:
        async with open_dbus_router(bus) as router:
            rule = MatchRule(type="method_call", interface="org.freedesktop.DBus.Properties")
            with router.filter(rule, bufsize=16) as calls:
                await Proxy(message_bus, router).RequestName(UPOWER, 0)
                ready.set()
                while True:
                    call = await calls.get()
                    path = call.header.fields[HeaderFields.path]
                    await router.send(new_method_return(call, "a{sv}", (said[path],)))

    upower = UPower(bus)
    assert await upower.read() == UNKNOWN  # Nobody has the name yet.
    task = asyncio.create_task(serve())
    await asyncio.wait_for(ready.wait(), 10)
    try:
        assert await upower.read() == Battery(True, 15, True)
        said[ROOT] = {"OnBattery": ("b", False)}
        said[f"{ROOT}/devices/DisplayDevice"] = {"IsPresent": ("b", False)}
        assert await upower.read() == Battery(False, None, False)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await upower.close()
    assert DBusAddress(ROOT).object_path == ROOT


async def test_without_a_system_bus_nobody_knows(tmp_path: Path) -> None:
    assert await UPower(f"unix:path={tmp_path}/none").read() == UNKNOWN


# Files


@pytest.fixture
def cairo() -> Iterator[None]:
    before = os.environ.get("TZ")
    os.environ["TZ"] = "Africa/Cairo"  # UTC+2 in winter.
    time.tzset()
    yield
    if before is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = before
    time.tzset()


def calendar(*events: str) -> str:
    inner = "".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT\r\n" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{inner}END:VCALENDAR\r\n"


def when(cut: Cut) -> tuple[str, str, str]:
    return cut.date or ",".join(cut.days), cut.start, cut.end


@pytest.mark.usefixtures("cairo")
@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ("DTSTART:20261229T160000Z\nDTEND:20261229T180000Z", [("2026-12-29", "18:00", "20:00")]),
        ("DTSTART:20261229T160000\nDURATION:PT1H30M", [("2026-12-29", "16:00", "17:30")]),
        (
            "DTSTART;TZID=Europe/London:20261229T160000\nDTEND;TZID=Europe/London:20261229T170000",
            [("2026-12-29", "18:00", "19:00")],
        ),
        (  # Longer than a day.
            "DTSTART:20261229T160000\nDTEND:20261230T180000",
            [("2026-12-29", "16:00", "16:00"), ("2026-12-30", "16:00", "18:00")],
        ),
        (
            "DTSTART:20261201T160000\nDTEND:20261201T170000\nRRULE:FREQ=WEEKLY;BYDAY=SU,TU",
            [("tue,sun", "16:00", "17:00")],
        ),
        (  # Monday evening in UTC is Tuesday here.
            "DTSTART:20261228T230000Z\nDTEND:20261229T000000Z\nRRULE:FREQ=WEEKLY;BYDAY=MO",
            [("tue", "01:00", "02:00")],
        ),
        (  # Every other day, three times; the first is over and one is left out.
            "DTSTART:20261227T160000\nDTEND:20261227T170000\n"
            "RRULE:FREQ=DAILY;INTERVAL=2;COUNT=3\nEXDATE:20261229T160000",
            [("2026-12-31", "16:00", "17:00")],
        ),
        (
            "DTSTART:20261228T160000\nDTEND:20261228T170000\nRRULE:FREQ=DAILY;UNTIL=20261229",
            [("2026-12-28", "16:00", "17:00"), ("2026-12-29", "16:00", "17:00")],
        ),
        (  # An alarm has a duration of its own, and long lines are folded.
            "DTSTART:20261229T160000\nDTEND:20261229T1700\n 00\n"
            "BEGIN:VALARM\nDURATION:PT5M\nEND:VALARM",
            [("2026-12-29", "16:00", "17:00")],
        ),
    ],
)
def test_calendars(event: str, expected: list[tuple[str, str, str]]) -> None:
    found = files.read(calendar(f"SUMMARY:Cut\\, north\n{event}"), at("12:00"))
    assert [when(cut) for cut in found.cuts] == expected
    assert found.cuts[0].name == "Cut, north"


def test_an_endless_event_with_an_exception_is_written_out() -> None:
    event = (
        "DTSTART:20261221T160000\nDTEND:20261221T170000\nRRULE:FREQ=WEEKLY\nEXDATE:20270104T160000"
    )
    found = files.read(calendar(event), at("12:00")).cuts
    assert [cut.date for cut in found[:2]] == ["2026-12-28", "2027-01-11"]
    assert len(found) < 60


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[" * 100_000,
        "hello",
        "[]",
        '{"format": "other", "version": 1, "cuts": []}',
        '{"format": "sayl-power", "version": 1, "cuts": [{"start": "18:00", "end": "20:00"}]}',
        json.dumps(
            {
                "format": "sayl-power",
                "version": 1,
                "cuts": [{"start": "2026-12-28T18:00:00", "end": "2026-12-28T20:00:00"}],
            }
        ),  # Without a zone nobody knows when that is.
        json.dumps(
            {
                "format": "sayl-power",
                "version": 1,
                "cuts": [{"start": "2026-12-28T18:00:00Z", "end": "2027-12-28T20:00:00Z"}],
            }
        ),
        calendar(),
        calendar("DTSTART:tomorrow\nDTEND:20261229T170000"),
        calendar("DTSTART:20261229T160000\nDURATION:soon"),
        calendar("DTSTART:20261229T160000\nDURATION:PT1H\nRRULE:FREQ=MONTHLY"),
        calendar("DTSTART:20261229T160000\nDURATION:PT1H\nRRULE:FREQ=DAILY;UNTIL=whenever"),
        calendar("DTSTART:00010101T160000\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=5"),
        calendar(*["DTSTART:20261229"] * 2001),
        "x" * (files.MAX_BYTES + 1),
    ],
)
def test_files_that_are_not_cuts(text: str) -> None:
    with pytest.raises(FileError) as error:
        files.read(text, at("12:00"))
    assert len(str(error.value)) < 200


def test_whole_days_are_passed_over() -> None:
    found = files.read(calendar("DTSTART;VALUE=DATE:20261229"), at("12:00"))
    assert (found.cuts, found.skipped) == ([], 1)


# Other programs


def document(**changes: Any) -> dict[str, Any]:
    cut = {"start": "18:00", "end": "20:00", "days": EVERY, "name": "Grid"}
    return {"format": "sayl-power", "version": 1, "cuts": [cut], **changes}


async def test_other_programs_write_a_file(tmp_path: Path) -> None:
    folder = tmp_path / "power"
    folder.mkdir()
    world = World(folder, Timetable(), at("12:00"), UNKNOWN)
    file = folder / "subat.json"
    file.write_text(json.dumps(document()))
    assert await world.go(at("18:30")) == "cut"
    assert world.service.describe()["upcoming"][0]["provider"] == "subat"
    file.write_text("half a fi")
    assert await world.go(at("18:31")) == ""
    assert world.service.describe()["providers"][0]["error"]
    until = at("18:40").astimezone().isoformat()
    file.write_text(json.dumps(document(valid_until=until)))
    assert await world.go(at("18:32")) == "cut"
    assert await world.go(at("18:41")) == ""  # It said how long it can be trusted.
    file.unlink()
    await world.go(at("18:42"))
    assert world.service.describe()["providers"] == []


# With a real sayld


@pytest.fixture
async def origin() -> AsyncIterator[Origin]:
    server = Origin()
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    async with running_stack(tmp_path) as running:
        yield running


async def reach(stack: Stack, download_id: str, *states: str) -> dict[str, Any]:
    for _ in range(600):
        body: dict[str, Any] = (await stack.client.get(f"/downloads/{download_id}")).json()
        if body["status"] in states:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError(f"still {body['status']}: {body['error']}")


async def test_a_download_waits_for_a_cut_and_then_completes(stack: Stack, origin: Origin) -> None:
    api = stack.client
    service = stack.daemon.services.power
    assert service is not None
    moment = at("12:00")
    service.clock = lambda: moment
    body = {"url": origin.url("/normal.bin"), "speed_limit": 500_000}
    body["checksum"] = f"sha256:{SHA256}"  # type: ignore[assignment]
    running = (await api.post("/downloads", json=body)).json()["id"]
    mine = (await api.post("/downloads", json={**body, "start_paused": True})).json()["id"]
    await reach(stack, running, "active")

    cut = {"start": "12:00", "end": "13:00", "days": EVERY}
    answer = await api.put("/power", json={"cuts": [cut]})
    assert answer.status_code == 200, answer.text
    assert answer.json()["state"]["hold"] == "cut"
    assert (await reach(stack, running, "paused", "completed"))["status"] == "paused"
    queue = (await api.get("/queue")).json()
    assert (queue["running"], queue["waiting"]) == (True, True)
    waiting = (await api.post("/downloads", json=body)).json()["id"]
    await asyncio.sleep(1.2)
    assert (await reach(stack, waiting, "queued", "active", "completed"))["status"] == "queued"

    # The person stops the queue in the cut: its end does not start it.
    await api.post("/queue/stop")
    moment = at("14:00")
    await service.look()
    assert (await reach(stack, running, "paused", "active"))["status"] == "paused"
    await api.post("/queue/start")
    for download in (running, waiting):
        await api.patch(f"/downloads/{download}", json={"speed_limit": 0})
        done = await reach(stack, download, "completed", "failed")
        assert done["status"] == "completed", done["error"]
    assert (await reach(stack, mine, "paused", "active", "completed"))["status"] == "paused"


async def test_what_a_cut_paused_goes_on_after_a_restart(tmp_path: Path, origin: Origin) -> None:
    async with running_stack(tmp_path) as stack:
        body = {"url": origin.url("/normal.bin"), "speed_limit": 500_000}
        download = (await stack.client.post("/downloads", json=body)).json()["id"]
        await reach(stack, download, "active")
        now = datetime.now()
        cut = {
            "date": now.date().isoformat(),
            "start": f"{now:%H:%M}",
            "end": f"{now + timedelta(hours=1):%H:%M}",
        }
        await stack.client.put("/power", json={"cuts": [cut]})
        await reach(stack, download, "paused")
    async with running_stack(tmp_path) as stack:  # Still in it.
        await asyncio.sleep(1.2)
        assert (await reach(stack, download, "paused", "active"))["status"] == "paused"
        await stack.client.put("/power", json={})
        await stack.client.patch(f"/downloads/{download}", json={"speed_limit": 0})
        await reach(stack, download, "completed")


async def test_the_power_endpoints(stack: Stack, tmp_path: Path) -> None:
    api = stack.client
    limits = {"days": EVERY, "start": "00:00", "end": "00:00", "speed_limit": 1000}
    assert (await api.put("/power", json={"windows": [limits]})).status_code == 200
    queue = stack.daemon.services.queue
    await api.put("/settings", json={"speed_limit": 5000})
    assert (queue.limit, queue.window_limit) == (5000, 1000)
    await api.put("/power", json={})
    assert (queue.limit, queue.window_limit) == (5000, None)

    text = calendar("DTSTART:20261201T160000\nDURATION:PT1H\nRRULE:FREQ=DAILY")
    added = (await api.post("/power/import", json={"text": text})).json()
    assert added == {"added": 1, "skipped": 0}
    again = (await api.post("/power/import", json={"text": text})).json()
    assert again == {"added": 0, "skipped": 1}
    bad = await api.post("/power/import", json={"text": "hello", "replace": True})
    assert bad.status_code == 422
    assert len((await api.get("/power")).json()["timetable"]["cuts"]) == 1

    assert (await api.put("/power/providers/nour", json=document())).status_code == 204
    file = tmp_path / ".config/sayl/power/nour.json"
    assert file.stat().st_mode & 0o777 == 0o600
    found = (await api.get("/power")).json()
    assert [row["name"] for row in found["providers"]] == ["nour"]
    assert {row["provider"] for row in found["upcoming"]} == {"", "nour"}
    assert (await api.put("/power/providers/nour", json={"cuts": []})).status_code == 422
    assert (await api.put("/power/providers/..", json=document())).status_code in (404, 405, 422)
    assert (await api.put("/power/providers/.hidden", json=document())).status_code == 422
    assert (await api.delete("/power/providers/nour")).status_code == 204
    assert not file.exists()
    assert (await api.delete("/power/providers/nour")).status_code == 404

    assert (await api.put("/settings", json={"power": {}})).status_code == 422
    exported = (await api.get("/settings/export")).json()
    assert len(exported["settings"]["power"]["cuts"]) == 1
    await api.put("/power", json={})
    assert (await api.post("/settings/import", json=exported)).status_code == 200
    assert len((await api.get("/power")).json()["timetable"]["cuts"]) == 1
    exported["settings"]["power"] = {"before_minutes": -1}
    assert (await api.post("/settings/import", json=exported)).status_code == 422
