"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiClient } from "@/lib/api/client";
import { driverKeys } from "@/lib/api/queryKeys";
import type {
  ComplianceAlert,
  ComplianceItem,
  ComplianceItemType,
  EligibilityDetail,
  UpsertComplianceItemRequest,
  UpsertComplianceItemResult,
  VerifyComplianceItemRequest,
  VerifyComplianceItemResult,
  VerifySuitabilityRequest,
  VerifySuitabilityResult,
} from "@/lib/api/types";

// Phase 10D-5C: compliance overview/detail workspace, record creation/
// renewal/verification/rejection, 90/60/30-day alerts, vehicle
// suitability verification, and eligibility/blocking-reasons. Every
// query/mutation below is a thin wrapper over an already-certified
// application/compliance/{commands,queries}.py function (10D-3) - the
// endpoint itself already projects the role-appropriate shape
// (ComplianceItemSummaryOut vs ComplianceItemDetailOut, per
// api/routers/compliance.py), so no permission logic is re-derived here.

export function useItemTypes(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: driverKeys.itemTypes(),
    queryFn: ({ signal }) => apiClient.get<ComplianceItemType[]>("/api/v1/compliance/item-types", signal),
    enabled: options.enabled ?? true,
  });
}

export function useDriverCompliance(driverId: number | null, options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: driverKeys.compliance(driverId ?? ""),
    queryFn: ({ signal }) => apiClient.get<ComplianceItem[]>(`/api/v1/drivers/${driverId}/compliance`, signal),
    enabled: driverId !== null && (options.enabled ?? true),
  });
}

export function useComplianceHistory(
  driverId: number | null, itemType?: string, options: { enabled?: boolean } = {},
) {
  const params = itemType ? `?item_type=${encodeURIComponent(itemType)}` : "";
  return useQuery({
    queryKey: driverKeys.complianceHistory(driverId ?? "", itemType),
    queryFn: ({ signal }) =>
      apiClient.get<ComplianceItem[]>(`/api/v1/drivers/${driverId}/compliance/history${params}`, signal),
    enabled: driverId !== null && (options.enabled ?? true),
  });
}

export function useComplianceAlerts(driverId: number | null, options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: driverKeys.complianceAlerts(driverId ?? ""),
    queryFn: ({ signal }) =>
      apiClient.get<ComplianceAlert[]>(`/api/v1/drivers/${driverId}/compliance/alerts`, signal),
    enabled: driverId !== null && (options.enabled ?? true),
  });
}

export function useDriverEligibility(driverId: number | null, options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: driverKeys.eligibility(driverId ?? ""),
    queryFn: ({ signal }) => apiClient.get<EligibilityDetail>(`/api/v1/drivers/${driverId}/eligibility`, signal),
    enabled: driverId !== null && (options.enabled ?? true),
  });
}

// Same invalidation shape as lib/api/useDriverWorkspace.ts -
// invalidating driverKeys.all covers every nested compliance query key
// above in one call, matching the realtime invalidation map's existing
// wholesale invalidation on driver.eligibility_changed.
function useInvalidateDriverWorkspace() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: driverKeys.all });
}

function invalidateOn409(invalidate: () => Promise<void>) {
  return (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) return invalidate();
  };
}

// upsert_compliance_item has no expected_version parameter at all (it
// is an insert - either the first record or a new renewal row, never
// an in-place update of an existing one) - a concurrent duplicate
// create collides on the database's own uq_driver_compliance_items_one_
// current index and surfaces as a 409 here, same as any other
// conflict, but there is no client-held token to pin for this one.
export function useUpsertComplianceItem(driverId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: UpsertComplianceItemRequest) =>
      apiClient.post<UpsertComplianceItemResult>(`/api/v1/drivers/${driverId}/compliance`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useVerifyComplianceItem(itemId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: VerifyComplianceItemRequest) =>
      apiClient.post<VerifyComplianceItemResult>(`/api/v1/compliance/${itemId}/verify`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useVerifySuitability(vehicleHistoryId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: VerifySuitabilityRequest) =>
      apiClient.post<VerifySuitabilityResult>(`/api/v1/vehicle-history/${vehicleHistoryId}/suitability`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}
