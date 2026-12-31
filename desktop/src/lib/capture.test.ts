import { describe, expect, it } from "vitest";
import { applyEvent } from "./events";
import { failures, hostLines, minutesLeft, needsConsent, problemKey, toggleBuiltin, trusted, type Capture } from "./capture";
import ar from "./i18n/ar.json";
import en from "./i18n/en.json";

const capture = (changes: Partial<Capture> = {}): Capture => ({
  health: "off",
  problem: "",
  enabled: false,
  state: "off",
  error: "",
  port: 6972,
  system_proxy: false,
  ca: null,
  ...changes,
});
const ca = (stores: unknown[], system = false) => ({ name: "Sayl local CA", stores, system });

describe("capture", () => {
  it("asks for consent before turning on, until a store has the certificate", () => {
    expect(needsConsent(capture(), true)).toBe(true);
    expect(needsConsent(capture({ ca: ca([]) }), true)).toBe(true);
    expect(needsConsent(capture({ ca: ca([{ store: "chrome" }]) }), true)).toBe(false);
    expect(trusted(capture({ ca: ca([], true) }))).toBe(true);
    expect(needsConsent(capture({ enabled: true }), false)).toBe(false);
  });

  it("has a text in both languages for every health and problem", () => {
    for (const health of ["on", "off", "degraded", "dead"] as const) {
      expect(en[`capture.health.${health}`] && ar[`capture.health.${health}`]).toBeTruthy();
    }
    for (const problem of ["starting", "failed", "proxy", "untrusted"] as const) {
      const key = problemKey(capture({ problem }));
      expect(key && en[key] && ar[key]).toBeTruthy();
    }
    expect(problemKey(capture())).toBeNull();
  });

  it("reports only the stores that failed", () => {
    const steps = [
      { store: "chrome", target: "x", outcome: "installed", detail: "" },
      { store: "nss", target: "", outcome: "failed", detail: "certutil is missing" },
    ];
    expect(failures({ ok: false, steps })).toEqual(["nss: certutil is missing"]);
    expect(failures({})).toEqual([]);
  });

  it("edits the passthrough list", () => {
    expect(hostLines("a.test\n b.test،a.test, ")).toEqual(["a.test", "b.test"]);
    const list = {
      builtin: [
        { host: "claude.ai", enabled: true, locked: true },
        { host: "paypal.com", enabled: false, locked: false },
      ],
      config: [],
      user: [],
      temporary: [],
    };
    expect(toggleBuiltin(list, "paypal.com", true)).toEqual([]);
    expect(toggleBuiltin(list, "stripe.com", false)).toEqual(["paypal.com", "stripe.com"]);
    expect(minutesLeft(1600, 1_000_000)).toBe(10);
    expect(minutesLeft(1, 1_000_000)).toBe(1);
  });

  it("does not refetch the downloads when only capture changed", () => {
    expect(applyEvent([], { event: "capture.state", health: "on" }).refetch).toBe(false);
    expect(applyEvent([], { event: "settings.updated", keys: [] }).refetch).toBe(false);
  });
});
