"use client";

import { useState } from "react";

import { useAuth } from "@/lib/auth/AuthContext";
import { ApiError } from "@/lib/api/client";
import { useDriverCompliance, useItemTypes, useUpsertComplianceItem, useVerifyComplianceItem } from "@/lib/api/useCompliance";
import type { ComplianceItem, ComplianceItemDetail, ComplianceItemType } from "@/lib/api/types";

const DRIVER_COMPLIANCE_VIEW_SUMMARY_PERMISSION = "driver_compliance:view_summary";
const DRIVER_COMPLIANCE_VERIFY_PERMISSION = "driver_compliance:verify";

type Props = {
  driverId: number;
};

function isDetail(item: ComplianceItem | null): item is ComplianceItemDetail {
  return item !== null && "identifier" in item;
}

const EMPTY_RECORD_FORM = { identifier: "", issued_on: "", expires_on: "" };

// Compliance overview: one row per configured item_type
// (compliance_item_types is data-driven per plan Sec2.3 - never
// hardcoded here), cross-referenced against the driver's current
// records (GET /drivers/{id}/compliance) so a mandatory item_type with
// zero rows ever created still shows as "No record" instead of
// silently disappearing from the list. The eligible/status decision
// always comes from the server (ComplianceItemSummaryOut.eligible /
// ComplianceItemDetailOut.status) - this component never recomputes
// dispatch eligibility itself (that stays get_dispatch_eligibility's job).
export function CompliancePanel({ driverId }: Props) {
  const { hasPermission } = useAuth();
  const canViewSummary = hasPermission(DRIVER_COMPLIANCE_VIEW_SUMMARY_PERMISSION);
  const canManage = hasPermission(DRIVER_COMPLIANCE_VERIFY_PERMISSION);

  const itemTypes = useItemTypes({ enabled: canViewSummary });
  const items = useDriverCompliance(driverId, { enabled: canViewSummary });

  if (!canViewSummary) {
    return (
      <p role="alert" className="field-error">
        You do not have permission to view compliance information for this driver.
      </p>
    );
  }

  if (itemTypes.isLoading || items.isLoading) return <p role="status">Loading compliance records...</p>;
  if (itemTypes.isError || items.isError) {
    return (
      <p role="alert" className="field-error">
        Unable to load compliance records.
      </p>
    );
  }
  if (!itemTypes.data || itemTypes.data.length === 0) return <p>No compliance item types configured.</p>;

  const byType = new Map((items.data ?? []).map((item) => [item.item_type, item]));

  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th>Item</th>
            <th>Mandatory</th>
            <th>Status</th>
            {canManage && <th>Actions</th>}
          </tr>
        </thead>
        <tbody>
          {itemTypes.data.map((itemType) => (
            <ComplianceItemRow
              key={itemType.item_type}
              driverId={driverId}
              itemType={itemType}
              item={byType.get(itemType.item_type) ?? null}
              canManage={canManage}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

type RowProps = {
  driverId: number;
  itemType: ComplianceItemType;
  item: ComplianceItem | null;
  canManage: boolean;
};

// Verify/reject reads expected_version directly from the latest query
// data at click time rather than pinning a snapshot - there is no
// multi-field draft here to protect from a background refresh (unlike
// EnrollmentPanel/VehiclePanel's edit forms), so there is nothing that
// can go stale between render and click.
function ComplianceItemRow({ driverId, itemType, item, canManage }: RowProps) {
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_RECORD_FORM);
  const upsert = useUpsertComplianceItem(driverId);
  const detailItem = isDetail(item) ? item : null;
  const verify = useVerifyComplianceItem(detailItem?.id ?? 0);

  function openForm() {
    setForm(EMPTY_RECORD_FORM);
    upsert.reset();
    setFormOpen(true);
  }

  function closeForm() {
    setFormOpen(false);
    setForm(EMPTY_RECORD_FORM);
    upsert.reset();
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (upsert.isPending) return;
    upsert.mutate(
      {
        item_type: itemType.item_type,
        identifier: form.identifier || null,
        issued_on: form.issued_on || null,
        expires_on: form.expires_on || null,
      },
      { onSuccess: closeForm },
    );
  }

  function handleVerify(decision: "Verified" | "Rejected") {
    if (!detailItem || verify.isPending) return;
    verify.mutate({ expected_version: detailItem.version, decision });
  }

  const statusLabel = !item ? "No record" : isDetail(item) ? item.status : item.eligible ? "Eligible" : "Not eligible";

  return (
    <>
      <tr>
        <td>{itemType.display_name}</td>
        <td>{itemType.is_mandatory_for_dispatch ? "Yes" : "No"}</td>
        <td>
          <span className="status-badge">{statusLabel}</span>
          {detailItem && (
            <span>
              {" "}
              ({detailItem.identifier ?? "no identifier"}, expires {detailItem.expires_on ?? "unknown"})
            </span>
          )}
        </td>
        {canManage && (
          <td>
            {detailItem && detailItem.status === "Pending Verification" && (
              <>
                <button type="button" onClick={() => handleVerify("Verified")} disabled={verify.isPending}>
                  Verify
                </button>{" "}
                <button type="button" onClick={() => handleVerify("Rejected")} disabled={verify.isPending}>
                  Reject
                </button>{" "}
              </>
            )}
            <button type="button" onClick={formOpen ? closeForm : openForm} disabled={verify.isPending}>
              {item ? "Renew" : "Add Record"}
            </button>
          </td>
        )}
      </tr>
      {verify.isError && (
        <tr>
          <td colSpan={4}>
            <p role="alert" className="field-error">
              {verify.error instanceof ApiError && verify.error.status === 409
                ? "This record was changed by someone else. The latest version is now shown above - try again."
                : verify.error instanceof ApiError
                  ? verify.error.message
                  : "Unable to record this decision."}
            </p>
          </td>
        </tr>
      )}
      {formOpen && canManage && (
        <tr>
          <td colSpan={4}>
            <form onSubmit={handleSubmit} aria-label={`${item ? "Renew" : "Add"} ${itemType.display_name} record`}>
              <div className="field">
                <label htmlFor={`compliance-identifier-${itemType.item_type}`}>Identifier</label>
                <input
                  id={`compliance-identifier-${itemType.item_type}`}
                  value={form.identifier}
                  onChange={(event) => setForm((prev) => ({ ...prev, identifier: event.target.value }))}
                  disabled={upsert.isPending}
                />
              </div>
              <div className="field">
                <label htmlFor={`compliance-issued-${itemType.item_type}`}>Issued On</label>
                <input
                  id={`compliance-issued-${itemType.item_type}`}
                  type="date"
                  value={form.issued_on}
                  onChange={(event) => setForm((prev) => ({ ...prev, issued_on: event.target.value }))}
                  disabled={upsert.isPending}
                />
              </div>
              <div className="field">
                <label htmlFor={`compliance-expires-${itemType.item_type}`}>Expires On</label>
                <input
                  id={`compliance-expires-${itemType.item_type}`}
                  type="date"
                  value={form.expires_on}
                  onChange={(event) => setForm((prev) => ({ ...prev, expires_on: event.target.value }))}
                  disabled={upsert.isPending}
                />
              </div>

              {upsert.isError && (
                <p role="alert" className="field-error">
                  {upsert.error instanceof ApiError
                    ? upsert.error.status === 409
                      ? "A current record for this item already exists or was just created - refresh and try again."
                      : upsert.error.message
                    : "Unable to save this record."}
                </p>
              )}

              <button type="button" onClick={closeForm} disabled={upsert.isPending}>
                Cancel
              </button>{" "}
              <button type="submit" disabled={upsert.isPending}>
                {upsert.isPending ? "Saving..." : item ? "Submit Renewal" : "Add Record"}
              </button>
            </form>
          </td>
        </tr>
      )}
    </>
  );
}
