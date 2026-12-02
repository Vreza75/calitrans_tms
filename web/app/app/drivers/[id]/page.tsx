"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { ConnectionIndicator } from "@/components/ConnectionIndicator";
import { ComplianceAlertsList } from "@/components/drivers/ComplianceAlertsList";
import { ComplianceHistoryList } from "@/components/drivers/ComplianceHistoryList";
import { CompliancePanel } from "@/components/drivers/CompliancePanel";
import { DriverAvailabilityControl } from "@/components/drivers/DriverAvailabilityControl";
import { DriverContactForm } from "@/components/drivers/DriverContactForm";
import { DriverProfileForm } from "@/components/drivers/DriverProfileForm";
import { EligibilityBadge } from "@/components/drivers/EligibilityBadge";
import { EligibilityDetail } from "@/components/drivers/EligibilityDetail";
import { EnrollmentHistoryList } from "@/components/drivers/EnrollmentHistoryList";
import { EnrollmentPanel } from "@/components/drivers/EnrollmentPanel";
import { VehicleHistoryList } from "@/components/drivers/VehicleHistoryList";
import { VehiclePanel } from "@/components/drivers/VehiclePanel";
import { useAuth } from "@/lib/auth/AuthContext";
import { useDriverDetail } from "@/lib/api/useDrivers";
import { useRealtimeChannels } from "@/lib/realtime/useRealtimeChannels";
import type { DriverRosterEntry, DriverSensitive } from "@/lib/api/types";

const DRIVER_OPERATIONAL_VIEW_PERMISSION = "driver:operational_view";

function isSensitive(driver: DriverRosterEntry): driver is DriverSensitive {
  return "vehicle_vin" in driver;
}

const TABS = ["Profile", "Enrollment", "Vehicle", "Compliance"] as const;
type Tab = (typeof TABS)[number];

// Phase 10D-5B: driver detail workspace. GET /api/v1/drivers/{id} already
// performs the role-based projection (api/routers/drivers.py::_project) -
// this page renders whichever shape it gets, never re-deriving the
// permission check that produced it.
export default function DriverDetailPage() {
  const params = useParams<{ id: string }>();
  const parsedId = Number(params.id);
  const driverId = /^[1-9]\d*$/.test(params.id) && Number.isSafeInteger(parsedId) ? parsedId : null;
  const [activeTab, setActiveTab] = useState<Tab>("Profile");
  const [vehicleHistory, setVehicleHistory] = useState<{ driverId: number; enrollmentId: number } | null>(null);
  const { currentUser, hasPermission } = useAuth();

  const isVisible = Boolean(currentUser?.owner_operator_workspace_visible);
  const canView = hasPermission(DRIVER_OPERATIONAL_VIEW_PERMISSION);
  const canViewVehicleHistory = hasPermission("driver_compliance:view_sensitive");
  const canLoad = isVisible && canView && driverId !== null;
  const connectionState = useRealtimeChannels(canLoad ? ["drivers", "enrollments"] : []);
  const { data, isLoading, isError, error, isFetching } = useDriverDetail(
    driverId, { enabled: canLoad },
  );

  if (!isVisible) {
    return (
      <section>
        <div className="page-header">
          <h1>Driver</h1>
        </div>
        <p>The owner-operator workspace is not yet enabled for this environment.</p>
      </section>
    );
  }

  if (!canView) {
    return (
      <section>
        <div className="page-header">
          <h1>Driver</h1>
        </div>
        <p role="alert" className="field-error">
          You do not have permission to view this driver.
        </p>
      </section>
    );
  }

  if (driverId === null) {
    return (
      <section>
        <Link href="/app/drivers">&larr; Back to Drivers</Link>
        <h1>Driver</h1>
        <p role="alert" className="field-error">Invalid driver ID.</p>
      </section>
    );
  }

  const selectedEnrollmentId = vehicleHistory?.driverId === driverId ? vehicleHistory.enrollmentId : null;

  return (
    <section>
      <div className="page-header">
        <div>
          <Link href="/app/drivers">&larr; Back to Drivers</Link>
          <h1>{data?.driver_name ?? `Driver ${params.id}`}</h1>
        </div>
        <ConnectionIndicator state={connectionState} />
      </div>

      {isFetching && !isLoading && <p className="inline-status">Refreshing from a live update...</p>}

      {isLoading && <p role="status">Loading driver...</p>}

      {isError && (
        <p role="alert" className="field-error">
          Unable to load this driver. {error instanceof Error ? error.message : ""}
        </p>
      )}

      {data && (
        <div key={data.driver_id}>
          <dl className="detail-grid">
            <div className="detail-grid__row">
              <dt>Driver #</dt>
              <dd>{data.driver_number ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Enrollment</dt>
              <dd>{data.enrollment_status ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Availability</dt>
              <dd>{data.availability ?? "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Phone</dt>
              <dd>{data.phone || "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Email</dt>
              <dd>{data.email || "-"}</dd>
            </div>
            <div className="detail-grid__row">
              <dt>Eligibility</dt>
              <dd>
                <EligibilityBadge eligibilitySummary={data.eligibility_summary} />
              </dd>
            </div>
          </dl>

          <DriverAvailabilityControl driver={data} />

          <nav className="load-workspace__tabs" aria-label="Driver workspace sections">
            {TABS.map((tab) => (
              <button
                key={tab}
                type="button"
                className={tab === activeTab ? "load-workspace__tab-button--active" : undefined}
                onClick={() => setActiveTab(tab)}
              >
                {tab}
              </button>
            ))}
          </nav>

          {activeTab === "Profile" && (
            <>
              <DriverContactForm driver={data} />
              {isSensitive(data) && <DriverProfileForm driver={data} />}
            </>
          )}

          {activeTab === "Enrollment" && (
            <>
              <EnrollmentPanel driver={data} />
              <h3>Enrollment History</h3>
              <EnrollmentHistoryList
                driverId={data.driver_id}
                onViewVehicles={canViewVehicleHistory ? (enrollmentId) => {
                  setVehicleHistory({ driverId: data.driver_id, enrollmentId });
                  setActiveTab("Vehicle");
                } : undefined}
              />
            </>
          )}

          {activeTab === "Vehicle" && (
            <>
              {selectedEnrollmentId === null && <VehiclePanel driver={data} />}
              {canViewVehicleHistory && (
                <>
                  <h3>Vehicle History{selectedEnrollmentId !== null ? ` for Enrollment #${selectedEnrollmentId}` : ""}</h3>
                  {selectedEnrollmentId !== null && (
                    <button type="button" onClick={() => setVehicleHistory(null)}>Show latest enrollment history</button>
                  )}
                  <VehicleHistoryList enrollmentId={selectedEnrollmentId ?? data.enrollment_id} />
                </>
              )}
            </>
          )}

          {activeTab === "Compliance" && (
            <>
              <EligibilityDetail driverId={data.driver_id} />
              <h3>Compliance Overview</h3>
              <CompliancePanel driverId={data.driver_id} />
              <h3>Compliance History</h3>
              <ComplianceHistoryList driverId={data.driver_id} />
              <h3>Expiration Alerts</h3>
              <ComplianceAlertsList driverId={data.driver_id} />
            </>
          )}
        </div>
      )}
    </section>
  );
}
