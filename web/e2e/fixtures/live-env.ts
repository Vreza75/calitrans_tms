import path from "node:path";

// Phase 10D-5E Codex-review E04 remediation: single source of truth for
// the live-suite's own connection settings, so qa-sample-data.ts,
// inbox-realtime.spec.ts, and live-global-setup.ts stop each hardcoding
// their own copy of the same Python interpreter path, QA Postgres DSN,
// and Supabase local-stack settings (CLAUDE.md: "Do not create
// duplicate helpers without first finding the existing implementation").
//
// Every value here is env-override-first, with the existing hardcoded
// values from before this remediation kept as the default - local
// behavior for a developer who has done nothing differently is
// unchanged. REPO_ROOT is resolved from this process's own working
// directory (Playwright always runs with cwd = web/) rather than a
// literal "C:/GitHub/calitrans_tms_postgres_upgrade_clean" path, so a
// clone at a different location or a different machine's drive letter
// no longer silently breaks every live spec that shells out to Python.
//
// "Guarded" means defaulted-and-overridable, not unauthenticated: every
// actual write still goes through scripts/sample_data.py's own existing
// CALITRANS_ALLOW_QA_DATA + CALITRANS_QA_DATABASE_IDENTITY + dataset
// allowlist gate, and every live run still goes through
// live-global-setup.ts's identity verification first. Nothing here
// weakens either gate.

export const REPO_ROOT = process.env.CALITRANS_E2E_REPO_ROOT ?? path.resolve(process.cwd(), "..");

export const PYTHON_EXE =
  process.env.CALITRANS_E2E_PYTHON_EXE ?? path.join(REPO_ROOT, ".venv", "Scripts", "python.exe");

const QA_DB_USER = process.env.CALITRANS_E2E_QA_DB_USER ?? "qa_user";
const QA_DB_PASSWORD = process.env.CALITRANS_E2E_QA_DB_PASSWORD ?? "qa_pw";
const QA_DB_HOST = process.env.CALITRANS_E2E_QA_DB_HOST ?? "127.0.0.1";
const QA_DB_PORT = process.env.CALITRANS_E2E_QA_DB_PORT ?? "5433";
const QA_DB_NAME = process.env.CALITRANS_E2E_QA_DB_NAME ?? "calitrans_qa";

export const QA_DATABASE_IDENTITY = `${QA_DB_HOST}:${QA_DB_PORT}/${QA_DB_NAME}`;
export const QA_SQLALCHEMY_URL =
  process.env.CALITRANS_E2E_QA_SQLALCHEMY_URL ??
  `postgresql+psycopg2://${QA_DB_USER}:${QA_DB_PASSWORD}@${QA_DB_HOST}:${QA_DB_PORT}/${QA_DB_NAME}`;
export const QA_PSYCOPG2_DSN =
  process.env.CALITRANS_E2E_QA_PSYCOPG2_DSN ?? `postgresql://${QA_DB_USER}:${QA_DB_PASSWORD}@${QA_DB_HOST}:${QA_DB_PORT}/${QA_DB_NAME}`;

export const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "http://127.0.0.1:64321";
// Local Supabase CLI's well-known demo service-role key (not a secret -
// see supabase/cli's own published default, and this file's own prior
// history: it was already hardcoded identically in
// inbox-realtime.spec.ts before this remediation). Override for any
// non-default local stack.
export const SUPABASE_SERVICE_ROLE_KEY =
  process.env.CALITRANS_E2E_SUPABASE_SERVICE_ROLE_KEY ??
  "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImV4cCI6MTk4MzgxMjk5Nn0.EGIM96RAZx35lJzdJsyH-qQwv8Hdp7fsn3W0YpN81IU";

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
