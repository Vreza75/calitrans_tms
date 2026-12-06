import { describe, expect, it } from "vitest";

import { driverKeys, loadKeys, stageKeys } from "@/lib/api/queryKeys";

describe("driverKeys", () => {
  it("nests active() under all() so a broad invalidation would still match it", () => {
    const activeKey = driverKeys.active();
    expect(activeKey.slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
  });

  // Phase 10D-5A: the realtime invalidation map invalidates
  // driverKeys.all on enrollment/availability/eligibility events (see
  // lib/realtime/invalidationMap.ts) - the new roster list/detail keys
  // must stay nested under it or that broad invalidation would silently
  // miss them.
  it("nests the roster list() key under all() so the existing broad realtime invalidation still matches it", () => {
    const listKey = driverKeys.list({ search: "Smith" });
    expect(listKey.slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
  });

  it("nests the roster detail() key under all() the same way", () => {
    const detailKey = driverKeys.detail(42);
    expect(detailKey.slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
  });

  it("produces distinct list keys for distinct search filters", () => {
    expect(driverKeys.list({ search: "Smith" })).not.toEqual(driverKeys.list({ search: "Jones" }));
    expect(driverKeys.list({ search: "Smith" })).not.toEqual(driverKeys.list({}));
  });

  it("produces a stable detail key for the same id regardless of number vs string", () => {
    expect(driverKeys.detail(42)).toEqual(driverKeys.detail("42"));
  });

  // Phase 10D-5B: enrollment history and vehicle history keys must stay
  // nested under all() the same way, for the same reason.
  it("nests enrollmentHistory() and vehicleHistory() under all()", () => {
    expect(driverKeys.enrollmentHistory(5).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
    expect(driverKeys.vehicleHistory(10).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
  });

  it("keeps enrollmentHistory/vehicleHistory keys distinct from each other and from detail() for the same id", () => {
    const id = 5;
    const keys = [driverKeys.detail(id), driverKeys.enrollmentHistory(id), driverKeys.vehicleHistory(id)];
    const unique = new Set(keys.map((k) => JSON.stringify(k)));
    expect(unique.size).toBe(keys.length);
  });

  // Phase 10D-5C: compliance/eligibility/item-type keys must stay
  // nested under all() too, for the same realtime-invalidation reason -
  // driver.eligibility_changed invalidates driverKeys.all wholesale and
  // every compliance write emits that event.
  it("nests itemTypes()/compliance()/complianceHistory()/complianceAlerts()/eligibility() under all()", () => {
    expect(driverKeys.itemTypes().slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
    expect(driverKeys.compliance(7).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
    expect(driverKeys.complianceHistory(7).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
    expect(driverKeys.complianceAlerts(7).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
    expect(driverKeys.eligibility(7).slice(0, driverKeys.all.length)).toEqual(driverKeys.all);
  });

  it("produces distinct complianceHistory keys for distinct item_type filters, and a stable key when omitted", () => {
    expect(driverKeys.complianceHistory(7, "CDL")).not.toEqual(driverKeys.complianceHistory(7, "TWIC"));
    expect(driverKeys.complianceHistory(7)).toEqual(driverKeys.complianceHistory(7, undefined));
  });

  it("keeps the new compliance keys distinct from each other and from detail() for the same id", () => {
    const id = 7;
    const keys = [
      driverKeys.detail(id),
      driverKeys.compliance(id),
      driverKeys.complianceHistory(id),
      driverKeys.complianceAlerts(id),
      driverKeys.eligibility(id),
    ];
    const unique = new Set(keys.map((k) => JSON.stringify(k)));
    expect(unique.size).toBe(keys.length);
  });
});

describe("stageKeys", () => {
  it("produces distinct keys for distinct service flows", () => {
    expect(stageKeys.forServiceFlow("Import")).not.toEqual(stageKeys.forServiceFlow("Export"));
  });

  it("nests forServiceFlow() under all()", () => {
    const key = stageKeys.forServiceFlow("Import");
    expect(key.slice(0, stageKeys.all.length)).toEqual(stageKeys.all);
  });
});

describe("loadKeys.list with the extended Phase 10B filter set", () => {
  it("produces distinct keys for distinct driver_name/port/warehouse filters", () => {
    const base = loadKeys.list({ search: "RICGX" });
    const withDriver = loadKeys.list({ search: "RICGX", driver_name: "Joe Driver" });
    const withPort = loadKeys.list({ search: "RICGX", port: "Houston" });

    expect(base).not.toEqual(withDriver);
    expect(withDriver).not.toEqual(withPort);
  });

  it("stays nested under lists() so a broad invalidation still matches every filter combination", () => {
    const listsKey = loadKeys.lists();
    const specific = loadKeys.list({ driver_name: "Joe Driver", port: "Houston", warehouse: "West" });
    expect(specific.slice(0, listsKey.length)).toEqual(listsKey);
  });
});
