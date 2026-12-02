"use client";

import { useAuth } from "@/lib/auth/AuthContext";
import { useComplianceHistory } from "@/lib/api/useCompliance";
import type { ComplianceItem, ComplianceItemDetail } from "@/lib/api/types";

const DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION = "driver_compliance:view_sensitive";

type Props = {
  driverId: number;
};

function isDetail(item: ComplianceItem): item is ComplianceItemDetail {
  return "identifier" in item;
}

// Full renewal history (current + superseded cycles, GET /drivers/{id}/
// compliance/history) - dates and identifiers, so sensitive-tier only
// (api/routers/compliance.py gates this endpoint at
// DRIVER_COMPLIANCE_VIEW_SENSITIVE, so every row received here is
// already guaranteed to be the detail shape; the type guard documents
// that contract rather than defending against a shape this component
// should never actually receive).
export function ComplianceHistoryList({ driverId }: Props) {
  const { hasPermission } = useAuth();
  const canView = hasPermission(DRIVER_COMPLIANCE_VIEW_SENSITIVE_PERMISSION);
  const { data, isLoading, isError, error } = useComplianceHistory(canView ? driverId : null);

  if (!canView) return null;
  if (isLoading) return <p role="status">Loading compliance history...</p>;
  if (isError) {
    return (
      <p role="alert" className="field-error">
        Unable to load compliance history. {error instanceof Error ? error.message : ""}
      </p>
    );
  }
  if (!data || data.length === 0) return <p>No compliance history.</p>;

  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Type</th>
            <th>Identifier</th>
            <th>Issued</th>
            <th>Expires</th>
            <th>Recorded Decision</th>
            <th>Current</th>
          </tr>
        </thead>
        <tbody>
          {data.filter(isDetail).map((item) => (
            <tr key={item.id}>
              <td>{item.item_type}</td>
              <td>{item.identifier ?? "-"}</td>
              <td>{item.issued_on ?? "-"}</td>
              <td>{item.expires_on ?? "-"}</td>
              <td>
                <span className="status-badge">{item.status}</span>
              </td>
              <td>{item.is_current ? "Yes" : "No"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
