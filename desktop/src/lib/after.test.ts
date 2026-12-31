import { describe, expect, it } from "vitest";
import { conditions, draftOf, fileName, isArchive, isComplete, NEW_RULE, ruleOf, rulesIn, type Rule } from "./after";
import { notice } from "./events";
import { makeI18n } from "@/lib/i18n";

const en = makeI18n("en");
const RULE: Rule = {
  id: "a",
  name: "Images",
  enabled: false,
  when: { types: ["iso", "img"], sites: ["debian.org"], name: "^deb", min_size: 1024 * 1024 * 1.5, max_size: 0 },
  move_to: "~/ISOs",
};

describe("rules", () => {
  it("survive the form", () => {
    expect(ruleOf(draftOf(RULE))).toEqual(RULE);
  });

  it("take lists with any comma, and need a condition and a folder", () => {
    const draft = { ...NEW_RULE, types: "iso، img,, zip", folder: " ~/x " };
    expect(ruleOf(draft)).toMatchObject({ when: { types: ["iso", "img", "zip"] }, move_to: "~/x" });
    expect(isComplete(draft)).toBe(true);
    expect(isComplete({ ...draft, types: " " })).toBe(false);
    expect(isComplete({ ...draft, folder: "" })).toBe(false);
  });

  it("are described in one line", () => {
    expect(conditions(en, RULE)).toBe("iso, img · debian.org · ^deb · from 1.5 MB");
  });

  it("come from a rules file only", () => {
    expect(rulesIn(JSON.stringify({ format: "sayl-rules", version: 1, rules: [RULE] }))).toEqual([RULE]);
    for (const bad of ["{", "null", "{}", '{"format":"sayl-rules","version":2,"rules":[]}']) {
      expect(rulesIn(bad)).toBeNull();
    }
  });
});

describe("files", () => {
  it("knows archives by their ending", () => {
    expect(isArchive("A.TAR.GZ", [".zip", ".tar.gz"])).toBe(true);
    expect(isArchive(".zip", [".zip"])).toBe(false);
    expect(isArchive("a.7z", [".zip"])).toBe(false);
  });

  it("takes the last part of a path", () => {
    expect(fileName("https://s.example/d/SHA256SUMS")).toBe("SHA256SUMS");
    expect(fileName("/a/b/")).toBe("b");
  });
});

describe("notice", () => {
  it("speaks up for a file that does not match, not for one that does", () => {
    expect(notice({ event: "download.verified", ok: false })).toBe("notify.checksum_bad");
    expect(notice({ event: "download.verified", ok: true })).toBeUndefined();
    expect(notice({ event: "download.completed" })).toBe("notify.completed");
  });
});
