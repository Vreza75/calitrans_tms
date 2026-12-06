"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useCreateDriver } from "@/lib/api/useDriverWorkspace";

const MASTER_DATA_EDIT_PERMISSION = "master_data:edit";

type Props = {
  onCreated: (driverId: number) => void;
};

// Phase 10D-5B: application/drivers/commands.py::create_driver is
// atomic with the driver's first enrollment (plan Sec2.1/2.2) - a
// driver can never exist with no enrollment, so this form always
// collects a start date (or the explicit "unknown" flag, never
// invented). Vehicle fields are deliberately not collected here - a
// truck can be added any time afterward via the Vehicle tab's
// replace-truck action, which already covers the full field set; this
// form stays focused on the driver/enrollment creation it's actually
// atomic with.
export function DriverCreateForm({ onCreated }: Props) {
  const { hasPermission } = useAuth();
  const createDriver = useCreateDriver();
  const [driverName, setDriverName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [startedAt, setStartedAt] = useState("");
  const [startedAtUnknown, setStartedAtUnknown] = useState(false);
  const [truckNumber, setTruckNumber] = useState("");

  if (!hasPermission(MASTER_DATA_EDIT_PERMISSION)) return null;

  const canSubmit = driverName.trim().length > 0 && (startedAt.length > 0 || startedAtUnknown);

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit || createDriver.isPending) return;
    createDriver.mutate(
      {
        driver_name: driverName.trim(),
        phone,
        email,
        enrollment_started_at: startedAtUnknown ? null : startedAt,
        enrollment_started_at_unknown: startedAtUnknown,
        truck_number: truckNumber.trim() || null,
      },
      { onSuccess: (result) => onCreated(result.driver_id) },
    );
  }

  return (
    <form onSubmit={handleSubmit} aria-label="Create driver">
      <div className="field">
        <label htmlFor="create-driver-name">Driver Name</label>
        <input
          id="create-driver-name"
          value={driverName}
          onChange={(event) => setDriverName(event.target.value)}
          disabled={createDriver.isPending}
          required
        />
      </div>

      <div className="field">
        <label htmlFor="create-driver-phone">Phone</label>
        <input
          id="create-driver-phone"
          value={phone}
          onChange={(event) => setPhone(event.target.value)}
          disabled={createDriver.isPending}
        />
      </div>

      <div className="field">
        <label htmlFor="create-driver-email">Email</label>
        <input
          id="create-driver-email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          disabled={createDriver.isPending}
        />
      </div>

      <div className="field">
        <label htmlFor="create-driver-started-at">Enrollment Start Date</label>
        <input
          id="create-driver-started-at"
          type="date"
          value={startedAt}
          onChange={(event) => setStartedAt(event.target.value)}
          disabled={createDriver.isPending || startedAtUnknown}
        />
      </div>

      <div className="field">
        <label htmlFor="create-driver-started-at-unknown">
          <input
            id="create-driver-started-at-unknown"
            type="checkbox"
            checked={startedAtUnknown}
            onChange={(event) => setStartedAtUnknown(event.target.checked)}
            disabled={createDriver.isPending}
          />{" "}
          Start date unknown
        </label>
      </div>

      <div className="field">
        <label htmlFor="create-driver-truck-number">Truck Number (optional)</label>
        <input
          id="create-driver-truck-number"
          value={truckNumber}
          onChange={(event) => setTruckNumber(event.target.value)}
          disabled={createDriver.isPending}
        />
      </div>

      {createDriver.isError && (
        <p role="alert" className="field-error">
          {createDriver.error instanceof ApiError ? createDriver.error.message : "Unable to create this driver."}
        </p>
      )}

      <button type="submit" disabled={!canSubmit || createDriver.isPending}>
        {createDriver.isPending ? "Creating..." : "Create Driver"}
      </button>
    </form>
  );
}
