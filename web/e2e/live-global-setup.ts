import net from "node:net";
import { execFileSync } from "node:child_process";

import { API_BASE_URL, PYTHON_EXE, QA_PSYCOPG2_DSN, SUPABASE_URL } from "./fixtures/live-env";

// Phase 10D-5E Codex-review E03 remediation: the fail-closed gate for
// playwright.live.config.ts. These specs talk to the real, persistent
// operational QA Postgres (127.0.0.1:5433/calitrans_qa), a real FastAPI
// backend, and - for inbox-realtime.spec.ts - a real local Supabase
// Realtime stack. Nothing here is safe to run by accident, and a bare
// TCP-reachability check (the prior version of this file) only proves
// *something* is listening on a port - not that it is actually the
// expected database/backend/Supabase project. This version connects to
// and queries each target's real identity instead of trusting the port
// number alone.
//
// This only verifies target identity, not authorization or content: it
// is a fail-fast for "pointed at the wrong/nothing", not a substitute
// for every existing query-time safety guard (db_client.py's QA-only
// write gate, scripts/sample_data.py's synthetic-marker checks) - those
// stay fully in effect and unmodified.

const REQUIRED_OPT_IN_VAR = "CALITRANS_E2E_LIVE_CONFIRMED";
const CERTIFY_VAR = "CALITRANS_E2E_LIVE_CERTIFY";
const DECLARED_IDENTITY_VAR = "CALITRANS_QA_DATABASE_IDENTITY";

// EXPECTED_QA_IDENTITY/EXPECTED_QA_DATABASE_NAME below still name the
// specific standing target explicitly (not imported from live-env,
// deliberately) - this is the one file in the live suite that EXISTS to
// verify the target actually matches that specific address; it must
// not be satisfiable by someone else's differently-configured live-env
// override. PYTHON_EXE/QA_PSYCOPG2_DSN/API_BASE_URL/SUPABASE_URL (the
// *connection mechanics*, not the *expected identity*) are imported
// from ./fixtures/live-env, the shared single source of truth
// qa-sample-data.ts and inbox-realtime.spec.ts also use - the dial
// host/port used below are derived from that same DSN, not a separate
// literal, so there is only one effective target to reason about.
const EXPECTED_QA_IDENTITY = "127.0.0.1:5433/calitrans_qa";
const EXPECTED_QA_DATABASE_NAME = "calitrans_qa";
const CONNECT_TIMEOUT_MS = 2_000;

// Same rejection rule as scripts/sample_data.py::assert_safe_target -
// applied here to the database name a live connection actually
// returned, not merely to a URL string that could claim anything.
const GENERIC_REJECTED_DATABASE_NAMES = new Set(["postgres", "production", "prod"]);

const HTTP_IDENTITY_TIMEOUT_MS = 2_000;

class LiveTargetUnverifiedError extends Error {}

function fail(message: string): never {
  throw new LiveTargetUnverifiedError(`Refusing to run the LIVE Playwright suite: ${message}`);
}

function checkTcpReachable(host: string, port: number, timeoutMs: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ host, port });
    const timer = setTimeout(() => {
      socket.destroy();
      reject(new Error(`timed out after ${timeoutMs}ms connecting to ${host}:${port}`));
    }, timeoutMs);
    socket.once("connect", () => {
      clearTimeout(timer);
      socket.end();
      resolve();
    });
    socket.once("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
  });
}

// Queries the live connection's own current_database() - the only way
// to know what is actually running at that address, as opposed to what
// a URL string or env var merely claims. Exported for this file's own
// isolated rejection tests (see e2e/live-global-setup.manual-check.ts).
export function queryCurrentDatabaseName(dsn: string): string {
  const snippet = [
    "import sys",
    "import psycopg2",
    "conn = psycopg2.connect(sys.argv[1], connect_timeout=3)",
    "cur = conn.cursor()",
    "cur.execute('select current_database()')",
    "print(cur.fetchone()[0])",
    "conn.close()",
  ].join("\n");
  return execFileSync(PYTHON_EXE, ["-c", snippet, dsn], { timeout: 5_000 }).toString().trim();
}

async function verifyEffectiveDatabaseIdentity(): Promise<void> {
  const declaredIdentity = process.env[DECLARED_IDENTITY_VAR];
  if (declaredIdentity !== EXPECTED_QA_IDENTITY) {
    fail(
      `${DECLARED_IDENTITY_VAR} must be set to exactly "${EXPECTED_QA_IDENTITY}" ` +
        `(got ${declaredIdentity ? JSON.stringify(declaredIdentity) : "unset"}). This is a declared-intent ` +
        "check only, not yet a connection - a live query follows and must independently agree with it.",
    );
  }

  // Host/port to actually dial derived from the same DSN the query
  // below uses (not a separate literal) - overriding
  // CALITRANS_E2E_QA_PSYCOPG2_DSN changes both consistently, so there is
  // only one effective target to reason about, never a reachability
  // check and a query check silently disagreeing about where to look.
  const dsnUrl = new URL(QA_PSYCOPG2_DSN);
  const dialHost = dsnUrl.hostname;
  const dialPort = Number(dsnUrl.port || 5432);
  try {
    await checkTcpReachable(dialHost, dialPort, CONNECT_TIMEOUT_MS);
  } catch (error) {
    fail(
      `${dialHost}:${dialPort} (the operational QA Postgres these specs require) is not reachable ` +
        `(${(error as Error).message}). Start/confirm it before running this suite.`,
    );
  }

  // A declared identity string, and even a reachable port, prove
  // nothing about what is really running there - connect and query it.
  let actualDatabaseName: string;
  try {
    actualDatabaseName = queryCurrentDatabaseName(QA_PSYCOPG2_DSN).toLowerCase();
  } catch (error) {
    fail(
      `could not connect to and query ${dialHost}:${dialPort} as a Postgres database ` +
        `(${(error as Error).message}) - something is listening on that port/TCP-reachable, but it did not ` +
        "answer as the expected QA Postgres.",
    );
  }
  if (GENERIC_REJECTED_DATABASE_NAMES.has(actualDatabaseName)) {
    fail(
      `the live connection's own current_database() returned "${actualDatabaseName}" - generic/production ` +
        "database names are never accepted (same rule as scripts/sample_data.py::assert_safe_target).",
    );
  }
  if (actualDatabaseName !== EXPECTED_QA_DATABASE_NAME) {
    fail(
      `the live connection's own current_database() returned "${actualDatabaseName}", not the expected ` +
        `"${EXPECTED_QA_DATABASE_NAME}" - the declared identity does not match what is actually running at that address.`,
    );
  }
}

async function verifyFastApiTargetIdentity(): Promise<void> {
  // No endpoint exists yet that reveals which database FastAPI is bound
  // to (TESTING_MATRIX.md's own documented gap #4 - a Phase 14 task, not
  // built here). What this CAN verify without adding a new endpoint: an
  // unauthenticated request to a known, existing, auth-required route
  // gets exactly the real app's own contract (api/auth.py::require_auth
  // - 401, not 200/404/connection-refused) - proof this is genuinely the
  // CaliTrans FastAPI app at that address, not an unrelated or
  // misconfigured listener. This is a real but partial identity check;
  // it is not equivalent to proving the database binding.
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/api/v1/me`, { signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS) });
  } catch (error) {
    fail(
      `could not reach the configured FastAPI backend at ${API_BASE_URL} (${(error as Error).message}) - ` +
        "start it, pointed at the QA Postgres, before running this suite.",
    );
  }
  if (response.status !== 401) {
    fail(
      `${API_BASE_URL}/api/v1/me returned ${response.status}, not the expected 401 for an unauthenticated ` +
        "request - this does not look like the real CaliTrans FastAPI app's own auth contract.",
    );
  }
}

async function verifySupabaseTargetIdentity(): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${SUPABASE_URL}/rest/v1/`, { signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS) });
  } catch (error) {
    fail(
      `could not reach the configured Supabase Realtime stack at ${SUPABASE_URL} (${(error as Error).message}) - ` +
        "start the local stack before running this suite.",
    );
  }
  if (!response.ok) {
    fail(
      `${SUPABASE_URL}/rest/v1/ returned ${response.status} - this does not look like a genuine Supabase/` +
        "PostgREST instance, refusing to proceed against an unverified target.",
    );
  }
}

export default async function liveGlobalSetup(): Promise<void> {
  if (process.env[REQUIRED_OPT_IN_VAR] !== "1") {
    fail(
      `${REQUIRED_OPT_IN_VAR}=1 is not set. This suite exercises the real, persistent operational QA Postgres, ` +
        "a real FastAPI backend, and a real local Supabase Realtime stack (see " +
        "docs/architecture/TESTING_MATRIX.md) - it is never run automatically. Confirm the target " +
        `infrastructure yourself, then set ${REQUIRED_OPT_IN_VAR}=1 explicitly to proceed.`,
    );
  }

  await verifyEffectiveDatabaseIdentity();
  await verifyFastApiTargetIdentity();
  await verifySupabaseTargetIdentity();

  if (process.env[CERTIFY_VAR] === "1") {
    console.log(
      "[live-global-setup] CERTIFICATION mode: every target identity verified; " +
        "playwright.live.config.ts's reuseExistingServer is disabled in this mode " +
        "(a developer's already-running, possibly differently-configured server is " +
        "never silently reused for a certification run) and retries stay at 0 - a " +
        "certification result is a first-attempt result or it is not a result.",
    );
  }
}
