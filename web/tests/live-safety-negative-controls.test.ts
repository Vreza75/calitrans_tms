import { createServer, type RequestListener } from "node:http";
import { afterEach, describe, expect, test, vi } from "vitest";

import {
  deleteDomainEvent, insertDomainEvent, requireDestructiveTestTarget, updateDomainEventStatus,
} from "../e2e/fixtures/qa-sample-data";
import { runPython, runPythonSnippet } from "../e2e/fixtures/python-exec";
import {
  verifyEffectiveDatabaseIdentity, verifyFastApiDatabaseBinding, verifySupabaseTargetIdentity,
} from "../e2e/live-global-setup";

// Cold Python startup includes loading the PostgreSQL client dependencies.
vi.setConfig({ testTimeout: 60_000 });
afterEach(() => vi.unstubAllEnvs());

const token = "a".repeat(32);
const database = "calitrans_disposable_" + token;
const baseDsn = "postgresql://synthetic:fixture@127.0.0.1:1/" + database;

function configure(dsn = baseDsn, identity = "127.0.0.1:1/" + database) {
  vi.stubEnv("MIGRATION_TEST_DATABASE_URL", dsn);
  vi.stubEnv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", token);
  vi.stubEnv("CALITRANS_QA_DATABASE_IDENTITY", identity);
  vi.stubEnv("CALITRANS_E2E_QA_PSYCOPG2_DSN", undefined);
  vi.stubEnv("CALITRANS_E2E_QA_SQLALCHEMY_URL", undefined);
}

async function withHttp(handler: RequestListener, testServer: (url: URL) => Promise<void>) {
  const server = createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Expected loopback address.");
    await testServer(new URL("http://127.0.0.1:" + address.port));
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
}

describe("E04-B: subprocess credentials", () => {
  test("keeps the explicit DSN out of argv and redacts standalone, encoded and embedded secrets", () => {
    const encoded = "fixture-P%40ss%2F9ABC";
    const plain = "fixture-P@ss/9ABC";
    const dsn = "postgresql://synthetic:" + encoded + "@127.0.0.1:1/" + database;
    const probe = "import os, sys\nvalue=os.environ['CALITRANS_E2E_PYTHON_DSN']\nassert value not in ' '.join(sys.argv)\nprint('ok')";
    expect(runPythonSnippet(probe, dsn).trim()).toBe("ok");

    const failure = [
      "import os, sys, urllib.parse",
      "dsn = os.environ['CALITRANS_E2E_PYTHON_DSN']",
      "assert dsn not in ' '.join(sys.argv)",
      "assert sys.stdin.read() == dsn",
      "password = urllib.parse.urlsplit(dsn).password",
      "sys.exit(f'connection failed: {dsn} {password} [{urllib.parse.unquote(password)}]')",
    ].join("\n");
    let caught: unknown;
    try { runPython(["-c", failure], dsn, { input: dsn }); } catch (error) { caught = error; }
    expect(caught).toBeInstanceOf(Error);
    expect(String(caught)).toContain("connection failed");
    expect(String(caught)).not.toContain(plain);
    expect(String(caught)).not.toContain(encoded);
  });
});

describe("E04-A: direct write boundaries", () => {
  test("omitted DSN fails closed on missing target instead of defaulting to QA", () => {
    vi.stubEnv("MIGRATION_TEST_DATABASE_URL", undefined);
    expect(() => insertDomainEvent("fixture", "fixture", "fixture")).toThrow(/not set/);
    expect(() => updateDomainEventStatus(1, "published")).toThrow(/not set/);
    expect(() => deleteDomainEvent(1)).toThrow(/not set/);
  });

  test("missing and invalid tokens are rejected at the write boundary", () => {
    configure();
    vi.stubEnv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", undefined);
    expect(() => deleteDomainEvent(1)).toThrow(/token is missing/);
    vi.stubEnv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", "b".repeat(32));
    expect(() => updateDomainEventStatus(1, "published")).toThrow(/run-specific disposable database name and token/);
  });

  test("persistent-shaped destination is rejected before any connection", () => {
    configure(baseDsn.replace(":1/", ":5433/"), "127.0.0.1:5433/" + database);
    expect(() => requireDestructiveTestTarget()).toThrow(/persistent operational QA/);
    expect(() => insertDomainEvent("fixture", "fixture", "fixture")).toThrow(/persistent operational QA/);
  });
});

describe("E03-A: effective routing and service identity", () => {
  test.each(["host", "hostaddr", "port", "dbname", "service"])("rejects DSN routing override %s", (parameter) => {
    const dsn = baseDsn + "?" + parameter + "=synthetic";
    configure(dsn);
    expect(() => verifyEffectiveDatabaseIdentity(dsn, dsn)).toThrow(/connection parameter/);
  });
  test("rejects routing environment and mixed DSNs before connecting", () => {
    configure();
    expect(() => verifyEffectiveDatabaseIdentity(baseDsn, baseDsn + "_wrong")).toThrow(/DSNs disagree/);
    vi.stubEnv("PGHOSTADDR", "127.0.0.2");
    expect(() => requireDestructiveTestTarget()).toThrow(/libpq connection-routing/);
  });

  test("FastAPI binding rejects an unrelated row and accepts the exact seeded ID and marker", async () => {
    const expected = { id: 51, source_subject: "SYNTHETIC-CALITRANS-QA::fixture New inbound order" };
    let row = { ...expected, id: 52 };
    await withHttp((req, res) => {
      const p = new URL(req.url ?? "/", "http://test.invalid").pathname;
      res.writeHead(p === "/api/v1/me" ? 401 : 200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(p === "/api/v1/auth/login" ? { token: "synthetic" } : { items: [row] }));
    }, async (origin) => {
      const marker = "SYNTHETIC-CALITRANS-QA::fixture";
      await expect(verifyFastApiDatabaseBinding(origin, expected, marker)).rejects.toThrow(/ID and marker/);
      row = { ...expected, source_subject: "wrong" };
      await expect(verifyFastApiDatabaseBinding(origin, expected, marker)).rejects.toThrow(/ID and marker/);
      row = expected;
      await expect(verifyFastApiDatabaseBinding(origin, expected, marker)).resolves.toBeUndefined();
    });
  });

  test("an unrelated loopback responder receives no Supabase credentials", async () => {
    let requests = 0;
    await withHttp((_req, res) => { requests++; res.end("not a project"); }, async (origin) => {
      vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", origin.origin);
      vi.stubEnv("CALITRANS_E2E_SUPABASE_ORIGIN", origin.origin);
      vi.stubEnv("CALITRANS_E2E_SUPABASE_CERT_SHA256", "A".repeat(64));
      vi.stubEnv("CALITRANS_E2E_SUPABASE_SERVICE_ROLE_KEY", "fake-service-role");
      await expect(verifySupabaseTargetIdentity(1, "fixture")).rejects.toThrow(/authorized loopback/);
      expect(requests).toBe(0);
    });
  });
});

describe("E03-B: strict certification configuration", () => {
  test("both configs resolve to zero retries and no reuse during certification", async () => {
    vi.stubEnv("CALITRANS_E2E_MOCKED_CERTIFY", "1");
    const configs = [(await import("../playwright.config")).default, (await import("../playwright.live.config")).default];
    for (const config of configs) {
      expect(config.retries).toBe(0);
      expect(config.webServer).toMatchObject({ reuseExistingServer: false });
    }
  });
});
