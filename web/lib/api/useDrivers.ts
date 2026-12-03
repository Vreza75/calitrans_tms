"use client";

import { useQuery } from "@tanstack/react-query";

import { apiClient } from "@/lib/api/client";
import { type DriverRosterFilters, driverKeys } from "@/lib/api/queryKeys";
import type { DriverRosterEntry } from "@/lib/api/types";

// Phase 10D-5A: GET /api/v1/drivers already does the role-based
// projection and search server-side (api/routers/drivers.py) - this
// hook is a thin TanStack Query wrapper, no client-side filtering logic
// duplicated from the backend.
export function useDriverRoster(filters: DriverRosterFilters, options: { enabled?: boolean } = {}) {
  const params = new URLSearchParams();
  if (filters.search) params.set("search", filters.search);

  return useQuery({
    queryKey: driverKeys.list(filters),
    queryFn: ({ signal }) => apiClient.get<DriverRosterEntry[]>(`/api/v1/drivers?${params.toString()}`, signal),
    enabled: options.enabled ?? true,
  });
}

// Phase 10D-5B: GET /api/v1/drivers/{id} - same role-based projection as
// the roster (api/routers/drivers.py::_project), just one row.
export function useDriverDetail(driverId: number | null, options: { enabled?: boolean } = {}) {
  return useQuery({ ...driverDetailQuery(driverId), enabled: driverId !== null && (options.enabled ?? true) });
}

export function driverDetailQuery(driverId: number | null) {
  return {
    queryKey: driverKeys.detail(driverId ?? ""),
    queryFn: ({ signal }: { signal: AbortSignal }) => apiClient.get<DriverRosterEntry>(`/api/v1/drivers/${driverId}`, signal),
  };
}
