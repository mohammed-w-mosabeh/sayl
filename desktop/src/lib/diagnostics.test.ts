import { describe, expect, it } from "vitest";
import { checkLabel, needsRepair, sortChecks, type Check } from "./diagnostics";
import ar from "./i18n/ar.json";
import en from "./i18n/en.json";

const check = (name: string, status: Check["status"], repair = ""): Check => ({
  name,
  status,
  detail: "",
  fix: "",
  repair,
});

describe("diagnostics", () => {
  it("lists problems first and keeps the order otherwise", () => {
    const rows = [check("a", "ok"), check("b", "warn"), check("c", "fail"), check("d", "ok")];
    expect(sortChecks(rows).map((row) => row.name)).toEqual(["c", "b", "a", "d"]);
  });

  it("offers a repair only for what the button can fix", () => {
    expect(needsRepair([check("system proxy", "ok", "restore-proxy")])).toBe(false);
    expect(needsRepair([check("capture CA", "warn", "install-ca")])).toBe(false);
    expect(needsRepair([check("aria2c", "fail")])).toBe(false);
    expect(needsRepair([check("system proxy", "fail", "restore-proxy")])).toBe(true);
  });

  it("has a label in both languages, and leaves tool names alone", () => {
    const key = checkLabel("system proxy");
    expect(key && en[key]).toBeTruthy();
    expect(key && ar[key]).toBeTruthy();
    expect(checkLabel("ffmpeg")).toBeNull();
  });
});
