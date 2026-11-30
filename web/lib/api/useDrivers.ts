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
