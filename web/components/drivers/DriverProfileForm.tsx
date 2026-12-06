"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useUpdateDriverProfile } from "@/lib/api/useDriverWorkspace";
import type { DriverSensitive } from "@/lib/api/types";

const MASTER_DATA_EDIT_PERMISSION = "master_data:edit";

type Props = {
  driver: DriverSensitive;
};

type EditableField = "driver_name" | "driver_license" | "dob" | "dashcam_number" | "connector_type" | "motive_id";

const EDITABLE_FIELDS: Array<[label: string, key: EditableField, type: "text" | "date"]> = [
  ["Driver Name", "driver_name", "text"],
  ["License Number", "driver_license", "text"],
  ["Date of Birth", "dob", "date"],
  ["Dashcam Number", "dashcam_number", "text"],
  ["Connector Type", "connector_type", "text"],
  ["Motive ID", "motive_id", "text"],
];

// Manager/admin-only full profile edit (master_data:edit), same
// dirty-field/version-pin pattern as DriverContactForm and
// load-workspace/EditForm. carrier_id is intentionally not exposed
// here - RESOLVED-4 (BUSINESS_REQUIREMENTS.md) keeps it unused for
// owner-operators, nothing in this UI should resurface it.
export function DriverProfileForm({ driver }: Props) {
  const { hasPermission } = useAuth();
  const updateProfile = useUpdateDriverProfile(driver.driver_id);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [baseVersion, setBaseVersion] = useState<string | null>(null);
  const conflict = updateProfile.error instanceof ApiError && updateProfile.error.status === 409;

  if (!hasPermission(MASTER_DATA_EDIT_PERMISSION)) return null;

  function displayValue(key: EditableField): string {
    return edits[key] ?? String(driver[key] ?? "");
  }

  function handleChange(key: string, value: string) {
    if (conflict) return;
    if (Object.keys(edits).length === 0) setBaseVersion(driver.updated_at);
    setEdits((prev) => ({ ...prev, [key]: value }));
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (Object.keys(edits).length === 0 || updateProfile.isPending || conflict || baseVersion === null) return;
    updateProfile.mutate(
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
    updateProfile.reset();
    setBaseVersion(null);
  }

  const hasChanges = Object.keys(edits).length > 0 && baseVersion !== null;

  return (
    <form onSubmit={handleSubmit} aria-label="Edit driver profile">
      {EDITABLE_FIELDS.map(([label, key, type]) => (
        <div className="field" key={key}>
          <label htmlFor={`driver-profile-${key}-${driver.driver_id}`}>{label}</label>
          <input
            id={`driver-profile-${key}-${driver.driver_id}`}
            type={type}
            value={displayValue(key)}
            onChange={(event) => handleChange(key, event.target.value)}
            disabled={updateProfile.isPending}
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
      {updateProfile.isError && !conflict && (
        <p role="alert" className="field-error">
          {updateProfile.error instanceof ApiError ? updateProfile.error.message : "Unable to save these changes."}
        </p>
      )}
      {updateProfile.isSuccess && <p className="inline-status">Saved.</p>}

      <button type="submit" disabled={!hasChanges || updateProfile.isPending || conflict}>
        {updateProfile.isPending ? "Saving..." : "Save Profile"}
      </button>
    </form>
  );
}
