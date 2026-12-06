"use client";

import Link from "next/link";
import { useState } from "react";

import { ConnectionIndicator } from "@/components/ConnectionIndicator";
import { DriverRosterTable } from "@/components/drivers/DriverRosterTable";
import { useAuth } from "@/lib/auth/AuthContext";
import { useDriverRoster } from "@/lib/api/useDrivers";
import { useRealtimeChannels } from "@/lib/realtime/useRealtimeChannels";

const DRIVER_OPERATIONAL_VIEW_PERMISSION = "driver:operational_view";
const MASTER_DATA_EDIT_PERMISSION = "master_data:edit";

// Phase 10D-5A: owner-operator roster workspace. Read-only - enrollment,
// vehicle, availability and compliance-eligibility mutations ship in a
// later 10D-5 subphase. GET /api/v1/drivers already performs the
// role-based projection and search (api/routers/drivers.py) - this page
// never re-implements that logic client-side.
export default function DriversPage() {
  const [search, setSearch] = useState("");
  const { currentUser, hasPermission } = useAuth();
  const isVisible = Boolean(currentUser?.owner_operator_workspace_visible);
  const canView = hasPermission(DRIVER_OPERATIONAL_VIEW_PERMISSION);
  const connectionState = useRealtimeChannels(["drivers", "enrollments"]);
  // enabled: false while the flag is off or the actor lacks permission -
  // the hook must still be called unconditionally (rules of hooks), but
  // it must not fire the request before either gate below passes.
  const { data, isLoading, isError, error, isFetching } = useDriverRoster(
    { search: search || undefined },
    { enabled: isVisible && canView },
  );

  if (!isVisible) {
    return (
      <section>
        <div className="page-header">
          <h1>Drivers</h1>
        </div>
        <p>The owner-operator workspace is not yet enabled for this environment.</p>
      </section>
    );
  }

  if (!canView) {
    return (
      <section>
        <div className="page-header">
          <h1>Drivers</h1>
        </div>
        <p role="alert" className="field-error">
          You do not have permission to view the driver roster.
        </p>
      </section>
    );
  }

  return (
    <section>
      <div className="page-header">
        <h1>Drivers</h1>
        <ConnectionIndicator state={connectionState} />
      </div>

      <form className="search-bar" onSubmit={(event) => event.preventDefault()} aria-label="Driver roster search">
        <input
          type="search"
          placeholder="Search driver name..."
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        {hasPermission(MASTER_DATA_EDIT_PERMISSION) && <Link href="/app/drivers/new">Add Driver</Link>}
        {isFetching && !isLoading && <span className="inline-status">Refreshing...</span>}
      </form>

      {isLoading && <p role="status">Loading drivers...</p>}

      {isError && (
        <p role="alert" className="field-error">
          Unable to load the driver roster. {error instanceof Error ? error.message : ""}
        </p>
      )}

      {data && data.length === 0 && <p>No drivers match this search.</p>}

      {data && data.length > 0 && <DriverRosterTable drivers={data} />}
    </section>
  );
}
