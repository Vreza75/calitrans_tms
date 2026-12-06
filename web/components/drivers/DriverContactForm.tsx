"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useUpdateDriverContact } from "@/lib/api/useDriverWorkspace";
import type { DriverRosterEntry } from "@/lib/api/types";

const DRIVER_OPERATIONAL_EDIT_PERMISSION = "driver:operational_edit";

type Props = {
  driver: DriverRosterEntry;
};

const EDITABLE_FIELDS: Array<[label: string, key: "phone" | "email"]> = [
  ["Phone", "phone"],
  ["Email", "email"],
];

// Mirrors web/components/load-workspace/EditForm.tsx's dirty-field
// tracking exactly: an untouched field always derives from the live
// `driver` prop (never a stale mount-time snapshot); `expected_updated_at`
// is pinned to the version current when editing began, not whatever
// value a background realtime refresh later swaps the prop to.
export function DriverContactForm({ driver }: Props) {
  const { hasPermission } = useAuth();
  const updateContact = useUpdateDriverContact(driver.driver_id);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [baseVersion, setBaseVersion] = useState<string | null>(null);
  const conflict = updateContact.error instanceof ApiError && updateContact.error.status === 409;

  if (!hasPermission(DRIVER_OPERATIONAL_EDIT_PERMISSION)) return null;

  function displayValue(key: "phone" | "email"): string {
    return edits[key] ?? String(driver[key] ?? "");
  }

  function handleChange(key: string, value: string) {
    if (conflict) return;
    if (Object.keys(edits).length === 0) setBaseVersion(driver.updated_at);
    setEdits((prev) => ({ ...prev, [key]: value }));
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (Object.keys(edits).length === 0 || updateContact.isPending || conflict || baseVersion === null) return;
    updateContact.mutate(
      { ...edits, expected_updated_at: baseVersion },
      {
        onSuccess: () => {
          setEdits({});
          setBaseVersion(null);
        },
      },
    );
  }

  function handleDiscard() {
    setEdits({});
    updateContact.reset();
    setBaseVersion(null);
  }

  const hasChanges = Object.keys(edits).length > 0 && baseVersion !== null;

  return (
    <form onSubmit={handleSubmit} aria-label="Edit driver contact">
      {EDITABLE_FIELDS.map(([label, key]) => (
        <div className="field" key={key}>
          <label htmlFor={`driver-contact-${key}-${driver.driver_id}`}>{label}</label>
          <input
            id={`driver-contact-${key}-${driver.driver_id}`}
            value={displayValue(key)}
            onChange={(event) => handleChange(key, event.target.value)}
            disabled={updateContact.isPending}
            readOnly={conflict}
          />
        </div>
      ))}

      {conflict && (
        <p role="alert" className="field-error">
          This driver changed while you were editing. Copy any draft values you want to keep, then{" "}
          <button type="button" onClick={handleDiscard}>
            discard my edits and review the current values
          </button>
          {" "}before starting a new edit.
        </p>
      )}
      {updateContact.isError && !conflict && (
        <p role="alert" className="field-error">
          {updateContact.error instanceof ApiError ? updateContact.error.message : "Unable to save these changes."}
        </p>
      )}
      {updateContact.isSuccess && <p className="inline-status">Saved.</p>}

      <button type="submit" disabled={!hasChanges || updateContact.isPending || conflict}>
        {updateContact.isPending ? "Saving..." : "Save Contact Info"}
      </button>
    </form>
  );
}
