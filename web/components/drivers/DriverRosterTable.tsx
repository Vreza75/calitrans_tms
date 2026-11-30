import Link from "next/link";

import { EligibilityBadge } from "@/components/drivers/EligibilityBadge";
import type { DriverRosterEntry, DriverSensitive } from "@/lib/api/types";

// DriverSensitiveOut is a strict superset of DriverOperationalOut (see
// api/schemas/drivers.py) - presence of a sensitive-only field is
// sufficient to distinguish the two shapes without re-deriving the
// server's own role check.
function isSensitive(driver: DriverRosterEntry): driver is DriverSensitive {
  return "vehicle_vin" in driver;
}

type Props = {
  drivers: DriverRosterEntry[];
};

export function DriverRosterTable({ drivers }: Props) {
  const anySensitive = drivers.some(isSensitive);

  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Driver</th>
            <th>#</th>
            <th>Enrollment</th>
            <th>Availability</th>
            <th>Truck</th>
            {anySensitive && <th>VIN</th>}
            {anySensitive && <th>License Plate</th>}
            <th>Eligibility</th>
          </tr>
        </thead>
        <tbody>
          {drivers.map((driver) => (
            <tr key={driver.driver_id}>
              <td>
                <Link href={`/app/drivers/${driver.driver_id}`}>{driver.driver_name}</Link>
              </td>
              <td>{driver.driver_number ?? "-"}</td>
              <td>{driver.enrollment_status ?? "-"}</td>
              <td>{driver.availability ?? "-"}</td>
              <td>{driver.vehicle_truck_number ?? "-"}</td>
              {anySensitive && <td>{isSensitive(driver) ? driver.vehicle_vin ?? "-" : "-"}</td>}
              {anySensitive && <td>{isSensitive(driver) ? driver.vehicle_license_plate ?? "-" : "-"}</td>}
              <td>
                <EligibilityBadge eligibilitySummary={driver.eligibility_summary} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
