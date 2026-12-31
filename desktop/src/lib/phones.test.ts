import { describe, expect, it } from "vitest";
import { isPhoneEvent, newlyPaired, problemKey, qrPath, secondsLeft, type PhoneRow } from "./phones";

const phone = (id: string, paired_at = "2026-12-27T10:00:00"): PhoneRow => ({
  id,
  name: id,
  auto_start: false,
  connected: false,
  paired_at,
  last_seen: null,
});

describe("phones", () => {
  it("draws every dark module once, inside a quiet border", () => {
    const { path, side } = qrPath(["110", "001", "000"]);
    expect(side).toBe(11);
    expect(path).toBe("M4 4h2v1h-2zM6 5h1v1h-1z");
  });

  it("counts down to zero", () => {
    expect(secondsLeft(100, 98_500)).toBe(2);
    expect(secondsLeft(100, 200_000)).toBe(0);
  });

  it("notices a new phone, and one that paired again", () => {
    const before = [phone("a")];
    expect(newlyPaired(before, [phone("a")])).toBeNull();
    expect(newlyPaired(before, [phone("a"), phone("b")])?.id).toBe("b");
    expect(newlyPaired(before, [phone("a", "2026-12-27T11:00:00")])?.id).toBe("a");
  });

  it("explains known problems only", () => {
    expect(problemKey("port")).toBe("phones.problem.port");
    expect(problemKey("sayld answered 500")).toBeNull();
  });

  it("knows its events", () => {
    expect(isPhoneEvent({ event: "phone.link" })).toBe(true);
    expect(isPhoneEvent({ event: "download.added" })).toBe(false);
  });
});
