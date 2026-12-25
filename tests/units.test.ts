import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseDay, parseRange, splitRange, today } from "../src/dates";
import { exerciseName, findExercises, getExercise } from "../src/exercises";
import { compact, mergeRanges } from "../src/shaping";

const MADRID = "Europe/Madrid";

describe("dates", () => {
  beforeEach(() => void vi.useFakeTimers({ now: new Date("2026-07-14T22:30:00Z") }));
  afterEach(() => void vi.useRealTimers());

  it("uses the user's calendar, not the server's", () => {
    expect(today(MADRID)).toBe("2026-07-15");
    expect(today("America/New_York")).toBe("2026-07-14");
    expect(() => today("Mars/Olympus")).toThrow("TIMEZONE");
  });

  it("parses relative and absolute days", () => {
    expect(["hoy", " Yesterday ", "-14", undefined, "2026-02-28"].map((d) => parseDay(d, MADRID))).toEqual([
      "2026-07-15",
      "2026-07-14",
      "2026-07-01",
      "2026-07-15",
      "2026-02-28",
    ]);
    for (const bad of ["2026-02-30", "15/07/2026", "tomorrow", "2026-7-1"]) {
      expect(() => parseDay(bad, MADRID)).toThrow("Invalid date");
    }
  });

  it("limits and splits ranges", () => {
    expect(parseRange(undefined, undefined, 7, MADRID)).toEqual(["2026-07-09", "2026-07-15"]);
    expect(parseRange("2025-07-15", "2026-07-15", 7, MADRID)).toEqual(["2025-07-15", "2026-07-15"]);
    expect(() => parseRange("2025-07-14", "2026-07-15", 7, MADRID)).toThrow("too long");
    expect(() => parseRange("2026-07-15", "2026-07-14", 7, MADRID)).toThrow("after");
    expect(splitRange(["2026-02-27", "2026-03-05"], 3)).toEqual([
      ["2026-02-27", "2026-03-01"],
      ["2026-03-02", "2026-03-04"],
      ["2026-03-05", "2026-03-05"],
    ]);
  });
});

describe("shaping", () => {
  it("drops empty fields but keeps zeros and false", () => {
    expect(compact({ a: null, b: {}, c: [], d: { e: null }, f: 0, g: false, h: "" })).toEqual({ f: 0, g: false, h: "" });
  });

  it("downsamples long lists keeping both ends", () => {
    const result = compact(Array.from({ length: 1000 }, (_, i) => i)) as { downsampled_from: number; items: number[] };
    expect(result.downsampled_from).toBe(1000);
    expect(result.items).toHaveLength(120);
    expect([result.items[0], result.items.at(-1)]).toEqual([0, 999]);
  });

  it("merges lists and labels anything else", () => {
    const ranges: [string, string][] = [["a", "b"], ["c", "d"]];
    expect(mergeRanges(ranges, [[1], null])).toEqual([1]);
    expect(mergeRanges(ranges, [{ x: 1 }, { x: 2 }])).toEqual([
      { startDate: "a", endDate: "b", data: { x: 1 } },
      { startDate: "c", endDate: "d", data: { x: 2 } },
    ]);
  });
});

describe("exercises", () => {
  it("finds the best match and tolerates case and hyphens", () => {
    expect(findExercises("barbell bench press")[0]!.name).toBe("Barbell Bench Press");
    expect(getExercise("barbell  BENCH-press")).toBeDefined();
    expect(findExercises("zzzz")).toEqual([]);
  });

  it("names the generic exercise of a category", () => {
    const plank = getExercise("Plank")!;
    expect(plank.wireName).toBeNull();
    expect(exerciseName(plank.category, null)).toBe("Plank");
    expect(exerciseName(plank.category, plank.category)).toBe("Plank");
    expect(exerciseName("NEW_CATEGORY", "NEW_NAME")).toBe("NEW_NAME");
  });
});
