# Power schedule

How Sayl follows power cuts and data bundles, and how another program can tell it about cuts.

## What Sayl does

Every five seconds `sayld` decides whether downloads may run. The first reason that applies counts:

1. **`cut`**: from `before_minutes` (5) before a cut until `after_minutes` (2) after it. Cuts too close together to start in between are one pause.
2. **`power_out`**: the cut should be over, but the computer is still on battery. After two hours Sayl stops waiting.
3. **`low_battery`**: UPower calls the battery low, or it is at `low_battery_percent` (20) or below. Can be switched off.
4. **`battery`**: on battery at all. Off by default.
5. **`window`**: the download window that counts now, or the time outside all windows, does not allow downloads.
6. **`connection`**: the main connection may not be used at this hour. Most downloads take it, so all of them wait.

While one applies, running downloads are paused, nothing new starts, and everything is written to the disk. Captured browser streams go on, because a browser's connection cannot wait; if the power goes, they are recovered at the next start. When the reason ends, exactly the downloads it paused go on. What you paused yourself stays paused, and a queue you stopped stays stopped. **Download anyway** ignores the reason until it ends.

If the battery shows that the power came back early, Sayl goes on `after_minutes` later. A computer that starts in the middle of a cut and is on mains power has its power back too. Without UPower only the clock counts.

A server that cannot resume downloads makes one start over, or fail, after a pause. That is the same for a pause by hand.

At a low battery everything is written to the disk once a minute, also when downloads go on.

Times are those of the clock on the wall, on this computer.

## Download windows

A window has days, a start and an end, and rules: whether downloads run, a speed limit that replaces the usual one, and which internet connections may be used (`all`, `unmetered`, or a list). An end at or before the start is on the next day. If two overlap, the first in the list counts. Outside every window the `outside` rules count.

## For other programs

A program tells Sayl about the cuts it knows in one JSON document. Either way works, and both end up in the same place:

- **A file:** write `~/.config/sayl/power/<name>.json` (`$XDG_CONFIG_HOME` is respected). Write a temporary file with another ending in the same folder and rename it, so that Sayl never reads half of one. Sayl looks every five seconds. Delete the file to take the cuts back.
- **The local API:** `PUT /power/providers/<name>` on `http://127.0.0.1:6971`, with `Authorization: Bearer <token>` from `~/.config/sayl/token`. `DELETE` takes the cuts back. The answer to a bad document says what is wrong with it.

`<name>` has up to 64 letters, digits, dots, dashes and underscores. Up to 20 programs, 1 MB and 1000 cuts each. Each `PUT` or file replaces what that program said before.

```json
{
  "format": "sayl-power",
  "version": 1,
  "valid_until": "2026-12-30T00:00:00+02:00",
  "cuts": [
    { "name": "Line 4", "start": "2026-12-28T18:00:00+02:00", "end": "2026-12-28T20:00:00+02:00" },
    { "name": "Every Friday", "days": ["fri"], "start": "09:00", "end": "11:00" }
  ]
}
```

- `format` and `version` are required, as they are here.
- A cut is either one time, with `start` and `end` in ISO 8601 **with** a time zone and at most 31 days long, or weekly, with `days` (`mon` to `sun`) and `start` and `end` as `HH:MM` on the local clock.
- `name` is optional and is shown to the person.
- `valid_until` is optional. After it the cuts no longer count, so a program that stopped running cannot hold downloads for ever.
- Unknown fields are ignored.

For "the power is going out now", send a cut that starts now. For "the power is back", send the document without it.

`GET /power` answers with the state, the timetable, the programs, and the cuts of the next seven days. The WebSocket sends `power.updated` with the state whenever it changes, and `power.changed` when the timetable does.

## Files a person imports

`sayl power cut import FILE`, or **Import a calendar or JSON**, reads the document above, or an iCalendar file (`.ics`): single events, and daily or weekly ones with `INTERVAL`, `BYDAY`, `UNTIL`, `COUNT` and `EXDATE`. Endless ones become weekly cuts; the others are written out for a year. Whole-day events are passed over. A time zone that this computer does not know, such as Outlook's own names, is read as local time. A file with a mistake changes nothing.
