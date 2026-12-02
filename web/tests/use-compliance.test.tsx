// Phase 10D-5C: compliance overview/detail, 90/60/30-day alerts,
// eligibility, and the upsert/verify/suitability mutation hooks.
// Mirrors tests/use-driver-workspace.test.tsx's render-through-
// QueryClientProvider pattern - apiClient is mocked (the network
// boundary), the hooks and TanStack Query machinery are real.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { driverKeys } from "@/lib/api/queryKeys";
import {
  useComplianceAlerts,
  useComplianceHistory,
  useDriverCompliance,
  useDriverEligibility,
  useItemTypes,
  useUpsertComplianceItem,
  useVerifyComplianceItem,
  useVerifySuitability,
} from "@/lib/api/useCompliance";

const getMock = vi.fn();
const postMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: {
    get: (...args: unknown[]) => getMock(...args),
    post: (...args: unknown[]) => postMock(...args),
  },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message = "error") {
      super(message);
      this.status = status;
    }
  },
}));

function renderWithClient(
  ui: React.ReactElement,
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return { queryClient, ...render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>) };
}

afterEach(() => vi.clearAllMocks());

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyMutationHook = () => { mutate: (payload: any) => void; isSuccess: boolean; isError: boolean };

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function MutationProbe({ useHook, payload }: { useHook: AnyMutationHook; payload: any }) {
  const mutation = useHook();
  return (
    <button type="button" onClick={() => mutation.mutate(payload)}>
      {mutation.isSuccess ? "done" : mutation.isError ? "errored" : "go"}
    </button>
  );
}

describe("compliance query consumers", () => {
  it("fetches GET /api/v1/compliance/item-types", async () => {
    getMock.mockResolvedValue([{ item_type: "CDL", display_name: "CDL", is_mandatory_for_dispatch: false, description: null }]);
    function Probe() {
      const { data } = useItemTypes();
      return <span data-testid="count">{data?.length ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("1"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/compliance/item-types", expect.anything());
  });

  it("fetches GET /api/v1/drivers/{id}/compliance", async () => {
    getMock.mockResolvedValue([]);
    function Probe() {
      const { data } = useDriverCompliance(7);
      return <span data-testid="count">{data?.length ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("0"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/drivers/7/compliance", expect.anything());
  });

  it("fetches GET /api/v1/drivers/{id}/compliance/history, optionally filtered by item_type", async () => {
    getMock.mockResolvedValue([]);
    function Probe() {
      const { data } = useComplianceHistory(7, "CDL");
      return <span data-testid="count">{data?.length ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("0"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/drivers/7/compliance/history?item_type=CDL", expect.anything());
  });

  it("fetches GET /api/v1/drivers/{id}/compliance/alerts", async () => {
    getMock.mockResolvedValue([]);
    function Probe() {
      const { data } = useComplianceAlerts(7);
      return <span data-testid="count">{data?.length ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("0"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/drivers/7/compliance/alerts", expect.anything());
  });

  it("fetches GET /api/v1/drivers/{id}/eligibility", async () => {
    getMock.mockResolvedValue({ eligible: true, blocking_item_types: [], decision: "ELIGIBLE", blocking_reasons: [] });
    function Probe() {
      const { data } = useDriverEligibility(7);
      return <span data-testid="decision">{data?.decision ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("decision")).toHaveTextContent("ELIGIBLE"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/drivers/7/eligibility", expect.anything());
  });

  it("every compliance query is disabled when driverId is null", () => {
    function Probe() {
      const compliance = useDriverCompliance(null);
      const history = useComplianceHistory(null);
      const alerts = useComplianceAlerts(null);
      const eligibility = useDriverEligibility(null);
      return (
        <span data-testid="fetching">
          {[compliance, history, alerts, eligibility].some((q) => q.fetchStatus !== "idle") ? "fetching" : "idle"}
        </span>
      );
    }
    renderWithClient(<Probe />);
    expect(screen.getByTestId("fetching")).toHaveTextContent("idle");
    expect(getMock).not.toHaveBeenCalled();
  });
});

describe("compliance mutation hooks - success invalidates driverKeys.all", () => {
  it.each([
    ["useUpsertComplianceItem", () => useUpsertComplianceItem(7), { item_type: "CDL", expected_current_item_id: null, expected_current_version: null }, () => postMock.mockResolvedValue({ item_id: 1, supersedes_item_id: null })],
    ["useVerifyComplianceItem", () => useVerifyComplianceItem(1), { expected_version: 1, decision: "Verified" }, () => postMock.mockResolvedValue({ item_id: 1, new_version: 2 })],
    ["useVerifySuitability", () => useVerifySuitability(5), { expected_version: 1, decision: "Verified" }, () => postMock.mockResolvedValue({ vehicle_history_id: 5, new_version: 2 })],
  ] as const)("%s invalidates driverKeys.all on success", async (_name, useHook, payload, arrange) => {
    arrange();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(<MutationProbe useHook={useHook} payload={payload} />, queryClient);
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("done"));
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(driverKeys.all);
  });
});

describe("compliance mutation hooks - 409 conflict also triggers a refresh", () => {
  it("useVerifyComplianceItem invalidates driverKeys.all on a 409, so the stale version refreshes", async () => {
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "conflict"));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useVerifyComplianceItem(1)} payload={{ expected_version: 1, decision: "Verified" }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(driverKeys.all);
  });

  it("useVerifyComplianceItem does NOT invalidate on a non-409 failure", async () => {
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(500, "boom"));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useVerifyComplianceItem(1)} payload={{ expected_version: 1, decision: "Verified" }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    expect(invalidateSpy).not.toHaveBeenCalled();
  });
});
