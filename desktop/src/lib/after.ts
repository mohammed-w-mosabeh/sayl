import type { Schemas } from "@/lib/api/client";
import { bytes } from "@/lib/format";
import type { I18n } from "@/lib/i18n";

export type After = Schemas["AfterOut"];
export type AfterOptions = Schemas["Options"];
export type Rule = Schemas["Rule"];
export type Entry = Schemas["JournalOut"];
export type Preview = Schemas["PreviewRow"];

export const AFTER = ["after"] as const;
export const JOURNAL = ["after", "journal"] as const;
const MB = 1024 * 1024;

export function isAfterEvent(event: { event: string }): boolean {
  return event.event.startsWith("after.");
}

/** The last part of a path or link. */
export function fileName(path: string): string {
  return path.split("/").filter(Boolean).at(-1) ?? path;
}

export function isArchive(name: string, formats: readonly string[]): boolean {
  const lower = name.toLowerCase();
  return formats.some((ending) => lower.endsWith(ending) && lower.length > ending.length);
}

/** "iso, img · debian.org · from 500 MB" */
export function conditions(i18n: I18n, { when }: Rule): string {
  return [
    when.types?.join(", "),
    when.sites?.join(", "),
    when.name,
    when.min_size ? i18n.t("after.rule.from", { size: bytes(i18n, when.min_size) }) : "",
    when.max_size ? i18n.t("after.rule.up_to", { size: bytes(i18n, when.max_size) }) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** A rule as the form holds it: every field a text. */
export interface Draft {
  id?: string;
  enabled: boolean;
  name: string;
  types: string;
  sites: string;
  pattern: string;
  min: string;
  max: string;
  folder: string;
}

export const NEW_RULE: Draft = {
  enabled: true,
  name: "",
  types: "",
  sites: "",
  pattern: "",
  min: "",
  max: "",
  folder: "",
};

const megabytes = (size: number | undefined) => (size ? String(Math.round((size / MB) * 100) / 100) : "");
const list = (text: string) => text.split(/[\s,،]+/).filter(Boolean);
const size = (text: string) => Math.max(0, Math.round((Number(text) || 0) * MB));

export function draftOf(rule: Rule): Draft {
  return {
    id: rule.id,
    enabled: rule.enabled !== false,
    name: rule.name ?? "",
    types: (rule.when.types ?? []).join(", "),
    sites: (rule.when.sites ?? []).join(", "),
    pattern: rule.when.name ?? "",
    min: megabytes(rule.when.min_size),
    max: megabytes(rule.when.max_size),
    folder: rule.move_to,
  };
}

export function ruleOf(draft: Draft): Rule {
  return {
    ...(draft.id ? { id: draft.id } : {}),
    enabled: draft.enabled,
    name: draft.name.trim(),
    when: {
      types: list(draft.types),
      sites: list(draft.sites),
      name: draft.pattern,
      min_size: size(draft.min),
      max_size: size(draft.max),
    },
    move_to: draft.folder.trim(),
  };
}

export function isComplete(draft: Draft): boolean {
  const { when, move_to } = ruleOf(draft);
  return !!move_to && !!(when.types?.length || when.sites?.length || when.name || when.min_size || when.max_size);
}

/** The rules in a file, or null when it is not one. The daemon checks each of them. */
export function rulesIn(text: string): Rule[] | null {
  try {
    const value = JSON.parse(text) as { format?: unknown; version?: unknown; rules?: unknown };
    if (value?.format !== "sayl-rules" || value.version !== 1 || !Array.isArray(value.rules)) return null;
    return value.rules as Rule[];
  } catch {
    return null;
  }
}
