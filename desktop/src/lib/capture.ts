import type { components } from "@/lib/api/schema";
import type { Key } from "@/lib/i18n";

export type Capture = components["schemas"]["CaptureOut"];
export type Passthrough = components["schemas"]["PassthroughOut"];

export const CAPTURE = ["capture", "status"] as const;
export const PASSTHROUGH = ["capture", "passthrough"] as const;

export interface Step {
  store: string;
  target: string;
  outcome: string;
  detail: string;
}

/** Does any browser or the system trust this machine's certificate? */
export function trusted(capture: Capture): boolean {
  const ca = capture.ca as { stores?: unknown[]; system?: boolean } | null | undefined;
  return !!ca && (!!ca.system || !!ca.stores?.length);
}

/** Turning capture on asks for consent first, unless the certificate is already in place. */
export function needsConsent(capture: Capture, turnOn: boolean): boolean {
  return turnOn && !trusted(capture);
}

export function problemKey(capture: Capture): Key | null {
  return capture.problem ? `capture.problem.${capture.problem}` : null;
}

/** What went wrong in a report about the trust stores, one line per store. */
export function failures(report: Record<string, unknown>): string[] {
  const steps = Array.isArray(report.steps) ? (report.steps as Step[]) : [];
  return steps
    .filter((step) => step.outcome === "failed")
    .map((step) => [step.store, step.detail].filter(Boolean).join(": "));
}

export function hostLines(text: string): string[] {
  return [...new Set(text.split(/[\s,\u060C]+/).filter(Boolean))];
}

/** The switched-off built-in hosts after one of them is flipped. */
export function toggleBuiltin(list: Passthrough, host: string, enabled: boolean): string[] {
  const off = new Set(list.builtin.filter((item) => !item.enabled).map((item) => item.host));
  if (enabled) off.delete(host);
  else off.add(host);
  return [...off];
}

export function minutesLeft(until: number, now: number = Date.now()): number {
  return Math.max(1, Math.round((until - now / 1000) / 60));
}
