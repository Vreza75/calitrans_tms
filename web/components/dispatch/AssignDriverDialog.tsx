"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useActiveDrivers, useAssignDriver } from "@/lib/api/useDispatch";
import { useDriverDetail } from "@/lib/api/useDrivers";
import {
  useAcceptAssignment,
  useCancelAssignment,
  useDeclineAssignment,
  useLoadAssignments,
} from "@/lib/api/useAssignments";
import { isoToLocalDateTimeInputValue, localDateTimeInputToIso } from "@/lib/datetime";
import { EligibilityBadge } from "@/components/drivers/EligibilityBadge";
import type { AssignmentRecord, LoadListItem } from "@/lib/api/types";

type Props = {
  load: LoadListItem;
  onClose: () => void;
};

const OUTSTANDING_STATUSES = new Set(["Proposed", "Accepted"]);

// A driver without a backfilled driver_id (none expected post-10D-2,
// but not assumed) is keyed by name in the dropdown as a last resort -
// everything else, including two drivers sharing the same name, is
// keyed by id (plan Sec2.4c/D-05: id is the only unambiguous lookup).
function optionValue(driver: { driver_id?: number | null; driver_name: string }): string {
  return driver.driver_id != null ? String(driver.driver_id) : `name:${driver.driver_name}`;
}

// Phase 10D-5D: extends the Phase 10B dialog (the only active
// assignment UI entry point - rendered from DispatchCard.tsx, already
// gated there on dispatch:transition, the same permission every
// assignment command below requires) with stable driver-id selection,
// an explicit planned window, authoritative availability/eligibility/
// vehicle display, and the outstanding assignment's lifecycle actions
// and history - all additive to the existing POST /assign-driver path
// (api/schemas/loads.py::AssignDriverIn already carries driver_id/
// planned_starts_at/planned_ends_at from 10D-4; this dialog is the
// first caller to actually populate them). When
// owner_operator_features_enabled is false, every new control below is
// hidden and the dialog behaves exactly as before - driver_id is still
// sent (harmless; the server only acts on it when the flag is on).
export function AssignDriverDialog({ load, onClose }: Props) {
  const { currentUser } = useAuth();
  const featuresEnabled = Boolean(currentUser?.owner_operator_features_enabled);
  const eligibilityEnforced = Boolean(currentUser?.owner_operator_eligibility_enforced);

  const { data: drivers, isLoading: isLoadingDrivers, isError: isDriversError } = useActiveDrivers();
  const assignDriver = useAssignDriver(load.id);
  const assignments = useLoadAssignments(load.id, { enabled: featuresEnabled });

  const [driverId, setDriverId] = useState<number | null>(null);
  const [driverName, setDriverName] = useState(load.driver_name || "");
  const [truck, setTruck] = useState(load.truck_assigned || "");
  const [plannedStartsAt, setPlannedStartsAt] = useState("");
  const [plannedEndsAt, setPlannedEndsAt] = useState("");
  const [snapshot, setSnapshot] = useState<{ driver: string; truck: string } | null>(null);

  const conflict = assignDriver.error instanceof ApiError && assignDriver.error.status === 409;

  const driverDetail = useDriverDetail(driverId, { enabled: featuresEnabled && driverId !== null });

  const outstanding = (assignments.data ?? []).find((a) => OUTSTANDING_STATUSES.has(a.status));

  function startDraft() {
    if (conflict) return;
    setSnapshot((prev) => prev ?? { driver: load.driver_name, truck: load.truck_assigned });
  }

  function handleDriverSelect(value: string) {
    if (conflict) return;
    startDraft();
    if (!value) {
      setDriverId(null);
      setDriverName("");
      setTruck("");
      return;
    }
    if (value.startsWith("name:")) {
      const name = value.slice("name:".length);
      const match = drivers?.find((d) => d.driver_name === name && d.driver_id == null);
      setDriverId(null);
      setDriverName(name);
      setTruck(match?.truck_number ?? "");
      return;
    }
    const id = Number(value);
    const match = drivers?.find((d) => d.driver_id === id);
    setDriverId(id);
    setDriverName(match?.driver_name ?? "");
    setTruck(match?.truck_number ?? "");
  }

  function handleTruckChange(value: string) {
    if (conflict) return;
    startDraft();
    setTruck(value);
  }

  function handleWindowChange(field: "start" | "end", value: string) {
    if (conflict) return;
    startDraft();
    if (field === "start") setPlannedStartsAt(value);
    else setPlannedEndsAt(value);
  }

  function discardDraft() {
    setSnapshot(null);
    setDriverId(null);
    setDriverName(load.driver_name || "");
    setTruck(load.truck_assigned || "");
    setPlannedStartsAt("");
    setPlannedEndsAt("");
    assignDriver.reset();
  }

  const truckIsBlank = !truck.trim();
  const windowRequired = featuresEnabled && driverId !== null;
  const windowMissing = windowRequired && (!plannedStartsAt || !plannedEndsAt);
  const windowInverted =
    Boolean(plannedStartsAt) && Boolean(plannedEndsAt) &&
    new Date(plannedStartsAt).getTime() >= new Date(plannedEndsAt).getTime();

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!driverName.trim() || truckIsBlank || conflict || windowMissing || windowInverted || assignDriver.isPending) return;
    const expected = snapshot ?? { driver: load.driver_name, truck: load.truck_assigned };
    assignDriver.mutate(
      {
        driver: driverName.trim(),
        truck: truck.trim(),
        expected_driver: expected.driver,
        expected_truck: expected.truck,
        driver_id: driverId,
        planned_starts_at: localDateTimeInputToIso(plannedStartsAt),
        planned_ends_at: localDateTimeInputToIso(plannedEndsAt),
      },
      { onSuccess: onClose },
    );
  }

  return (
    <div className="dispatch-dialog" aria-label={`Assign driver for load ${load.booking_number}`}>
      {featuresEnabled && (
        <AuthoritativeDriverStatus driverId={driverId} driverDetail={driverDetail} eligibilityEnforced={eligibilityEnforced} />
      )}

      {featuresEnabled && outstanding ? (
        <OutstandingAssignmentPanel load={load} assignment={outstanding} onChanged={() => assignments.refetch()} />
      ) : (
        <form onSubmit={handleSubmit} aria-label={`Propose driver for load ${load.booking_number}`}>
          <div className="field">
            <label htmlFor={`driver-${load.id}`}>Driver</label>
            {isLoadingDrivers && <p role="status">Loading drivers...</p>}
            {isDriversError && <p role="alert" className="field-error">Unable to load the active driver roster.</p>}
            {drivers && (
              <select
                id={`driver-${load.id}`}
                value={driverId !== null ? String(driverId) : driverName ? `name:${driverName}` : ""}
                onChange={(event) => handleDriverSelect(event.target.value)}
                disabled={assignDriver.isPending || conflict}
              >
                <option value="">Select a driver...</option>
                {drivers.map((driver) => (
                  <option key={optionValue(driver)} value={optionValue(driver)}>
                    {driver.driver_name} ({driver.truck_number || "no truck on file"})
                  </option>
                ))}
              </select>
            )}
          </div>

          <div className="field">
            <label htmlFor={`truck-${load.id}`}>Truck</label>
            <input
              id={`truck-${load.id}`}
              value={truck}
              onChange={(event) => handleTruckChange(event.target.value)}
              disabled={assignDriver.isPending || conflict}
            />
          </div>

          {featuresEnabled && driverId !== null && (
            <>
              <div className="field">
                <label htmlFor={`window-start-${load.id}`}>Planned Start</label>
                <input
                  id={`window-start-${load.id}`}
                  type="datetime-local"
                  value={plannedStartsAt}
                  onChange={(event) => handleWindowChange("start", event.target.value)}
                  disabled={assignDriver.isPending || conflict}
                />
              </div>
              <div className="field">
                <label htmlFor={`window-end-${load.id}`}>Planned End</label>
                <input
                  id={`window-end-${load.id}`}
                  type="datetime-local"
                  value={plannedEndsAt}
                  onChange={(event) => handleWindowChange("end", event.target.value)}
                  disabled={assignDriver.isPending || conflict}
                />
              </div>
              {windowMissing && (
                <p role="alert" className="field-error">
                  An explicit planned start and end time are required to propose this driver - no all-day default.
                </p>
              )}
              {!windowMissing && windowInverted && (
                <p role="alert" className="field-error">Planned end must be after the planned start.</p>
              )}
            </>
          )}

          {truckIsBlank && (
            <p role="alert" className="field-error">
              Truck is required to assign a driver - a blank truck would otherwise silently keep whatever truck was
              previously on this load.
            </p>
          )}

          {conflict && (
            <p role="alert" className="field-error">
              This load changed while you were editing.{" "}
              <button type="button" onClick={discardDraft}>
                Discard this draft and review the current assignment
              </button>
              {" "}before proposing again.
            </p>
          )}
          {assignDriver.isError && !conflict && (
            <p role="alert" className="field-error">
              {assignDriver.error instanceof ApiError ? assignDriver.error.message : "Unable to assign this driver."}
            </p>
          )}

          <div className="dispatch-dialog__actions">
            <button type="button" onClick={onClose} disabled={assignDriver.isPending}>
              Cancel
            </button>
            <button
              type="submit"
              disabled={!driverName.trim() || truckIsBlank || conflict || windowMissing || windowInverted || assignDriver.isPending}
            >
              {assignDriver.isPending ? "Assigning..." : "Assign"}
            </button>
          </div>
        </form>
      )}

      {featuresEnabled && (
        <AssignmentHistory assignments={assignments.data} isLoading={assignments.isLoading} isError={assignments.isError} />
      )}

      {!featuresEnabled && (
        <div className="dispatch-dialog__actions">
          <button type="button" onClick={onClose}>Close</button>
        </div>
      )}
    </div>
  );
}

type AuthoritativeDriverStatusProps = {
  driverId: number | null;
  driverDetail: ReturnType<typeof useDriverDetail>;
  eligibilityEnforced: boolean;
};

function AuthoritativeDriverStatus({ driverId, driverDetail, eligibilityEnforced }: AuthoritativeDriverStatusProps) {
  if (driverId === null) return null;
  if (driverDetail.isLoading) return <p role="status">Loading driver status...</p>;
  if (driverDetail.isError || !driverDetail.data) {
    return <p role="alert" className="field-error">Unable to load this driver&apos;s current status.</p>;
  }
  const driver = driverDetail.data;
  return (
    <dl className="detail-grid">
      <div className="detail-grid__row">
        <dt>Availability</dt>
        <dd>{driver.availability ?? "-"}</dd>
      </div>
      <div className="detail-grid__row">
        <dt>Current Vehicle</dt>
        <dd>{driver.vehicle_truck_number ?? "-"}</dd>
      </div>
      <div className="detail-grid__row">
        <dt>Eligibility</dt>
        <dd>
          <EligibilityBadge eligibilitySummary={driver.eligibility_summary} />
          {!eligibilityEnforced && <span className="inline-status"> (not enforced)</span>}
        </dd>
      </div>
    </dl>
  );
}

type OutstandingAssignmentPanelProps = {
  load: LoadListItem;
  assignment: AssignmentRecord;
  onChanged: () => void;
};

// Accept/decline/cancel read `version` straight from the live
// assignment prop at click time, not a stored snapshot - a single
// lifecycle action has no multi-field draft to protect from a
// background refresh, the same reasoning compliance verify/reject
// uses (DEFINITION_OF_DONE.md).
function OutstandingAssignmentPanel({ load, assignment, onChanged }: OutstandingAssignmentPanelProps) {
  const [declineReason, setDeclineReason] = useState("");
  const accept = useAcceptAssignment(load.id, assignment.id);
  const decline = useDeclineAssignment(load.id, assignment.id);
  const cancel = useCancelAssignment(load.id, assignment.id);

  const active = accept.isPending || decline.isPending || cancel.isPending;
  const errors = [accept.error, decline.error, cancel.error].filter(
    (error): error is ApiError => error instanceof ApiError,
  );

  return (
    <div>
      <h3>Current Proposal</h3>
      <dl className="detail-grid">
        <div className="detail-grid__row">
          <dt>Driver</dt>
          <dd>{load.driver_name || "-"} ({load.truck_assigned || "no truck"})</dd>
        </div>
        <div className="detail-grid__row">
          <dt>Planned Window</dt>
          <dd>
            {isoToLocalDateTimeInputValue(assignment.planned_starts_at)} &rarr;{" "}
            {isoToLocalDateTimeInputValue(assignment.planned_ends_at)}
          </dd>
        </div>
        <div className="detail-grid__row">
          <dt>Status</dt>
          <dd><span className="status-badge">{assignment.status}</span></dd>
        </div>
      </dl>

      {errors.map((error, index) => (
        <p role="alert" className="field-error" key={index}>
          {error.status === 409
            ? "This assignment was changed by someone else. The latest status is now shown above - try again."
            : error.message}
        </p>
      ))}

      <div className="dispatch-dialog__actions">
        {assignment.status === "Proposed" && (
          <button
            type="button"
            disabled={active}
            onClick={() => accept.mutate({ expected_version: assignment.version }, { onSuccess: onChanged })}
          >
            Accept
          </button>
        )}
        {assignment.status === "Proposed" && (
          <>
            <input
              aria-label="Decline reason"
              placeholder="Reason for declining"
              value={declineReason}
              onChange={(event) => setDeclineReason(event.target.value)}
              disabled={active}
            />
            <button
              type="button"
              disabled={active || !declineReason.trim()}
              onClick={() =>
                decline.mutate(
                  { expected_version: assignment.version, decline_reason: declineReason.trim() },
                  { onSuccess: onChanged },
                )
              }
            >
              Decline
            </button>
          </>
        )}
        <button
          type="button"
          disabled={active}
          onClick={() => cancel.mutate({ expected_version: assignment.version }, { onSuccess: onChanged })}
        >
          Cancel Proposal
        </button>
      </div>
      <p className="inline-status">Cancelling clears this proposal - propose a different driver as a separate step.</p>
    </div>
  );
}

type AssignmentHistoryProps = {
  assignments: AssignmentRecord[] | undefined;
  isLoading: boolean;
  isError: boolean;
};

function AssignmentHistory({ assignments, isLoading, isError }: AssignmentHistoryProps) {
  if (isLoading) return <p role="status">Loading assignment history...</p>;
  if (isError) return <p role="alert" className="field-error">Unable to load assignment history.</p>;
  if (!assignments || assignments.length === 0) return <p>No assignment history for this load.</p>;

  return (
    <div className="table-scroll">
      <h3>Assignment History</h3>
      <table className="data-table">
        <thead>
          <tr>
            <th>Window</th>
            <th>Status</th>
            <th>Decline Reason</th>
          </tr>
        </thead>
        <tbody>
          {assignments.map((assignment) => (
            <tr key={assignment.id}>
              <td>
                {isoToLocalDateTimeInputValue(assignment.planned_starts_at)} &rarr;{" "}
                {isoToLocalDateTimeInputValue(assignment.planned_ends_at)}
              </td>
              <td><span className="status-badge">{assignment.status}</span></td>
              <td>{assignment.decline_reason ?? "-"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
