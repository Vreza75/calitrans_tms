"use client";

// STEP 30/32/35 + Phase 10C: the load detail/workspace screen.
// Subscribes to the "loads" collection channel, this load's "load:{id}"
// resource channel, and (Phase 10C) the "documents"/"communications"
// collection channels too - collectionChannel() already maps those
// aggregate types (see lib/realtime/channels.ts), this page just never
// subscribed to them before because there was nothing on screen that
// needed them.
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { ConnectionIndicator } from "@/components/ConnectionIndicator";
import { CommunicationsTab } from "@/components/load-workspace/CommunicationsTab";
import { DocumentsTab } from "@/components/load-workspace/DocumentsTab";
import { EditForm } from "@/components/load-workspace/EditForm";
import { NotesEditor } from "@/components/load-workspace/NotesEditor";
import { QuickActions } from "@/components/load-workspace/QuickActions";
import { TimelineTab } from "@/components/load-workspace/TimelineTab";
import { ConflictNotice } from "@/components/ConflictNotice";
import { type EntityId, parseEntityId } from "@/lib/api/identifiers";
import { useLoadDetail } from "@/lib/api/useLoads";
import type { LoadDetail } from "@/lib/api/types";
import { collectionChannel, resourceChannel } from "@/lib/realtime/channels";
import { useRealtimeChannels } from "@/lib/realtime/useRealtimeChannels";
import { conflictKey } from "@/lib/state/conflictNotices";
import { useOpenedSnapshot } from "@/lib/state/useOpenedVersion";

const DETAIL_FIELDS: Array<[label: string, key: keyof LoadDetail]> = [
  ["Booking", "booking_number"],
  ["Reference", "reference_number"],
  ["Container", "container_number"],
  ["Customer", "customer"],
  ["Status", "status"],
  ["Driver", "driver_name"],
  ["Truck", "truck_assigned"],
  ["Chassis", "chassis"],
  ["Size", "size"],
  ["Port", "port"],
  ["Warehouse", "warehouse"],
  ["Address", "address"],
  ["Delivery Need Date", "delivery_need_date"],
  ["Document Cutoff", "document_cutoff"],
  ["Load Date", "load_date"],
  ["LFD", "lfd"],
  ["Invoice Status", "invoice_status"],
  ["Driver Pay Status", "driver_pay_status"],
  ["Closeout Stage", "closeout_stage"],
  ["Steamship Line", "steamship_line"],
  ["Vessel Name", "vessel_name"],
  ["Terminal", "terminal"],
  ["Pickup Appointment", "pickup_appointment"],
  ["Delivery Appointment", "delivery_appointment"],
  ["Empty Return Location", "empty_return_location"],
  ["Empty Return Date", "empty_return_date"],
];

const TABS = ["Detail", "Documents", "Communications", "Timeline"] as const;
type Tab = (typeof TABS)[number];

// LC-01B.2: the route id is kept as the exact decimal string (a BIGINT
// above 2^53 must never pass through Number()), and the whole workspace is
// mounted per load (`key`): navigating from one load to another resets
// every edit, pinned version, open control and tab instead of carrying them
// across.
export default function LoadDetailPage() {
  const params = useParams<{ id: string }>();
  const loadId = parseEntityId(params.id);
  if (loadId === null) {
    return (
      <section>
        <Link href="/app/loads">&larr; Back to Loads</Link>
        <p role="alert" className="field-error">
          &quot;{params.id}&quot; is not a valid load id.
        </p>
      </section>
    );
  }
  return <LoadWorkspace key={loadId} loadId={loadId} />;
}

function LoadWorkspace({ loadId }: { loadId: EntityId }) {
  const [activeTab, setActiveTab] = useState<Tab>("Detail");

  const topics = ["loads", collectionChannel("document"), collectionChannel("dispatch_message")];
  const resource = resourceChannel("load", loadId);
  if (resource) topics.push(resource);
  const connectionState = useRealtimeChannels(topics);

  const { data, isLoading, isError, error, isFetching } = useLoadDetail(loadId);
  const detailLoadId = data ? data.id : null;
  // LC-01B.2: the version the operator opened the load at, for the
  // page-level quick actions. Advanced by the operator's own successful
  // writes; after a refused, stale request it adopts the refreshed version.
  const opened = useOpenedSnapshot(data ? { version: data.row_revision ?? null } : null);
  const onOwnWrite = (version: string | null | undefined) => opened.repin({ version: version ?? null });

  return (
    <section>
      <div className="page-header">
        <div>
          <Link href="/app/loads">&larr; Back to Loads</Link>
          <h1>Load {data?.booking_number ?? loadId}</h1>
        </div>
        <ConnectionIndicator state={connectionState} />
      </div>

      {isFetching && !isLoading && <p className="inline-status">Refreshing from a live update...</p>}

      {isLoading && <p role="status">Loading load...</p>}

      {isError && (
        <p role="alert" className="field-error">
          Unable to load this record. {error instanceof Error ? error.message : ""}
        </p>
      )}

      <ConflictNotice noticeKey={conflictKey("load", loadId)} />

      {data && detailLoadId !== null && (
        <>
          <nav className="load-workspace__tabs" aria-label="Load workspace sections">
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

          {activeTab === "Detail" && (
            <>
              <dl className="detail-grid">
                {DETAIL_FIELDS.map(([label, key]) => (
                  <div key={String(key)} className="detail-grid__row">
                    <dt>{label}</dt>
                    <dd>{String(data[key] ?? "-") || "-"}</dd>
                  </div>
                ))}
                <div className="detail-grid__row">
                  <dt>Updated</dt>
                  <dd>{data.updated_at ? new Date(data.updated_at).toLocaleString() : "-"}</dd>
                </div>
              </dl>

              <EditForm load={data} onOwnWrite={onOwnWrite} />
              <NotesEditor load={data} onOwnWrite={onOwnWrite} />
              <QuickActions
                load={data}
                openedVersion={opened.awaitingRefresh ? null : (opened.snapshot?.version ?? null)}
                onOwnWrite={onOwnWrite}
                onConflict={opened.rebaseAfterRefresh}
              />
            </>
          )}

          {activeTab === "Documents" && <DocumentsTab loadId={loadId} />}
          {activeTab === "Communications" && <CommunicationsTab loadId={detailLoadId} />}
          {activeTab === "Timeline" && <TimelineTab loadId={detailLoadId} />}
        </>
      )}
    </section>
  );
}
