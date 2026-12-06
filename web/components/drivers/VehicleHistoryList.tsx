"use client";

import { useAuth } from "@/lib/auth/AuthContext";
import { useVehicleHistory } from "@/lib/api/useDriverWorkspace";

const DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION = "driver_compliance:view_sensitive";

type Props = {
  enrollmentId: number | null;
};

// Gated the same as the server endpoint (api/routers/enrollments.py::
// list_vehicle_history_endpoint) - cosmetic only, the real boundary is
// require_permission server-side.
export function VehicleHistoryList({ enrollmentId }: Props) {
  const { hasPermission } = useAuth();
  const canView = hasPermission(DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION);
  const { data, isLoading, isError, error } = useVehicleHistory(canView ? enrollmentId : null);

  if (!canView) return null;
  if (isLoading) return <p role="status">Loading vehicle history...</p>;
  if (isError) {
    return (
      <p role="alert" className="field-error">
        Unable to load vehicle history. {error instanceof Error ? error.message : ""}
      </p>
    );
  }
  if (!data || data.length === 0) return <p>No vehicle history.</p>;

  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Truck</th>
            <th>VIN</th>
            <th>License Plate</th>
            <th>Suitability</th>
            <th>Ended</th>
          </tr>
        </thead>
        <tbody>
          {data.map((vehicle) => (
            <tr key={vehicle.id}>
              <td>{vehicle.truck_number ?? "-"}</td>
              <td>{vehicle.vin ?? "-"}</td>
              <td>{vehicle.license_plate ?? "-"}</td>
              <td>
                <span className="status-badge">{vehicle.suitability_status}</span>
              </td>
              <td>{vehicle.ended_at_unknown ? "Unknown" : vehicle.ended_at ?? "Current"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
