// Phase 10D-5D: timezone-correctness tests for the planned-window
// input/display conversion. Node (V8) re-reads process.env.TZ on each
// Date construction, so these tests genuinely exercise different
// offsets rather than trusting whatever zone the CI/dev machine happens
// to be in - a bug that only manifests at a different offset than the
// one the test runner's host is in would otherwise never be caught.
import { afterEach, describe, expect, it } from "vitest";

import { isoToLocalDateTimeInputValue, localDateTimeInputToIso } from "@/lib/datetime";

const ORIGINAL_TZ = process.env.TZ;

afterEach(() => {
  if (ORIGINAL_TZ === undefined) delete process.env.TZ;
  else process.env.TZ = ORIGINAL_TZ;
});

describe("localDateTimeInputToIso", () => {
  it("converts the same local wall-clock string to a different UTC instant per timezone", () => {
    process.env.TZ = "America/Chicago";
    const chicago = localDateTimeInputToIso("2026-06-15T14:30");

    process.env.TZ = "Asia/Tokyo";
    const tokyo = localDateTimeInputToIso("2026-06-15T14:30");

    process.env.TZ = "UTC";
    const utc = localDateTimeInputToIso("2026-06-15T14:30");

    // Chicago in June is CDT (UTC-5, DST-aware - not a fixed -6 offset).
    expect(chicago).toBe("2026-06-15T19:30:00.000Z");
    expect(tokyo).toBe("2026-06-15T05:30:00.000Z");
    expect(utc).toBe("2026-06-15T14:30:00.000Z");
    // The three zones must disagree on the instant for the identical
    // local string - proves the conversion is not an accidental no-op.
    expect(new Set([chicago, tokyo, utc]).size).toBe(3);
  });

  it("returns null for an empty or invalid value, never a guessed default", () => {
    expect(localDateTimeInputToIso("")).toBeNull();
    expect(localDateTimeInputToIso("not-a-date")).toBeNull();
  });
});

describe("isoToLocalDateTimeInputValue", () => {
  it("renders a UTC instant back as the viewer's local wall-clock string", () => {
    process.env.TZ = "America/Chicago";
    expect(isoToLocalDateTimeInputValue("2026-06-15T19:30:00.000Z")).toBe("2026-06-15T14:30");

    process.env.TZ = "Asia/Tokyo";
    expect(isoToLocalDateTimeInputValue("2026-06-15T19:30:00.000Z")).toBe("2026-06-16T04:30");
  });

  it("returns an empty string for null/undefined/invalid input", () => {
    expect(isoToLocalDateTimeInputValue(null)).toBe("");
    expect(isoToLocalDateTimeInputValue(undefined)).toBe("");
    expect(isoToLocalDateTimeInputValue("not-a-date")).toBe("");
  });
});

describe("round-trip", () => {
  it("recovers the exact local input string after a full input -> ISO -> input cycle, across timezones", () => {
    for (const tz of ["America/Chicago", "Asia/Tokyo", "UTC", "Pacific/Auckland"]) {
      process.env.TZ = tz;
      const original = "2026-12-05T09:15";
      const iso = localDateTimeInputToIso(original);
      expect(iso).not.toBeNull();
      expect(isoToLocalDateTimeInputValue(iso)).toBe(original);
    }
  });
});
