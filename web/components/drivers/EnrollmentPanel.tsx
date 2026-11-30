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
  const endEnrollment = useEndEnrollment(driver.enrollment_id ?? 0);
  const createEnrollment = useCreateEnrollment(driver.driver_id);
  const [endedAt, setEndedAt] = useState("");
  const [endedAtUnknown, setEndedAtUnknown] = useState(false);
  const [startedAt, setStartedAt] = useState("");
  const [startedAtUnknown, setStartedAtUnknown] = useState(false);

  if (!hasPermission(DRIVER_ENROLLMENT_MANAGE_PERMISSION)) return null;

  const isActive = driver.enrollment_id !== null && driver.enrollment_status === "Active";

  function handleEnd(event: React.FormEvent) {
    event.preventDefault();
    if (endEnrollment.isPending || driver.enrollment_version === null) return;
    if (!endedAt && !endedAtUnknown) return;
    endEnrollment.mutate({
      expected_version: driver.enrollment_version,
      ended_at: endedAtUnknown ? null : endedAt,
      ended_at_unknown: endedAtUnknown,
    });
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

  if (isActive) {
    return (
      <form onSubmit={handleEnd} aria-label="End enrollment">
        <h3>End Enrollment</h3>
        <div className="field">
          <label htmlFor={`end-enrollment-date-${driver.driver_id}`}>End Date</label>
          <input
            id={`end-enrollment-date-${driver.driver_id}`}
            type="date"
            value={endedAt}
            onChange={(event) => setEndedAt(event.target.value)}
            disabled={endEnrollment.isPending || endedAtUnknown}
          />
        </div>
        <div className="field">
          <label htmlFor={`end-enrollment-unknown-${driver.driver_id}`}>
            <input
              id={`end-enrollment-unknown-${driver.driver_id}`}
              type="checkbox"
              checked={endedAtUnknown}
              onChange={(event) => setEndedAtUnknown(event.target.checked)}
              disabled={endEnrollment.isPending}
            />{" "}
            End date unknown
          </label>
        </div>

        {endEnrollment.isError && (
          <p role="alert" className="field-error">
            {endEnrollment.error instanceof ApiError
              ? endEnrollment.error.message
              : "Unable to end this enrollment."}
          </p>
        )}

        <button type="submit" disabled={(!endedAt && !endedAtUnknown) || endEnrollment.isPending}>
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
