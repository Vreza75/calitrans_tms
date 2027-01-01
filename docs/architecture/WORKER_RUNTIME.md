# Worker Runtime (Phase 7)

## Status: closure pass complete

Phase 7 (Worker Runtime + Operations Inbox Processing Extraction) was
built across 5 reviewed batches plus a closure pass. This document
reflects final scope, not a batch-in-progress snapshot (see git history
on `feat/worker-runtime-inbox` / PR #8 for how it got here incrementally).

> **Streamlit is now a transitional client. It no longer owns the live
> Operations Inbox processing pipeline.** The "Sync Email Engine" button
> enqueues a job and returns; the actual fetch/parse/classify/match/
> persist work happens in `workers/`, runnable with zero Streamlit
> dependency.

## Runtime processes

```text
calitrans-api                  FastAPI (api/main.py, uvicorn)
calitrans-worker               scripts/process_worker_jobs.py + scripts/process_outbox.py
                                + scripts/process_realtime_events.py (Phase 9)
legacy-calitrans-streamlit     Streamlit (app.py) - transitional client
```

All three share the same `application/`, `services/`, `repositories/`,
and PostgreSQL database - one Python backend, not microservices. Nothing
in `workers/`, `repositories/worker_job_repo.py`, or
`application/inbox/` imports Streamlit (enforced by
`tests/test_backend_boundary_architecture.py`).

## Operational run mode

**How the worker actually runs in production**: `.github/workflows/
process-jobs.yml`, a GitHub Actions scheduled workflow (`cron: */5 * * *
*`, plus `workflow_dispatch` for manual runs) that executes both `python
scripts/process_worker_jobs.py process` and `python
scripts/process_outbox.py process` every 5 minutes.

This is the smallest production-appropriate mechanism given this repo's
actual deployment evidence: no Dockerfile, no Procfile, no render/fly/
railway config - only a Heroku-style `runtime.txt` (`python-3.11`) with
no matching Procfile to confirm an active worker dyno. Nothing
demonstrates a long-running second process is currently hostable, so
this uses **scheduled invocation**, not a dedicated always-on worker
loop. If the actual deployment target is later confirmed to support a
persistent process, a `calitrans-worker` loop (claim → execute →
sleep, repeating) becomes viable and this file should be updated - not
assumed now.

**Documented limitation**: GitHub Actions scheduled workflows are
best-effort, not guaranteed-on-time (GitHub's own docs: delays are
possible during high load; a schedule is disabled automatically after 60
days of repository inactivity). This is a real constraint of the
mechanism, not a bug in this implementation.

**Required repository secrets** for the workflow to function:
`DATABASE_URL` (both steps), `TWILIO_ACCOUNT_SID`/`TWILIO_AUTH_TOKEN`/
`TWILIO_FROM_NUMBER` (outbox step), `IMAP_SERVER`/`SMTP_HOST`/
`DISPATCH_YAHOO_EMAIL`/`DISPATCH_YAHOO_APP_PASSWORD`/`MARGIE_YAHOO_EMAIL`/
`MARGIE_YAHOO_APP_PASSWORD`/`ACCOUNTING_YAHOO_EMAIL`/
`ACCOUNTING_YAHOO_APP_PASSWORD` (worker-jobs step, for `inbox.sync`'s
mailbox fetch). None of these are committed anywhere in this repo.

**Concurrency**: overlapping runs are already safe, not just tolerated -
`claim_next_job`/`claim_next_pending`'s `FOR UPDATE SKIP LOCKED` means
two concurrent invocations claim different rows, never the same one
(proven by PostgreSQL-gated tests). The workflow's `concurrency:` group
exists only to avoid wasting Actions minutes on a genuinely overlapping
run, not to prevent a correctness problem.

### Scheduled inbox.sync producer (unattended sync)

The process-jobs workflow's first step runs `python scripts/
enqueue_inbox_sync.py enqueue` (needs only `DATABASE_URL`), which calls
`application/inbox/commands.py::request_scheduled_inbox_sync`. This is the
unattended counterpart of the dispatcher's "Sync Email Engine" button: it
enqueues the **same** `inbox.sync` job and reuses the entire existing
fetch/dedupe/process/retry pipeline unchanged - it does not fetch mail,
send email, create loads, or change assignments.

- **System identity, not a dispatcher.** It runs under the narrowly scoped
  actor `system:inbox-scheduler` and never calls `require_permission` -
  there is no human in the loop to authorize. `request_inbox_sync`'s
  `Permission.WORK_ITEM_MANAGE` boundary on the interactive path is
  untouched.
- **No duplicates, future runs still allowed.** Three guards, all reported as
  `status="skipped"` (never a misleading "queued"):
  - *Concurrent producers* (`worker_job_repo.try_acquire_mailbox_sync_lock`):
    a transaction-scoped PostgreSQL advisory lock keyed by the mailbox, taken
    before the read-then-write guards below. Two producers racing across an
    interval boundary would otherwise each see no active job and no existing
    key (neither insert committed yet) and enqueue two different-bucket jobs
    that are both active at once - which the per-key unique index cannot
    prevent, since the two keys differ. The lock is non-blocking (the losing
    producer skips, it does not wait) and auto-released at transaction end, so
    it never leaks on a crash and never interferes with stale-job reclaim.
  - *Overlap* (`worker_job_repo.has_active_job`): skip whenever an
    `inbox.sync` is already pending or processing, so a slow fetch never
    accumulates a backlog of redundant syncs.
  - *Same interval* (`worker_job_repo.job_exists_for_idempotency_key`): the
    idempotency key is bucketed by `INBOX_SYNC_INTERVAL_MINUTES` (default 5);
    if a job for the current window already exists in any status (including a
    completed/failed one this interval), skip. This is checked explicitly
    rather than relying on `enqueue_job`'s `ON CONFLICT (idempotency_key) DO
    UPDATE`, which is a deliberate no-op (re-sets the key to itself, returns
    the existing row's id, and **never reverts a completed/failed job to
    pending**) and would otherwise be reported as a fresh enqueue.

  The next interval gets a genuinely new job. A worker crash that leaves a
  job stuck `processing` does not block syncing forever: `process_pending`
  reclaims stale `processing` jobs (`RECLAIM_STALE_AFTER`, 15 min) back to
  `pending` and runs them, after which the next interval enqueues normally.
  Downstream, `inbox.process_message:<provider-message-id>` +
  `operations_email_already_imported` still prevent any duplicate
  `order_intake` row even if two syncs overlap.
- **Failure-isolated.** The producer step is `continue-on-error: true`, so a
  producer hiccup never blocks SMS/document/realtime processing; the final
  gate step still surfaces its outcome for visibility.
- **Cadence.** The polling frequency is the GitHub Actions cron
  (`*/5 * * * *` - every 5 minutes); that is what decides how often a sync is
  attempted. `INBOX_SYNC_INTERVAL_MINUTES` (default 5) is **not** the
  frequency - it only sets the width of the enqueue-dedup bucket. Set above 5,
  some 5-minute fires fall in the same bucket and are skipped (sync happens
  less often than the cron fires); set at or below 5, it is a no-op relative
  to the cron (each fire is already a fresh bucket). **To sync more often than
  every 5 minutes you must change the cron itself** - this value cannot make
  the producer fire faster than it is scheduled.
- **Observability.** `python scripts/enqueue_inbox_sync.py status`
  (`application/inbox/queries.py::get_inbox_sync_health`) reports last
  successful sync, last run duration, per-status backlog, and the most recent
  (already-sanitized) failure. Note that a **completed** `inbox.sync` means
  the fetch job ran and logged into at least one mailbox - not that any new
  mail existed. A total authentication/connectivity failure (zero successful
  mailbox logins) now fails the job rather than completing silently
  (`workers/inbox_handlers.py::_fetch_failure_reason`), so a broken Yahoo app
  password surfaces as `failed` + a sanitized `last_error` in this health
  view. Per-message/partial fetch errors are still counted, not failed (the
  fetch continues), and are not individually persisted - persisting fetch
  diagnostics (fetched/enqueued/errors per run) would be the next useful
  health step, deferred as it needs a storage change, not a monitoring
  platform.

## Worker loop (per invocation)

```text
reclaim_stuck_processing (claimed_at older than RECLAIM_STALE_AFTER)
        |
        v
claim (short transaction, commits immediately)
        |
        v
execute handler (no open transaction - email fetch, parsing, attachment
                  I/O, AI calls all happen here with zero DB lock held)
        |
        v
result (short transaction: mark_completed / mark_retry / mark_failed)
```

- **Claim strategy**: `FOR UPDATE SKIP LOCKED`, PostgreSQL-only (not
  SQLite-testable - see `tests/test_worker_job_repo.py`'s
  `TestPostgresWorkerJobLifecycle`, gated behind
  `MIGRATION_TEST_DATABASE_URL`, never the real `DATABASE_URL`).
- **Retry**: bounded, `MAX_ATTEMPTS = 5` (5 total attempts: initial +
  4 retries), exponential backoff (30s/60s/120s/240s/480s, capped at
  3600s). Terminal `'failed'` state requires operator action
  (`scripts/process_worker_jobs.py retry`) - never auto-retried past the
  cap. `attempt_count` counts attempts **started**: `claim_next_job`
  increments it as it claims and never claims a row already at the limit.
  An attempt that hangs or whose worker is killed still counts; recovery
  moves stuck or pending jobs at the limit to `'failed'`, and the CLI
  exits non-zero for them. Operator `retry` keeps the previous error
  behind an audit note and requires `--reset-attempts` for a job at the
  limit (TMS-WORKER-FIX-01).
- **Claim fencing**: `claimed_at` + `attempt_count` from the claim are its
  token; completion, retry and failure writes apply only while the row
  still carries both, so a worker whose claim was reclaimed or retried
  meanwhile records nothing (`superseded`).
- **Time limit**: each job runs in its own process group, limited to
  `WORKER_JOB_TIMEOUT_SECONDS` (default 120, must stay below
  `RECLAIM_STALE_AFTER`). A supervisor leads the group and kills all of
  it when the handler exits, the limit (+5s) passes or the worker
  disappears; the worker also kills the group after every job. An
  uncommitted transaction dies with its connection. `process` stops
  claiming new jobs after `--max-runtime-seconds` (default 150), and the
  workflow caps the worker step at 5 minutes so the outbox and realtime
  steps always run.
- **Stale recovery**: `claimed_at`-based (not `created_at` - a row can
  sit `'pending'` a long time across earlier retries before a given
  claim, so `created_at` is already stale by the time that claim needs
  bounding). `RECLAIM_STALE_AFTER = 15 minutes` (more conservative than
  outbox's 10 - inbox processing may involve AI/attachment work with
  less predictable latency than Twilio's fixed 15s timeout; a documented
  placeholder, not measured production data).
- **Error sanitization**: every write to `worker_jobs.last_error` passes
  through `utils.error_sanitizer` at one choke point (`workers/
  processor.py::process_one`), for both a handler's raised exception and
  its own returned failure string - proven with fake-credential
  regression tests (`tests/test_worker_processor.py`).

## Worker jobs vs. outbox events

Two distinct concepts, kept in two separate tables/modules - conflating
them was an explicit anti-goal for this phase:

| | `outbox_events` (Phase 6) | `worker_jobs` (Phase 7) |
|---|---|---|
| Represents | A business transaction committed; an external side effect must happen | Internal asynchronous work must be performed |
| Examples | `driver_dispatch_sms`, `document.file.finalize` | `inbox.sync`, `inbox.process_message` |
| Triggered by | A business command's own transaction, alongside the state it accompanies | A user request or another job, not necessarily paired with a business-state write |
| External provider involved | Usually (Twilio, filesystem) | Not necessarily |

Same schema shape (`pending -> processing -> completed/delivered`,
`claimed_at`-based stale reclaim, bounded retry with backoff,
`idempotency_key` unique constraint) because the reliability problem is
identical - proven in Phase 6, reused here rather than re-invented. Kept
as separate tables/repositories/CLIs on purpose - the GitHub Actions
workflow runs both, independently, in one scheduled invocation (see
"Operational run mode"), with `continue-on-error` so one subsystem's
failure never blocks the other's step from running.

## Schema

`database/worker_jobs_migration.sql`:

```sql
create table if not exists worker_jobs (
    id bigserial primary key,
    job_type text not null,
    aggregate_type text not null,
    aggregate_id text not null,
    payload jsonb not null default '{}'::jsonb,
    idempotency_key text not null unique,
    status text not null default 'pending',
    attempt_count integer not null default 0,
    available_at timestamptz not null default now(),
    created_at timestamptz not null default now(),
    claimed_at timestamptz,
    completed_at timestamptz,
    last_error text,
    actor text
);
```

`completed_at` (not `processed_at`, unlike `outbox_events`) - matches
this table's own terminal-success status name (`'completed'`, not
`'delivered'`, since there's no external provider confirming delivery
for most job types).

## Inbox flow

```text
Streamlit button / POST /api/v1/inbox/sync
        |
        v   request_inbox_sync (application/inbox/commands.py)
        |   Permission.WORK_ITEM_MANAGE checked first
        v
enqueue inbox.sync  ---------------------------- returns immediately
        |
        v   [worker, later]
handle_inbox_sync -> _fetch_and_enqueue_inbox_messages
        |   fetch (email_client.fetch_operations_email_sync)
        |   dedupe (operations_email_already_imported)
        |   local save by default, or verified private upload with D1 enabled
        v
enqueue inbox.process_message (one per new message)
        |
        v   [worker, later - may be the same invocation, may not be]
handle_inbox_process_message
        |   process local metadata or verify and retrieve the D1 manifest
        |   _insert_operations_email_message (unchanged pipeline:
        |     latest-body extraction, CASE-010 segmentation, parse,
        |     attachment field merge, classification/triage, load
        |     matching, persist)
        |   sync_conversation_status (best-effort, per message)
        v
Inbox work item (order_intake row), reviewable via
GET /api/v1/work-items / the Operations Inbox page
```

## Idempotency

- **`inbox.sync`**: `inbox.sync:<source>:<60s time bucket>`
  (`application/inbox/commands.py::_inbox_sync_idempotency_key`). Unlike
  the SMS dedupe key, this window exists only to collapse an accidental
  double-click into one job - syncing the same mailbox twice is
  harmless (per-message dedup happens downstream), so a request 61
  seconds later correctly gets a fresh job, not suppression.
  `_SYNC_SOURCE = "primary_mailbox"` is a constant (this system syncs
  exactly one configured mailbox today; becomes a parameter if that
  changes - not built now, YAGNI).
- **Source-message dedupe**: `operations_email_already_imported` (checked
  during fetch, against `order_intake` + an in-memory lookup built at
  the start of the fetch loop) - the same function
  `sync_operations_email_engine` always used, unchanged.
- **`inbox.process_message`**: `inbox.process_message:<provider-message-id>`
  (`_email_sync_unique_message_id`). One message, one job, forever - same
  reasoning as Phase 6B's `document_finalize:{document_id}` key, not the
  SMS-style time-bucketed key, since a provider message id is a stable,
  pre-existing unique identity. This also protects against the case the
  fetch-time dedupe check can't: two `inbox.sync` runs both fetching the
  same not-yet-imported message (nothing in `order_intake` yet to detect)
  still resolve to one `worker_jobs` row, not two (`tests/
  test_inbox_handlers.py::test_duplicate_inbox_sync_does_not_duplicate_
  process_message_jobs`, against a real SQLite DB).
- **Inbox evidence (D1)** — [durability and activation requirements](D1_INBOX_EVIDENCE.md).
  Default OFF. With D1 on, storage failures create `inbox.recover_attachment` jobs.
  Inspect failed jobs and resolve identity or configuration before manual retry.
  A retry uses the same object for the same message, part, metadata and bytes.
  Separate MIME parts retain their own filenames and references. Inline
  legacy saves still use their original within-message hash deduplication.
- **`order_intake` insert retry safety** (closure-pass fix): a reclaimed
  `inbox.process_message` job retrying after a crash between its INSERT
  committing and the job's own completion write committing used to hit
  `order_intake`'s existing unique index on `source_message_id` and
  raise - a real bug this phase introduced by adding retry on top of an
  insert that was never designed to be retried. Fixed with `ON CONFLICT
  (source_message_id) WHERE source_message_id IS NOT NULL DO NOTHING
  RETURNING id` in `_insert_operations_email_record_row` (same pattern
  as `db_client.py::add_row`'s `ux_loads_source_intake_id` handling) -
  proven safe against a real SQLite DB with the matching partial unique
  index (`tests/test_inbox_message_insert_idempotency.py`).

`enqueue_job` returns the job's `id` whether freshly inserted or already
existing for that `idempotency_key` (`ON CONFLICT ... DO UPDATE ...
RETURNING id`, the "update" being a no-op self-assignment used only to
make `RETURNING` fire on conflict too).

## Health / operational status

Minimal, per Phase 7 STEP 5 - not a monitoring platform:

- `GET /api/v1/worker/status` (`application/jobs/queries.py::
  get_worker_runtime_status`) - queue depth per status for both
  `worker_jobs` and `outbox_events`. **Reflects database state only** -
  it cannot and does not claim the external scheduled runner is
  currently alive. A growing `'pending'` count with no recent
  `'completed'`/`'delivered'` activity is the actual signal an operator
  should watch for that, not a boolean "healthy" flag this endpoint
  deliberately does not provide.
- `GET /api/v1/jobs/{job_id}` (`application/jobs/queries.py::
  get_worker_job_status`) - single job detail, safe fields only (never
  the raw `payload`; `last_error` is already sanitized at write time, no
  further processing needed at read time).
- `scripts/process_worker_jobs.py list-pending` / `list-failed` /
  `inspect <id>` - CLI equivalent, same underlying repository functions.
- GitHub Actions' own run history (Actions tab) is a free, real "last run
  succeeded/failed and when" signal - not rebuilt here.

## API endpoints (Phase 7 additions)

- `POST /api/v1/inbox/sync` - enqueue-only, `202 Accepted`. Authorizes
  (`Permission.WORK_ITEM_MANAGE`, same as the Streamlit button), enqueues
  `inbox.sync`, returns `{ok, job_id, status, reason}`. Does not fetch or
  parse email inline, does not wait for spawned `inbox.process_message`
  jobs.
- `GET /api/v1/jobs/{job_id}` - safe job status (see "Health" above).
- `GET /api/v1/worker/status` - queue depths (see "Health" above).

**Not built** (found already covered, not duplicated - see "Scope
corrections" below): `GET /api/v1/inbox` and `GET /api/v1/inbox/{id}`.
`GET /api/v1/work-items` and `GET /api/v1/work-items/{id}`
(`api/routers/work_items.py`, built in an earlier phase) already deliver
this - paginated/filtered list, detail, `/attachments`, `/conversation`,
`/draft` sub-resources.

## Live UI path: before/after

**Before Phase 7**: Streamlit button → `sync_operations_email_engine`
(inline, up to 25s blocking) → fetch, parse, CASE-010 segment, classify,
match, save attachments, persist, batch-reconcile conversation status →
render result from `st.session_state`.

**After Phase 7**: Streamlit button → `request_inbox_sync` → enqueue
`inbox.sync` → **return immediately** (`st.success("Inbox sync
queued...")`, `st.rerun()`) → \[worker, out of the request\] fetch,
dedupe, save attachments, enqueue `inbox.process_message` per message →
\[worker, out of the request\] parse, classify, match, persist, per
message.

Proven by source inspection (`tests/
test_operations_inbox_sync_button_async.py`): the button's handler
source contains `request_inbox_sync(actor=principal)` and does **not**
contain `ops.sync_operations_email_engine(`.

`sync_operations_email_engine` itself is byte-for-byte unchanged and
still used directly by `pages_app/email_imports.py`'s admin debug "Sync
Recent Mail Then Refresh This Thread" tool - kept for
compatibility/certification and because immediate feedback is the point
of that specific debugging tool, per its own docstring/comments.
Deliberately not converted.

## Business-state ownership

No business state depends solely on `st.session_state` after Phase 7:
review status, processing status, queue, owner, triage/classification,
matched load, retry/failure state, action required all live in
`order_intake`/`worker_jobs`/`outbox_events`, queryable independent of
any Streamlit session. `operations_email_sync_running` (a UI busy-flag,
not business state) was removed entirely from the button - the action
is now a fast enqueue, not a 25s blocking call, so the flag had nothing
left to guard; the job's own idempotency key already collapses
accidental double-clicks. `operations_email_import_result` (session-only
sync-result display) remains, narrowed to `{queued, job_id}` for the
main button; the admin debug page's own thread-sync button still
populates it with the full result dict from `sync_operations_email_engine`
directly - both write the same session key, so the debug page's
diagnostic JSON display shows different shapes depending on which button
ran last. Cosmetic only (`st.json()` renders either fine), not fixed -
`pages_app/email_imports.py` is explicitly out of this phase's UI scope.

## System actor

No `Role.SYSTEM`/`ActorType` enum added. `repositories/work_item_repo.py
::insert_case_event`'s `actor: str = "dispatcher"` parameter (and the
equivalent pattern elsewhere) already takes a plain string - every
caller passes it explicitly. Worker-originated writes pass
`SYSTEM_ACTOR_INBOX_WORKER = "system:inbox-worker"`
(`workers/inbox_handlers.py`) instead of a human actor's email - used on
every `inbox.process_message` job's `actor` column. No schema or
auth-model change was needed. User-triggered commands
(`request_inbox_sync`) remain fully permission-gated; only the
worker-internal continuation of already-authorized work uses the system
identity.

## Scope corrections from the original Phase 7 brief

1. **No duplicate Inbox query/detail layer.** The original brief assumed
   a green-field `application/inbox/` covering models, commands, *and*
   queries (`InboxWorkItemSummary`, `InboxWorkItemDetail`,
   `InboxQueueFilter`, `GET /api/v1/inbox` + `/{id}`). That already
   existed under `application/work_items/` + `api/routers/work_items.py`
   from an earlier phase. `application/inbox/` owns only what's
   genuinely new: triggering (`request_inbox_sync`) and processing
   (`workers/inbox_handlers.py`) the sync pipeline. Verified by identity
   check, not just convention: `tests/
   test_backend_boundary_architecture.py::
   test_streamlit_and_fastapi_share_the_same_inbox_sync_command`.
2. **Job-status/health models live in `application/jobs/`, not
   `application/inbox/`.** Worker jobs aren't Inbox-specific (future job
   types - `motive.event.process`, `communications.delivery.process` -
   aren't inbox concepts either), so `WorkerJobStatus`/
   `WorkerRuntimeStatus` and their queries got their own package rather
   than being crammed into the Inbox one.

## Genuine bug found and fixed during the closure review

Independent re-review (tracing code, not trusting prior batch summaries)
found that Phase 7's retry/reclaim layer introduced a real crash-window
risk that never existed before it: a reclaimed `inbox.process_message`
job retrying its `order_intake` INSERT after the first attempt already
committed would raise a raw unique-violation and terminal-fail, even
though the message was already correctly persisted. See "Idempotency"
above for the fix. Full Operations Inbox test suite (157+ tests) and the
full repository suite were re-run clean after the fix, plus two new
dedicated regression tests.

## Future phases (not started here)

- **Phase 8** - API Read Model + Pagination/Search/Filtering (partial -
  see `docs/architecture/API_READ_MODEL.md`).
- **Phase 9** - realtime event delivery - see `docs/architecture/
  REALTIME_EVENTS.md`. Its publisher (`scripts/process_realtime_events.py`)
  runs in the same `.github/workflows/process-jobs.yml` scheduled
  workflow as this phase's two processors, as a third independent step.
- **Phase 10** - dedicated web client (Next.js).
- Later: Motive integration.
