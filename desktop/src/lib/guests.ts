import type { Schemas } from "@/lib/api/client";
import type { Key } from "@/lib/i18n";

export type Guests = Schemas["GuestsOut"];
export type GuestRow = Schemas["GuestOut"];

export const GUESTS = ["guests"] as const;

/** Why guest mode could not start, as a sentence; anything else is shown as it came. */
export function guestProblem(problem: string): Key | null {
  if (problem === "no_network") return "guests.problem.no_network";
  if (problem === "port") return "guests.problem.port";
  return null;
}

export function usedPercent(guest: Pick<GuestRow, "quota" | "used">): number {
  return guest.quota > 0 ? Math.min(100, (guest.used / guest.quota) * 100) : 0;
}
