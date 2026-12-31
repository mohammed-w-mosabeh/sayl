import type { Schemas } from "@/lib/api/client";
import type { I18n, Key } from "@/lib/i18n";

export type Power = Schemas["PowerOut"];
export type PowerState = Schemas["PowerState"];
export type Timetable = Schemas["Timetable"];
export type Window = Schemas["Window"];
export type Cut = Schemas["Cut"];
export type Rules = Schemas["Rules"];
export type Day = NonNullable<Window["days"]>[number];

export const POWER = ["power"] as const;
export const WEEK: readonly Day[] = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]; // As Date.getDay.
const HOLDS = ["cut", "power_out", "low_battery", "battery", "window", "connection"] as const;
const DAY_MINUTES = 24 * 60;

export function isPowerEvent(event: { event: string }): boolean {
  return event.event.startsWith("power.");
}

/** A time today, or with its day. */
export function clock(i18n: I18n, stamp: number, now = new Date()): string {
  const when = new Date(stamp * 1000);
  const today = when.toDateString() === now.toDateString();
  return new Intl.DateTimeFormat(i18n.locale, {
    hour: "numeric",
    minute: "2-digit",
    ...(today ? {} : { weekday: "short" }),
  }).format(when);
}

/** "Paused until 18:00 (power cut)", or null while nothing holds the downloads. */
export function holdText(i18n: I18n, state: PowerState | undefined, now = new Date()): string | null {
  if (!state?.hold || state.anyway) return null;
  const known = (HOLDS as readonly string[]).includes(state.hold);
  const reason = i18n.t((known ? `power.hold.${state.hold}` : "time.unknown") as Key);
  return state.until
    ? i18n.t("power.paused_until", { when: clock(i18n, state.until, now), reason })
    : i18n.t("power.paused", { reason });
}

export function dayName(i18n: I18n, day: Day, style: "short" | "long" = "short"): string {
  const date = new Date(2026, 0, 4 + WEEK.indexOf(day)); // 4 January 2026 is a Sunday.
  return new Intl.DateTimeFormat(i18n.locale, { weekday: style }).format(date);
}

function minutes(time: string): number {
  const [hour = 0, minute = 0] = time.split(":").map(Number);
  return hour * 60 + minute;
}

export interface Block {
  key: string;
  start: number; // Percent of the day.
  size: number;
  label: string;
}

export function dayAfter(day: Date, count: number): Date {
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() + count);
}

const share = (value: number) => (value / DAY_MINUTES) * 100;

/** Where the weekly windows lie on one day, with the end of the ones that began the day before. */
export function windowBlocks(windows: Window[], day: Date): Block[] {
  const today = WEEK[day.getDay()] as Day;
  const before = WEEK[(day.getDay() + 6) % 7] as Day;
  const blocks: Block[] = [];
  windows.forEach((window, index) => {
    if (window.enabled === false) return;
    const start = minutes(window.start);
    const end = minutes(window.end);
    const label = `${window.name || ""} ${window.start}–${window.end}`.trim();
    const add = (from: number, to: number, part: string) => {
      if (to > from) {
        blocks.push({ key: `${window.id ?? index}-${part}`, start: share(from), size: share(to - from), label });
      }
    };
    if (window.days?.includes(today)) add(start, end > start ? end : DAY_MINUTES, "a");
    if (window.days?.includes(before) && end <= start) add(0, end, "b");
  });
  return blocks;
}

export function cutBlocks(cuts: Power["upcoming"], day: Date): Block[] {
  const next = dayAfter(day, 1);
  const at = (stamp: number) => {
    const when = new Date(stamp * 1000);
    if (when <= day) return 0;
    return when >= next ? DAY_MINUTES : when.getHours() * 60 + when.getMinutes();
  };
  return cuts
    .map((cut) => ({ cut, from: at(cut.start), to: at(cut.end) }))
    .filter(({ from, to }) => to > from)
    .map(({ cut, from, to }) => ({
      key: `${cut.provider}-${cut.start}-${cut.end}`,
      start: share(from),
      size: share(to - from),
      label: [cut.name, cut.provider].filter(Boolean).join(" · "),
    }));
}

/** What a rule means, in a few words. */
export function rulesText(i18n: I18n, rules: Rules, names: Record<string, string>): string {
  if (rules.downloads === false) return i18n.t("power.rules.none");
  const limit = rules.speed_limit ?? null;
  const speed =
    limit === null
      ? i18n.t("power.speed.usual")
      : limit === 0
        ? i18n.t("power.speed.full")
        : i18n.t("power.speed.at", { limit: Math.round(limit / 1024) });
  const sources = rules.sources ?? "all";
  if (sources === "all") return speed;
  const which =
    sources === "unmetered"
      ? i18n.t("power.sources.unmetered")
      : i18n.t("power.sources.only", { names: sources.map((key) => names[key] ?? key).join(", ") });
  return `${speed} · ${which}`;
}
