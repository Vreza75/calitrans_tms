import { describe, expect, it } from "vitest";
import { formatPlannedTime, plannedTimeChoices } from "@/lib/datetime";

describe("Chicago planned times", () => {
  it("uses the winter offset", () => {
    expect(plannedTimeChoices("2026-12-10T08:00")).toEqual([
      { iso: "2026-12-10T14:00:00.000Z", offset: "GMT-6" },
    ]);
  });
  it("rejects nonexistent local times", () => {
    expect(plannedTimeChoices("2026-03-08T02:30")).toEqual([]);
    expect(plannedTimeChoices("2026-03-08T03:00")[0].iso).toBe("2026-03-08T08:00:00.000Z");
  });
  it("distinguishes both fall occurrences and round-trips them", () => {
    const choices = plannedTimeChoices("2026-11-01T01:30");
    expect(choices).toEqual([
      { iso: "2026-11-01T06:30:00.000Z", offset: "GMT-5" },
      { iso: "2026-11-01T07:30:00.000Z", offset: "GMT-6" },
    ]);
    for (const choice of choices) {
      expect(formatPlannedTime(choice.iso)).toBe("2026-11-01 01:30:00 " + choice.offset);
    }
  });
  it("rejects invalid dates and missing input", () => {
    expect(plannedTimeChoices("2026-02-30T12:00")).toEqual([]);
    expect(plannedTimeChoices("")).toEqual([]);
    expect(formatPlannedTime("invalid")).toBe("");
  });
});
