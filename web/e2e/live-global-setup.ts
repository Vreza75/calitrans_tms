import net from "node:net";

// Phase 10D-5E E03 remediation: the fail-closed gate for
// playwright.live.config.ts. These specs talk to the real, persistent
// operational QA Postgres (127.0.0.1:5433/calitrans_qa) and a real local
// Supabase Realtime stack (see e2e/inbox-realtime.spec.ts) - unlike the
// mocked suite (playwright.config.ts), nothing here is safe to run by
// accident. A human must explicitly opt in, and the actual target must
// be reachable before a single test runs - never silently time out
// test-by-test against infrastructure that was never there, and never
// silently succeed against a port that happens to be listening on
// something else entirely.
//
// This only verifies network reachability, not identity: it is a fast
// fail for "forgot to start it", not a substitute for every existing
// query-time safety guard (db_client.py's QA-only write gate,
// scripts/sample_data.py's synthetic-marker checks) - those stay fully
// in effect and unmodified.

const REQUIRED_OPT_IN_VAR = "CALITRANS_E2E_LIVE_CONFIRMED";
const QA_POSTGRES_HOST = "127.0.0.1";
const QA_POSTGRES_PORT = 5433;
const CONNECT_TIMEOUT_MS = 2_000;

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

export default async function liveGlobalSetup(): Promise<void> {
  if (process.env[REQUIRED_OPT_IN_VAR] !== "1") {
    throw new Error(
      `Refusing to run the LIVE Playwright suite: ${REQUIRED_OPT_IN_VAR}=1 is not set. ` +
        "This suite exercises the real, persistent operational QA Postgres and a real local " +
        "Supabase Realtime stack (see docs/architecture/TESTING_MATRIX.md) - it is never run " +
        "automatically. Confirm the target infrastructure yourself, then set " +
        `${REQUIRED_OPT_IN_VAR}=1 explicitly to proceed.`,
    );
  }

  try {
    await checkTcpReachable(QA_POSTGRES_HOST, QA_POSTGRES_PORT, CONNECT_TIMEOUT_MS);
  } catch (error) {
    throw new Error(
      `Refusing to run the LIVE Playwright suite: ${QA_POSTGRES_HOST}:${QA_POSTGRES_PORT} ` +
        `(the operational QA Postgres these specs require) is not reachable (${(error as Error).message}). ` +
        "Start/confirm it before running this suite - see docs/architecture/TESTING_MATRIX.md.",
    );
  }
}
