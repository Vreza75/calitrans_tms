"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiClient } from "@/lib/api/client";
import { loadKeys } from "@/lib/api/queryKeys";
import type {
  AssignmentRecord,
  AssignmentTransitionResult,
  AssignmentVersionRequest,
  DeclineAssignmentRequest,
} from "@/lib/api/types";

// Phase 10D-5D: assignment lifecycle (accept/decline/cancel/release)
// and the load-scoped assignment list the dialog's history/outstanding-
// proposal view reads from. Every mutation is a thin wrapper over an
// already-certified application/assignments/commands.py function
// (10D-4, see api/routers/assignments.py) - no business logic
// reimplemented. Creation (propose a driver) stays on the existing
// AssignDriverIn/assign-driver path (lib/api/useDispatch.ts::
// useAssignDriver) - it is not a separate endpoint.

export function useLoadAssignments(loadId: number | null, options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: loadKeys.assignments(loadId ?? ""),
    queryFn: ({ signal }) => apiClient.get<AssignmentRecord[]>(`/api/v1/loads/${loadId}/assignments`, signal),
    enabled: loadId !== null && (options.enabled ?? true),
  });
}

// Same invalidation shape as lib/api/useDispatch.ts::useInvalidateLoad,
// plus the assignment list itself - an accept/decline/cancel/release
// can change the load's denormalized Driver Name/Truck Assigned
// projection (decline/cancel clear it) as well as the assignment row,
// so every lifecycle mutation refreshes the full set on success.
function useInvalidateLoadAssignments(loadId: number) {
  const queryClient = useQueryClient();
  return () => {
    queryClient.invalidateQueries({ queryKey: loadKeys.lists() });
    queryClient.invalidateQueries({ queryKey: loadKeys.detail(loadId) });
    queryClient.invalidateQueries({ queryKey: loadKeys.timeline(loadId) });
    queryClient.invalidateQueries({ queryKey: loadKeys.assignments(loadId) });
  };
}

// A 409 means another writer's lifecycle action landed on this
// assignment since the dialog last read it - refresh the same queries
// a success would, so the dialog's outstanding-assignment view picks
// up the real current state instead of staying stale.
function invalidateOn409(invalidate: () => void) {
  return (error: unknown) => {
    if (error instanceof ApiError && error.status === 409) invalidate();
  };
}

export function useAcceptAssignment(loadId: number, assignmentId: number) {
  const invalidate = useInvalidateLoadAssignments(loadId);
  return useMutation({
    mutationFn: (payload: AssignmentVersionRequest) =>
      apiClient.post<AssignmentTransitionResult>(`/api/v1/assignments/${assignmentId}/accept`, payload),
    onSuccess: invalidate,
    onError: invalidateOn409(invalidate),
  });
}

export function useDeclineAssignment(loadId: number, assignmentId: number) {
  const invalidate = useInvalidateLoadAssignments(loadId);
  return useMutation({
    mutationFn: (payload: DeclineAssignmentRequest) =>
      apiClient.post<AssignmentTransitionResult>(`/api/v1/assignments/${assignmentId}/decline`, payload),
    onSuccess: invalidate,
    onError: invalidateOn409(invalidate),
  });
}

export function useCancelAssignment(loadId: number, assignmentId: number) {
  const invalidate = useInvalidateLoadAssignments(loadId);
  return useMutation({
    mutationFn: (payload: AssignmentVersionRequest) =>
      apiClient.post<AssignmentTransitionResult>(`/api/v1/assignments/${assignmentId}/cancel`, payload),
    onSuccess: invalidate,
    onError: invalidateOn409(invalidate),
  });
}

export function useReleaseAssignment(loadId: number, assignmentId: number) {
  const invalidate = useInvalidateLoadAssignments(loadId);
  return useMutation({
    mutationFn: (payload: AssignmentVersionRequest) =>
      apiClient.post<AssignmentTransitionResult>(`/api/v1/assignments/${assignmentId}/release`, payload),
    onSuccess: invalidate,
    onError: invalidateOn409(invalidate),
  });
}
