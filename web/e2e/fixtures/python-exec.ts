import { execFileSync } from "node:child_process";

import { disposableDsn, PYTHON_EXE, REPO_ROOT } from "./live-env";

export const PYTHON_DSN_ENV_VAR = "CALITRANS_E2E_PYTHON_DSN";
const CREDENTIAL_PATTERN = /(postgresql(?:\+psycopg2)?:\/\/)[^:@/\s]+:[^@/\s]+@/gi;

function dsnSecrets(dsn: string): string[] {
  try {
    const url = new URL(dsn);
    return [url.password, ...url.searchParams.getAll("password")];
  } catch {
    return [];
  }
}

export function sanitizeForDiagnostics(text: string, secrets: string[] = []): string {
  const forms = new Set<string>();
  for (const secret of secrets.filter(Boolean)) {
    forms.add(secret);
    let decoded = secret;
    try { decoded = decodeURIComponent(secret); } catch { /* Keep the original form. */ }
    forms.add(decoded);
    const encoded = encodeURIComponent(decoded);
    forms.add(encoded);
    forms.add(encoded.replace(/%[0-9A-F]{2}/g, (part) => part.toLowerCase()));
    forms.add(encodeURIComponent(encoded));
    forms.add(JSON.stringify(decoded).slice(1, -1));
  }
  let result = text.replace(CREDENTIAL_PATTERN, "$1***:***@");
  for (const form of [...forms].filter(Boolean).sort((a, b) => b.length - a.length)) {
    result = result.split(form).join("***");
  }
  return result;
}

export function runPython(
  args: string[],
  dsn: string,
  options: { input?: string; env?: Record<string, string | undefined>; secrets?: string[] } = {},
): string {
  const secrets = [dsn, ...dsnSecrets(dsn), ...(options.secrets ?? [])];
  try {
    return execFileSync(PYTHON_EXE, args, {
      cwd: REPO_ROOT,
      env: { ...process.env, ...options.env, [PYTHON_DSN_ENV_VAR]: dsn },
      input: options.input,
      stdio: ["pipe", "pipe", "pipe"],
    }).toString();
  } catch (error) {
    throw new Error(sanitizeForDiagnostics(error instanceof Error ? error.message : String(error), secrets));
  }
}

export function runPythonSnippet(snippet: string, dsn: string, args: string[] = []): string {
  return runPython(["-c", snippet, ...args], dsn);
}

// The checked SQLAlchemy connection is also the connection on which the
// operation runs. No second raw connection can reinterpret the DSN.
export function runDisposableSnippet(snippet: string, explicit?: string, args: string[] = []): string {
  const dsn = disposableDsn(explicit);
  const guarded = [
    "import os, sys, db_client",
    'with db_client.verified_destructive_test_connection(os.environ["CALITRANS_E2E_PYTHON_DSN"]) as checked:',
    ...snippet.split("\n").map((line) => "    " + line),
  ].join("\n");
  return runPython(["-c", guarded, ...args], dsn,
    { env: { CALITRANS_ALLOW_QA_DATA: "YES_I_UNDERSTAND_QA_DATA_ONLY" } });
}
