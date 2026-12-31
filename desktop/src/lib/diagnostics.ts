import type { components } from "@/lib/api/schema";
import type { Key } from "@/lib/i18n";

export type Check = components["schemas"]["CheckOut"];

/** sayld names its checks in English; tool names such as ffmpeg stay as they are. */
const LABELS: Record<string, Key> = {
  "js runtime": "diag.check.js_runtime",
  "certutil": "diag.check.certutil",
  "keyring": "diag.check.keyring",
  "session": "diag.check.session",
  "capture listener": "diag.check.listener",
  "system proxy": "diag.check.system_proxy",
  "redirect rules": "diag.check.redirect",
  "proxy variables": "diag.check.proxy_variables",
  "no_proxy": "diag.check.no_proxy",
  "CA variables": "diag.check.ca_variables",
  "session environment": "diag.check.session_env",
  "capture CA": "diag.check.ca",
  "CA private key": "diag.check.ca_key",
  "api.anthropic.com passthrough": "diag.check.passthrough",
};

export function checkLabel(name: string): Key | null {
  return LABELS[name] ?? null;
}

const ORDER = { fail: 0, warn: 1, ok: 2 };

/** Problems first, otherwise in the order sayld gave. */
export function sortChecks(checks: readonly Check[]): Check[] {
  return [...checks].sort((a, b) => ORDER[a.status] - ORDER[b.status]);
}

/** Is there something the Repair button fixes? Trusting the certificate is a choice, not a repair. */
export function needsRepair(checks: readonly Check[]): boolean {
  return checks.some((check) => check.status !== "ok" && check.repair && check.repair !== "install-ca");
}
