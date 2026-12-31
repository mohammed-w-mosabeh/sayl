/** Helpers for the history and settings files. The daemon validates it; this only catches the obvious. */

export function historyFileName(now: Date): string {
  const day = now.toISOString().slice(0, 10);
  return `sayl-history-${day}.json`;
}

export function settingsFileName(now: Date): string {
  return historyFileName(now).replace("history", "settings");
}

function parseExport(text: string, format: string): Record<string, unknown> | null {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return null;
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const document = value as Record<string, unknown>;
  return document.format === format ? document : null;
}

/** The parsed file if it looks like a Sayl history export, else null. */
export function parseHistory(text: string): Record<string, unknown> | null {
  const document = parseExport(text, "sayl-history");
  return document && Array.isArray(document.downloads) ? document : null;
}

/** The parsed file if it looks like a Sayl settings export, else null. */
export function parseSettings(text: string): Record<string, unknown> | null {
  return parseExport(text, "sayl-settings");
}

/** Outside the desktop app: hand the export to the browser as a file. */
export function downloadJson(document: unknown, name: string): void {
  const blob = new Blob([JSON.stringify(document, null, 1)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = Object.assign(window.document.createElement("a"), { href: url, download: name });
  link.click();
  URL.revokeObjectURL(url);
}
