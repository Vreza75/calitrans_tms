import { describe, expect, it } from "vitest";

import { parseEntityId } from "@/lib/api/identifiers";
import { inboxKeys, loadKeys } from "@/lib/api/queryKeys";

// BIGINT identifiers stay exact decimal strings in the Web Inbox client.
describe("parseEntityId", () => {
  it.each([
    ["42", "42"],
    [" 42 ", "42"],
    ["0", "0"],
    ["9007199254740995", "9007199254740995"],
    ["9223372036854775807", "9223372036854775807"],
    ["-9223372036854775808", "-9223372036854775808"],
  ])("keeps %j exactly", (input, expected) => {
    expect(parseEntityId(input)).toBe(expected);
  });

  it.each([null, undefined, "", " ", "abc", "1.5", "1e3", "+7", "007", "0x10", "--1", "12345678901234567890"])(
    "rejects %j",
    (input) => {
      expect(parseEntityId(input)).toBeNull();
    },
  );

  it("keeps adjacent large ids distinct where Number() would merge them", () => {
    const target = "9007199254740995";
    const neighbour = "9007199254740996";
    expect(Number(target)).toBe(Number(neighbour)); // the defect this guards against
    expect(parseEntityId(target)).not.toBe(parseEntityId(neighbour));
    expect(inboxKeys.detail(target)).not.toEqual(inboxKeys.detail(neighbour));
    expect(loadKeys.detail(target)).not.toEqual(loadKeys.detail(neighbour));
  });
});
