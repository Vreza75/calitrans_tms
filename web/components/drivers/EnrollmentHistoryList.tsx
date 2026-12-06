"use client";

import { useEnrollmentHistory } from "@/lib/api/useDriverWorkspace";

type Props = {
  driverId: number;
  onViewVehicles?: (enrollmentId: number) => void;
};

export function EnrollmentHistoryList({ driverId, onViewVehicles }: Props) {
  const { data, isLoading, isError, error } = useEnrollmentHistory(driverId);

  if (isLoading) return <p role="status">Loading enrollment history...</p>;
  if (isError) {
    return (
      <p role="alert" className="field-error">
        Unable to load enrollment history. {error instanceof Error ? error.message : ""}
      </p>
    );
  }
  if (!data || data.length === 0) return <p>No enrollment history.</p>;

  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Status</th>
            <th>Availability</th>
            <th>Started</th>
            <th>Ended</th>
            {onViewVehicles && <th>Vehicles</th>}
          </tr>
        </thead>
        <tbody>
          {data.map((enrollment) => (
            <tr key={enrollment.id}>
              <td>{enrollment.driver_number}</td>
              <td>
                <span className="status-badge">{enrollment.status}</span>
              </td>
              <td>{enrollment.availability}</td>
              <td>{enrollment.started_at_unknown ? "Unknown" : enrollment.started_at ?? "-"}</td>
              <td>{enrollment.ended_at_unknown ? "Unknown" : enrollment.ended_at ?? "-"}</td>
              {onViewVehicles && (
                <td><button type="button" onClick={() => onViewVehicles(enrollment.id)}>
                  View vehicles for driver #{enrollment.driver_number}
                </button></td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
