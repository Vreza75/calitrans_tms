import { execFileSync } from "node:child_process";

import { PYTHON_EXE, REPO_ROOT } from "./live-env";

// Phase 10D-5E Codex-review E04-B remediation: the one place every
// python -c subprocess call in this fixture tree goes through, so a
// credential (a QA DSN's password) is never passed as a command-line
// argument - visible in a process listing (`ps`/Task Manager) to any
// other process on the same machine for the subprocess's whole
// lifetime, unlike an environment variable passed only to that one
// child process - and never leaks into a thrown error's own message if
// the subprocess fails. Before this remediation, every snippet in
// qa-sample-data.ts received its DSN as `sys.argv[N]`; Node's own
// execFileSync error for a failed command embeds the full argv list it
// ran, which would have put the DSN - and its password - directly into
// any test-failure report, CI log, or Playwright trace that captured
// the thrown error.

const DSN_ENV_VAR = "CALITRANS_E2E_PYTHON_DSN";

// Matches postgresql:// or postgresql+psycopg2:// with a user:password
// pair, replacing the credential (never the host/port/database, which
// are the sanitized identity - safe to show in diagnostics). Applied to
// every string this module ever lets escape to a caller, not just a
// known-synthetic password - defense in depth, not a denylist of one
// specific value.
const CREDENTIAL_PATTERN = /(postgresql(?:\+psycopg2)?:\/\/)[^:@/\s]+:[^@/\s]+@/gi;

export function sanitizeForDiagnostics(text: string): string {
  return text.replace(CREDENTIAL_PATTERN, "$1***:***@");
}

// Runs `python -c <snippet>` with `dsn` injected via the environment
// (never argv) under the env var name the snippet itself must read -
// see runPythonSnippet's own JSDoc for the exact contract every caller
// follows. `extraArgs` carries everything else a snippet needs
// (identifiers, statuses, JSON payloads) - never a credential, so argv
// exposure for those values is an accepted, pre-existing tradeoff (same
// as this file's siblings already made for non-secret values).
export function runPythonSnippet(
  snippet: string,
  dsn: string,
  extraArgs: string[] = [],
  envOverrides: Record<string, string | undefined> = {},
): string {
  try {
    return execFileSync(PYTHON_EXE, ["-c", snippet, ...extraArgs], {
      cwd: REPO_ROOT,
      env: { ...process.env, ...envOverrides, [DSN_ENV_VAR]: dsn },
    }).toString();
  } catch (error) {
    // Node's ExecFileSyncError (and any psycopg2/SQLAlchemy traceback
    // the subprocess printed to stderr, which execFileSync folds into
    // that same error) could still carry a credential if anything
    // anywhere in the chain ever echoed the DSN back - sanitize
    // unconditionally rather than trusting every snippet never does.
    const message = error instanceof Error ? error.message : String(error);
    throw new Error(sanitizeForDiagnostics(message));
  }
}

/**
 * Every python snippet passed to runPythonSnippet must read its DSN from
 * `os.environ["CALITRANS_E2E_PYTHON_DSN"]` - never from sys.argv. This
 * constant is exported so a snippet string can reference it instead of
 * repeating the literal name.
 */
export const PYTHON_DSN_ENV_VAR = DSN_ENV_VAR;
