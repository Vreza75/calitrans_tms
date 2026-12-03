// Phase 10D-5D: load-scoped assignment list and lifecycle mutations
// (accept/decline/cancel). Mirrors tests/use-compliance.test.tsx's
// render-through-QueryClientProvider pattern - apiClient is mocked
// (the network boundary), the hooks and TanStack Query machinery are
// real.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { loadKeys } from "@/lib/api/queryKeys";
import {
  useAcceptAssignment,
  useCancelAssignment,
  useDeclineAssignment,
  useLoadAssignments,
  useReleaseAssignment,
} from "@/lib/api/useAssignments";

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

describe("useLoadAssignments", () => {
  it("fetches GET /api/v1/loads/{id}/assignments", async () => {
    getMock.mockResolvedValue([]);
    function Probe() {
      const { data } = useLoadAssignments(42);
      return <span data-testid="count">{data?.length ?? "loading"}</span>;
    }
    renderWithClient(<Probe />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("0"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/loads/42/assignments", expect.anything());
  });

  it("fetches nothing when loadId is null or disabled", () => {
    function Probe() {
      const a = useLoadAssignments(null);
      const b = useLoadAssignments(42, { enabled: false });
      return <span data-testid="fetching">{[a, b].some((q) => q.fetchStatus !== "idle") ? "fetching" : "idle"}</span>;
    }
    renderWithClient(<Probe />);
    expect(screen.getByTestId("fetching")).toHaveTextContent("idle");
    expect(getMock).not.toHaveBeenCalled();
  });
});

describe("assignment lifecycle mutations - success invalidates load list/detail/timeline/assignments", () => {
  it.each([
    ["useAcceptAssignment", () => useAcceptAssignment(42, 1), { expected_version: 1 }, () => postMock.mockResolvedValue({ assignment_id: 1, status: "Accepted", version: 2, changed: true })],
    ["useDeclineAssignment", () => useDeclineAssignment(42, 1), { expected_version: 1, decline_reason: "no longer available" }, () => postMock.mockResolvedValue({ assignment_id: 1, status: "Declined", version: 2, changed: true })],
    ["useCancelAssignment", () => useCancelAssignment(42, 1), { expected_version: 1 }, () => postMock.mockResolvedValue({ assignment_id: 1, status: "Cancelled", version: 2, changed: true })],
    ["useReleaseAssignment", () => useReleaseAssignment(42, 1), { expected_version: 1 }, () => postMock.mockResolvedValue({ assignment_id: 1, status: "Released", version: 2, changed: true })],
  ] as const)("%s invalidates load list/detail/timeline/assignments on success", async (_name, useHook, payload, arrange) => {
    arrange();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(<MutationProbe useHook={useHook} payload={payload} />, queryClient);
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("done"));
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(loadKeys.lists());
    expect(invalidatedKeys).toContainEqual(loadKeys.detail(42));
    expect(invalidatedKeys).toContainEqual(loadKeys.timeline(42));
    expect(invalidatedKeys).toContainEqual(loadKeys.assignments(42));
  });
});

describe("assignment lifecycle mutations - stale-version conflict", () => {
  it("useAcceptAssignment invalidates on a 409, so the stale version refreshes", async () => {
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(409, "This assignment was changed by someone else."));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useAcceptAssignment(42, 1)} payload={{ expected_version: 1 }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(loadKeys.assignments(42));
  });

  it("useAcceptAssignment does NOT invalidate on a non-409 failure (e.g. a stale decision / maintenance mode)", async () => {
    const { ApiError } = await import("@/lib/api/client");
    postMock.mockRejectedValue(new ApiError(422, "Cannot accept an assignment in status 'Cancelled'."));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useAcceptAssignment(42, 1)} payload={{ expected_version: 1 }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    expect(invalidateSpy).not.toHaveBeenCalled();
  });
});
