import { randomBytes } from "node:crypto";

import { DISPATCHER_EMAIL, DISPATCHER_PASSWORD } from "./fixtures/synthetic-credentials";
import { disposableDsn } from "./fixtures/live-env";
import { fastApiOrigin, readSupabaseRow, supabaseTarget } from "./fixtures/live-targets";
import { cleanupDataset, marker, requireDestructiveTestTarget, seedDataset, uniqueDataset } from "./fixtures/qa-sample-data";
import { runDisposableSnippet } from "./fixtures/python-exec";

export function verifyEffectiveDatabaseIdentity(psycopg2Dsn?: string, sqlalchemyUrl?: string): string {
  disposableDsn(psycopg2Dsn);
  disposableDsn(sqlalchemyUrl);
  return requireDestructiveTestTarget();
}

type SeededRecord = { id: number; source_subject: string };

export function verifyWorkItemIdentity(body: unknown, expected: SeededRecord, datasetMarker: string): void {
  const items = (body as { items?: unknown } | null)?.items;
  if (!Array.isArray(items) || !items.some((item) =>
    item?.id === expected.id && item.source_subject === expected.source_subject &&
    typeof item.source_subject === "string" && item.source_subject.startsWith(datasetMarker + " "))) {
    throw new Error("FastAPI search did not return the seeded work item ID and marker.");
  }
}

function readSeededIdentity(dataset: string, dsn: string): { item: SeededRecord; eventId: number } {
  return JSON.parse(runDisposableSnippet([
    "import json",
    "from sqlalchemy import text",
    "dataset = sys.argv[1]",
    "item = checked.execute(text('update order_intake set source_subject=source_subject || :suffix '",
    "    'where source_message_id=:message returning id, source_subject'),",
    "    {'message': f'<{dataset}.new-order@qa.invalid>', 'suffix': ' ' + sys.argv[2]}).mappings().one()",
    "event = checked.execute(text('select id from domain_events where idempotency_key=:key'),",
    "    {'key': f'qa-sample:{dataset}:domain_events'}).scalar_one()",
    "checked.commit()",
    "print(json.dumps({'item': dict(item), 'eventId': event}))",
  ].join("\n"), dsn, [dataset, randomBytes(16).toString("hex")]));
}

export async function verifyFastApiDatabaseBinding(origin: URL, expected: SeededRecord, datasetMarker: string): Promise<void> {
  const request = (path: string, init?: RequestInit) =>
    fetch(new URL(path, origin), { ...init, redirect: "error", signal: AbortSignal.timeout(5_000) });
  const unauthenticated = await request("/api/v1/me");
  if (unauthenticated.status !== 401) throw new Error("FastAPI authentication preflight failed.");
  const login = await request("/api/v1/auth/login", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: DISPATCHER_EMAIL, password: DISPATCHER_PASSWORD }),
  });
  if (!login.ok) throw new Error("Synthetic dispatcher login failed.");
  const { token } = await login.json() as { token?: unknown };
  if (typeof token !== "string" || !token) throw new Error("FastAPI did not return a session token.");
  const result = await request("/api/v1/work-items?search=" + encodeURIComponent(datasetMarker),
    { headers: { Authorization: "Bearer " + token } });
  if (!result.ok) throw new Error("FastAPI's binding search failed.");
  verifyWorkItemIdentity(await result.json(), expected, datasetMarker);
}

export async function verifySupabaseTargetIdentity(eventId: number, dataset: string): Promise<void> {
  // TLS authenticates the pinned project before credentials are sent;
  // the actual row then binds PostgREST to this run's verified database.
  const response = await readSupabaseRow("/rest/v1/domain_events?select=id,aggregate_id,payload&id=eq." + eventId);
  if (!Array.isArray(response) || !response.some((item) => item?.id === eventId &&
      item.aggregate_id === dataset && item.payload?.dataset_id === dataset && item.payload.synthetic === true)) {
    throw new Error("Supabase did not return the seeded disposable database event.");
  }
}

export default async function liveGlobalSetup(): Promise<void> {
  if (process.env.CALITRANS_E2E_LIVE_CONFIRMED !== "1") {
    throw new Error("Refusing live Playwright: CALITRANS_E2E_LIVE_CONFIRMED=1 is required.");
  }
  const api = fastApiOrigin();
  supabaseTarget();
  const dsn = verifyEffectiveDatabaseIdentity();
  const dataset = uniqueDataset("live-binding");
  try {
    seedDataset(dataset);
    const { item, eventId } = readSeededIdentity(dataset, dsn);
    await verifyFastApiDatabaseBinding(api, item, marker(dataset));
    await verifySupabaseTargetIdentity(eventId, dataset);
  } finally {
    cleanupDataset(dataset);
  }
}
