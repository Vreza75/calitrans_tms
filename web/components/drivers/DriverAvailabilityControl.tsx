"use client";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useSetAvailability } from "@/lib/api/useDriverWorkspace";
import type { DriverRosterEntry } from "@/lib/api/types";

const DRIVER_OPERATIONAL_EDIT_PERMISSION = "driver:operational_edit";

type Props = {
  driver: DriverRosterEntry;
};

// application/enrollments/commands.py::set_driver_availability only
// accepts the enrollment's *current* version at click time - no typed
// editing session to pin a version against, so (unlike the contact/
// profile forms) there is nothing to snapshot in a ref; the version
// read at click time is whatever the live `driver` prop currently
// shows, which a 409 (someone else changed it first) corrects via the
// mutation's own onError invalidation refetching this same prop.
export function DriverAvailabilityControl({ driver }: Props) {
  const { hasPermission } = useAuth();
  const setAvailability = useSetAvailability(driver.enrollment_id ?? 0);

  if (!hasPermission(DRIVER_OPERATIONAL_EDIT_PERMISSION)) return null;
  if (driver.enrollment_id === null || driver.enrollment_status !== "Active") return null;

  function handleSetAvailability(availability: "Active" | "Inactive") {
    if (setAvailability.isPending || driver.enrollment_version === null) return;
    setAvailability.mutate({ expected_version: driver.enrollment_version, availability });
  }

  return (
    <div className="dispatch-dialog__actions">
      <button
        type="button"
        disabled={setAvailability.isPending || driver.availability === "Active"}
        onClick={() => handleSetAvailability("Active")}
      >
        Set Active
      </button>
      <button
        type="button"
        disabled={setAvailability.isPending || driver.availability === "Inactive"}
        onClick={() => handleSetAvailability("Inactive")}
      >
        Set Inactive
      </button>

      {setAvailability.isError && (
        <p role="alert" className="field-error">
          {setAvailability.error instanceof ApiError && setAvailability.error.status === 409
            ? "This driver's availability was changed by someone else - the refreshed value is now shown above."
            : setAvailability.error instanceof ApiError
              ? setAvailability.error.message
              : "Unable to change availability."}
        </p>
      )}
    </div>
  );
}
