import { describe, expect, it } from "vitest";
import { guestProblem, usedPercent } from "./guests";

describe("guests", () => {
  it("says why guest mode cannot start", () => {
    expect(guestProblem("no_network")).toBe("guests.problem.no_network");
    expect(guestProblem("port")).toBe("guests.problem.port");
    expect(guestProblem("something new")).toBeNull();
  });

  it("fills the bar up to the limit", () => {
    expect(usedPercent({ quota: 200, used: 50 })).toBe(25);
    expect(usedPercent({ quota: 100, used: 101 })).toBe(100);
  });
});
