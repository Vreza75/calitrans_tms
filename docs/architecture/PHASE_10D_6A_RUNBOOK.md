# Phase 10D-6A local certification runbook

Use an isolated Linux checkout of the certified branch with Python 3.11, Node/npm, Chromium's Playwright system libraries, OpenSSL, and the managed local Docker socket. Run from the repository root. Keep local dotenv and Streamlit secrets out of this checkout. During the run, avoid starting another Next.js process from the same checkout.

## Startup, verification and shutdown

```bash
docker --host=unix:///var/run/docker.sock info --format '{{.ServerVersion}}'
python3.11 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock.txt
(cd web && npm ci && npx playwright install chromium)
.venv/bin/python scripts/certify_10d6a.py
```

The wrapper uses the selected local Docker daemon and an allowlisted subprocess environment. It creates a private run network and four run-owned containers using PostgreSQL 17, Supabase Realtime v2.177.1, PostgREST v14.5 and Nginx 1.28 Alpine. Docker assigns loopback ports for PostgreSQL and HTTPS. FastAPI receives a prebound loopback socket. Playwright starts a fresh Next.js server on a free loopback port and refuses to reuse a listener. Pull those images ahead of time if workstation downloads are slow. Set `PLAYWRIGHT_BROWSERS_PATH` before both install and run when using a custom browser cache.

The application database starts empty and receives the existing guard marker and all versioned migrations. PostgREST uses a separate login with read access only to the three selected event columns through the run's service-role JWT. Realtime has its own metadata database inside the run PostgreSQL instance. The TLS gateway exposes the exact REST event route, websocket, broadcast and tenant health. Browser Chromium trusts only the temporary public-key pin for this gateway. The Node verifier and Python publisher use the existing certificate pin and run certificate. FastAPI login uses the existing synthetic dispatcher fixture with auth bypass disabled.

The wrapper exercises the guarded sample-data seed, validate and cleanup round trip. The Playwright global setup must match the exact nonce-bearing FastAPI work item and PostgREST event. The existing Inbox smoke requires genuine websocket subscriptions and a published event followed by cross-window UI updates. One worker runs with zero retries. Reports retain scenario results with trace capture disabled.

Cleanup runs on success, failure and ordinary interrupt. The wrapper stops its browser process group and API, removes the containers and their anonymous volumes and then removes the owned network. It checks for remaining resource IDs, application listeners and the temporary key directory. Downloaded images and dependencies are reusable caches. After abnormal termination such as SIGKILL, inspect Docker resource ownership and the named run network before removing resources by their exact IDs. Avoid global prune.

Run this control, which is expected to exit with status 1 and print successful cleanup, then rerun the normal command from the same checkout for repeatability.

```bash
.venv/bin/python scripts/certify_10d6a.py --fail-after-db
.venv/bin/python scripts/certify_10d6a.py
```

## Hand-off to subsequent stages

Start each authorized browser certification session by running the command above. Extend the same guarded wrapper and existing live Playwright config with the approved case selection and account fixtures when B/C are authorized. The current entry point intentionally selects the Inbox connectivity smoke. For database constraint and concurrency suites, follow QA_PREP §10D-4R3 and run pytest on a separate verified disposable database with its own token. Run-time schema or fixture changes stay on that target. Run the 10D browser profile with fresh API/Next processes and the existing exact binding checks. Run the legacy seeder in a feature-off subprocess, then create 10D fixtures through the enabled commands in the approved stage.

### Stage C distinct-user Realtime and compliance worker

```bash
.venv/bin/python scripts/certify_10d6a.py --stage-c
```

Use the same dependency setup. The Stage C profile enables owner-operator workflows and Realtime in FastAPI, with feature-off binding fixtures. The live spec invokes the guarded, local `enqueue_compliance_alerts enqueue` and `process_worker_jobs process` commands. The existing pinned publisher fixture invokes `process_realtime_events process`. The gateway can return HTTP 503 on the broadcast route through a sentinel in a run-owned mount. The spec removes the sentinel in a finally block and the harness removes the mount with the stack. Use one Chromium worker and zero Playwright retries. The tested publisher backoff is part of the application contract.

Stage D requires separately authorized human acceptance. Persistent QA requires separate authorization.
