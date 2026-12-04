import { API_BASE_URL, QA_PSYCOPG2_DSN, QA_SQLALCHEMY_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_URL } from "./fixtures/live-env";
import { cleanupDataset, marker, seedDataset, uniqueDataset } from "./fixtures/qa-sample-data";
import { runPythonSnippet } from "./fixtures/python-exec";

// Phase 10D-5E Codex-review E03-A remediation: the fail-closed gate for
// playwright.live.config.ts. These specs talk to the real, persistent
// operational QA Postgres (127.0.0.1:5433/calitrans_qa), a real FastAPI
// backend, and - for inbox-realtime.spec.ts - a real local Supabase
// Realtime stack. Nothing here is safe to run by accident, and a bare
// TCP-reachability check (an earlier version of this file) only proves
// *something* is listening on a port - not that it is actually the
// expected database/backend/Supabase project, and a bare
// current_database() query (the version after that) still does not
// establish which actual database FastAPI itself is bound to, nor
// validate the connection parameters against the full DSN-override attack
// surface before ever dialing out. This version:
//
//   1. Validates the DSN itself - including query-string routing
//      overrides (?host=/?hostaddr=/?port=/?dbname=/?service=) and
//      PGHOST*/PGSERVICE* environment overrides - and cross-checks the
//      psycopg2- and SQLAlchemy-style DSNs agree on the same identity,
//      all BEFORE any network access. This reuses db_client.py's own
//      existing require_disposable_qa_target()/_enforce_qa_database_safety()
//      (the same mechanism conftest.py and every Python integration test
//      already route through - see tests/test_database_url_safety.py and
//      tests/test_destructive_database_guard.py for its own negative
//      controls) rather than re-deriving an equivalent, necessarily
//      weaker check in TypeScript.
//   2. Connects via that same validated engine and queries
//      current_database() - the only way to know what is actually
//      running there, as opposed to what a URL or env var merely claims.
//   3. Establishes FastAPI's actual database binding - not just that
//      "something answering like FastAPI" is reachable - by seeding one
//      real, uniquely-marked synthetic row directly into the
//      just-verified Postgres (via the already-safety-gated seedDataset(),
//      never a new write path) and confirming FastAPI's own real search
//      endpoint finds it. FastAPI bound to a different database would
//      find nothing.
//   4. Establishes Supabase project identity - not just "a PostgREST
//      answered" - by requesting a known CaliTrans table
//      (domain_events) through its REST API and requiring a real,
//      schema-aware response rather than a generic 2xx.
//
// This only verifies target identity, not authorization or content: it
// is a fail-fast for "pointed at the wrong/nothing", not a substitute for
// every existing query-time safety guard (db_client.py's QA-only write
// gate, scripts/sample_data.py's synthetic-marker checks) - those stay
// fully in effect and unmodified.

const REQUIRED_OPT_IN_VAR = "CALITRANS_E2E_LIVE_CONFIRMED";
const CERTIFY_VAR = "CALITRANS_E2E_LIVE_CERTIFY";
const DECLARED_IDENTITY_VAR = "CALITRANS_QA_DATABASE_IDENTITY";

// Names the specific standing target explicitly (not imported from
// live-env, deliberately) - this is the one file in the live suite that
// EXISTS to verify the target actually matches that specific address; it
// must not be satisfiable by someone else's differently-configured
// live-env override.
const EXPECTED_QA_IDENTITY = "127.0.0.1:5433/calitrans_qa";
const EXPECTED_QA_DATABASE_NAME = "calitrans_qa";

const HTTP_IDENTITY_TIMEOUT_MS = 2_000;
const DISPATCHER_LOGIN_EMAIL = "dispatcher.synthetic-qa@calitrans.invalid";
const DISPATCHER_LOGIN_PASSWORD = "Qa-Test-Pass-123!";

class LiveTargetUnverifiedError extends Error {}

function fail(message: string): never {
  throw new LiveTargetUnverifiedError(`Refusing to run the LIVE Playwright suite: ${message}`);
}

const QA_ACK_ENV = {
  CALITRANS_ALLOW_QA_DATA: "YES_I_UNDERSTAND_QA_DATA_ONLY",
  CALITRANS_QA_DATABASE_IDENTITY: EXPECTED_QA_IDENTITY,
};

// psycopg2Dsn/sqlalchemyUrl default to the real configured targets
// (live-env.ts) - overridable so this function's own rejection paths can
// be exercised by tests without relying on module-level env capture at
// import time (which a later process.env mutation cannot retroactively
// change).
export async function verifyEffectiveDatabaseIdentity(
  psycopg2Dsn: string = QA_PSYCOPG2_DSN,
  sqlalchemyUrl: string = QA_SQLALCHEMY_URL,
): Promise<void> {
  const declaredIdentity = process.env[DECLARED_IDENTITY_VAR];
  if (declaredIdentity !== EXPECTED_QA_IDENTITY) {
    fail(
      `${DECLARED_IDENTITY_VAR} must be set to exactly "${EXPECTED_QA_IDENTITY}" ` +
        `(got ${declaredIdentity ? JSON.stringify(declaredIdentity) : "unset"}). This is a declared-intent ` +
        "check only, not yet a connection - a live query follows and must independently agree with it.",
    );
  }

  // db_client.require_disposable_qa_target() parses and validates the
  // DSN (query-override rejection, PGHOST*/PGSERVICE* env rejection,
  // SQLAlchemy-dialect effective-connect-args cross-check, loopback-only
  // host, generic-name rejection, exact identity match) BEFORE any
  // connection is attempted - run once per DSN style (psycopg2 and
  // SQLAlchemy), and the two returned identities must agree, closing the
  // gap where overriding one of live-env.ts's two DSN exports
  // independently could otherwise point them at two different targets
  // without either check alone noticing. Then actually connects (via the
  // same validated db_client.get_engine()) and queries current_database()
  // - the live answer, not the declared one.
  const snippet = [
    "import os",
    "import db_client",
    "from sqlalchemy import text",
    `psycopg2_identity = db_client.require_disposable_qa_target(os.environ["CALITRANS_E2E_PSYCOPG2_DSN"])`,
    `sqlalchemy_identity = db_client.require_disposable_qa_target(os.environ["CALITRANS_E2E_SQLALCHEMY_DSN"])`,
    "if psycopg2_identity != sqlalchemy_identity:",
    "    raise RuntimeError(",
    "        f'psycopg2 DSN identity ({psycopg2_identity}) disagrees with SQLAlchemy DSN identity '",
    "        f'({sqlalchemy_identity}) - these must describe the same target.'",
    "    )",
    `with db_client.get_engine(os.environ["CALITRANS_E2E_PSYCOPG2_DSN"]).connect() as conn:`,
    "    actual = conn.execute(text('select current_database()')).scalar()",
    "print(f'{psycopg2_identity}|{actual}')",
  ].join("\n");

  let output: string;
  try {
    output = runPythonSnippet(snippet, psycopg2Dsn, [], {
      ...QA_ACK_ENV,
      CALITRANS_E2E_PSYCOPG2_DSN: psycopg2Dsn,
      CALITRANS_E2E_SQLALCHEMY_DSN: sqlalchemyUrl,
    }).trim();
  } catch (error) {
    fail(
      `the QA Postgres target failed validation or connection (${(error as Error).message}). This covers: ` +
        "DSN query-override/env-override rejection, psycopg2/SQLAlchemy DSN identity consistency, and the " +
        "actual connection + current_database() query - start/confirm the target before running this suite.",
    );
  }

  const [identity, actualDatabaseName] = output.split("|");
  if (actualDatabaseName.toLowerCase() !== EXPECTED_QA_DATABASE_NAME) {
    fail(
      `the live connection's own current_database() returned "${actualDatabaseName}" (identity ${identity}), ` +
        `not the expected "${EXPECTED_QA_DATABASE_NAME}" - the declared identity does not match what is ` +
        "actually running at that address.",
    );
  }
}

// Cheap, fast check first: an unauthenticated request to a known,
// existing, auth-required route gets exactly the real app's own contract
// (api/auth.py::require_auth - 401, not 200/404/connection-refused) -
// proof this is genuinely the CaliTrans FastAPI app at that address, not
// an unrelated or misconfigured listener. Run before the more expensive
// database-binding proof below so an obviously-wrong target fails fast.
export async function verifyFastApiIsTheRealApp(baseUrl: string = API_BASE_URL): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${baseUrl}/api/v1/me`, { signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS) });
  } catch (error) {
    fail(
      `could not reach the configured FastAPI backend at ${baseUrl} (${(error as Error).message}) - ` +
        "start it, pointed at the QA Postgres, before running this suite.",
    );
  }
  if (response.status !== 401) {
    fail(
      `${baseUrl}/api/v1/me returned ${response.status}, not the expected 401 for an unauthenticated ` +
        "request - this does not look like the real CaliTrans FastAPI app's own auth contract.",
    );
  }
}

// Establishes FastAPI's actual database binding - the gap
// verifyFastApiIsTheRealApp() cannot close by itself (TESTING_MATRIX.md's
// own documented gap #4: no endpoint reveals which database FastAPI is
// bound to). Seeds one real, uniquely-marked synthetic row directly into
// the Postgres verifyEffectiveDatabaseIdentity() just verified (via
// seedDataset() - the already-existing, already-safety-gated
// scripts/sample_data.py path, not a new write path), then asks FastAPI's
// own real search endpoint for it, authenticated as the same synthetic
// dispatcher account every live spec already uses. FastAPI bound to any
// other database would find nothing - a 0-result search is a genuine
// binding mismatch, not treated as "probably fine."
async function verifyFastApiDatabaseBinding(): Promise<void> {
  const loginResponse = await fetch(`${API_BASE_URL}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: DISPATCHER_LOGIN_EMAIL, password: DISPATCHER_LOGIN_PASSWORD }),
    signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS),
  }).catch((error) => {
    fail(`could not log in to FastAPI at ${API_BASE_URL} to prove its database binding (${(error as Error).message}).`);
  });
  if (!loginResponse.ok) {
    fail(
      `logging in to FastAPI at ${API_BASE_URL} to prove its database binding returned ${loginResponse.status} - ` +
        "confirm the synthetic dispatcher account this check uses is provisioned (see web/e2e/fixtures/auth.ts).",
    );
  }
  const { token } = (await loginResponse.json()) as { token: string };

  const dataset = uniqueDataset("live-setup-binding-check");
  const datasetMarker = marker(dataset);
  try {
    seedDataset(dataset);
    const searchResponse = await fetch(
      `${API_BASE_URL}/api/v1/work-items?search=${encodeURIComponent(datasetMarker)}`,
      { headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS) },
    );
    if (!searchResponse.ok) {
      fail(`FastAPI's work-items search returned ${searchResponse.status} while proving its database binding.`);
    }
    const body = (await searchResponse.json()) as { items: unknown[] };
    if (body.items.length !== 1) {
      fail(
        `FastAPI's work-items search found ${body.items.length} item(s) for a marker just seeded directly into ` +
          "the verified QA Postgres (expected exactly 1) - FastAPI does not appear to be bound to that same database.",
      );
    }
  } finally {
    cleanupDataset(dataset);
  }
}

// Strengthened beyond "any 2xx from /rest/v1/": requests a known
// CaliTrans table (domain_events) through the REST API with the
// configured service-role key, requiring a real, schema-aware response -
// an unrelated PostgREST instance with no knowledge of this schema would
// 404/42P01 on the table name, not merely answer with *a* 2xx.
export async function verifySupabaseTargetIdentity(supabaseUrl: string = SUPABASE_URL): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${supabaseUrl}/rest/v1/domain_events?select=id&limit=1`, {
      headers: { apikey: SUPABASE_SERVICE_ROLE_KEY, Authorization: `Bearer ${SUPABASE_SERVICE_ROLE_KEY}` },
      signal: AbortSignal.timeout(HTTP_IDENTITY_TIMEOUT_MS),
    });
  } catch (error) {
    fail(
      `could not reach the configured Supabase Realtime stack at ${supabaseUrl} (${(error as Error).message}) - ` +
        "start the local stack before running this suite.",
    );
  }
  if (!response.ok) {
    fail(
      `${supabaseUrl}/rest/v1/domain_events returned ${response.status} - this does not look like the real ` +
        "CaliTrans schema exposed through PostgREST, refusing to proceed against an unverified target.",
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
  await verifyFastApiIsTheRealApp();
  await verifyFastApiDatabaseBinding();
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
