"""The timetable: download windows and power cuts, and what they mean at a given moment.

Pure functions over local wall-clock times without a zone: a cut at 18:00 is at 18:00 on the wall,
whatever daylight saving does. The service in service.py adds the battery and the clock.
"""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from daemon.models import new_id

Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: tuple[Day, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Key = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
SourceKey = Annotated[str, Field(min_length=1, max_length=80)]
MAX_CUTS = 1000
AHEAD = timedelta(days=8)  # A weekly entry comes round within this.


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rules(_Strict):
    """What downloads may do for a while."""

    downloads: bool = True
    speed_limit: int | None = Field(default=None, ge=0, le=1 << 50)  # None: the usual. 0: none.
    # Every connection that is switched on, those without a data limit, or only these keys.
    sources: Literal["all", "unmetered"] | Annotated[list[SourceKey], Field(max_length=32)] = "all"


class _Weekly(_Strict):
    id: Key = Field(default_factory=new_id)
    name: str = Field(default="", max_length=100)
    enabled: bool = True
    days: list[Day] = Field(default=[], max_length=7)
    start: Clock
    end: Clock  # The same as start, or earlier: on the next day.

    @field_validator("days")
    @classmethod
    def _in_order(cls, value: list[Day]) -> list[Day]:
        return [day for day in DAYS if day in value]


class Window(_Weekly, Rules):
    @model_validator(mode="after")
    def _some_day(self) -> "Window":
        if not self.days:
            raise ValueError("a window needs at least one day")
        return self


class Cut(_Weekly):
    """A power cut: every week on some days, or once on a date."""

    date: str = ""  # YYYY-MM-DD.

    @model_validator(mode="after")
    def _when(self) -> "Cut":
        if bool(self.days) == bool(self.date):
            raise ValueError("a cut needs either days or a date")
        if self.date:
            self.date = date.fromisoformat(self.date).isoformat()
        return self


class Timetable(_Strict):
    windows: list[Window] = Field(default=[], max_length=50)  # The first that fits counts.
    outside: Rules = Rules()  # When no window fits.
    cuts: list[Cut] = Field(default=[], max_length=MAX_CUTS)
    before_minutes: int = Field(default=5, ge=0, le=120)  # Pause this long before a cut.
    after_minutes: int = Field(default=2, ge=0, le=120)  # The router needs a moment too.
    pause_on_battery: bool = False
    pause_on_low_battery: bool = True
    low_battery_percent: int = Field(default=20, ge=1, le=90)

    @model_validator(mode="after")
    def _ids(self) -> "Timetable":
        for rows in (self.windows, self.cuts):
            if len({row.id for row in rows}) != len(rows):
                raise ValueError("two entries have the same id")
        return self


@dataclass(frozen=True, order=True)
class Span:
    start: datetime
    end: datetime
    name: str = ""
    provider: str = ""  # Which program said so. "" for the person's own.


def _span(day: date, entry: _Weekly, provider: str = "") -> Span:
    start = datetime.combine(day, time.fromisoformat(entry.start))
    end = datetime.combine(day, time.fromisoformat(entry.end))
    return Span(start, end if end > start else end + timedelta(days=1), entry.name, provider)


def spans(
    entries: Iterable[Window | Cut], now: datetime, *, ahead: timedelta = AHEAD, provider: str = ""
) -> Iterator[Span]:
    """Every occurrence that touches the time from yesterday until `ahead`."""
    first = now.date() - timedelta(days=1)
    days = [first + timedelta(days=n) for n in range((now + ahead - now).days + 3)]
    for entry in entries:
        if not entry.enabled:
            continue
        if isinstance(entry, Cut) and entry.date:
            only = date.fromisoformat(entry.date)
            if first <= only <= days[-1]:
                yield _span(only, entry, provider)
            continue
        for day in days:
            if DAYS[day.weekday()] in entry.days:
                yield _span(day, entry, provider)


def upcoming(cuts: Iterable[Span], now: datetime) -> list[Span]:
    return sorted({cut for cut in cuts if cut.end > now})


def around(cuts: Sequence[Span], now: datetime, before: timedelta, after: timedelta) -> Span | None:
    """The pause that covers this moment: from before a cut until after it, with the cuts that
    follow too closely to start again in between."""
    covering = [cut for cut in cuts if cut.start - before <= now < cut.end + after]
    if not covering:
        return None
    first = min(covering)
    end = max(cut.end for cut in covering) + after
    for cut in sorted(cuts):
        if cut.start > now and cut.start - before <= end:
            end = max(end, cut.end + after)
    return Span(first.start - before, end, first.name, first.provider)


def window_at(table: Timetable, now: datetime) -> Window | None:
    return next(
        (
            window
            for window in table.windows
            if any(span.start <= now < span.end for span in spans([window], now))
        ),
        None,
    )


def next_change(table: Timetable, now: datetime, *, to_downloads: bool = False) -> datetime | None:
    """When another window, or none, begins to count, or when downloads may run again."""
    edges = {edge for span in spans(table.windows, now) for edge in (span.start, span.end)}
    current = window_at(table, now)
    for edge in sorted(edge for edge in edges if edge > now):
        then = window_at(table, edge)
        if (then or table.outside).downloads if to_downloads else then is not current:
            return edge
    return None
