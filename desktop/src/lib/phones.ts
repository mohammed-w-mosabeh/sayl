import type { Schemas } from "@/lib/api/client";
import type { DaemonEvent } from "@/lib/events";
import type { Key } from "@/lib/i18n";

export type Phones = Schemas["PhonesOut"];
export type PhoneRow = Schemas["PhoneOut"];
export type Offer = Schemas["PairingOut"];

export const PHONES = ["phones"] as const;

/** The empty border a scanner needs around a QR code, in modules. */
const QUIET = 4;

/** Phones and what they send: these never change the downloads list by themselves. */
export function isPhoneEvent(event: DaemonEvent): boolean {
  return event.event.startsWith("phone.");
}

/** The dark modules as one SVG path, a rectangle per run, and the side of the square. */
export function qrPath(rows: string[]): { path: string; side: number } {
  const path = rows.flatMap((row, y) =>
    [...row.matchAll(/1+/g)].map(
      (run) => `M${run.index + QUIET} ${y + QUIET}h${run[0].length}v1h-${run[0].length}z`,
    ),
  );
  return { path: path.join(""), side: rows.length + 2 * QUIET };
}

const PROBLEMS = ["no_network", "port", "too_many_phones"] as const;

/** The daemon's short code as a sentence; anything else is shown as it came. */
export function problemKey(problem: string): Key | null {
  const found = PROBLEMS.find((item) => item === problem);
  return found ? `phones.problem.${found}` : null;
}

/** Whole seconds until the code expires, never below zero. */
export function secondsLeft(until: number, now: number): number {
  return Math.max(0, Math.ceil(until - now / 1000));
}

/** The phone that was not there before pairing began, or came back with a new pairing. */
export function newlyPaired(before: PhoneRow[], after: PhoneRow[]): PhoneRow | null {
  const known = new Map(before.map((phone) => [phone.id, phone.paired_at]));
  return after.find((phone) => known.get(phone.id) !== phone.paired_at) ?? null;
}
