import { describe, expect, it } from "vitest";
import { makeI18n } from "@/lib/i18n";
import { cutBlocks, dayName, holdText, rulesText, windowBlocks, type PowerState, type Window } from "./power";

const en = makeI18n("en");
const NOW = new Date(2026, 11, 28, 12, 0); // A Monday.
const stamp = (day: number, hour: number) => new Date(2026, 11, day, hour).getTime() / 1000;
const STATE: PowerState = {
  hold: "cut",
  until: stamp(28, 18),
  anyway: false,
  window: "",
  speed_limit: null,
  next_cut: null,
  on_battery: null,
  battery_percent: null,
};

describe("holdText", () => {
  it("says until when and why", () => {
    expect(holdText(en, STATE, NOW)).toMatch(/^Paused until 6:00\sPM \(power cut\)$/);
    expect(holdText(en, { ...STATE, until: stamp(29, 18) }, NOW)).toContain("Tue");
    expect(holdText(en, { ...STATE, hold: "low_battery", until: null }, NOW)).toBe("Paused (low battery)");
    expect(holdText(makeI18n("ar"), STATE, NOW)).toContain("انقطاع الكهرباء");
  });

  it("is silent when nothing waits", () => {
    expect(holdText(en, { ...STATE, hold: "" }, NOW)).toBeNull();
    expect(holdText(en, { ...STATE, anyway: true }, NOW)).toBeNull();
    expect(holdText(en, undefined, NOW)).toBeNull();
  });
});

describe("the timeline", () => {
  const night: Window = { id: "n", name: "Night", days: ["mon"], start: "18:00", end: "06:00" };

  it("splits a window at midnight", () => {
    const monday = new Date(2026, 11, 28);
    expect(windowBlocks([night], monday)).toMatchObject([{ start: 75, size: 25 }]);
    expect(windowBlocks([night], new Date(2026, 11, 29))).toMatchObject([{ start: 0, size: 25 }]);
    expect(windowBlocks([night], new Date(2026, 11, 30))).toEqual([]);
    expect(windowBlocks([{ ...night, enabled: false }], monday)).toEqual([]);
    expect(windowBlocks([{ ...night, start: "00:00", end: "00:00" }], monday)).toMatchObject([{ start: 0, size: 100 }]);
  });

  it("places cuts on their days", () => {
    const cuts = [{ start: stamp(28, 18), end: stamp(29, 12), name: "Grid", provider: "subat" }];
    expect(cutBlocks(cuts, new Date(2026, 11, 28))).toMatchObject([{ start: 75, size: 25, label: "Grid · subat" }]);
    expect(cutBlocks(cuts, new Date(2026, 11, 29))).toMatchObject([{ start: 0, size: 50 }]);
    expect(cutBlocks(cuts, new Date(2026, 11, 30))).toEqual([]);
  });

  it("names the days", () => {
    expect(dayName(en, "sun")).toBe("Sun");
    expect(dayName(en, "sat", "long")).toBe("Saturday");
  });
});

describe("rulesText", () => {
  it("reads like a sentence", () => {
    expect(rulesText(en, { downloads: false }, {})).toBe("No downloads");
    expect(rulesText(en, { speed_limit: null }, {})).toBe("Usual speed");
    expect(rulesText(en, { speed_limit: 0, sources: "unmetered" }, {})).toBe("Full speed · only connections without a data limit");
    expect(rulesText(en, { speed_limit: 512 * 1024, sources: ["mac:1", "x"] }, { "mac:1": "wlan0" })).toBe(
      "512 KB/s · only wlan0, x",
    );
  });
});
