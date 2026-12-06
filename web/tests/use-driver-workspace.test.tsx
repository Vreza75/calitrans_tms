// Phase 10D-5B: mutation consumers for driver creation, profile/contact
// edit, enrollment lifecycle, availability and vehicle/truck
// replacement. Mirrors tests/use-dispatch.test.tsx's render-through-
// QueryClientProvider pattern - apiClient is mocked (the network
// boundary), the hooks and TanStack Query machinery are real.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { driverKeys } from "@/lib/api/queryKeys";
import {
  useCreateDriver,
  useCreateEnrollment,
  useEndEnrollment,
  useEnrollmentHistory,
  useReplaceTruck,
  useSetAvailability,
  useUpdateDriverContact,
  useUpdateDriverProfile,
  useVehicleHistory,
} from "@/lib/api/useDriverWorkspace";

const getMock = vi.fn();
const postMock = vi.fn();
const patchMock = vi.fn();

vi.mock("@/lib/api/client", () => ({
  apiClient: {
    get: (...args: unknown[]) => getMock(...args),
    post: (...args: unknown[]) => postMock(...args),
    patch: (...args: unknown[]) => patchMock(...args),
  },
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message = "error") {
      super(message);
      this.status = status;
    }
  },
}));

function renderWithClient(ui: React.ReactElement, queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return { queryClient, ...render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>) };
}

afterEach(() => vi.clearAllMocks());

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyMutationHook = () => { mutate: (payload: any) => void; isSuccess: boolean; isError: boolean };

// `any` is deliberate here: this probe drives 7 structurally unrelated
// mutation hooks (driver/profile/contact/enrollment/availability/truck)
// through one parameterized test table - a shared concrete payload type
// would defeat the point of testing them uniformly.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function MutationProbe({ useHook, payload }: { useHook: AnyMutationHook; payload: any }) {
  const mutation = useHook();
  return (
    <button type="button" onClick={() => mutation.mutate(payload)}>
      {mutation.isSuccess ? "done" : mutation.isError ? "errored" : "go"}
    </button>
  );
}

describe("driver/enrollment mutation hooks - success invalidates driverKeys.all", () => {
  it.each([
    ["useCreateDriver", () => useCreateDriver(), { driver_name: "A" }, () => postMock.mockResolvedValue({ driver_id: 1, enrollment_id: 1, driver_number: 1, vehicle_history_id: null })],
    ["useUpdateDriverProfile", () => useUpdateDriverProfile(1), { expected_updated_at: "t" }, () => patchMock.mockResolvedValue({ ok: true })],
    ["useUpdateDriverContact", () => useUpdateDriverContact(1), { expected_updated_at: "t" }, () => patchMock.mockResolvedValue({ ok: true })],
    ["useCreateEnrollment", () => useCreateEnrollment(1), { started_at_unknown: true }, () => postMock.mockResolvedValue({ enrollment_id: 2, driver_number: 1 })],
    ["useEndEnrollment", () => useEndEnrollment(1), { expected_version: 1, ended_at_unknown: true }, () => postMock.mockResolvedValue({ ok: true })],
    ["useSetAvailability", () => useSetAvailability(1), { expected_version: 1, availability: "Inactive" }, () => postMock.mockResolvedValue({ ok: true })],
    ["useReplaceTruck", () => useReplaceTruck(1), { expected_enrollment_version: 1 }, () => postMock.mockResolvedValue({ new_vehicle_history_id: 1, ended_vehicle_history_id: null, new_enrollment_version: 2 })],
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

describe("driver/enrollment mutation hooks - 409 conflict also triggers a refresh", () => {
  it("useUpdateDriverContact invalidates driverKeys.all on a 409 too, so the stale fields refresh", async () => {
    const { ApiError } = await import("@/lib/api/client");
    patchMock.mockRejectedValue(new ApiError(409, "conflict"));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useUpdateDriverContact(1)} payload={{ expected_updated_at: "t" }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    const invalidatedKeys = invalidateSpy.mock.calls.map((call) => call[0]?.queryKey);
    expect(invalidatedKeys).toContainEqual(driverKeys.all);
  });

  it("useUpdateDriverContact does NOT invalidate on a non-409 failure", async () => {
    const { ApiError } = await import("@/lib/api/client");
    patchMock.mockRejectedValue(new ApiError(500, "boom"));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");

    renderWithClient(
      <MutationProbe useHook={() => useUpdateDriverContact(1)} payload={{ expected_updated_at: "t" }} />,
      queryClient,
    );
    screen.getByRole("button").click();

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("errored"));
    expect(invalidateSpy).not.toHaveBeenCalled();
  });
});

describe("useEnrollmentHistory / useVehicleHistory - roster consumers", () => {
  function EnrollmentHistoryProbe({ driverId }: { driverId: number }) {
    const { data } = useEnrollmentHistory(driverId);
    return <span data-testid="count">{data?.length ?? "loading"}</span>;
  }

  function VehicleHistoryProbe({ enrollmentId }: { enrollmentId: number }) {
    const { data } = useVehicleHistory(enrollmentId);
    return <span data-testid="count">{data?.length ?? "loading"}</span>;
  }

  it("fetches GET /api/v1/drivers/{id}/enrollments", async () => {
    getMock.mockResolvedValue([{ id: 1, driver_id: 5, driver_number: 1, started_at: null, started_at_unknown: true, ended_at: null, ended_at_unknown: false, status: "Active", availability: "Active", version: 1 }]);
    renderWithClient(<EnrollmentHistoryProbe driverId={5} />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("1"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/drivers/5/enrollments", expect.anything());
  });

  it("fetches GET /api/v1/enrollments/{id}/vehicle-history", async () => {
    getMock.mockResolvedValue([]);
    renderWithClient(<VehicleHistoryProbe enrollmentId={9} />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("0"));
    expect(getMock).toHaveBeenCalledWith("/api/v1/enrollments/9/vehicle-history", expect.anything());
  });
});
