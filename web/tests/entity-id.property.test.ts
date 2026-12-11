// Property tests for exact Web Inbox identifiers (lib/api/identifiers.ts)
// and the realtime cache identity. Generated, bounded and deterministic: a
// seeded PRNG draws BIGINT values (as BigInt, never a JavaScript number)
// across the signed domain plus dense bands where Number() loses integers.
import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { parseEntityId } from "@/lib/api/identifiers";
import { inboxKeys } from "@/lib/api/queryKeys";
import { invalidateForEvent } from "@/lib/realtime/invalidationMap";
import type { RealtimeDomainEvent } from "@/lib/realtime/types";

const SEED = 20261210;
const SAMPLE_SIZE = 3000;
const MIN = BigInt("-9223372036854775808");
const MAX = BigInt("9223372036854775807");
const TWO_53 = BigInt("9007199254740992");
const ONE = BigInt(1);

// mulberry32: small, seeded, reproducible.
function prng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function randomBigInt(next: () => number, low: bigint, high: bigint): bigint {
  // Uniform enough for coverage: 64 random bits reduced into [low, high].
  let bits = BigInt(0);
  for (let i = 0; i < 4; i += 1) bits = (bits << BigInt(16)) | BigInt(Math.floor(next() * 65536));
  return low + (bits % (high - low + ONE));
}

function identifiers(): bigint[] {
  const next = prng(SEED);
  const fixed = [BigInt(0), ONE, -ONE, TWO_53 - ONE, TWO_53, TWO_53 + ONE, -(TWO_53 + ONE), MAX, MAX - ONE, MIN, MIN + ONE];
  const band = BigInt(1000000);
  const drawn: bigint[] = [];
  while (drawn.length < SAMPLE_SIZE) {
    const pick = Math.floor(next() * 4);
    if (pick === 0) drawn.push(randomBigInt(next, MIN, MAX));
    else if (pick === 1) drawn.push((next() < 0.5 ? -ONE : ONE) * randomBigInt(next, TWO_53 - band, TWO_53 + band));
    else if (pick === 2) drawn.push(randomBigInt(next, MAX - band, MAX));
    else drawn.push(randomBigInt(next, MIN, MIN + band));
  }
  return [...fixed, ...drawn];
}

const IDS = identifiers();

function inboxEvent(aggregateId: string): RealtimeDomainEvent {
  return { event_id: 1, aggregate_type: "inbox_item", aggregate_id: aggregateId, version: null, occurred_at: null, metadata: {} };
}

describe("exact identifier properties", () => {
  it("samples values Number() would round (so the properties are meaningful)", () => {
    const lossy = IDS.filter((n) => String(Number(n.toString())) !== n.toString());
    expect(lossy.length).toBeGreaterThan(SAMPLE_SIZE / 2);
  });

  it("round-trips every identifier exactly in its canonical form", () => {
    for (const n of IDS) {
      const text = n.toString();
      expect(parseEntityId(text)).toBe(text);
      expect(BigInt(parseEntityId(text) as string)).toBe(n);
    }
  });

  it("keeps distinct identifiers distinct, including adjacent ones", () => {
    const texts = new Set(IDS.map((n) => parseEntityId(n.toString())));
    expect(texts.size).toBe(new Set(IDS.map((n) => n.toString())).size);
    for (const n of IDS) {
      if (n < MAX) {
        expect(parseEntityId(n.toString())).not.toBe(parseEntityId((n + ONE).toString()));
        expect(inboxKeys.detail(parseEntityId(n.toString()) as string)).not.toEqual(
          inboxKeys.detail(parseEntityId((n + ONE).toString()) as string),
        );
      }
    }
  });

  it("maps every spelling to one canonical identity or rejects it", () => {
    const next = prng(SEED + 1);
    for (let i = 0; i < 400; i += 1) {
      const n = IDS[Math.floor(next() * IDS.length)];
      const text = n.toString();
      const digits = text.replace("-", "");
      const sign = n < BigInt(0) ? "-" : "";
      // Surrounding whitespace (URL/typing) canonicalizes to the same id.
      expect(parseEntityId(` ${text}\t`)).toBe(text);
      for (const spelling of [`+${text}`, `${sign}0${digits}`, `${text}.0`, `${text}e0`, `${text}_`, `${sign}0x${digits}`]) {
        expect(parseEntityId(spelling)).toBeNull();
      }
    }
    expect(parseEntityId("-0")).toBe("0");
    expect(parseEntityId(" -0 ")).toBe("0");
    for (const spelling of ["-00", "+0", "00", "0.0", "-0.0"]) expect(parseEntityId(spelling)).toBeNull();
  });

  it("rejects invalid and oversized input without throwing", () => {
    const next = prng(SEED + 2);
    const values: Array<string | null | undefined> = [null, undefined, "", " ", "-", "--1", (MAX + ONE).toString(), (MIN - ONE).toString()];
    for (const length of [20, 21, 64, 400, 4300, 4301, 6000]) {
      values.push("9".repeat(length), `-${"9".repeat(length)}`, `1${"0".repeat(length - 1)}`);
    }
    const alphabet = "0123456789+-. eE_x";
    for (let i = 0; i < 500; i += 1) {
      const length = 1 + Math.floor(next() * 30);
      values.push(Array.from({ length }, () => alphabet[Math.floor(next() * alphabet.length)]).join(""));
    }
    for (const value of values) {
      const parsed = parseEntityId(value);
      if (parsed !== null) {
        // Only a canonical, in-range identifier may come back.
        expect(BigInt(parsed).toString()).toBe(parsed);
        expect(BigInt(parsed) >= MIN && BigInt(parsed) <= MAX).toBe(true);
      }
    }
  });

  it("invalidates the cache entry the Inbox page uses, and only that one", () => {
    const next = prng(SEED + 3);
    const sample = [BigInt(0), ...Array.from({ length: 200 }, () => IDS[Math.floor(next() * IDS.length)])];
    for (const n of sample) {
      if (n >= MAX) continue;
      const queryClient = new QueryClient();
      // Navigation spelling: "-0" for zero exercises canonicalization.
      const navigated = parseEntityId(n === BigInt(0) ? "-0" : n.toString()) as string;
      const neighbour = parseEntityId((n + ONE).toString()) as string;
      queryClient.setQueryData(inboxKeys.detail(navigated), { id: navigated });
      queryClient.setQueryData(inboxKeys.detail(neighbour), { id: neighbour });

      // The server emits aggregate_id as Python str(int): canonical.
      invalidateForEvent(queryClient, "inbox.review_status_changed", inboxEvent(n.toString()));

      expect(queryClient.getQueryState(inboxKeys.detail(navigated))?.isInvalidated).toBe(true);
      expect(queryClient.getQueryState(inboxKeys.detail(neighbour))?.isInvalidated).toBe(false);
    }
  });
});
