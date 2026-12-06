// Phase 10D-5A: pure label/class mapping over the server-computed
// eligibility_summary string (api/routers/drivers.py::_eligibility_summary
// - "eligible" | "unconfigured" | "restricted" | "ineligible" |
// "ineligible:<code>"). The decision itself is computed server-side by
// application/compliance/queries.py::get_dispatch_eligibility - this
// component never re-derives it.
type Props = {
  eligibilitySummary: string;
};

export function EligibilityBadge({ eligibilitySummary }: Props) {
  if (eligibilitySummary === "eligible") {
    return <span className="status-badge status-badge--eligible">Eligible</span>;
  }
  if (eligibilitySummary === "unconfigured") {
    return <span className="status-badge status-badge--unconfigured">Not Configured</span>;
  }
  if (eligibilitySummary === "restricted") {
    return <span className="status-badge status-badge--restricted">Restricted</span>;
  }
  const [, code] = eligibilitySummary.split(":");
  return (
    <span className="status-badge status-badge--ineligible">Ineligible{code ? ` (${code})` : ""}</span>
  );
}
