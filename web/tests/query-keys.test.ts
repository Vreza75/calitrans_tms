import { describe, expect, it } from "vitest";

import { loadKeys } from "@/lib/api/queryKeys";

describe("loadKeys", () => {
  it("nests list keys under the lists() key so a broad invalidation matches every filter combination", () => {
    const listsKey = loadKeys.lists();
    const specificListKey = loadKeys.list({ status: "Dispatched" });

    expect(specificListKey.slice(0, listsKey.length)).toEqual(listsKey);
  });

  it("produces a stable key for the same id regardless of number vs string", () => {
    expect(loadKeys.detail(381)).toEqual(loadKeys.detail("381"));
  });

  it("keeps detail/timeline/communications/documents/assignments keys distinct for the same id", () => {
    const id = 381;
    const keys = [
      loadKeys.detail(id), loadKeys.timeline(id), loadKeys.communications(id),
      loadKeys.documents(id), loadKeys.assignments(id),
    ];
    const unique = new Set(keys.map((k) => JSON.stringify(k)));
    expect(unique.size).toBe(keys.length);
  });

  // Phase 10D-5D: the assignment dialog's lifecycle/history list must
  // stay nested under loadKeys.all, the same as every other load-scoped
  // key, so a broad load invalidation still matches it.
  it("nests assignments() under loadKeys.all", () => {
    expect(loadKeys.assignments(381).slice(0, loadKeys.all.length)).toEqual(loadKeys.all);
  });

  it("produces a stable assignments key for the same id regardless of number vs string", () => {
    expect(loadKeys.assignments(381)).toEqual(loadKeys.assignments("381"));
  });
});
