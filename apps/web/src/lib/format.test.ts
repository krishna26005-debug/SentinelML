import { describe, expect, it } from "vitest";

import { eventIndex, fmtCompact, fmtInt, fmtNum, fmtPct, fmtTime, fmtTimeUTC, humanize, reasonText, relWall } from "./format";

describe("time formatting (always UTC)", () => {
  it("formats event times in UTC regardless of offset in the input", () => {
    expect(fmtTime("2026-01-06T18:30:00+00:00")).toBe("Jan 6 18:30");
    expect(fmtTime("2026-01-06T20:30:00+02:00")).toBe("Jan 6 18:30");
    expect(fmtTime("2026-01-06T18:30:00Z", false)).toBe("18:30");
    expect(fmtTimeUTC("2026-01-06T18:30:00Z")).toBe("Jan 6 18:30 UTC");
  });
  it("shows a dash for missing or invalid times", () => {
    expect(fmtTime(null)).toBe("—");
    expect(fmtTime("not a date")).toBe("—");
    expect(fmtTimeUTC(undefined)).toBe("—");
  });
  it("describes wall-clock age relative to a given now", () => {
    const now = Date.parse("2026-01-06T12:00:00Z");
    expect(relWall("2026-01-06T11:59:58Z", now)).toBe("just now");
    expect(relWall("2026-01-06T11:59:30Z", now)).toBe("30s ago");
    expect(relWall("2026-01-06T11:50:00Z", now)).toBe("10m ago");
    expect(relWall("2026-01-06T09:00:00Z", now)).toBe("3h ago");
  });
});

describe("number formatting never invents values", () => {
  it("renders null, undefined, NaN and infinity as a dash", () => {
    for (const f of [fmtNum, fmtPct, fmtInt]) {
      expect(f(null)).toBe("—");
      expect(f(undefined)).toBe("—");
      expect(f(Number.NaN)).toBe("—");
      expect(f(Number.POSITIVE_INFINITY)).toBe("—");
    }
  });
  it("keeps zero as a number", () => {
    expect(fmtNum(0)).toBe("0.000");
    expect(fmtPct(0)).toBe("0%");
    expect(fmtInt(0)).toBe("0");
  });
  it("formats fixed digits, percentages and grouped integers", () => {
    expect(fmtNum(0.39312)).toBe("0.393");
    expect(fmtNum(0.39312, 1)).toBe("0.4");
    expect(fmtPct(0.2141, 1)).toBe("21.4%");
    expect(fmtInt(12000.4)).toBe("12,000");
  });
  it("compacts axis labels", () => {
    expect(fmtCompact(1_250_000)).toBe("1.3M");
    expect(fmtCompact(25_000)).toBe("25k");
    expect(fmtCompact(1_500)).toBe("1.5k");
    expect(fmtCompact(250)).toBe("250");
    expect(fmtCompact(2.5)).toBe("2.5");
    expect(fmtCompact(0.0123)).toBe("0.012");
  });
});

describe("labels", () => {
  it("humanizes identifiers and maps abstention reasons", () => {
    expect(humanize("unit_mismatch")).toBe("unit mismatch");
    expect(humanize(null)).toBe("—");
    expect(reasonText("immature_coverage")).toBe("outcomes immature");
    expect(reasonText("some_new_reason")).toBe("some new reason");
    expect(reasonText(null)).toBe("");
  });
  it("maps event time to a 1-based replay index at 36 s spacing", () => {
    const start = "2026-01-05T00:00:00Z";
    expect(eventIndex(start, start)).toBe(1);
    expect(eventIndex("2026-01-05T00:00:36Z", start)).toBe(2);
    expect(eventIndex("2026-01-05T01:00:00Z", start)).toBe(101);
    expect(eventIndex(start, null)).toBeNull();
  });
});
