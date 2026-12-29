"use client";

import { useState } from "react";

import {
  useCloseWorkItem,
  useCreateLoadFromWorkItem,
  useCustomerConfirmation,
  useInboxAttachments,
  useInboxConversation,
  useInboxDetail,
  useLinkWorkItemToLoad,
  useUpdateLoadFromWorkItem,
} from "@/lib/api/useInbox";
import { CustomerConfirmationPanel } from "@/components/inbox/CustomerConfirmationPanel";
import { customerReasonMessage, reasonFromError } from "@/components/inbox/customerAuthority";
import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError, openAttachment } from "@/lib/api/client";
import { type EntityId, parseEntityId } from "@/lib/api/identifiers";
import { ConflictNotice, isStaleConflict, staleRecord } from "@/components/ConflictNotice";
import { conflictKey, useConflictNotice } from "@/lib/state/conflictNotices";
import { useOpenedSnapshot } from "@/lib/state/useOpenedVersion";
import { usePinnedLoadVersion } from "@/lib/state/usePinnedLoadVersion";

const WORK_ITEM_MANAGE = "work_item:manage";

// Backend failure -> operator-facing message (Step 39). Never render raw
// exception text - api/errors.py's envelope already carries a safe
// message, but a 409/403/404 still deserve a workflow-specific one here.
function actionErrorMessage(error: unknown): string {
  // EI-1A-WEB-01: a customer-authority refusal says what to do next.
  const customerReason = customerReasonMessage(reasonFromError(error));
  if (customerReason) return customerReason;
  if (error instanceof ApiError) {
    if (error.status === 403) return "You don't have permission to perform this action.";
    if (error.status === 404) return "This work item is no longer available.";
    return "Unable to complete this action.";
  }
  return "Unable to complete this action.";
}

export function WorkItemDetail({ workItemId }: { workItemId: EntityId }) {
  const { hasPermission } = useAuth();
  const canManage = hasPermission(WORK_ITEM_MANAGE);

  const { data: detail, isLoading, isError } = useInboxDetail(workItemId);
  const { data: conversation } = useInboxConversation(workItemId);
  const { data: attachments } = useInboxAttachments(workItemId);
  const { data: customerState } = useCustomerConfirmation(workItemId);

  const createLoad = useCreateLoadFromWorkItem(workItemId);
  const updateLoad = useUpdateLoadFromWorkItem(workItemId);
  const linkLoad = useLinkWorkItemToLoad(workItemId);
  const closeItem = useCloseWorkItem(workItemId);

  const [linkLoadId, setLinkLoadId] = useState("");
  const [updateLoadId, setUpdateLoadId] = useState("");
  const [fillBlankOnly, setFillBlankOnly] = useState(true);
  const [openingAttachmentRef, setOpeningAttachmentRef] = useState<string | null>(null);
  const [attachmentError, setAttachmentError] = useState<unknown>(null);

  // LC-01B.2 / M-02: row revisions captured when the operator opened this
  // work item or selected a target load (mount this component per work item
  // - see the inbox page's `key`). Close sends the work item's revision;
  // update and link send it too, with the target load's (P2-03).
  const notice = useConflictNotice(conflictKey("work_item", workItemId));
  const openedItem = useOpenedSnapshot(detail ? { version: detail.row_revision ?? null } : null);
  const updateTarget = parseEntityId(updateLoadId || (detail?.matched_load_id ?? null));
  const linkTarget = parseEntityId(linkLoadId);
  const updateTargetVersion = usePinnedLoadVersion(detail?.allowed_actions.includes("update_existing_load") ? updateTarget : null);
  const linkTargetVersion = usePinnedLoadVersion(detail?.allowed_actions.includes("link_to_load") ? linkTarget : null);

  // The work item's revision as opened, unless a refusal is waiting for it
  // to be refreshed.
  const itemRevision = openedItem.awaitingRefresh ? null : (openedItem.snapshot?.version ?? null);

  // A stale refusal names its record: re-pin that one only (the other is
  // still what the operator saw, and its refresh may not change anything).
  function onStale(rebaseTarget: () => void) {
    return (error: unknown) => {
      if (isStaleConflict(error)) {
        notice.set(error.message);
        if (staleRecord(error) === "work_item") openedItem.rebaseAfterRefresh();
        else rebaseTarget();
      }
    };
  }
  // After the operator's own successful write, pin the revisions the server
  // returned for it - the authoritative outcome, read under the write's
  // locks - so the next action is neither refused nor left waiting for a
  // refetch to show a "different" revision (R2-P2-03: an update that skips
  // every field advances the work item but not the load). Conflict recovery
  // (onStale) still waits for the refresh. A response without a revision
  // (never from this API) falls back to waiting for the refreshed record -
  // never to the cached, pre-write one.
  type Outcome = { work_item_row_revision?: string | null; load_row_revision?: string | null };
  function onDone(adopt: (result: Outcome) => void) {
    return {
      onSuccess: (result: Outcome) => {
        notice.clear();
        if (result?.work_item_row_revision) openedItem.repin({ version: result.work_item_row_revision });
        else openedItem.rebaseAfterRefresh();
        adopt(result ?? {});
      },
    };
  }

  if (isLoading) return <p role="status">Loading work item...</p>;
  if (isError || !detail) return <p role="alert" className="field-error">This work item is no longer available.</p>;

  const pending = createLoad.isPending || updateLoad.isPending || linkLoad.isPending || closeItem.isPending;
  // Load ids stay exact decimal strings end to end (no Number()): the typed
  // value if any, otherwise the server's matched_load_id string (above).
  // EI-1A-WEB-01: the parsed Customer may be sender-derived and would
  // contradict a confirmed customer (refused as customer_mismatch). Send the
  // server's authorized customer instead; with none, send what was parsed
  // and let the command refuse it.
  const approvedFields =
    customerState?.applicable && customerState.authorized_customer
      ? { ...detail.parsed_data, Customer: customerState.authorized_customer }
      : detail.parsed_data;
  const rawActionError = createLoad.error ?? updateLoad.error ?? linkLoad.error ?? closeItem.error ?? attachmentError;
  // A stale refusal is explained by the persistent conflict notice instead.
  const anyActionError = isStaleConflict(rawActionError) ? null : rawActionError;

  async function handleOpenAttachment(attachmentRef: string) {
    setAttachmentError(null);
    setOpeningAttachmentRef(attachmentRef);
    try {
      await openAttachment(attachmentRef, workItemId);
    } catch (error) {
      setAttachmentError(error);
    } finally {
      setOpeningAttachmentRef(null);
    }
  }

  return (
    <div className="inbox-work-item-detail">
      <header className="inbox-detail-header">
        <h2>{detail.source_subject || "(no subject)"}</h2>
        <p className="inbox-detail-header__sender">{detail.source_sender}</p>
        <div className="inbox-detail-header__chips">
          <span className="status-badge">{detail.review_status}</span>
          <span className="status-badge">{detail.request_type}</span>
          {detail.matched_load_id && <span className="status-badge">Matched: Load #{detail.matched_load_id}</span>}
          <span className="status-badge">{detail.confidence_score}% confidence</span>
        </div>
        <p className="inbox-detail-header__received">
          Received: {detail.source_received_at ? new Date(detail.source_received_at).toLocaleString() : "-"}
        </p>
      </header>

      <section aria-label="Extracted fields">
        <h3>Extracted Fields</h3>
        {Object.keys(detail.parsed_data).length === 0 ? (
          <p className="inbox-detail__empty">No fields extracted yet - this item may still be processing.</p>
        ) : (
          <dl className="detail-grid">
            {Object.entries(detail.parsed_data).map(([field, value]) => (
              <div className="detail-grid__row" key={field}>
                <dt>{field}</dt>
                <dd>{value ? String(value) : <em>missing</em>}</dd>
              </div>
            ))}
          </dl>
        )}
      </section>

      <section aria-label="Match and recommendation">
        <h3>Match</h3>
        {detail.matched_load_id ? (
          <p>Matched to Load #{detail.matched_load_id}.</p>
        ) : (
          <p className="inbox-detail__empty">No load matched yet.</p>
        )}
      </section>

      <section aria-label="Conversation timeline">
        <h3>Conversation</h3>
        {!conversation || conversation.messages.length === 0 ? (
          <p className="inbox-detail__empty">No conversation history.</p>
        ) : (
          <ul className="inbox-conversation">
            {conversation.messages.map((message) => (
              <li key={message.id}>
                <span className="inbox-conversation__meta">
                  {message.email_direction} · {message.source_sender} ·{" "}
                  {message.source_received_at ? new Date(message.source_received_at).toLocaleString() : "-"}
                </span>
                <p>{message.message_preview}</p>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-label="Attachments">
        <h3>Attachments</h3>
        {!attachments || (attachments.current.length === 0 && attachments.prior.length === 0) ? (
          <p className="inbox-detail__empty">No attachments.</p>
        ) : (
          <ul className="inbox-attachments">
            {attachments.current.map((file) => (
              <li key={file.attachment_ref}>
                <button
                  type="button"
                  className="inbox-attachment-link"
                  disabled={openingAttachmentRef === file.attachment_ref}
                  onClick={() => handleOpenAttachment(file.attachment_ref)}
                >
                  {openingAttachmentRef === file.attachment_ref ? "Opening..." : file.filename}
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* key: a choice and its captured state never carry over to another work item. */}
      <CustomerConfirmationPanel key={workItemId} workItemId={workItemId} />

      <section aria-label="Actions" className="inbox-actions">
        <h3>Actions</h3>
        {!canManage && <p className="inline-status">Your role does not have permission to act on work items.</p>}
        <ConflictNotice noticeKey={conflictKey("work_item", workItemId)} />
        {Boolean(anyActionError) && <p role="alert" className="field-error">{actionErrorMessage(anyActionError)}</p>}

        <div className="inbox-actions__row">
          {detail.allowed_actions.includes("create_load") && (
            <button
              type="button"
              disabled={!canManage || pending}
              onClick={() => createLoad.mutate({ approved_fields: approvedFields })}
            >
              Create Load
            </button>
          )}

          {detail.allowed_actions.includes("update_existing_load") && (
            <span className="inbox-actions__group">
              <input
                type="text"
                inputMode="numeric"
                aria-label="Load ID to update"
                placeholder="Load ID"
                value={updateLoadId || (detail.matched_load_id ?? "")}
                onChange={(event) => setUpdateLoadId(event.target.value)}
              />
              <label>
                <input
                  type="checkbox"
                  checked={fillBlankOnly}
                  onChange={(event) => setFillBlankOnly(event.target.checked)}
                />
                Fill blank fields only
              </label>
              <button
                type="button"
                disabled={
                  !canManage || pending || updateTarget === null || updateTargetVersion.version === null ||
                  itemRevision === null
                }
                onClick={() =>
                  updateTarget !== null &&
                  updateTargetVersion.version !== null &&
                  itemRevision !== null &&
                  updateLoad.mutate(
                    {
                      load_id: updateTarget,
                      approved_fields: approvedFields,
                      fill_blank_only: fillBlankOnly,
                      expected_row_revision: itemRevision,
                      expected_load_row_revision: updateTargetVersion.version,
                    },
                    {
                      ...onDone((result) =>
                        result.load_row_revision
                          ? updateTargetVersion.repinTo(updateTarget, result.load_row_revision)
                          : updateTargetVersion.rebaseAfterRefresh(),
                      ),
                      onError: onStale(updateTargetVersion.rebaseAfterRefresh),
                    },
                  )
                }
              >
                Update Load
              </button>
              <TargetLoadPreview label="Update target" state={updateTargetVersion} />
            </span>
          )}

          {detail.allowed_actions.includes("link_to_load") && (
            <span className="inbox-actions__group">
              <input
                type="text"
                inputMode="numeric"
                aria-label="Load ID to link"
                placeholder="Load ID"
                value={linkLoadId}
                onChange={(event) => setLinkLoadId(event.target.value)}
              />
              <button
                type="button"
                disabled={!canManage || pending || linkTarget === null || linkTargetVersion.version === null || itemRevision === null}
                onClick={() =>
                  linkTarget !== null &&
                  linkTargetVersion.version !== null &&
                  itemRevision !== null &&
                  linkLoad.mutate(
                    {
                      load_id: linkTarget,
                      expected_row_revision: itemRevision,
                      expected_load_row_revision: linkTargetVersion.version,
                    },
                    {
                      ...onDone((result) => linkTargetVersion.repinTo(linkTarget, result.load_row_revision)),
                      onError: onStale(linkTargetVersion.rebaseAfterRefresh),
                    },
                  )
                }
              >
                Link
              </button>
              <TargetLoadPreview label="Link target" state={linkTargetVersion} />
            </span>
          )}

          {detail.allowed_actions.includes("close_work_item") && (
            <button
              type="button"
              disabled={!canManage || pending || itemRevision === null}
              onClick={() =>
                itemRevision !== null &&
                closeItem.mutate(
                  { reason: "", expected_row_revision: itemRevision },
                  { ...onDone(() => undefined), onError: onStale(openedItem.rebaseAfterRefresh) },
                )
              }
            >
              Close
            </button>
          )}
        </div>
      </section>
    </div>
  );
}

// LC-01B.2: what the operator is about to write to - the selected load as
// it was when they selected it (its version is what the request carries).
function TargetLoadPreview({ label, state }: { label: string; state: ReturnType<typeof usePinnedLoadVersion> }) {
  if (state.isLoading) return <span className="inline-status">Loading load...</span>;
  if (state.notFound) return <span className="field-error">Load not found.</span>;
  if (!state.target) return null;
  return (
    <span className="inline-status" aria-label={label} data-testid={`${label.toLowerCase().replace(" ", "-")}`}>
      Load #{state.target.id} · {state.target.booking_number || "-"} · {state.target.status || "-"}
      {state.awaitingRefresh && " · refreshing..."}
    </span>
  );
}
