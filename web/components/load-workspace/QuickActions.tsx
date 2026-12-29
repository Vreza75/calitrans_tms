"use client";

import { useState } from "react";

import { isStaleConflict } from "@/components/ConflictNotice";
import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import type { LoadCommandResult } from "@/lib/api/types";
import { conflictKey, useConflictNotice } from "@/lib/state/conflictNotices";
import { useCancelLoad, useMarkMissingInfo, useVerifyBooking } from "@/lib/api/useLoadWorkspace";
import type { LoadDetail } from "@/lib/api/types";

type Props = {
  load: LoadDetail;
  // LC-01B.2: the load version the operator opened the page at (null while
  // a refused request's refresh is still on its way); see the load page.
  openedVersion: string | null;
  onOwnWrite: (version: string | null | undefined) => void;
  onConflict: () => void;
};

const CANCELLED_STATUS = "Cancelled";

// Phase 10C: the three Streamlit "Quick Actions" (Mark Missing Info /
// Mark Booking Verified / Cancel Order), each a thin wrapper over its
// own already-permission-gated command. Cosmetic-only client-side
// gating per button, same pattern as DispatchCard's hasPermission check
// - the server-side require_permission call inside each command is the
// real boundary.
export function QuickActions({ load, openedVersion, onOwnWrite, onConflict }: Props) {
  const { hasPermission } = useAuth();
  const [note, setNote] = useState("");
  const notice = useConflictNotice(conflictKey("load", load.id));

  const markMissingInfo = useMarkMissingInfo(load.id);
  const verifyBooking = useVerifyBooking(load.id);
  const cancelLoad = useCancelLoad(load.id);

  const canEdit = hasPermission("load:edit");
  const canVerify = hasPermission("load:verify");
  const canCancel = hasPermission("load:cancel");
  const pending =
    markMissingInfo.isPending || verifyBooking.isPending || cancelLoad.isPending || openedVersion === null;
  const rawError = markMissingInfo.error ?? verifyBooking.error ?? cancelLoad.error;
  // A stale refusal is explained by the persistent conflict notice.
  const activeError = isStaleConflict(rawError) ? null : rawError;

  function run(action: typeof markMissingInfo) {
    if (openedVersion === null) return;
    action.mutate(
      { note, expected_row_revision: openedVersion },
      {
        onSuccess: (result: LoadCommandResult) => {
          notice.clear();
          setNote("");
          onOwnWrite(result.row_revision);
        },
        onError: (error) => {
          if (isStaleConflict(error)) {
            notice.set(error.message);
            onConflict();
          }
        },
      },
    );
  }

  if (!canEdit && !canVerify && !canCancel) return null;

  return (
    <div className="load-workspace__quick-actions">
      <div className="field">
        <label htmlFor={`quick-action-note-${load.id}`}>Note (optional)</label>
        <input id={`quick-action-note-${load.id}`} value={note} onChange={(event) => setNote(event.target.value)} />
      </div>

      <div className="dispatch-dialog__actions">
        {canEdit && (
          <button type="button" disabled={pending} onClick={() => run(markMissingInfo)}>
            Mark Missing Info
          </button>
        )}
        {canVerify && (
          <button type="button" disabled={pending} onClick={() => run(verifyBooking)}>
            Mark Booking Verified
          </button>
        )}
        {canCancel && load.status !== CANCELLED_STATUS && (
          <button type="button" disabled={pending} onClick={() => run(cancelLoad)}>
            Cancel Load
          </button>
        )}
      </div>

      {activeError && (
        <p role="alert" className="field-error">
          {activeError instanceof ApiError ? activeError.message : "Unable to complete this action."}
        </p>
      )}
    </div>
  );
}
