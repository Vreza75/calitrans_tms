"use client";

import { useRef, useState } from "react";

import { useQueryClient } from "@tanstack/react-query";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useActiveDrivers, useAssignDriver } from "@/lib/api/useDispatch";
import { driverDetailQuery, useDriverDetail } from "@/lib/api/useDrivers";
import {
  useAcceptAssignment,
  useCancelAssignment,
  useDeclineAssignment,
  useLoadAssignments,
  useReleaseAssignment,
} from "@/lib/api/useAssignments";
import { DISPATCH_TIME_ZONE, formatPlannedTime, plannedTimeChoices } from "@/lib/datetime";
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

type DriverSelection = {
  driverId: number;
  enrollmentId: number;
  enrollmentVersion: number;
  truck: string;
};

type DeclineDraft = { id: number; version: number; reason: string; conflicted?: boolean };

export function AssignDriverDialog({ load, onClose }: Props) {
  const { currentUser } = useAuth();
  const featuresEnabled = Boolean(currentUser?.owner_operator_features_enabled);
  const eligibilityEnforced = Boolean(currentUser?.owner_operator_eligibility_enforced);

  const { data: drivers, isLoading: isLoadingDrivers, isError: isDriversError } = useActiveDrivers();
  const assignDriver = useAssignDriver(load.id);
  const assignments = useLoadAssignments(load.id, { enabled: featuresEnabled });

  const queryClient = useQueryClient();
  const selectionRequest = useRef(0);
  const [driver, setDriver] = useState<{ id: number | null; name: string; truck: string } | null>(null);
  const [selection, setSelection] = useState<DriverSelection | null>(null);
  const [selectionLoading, setSelectionLoading] = useState(false);
  const [truckEdit, setTruckEdit] = useState<string | null>(null);
  const [start, setStart] = useState({ wallTime: "", iso: "" });
  const [end, setEnd] = useState({ wallTime: "", iso: "" });
  const [snapshot, setSnapshot] = useState<{ driver: string; truck: string } | null>(null);
  const [declineDraft, setDeclineDraft] = useState<DeclineDraft | null>(null);

  const driverId = driver?.id ?? null;
  const driverName = driver?.name ?? load.driver_name ?? "";
  const showLegacyCurrent = !featuresEnabled && driver === null && Boolean(driverName);
  const driverOption = driver?.name ? optionValue({ driver_id: driver.id, driver_name: driver.name }) :
    showLegacyCurrent ? "current" : "";
  const truck = featuresEnabled ? selection?.truck ?? driver?.truck ?? "" :
    truckEdit ?? driver?.truck ?? load.truck_assigned ?? "";
  const rejection = assignDriver.error instanceof ApiError ? assignDriver.error : null;
  const conflict = rejection?.details?.reason === "stale_assignment" ||
    rejection?.details?.reason === "assignment_outstanding";
  const identityRejected = rejection?.details?.reason === "assignment_identity_changed";
  const driverDetail = useDriverDetail(driverId, { enabled: featuresEnabled && driverId !== null });
  const outstanding = (assignments.data ?? []).find((a) => OUTSTANDING_STATUSES.has(a.status));
  const declineTargetChanged = declineDraft !== null && (declineDraft.id !== outstanding?.id ||
    declineDraft.version !== outstanding.version || outstanding.status !== "Proposed");
  const detail = driverDetail.data;
  const driverChanged = selection !== null && (driverDetail.isError ||
    detail?.enrollment_status !== "Active" || detail.enrollment_id !== selection.enrollmentId ||
    detail.enrollment_version !== selection.enrollmentVersion || detail.vehicle_truck_number !== selection.truck ||
    detail.driver_name !== driverName || !drivers?.some((candidate) => candidate.driver_id === selection.driverId));
  const readySelection = !featuresEnabled || (selection !== null && !driverChanged &&
    !identityRejected && !selectionLoading);

  function startDraft() {
    setSnapshot((previous) => previous ?? { driver: load.driver_name, truck: load.truck_assigned });
  }

  async function handleDriverSelect(value: string, reselect = false) {
    const request = ++selectionRequest.current;
    const match = drivers?.find((candidate) => optionValue(candidate) === value);
    startDraft();
    setSelection(null);
    setTruckEdit(null);
    setSelectionLoading(false);
    if (identityRejected) assignDriver.reset();
    if (!match) {
      setDriver({ id: null, name: "", truck: "" });
      return;
    }
    const id = match.driver_id ?? null;
    setDriver({ id, name: match.driver_name, truck: match.truck_number });
    if (!featuresEnabled || id === null) return;

    setSelectionLoading(true);
    try {
      const current = await queryClient.fetchQuery({ ...driverDetailQuery(id), staleTime: 0 });
      if (selectionRequest.current !== request) return;
      if (current.driver_id !== id || current.enrollment_status !== "Active" ||
          current.enrollment_id == null || current.enrollment_version == null || !current.vehicle_truck_number ||
          (!reselect && (current.vehicle_truck_number !== match.truck_number || current.driver_name !== match.driver_name))) return;
      setDriver({ id, name: current.driver_name, truck: current.vehicle_truck_number });
      setSelection({ driverId: id, enrollmentId: current.enrollment_id,
        enrollmentVersion: current.enrollment_version, truck: current.vehicle_truck_number });
    } catch {
      // The detail query exposes the error and the form remains blocked.
    } finally {
      if (selectionRequest.current === request) setSelectionLoading(false);
    }
  }

  function discardDraft() {
    selectionRequest.current += 1;
    setSnapshot(null);
    setDriver(null);
    setSelection(null);
    setSelectionLoading(false);
    setTruckEdit(null);
    setStart({ wallTime: "", iso: "" });
    setEnd({ wallTime: "", iso: "" });
    assignDriver.reset();
  }

  const truckIsBlank = !truck.trim();
  const windowMissing = featuresEnabled && (!start.iso || !end.iso);
  const windowInverted = Boolean(start.iso && end.iso && start.iso >= end.iso);
  const canSubmit = Boolean(driverName.trim()) && !truckIsBlank && !conflict &&
    !windowMissing && !windowInverted && !assignDriver.isPending && readySelection &&
    (!featuresEnabled || (!assignments.isLoading && !assignments.isError));

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    const expected = snapshot ?? { driver: load.driver_name, truck: load.truck_assigned };
    assignDriver.mutate(
      {
        driver: driverName.trim(),
        truck: truck.trim(),
        expected_driver: expected.driver,
        expected_truck: expected.truck,
        driver_id: driverId,
        planned_starts_at: featuresEnabled ? start.iso : null,
        planned_ends_at: featuresEnabled ? end.iso : null,
        ...(featuresEnabled && selection ? {
          expected_enrollment_id: selection.enrollmentId,
          expected_enrollment_version: selection.enrollmentVersion,
        } : {}),
      },
      { onSuccess: onClose },
    );
  }

  return (
    <div className="dispatch-dialog" aria-label={`Assign driver for load ${load.booking_number}`}>
      {featuresEnabled && !outstanding && (
        <AuthoritativeDriverStatus driverId={driverId} driverDetail={driverDetail} eligibilityEnforced={eligibilityEnforced} />
      )}

      {featuresEnabled && declineDraft && (declineTargetChanged || declineDraft.conflicted) && (
        <div role="alert" className="field-error">
          The decline target changed. Discard the reason before declining again.
          <p>{declineDraft.reason}</p>
          <button type="button" onClick={() => setDeclineDraft(null)}>Discard decline draft</button>
        </div>
      )}

      {featuresEnabled && outstanding ? (
        <OutstandingAssignmentPanel key={outstanding.id} load={load} assignment={outstanding}
          declineDraft={declineDraft} setDeclineDraft={setDeclineDraft}
          declineBlocked={declineTargetChanged || Boolean(declineDraft?.conflicted)}
          onChanged={() => assignments.refetch()} />
      ) : (
        <form onSubmit={handleSubmit} aria-label={`Propose driver for load ${load.booking_number}`}>
          <div className="field">
            <label htmlFor={`driver-${load.id}`}>Driver</label>
            {isLoadingDrivers && <p role="status">Loading drivers...</p>}
            {isDriversError && <p role="alert" className="field-error">Unable to load the active driver roster.</p>}
            {drivers && (
              <select
                id={`driver-${load.id}`}
                value={driverOption}
                onChange={(event) => void handleDriverSelect(event.target.value)}
                disabled={assignDriver.isPending || conflict}
              >
                <option value="">Select a driver...</option>
                {showLegacyCurrent && <option value="current">{driverName} ({truck || "no truck on file"})</option>}
                {drivers.filter((candidate) => !featuresEnabled ||
                  (candidate.driver_id != null && Number.isSafeInteger(candidate.driver_id) && candidate.driver_id > 0))
                  .map((driver) => (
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
              onChange={(event) => { startDraft(); setTruckEdit(event.target.value); }}
              readOnly={featuresEnabled}
              disabled={assignDriver.isPending || conflict}
            />
          </div>

          {featuresEnabled && driverId !== null && (
            <>
              {selectionLoading && <p role="status">Checking selected driver...</p>}
              {!selectionLoading && !readySelection && (
                <div role="alert" className="field-error">
                  The selected driver&apos;s enrollment or current vehicle is unavailable or changed.
                  <button type="button" onClick={() => void handleDriverSelect(String(driverId), true)}>
                    Reselect current driver
                  </button>
                </div>
              )}
              <p>Planned times use {DISPATCH_TIME_ZONE}.</p>
              <PlannedTimeField id={"window-start-" + load.id} label="Planned Start" value={start}
                disabled={assignDriver.isPending || conflict} onChange={(value) => { startDraft(); setStart(value); }} />
              <PlannedTimeField id={"window-end-" + load.id} label="Planned End" value={end}
                disabled={assignDriver.isPending || conflict} onChange={(value) => { startDraft(); setEnd(value); }} />
              {windowMissing && (!start.wallTime || !end.wallTime) && (
                <p role="alert" className="field-error">An explicit planned start and end time are required.</p>
              )}
              {windowInverted && (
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
              {rejection?.message}{" "}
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
              disabled={!canSubmit}
            >
              {assignDriver.isPending ? "Assigning..." : "Assign"}
            </button>
          </div>
        </form>
      )}

      {featuresEnabled && (
        <AssignmentHistory loadId={load.id} assignments={assignments.data} isLoading={assignments.isLoading} isError={assignments.isError} />
      )}

      {(!featuresEnabled || Boolean(outstanding)) && (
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
  declineDraft: DeclineDraft | null;
  setDeclineDraft: (draft: DeclineDraft | null) => void;
  declineBlocked: boolean;
  onChanged: () => void;
};

function OutstandingAssignmentPanel({
  load, assignment, declineDraft, setDeclineDraft, declineBlocked, onChanged,
}: OutstandingAssignmentPanelProps) {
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
            {formatPlannedTime(assignment.planned_starts_at)} &rarr;{" "}
            {formatPlannedTime(assignment.planned_ends_at)}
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
        {assignment.status === "Proposed" && !declineBlocked && (
          <>
            <input
              aria-label="Decline reason"
              placeholder="Reason for declining"
              value={declineDraft?.reason ?? ""}
              onChange={(event) => {
                setDeclineDraft({
                  id: declineDraft?.id ?? assignment.id,
                  version: declineDraft?.version ?? assignment.version,
                  reason: event.target.value,
                });
              }}
              disabled={active}
            />
            <button
              type="button"
              disabled={active || !declineDraft?.reason.trim()}
              onClick={() => {
                if (!declineDraft || declineDraft.id !== assignment.id ||
                    declineDraft.version !== assignment.version) return;
                decline.mutate(
                  { expected_version: declineDraft.version, decline_reason: declineDraft.reason.trim() },
                  {
                    onSuccess: () => { setDeclineDraft(null); onChanged(); },
                    onError: (error) => {
                      if (error instanceof ApiError && [409, 422].includes(error.status)) {
                        setDeclineDraft({ ...declineDraft, conflicted: true });
                        onChanged();
                      }
                    },
                  },
                );
              }}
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
  loadId: number;
  assignments: AssignmentRecord[] | undefined;
  isLoading: boolean;
  isError: boolean;
};

function AssignmentHistory({ loadId, assignments, isLoading, isError }: AssignmentHistoryProps) {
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
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {assignments.map((assignment) => (
            <tr key={assignment.id}>
              <td>
                {formatPlannedTime(assignment.planned_starts_at)} &rarr;{" "}
                {formatPlannedTime(assignment.planned_ends_at)}
              </td>
              <td><span className="status-badge">{assignment.status}</span></td>
              <td>{assignment.decline_reason ?? "-"}</td>
              <td>{assignment.status === "Completed" && <ReleaseAssignment loadId={loadId} assignment={assignment} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}


function ReleaseAssignment({ loadId, assignment }: { loadId: number; assignment: AssignmentRecord }) {
  const release = useReleaseAssignment(loadId, assignment.id);
  return (
    <>
      <button type="button" disabled={release.isPending}
        onClick={() => release.mutate({ expected_version: assignment.version })}>
        Release Assignment
      </button>
      {release.error && <p role="alert" className="field-error">
        {release.error instanceof ApiError ? release.error.message : "Unable to release assignment."}
      </p>}
    </>
  );
}

type PlannedTimeValue = { wallTime: string; iso: string };

function PlannedTimeField({ id, label, value, disabled, onChange }: {
  id: string;
  label: string;
  value: PlannedTimeValue;
  disabled: boolean;
  onChange: (value: PlannedTimeValue) => void;
}) {
  const choices = plannedTimeChoices(value.wallTime);
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="datetime-local" value={value.wallTime} disabled={disabled}
        onChange={(event) => {
          const wallTime = event.target.value;
          const options = plannedTimeChoices(wallTime);
          onChange({ wallTime, iso: options.length === 1 ? options[0].iso : "" });
        }} />
      {value.wallTime && choices.length === 0 && (
        <p role="alert" className="field-error">This local time does not exist in {DISPATCH_TIME_ZONE}.</p>
      )}
      {choices.length > 1 && (
        <>
          <label htmlFor={id + "-offset"}>{label} occurrence</label>
          <select id={id + "-offset"} value={value.iso} disabled={disabled}
            onChange={(event) => onChange({ ...value, iso: event.target.value })}>
            <option value="">Choose occurrence...</option>
            {choices.map(({ iso, offset }, index) => (
              <option key={iso} value={iso}>{index === 0 ? "First" : "Second"} ({offset})</option>
            ))}
          </select>
        </>
      )}
    </div>
  );
}
