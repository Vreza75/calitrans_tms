"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useReplaceTruck, useVehicleHistory } from "@/lib/api/useDriverWorkspace";
import { useVerifySuitability } from "@/lib/api/useCompliance";
import type { DriverRosterEntry, DriverSensitive } from "@/lib/api/types";

const DRIVER_ENROLLMENT_MANAGE_PERMISSION = "driver_enrollment:manage";
const DRIVER_COMPLIANCE_VERIFY_PERMISSION = "driver_compliance:verify";
const DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION = "driver_compliance:view_sensitive";

type Props = {
  driver: DriverRosterEntry;
};

function isSensitive(driver: DriverRosterEntry): driver is DriverSensitive {
  return "vehicle_vin" in driver;
}

const EMPTY_FORM = {
  truck_number: "", vin: "", license_plate: "", truck_year: "", truck_make: "",
  truck_weight: "", truck_value: "", registration_number: "", registration_expires_on: "",
  last_inspection_on: "", inspection_result: "",
};

// application/enrollments/commands.py::replace_truck ends the current
// vehicle-history row (if any) and starts a new one, Pending
// Verification by default - this form never lets a caller set
// suitability_status directly (no field for it), matching the command's
// own contract that a replacement truck is never presumed suitable.
export function VehiclePanel({ driver }: Props) {
  const { hasPermission } = useAuth();
  const [draft, setDraft] = useState<{ enrollmentId: number; version: number } | null>(null);
  const replaceTruck = useReplaceTruck(draft?.enrollmentId ?? driver.enrollment_id ?? 0);
  const [form, setForm] = useState(EMPTY_FORM);

  const canVerifySuitability = hasPermission(DRIVER_COMPLIANCE_VERIFY_PERMISSION);
  const canViewSensitive = hasPermission(DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION);
  const vehicleHistory = useVehicleHistory(canViewSensitive ? driver.enrollment_id : null);
  // Current record = the one row with no end date, same condition
  // application/enrollments/queries.py::get_current_vehicle uses - read
  // directly from the latest query data at click time (no stored
  // snapshot) since there is no multi-field draft here to protect from
  // a background refresh, the same reasoning useVerifyComplianceItem's
  // callers use.
  const currentVehicle = vehicleHistory.data?.find((v) => v.ended_at === null && !v.ended_at_unknown) ?? null;
  const verifySuitability = useVerifySuitability(currentVehicle?.id ?? 0);

  function handleVerifySuitability(decision: "Verified" | "Rejected") {
    if (!currentVehicle || verifySuitability.isPending) return;
    verifySuitability.mutate({ expected_version: currentVehicle.version, decision });
  }

  const canManage = hasPermission(DRIVER_ENROLLMENT_MANAGE_PERMISSION);
  const canReplace =
    canManage &&
    driver.enrollment_id !== null &&
    driver.enrollment_status === "Active" &&
    driver.enrollment_version !== null;
  const targetChanged = draft !== null && (!canReplace || draft.enrollmentId !== driver.enrollment_id);
  const conflict = replaceTruck.error instanceof ApiError && replaceTruck.error.status === 409;
  const editingDisabled = replaceTruck.isPending || targetChanged || conflict;

  function discardDraft() {
    setForm(EMPTY_FORM);
    setDraft(null);
    replaceTruck.reset();
  }

  function set<K extends keyof typeof EMPTY_FORM>(key: K, value: string) {
    const { enrollment_id, enrollment_version } = driver;
    if (!canReplace || enrollment_id === null || enrollment_version === null || targetChanged || conflict) return;
    setDraft((current) => current ?? { enrollmentId: enrollment_id, version: enrollment_version });
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!draft || targetChanged || conflict || replaceTruck.isPending) return;
    replaceTruck.mutate(
      {
        expected_enrollment_version: draft.version,
        truck_number: form.truck_number || null,
        vin: form.vin || null,
        license_plate: form.license_plate || null,
        truck_year: form.truck_year ? Number(form.truck_year) : null,
        truck_make: form.truck_make || null,
        truck_weight: form.truck_weight ? Number(form.truck_weight) : null,
        truck_value: form.truck_value ? Number(form.truck_value) : null,
        registration_number: form.registration_number || null,
        registration_expires_on: form.registration_expires_on || null,
        last_inspection_on: form.last_inspection_on || null,
        inspection_result: form.inspection_result || null,
      },
      { onSuccess: discardDraft },
    );
  }

  return (
    <div>
      <h3>Current Vehicle</h3>
      <dl className="detail-grid">
        <div className="detail-grid__row">
          <dt>Truck Number</dt>
          <dd>{driver.vehicle_truck_number ?? "-"}</dd>
        </div>
        {isSensitive(driver) && (
          <>
            <div className="detail-grid__row">
              <dt>VIN</dt>
              <dd>{driver.vehicle_vin ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>License Plate</dt>
              <dd>{driver.vehicle_license_plate ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Year / Make</dt>
              <dd>
                {driver.vehicle_truck_year ?? "-"} {driver.vehicle_truck_make ?? ""}
              </dd>
            </div>
            <div className="detail-grid__row">
              <dt>Registration Expires</dt>
              <dd>{driver.vehicle_registration_expires_on ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Last Inspection</dt>
              <dd>
                {driver.vehicle_last_inspection_on ?? "-"} ({driver.vehicle_inspection_result ?? "-"})
              </dd>
            </div>
            <div className="detail-grid__row">
              <dt>Suitability</dt>
              <dd>{driver.vehicle_suitability_status ?? "-"}</dd>
            </div>
          </>
        )}
      </dl>

      {canVerifySuitability && driver.enrollment_status === "Active" && currentVehicle && (
        <div>
          {currentVehicle.suitability_status === "Pending Verification" && (
            <p>This replacement truck has not been verified suitable for dispatch.</p>
          )}
          <button type="button" onClick={() => handleVerifySuitability("Verified")} disabled={verifySuitability.isPending}>
            {currentVehicle.suitability_status === "Pending Verification" ? "Verify Suitable" : "Reverify Suitability"}
          </button>{" "}
          <button type="button" onClick={() => handleVerifySuitability("Rejected")} disabled={verifySuitability.isPending || currentVehicle.suitability_status === "Rejected"}>
            Reject
          </button>
          {verifySuitability.isError && (
            <p role="alert" className="field-error">
              {verifySuitability.error instanceof ApiError && verifySuitability.error.status === 409
                ? "This vehicle record was changed by someone else. The latest version is now shown above - try again."
                : verifySuitability.error instanceof ApiError
                  ? verifySuitability.error.message
                  : "Unable to record this decision."}
            </p>
          )}
        </div>
      )}

      {canManage && (canReplace || draft) && (
        <form onSubmit={handleSubmit} aria-label="Replace truck">
          <h3>Replace Truck</h3>
          <div className="field">
            <label htmlFor={`replace-truck-number-${driver.driver_id}`}>Truck Number</label>
            <input
              id={`replace-truck-number-${driver.driver_id}`}
              value={form.truck_number}
              onChange={(event) => set("truck_number", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-vin-${driver.driver_id}`}>VIN</label>
            <input
              id={`replace-truck-vin-${driver.driver_id}`}
              value={form.vin}
              onChange={(event) => set("vin", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-plate-${driver.driver_id}`}>License Plate</label>
            <input
              id={`replace-truck-plate-${driver.driver_id}`}
              value={form.license_plate}
              onChange={(event) => set("license_plate", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-year-${driver.driver_id}`}>Year</label>
            <input
              id={`replace-truck-year-${driver.driver_id}`}
              type="number"
              value={form.truck_year}
              onChange={(event) => set("truck_year", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-make-${driver.driver_id}`}>Make</label>
            <input
              id={`replace-truck-make-${driver.driver_id}`}
              value={form.truck_make}
              onChange={(event) => set("truck_make", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-registration-${driver.driver_id}`}>Registration Number</label>
            <input
              id={`replace-truck-registration-${driver.driver_id}`}
              value={form.registration_number}
              onChange={(event) => set("registration_number", event.target.value)}
              disabled={editingDisabled}
            />
          </div>
          <div className="field">
            <label htmlFor={`replace-truck-registration-expires-${driver.driver_id}`}>Registration Expires</label>
            <input
              id={`replace-truck-registration-expires-${driver.driver_id}`}
              type="date"
              value={form.registration_expires_on}
              onChange={(event) => set("registration_expires_on", event.target.value)}
              disabled={editingDisabled}
            />
          </div>

          {targetChanged && <p role="alert">The active enrollment changed. Discard this truck draft before editing again.</p>}
          {replaceTruck.isError && !targetChanged && (
            <p role="alert" className="field-error">
              {replaceTruck.error instanceof ApiError && replaceTruck.error.status === 409
                ? "This enrollment was changed by someone else. Discard this truck draft and review the current vehicle before editing again."
                : replaceTruck.error instanceof ApiError
                  ? replaceTruck.error.message
                  : "Unable to replace this truck."}
            </p>
          )}

          {draft && <button type="button" onClick={discardDraft} disabled={replaceTruck.isPending}>Discard truck draft</button>}
          <button type="submit" disabled={!draft || editingDisabled}>
            {replaceTruck.isPending ? "Saving..." : "Replace Truck"}
          </button>
        </form>
      )}
    </div>
  );
}
