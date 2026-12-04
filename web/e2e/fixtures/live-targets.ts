import { readFileSync } from "node:fs";
import { request } from "node:https";
import { checkServerIdentity } from "node:tls";

import { API_BASE_URL, authorizedOrigin } from "./live-env";

export function fastApiOrigin(): URL {
  return authorizedOrigin(process.env.NEXT_PUBLIC_API_BASE_URL ?? API_BASE_URL, process.env.CALITRANS_E2E_API_ORIGIN, "http:");
}

export function supabaseTarget() {
  const url = authorizedOrigin(process.env.NEXT_PUBLIC_SUPABASE_URL ?? "", process.env.CALITRANS_E2E_SUPABASE_ORIGIN, "https:");
  const fingerprint = process.env.CALITRANS_E2E_SUPABASE_CERT_SHA256?.replaceAll(":", "").toUpperCase();
  const key = process.env.CALITRANS_E2E_SUPABASE_SERVICE_ROLE_KEY;
  if (!fingerprint || !/^[A-F0-9]{64}$/.test(fingerprint) || !key) {
    throw new Error("A project-specific TLS fingerprint and explicit Supabase service-role key are required.");
  }
  return { url, fingerprint, key, caFile: process.env.CALITRANS_E2E_SUPABASE_CA_FILE };
}

export function readSupabaseRow(path: string): Promise<unknown> {
  const { url, fingerprint, key, caFile } = supabaseTarget();
  return new Promise((resolve, reject) => {
    const destination = new URL(path, url);
    if (destination.origin !== url.origin) {
      reject(new Error("Supabase request leaves the authorized project origin."));
      return;
    }
    const req = request(destination, {
      agent: false,
      rejectUnauthorized: true,
      ...(caFile ? { ca: readFileSync(caFile) } : {}),
      checkServerIdentity: (host, cert) => checkServerIdentity(host, cert) ??
        (cert.fingerprint256.replaceAll(":", "").toUpperCase() === fingerprint ? undefined :
          new Error("Supabase certificate pin mismatch.")),
      headers: { apikey: key, Authorization: "Bearer " + key },
      signal: AbortSignal.timeout(5_000),
    }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        reject(new Error("Supabase project verification request failed."));
        return;
      }
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => { body += chunk; });
      res.on("error", () => reject(new Error("Supabase project response failed.")));
      res.on("end", () => {
        try { resolve(JSON.parse(body)); } catch { reject(new Error("Supabase verification response is not JSON.")); }
      });
    });
    req.on("error", () => reject(new Error("Supabase TLS or destination verification failed.")));
    req.end();
  });
}
