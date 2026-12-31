"use client";

import { create } from "zustand";
import type { Language } from "@/lib/i18n";

export type Theme = "system" | "light" | "dark";
export type Filter =
  | "all"
  | "active"
  | "queued"
  | "paused"
  | "completed"
  | "failed"
  | "needs_refresh";

export interface Prefs {
  language: Language;
  theme: Theme;
  notifications: boolean;
  /** Offer videos sayl-capture sees in a floating bar. */
  videoBar: boolean;
  /** Whether the introduction was closed once. */
  welcomed: boolean;
}

const KEY = "sayl.prefs";
export const DEFAULT_PREFS: Prefs = {
  language: "en",
  theme: "system",
  notifications: true,
  videoBar: true,
  welcomed: false,
};

/**
 * Appearance is cached here so the first frame is already in the right language and theme.
 * The daemon's `ui` setting is the durable copy; see `useSyncPrefs`.
 */
export function readCachedPrefs(): Prefs {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) return normalizePrefs(JSON.parse(raw));
  } catch {
    // Storage may be unavailable; the defaults still render.
  }
  if (typeof navigator !== "undefined" && navigator.language.toLowerCase().startsWith("ar")) {
    return { ...DEFAULT_PREFS, language: "ar" };
  }
  return DEFAULT_PREFS;
}

export function hasCachedPrefs(): boolean {
  try {
    return localStorage.getItem(KEY) !== null;
  } catch {
    return false;
  }
}

export function normalizePrefs(value: unknown): Prefs {
  const source = (value && typeof value === "object" ? value : {}) as Partial<Prefs>;
  return {
    language: source.language === "ar" ? "ar" : "en",
    theme: source.theme === "light" || source.theme === "dark" ? source.theme : "system",
    notifications: source.notifications !== false,
    videoBar: source.videoBar !== false,
    welcomed: source.welcomed === true,
  };
}

function cache(prefs: Prefs): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    // Not fatal: the daemon keeps the durable copy.
  }
}

interface UiState {
  prefs: Prefs;
  /** Whether this webview had its own copy at start; if not, the daemon's copy wins. */
  prefsCached: boolean;
  prefsLoaded: boolean;
  /** The daemon's copy was looked at too, so `prefs` is what the person chose. */
  prefsReady: boolean;
  setPrefsReady: () => void;
  bootPrefs: () => void;
  setPrefs: (prefs: Partial<Prefs>) => void;
  filter: Filter;
  setFilter: (filter: Filter) => void;
  category: string | null;
  setCategory: (category: string | null) => void;
  search: string;
  setSearch: (search: string) => void;
  selected: string | null;
  select: (id: string | null) => void;
  /** `phoneLink` is the waiting link from a phone that this dialog answers. */
  adding: { open: boolean; url: string; phoneLink: string };
  openAdd: (url?: string, phoneLink?: string) => void;
  closeAdd: () => void;
  /** The consent dialog on the settings page; the tray can ask for it too. */
  captureConsent: boolean;
  askCaptureConsent: (open: boolean) => void;
  /** The introduction, which settings can show again. */
  intro: boolean;
  showIntro: (open: boolean) => void;
  live: boolean;
  setLive: (live: boolean) => void;
}

export const useUi = create<UiState>((set) => ({
  prefs: DEFAULT_PREFS,
  prefsCached: false,
  prefsLoaded: false,
  prefsReady: false,
  setPrefsReady: () => set({ prefsReady: true }),
  bootPrefs: () =>
    set({ prefs: readCachedPrefs(), prefsCached: hasCachedPrefs(), prefsLoaded: true }),
  setPrefs: (changes) =>
    set((state) => {
      const prefs = normalizePrefs({ ...state.prefs, ...changes });
      cache(prefs);
      return { prefs };
    }),
  filter: "all",
  setFilter: (filter) => set({ filter, category: null }),
  category: null,
  setCategory: (category) => set({ category, filter: "all" }),
  search: "",
  setSearch: (search) => set({ search }),
  selected: null,
  select: (selected) => set({ selected }),
  adding: { open: false, url: "", phoneLink: "" },
  openAdd: (url = "", phoneLink = "") => set({ adding: { open: true, url, phoneLink } }),
  closeAdd: () => set({ adding: { open: false, url: "", phoneLink: "" } }),
  captureConsent: false,
  askCaptureConsent: (captureConsent) => set({ captureConsent }),
  intro: false,
  showIntro: (intro) => set({ intro }),
  live: false,
  setLive: (live) => set({ live }),
}));
