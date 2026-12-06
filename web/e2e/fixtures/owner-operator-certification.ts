import { expect, type APIRequestContext } from "@playwright/test";
import { disposableDsn } from "./live-env";
import { fastApiOrigin } from "./live-targets";
import { runDisposableSnippet } from "./python-exec";
import { DISPATCHER_EMAIL, DISPATCHER_PASSWORD } from "./synthetic-credentials";

export function guardedRows(sql: string, params: Record<string, number | string> = {}): unknown[] {
  return JSON.parse(runDisposableSnippet([
    "import json",
    "from sqlalchemy import text",
    "result = checked.execute(text(sys.argv[1]), json.loads(sys.argv[2]))",
    "rows = [dict(row) for row in result.mappings()] if result.returns_rows else []",
    "checked.commit()",
    "print(json.dumps(rows, default=str))",
  ].join("\n"), disposableDsn(), [sql, JSON.stringify(params)]));
}

export async function login(request: APIRequestContext, role: "manager" | "dispatcher" | "accounting") {
  const email = role === "dispatcher" ? DISPATCHER_EMAIL : `${role}.synthetic-qa@calitrans.invalid`;
  const password = role === "dispatcher" ? DISPATCHER_PASSWORD : process.env[`CERT_${role.toUpperCase()}_PASSWORD`];
  if (!password) throw new Error(`Missing run-owned ${role} credentials`);
  const response = await request.post(new URL("/api/v1/auth/login", fastApiOrigin()).href, { data: { email, password } });
  expect(response.status()).toBe(200);
  const { token } = await response.json() as { token: string };
  expect(typeof token).toBe("string");
  async function call<T>(method: string, path: string, data?: object, status = 200): Promise<T> {
    const result = await request.fetch(new URL(`/api/v1${path}`, fastApiOrigin()).href, {
      method, headers: { Authorization: `Bearer ${token}` }, data, maxRedirects: 0,
    });
    expect(result.status(), `${method} ${path}`).toBe(status);
    return result.json() as Promise<T>;
  }
  expect(await call("GET", "/me")).toMatchObject({ email, role });
  return { token, call };
}
