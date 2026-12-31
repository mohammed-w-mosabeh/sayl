import { describe, expect, it } from "vitest";
import {
  MIB,
  amount,
  downloadSources,
  kindKey,
  quotaPercent,
  reasonKey,
  shownAmount,
  stateKey,
  undecidedPhone,
  type SourceRow,
} from "./sources";

const row = (quota: number, used: number) => ({ used, rule: { quota } }) as SourceRow;

describe("sources", () => {
  it("turns codes into catalog keys and tolerates new ones", () => {
    expect(stateKey("quota_used")).toBe("sources.state.quota_used");
    expect(kindKey("usb")).toBe("sources.kind.usb");
    expect(reasonKey("vpn")).toBe("sources.reason.vpn");
    expect(stateKey("something_new")).toBe("time.unknown");
    expect(reasonKey("")).toBeNull();
  });

  it("reads typed amounts and shows them again", () => {
    expect(amount("500", MIB)).toBe(500 * MIB);
    expect(amount(" 1.5 ", MIB)).toBe(1.5 * MIB);
    expect(amount("", MIB)).toBe(0);
    expect(amount("-3", MIB)).toBe(0);
    expect(amount("abc", MIB)).toBe(0);
    expect(shownAmount(500 * MIB, MIB)).toBe("500");
    expect(shownAmount(0, MIB)).toBe("");
  });

  it("fills the quota bar only when there is a quota", () => {
    expect(quotaPercent(row(0, 10))).toBeNull();
    expect(quotaPercent(row(100, 25))).toBe(25);
    expect(quotaPercent(row(100, 250))).toBe(100);
  });

  it("asks about a phone's connection until somebody decides", () => {
    const phone = (changes: Partial<SourceRow>) =>
      ({ kind: "usb", metered: true, state: "off", rule: { enabled: null }, ...changes }) as SourceRow;
    const found = phone({});
    expect(undecidedPhone([phone({ kind: "wifi" }), found])).toBe(found);
    expect(undecidedPhone([phone({ kind: "phone" })])).toBeDefined();
    expect(undecidedPhone([phone({ rule: { enabled: false } as SourceRow["rule"] })])).toBeUndefined();
    expect(undecidedPhone([phone({ state: "down" })])).toBeUndefined();
    expect(undecidedPhone([phone({ metered: false })])).toBeUndefined();
  });

  it("reads what a download used", () => {
    expect(downloadSources({})).toEqual({ used: [], reason: "" });
    expect(downloadSources({ reason: "small" }).reason).toBe("small");
    expect(downloadSources({ used: { "mac:1": { name: "wlan0", bytes: 5 } } }).used).toEqual([
      { key: "mac:1", name: "wlan0", bytes: 5, speed: 0, mirror: false },
    ]);
    const mirror = { name: "b.example", bytes: 7, kind: "mirror", speed: 3 };
    expect(downloadSources({ used: { "mirror:x": mirror } }).used[0]).toMatchObject({ speed: 3, mirror: true });
    expect(downloadSources({ used: { "mac:1": { bytes: 5 } } }).used[0]?.name).toBe("mac:1");
  });
});
