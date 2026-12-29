# LC-01B.3 design: M-01 durable command-request ledger

Canonical design record for **LC-01B.3** (command-specific retry protection) and migration **M-01**. **Design only, awaiting owner approval.** Nothing here is implemented: no migration file is in `database/` or in `scripts/run_migrations.py`'s `MIGRATION_ORDER`, and no application code changes.

- **Base:** `dcad062e4afb29c3913c4101368565f5bd9a1368` (master, PR #41 squash).
- **References:** [LC_01A_COMMAND_BOUNDARY.md](LC_01A_COMMAND_BOUNDARY.md) (sections 1, 3.2–3.4, 4, 5), [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md), PR #40 (current-account authorization) and PR #41 (exact identifiers, mandatory row revisions, migration locking).
- **Evidence:** the SQL in sections 3.2 to 3.4 was run, exactly as printed here, on disposable PostgreSQL 17.12 and 16.15 with synthetic data. All 18 checks passed on both ([evidence/lc01b3_design/](evidence/lc01b3_design/)). The script reads the SQL from this file.

Numbers are **measured** unless marked **estimated**.

## Summary

- **The ledger is not a replacement.** The repository already has durable idempotency where it matters most: EI-1A creation, movement approval, customer confirmation, worker jobs, outbox and domain-event enqueueing, and AI feedback. M-01 does not replace any of them.
- **Only three commands need a durable request ID now:**
  - `log_dispatch_communication`: a retry adds a second row.
  - `attach_load_document`: a retry adds a second document and a second stored file.
  - `mark_load_ready_to_dispatch`: the SMS key is content plus a 5-minute window, so it can suppress a legitimate resend and orphan its audit row. Since M-02, a retry after success also gets 409 and cannot learn its own outcome.
- **Everything else is already sufficient:**
  - state updates are protected by M-02 revisions, giving 409 with state;
  - the EI-1A paths have durable indexes or audit-proven retries;
  - the remaining paths are out of scope.
- **M-01 is one small new table.** It is written in the command's own transaction, after current-account authorization and before any operational lock. A committed row always carries its outcome; a failed request leaves no row. Concurrent duplicates wait on the unique key and replay the winner's outcome.
- **The migration touches no hot table.** It takes `SHARE ROW EXCLUSIVE` on `app_users` for the foreign key (measured), which every command's `FOR SHARE` account check does not conflict with (measured). It uses PR #41's bounded all-or-nothing `NOWAIT` acquisition.
- **External delivery stays a separate concern.** M-01 makes enqueueing exactly-once per request. The outbox is still at-least-once on a crash or timeout; section 4.6 proposes holding uncertain outcomes for reconciliation (owner decision D4).

## 1. Existing capability inventory

### 1.1 Durable idempotency already in place

| Mechanism | Where | What it guarantees | Reuse in M-01 |
| --- | --- | --- | --- |
| Unique `idempotency_key` + `ON CONFLICT DO NOTHING` | `outbox_events` (`database/outbox_migration.sql`, `repositories/outbox_repo.py`) | One outbox event per key; enqueue in the business transaction | **Reused.** Covered commands derive the key from the ledger row (`<event>:request:<ledger id>`) instead of a time bucket |
| Same | `domain_events` (`database/domain_events_migration.sql`, `repositories/domain_event_repo.py`) | One domain event per key | Reused unchanged |
| Same | `worker_jobs` (`database/worker_jobs_migration.sql`) | One job per key; `request_inbox_sync` buckets by sync interval | Reused unchanged; the retention purge would be a worker job |
| Unique `idempotency_key` | `operations_ai_feedback` (`database/operations_ai_feedback_idempotency_migration.sql`) | One feedback row per key | Unchanged; not a human operational command |
| `ux_loads_source_intake_id`, `ux_loads_source_intake_movement` | `loads` (`loads_source_intake_idempotency_migration.sql`, `source_movement_identity_migration.sql`) | One load per intake, or per intake and movement slot (EI-1A creation, multi-container approval) | Unchanged: already durable and audit-checked |
| Audit-proven retry | `confirm_work_item_customer` (`application/work_items/customer_confirmation.py`) | An identical retry (same customer, evidence fingerprint, actor, role that can still confirm) returns the recorded confirmation (`recorded=False`) | Unchanged. **Pattern reused:** authorize first, then compare, then replay |
| Mandatory row revisions | M-02 (PR #41): `loads`, `order_intake`, `order_intake_drafts` | Exactly one write per revision; a retry after success gets 409 with state | Unchanged. M-01 adds outcome recovery only where a 409 is not enough (section 2) |
| Current-account authorization | `application/auth/current.authorize_current` (PR #40) | First statement of every human command; account share-locked; role re-read | **Precedes every ledger lookup and replay** |
| Fenced outbox claim and finalize | `outbox_repo` claim/mark functions; `document.file.finalize` keyed by document id | A finalize happens once per document row | Unchanged |

### 1.2 Weak or missing protection

| Path | Today | Problem |
| --- | --- | --- |
| `mark_load_ready_to_dispatch` SMS | Outbox key = hash(load, phone, message, 5-minute bucket) (`_driver_dispatch_sms_idempotency_key`) | A genuine resend of the same text inside the window is silently dropped. The `dispatch_messages` row is inserted *before* the enqueue, so a dropped enqueue leaves a row in `pending_delivery` with no event (by code reading; not reproduced). Since M-02 the whole command is revision-guarded, so a retry after a lost response gets 409. The operator cannot tell whether *their* request queued the SMS |
| `log_dispatch_communication` | No key | A retry or double submit appends a second `dispatch_messages` row |
| `attach_load_document` | No key; finalize fenced per document row | A retry stages a second file and inserts a second document |
| State-update event keys | `time_bucketed_key(...)` in 4 emitters: `load.updated` (`application/loads/commands.py`), `inbox.review_status_changed` (`application/work_items/commands.py`), `load.status_changed` and `load.assignment_changed` (`services/dispatch_transition_service.py`) | Two distinct legitimate changes with the same parts inside one 5-minute window share a key, and the second event is dropped. M-02 revisions now give an exact key; **no M-01 needed** (section 6, step 4) |
| Outbox delivery | At-least-once (`services/outbox_processor.py` docstring): a crash after Twilio accepts but before `mark_delivered`, or a reclaimed stale `processing` event, sends again. A 15 s HTTP timeout is treated as failure and retried | Duplicate driver SMS possible; no reconciliation of uncertain outcomes (section 4.6) |
| Direct SMTP customer email | `services/customer_status_email_service.py`, Operations Inbox replies | Ungoverned, outside the application layer (LC_01A section 1); LC-07 |

### 1.3 Facts the design relies on (verified in code at the base)

- **Account identity.** `AuthenticatedActor.account_id` is the immutable `app_users.id` (integer `serial`). `current_account` finds the account by that id, never by email, and share-locks it (`FOR SHARE`). Accounts are never deleted by application code; only `is_active` changes (`repositories/user_repo.py`). Login does not write `app_users`.
- **No request IDs yet.** The web generates none (no `randomUUID` or `Idempotency-Key` in `web/lib` or `web/components`). It already calls `POST /api/v1/loads/{id}/communications` and `POST /api/v1/loads/{id}/documents` (`web/lib/api/useLoadWorkspace.ts`).
- **Call sites.** In Streamlit, `log_dispatch_communication` has 5 call sites in `pages_app/dispatch_board.py`. `attach_load_document` has 2 (`dispatch_board.py`, `documents.py`). `mark_load_ready_to_dispatch` has 1 (`orders_management.py`) and is not exposed by the API.
- **Unconstrained text.** `outbox_events.status` and `dispatch_messages.delivery_status` are unconstrained `text`.
- **Migration runner.** It runs only files named in `MIGRATION_ORDER`, one transaction per file, through `exec_driver_sql`. No `%` is allowed (pyformat).

## 2. Command coverage matrix

The class column follows LC_01A section 3.3: U state update, C creation, A append, X external delivery.

| Command | Class | Protection today | Durable request ID | Why |
| --- | --- | --- | --- | --- |
| `log_dispatch_communication` | A | None | **Now (LC-01B.3)** | An append cannot be proven by state; a retry must return the original row |
| `attach_load_document` | A + storage | Finalize fenced per document | **Now (LC-01B.3)** | Same; also avoids staging a second file |
| `mark_load_ready_to_dispatch` | U + X | M-02 revision (load); time-bucketed SMS key | **Now (LC-01B.3)** | Outcome recovery after a lost response; exactly one SMS enqueue per request; legitimate resends no longer suppressed |
| `transition_load`, `update_dispatch_assignment`, `update_load_fields`, `mark_load_missing_info`, `verify_load_booking`, `cancel_load`, `apply_legacy_status_update`, `save_dispatch_progress`, `mark_load_ready_for_billing`, `save_load_note` (U today) | U | Mandatory M-02 revision | No | 409 with state is the defined retry answer (LC_01A 3.2). `save_load_note` becomes an append in LC-02, and gets a request ID then |
| `close_work_item`, `update_order_draft`, `update_load_from_work_item`, `link_work_item_to_load` | U | Mandatory M-02 revisions (item and target load); EI-1A guard | No | Same. Link and update-load now return authoritative revisions (R2-P2-03) |
| `create_load_from_work_item` | C | `ux_loads_source_intake_id` + EI-1A guard + intake lock | No (sufficient) | Durable and audit-proven; unchanged |
| `approve_container_movements` | C | `ux_loads_source_intake_movement` + quantity guard + draft/intake lock | No (sufficient) | Same |
| `confirm_work_item_customer` | U | Audit-proven retry (the reference) | No (sufficient) | Same |
| `request_inbox_sync` | X (enqueue) | Worker-job key per sync interval | No (sufficient) | Coalescing, not per-request, is the intended semantics |
| Master-data upserts, Port Houston apply | U | Upsert by name; account check | No | Out of LC-01B scope |
| Manual booking (LC-04), customer status email (LC-07), `save_load_note` as append (LC-02), web ready-to-dispatch (LC-06) | C / X / A | Not built | **Yes, when built** | Same ledger, no schema change |

## 3. M-01 schema and SQL

### 3.1 Table

| Column | Type | Meaning |
| --- | --- | --- |
| `id` | `bigint` identity | Internal key; outbox keys derive from it |
| `account_id` | `integer not null references app_users(id) on delete restrict` | The immutable account that asked. Same type as `app_users.id` |
| `request_id` | `uuid not null` | Client-generated; unique **per account**: `unique (account_id, request_id)` |
| `command` | `text`, dotted lowercase name | For example `dispatch.log_communication` |
| `hash_version`, `request_hash` | `smallint`, `bytea` (32 bytes) | Canonical request hash (section 4.2). The raw parameters are never stored |
| `aggregate_type`, `aggregate_id` | `text`, `bigint` (both or neither) | For example `load`, an exact BIGINT; diagnostics and purge only, no foreign key |
| `result` | `jsonb` | The recorded outcome: identifiers, revisions, statuses only; BIGINTs as decimal strings |
| `created_at`, `completed_at` | `timestamptz` | Retention by `created_at` |

Integrity, enforced by the database and checked by the evidence script:
- identity columns are immutable;
- the outcome is written once;
- a claim cannot commit without its outcome (deferred constraint trigger);
- an account with ledger rows cannot be deleted (deactivation is the supported path);
- retention `DELETE` by age is allowed.

### 3.2 Forward SQL (`database/command_request_ledger_migration.sql`, proposed)

<!-- m01:forward -->
```sql
-- M-01: durable command-request ledger (LC-01B.3).
--
-- One row per committed command request that carries a client request id:
-- who asked (the immutable app_users.id), which request (request_id, a
-- client-generated UUID), what was asked (command + canonical request
-- hash; never the raw parameters) and what happened (result: identifiers,
-- revisions and statuses only). An exact retry returns `result`; the same
-- request id with a different hash is refused; concurrent duplicates
-- serialize on the unique key, so there is one logical outcome.
--
-- The row is inserted by the command's own transaction, after the current
-- account is authorized and before any operational lock, and completed in
-- that same transaction - so a committed row always carries its outcome
-- (checked at commit by trg_command_requests_completed), and a failed or
-- refused request leaves no row at all.
--
-- Locking (PR #41 lessons, R3/R4): the only existing table this touches is
-- app_users - the foreign key needs SHARE ROW EXCLUSIVE on it, which every
-- command's FOR SHARE account check (ROW SHARE) does not conflict with, but
-- account writes (ROW EXCLUSIVE) do. It is taken NOWAIT inside a
-- subtransaction, retried holding nothing, within one budget: lock_timeout
-- (30 s when unset) counted from the start of this transaction, checked
-- before and after every attempt, sleeps capped at what remains. Past it:
-- SQLSTATE 55P03, and the runner's per-file transaction rolls back,
-- changing nothing. The file contains no percent sign (the runner passes it
-- through psycopg's pyformat).
--
-- Idempotent: re-running it changes nothing.

-- 0. app_users, bounded, never queued -----------------------------------------
do $$
declare
    budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
    elapsed interval := interval '0';
    mark timestamptz := now();
    tick timestamptz;
    acquired boolean;
begin
    loop
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;

        acquired := false;
        begin
            lock table app_users in share row exclusive mode nowait;
            acquired := true;
        exception when lock_not_available then
            null;
        end;

        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;
        if acquired then
            return;
        end if;

        perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
    end loop;
    raise exception using
        errcode = 'lock_not_available',
        message = 'M-01: app_users was not available within ' || budget::text
            || '; nothing was changed - retry when it is idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;

-- 1. The ledger ----------------------------------------------------------------
create table if not exists command_requests (
    id bigint generated always as identity primary key,
    account_id integer not null references app_users (id) on delete restrict,
    request_id uuid not null,
    command text not null
        constraint command_requests_command_format
        check (command ~ '^[a-z][a-z0-9_]*([.][a-z][a-z0-9_]*)+$'),
    hash_version smallint not null
        constraint command_requests_hash_version_positive check (hash_version >= 1),
    request_hash bytea not null
        constraint command_requests_hash_sha256 check (octet_length(request_hash) = 32),
    aggregate_type text,
    aggregate_id bigint,
    result jsonb,
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    constraint command_requests_account_request_key unique (account_id, request_id),
    constraint command_requests_aggregate_pair check ((aggregate_type is null) = (aggregate_id is null))
);

create index if not exists idx_command_requests_created_at on command_requests (created_at);
create index if not exists idx_command_requests_aggregate on command_requests (aggregate_type, aggregate_id)
    where aggregate_id is not null;

-- 2. Identity and outcome are written once ----------------------------------------
create or replace function command_requests_guard() returns trigger
language plpgsql as $$
begin
    if new.id is distinct from old.id
       or new.account_id is distinct from old.account_id
       or new.request_id is distinct from old.request_id
       or new.command is distinct from old.command
       or new.hash_version is distinct from old.hash_version
       or new.request_hash is distinct from old.request_hash
       or new.aggregate_type is distinct from old.aggregate_type
       or new.aggregate_id is distinct from old.aggregate_id
       or new.created_at is distinct from old.created_at then
        raise exception using errcode = 'integrity_constraint_violation',
            message = 'M-01: a command request''s identity is immutable';
    end if;
    if old.result is not null or old.completed_at is not null then
        raise exception using errcode = 'integrity_constraint_violation',
            message = 'M-01: a command request''s outcome is recorded once';
    end if;
    return new;
end
$$;

drop trigger if exists trg_command_requests_guard on command_requests;
create trigger trg_command_requests_guard
    before update on command_requests
    for each row execute function command_requests_guard();

-- 3. Committed rows always carry their outcome ---------------------------------------
create or replace function command_requests_completed() returns trigger
language plpgsql as $$
declare
    final record;
begin
    -- A deferred trigger sees the row as of its event; read the row as the
    -- transaction leaves it.
    select result, completed_at into final from command_requests where id = new.id;
    if found and (final.result is null or final.completed_at is null) then
        raise exception using errcode = 'integrity_constraint_violation',
            message = 'M-01: a command request must record its outcome in the transaction that claims it';
    end if;
    return null;
end
$$;

drop trigger if exists trg_command_requests_completed on command_requests;
create constraint trigger trg_command_requests_completed
    after insert or update on command_requests
    deferrable initially deferred
    for each row execute function command_requests_completed();
```

### 3.3 Rollback (default: retain the table)

M-01 adds a table that only the new application code uses. After the application code is rolled back nothing reads or writes it, so the default rollback **keeps the data**:

<!-- m01:rollback-retain -->
```sql
begin;
delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
commit;
```

Because the forward script is idempotent, re-applying it is then a no-op. The retained rows matter. If the ledger were dropped and later re-created, a client still holding a request ID from before the drop could replay it as a *new* request. That is the same ABA hazard M-02's `row_revision_floor` guards against. Retaining the table closes it at no cost.

### 3.4 Rollback (destructive; only with written owner approval)

Dropping the table also removes its foreign-key triggers on `app_users`, which needs **`ACCESS EXCLUSIVE` on `app_users`** (measured, R1). While that lock is held, every command's account check waits. The script therefore takes both tables at once, `NOWAIT`, never upgrading from a weaker lock, and within the same bounded budget. Run it only when no requests are in flight, and only once no client can still hold a pre-drop request ID: at least the session lifetime (12 h) after the application rollback.

<!-- m01:rollback-drop -->
```sql
begin;
do $$
declare
    budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
    elapsed interval := interval '0';
    mark timestamptz := now();
    tick timestamptz;
    acquired boolean;
begin
    loop
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;

        acquired := false;
        begin
            lock table app_users, command_requests in access exclusive mode nowait;
            acquired := true;
        exception when lock_not_available then
            null;
        end;

        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;
        if acquired then
            return;
        end if;

        perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
    end loop;
    raise exception using
        errcode = 'lock_not_available',
        message = 'M-01 rollback: app_users and command_requests were not both available within ' || budget::text
            || '; nothing was changed - retry when they are idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;
drop table if exists command_requests;
drop function if exists command_requests_guard();
drop function if exists command_requests_completed();
delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
commit;
```

## 4. Transaction and replay contracts

### 4.1 Request identity

- **Format.** `request_id` is a UUID (RFC 9562; the nil UUID is refused) generated by the client **once per logical request**:
  - the web: when the dialog or form is opened, kept across retries and double clicks of that submission;
  - Streamlit: per form snapshot generation (`ui_components/revision_snapshot.py`, R2-P2-01), released with the snapshot after success.
- **Scope.** A request ID is scoped to the account (`account_id`, not the email or the session), so another account's identical ID is simply a different request (measured, L4).
- **Required where covered.** For covered commands the field is required in the API schema and the command signature, as LC-01B.2 did for revisions. A missing ID gets 422. Transport is the request body (`request_id`) by default; see D2.

### 4.2 Canonical request hash (version 1)

`request_hash = SHA-256(prefix ‖ canonical_json)`, where:

- **Prefix:** `"calitrans.command-request.v1\n" + command + "\n"`.
- **`canonical_json`** is the command's parameters **after the command's own normalization**, and is exactly what the command would write or check, for example:
  - the phone in E.164;
  - stripped driver and truck;
  - `message_type`, `direction`, `recipient` and `message_body` as stored.
- **Serialization:** JSON with sorted keys, separators `,` and `:`, UTF-8, non-ASCII kept, strings NFC.
- **Exact numbers:** identifiers and revisions as decimal strings (exact BIGINT); booleans and `null` literal; floats refused.
- **Included:** expected revisions (`expected_row_revision` and the like). A retry carries the same ones, and a different revision is a different request.
- **Files:** `{"sha256": <hex of content>, "size": <bytes>, "filename": <normalized name>, "document_type": ...}`. The content hash is computed before anything is staged.
- **Excluded:** `request_id` itself, credentials, timestamps and client metadata.

`hash_version` is stored with each row. A future canonicalization change bumps it and compares only like with like.

**Privacy rationale.** A plain hash, not an HMAC, is sufficient: the inputs are already stored in plain text in their own tables (for example `dispatch_messages`), and the ledger is readable only by the same database owner. An HMAC would add key management and rotation without protecting anything more.

### 4.3 Transaction contract (every covered command)

```
outside the transaction:  validate request_id; normalize parameters; compute request_hash (no I/O)
BEGIN
  1. authorize_current(conn, actor, permission)                 -- PR #40: first, always, even for a replay
  2. claim := INSERT INTO command_requests (...) ON CONFLICT (account_id, request_id) DO NOTHING RETURNING id
     if no row:
        row := SELECT ... WHERE account_id = :account AND request_id = :rid   -- the committed winner
        if row.command <> command OR row.hash_version <> v OR row.request_hash <> hash:
            raise RequestIdReused (422)                         -- nothing written
        return Replay(row.result)                               -- nothing written; replayed = true
  3. the command's own locks and checks, in their existing order (EI-1A, M-02 revisions, ...)
  4. operational writes + audit rows + outbox enqueue (key = '<event>:request:' || claim.id) + domain events
  5. UPDATE command_requests SET result = :outcome, completed_at = now() WHERE id = :claim
COMMIT                                                          -- all of 1-5, or none
```

- **One logical outcome.** A concurrent duplicate blocks inside step 2 on the unique key until the first transaction ends (measured, L5).
  - If the first commits, the duplicate replays its outcome.
  - If the first rolls back, the duplicate executes instead (measured, L6).
- **No deadlock.** The waiter holds only the account's `FOR SHARE` row lock and its uncommitted ledger tuple. The first transaction never needs either exclusively, because no command writes `app_users`.
- **Refusals are not recorded.** A refusal (403, 404, 409, 422) or error rolls everything back, ledger row included. A retry with the same ID re-evaluates under the current account and state. With M-02 a 409 stays a 409, because revisions only grow. Recording refusals is not proposed (D9).
- **Authorization precedes replay.** A disabled account, or one whose role lost the permission, gets 403 even for a recorded request ID, because step 1 runs first.
- **The account is enforced by the key.** Another account cannot reach the row at all. A session whose `account_id` is not an integer is refused in step 1 (PR #40 `SESSION_NOT_BOUND`).

### 4.4 Replay contract

- **What a replay returns.** The recorded outcome, deserialized into the command's normal result type, plus `replayed: true`; the API returns 200 with the same body shape. It is the outcome **as of the original commit**, not the current state.
- **Revisions.** For M-02 the recorded `row_revision` and `work_item_row_revision` are those the original write left. The web pins to them exactly as after its own write (R2-P2-03). If the record has moved on since, the next action gets 409, and the existing conflict recovery applies.
- **Exact BIGINTs.** Identifiers and revisions in `result` are decimal strings, so a load id above 2^53 round-trips exactly (measured, L1); API output keeps `BigIntIdOut` and `RevisionOut`.

### 4.5 Command-specific notes

- **`log_dispatch_communication`:** result `{"load_id", "dispatch_message_id"}`.
- **`attach_load_document`:**
  - phase 0 (its existing authorize-only transaction) also looks up the ledger, so a recorded request replays **without staging a file**, and a hash mismatch is refused before staging;
  - the write transaction claims as in 4.3; if a concurrent duplicate committed in between, the staged file is discarded (the existing `discard_staged_upload`) and the winner replayed;
  - result `{"document_id", "load_id"}`.
- **`mark_load_ready_to_dispatch`:**
  - the outbox key becomes `driver_dispatch_sms:request:<ledger id>`, replacing `_driver_dispatch_sms_idempotency_key` and its time window;
  - the `dispatch_messages` row and the event are created together, exactly once per request;
  - result `{"load_id", "row_revision", "dispatch_message_id", "sms_status"}`.
- **EI-1A paths (unchanged):** create-load, movement approval and customer confirmation keep their durable indexes and audit-proven retries. If a request ID is ever added to them, the ledger step sits *outside* those guards (after authorization, before the intake lock), which remain the inner proof.

### 4.6 External delivery and uncertain outcomes

M-01 makes **enqueueing** exactly-once per request. **Delivery** is still the outbox processor's at-least-once guarantee. The proposed reconciliation (D4) changes only the processor and needs no DDL, because the status columns are unconstrained text:

| Handler outcome | Classification | Action |
| --- | --- | --- |
| Provider accepted (message SID returned) | `delivered` | As today |
| Provider refused definitively (4xx such as an invalid number) | `failed` | Terminal, as today |
| Connection could not be established (nothing sent) | `retry` | Backoff and retry, as today |
| Read timeout, 5xx, reset after send, or a `processing` event reclaimed after a crash | **`uncertain`** | **No automatic resend.** `outbox_events.status = 'uncertain'`, `dispatch_messages.delivery_status = 'delivery_unknown'`, realtime event, operator list |

Reconciliation of an `uncertain` event can go three ways:
1. A provider lookup (for Twilio, the Messages list filtered by recipient and send time, matched on body). If the message is found, mark it delivered with its SID.
2. The operator confirms with the driver and marks it delivered.
3. The operator resends as a **new** request: a new request ID and a new message row, never an automatic duplicate.

Provider-side idempotency is **not assumed**. Twilio documents an `Idempotency-Key` error (17534, "payload mismatch"), but its page does not say whether the Messages API honours the header, so this needs verification before use (D5). SMS is disabled by default (`SMS_ENABLED`), so the change only matters once SMS is enabled. Customer email (LC-07) would use the same classification; an SMTP timeout after `DATA` is `uncertain`, reconciled through the sent message's `Message-ID`.

### 4.7 Retention, privacy and storage

- **Stored:** account id, request id, command name, a SHA-256, aggregate type and id, and the outcome's identifiers, revisions and statuses.
- **Never stored:** message bodies, phone numbers, email addresses, filenames, file content, tokens.
- **Retention:** proposed **30 days** (D3), purged daily by a worker job (existing `worker_jobs`, idempotent per day) deleting by `created_at` in batches (the index exists).
  - **Safety lower bound:**
    - A web client cannot retry a request after its session token expires (12 hours: the only issuer, `api/routers/auth.py`, uses the default in `application/auth/session_tokens.py`); it would be refused.
    - Streamlit sessions are not token-bound. But Streamlit runs the command in its own server process and releases the request ID with the form snapshot after success, so a retry after a purge would need a committed request whose result never reached the page, retried more than the retention period later.

    Any retention of at least 12 hours therefore keeps web retries safe; the 30 days also cover the Streamlit case and support and diagnostics.
  - **After a purge:** a reused ID executes as a new request.
- **Storage (estimated):** about 250 bytes per row plus about 120 bytes of index. At 500 covered requests a day, 30 days is about 15,000 rows, or roughly 6 MB.
- **Backups:** the ledger lives in the same database, so a restore keeps it consistent with the operational rows it describes.
- **Account deletion** is refused while rows exist (`ON DELETE RESTRICT`). Accounts are deactivated, not deleted; deletion is possible after the retention purge.

## 5. Migration safety assessment

PR #41's lessons, applied:

| Lesson (PR #41) | M-01 |
| --- | --- |
| Never wait while holding a lock others need (R3 deadlock) | The only existing table touched is `app_users`, taken `NOWAIT` inside a subtransaction and retried holding nothing. Nothing else is locked: measured, only `app_users` and the new table (F1) |
| One budget from the transaction's start, checked before and after every attempt, capped sleeps (R4) | Same block as M-02's forward script; refusal raises 55P03 within budget and creates nothing (measured: 0.303 s against 300 ms, F4) |
| Lock modes are measured, not assumed | Forward on `app_users`: `SHARE ROW EXCLUSIVE` and `ACCESS SHARE`. Commands' `FOR SHARE` account checks proceed while it is held (F3). Destructive rollback: `ACCESS EXCLUSIVE` on `app_users`, taken up front so it never upgrades (R1); refuses cleanly while an account check is in flight (R0) |
| Conflicts | The forward script waits only for account management writes (create, activate or deactivate, password; `repositories/user_repo.py`); login writes nothing |
| No percent sign; one runner transaction per file; idempotent re-run | Measured: 0 `%`; re-run is a no-op (F2) |
| Keep a rollback safeguard against ABA (the `row_revision_floor` lesson) | The default rollback retains the table (3.3) |
| Pooled test connections carry session settings (R4 hygiene) | The evidence script resets settings; M-01 tests must reset before and after use, as the M-02 helpers now do |
| Document and test synchronized (`tests/test_m02_record_sync.py`) | At implementation, a sync test keeps the migration file and this record's SQL identical |

**Compatibility:**
- **Lock contention.** There is no hot-table rewrite and no lock on `loads`, `order_intake`, `order_intake_drafts` or `customers`. The EI-1A lock order is unchanged.
- **Existing rows.** None are touched, and no backfill is needed.
- **Running code.** The previous application code ignores the table, so deploy order is migration first, then code. A code rollback without a schema rollback is safe.
- **Versions.** Validated on 16.15 and 17.12; the production PostgreSQL version is not assumed.
- **Permissions.** No GRANT changes: the table is owned by the migration role like every other table, and its integrity comes from triggers, not privileges.

## 6. Implementation sequence (after approval; one concern per commit)

1. **M-01 migration.** Add `database/command_request_ledger_migration.sql` (section 3.2, verbatim) and append it to `MIGRATION_ORDER` after `row_revision_migration.sql`. Tests:
   - the evidence checks converted to integration tests;
   - lock-budget tests (PR #41 T1 to T6 pattern) against an account writer;
   - the record-sync test.
2. **Ledger service.** Add `application/common/command_requests.py`: `canonical_request_hash`, `claim_or_replay(conn, actor, request_id, command, hash, aggregate)` and `record_outcome(conn, claim, result)`, plus the `RequestIdReused` → 422 mapping in `api/errors.py`. Unit tests for canonicalization (exact BIGINTs, NFC, refused floats, sorted keys, golden vectors); integration tests for 4.3.
3. **Covered commands:**
   - `log_dispatch_communication`, then `attach_load_document`, then `mark_load_ready_to_dispatch` (its outbox key from the ledger);
   - API schemas get a required `request_id`, and `generated.ts` is regenerated;
   - the web mints one ID per dialog submission;
   - Streamlit mints one per snapshot generation.

   Each comes with replay, mismatch, concurrency, authorization-before-replay, BIGINT and zero-write tests.
4. **Deterministic event keys (no M-01).** Replace the four `time_bucketed_key` uses with `<event>:<aggregate id>:<new row_revision>`, per LC_01A section 3.4 adjusted to M-02.
5. **Uncertain-delivery reconciliation (if D4 is approved).** Processor classification, `uncertain` and `delivery_unknown` statuses, an operator list, and a provider lookup (if D5 is verified).
6. **Retention purge job (after D3).**
7. **Certification.** PostgreSQL 16 and 17.12 full partitioned runs; focused ledger concurrency; web and Streamlit regressions; live browser to FastAPI; exact-head CI; independent review.

## 7. Acceptance criteria

Measured on disposable PostgreSQL 16 and 17.12 with synthetic data. "Covered" means the three commands in section 2.

| # | Criterion |
| --- | --- |
| A1 | An exact retry (same account, request ID, command and hash) returns the recorded outcome with `replayed: true`, and writes nothing: no new row in any table, no outbox, domain-event or audit row |
| A2 | The same request ID with a different hash or command is refused with 422; nothing is written |
| A3 | N concurrent duplicates (N ≥ 8, released together) produce exactly one operational write, one ledger row, one outbox event (ready-to-dispatch) and one stored file (attach). Every caller receives the same outcome |
| A4 | If the first claimant fails or rolls back, a waiting duplicate executes once and records its outcome |
| A5 | A refused request (403, 404, 409, 422) or error leaves no ledger row; a retry re-evaluates |
| A6 | A deactivated account, or one whose role lost the permission, gets 403 for a recorded request ID; the replay happens only after authorization |
| A7 | Another account using the same request ID gets an independent request; nothing of the first account's outcome is visible |
| A8 | Load ids above 2^53 and revisions round-trip exactly through the ledger, replay and API |
| A9 | M-02: replay returns the original revisions; a subsequent stale action gets 409 and the existing recovery works (web and Streamlit) |
| A10 | Ready-to-dispatch: exactly one `dispatch_messages` row and one outbox event per request; a legitimate resend (new request ID, same text) within 5 minutes is queued, not dropped |
| A11 | Attach: a replay stages no file; a concurrent loser's staged file is removed; one document and one finalize event per request |
| A12 | EI-1A create-load, movement approval and customer confirmation retries behave exactly as before (existing suites unchanged and green) |
| A13 | The migration: forward is idempotent; bounded refusal (55P03, nothing created) against an account writer; commands are not blocked by it; rollback (retain) and rollback (drop) as in sections 3.3 and 3.4; the drop refuses rather than queues; re-application succeeds |
| A14 | A committed claim without an outcome is impossible; identity and outcome immutability; account deletion refused while rows exist; retention purge deletes by age |
| A15 | The record-sync test keeps sections 3.2 to 3.4 identical to the migration file; exact-head hosted CI green; independent review by a session that did not write it |

## 8. Owner decisions required

| # | Decision | Recommendation |
| --- | --- | --- |
| D1 | Approve M-01 (section 3) and the transaction and replay contracts (section 4) | Approve |
| D2 | Request ID transport: body field `request_id` (consistent with the LC-01B.2 revision fields and generated types), or an `Idempotency-Key` header | Body field |
| D3 | Retention period and purge cadence | 30 days, daily purge |
| D4 | Uncertain external delivery: hold for reconciliation (at most one automatic send) instead of today's at-least-once automatic retry | Hold for reconciliation; implement before SMS is enabled in production |
| D5 | Verify whether the provider (Twilio Messages API) honours an idempotency key before relying on it | Verify; do not assume |
| D6 | Default rollback retains the table; drop only with separate written approval | Retain |
| D7 | `ON DELETE RESTRICT` to `app_users` (accounts are deactivated, not deleted) | Restrict |
| D8 | Scope now: the three commands in section 2; all others unchanged | Approve |
| D9 | Record only committed outcomes; refusals are re-evaluated on retry | Approve |
| D10 | Deterministic event keys (section 6, step 4) delivered in LC-01B.3 without M-01 | Approve |

Separately tracked, unchanged by this design: LC-08-SCHEMA-01, AUTH-READ-01, the remaining static coverage guard P3, backup restoration, and the legacy Streamlit inbox bypass.
