import { existsSync } from "node:fs";
import path from "node:path";

export const REPO_ROOT = process.env.CALITRANS_E2E_REPO_ROOT ?? path.resolve(process.cwd(), "..");
const windows = process.platform === "win32";
const localPython = path.join(REPO_ROOT, ".venv", windows ? "Scripts" : "bin", windows ? "python.exe" : "python");
export const PYTHON_EXE = process.env.CALITRANS_E2E_PYTHON_EXE ??
  (existsSync(localPython) ? localPython : windows ? "python" : "python3");

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export function disposableDsn(explicit?: string): string {
  const configured = process.env.MIGRATION_TEST_DATABASE_URL;
  if (!configured) throw new Error("MIGRATION_TEST_DATABASE_URL is not set.");
  if (!process.env.CALITRANS_DESTRUCTIVE_TEST_TOKEN) throw new Error("Disposable verification token is missing.");
  if (Object.keys(process.env).some((name) => /^CALITRANS_E2E_QA_DB_/.test(name) && process.env[name])) {
    throw new Error("Component database overrides are unsupported. Supply one disposable database URL.");
  }
  const normalize = (value: string) => value.replace(/^postgresql\+psycopg2:/, "postgresql:");
  for (const candidate of [explicit, process.env.CALITRANS_E2E_QA_PSYCOPG2_DSN, process.env.CALITRANS_E2E_QA_SQLALCHEMY_URL]) {
    if (candidate !== undefined && normalize(candidate) !== normalize(configured)) {
      throw new Error("Database DSNs disagree with the configured disposable target.");
    }
  }
  return configured;
}

export function authorizedOrigin(value: string, expected: string | undefined, protocol: string): URL {
  const invalid = () => new Error("Certification requires an explicitly authorized loopback service origin.");
  let url: URL;
  try { url = new URL(value); } catch { throw invalid(); }
  if (!expected || url.origin !== expected || url.protocol !== protocol ||
      !["127.0.0.1", "[::1]"].includes(url.hostname) || url.username || url.password ||
      url.pathname !== "/" || url.search || url.hash) {
    throw invalid();
  }
  return url;
}
