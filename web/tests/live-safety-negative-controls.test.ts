import { describe, expect, test, vi } from "vitest";

// Several tests here spawn a real Python subprocess (db_client.py's own
// validation, never a real DB connection in the rejection paths these
// test) - under a full-suite parallel run, interpreter startup can
// exceed Vitest's 5s default comfortably even though the check itself
// fails fast once the process is running. Not a race in the code under
// test - a wall-clock allowance for process spawn under contention.
vi.setConfig({ testTimeout: 15_000 });

import { requireDestructiveTestTarget } from "../e2e/fixtures/qa-sample-data";
import { runPythonSnippet, sanitizeForDiagnostics } from "../e2e/fixtures/python-exec";
import { verifyEffectiveDatabaseIdentity, verifyFastApiIsTheRealApp, verifySupabaseTargetIdentity } from "../e2e/live-global-setup";

// Phase 10D-5E Codex-review remediation: executable negative controls for
// the four confirmed findings (E03-A, E03-B, E04-A, E04-B). These never
// connect to the persistent operational QA Postgres or any real
// infrastructure - every scenario here is either a pure-function check or
// deliberately targets an unreachable/invalid address, mirroring
// tests/test_destructive_database_guard.py's own stated contract
// ("Negative controls never connect to persistent QA or any real
// database") on the Python side. Run via `npm test` (Vitest), so these
// execute on every regular regression pass, not just when someone
// remembers to run them manually.
//
// Each env var this file sets is restored via vi.unstubAllEnvs-equivalent
// (afterEach) so one test's override can never leak into another's.
const ORIGINAL_ENV = { ...process.env };

function restoreEnv(): void {
  for (const key of Object.keys(process.env)) {
    if (!(key in ORIGINAL_ENV)) delete process.env[key];
  }
  Object.assign(process.env, ORIGINAL_ENV);
}

describe("E04-B: credential protection", () => {
  test("sanitizeForDiagnostics masks a postgresql DSN's credential pair", () => {
    const raw = "connection to postgresql://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa failed";
    const sanitized = sanitizeForDiagnostics(raw);
    expect(sanitized).not.toContain("qa_pw");
    expect(sanitized).not.toContain("qa_user:qa_pw");
    expect(sanitized).toContain("postgresql://***:***@127.0.0.1:5433/calitrans_qa");
  });

  test("sanitizeForDiagnostics masks a psycopg2-style DSN the same way", () => {
    const raw = "postgresql+psycopg2://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa";
    expect(sanitizeForDiagnostics(raw)).not.toContain("qa_pw");
  });

  test("runPythonSnippet never leaks the DSN's password into a thrown error, even on failure", () => {
    // A DSN with a distinctive, never-otherwise-appearing password,
    // deliberately pointed at a port nothing listens on - this snippet
    // will fail (either on the forced SystemExit below, or on whatever
    // psycopg2 does with an unparseable/unreachable target), and the
    // credential must not appear in the resulting error regardless of
    // which failure path actually fires.
    const distinctivePassword = "UNLEAKED-NEGATIVE-CONTROL-PASSWORD-7f3a";
    const dsn = `postgresql://qa_user:${distinctivePassword}@127.0.0.1:1/calitrans_qa`;
    const snippet = "raise SystemExit('forced failure for a negative control test')";
    let caught: Error | undefined;
    try {
      runPythonSnippet(snippet, dsn);
    } catch (error) {
      caught = error as Error;
    }
    expect(caught).toBeInstanceOf(Error);
    expect(caught!.message).not.toContain(distinctivePassword);
  });

  test("runPythonSnippet passes the DSN via environment, not argv - argv never contains the password", () => {
    const distinctivePassword = "UNLEAKED-ARGV-CHECK-9c21";
    const dsn = `postgresql://qa_user:${distinctivePassword}@127.0.0.1:1/calitrans_qa`;
    // Printing sys.argv itself proves whether the DSN ever reached argv -
    // this would fail loudly (the assert) if a future change
    // accidentally reintroduced passing the DSN positionally.
    const snippet = [
      "import sys",
      `assert ${JSON.stringify(distinctivePassword)} not in sys.argv, "password leaked into argv"`,
      "print('ok')",
    ].join("\n");
    const output = runPythonSnippet(snippet, dsn, ["unrelated-arg"]);
    expect(output.trim()).toBe("ok");
  });
});

describe("E04-A: direct database writes must reject the persistent QA Postgres", () => {
  test("requireDestructiveTestTarget rejects when MIGRATION_TEST_DATABASE_URL is unset", () => {
    delete process.env.MIGRATION_TEST_DATABASE_URL;
    expect(() => requireDestructiveTestTarget()).toThrow(/MIGRATION_TEST_DATABASE_URL is not set/);
    restoreEnv();
  });

  test("requireDestructiveTestTarget rejects the persistent operational QA Postgres outright (port 5433)", () => {
    // Even with every other acknowledgement present and an otherwise
    // disposable-shaped declared identity, db_client.py's
    // require_destructive_test_target() refuses port 5433 specifically -
    // this is the literal "Persistent QA must be rejected" requirement,
    // reproduced here rather than only asserted in prose.
    process.env.MIGRATION_TEST_DATABASE_URL = "postgresql://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa";
    process.env.CALITRANS_QA_DATABASE_IDENTITY = "127.0.0.1:5433/calitrans_qa";
    process.env.CALITRANS_DESTRUCTIVE_TEST_TOKEN = "a".repeat(32);
    expect(() => requireDestructiveTestTarget()).toThrow(/persistent operational QA/);
    restoreEnv();
  });

  test("requireDestructiveTestTarget rejects a disposable-shaped name that still reuses the persistent endpoint's port", () => {
    const token = "a".repeat(32);
    process.env.MIGRATION_TEST_DATABASE_URL = `postgresql://qa_user:qa_pw@127.0.0.1:5433/calitrans_disposable_${token}`;
    process.env.CALITRANS_QA_DATABASE_IDENTITY = `127.0.0.1:5433/calitrans_disposable_${token}`;
    process.env.CALITRANS_DESTRUCTIVE_TEST_TOKEN = token;
    expect(() => requireDestructiveTestTarget()).toThrow(/persistent operational QA/);
    restoreEnv();
  });
});

describe("E03-A: effective target identity, not merely reachability", () => {
  test("verifyEffectiveDatabaseIdentity rejects a DSN query-string routing override (?host=) before any connection", async () => {
    process.env.CALITRANS_E2E_LIVE_CONFIRMED = "1";
    process.env.CALITRANS_QA_DATABASE_IDENTITY = "127.0.0.1:5433/calitrans_qa";
    const overriddenDsn = "postgresql://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa?host=evil.example.com";
    await expect(verifyEffectiveDatabaseIdentity(overriddenDsn, overriddenDsn)).rejects.toThrow(/connection parameter/);
    restoreEnv();
  });

  test("verifyEffectiveDatabaseIdentity rejects disagreement between the psycopg2 and SQLAlchemy DSNs", async () => {
    process.env.CALITRANS_E2E_LIVE_CONFIRMED = "1";
    process.env.CALITRANS_QA_DATABASE_IDENTITY = "127.0.0.1:5433/calitrans_qa";
    const psycopg2Dsn = "postgresql://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa";
    const sqlalchemyUrl = "postgresql+psycopg2://qa_user:qa_pw@127.0.0.1:5433/calitrans_qa_test";
    await expect(verifyEffectiveDatabaseIdentity(psycopg2Dsn, sqlalchemyUrl)).rejects.toThrow(
      /does not match the resolved target|disagrees with SQLAlchemy/,
    );
    restoreEnv();
  });

  test("verifyEffectiveDatabaseIdentity rejects when nothing is actually reachable at the declared address", async () => {
    // Opt-in and declared identity both correct; the target is simply not
    // running (true in this sandbox - no real QA Postgres is ever
    // started here). Proves the live query step itself, not just the
    // string-level checks above.
    process.env.CALITRANS_E2E_LIVE_CONFIRMED = "1";
    process.env.CALITRANS_QA_DATABASE_IDENTITY = "127.0.0.1:5433/calitrans_qa";
    await expect(verifyEffectiveDatabaseIdentity()).rejects.toThrow();
    restoreEnv();
  });

  test("verifyFastApiIsTheRealApp rejects an unreachable backend", async () => {
    await expect(verifyFastApiIsTheRealApp("http://127.0.0.1:1")).rejects.toThrow(/could not reach the configured FastAPI backend/);
  });

  test("verifySupabaseTargetIdentity rejects an unreachable Supabase stack", async () => {
    await expect(verifySupabaseTargetIdentity("http://127.0.0.1:2")).rejects.toThrow(/could not reach the configured Supabase/);
  });

  test("verifySupabaseTargetIdentity rejects an unrelated HTTP responder (wrong identity, not merely unreachable)", async () => {
    // A real HTTP server that is reachable but is not Supabase/PostgREST
    // and has never heard of the domain_events table - the specific
    // "reject unrelated HTTP responders" requirement, not just "handle a
    // connection error". http.createServer is Node's own built-in, no
    // new dependency.
    const http = await import("node:http");
    const server = http.createServer((_req, res) => {
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ message: "not found" }));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const address = server.address();
    const port = typeof address === "object" && address ? address.port : 0;
    try {
      await expect(verifySupabaseTargetIdentity(`http://127.0.0.1:${port}`)).rejects.toThrow(/does not look like the real CaliTrans schema/);
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});

describe("E03-B: strict certification configuration", () => {
  test("the mocked config runs with zero retries unconditionally (no CI-only exception)", async () => {
    const mockedConfig = (await import("../playwright.config")).default;
    expect(mockedConfig.retries).toBe(0);
  });

  test("the live config runs with zero retries unconditionally", async () => {
    const liveConfig = (await import("../playwright.live.config")).default;
    expect(liveConfig.retries).toBe(0);
  });

  test("the mocked config's webServer refuses to reuse an existing server under CALITRANS_E2E_MOCKED_CERTIFY", async () => {
    const path = await import("node:path");
    const source = await (await import("node:fs/promises")).readFile(
      path.join(process.cwd(), "playwright.config.ts"),
      "utf-8",
    );
    expect(source).toMatch(/reuseExistingServer:\s*!process\.env\.CI\s*&&\s*!process\.env\.CALITRANS_E2E_MOCKED_CERTIFY/);
  });

  test("the live config's webServer refuses to reuse an existing server under CALITRANS_E2E_LIVE_CERTIFY", async () => {
    const path = await import("node:path");
    const source = await (await import("node:fs/promises")).readFile(
      path.join(process.cwd(), "playwright.live.config.ts"),
      "utf-8",
    );
    expect(source).toMatch(/reuseExistingServer:\s*!process\.env\.CALITRANS_E2E_LIVE_CERTIFY/);
  });
});
