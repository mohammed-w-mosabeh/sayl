import type { Schemas } from "@/lib/api/client";
import type { Key } from "@/lib/i18n";

export type Sources = Schemas["SourcesOut"];
export type SourceRow = Schemas["SourceOut"];

export const SOURCES = ["sources"] as const;
export const MIB = 1024 * 1024;
export const MODES = ["auto", "always", "off"] as const;

const STATES = [
  "ok",
  "off",
  "not_now",
  "no_quota",
  "quota_used",
  "failing",
  "down",
  "no_address",
  "no_route",
  "strict_filter",
  "virtual",
  "gone",
  "phone_off",
  "phone_battery",
  "phone_hot",
  "phone_roaming",
  "phone_saver",
  "phone_no_network",
  "phone_quota",
] as const;
const KINDS = ["wifi", "ethernet", "usb", "hotspot", "cellular", "phone", "guest", "mirror", "vpn", "virtual"] as const;
const REASONS = [
  "one_source",
  "shared_line",
  "vpn",
  "proxy",
  "single_use",
  "small",
  "no_ranges",
  "no_validator",
  "differs",
  "refused",
  "redirect",
  "unreachable",
  "off",
  "no_hash",
  "cors",
  "private_link",
] as const;

function known<T extends string>(list: readonly T[], value: string): T | null {
  return (list as readonly string[]).includes(value) ? (value as T) : null;
}

/** The daemon's short codes as catalog keys; a code from a newer daemon reads as unknown. */
export function stateKey(state: string): Key {
  const found = known(STATES, state);
  return found ? `sources.state.${found}` : "time.unknown";
}

export function kindKey(kind: string): Key {
  const found = known(KINDS, kind);
  return found ? `sources.kind.${found}` : "time.unknown";
}

export function reasonKey(reason: string): Key | null {
  const found = known(REASONS, reason);
  return found ? `sources.reason.${found}` : null;
}

const PHONES = ["usb", "hotspot", "cellular", "phone"];
const AWAY = ["down", "gone", "no_address", "no_route", "virtual", "phone_off"];

/** A phone's connection that works and that nobody has said yes or no to. */
export function undecidedPhone(rows: SourceRow[]): SourceRow | undefined {
  return rows.find(
    (row) =>
      PHONES.includes(row.kind) &&
      row.metered &&
      (row.rule.enabled ?? null) === null &&
      !AWAY.includes(row.state),
  );
}

export function quotaPercent(row: SourceRow): number | null {
  const limit = row.rule.quota ?? 0;
  return limit > 0 ? Math.min(100, (row.used / limit) * 100) : null;
}

/** A whole number from what was typed, in units of `unit`; empty or nonsense is 0, "none". */
export function amount(text: string, unit: number): number {
  const value = Number(text.trim());
  return Number.isFinite(value) && value > 0 ? Math.round(value * unit) : 0;
}

export function shownAmount(value: number, unit: number): string {
  return value > 0 ? String(Math.round((value / unit) * 100) / 100) : "";
}

export interface Used {
  key: string;
  name: string;
  bytes: number;
  speed: number; // B/s, while it runs.
  mirror: boolean;
}

type Part = { name?: string; bytes?: number; speed?: number; kind?: string };

/** What a download's `swarm` field says: bytes by connection, or why there was only one. */
export function downloadSources(swarm: Record<string, unknown>): { used: Used[]; reason: string } {
  const used = Object.entries((swarm.used ?? {}) as Record<string, Part>).map(
    ([key, part]) => ({
      key,
      name: part.name ?? key,
      bytes: part.bytes ?? 0,
      speed: part.speed ?? 0,
      mirror: part.kind === "mirror",
    }),
  );
  return { used, reason: typeof swarm.reason === "string" ? swarm.reason : "" };
}
