"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiClient } from "@/lib/api/client";
import type { EntityId } from "@/lib/api/identifiers";
import { type InboxFilters, inboxKeys, loadKeys } from "@/lib/api/queryKeys";
import type {
  AttachmentSummary,
  CloseWorkItemRequest,
  CommandResult,
  ConfirmCustomerRequest,
  ConfirmCustomerResult,
  ConversationPage,
  CreateLoadRequest,
  CreateLoadResult,
  CustomerConfirmationState,
  LinkLoadRequest,
  UpdateLoadRequest,
  UpdateLoadResult,
  WorkItemDetail,
  WorkItemPage,
  WorkItemQueueCounts,
} from "@/lib/api/types";

function buildParams(filters: InboxFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.queue) params.set("queue", filters.queue);
  if (filters.service_flow) params.set("service_flow", filters.service_flow);
  if (filters.customer) params.set("customer", filters.customer);
  if (filters.search) params.set("search", filters.search);
  if (filters.subject) params.set("subject", filters.subject);
  if (filters.status) params.set("status", filters.status);
  if (filters.attachment_status) params.set("attachment_status", filters.attachment_status);
  if (filters.sort_by) params.set("sort_by", filters.sort_by);
  if (filters.sort_direction) params.set("sort_direction", filters.sort_direction);
  params.set("page", String(filters.page ?? 1));
  params.set("page_size", "25");
  return params;
}

export function useInboxList(filters: InboxFilters) {
  const params = buildParams(filters);
  return useQuery({
    queryKey: inboxKeys.list(filters),
    queryFn: ({ signal }) => apiClient.get<WorkItemPage>(`/api/v1/work-items?${params.toString()}`, signal),
    placeholderData: (previous) => previous,
  });
}

export function useInboxCounts(filters: Omit<InboxFilters, "queue" | "page" | "sort_by" | "sort_direction">) {
  const params = buildParams(filters);
  params.delete("page");
  params.delete("page_size");
  return useQuery({
    queryKey: inboxKeys.counts(filters),
    queryFn: ({ signal }) =>
      apiClient.get<WorkItemQueueCounts>(`/api/v1/work-items/counts?${params.toString()}`, signal),
  });
}

export function useInboxDetail(id: EntityId | null) {
  return useQuery({
    queryKey: inboxKeys.detail(id ?? ""),
    queryFn: ({ signal }) => apiClient.get<WorkItemDetail>(`/api/v1/work-items/${encodeURIComponent(id ?? "")}`, signal),
    enabled: id !== null,
  });
}

export function useInboxConversation(id: EntityId | null) {
  return useQuery({
    queryKey: inboxKeys.conversation(id ?? ""),
    queryFn: ({ signal }) =>
      apiClient.get<ConversationPage>(`/api/v1/work-items/${encodeURIComponent(id ?? "")}/conversation?page=1&page_size=50`, signal),
    enabled: id !== null,
  });
}

export function useInboxAttachments(id: EntityId | null) {
  return useQuery({
    queryKey: inboxKeys.attachments(id ?? ""),
    queryFn: ({ signal }) => apiClient.get<AttachmentSummary>(`/api/v1/work-items/${encodeURIComponent(id ?? "")}/attachments`, signal),
    enabled: id !== null,
  });
}

// EI-1A-WEB-01: the server's customer authority for an email work item -
// state, authorized customer and the records a confirmation may name now.
// Hints only: confirm-customer re-decides everything under lock.
export function useCustomerConfirmation(id: EntityId | null, search = "") {
  const term = search.trim();
  const params = term ? `?search=${encodeURIComponent(term)}` : "";
  return useQuery({
    queryKey: inboxKeys.customerConfirmation(id ?? "", term),
    queryFn: ({ signal }) =>
      apiClient.get<CustomerConfirmationState>(
        `/api/v1/work-items/${encodeURIComponent(id ?? "")}/customer-confirmation${params}`,
        signal,
      ),
    enabled: id !== null,
    placeholderData: (previous) => previous,
  });
}

// All four mutations invalidate the same shape: this work item's own
// detail, the inbox lists/counts (queue membership may have changed),
// and - for the two load-touching actions - the loads list/detail so the
// Loads screen reflects the new/updated record without a manual reload.
function useInvalidateAfterAction(workItemId: EntityId) {
  const queryClient = useQueryClient();
  return (loadId?: EntityId | null) => {
    queryClient.invalidateQueries({ queryKey: inboxKeys.detail(workItemId) });
    queryClient.invalidateQueries({ queryKey: inboxKeys.customerConfirmations(workItemId) });
    queryClient.invalidateQueries({ queryKey: inboxKeys.lists() });
    queryClient.invalidateQueries({ queryKey: [...inboxKeys.all, "counts"] });
    if (loadId != null) {
      queryClient.invalidateQueries({ queryKey: loadKeys.lists() });
      queryClient.invalidateQueries({ queryKey: loadKeys.detail(loadId) });
    }
  };
}

export function useCreateLoadFromWorkItem(workItemId: EntityId) {
  const invalidate = useInvalidateAfterAction(workItemId);
  return useMutation({
    mutationFn: (payload: CreateLoadRequest) =>
      apiClient.post<CreateLoadResult>(`/api/v1/work-items/${encodeURIComponent(workItemId)}/create-load`, payload),
    onSuccess: (result) => invalidate(result.load_id),
  });
}

export function useUpdateLoadFromWorkItem(workItemId: EntityId) {
  const invalidate = useInvalidateAfterAction(workItemId);
  return useMutation({
    mutationFn: (payload: UpdateLoadRequest) =>
      apiClient.post<UpdateLoadResult>(`/api/v1/work-items/${encodeURIComponent(workItemId)}/update-load`, payload),
    onSuccess: (result) => invalidate(result.load_id),
    // LC-01B.2: the target load changed since it was selected - refresh it.
    onError: (error, payload) => {
      if (error instanceof ApiError && error.status === 409) invalidate(payload.load_id);
    },
  });
}

export function useLinkWorkItemToLoad(workItemId: EntityId) {
  const invalidate = useInvalidateAfterAction(workItemId);
  return useMutation({
    mutationFn: (payload: LinkLoadRequest) =>
      apiClient.post<CommandResult>(`/api/v1/work-items/${encodeURIComponent(workItemId)}/link-load`, payload),
    onSuccess: (_result, payload) => invalidate(payload.load_id),
    onError: (error, payload) => {
      if (error instanceof ApiError && error.status === 409) invalidate(payload.load_id);
    },
  });
}

export function useCloseWorkItem(workItemId: EntityId) {
  const invalidate = useInvalidateAfterAction(workItemId);
  return useMutation({
    mutationFn: (payload: CloseWorkItemRequest) =>
      apiClient.post<CommandResult>(`/api/v1/work-items/${encodeURIComponent(workItemId)}/close`, payload),
    onSuccess: () => invalidate(),
    // LC-01B.2: the work item's status changed since it was opened.
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) invalidate();
    },
  });
}

// EI-1A-WEB-01: explicit customer confirmation. Refreshes this item's detail
// (allowed actions), its confirmation state and the Inbox lists/counts on
// success, and the confirmation state on refusal (stale or changed evidence).
export function useConfirmCustomer(workItemId: EntityId) {
  const invalidate = useInvalidateAfterAction(workItemId);
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: ConfirmCustomerRequest) =>
      apiClient.post<ConfirmCustomerResult>(
        `/api/v1/work-items/${encodeURIComponent(workItemId)}/confirm-customer`,
        payload,
      ),
    onSuccess: () => invalidate(),
    onError: () => {
      queryClient.invalidateQueries({ queryKey: inboxKeys.customerConfirmations(workItemId) });
      queryClient.invalidateQueries({ queryKey: inboxKeys.detail(workItemId) });
    },
  });
}
