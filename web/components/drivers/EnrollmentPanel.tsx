"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useCreateEnrollment, useEndEnrollment } from "@/lib/api/useDriverWorkspace";
import type { DriverRosterEntry } from "@/lib/api/types";

const DRIVER_ENROLLMENT_MANAGE_PERMISSION = "driver_enrollment:manage";

type Props = {
  driver: DriverRosterEntry;
};

// Termination and (re-)enrollment both require explicit date-or-unknown
// input, mirroring application/enrollments/commands.py's own
// requirement - "unknown" is always the user's explicit statement, the
// form never invents a date by defaulting to today.
export function EnrollmentPanel({ driver }: Props) {
  const { hasPermission } = useAuth();
  const [endDraft, setEndDraft] = useState<{ enrollmentId: number; version: number } | null>(null);
  const endEnrollment = useEndEnrollment(endDraft?.enrollmentId ?? driver.enrollment_id ?? 0);
  const createEnrollment = useCreateEnrollment(driver.driver_id);
  const [endedAt, setEndedAt] = useState("");
  const [endedAtUnknown, setEndedAtUnknown] = useState(false);
  const [startedAt, setStartedAt] = useState("");
  const [startedAtUnknown, setStartedAtUnknown] = useState(false);

  if (!hasPermission(DRIVER_ENROLLMENT_MANAGE_PERMISSION)) return null;

  const isActive = driver.enrollment_id !== null && driver.enrollment_status === "Active";

  const targetChanged = endDraft !== null && (!isActive || endDraft.enrollmentId !== driver.enrollment_id);
  const conflict = endEnrollment.error instanceof ApiError && endEnrollment.error.status === 409;

  function startEndDraft() {
    const { enrollment_id, enrollment_version } = driver;
    if (enrollment_id === null || enrollment_version === null) return;
    setEndDraft((current) => current ?? { enrollmentId: enrollment_id, version: enrollment_version });
  }

  function discardEndDraft() {
    setEndDraft(null);
    setEndedAt("");
    setEndedAtUnknown(false);
    endEnrollment.reset();
  }

  function handleEnd(event: React.FormEvent) {
    event.preventDefault();
    if (!endDraft || targetChanged || conflict || endEnrollment.isPending) return;
    if (!endedAt && !endedAtUnknown) return;
    endEnrollment.mutate(
      {
        expected_version: endDraft.version,
        ended_at: endedAtUnknown ? null : endedAt,
        ended_at_unknown: endedAtUnknown,
      },
      { onSuccess: discardEndDraft },
    );
  }

  function handleEnroll(event: React.FormEvent) {
    event.preventDefault();
    if (createEnrollment.isPending) return;
    if (!startedAt && !startedAtUnknown) return;
    createEnrollment.mutate(
      { started_at: startedAtUnknown ? null : startedAt, started_at_unknown: startedAtUnknown },
      { onSuccess: () => { setStartedAt(""); setStartedAtUnknown(false); } },
    );
  }

  if (isActive || endDraft) {
    return (
      <form onSubmit={handleEnd} aria-label="End enrollment">
        <h3>End Enrollment</h3>
        <div className="field">
          <label htmlFor={`end-enrollment-date-${driver.driver_id}`}>End Date</label>
          <input
            id={`end-enrollment-date-${driver.driver_id}`}
            type="date"
            value={endedAt}
            onChange={(event) => { startEndDraft(); setEndedAt(event.target.value); }}
            disabled={endEnrollment.isPending || endedAtUnknown || targetChanged || conflict}
          />
        </div>
        <div className="field">
          <label htmlFor={`end-enrollment-unknown-${driver.driver_id}`}>
            <input
              id={`end-enrollment-unknown-${driver.driver_id}`}
              type="checkbox"
              checked={endedAtUnknown}
              onChange={(event) => { startEndDraft(); setEndedAtUnknown(event.target.checked); }}
              disabled={endEnrollment.isPending || targetChanged || conflict}
            />{" "}
            End date unknown
          </label>
        </div>

        {targetChanged && <p role="alert">The active enrollment changed. Discard this termination draft before continuing.</p>}
        {endEnrollment.isError && !targetChanged && (
          <p role="alert" className="field-error">
            {conflict
              ? "This enrollment changed. Discard this termination draft and review the updated enrollment before continuing."
              : endEnrollment.error instanceof ApiError
                ? endEnrollment.error.message
                : "Unable to end this enrollment."}
          </p>
        )}

        {endDraft && <button type="button" onClick={discardEndDraft} disabled={endEnrollment.isPending}>Discard termination draft</button>}
        <button type="submit" disabled={!endDraft || targetChanged || conflict || (!endedAt && !endedAtUnknown) || endEnrollment.isPending}>
          {endEnrollment.isPending ? "Ending..." : "End Enrollment"}
        </button>
      </form>
    );
  }

  return (
    <form onSubmit={handleEnroll} aria-label={driver.enrollment_id === null ? "Enroll driver" : "Re-enroll driver"}>
      <h3>{driver.enrollment_id === null ? "Enroll" : "Re-enroll"}</h3>
      <div className="field">
        <label htmlFor={`start-enrollment-date-${driver.driver_id}`}>Start Date</label>
        <input
          id={`start-enrollment-date-${driver.driver_id}`}
          type="date"
          value={startedAt}
          onChange={(event) => setStartedAt(event.target.value)}
          disabled={createEnrollment.isPending || startedAtUnknown}
        />
      </div>
      <div className="field">
        <label htmlFor={`start-enrollment-unknown-${driver.driver_id}`}>
          <input
            id={`start-enrollment-unknown-${driver.driver_id}`}
            type="checkbox"
            checked={startedAtUnknown}
            onChange={(event) => setStartedAtUnknown(event.target.checked)}
            disabled={createEnrollment.isPending}
          />{" "}
          Start date unknown
        </label>
      </div>

      {createEnrollment.isError && (
        <p role="alert" className="field-error">
          {createEnrollment.error instanceof ApiError && createEnrollment.error.status === 409
            ? "This driver already has an active enrollment - the refreshed status is now shown above."
            : createEnrollment.error instanceof ApiError
              ? createEnrollment.error.message
              : "Unable to create this enrollment."}
        </p>
      )}

      <button type="submit" disabled={(!startedAt && !startedAtUnknown) || createEnrollment.isPending}>
        {createEnrollment.isPending ? "Saving..." : driver.enrollment_id === null ? "Enroll" : "Re-enroll"}
      </button>
    </form>
  );
}
