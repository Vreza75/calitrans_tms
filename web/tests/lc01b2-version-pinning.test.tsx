// LC-01B.2: versions are captured when the operator opens or selects a
// record, never swapped in by a background refresh; stale-request
// explanations persist per record across remounts; nothing carries from
// one load to another.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConflictNotice } from "@/components/ConflictNotice";
import { AssignDriverDialog } from "@/components/dispatch/AssignDriverDialog";
import { TransitionMenu } from "@/components/dispatch/TransitionMenu";
import type { LoadListItem } from "@/lib/api/types";
import {
  conflictKey,
  resetConflictNoticesForTests,
  setConflictNotice,
} from "@/lib/state/conflictNotices";
import { useOpenedSnapshot } from "@/lib/state/useOpenedVersion";
import { usePinnedLoadVersion } from "@/lib/state/usePinnedLoadVersion";

const getMock = vi.fn();
const postMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: {
    get: (...args: unknown[]) => getMock(...args),
    post: (...args: unknown[]) => postMock(...args),
  },
  ApiError: class ApiError extends Error {},
}));

const BIG = "9007199254740993"; // 2^53 + 1: Number() would make it ...992
const V1 = "9007199254740993"; // row revisions above 2^53: Number() would merge them
const V2 = "9007199254740994";

function listItem(overrides: Partial<LoadListItem> = {}): LoadListItem {
  return {
    id: BIG,
    type: "Import",
    booking_number: "BKG-BIG",
    customer: "Acme",
    status: "Dispatched",
    driver_name: "Ana",
    truck_assigned: "T-1",
    port: "",
    warehouse: "",
    delivery_need_date: null,
    row_revision: V1,
    ...overrides,
  } as LoadListItem;
}

function withClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
}

afterEach(() => {
  vi.clearAllMocks();
  resetConflictNoticesForTests();
});

describe("useOpenedSnapshot", () => {
  it("pins the first known version and ignores later refreshes", () => {
    const { result, rerender } = renderHook(({ v }) => useOpenedSnapshot({ version: v, status: "A" }), {
      initialProps: { v: V1 },
    });
    expect(result.current.snapshot?.version).toBe(V1);
    rerender({ v: V2 });
    expect(result.current.snapshot?.version).toBe(V1);
  });

  it("waits for a version, then pins it", () => {
    const { result, rerender } = renderHook(({ v }) => useOpenedSnapshot({ version: v }), {
      initialProps: { v: null as string | null },
    });
    expect(result.current.snapshot).toBeNull();
    rerender({ v: V1 });
    expect(result.current.snapshot?.version).toBe(V1);
  });

  it("after a conflict adopts only a different (refreshed) version", () => {
    const { result, rerender } = renderHook(({ v }) => useOpenedSnapshot({ version: v }), {
      initialProps: { v: V1 },
    });
    act(() => result.current.rebaseAfterRefresh());
    rerender({ v: V1 }); // refresh not arrived yet: still waiting
    expect(result.current.awaitingRefresh).toBe(true);
    rerender({ v: V2 });
    expect(result.current.awaitingRefresh).toBe(false);
    expect(result.current.snapshot?.version).toBe(V2);
  });

  it("compares revisions as exact strings", () => {
    // As numbers, 2^53 + 1 collapses onto 2^53: revisions must stay strings.
    expect(Number(V1)).toBe(Number("9007199254740992"));
    const { result, rerender } = renderHook(({ v }) => useOpenedSnapshot({ version: v }), {
      initialProps: { v: V1 },
    });
    act(() => result.current.rebaseAfterRefresh());
    rerender({ v: V2 });
    expect(result.current.snapshot?.version).toBe(V2);
  });
});

describe("conflict notices", () => {
  it("survive an unmount and remount and stay with their own record", () => {
    setConflictNotice(conflictKey("load", BIG), "This load was changed by someone else.");
    const first = render(<ConflictNotice noticeKey={conflictKey("load", BIG)} />);
    expect(screen.getByTestId("conflict-notice")).toHaveTextContent("changed by someone else");
    first.unmount();

    render(<ConflictNotice noticeKey={conflictKey("load", BIG)} />);
    expect(screen.getByTestId("conflict-notice")).toBeInTheDocument();
    // 2^53 (the id Number() would confuse with 2^53+1) has no notice.
    render(<ConflictNotice noticeKey={conflictKey("load", "9007199254740992")} />);
    expect(screen.getAllByTestId("conflict-notice")).toHaveLength(1);
  });

  it("persist in sessionStorage (a reload) and clear on dismiss", () => {
    setConflictNotice(conflictKey("work_item", "5"), "This work item changed.");
    expect(window.sessionStorage.getItem("calitrans.conflictNotices.v1")).toContain("This work item changed.");
    render(<ConflictNotice noticeKey={conflictKey("work_item", "5")} />);
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByTestId("conflict-notice")).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem("calitrans.conflictNotices.v1")).not.toContain("This work item changed.");
  });
});

describe("AssignDriverDialog", () => {
  it("sends the assignment and version seen at open, not a refreshed prop", async () => {
    getMock.mockResolvedValue([{ driver_name: "Bea", truck_number: "T-2" }]);
    postMock.mockResolvedValue({ ok: true });
    const { rerender } = render(withClient(<AssignDriverDialog load={listItem()} onClose={() => {}} />));
    // A realtime refresh lands while the dialog is open.
    rerender(withClient(<AssignDriverDialog load={listItem({ driver_name: "Cy", truck_assigned: "T-9", row_revision: V2 })} onClose={() => {}} />));

    await screen.findByRole("option", { name: /Bea/ });
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "Bea" } });
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith(`/api/v1/loads/${BIG}/assign-driver`, {
      driver: "Bea",
      truck: "T-2",
      expected_driver: "Ana",
      expected_truck: "T-1",
      expected_row_revision: V1,
    });
  });

  it("a 409 keeps the dialog open, records the explanation and blocks a blind retry", async () => {
    getMock.mockResolvedValue([{ driver_name: "Bea", truck_number: "T-2" }]);
    postMock.mockRejectedValue(Object.assign(new Error("This load was changed by someone else."), { status: 409, details: { reason: "stale_version" } }));
    const onClose = vi.fn();
    render(withClient(<AssignDriverDialog load={listItem()} onClose={onClose} />));
    await screen.findByRole("option", { name: /Bea/ });
    fireEvent.change(screen.getByLabelText("Driver"), { target: { value: "Bea" } });
    fireEvent.click(screen.getByRole("button", { name: "Assign" }));

    await waitFor(() =>
      expect(window.sessionStorage.getItem("calitrans.conflictNotices.v1")).toContain("changed by someone else"),
    );
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Assign" })).toBeDisabled(); // until the refresh arrives
  });
});

describe("business refusals are not stale conflicts", () => {
  it("a 409 without the stale marker keeps its own message and does not wait for a refresh", async () => {
    getMock.mockResolvedValue({ stages: ["Dispatched", "En Route to Pickup"] });
    // The real client's ApiError (the module mock replaces only its class body).
    const { ApiError } = await import("@/lib/api/client");
    const refusal = Object.assign(new (ApiError as unknown as new (m: string) => Error)(
      "Load is Completed; further changes require an override.",
    ), { status: 409, details: {} });
    postMock.mockRejectedValue(refusal);
    render(withClient(<TransitionMenu load={listItem()} onClose={() => {}} />));
    fireEvent.click(await screen.findByRole("button", { name: 'Advance to "En Route to Pickup"' }));
    expect(await screen.findByText("Load is Completed; further changes require an override.")).toBeInTheDocument();
    expect(window.sessionStorage.getItem("calitrans.conflictNotices.v1") ?? "").not.toContain("Completed");
    expect(screen.getByRole("button", { name: 'Advance to "En Route to Pickup"' })).toBeEnabled();
  });
});

describe("TransitionMenu", () => {
  it("sends the status and version seen at open", async () => {
    getMock.mockResolvedValue({ stages: ["Dispatched", "En Route to Pickup"] });
    postMock.mockResolvedValue({ ok: true });
    const { rerender } = render(withClient(<TransitionMenu load={listItem()} onClose={() => {}} />));
    rerender(withClient(<TransitionMenu load={listItem({ status: "En Route to Pickup", row_revision: V2 })} onClose={() => {}} />));

    fireEvent.click(await screen.findByRole("button", { name: 'Advance to "En Route to Pickup"' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe(`/api/v1/loads/${BIG}/transition`);
    expect(postMock.mock.calls[0][1]).toMatchObject({
      new_status: "En Route to Pickup",
      expected_status: "Dispatched",
      expected_row_revision: V1,
    });
  });
});

// LC-01B.2-R2-CLOSURE, R2-P2-03: after the operator's own successful write
// the pin follows the revision the server returned for that load - also
// when it did not change (an update that skipped every field).
describe("usePinnedLoadVersion", () => {
  function wrapper({ children }: { children: React.ReactNode }) {
    return withClient(<>{children}</>);
  }
  const NEIGHBOUR = "9007199254740994";

  it("waiting for a refresh never returns when the load revision did not change; repinTo does", async () => {
    getMock.mockResolvedValue({ id: BIG, row_revision: V1 });
    const { result } = renderHook(() => usePinnedLoadVersion(BIG), { wrapper });
    await waitFor(() => expect(result.current.version).toBe(V1));

    act(() => result.current.rebaseAfterRefresh()); // the pre-R2 success path
    expect(result.current.version).toBeNull();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.version).toBeNull(); // the same V1 is not "different": stuck

    act(() => result.current.repinTo(BIG, V1)); // the returned, unchanged revision
    expect(result.current.version).toBe(V1);
    act(() => result.current.repinTo(BIG, V2)); // an ordinary update's new revision
    expect(result.current.version).toBe(V2);
  });

  it("ignores a returned revision for another load or a missing one", async () => {
    getMock.mockResolvedValue({ id: BIG, row_revision: V1 });
    const { result } = renderHook(() => usePinnedLoadVersion(BIG), { wrapper });
    await waitFor(() => expect(result.current.version).toBe(V1));
    act(() => result.current.repinTo(NEIGHBOUR, V2));
    expect(result.current.version).toBe(V1);
    act(() => result.current.repinTo(BIG, null));
    expect(result.current.version).toBe(V1);
  });
});
