"use client";

import { useAuth } from "@/lib/auth/AuthContext";
import { useDriverEligibility } from "@/lib/api/useCompliance";

const DRIVER_COMPLIANCE_VIEW_SUMMARY_PERMISSION = "driver_compliance:view_summary";

type Props = {
  driverId: number;
};

const DECISION_LABEL: Record<string, string> = {
  ELIGIBLE: "Eligible for dispatch",
  INELIGIBLE: "Ineligible for dispatch",
  UNCONFIGURED: "Not yet configured",
};

// Server-authoritative eligibility decision and its blocking reasons
// (application/compliance/queries.py::get_dispatch_eligibility via
// GET /drivers/{id}/eligibility) - category codes only, no dates or
// identifiers, so this is safe at the view_summary tier (plan Sec2.8)
// and visible to dispatcher, not only manager/admin. This component
// never recomputes the decision - it only renders what the server sent.
export function EligibilityDetail({ driverId }: Props) {
  const { hasPermission } = useAuth();
  const canView = hasPermission(DRIVER_COMPLIANCE_VIEW_SUMMARY_PERMISSION);
  const { data, isLoading, isError, error } = useDriverEligibility(canView ? driverId : null);

  if (!canView) return null;
  if (isLoading) return <p role="status">Loading eligibility...</p>;
  if (isError) {
    return (
      <p role="alert" className="field-error">
        Unable to load eligibility. {error instanceof Error ? error.message : ""}
      </p>
    );
  }
  if (!data) return null;

  return (
    <div>
      <h3>Dispatch Eligibility</h3>
      <p>{DECISION_LABEL[data.decision] ?? data.decision}</p>
      {data.blocking_reasons.length > 0 && (
        <ul>
          {data.blocking_reasons.map((reason, index) => (
            <li key={`${reason.code}-${reason.item_type ?? index}`}>
              {reason.item_type ? `${reason.item_type}: ${reason.code}` : reason.code}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
