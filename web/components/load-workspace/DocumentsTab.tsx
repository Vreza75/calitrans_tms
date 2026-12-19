"use client";

import { useRef, useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import {
  ApiError,
  isPreviewableFilename,
  openLoadDocument,
  PopupBlockedError,
  type ContentMode,
} from "@/lib/api/client";
import type { EntityId } from "@/lib/api/identifiers";
import { useAttachDocument, useLoadDocuments } from "@/lib/api/useLoadWorkspace";

type Props = {
  loadId: EntityId;
};

type Opening = { documentId: EntityId; mode: ContentMode } | null;

// DOC-ACCESS-01: official load documents are opened through the load's own
// document-content endpoint (LOAD_VIEW + document ownership), never through
// the Inbox attachment route - the two authorization boundaries stay apart.
function openErrorMessage(error: unknown): string {
  if (error instanceof PopupBlockedError) return error.message;
  if (error instanceof ApiError) {
    if (error.status === 403) return "You do not have access to this document.";
    if (error.status === 401) return "Your session has ended. Sign in again to open this document.";
    return error.message;
  }
  return "Unable to open this document. Try again.";
}

const STATUS_NOTE: Record<string, string> = {
  pending: "Processing - this document will be available shortly.",
  failed: "This upload could not be stored. Attach the file again.",
};

export function DocumentsTab({ loadId }: Props) {
  const { hasPermission } = useAuth();
  const canAttach = hasPermission("document:attach");
  const canView = hasPermission("load:view");
  const { data, isLoading, isError } = useLoadDocuments(loadId);
  const attach = useAttachDocument(loadId);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [opening, setOpening] = useState<Opening>(null);
  const [openErrors, setOpenErrors] = useState<Record<EntityId, string>>({});

  function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    attach.mutate(file, {
      onSettled: () => {
        if (fileInputRef.current) fileInputRef.current.value = "";
      },
    });
  }

  async function handleOpen(documentId: EntityId, mode: ContentMode, filename: string) {
    // Called directly from the click so a preview's new tab opens inside
    // the user gesture (see openProtectedContent).
    setOpening({ documentId, mode });
    setOpenErrors((current) => {
      const next = { ...current };
      delete next[documentId];
      return next;
    });
    try {
      await openLoadDocument(loadId, documentId, mode, filename);
    } catch (error) {
      setOpenErrors((current) => ({ ...current, [documentId]: openErrorMessage(error) }));
    } finally {
      setOpening(null);
    }
  }

  return (
    <div className="load-workspace__tab">
      {canAttach && (
        <div className="field">
          <label htmlFor={`document-upload-${loadId}`}>Attach a document</label>
          <input
            id={`document-upload-${loadId}`}
            ref={fileInputRef}
            type="file"
            onChange={handleFileChange}
            disabled={attach.isPending}
          />
          {attach.isPending && <p className="inline-status">Uploading...</p>}
          {attach.isError && (
            <p role="alert" className="field-error">
              {attach.error instanceof ApiError ? attach.error.message : "Unable to upload this document."}
            </p>
          )}
        </div>
      )}

      {isLoading && <p role="status">Loading documents...</p>}
      {isError && (
        <p role="alert" className="field-error">
          Unable to load documents for this load.
        </p>
      )}
      {data && data.length === 0 && <p>No documents attached yet.</p>}

      {data && data.length > 0 && (
        <ul className="load-workspace__document-list">
          {data.map((doc) => {
            const status = doc.status ?? "available";
            const isAvailable = status === "available";
            const busy = opening?.documentId === doc.id;
            const error = openErrors[doc.id];
            return (
              <li key={doc.id}>
                <span className="load-workspace__document-name">{doc.filename}</span>
                <span className="status-badge">{status}</span>
                <span className="load-workspace__document-meta">
                  {doc.created_at ? new Date(doc.created_at).toLocaleString() : "-"}
                </span>
                {!isAvailable && (
                  <span className="load-workspace__document-note">{STATUS_NOTE[status] ?? "This document is not available."}</span>
                )}
                {isAvailable && canView && (
                  <div className="load-workspace__document-actions">
                    {isPreviewableFilename(doc.filename) && (
                      <button
                        type="button"
                        className="button-secondary"
                        disabled={busy}
                        aria-label={`Preview ${doc.filename}`}
                        onClick={() => handleOpen(doc.id, "preview", doc.filename)}
                      >
                        {busy && opening?.mode === "preview" ? "Opening..." : "Preview"}
                      </button>
                    )}
                    <button
                      type="button"
                      className="button-secondary"
                      disabled={busy}
                      aria-label={`Download ${doc.filename}`}
                      onClick={() => handleOpen(doc.id, "download", doc.filename)}
                    >
                      {busy && opening?.mode === "download" ? "Downloading..." : "Download"}
                    </button>
                  </div>
                )}
                {error && (
                  <p role="alert" className="field-error">
                    {error}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
