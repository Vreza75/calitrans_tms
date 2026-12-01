"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiClient } from "@/lib/api/client";
import { driverKeys } from "@/lib/api/queryKeys";
import type {
  CreateDriverRequest,
  CreateDriverResult,
  CreateEnrollmentRequest,
  CreateEnrollmentResult,
  EndEnrollmentRequest,
  EnrollmentRecord,
  ReplaceTruckRequest,
  ReplaceTruckResult,
  SetAvailabilityRequest,
  UpdateDriverContactRequest,
  UpdateDriverProfileRequest,
  VehicleRecord,
} from "@/lib/api/types";

// Phase 10D-5B: driver creation, profile/contact edit, enrollment
// lifecycle, availability and vehicle/truck-replacement. Every
// mutationFn below is a thin wrapper over an already-certified
// application/{drivers,enrollments}/commands.py function (10D-2) -
// no business logic is re-implemented here, only the HTTP call and
// the same post-mutation invalidation pattern lib/api/useLoadWorkspace.ts
// already established.

export function useEnrollmentHistory(driverId: number | null) {
  return useQuery({
    queryKey: driverKeys.enrollmentHistory(driverId ?? ""),
    queryFn: ({ signal }) => apiClient.get<EnrollmentRecord[]>(`/api/v1/drivers/${driverId}/enrollments`, signal),
    enabled: driverId !== null,
  });
}

export function useVehicleHistory(enrollmentId: number | null) {
  return useQuery({
    queryKey: driverKeys.vehicleHistory(enrollmentId ?? ""),
    queryFn: ({ signal }) =>
      apiClient.get<VehicleRecord[]>(`/api/v1/enrollments/${enrollmentId}/vehicle-history`, signal),
    enabled: enrollmentId !== null,
  });
}

// Every mutation below invalidates the same shapes the realtime
// invalidation map already uses for enrollment/availability/eligibility
// events (lib/realtime/invalidationMap.ts invalidates driverKeys.all
// wholesale) - invalidating driverKeys.all here covers the roster,
// detail, enrollment-history and vehicle-history queries in one call,
// same immediate-feedback intent as useLoadWorkspace.ts's
// useInvalidateLoadWorkspace.
function useInvalidateDriverWorkspace() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: driverKeys.all });
}

// A 409 means another writer's edit landed since this form's data was
// loaded - refresh the same queries a success would (same pattern as
// useLoadWorkspace.ts::useUpdateLoadFields), so the untouched/refreshed
// fields pick up the other writer's values. The component keeps the
// user's own unsaved dirty input regardless.
function invalidateOn409(invalidate: () => Promise<void>) {
  return (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) return invalidate();
  };
}

export function useCreateDriver() {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: CreateDriverRequest) => apiClient.post<CreateDriverResult>("/api/v1/drivers", payload),
    onSuccess: () => invalidate(),
  });
}

export function useUpdateDriverProfile(driverId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: UpdateDriverProfileRequest) =>
      apiClient.patch<{ ok: boolean }>(`/api/v1/drivers/${driverId}/profile`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useUpdateDriverContact(driverId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: UpdateDriverContactRequest) =>
      apiClient.patch<{ ok: boolean }>(`/api/v1/drivers/${driverId}/contact`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useCreateEnrollment(driverId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: CreateEnrollmentRequest) =>
      apiClient.post<CreateEnrollmentResult>(`/api/v1/drivers/${driverId}/enrollments`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useEndEnrollment(enrollmentId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: EndEnrollmentRequest) =>
      apiClient.post<{ ok: boolean }>(`/api/v1/enrollments/${enrollmentId}/end`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useSetAvailability(enrollmentId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: SetAvailabilityRequest) =>
      apiClient.post<{ ok: boolean }>(`/api/v1/enrollments/${enrollmentId}/availability`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}

export function useReplaceTruck(enrollmentId: number) {
  const invalidate = useInvalidateDriverWorkspace();
  return useMutation({
    mutationFn: (payload: ReplaceTruckRequest) =>
      apiClient.post<ReplaceTruckResult>(`/api/v1/enrollments/${enrollmentId}/replace-truck`, payload),
    onSuccess: () => invalidate(),
    onError: invalidateOn409(invalidate),
  });
}
