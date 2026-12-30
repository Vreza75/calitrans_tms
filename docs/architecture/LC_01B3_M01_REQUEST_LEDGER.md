# LC-01B.3 design: M-01 durable command-request ledger

Canonical design record for **LC-01B.3** (command-specific retry protection) and migration **M-01**. **Design only.** The owner recorded decisions D1 to D10 on 2026-12-29 (section 8). D1 is subject to independent design review, which this revision is prepared for. Nothing here is implemented: no migration file is in `database/` or in `scripts/run_migrations.py`'s `MIGRATION_ORDER`, and no application code changes.

**Revision 7 (LC-01B.3-M01-R7-RECOVERY-CLOSURE)** resolves the two P2 findings held against revision 6 (`6a7b0ce`), section 12. Both are reproduced at that head:
- **P2-01, in-place restoration.** A privileged in-place data restore keeps the instance fingerprint, so the restored certification looked current and close concluded "not executed" for a request that ran. Revision 7 adds no further fingerprint heuristics. It defines a **supported maintenance and restoration boundary** (section 4.11):
  - **An independently maintained marker:** each application deployment's `COMMAND_LEDGER_GENERATION` setting, outside the database, which no restore can change. It is passed on every governed call and must equal the current certification's generation.
  - **A governed six-step procedure:** invalidate (`command_ledger_invalidate`, which isolates every deployment at once), move the markers, do the maintenance, re-invalidate if needed, certify a new generation (refused while the ledger looks trusted, `P4E13`), then set the markers.
  - **Fails closed when interrupted** at any step.
  - **An explicit limit:** maintenance that skips the procedure is outside the guarantee.
- **P2-02, missing generation.** Claim and close now need the request's generation (`P4E12` when missing). An unknown or stale generation finds no absence conclusive (`P4E07`). The current generation is never inferred from the issue time. Records with no generation get read-only lookup and operator reconciliation only.

Intact-ledger (R5) behaviour is preserved: every revision-5 check and scenario passes with explicit generations. Sections 3.1, 3.2, 4.1, 4.10, 6, 7 and 8 are updated, and sections 4.11 and 12 are new.

**Revision 6 (LC-01B.3-M01-R6-RECOVERY-CLOSURE)** resolves the one P2 held against revision 5 (`b52fb62`), section 11. After ledger loss, a destructive rollback or a database restore, revision 5 still read a missing row as proof that a request never executed (reproduced on the revision-5 reference model, R6-1):
- **Certified continuity segments.** An operator certification binds the ledger to the server instance that is running and to the ledger's own tables (`command_ledger_epochs`, section 4.10). Any restart, failover, restore or re-creation changes that fingerprint, so a certification restored with the database no longer matches. Governed writes then stop (`P4E08`) until an operator certifies again. The marker can roll back with the database, but never silently.
- **Absence counts only inside the current segment.** Suppose a request ID has no row, and it was issued before the current segment's boundary or carries another segment's generation. That ID is **unverifiable**: it is never executed, never closed and never shown as "not executed" (`P4E07`). Surviving rows replay, close and look up as before, identity-checked.
- **Explicit operator reconciliation.** Clients report unverifiable requests to a queue. An operator resolves each one as `executed` or `not_executed`, with evidence. The resolution writes a closed row, so the old ID can never execute. Delivery events from an earlier segment become `uncertain` and are never sent automatically.
- **No new infrastructure.** The change is two small tables and their functions in the same M-01 migration. There is no new service, dependency or external store.

Intact-ledger behaviour is unchanged: every revision-5 validator check and contract scenario still passes. Sections 3.1 to 3.4, 4.1, 4.6, 6, 7 and 8 are updated, and sections 4.10 and 11 are new.

**Revision 5 (LC-01B.3-M01-R5-DESIGN-CLOSURE)** resolves the two findings held against revision 4 (`a661a7d`), section 10:
- **R5-1: no transaction-lifetime assumption.** Revision 4's one-hour commit deadline was a deferred constraint check, and `SET CONSTRAINTS ... IMMEDIATE` fires it early: the check passes and the transaction commits later (reproduced). Revision 5 removes the deadline and everything that relied on it. **The MVP retains every ledger row:** no automatic purge; `DELETE` and `TRUNCATE` are refused by triggers. Close is admitted at any age after issue, and serializes with an in-flight original on the unique key, not by a time bound. Purging can therefore never revive an ID, and close never reports "not executed" for a request that executed, as long as the ledger keeps its history (revision 6 handles ledger loss, section 4.10). This supersedes the 7-day retention and the 25-hour delete guard (decision R5-D1).
- **R5-2: one command identity on every path.** Revision 4's close returned whatever row held the key, so it could return another command's or another load's outcome, or acknowledge another command's close, including after waiting for a concurrent original (reproduced). Revision 5 stores the command identity, `(command, aggregate_type, aggregate_id)`, on every row (`NOT NULL`, immutable). It compares that identity in the database on claim and replay, close, repeated close and lookup: the functions `command_request_claim`, `command_request_close` and `command_request_lookup` (section 3.2, part 6; part 7 in revision 6). A mismatch is refused with `P4E05` and discloses nothing.

Everything else accepted earlier is preserved: authorization before replay, the single admission instant, the 24-hour command window and 5-minute skew, M-02 and EI-1A compatibility, and the SMS rules. Sections 3.1, 4.1, 4.3, 4.7, 6, 7 and 8 are updated; text marked *(superseded in revision 5)* is kept for the review trail.

**Revision 4 (LC-01B.3-M01-DESIGN-P2-CLOSURE, completion)** keeps every revision-3 change and closes residual gaps the probes found in it (section 9):
- *(superseded in revision 5: removed, see R5-1)* **Commit deadline (P2-01).** An admitted claim must commit within one hour of its admission instant, or the transaction fails at commit (`P4E04`). Every row that will ever exist has therefore committed by issue + 25 hours, which is what the 25-hour delete guard assumes. Revision 3 left completion time unbounded.
- **Closing an unresolved request (P2-02).** An operator who cannot reproduce the original inputs can close the request ID without any content. The close waits on the unique key for an in-flight original. It then either returns that original's committed outcome or forecloses the ID, so the original can never execute afterwards and a new action is safe. Revision 3 offered only a read-only lookup, which cannot see an in-flight original; acting on "no outcome" could execute twice.
- **SMS evidence integrity (P2-03).** A provider SID can belong to at most one internal message, and the absence of a provider match proves neither delivery nor non-delivery. Operator resolutions are enumerated and audited.

**Revision 3 (LC-01B.3-M01-DESIGN-P2-CLOSURE)** retains the owner decisions from revision 2 and closes the three independent P2 design findings: one claim-admission instant, durable unresolved-request identity, and unambiguous SMS reconciliation. No runtime change is authorized by this record.

Revision 2 (LC-01B.3-DESIGN-REVIEW) applied the owner decisions and added:
- request expiration, so that purging can never make an obsolete request ID valid, compared with compact tombstones (section 4.7);
- measured storage;
- external delivery guarantees, defined separately from command idempotency, with the Twilio capability verified (section 4.6);
- event identities for legitimate repeated actions (section 4.8);
- explicit current-account, M-02 and EI-1A compatibility (section 4.9).

- **Base:** `dcad062e4afb29c3913c4101368565f5bd9a1368` (master, PR #41 squash).
- **References:** [LC_01A_COMMAND_BOUNDARY.md](LC_01A_COMMAND_BOUNDARY.md) (sections 1, 3.2–3.4, 4, 5), [M02_ROW_REVISIONS.md](M02_ROW_REVISIONS.md), PR #40 (current-account authorization) and PR #41 (exact identifiers, mandatory row revisions, migration locking).
- **Evidence:** revision 7's SQL is read directly from sections 3.2 to 3.4 and run on disposable clusters ([evidence/lc01b3_design/](evidence/lc01b3_design/), section 12):
  - **Validator:** all 61 checks on PostgreSQL 16.15 and all 60 on 17.12. The difference is the `pg_dump`/`pg_restore` restore, which runs only where a matching `pg_dump` is installed (16.15). The checks include a privileged in-place restore inside the supported procedure, interrupted maintenance, and missing-generation negative controls.
  - **R7 probes:** both findings reproduced at `6a7b0ce`; both met by revision 7, plus the procedure-skipped limit measured. Results are identical on both versions.
  - **Contract model:** 41 scenarios.

  Earlier revisions' evidence is kept for the trail.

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
- **No request can be revived.** A request ID is a UUIDv7 that carries its issue time. The database stamps one claim-admission instant with `clock_timestamp()` and refuses a command claim outside `[issued − 5 min, issued + 24 h]`. Ledger rows are **retained**: no automatic purge, and `DELETE` and `TRUNCATE` are refused (revision 5). Neither expiry nor deletion can ever make an obsolete ID valid, and close is definitive within a certified continuity segment (sections 4.7, 4.10).
- **Recovery never guesses (revisions 6 and 7).** After a restart, failover, restore or re-created ledger, the database refuses governed writes until an operator certifies the running instance and every deployment's marker is set to the new generation. Destructive maintenance on the running instance is supported only inside a governed six-step boundary. A missing row for an ID from before a boundary, or a request without its generation, is never treated as proof of non-execution (sections 4.10, 4.11).
- **External delivery is a separate guarantee.** M-01 makes the command and its enqueue exactly-once per request. Delivery is "at most one automatic send, then reconcile" (D4, section 4.6). Twilio's documented message create has no idempotency key, so the design does not rely on one (D5, verified).

## 1. Existing capability inventory

### 1.1 Durable idempotency already in place

| Mechanism | Where | What it guarantees | Reuse in M-01 |
| --- | --- | --- | --- |
| Unique `idempotency_key` + `ON CONFLICT DO NOTHING` | `outbox_events` (`database/outbox_migration.sql`, `repositories/outbox_repo.py`) | One outbox event per key; enqueue in the business transaction | **Reused.** Covered commands derive the key from the ledger row (`<event>:request:<ledger id>`) instead of a time bucket |
| Same | `domain_events` (`database/domain_events_migration.sql`, `repositories/domain_event_repo.py`) | One domain event per key | Reused unchanged |
| Same | `worker_jobs` (`database/worker_jobs_migration.sql`) | One job per key; `request_inbox_sync` buckets by sync interval | Reused unchanged (no purge job in the revision-5 MVP) |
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
| `request_id` | `uuid not null`, **UUIDv7** (checked) | Client-generated; unique **per account**: `unique (account_id, request_id)` |
| `kind` | `text`: `command` or `closed` | `closed` marks an ID an operator closed without executing it (section 4.1); it carries no hash and no content |
| `issued_at` | `timestamptz not null` | Derived from the UUIDv7 by the database (`command_request_issued_at`), never supplied by the client |
| `command` | `text`, dotted lowercase name | For example `dispatch.log_communication` |
| `hash_version`, `request_hash` | `smallint`, `bytea` (32 bytes) | Canonical request hash (section 4.2). The raw parameters are never stored |
| `aggregate_type`, `aggregate_id` | `text not null`, `bigint not null` | Part of the **command identity** `(command, aggregate_type, aggregate_id)`, compared on every path (revision 5); for example `load` and an exact BIGINT; no foreign key |
| `generation` | `uuid not null references command_ledger_epochs(generation)` | The continuity segment the row was written in, stamped by the database (revision 6) |
| `result` | `jsonb` | The recorded outcome: identifiers, revisions, statuses only; BIGINTs as decimal strings |
| `created_at`, `completed_at` | `timestamptz` | `created_at` is the database's claim-admission `clock_timestamp()`, whatever the client sends |

Two small append-only tables support recovery (revision 6, section 4.10):
- **`command_ledger_epochs`**: one row per certification or (revision 7) invalidation, holding `kind`, `generation`, `reason`, `certified_by` (an `app_users` id), `certified_at` and `note`. It also records the fingerprint of the running instance: system identifier, WAL timeline, database OID, server start time, and the OIDs of the two tables. The newest row is the current segment. The database stamps every fingerprint column and `certified_at` itself.
- **`command_request_reconciliations`**: one report per `(account_id, request_id)`, holding the command identity the client holds and the generation it was reported in. The resolution (`executed`, `not_executed` or `record_found`) is written once, with the resolving operator, the time and the evidence.

Integrity, enforced by the database and checked by the evidence script:
- request IDs must be UUIDv7 (E1);
- a claim is accepted only from 5 minutes before to 24 hours after the ID's issue time, measured once at the database `BEFORE INSERT` admission instant (E2 to E4); `created_at` and `issued_at` are stamped by the database (E5);
- no row can ever be deleted, and `TRUNCATE` is refused (revision 5: K1, K2), so no ID is ever reopened;
- command identity `(command, aggregate_type, aggregate_id)` is stored on every row and compared on claim and replay, close, repeated close and lookup (I1 to I11);
- identity columns are immutable;
- the outcome is written once;
- a claim cannot commit without its outcome (deferred constraint trigger);
- an account with ledger rows cannot be deleted (deactivation is the supported path);
- no ledger row is written outside a certified segment (`P4E08`), and no command row is written for an ID issued before the segment's boundary (`P4E07`), whatever path inserts it (G1, G3);
- certifications are append-only and stamped from the server's own clock and fingerprint; a clock behind the ledger cannot certify (G2, G6);
- reconciliation reports are identity-checked, their resolution is written once, and they are never deleted (G9);
- revision 7: an invalidation refuses every governed write, whatever marker a deployment holds; certification is refused while the ledger looks trusted; claim and close need the request's generation and the deployment's current marker (H1 to H5);
- *(superseded in revision 5)* retention `DELETE` by age.

### 3.2 Forward SQL (`database/command_request_ledger_migration.sql`, proposed)

<!-- m01:forward -->
```sql
-- M-01: durable command-request ledger (LC-01B.3).
--
-- One row per committed command request that carries a client request id:
-- who asked (the immutable app_users.id), which request (request_id, a
-- client-generated UUIDv7), what was asked (command + canonical request
-- hash; never the raw parameters) and what happened (result: identifiers,
-- revisions and statuses only). An exact retry returns `result`; the same
-- request id with a different hash is refused; concurrent duplicates
-- serialize on the unique key, so there is one logical outcome.
--
-- Expiration (LC-01B.3-DESIGN-REVIEW): a request id is a UUIDv7, so it
-- carries the moment it was issued. A request is accepted only from 5
-- minutes before to 24 hours after that moment. The BEFORE INSERT trigger
-- stamps and checks one admission instant, including ON CONFLICT attempts;
-- application errors are mapped from its SQLSTATE before any ledger lookup.
-- (Revision 2 to 4 bounded deletion at issue + 25 hours; revision 5
-- retains every row instead - see below.) No tombstones are needed.
--
-- Revision 5 (R5 closure): no safety property depends on how long a
-- transaction lives, and no ledger row is ever deleted.
-- * Retention (MVP): rows are kept indefinitely; DELETE and TRUNCATE are
--   refused (section 3). Purging can therefore never revive an obsolete id,
--   and close never reports "not executed" for a request that executed.
--   Revision 4's one-hour commit deadline - a deferred check that
--   SET CONSTRAINTS ... IMMEDIATE runs early - and its 25-hour delete guard
--   are removed. Any future purge is a separate, owner-approved design.
-- * Close is admitted at any age after issue: it waits on the unique key
--   for an in-flight original instead of trusting a lifetime bound.
-- * Command identity - (command, aggregate_type, aggregate_id) - is stored
--   on every row and compared by the database on every path that returns or
--   acknowledges an outcome: claim/replay, close, repeated close and lookup
--   (functions in section 6). A mismatch is refused (P4E05) and discloses
--   nothing.
--
-- Revision 6 (R6 closure): a missing row is evidence only inside one
-- certified continuity segment of the ledger.
-- * A segment starts when an operator certifies the ledger on the server
--   instance that is running (command_ledger_certify). The certification
--   records that instance's fingerprint: cluster system identifier, WAL
--   timeline, database OID, server start time and the OIDs of the ledger
--   tables. Any restart, crash recovery, failover, point-in-time or snapshot
--   restore, logical restore or re-creation of the ledger changes at least
--   one of them, so a certification restored with the database no longer
--   matches: the marker cannot roll back silently. Until a new
--   certification, every governed write is refused (P4E08); reads still
--   work.
-- * A certification vouches for nothing before it. A request id issued
--   before the current segment's boundary (certification + 5 minutes, the
--   clock-skew allowance), or carrying another segment's generation, that
--   has no row is 'unverifiable': it is never executed, never closed and
--   never reported as not executed (P4E07). Rows that survived are real
--   commits and keep replaying, closing and looking up as before.
-- * Unverifiable requests are reported to an operator queue
--   (command_request_reconciliations) and resolved only by an operator, who
--   records 'executed' or 'not_executed' with evidence; the resolution also
--   writes a closed row, so the old id can never execute.
--
-- Revision 7 (R7 closure): trust also needs a marker held outside the
-- database, and every request carries its generation explicitly.
-- * Each application deployment is configured with the generation it trusts
--   (COMMAND_LEDGER_GENERATION) and passes it on every governed call as
--   p_ledger_marker. A restore cannot change that setting. Governed writes
--   need the marker to equal the current certification's generation.
-- * Destructive maintenance (an in-place restore, a data repair) is
--   supported only inside a governed boundary: command_ledger_invalidate
--   first (governed writes stop at once, for every deployment), then every
--   deployment's marker is moved away from the old generation, then the
--   maintenance, then a new certification (refused while the ledger still
--   looks trusted: P4E13), then the markers are set to the new generation.
--   A restore during the boundary can bring back the old certification, but
--   no deployment holds its generation any more.
-- * A claim or close without a request generation is refused (P4E12); an
--   unknown or stale one finds no row's absence conclusive (P4E07). Issue
--   time is only an extra bound: it can refuse, never admit. Records with no
--   generation have read-only lookup and operator reconciliation only.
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

-- 1. Continuity segments (revision 6) ---------------------------------------------
-- Append-only. The newest row is the current state: a certification opens a
-- segment, an invalidation (revision 7) closes it before maintenance. The
-- stamp trigger (section 6) takes every fingerprint column and certified_at
-- from the server itself, so a caller cannot certify a past it did not see.
create table if not exists command_ledger_epochs (
    seq integer generated always as identity primary key,
    generation uuid not null unique,
    kind text not null default 'certification'
        constraint command_ledger_epochs_kind check (kind in ('certification', 'invalidation')),
    reason text not null
        constraint command_ledger_epochs_reason
        check (reason in ('initial', 'restart', 'failover', 'restore', 'ledger_recreated', 'maintenance',
                          'data_repair')),
    certified_by integer not null references app_users (id) on delete restrict,
    certified_at timestamptz not null,
    note text not null,
    system_identifier text not null,
    timeline text not null,
    database_oid oid not null,
    server_started_at timestamptz not null,
    ledger_relid oid not null,
    epochs_relid oid not null,
    constraint command_ledger_epochs_note_present check (length(btrim(note)) > 0)
);

-- 1a. The ledger -----------------------------------------------------------------
create table if not exists command_requests (
    id bigint generated always as identity primary key,
    account_id integer not null references app_users (id) on delete restrict,
    request_id uuid not null
        constraint command_requests_request_id_v7
        check (substr(request_id::text, 15, 1) = '7' and substr(request_id::text, 20, 1) in ('8', '9', 'a', 'b')),
    issued_at timestamptz not null,
    command text not null
        constraint command_requests_command_format
        check (command ~ '^[a-z][a-z0-9_]*([.][a-z][a-z0-9_]*)+$'),
    kind text not null default 'command'
        constraint command_requests_kind check (kind in ('command', 'closed')),
    hash_version smallint
        constraint command_requests_hash_version_positive check (hash_version >= 1),
    request_hash bytea
        constraint command_requests_hash_sha256 check (octet_length(request_hash) = 32),
    aggregate_type text not null,
    aggregate_id bigint not null,
    generation uuid not null references command_ledger_epochs (generation),
    result jsonb,
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    constraint command_requests_account_request_key unique (account_id, request_id),
    constraint command_requests_hash_by_kind
        check ((kind = 'command') = (hash_version is not null and request_hash is not null)),
    constraint command_requests_claimed_in_window
        check (created_at >= issued_at - interval '5 minutes'
               and (kind = 'closed' or created_at <= issued_at + interval '24 hours')),
    constraint command_requests_aggregate_type_format check (aggregate_type ~ '^[a-z][a-z0-9_]*$')
);

create index if not exists idx_command_requests_created_at on command_requests (created_at);
create index if not exists idx_command_requests_aggregate on command_requests (aggregate_type, aggregate_id)
    where aggregate_id is not null;

-- 2. Issue time and claim time come from the id and the server clock -------------
create or replace function command_request_issued_at(request_id uuid) returns timestamptz
language sql immutable strict parallel safe as $$
    select to_timestamp(
        ('x' || lpad(substr(replace(request_id::text, '-', ''), 1, 12), 16, '0'))::bit(64)::bigint / 1000.0)
$$;

-- The inclusive bounds are a pure function so boundary tests use exactly
-- the predicate used at admission, with no wall-clock race in the test.
create or replace function command_request_window_state(issued_at timestamptz, admitted_at timestamptz)
returns text language sql immutable strict parallel safe as $$
    select case
        when admitted_at > issued_at + interval '24 hours' then 'request_expired'
        when admitted_at < issued_at - interval '5 minutes' then 'request_clock_skew'
        else 'valid'
    end
$$;

create or replace function command_requests_stamp() returns trigger
language plpgsql as $$
declare
    window_state text;
    trust record;
begin
    -- This is the single claim-admission instant, not the transaction start.
    -- BEFORE INSERT also runs for INSERT ... ON CONFLICT DO NOTHING, so an
    -- expired replay is refused before the conflict lookup.
    if substr(new.request_id::text, 15, 1) <> '7'
       or substr(new.request_id::text, 20, 1) not in ('8', '9', 'a', 'b') then
        raise exception using errcode = 'P4E03', message = 'request_id_not_uuidv7';
    end if;
    -- Revision 6: no row is written outside a certified segment, and every
    -- row records the segment it was written in.
    trust := command_ledger_trust();
    if trust.trust_state <> 'trusted' then
        raise exception using errcode = 'P4E08', message = 'ledger_uncertified', detail = trust.trust_state;
    end if;
    new.generation := trust.generation;
    new.created_at := clock_timestamp();
    new.issued_at := command_request_issued_at(new.request_id);
    window_state := command_request_window_state(new.issued_at, new.created_at);
    -- A close has no upper bound (it only resolves, never executes); the
    -- future-skew bound applies to every row.
    if window_state = 'request_expired' and new.kind = 'command' then
        raise exception using errcode = 'P4E01', message = 'request_expired';
    end if;
    if window_state = 'request_clock_skew' then
        raise exception using errcode = 'P4E02', message = 'request_clock_skew';
    end if;
    -- An execution needs an id issued inside this segment. (Close applies the
    -- same rule in command_request_close; an operator's reconciliation is the
    -- only writer of a closed row for an older id.)
    if new.kind = 'command' and new.issued_at < trust.accepting_from then
        raise exception using errcode = 'P4E07', message = 'ledger_continuity_unverifiable';
    end if;
    return new;
end
$$;

drop trigger if exists trg_command_requests_stamp on command_requests;
create trigger trg_command_requests_stamp
    before insert on command_requests
    for each row execute function command_requests_stamp();

-- 3. Retained: no row is ever deleted (MVP) ------------------------------------
create or replace function command_requests_retained() returns trigger
language plpgsql as $$
begin
    raise exception using errcode = 'integrity_constraint_violation',
        message = 'M-01: command requests are retained; deletion is not part of this design';
end
$$;

drop trigger if exists trg_command_requests_retained on command_requests;
create trigger trg_command_requests_retained
    before delete on command_requests
    for each row execute function command_requests_retained();

drop trigger if exists trg_command_requests_retained_truncate on command_requests;
create trigger trg_command_requests_retained_truncate
    before truncate on command_requests
    for each statement execute function command_requests_retained();

-- 4. Identity and outcome are written once ----------------------------------------
create or replace function command_requests_guard() returns trigger
language plpgsql as $$
begin
    if new.id is distinct from old.id
       or new.account_id is distinct from old.account_id
       or new.request_id is distinct from old.request_id
       or new.kind is distinct from old.kind
       or new.issued_at is distinct from old.issued_at
       or new.command is distinct from old.command
       or new.hash_version is distinct from old.hash_version
       or new.request_hash is distinct from old.request_hash
       or new.aggregate_type is distinct from old.aggregate_type
       or new.aggregate_id is distinct from old.aggregate_id
       or new.generation is distinct from old.generation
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

-- 5. Committed rows always carry their outcome ---------------------------------------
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

-- 6. Continuity segments: fingerprint, trust and certification (revision 6) ------------
-- What identifies the running server instance and this ledger's tables. Every
-- value changes when the instance or the tables are replaced: the start time
-- on any restart, crash recovery, failover or physical restore; the timeline
-- on promotion or point-in-time recovery; the system identifier on a new
-- cluster; the OIDs on a logical restore or a re-created ledger.
create or replace function command_ledger_fingerprint(
    out fp_system_identifier text, out fp_timeline text, out fp_database_oid oid,
    out fp_server_started_at timestamptz, out fp_ledger_relid oid, out fp_epochs_relid oid)
language plpgsql as $$
begin
    select s.system_identifier::text into fp_system_identifier from pg_control_system() s;
    fp_timeline := substr(pg_walfile_name(pg_current_wal_lsn()), 1, 8);
    select d.oid into fp_database_oid from pg_database d where d.datname = current_database();
    fp_server_started_at := pg_postmaster_start_time();
    fp_ledger_relid := to_regclass('command_requests')::oid;
    fp_epochs_relid := to_regclass('command_ledger_epochs')::oid;
end
$$;

-- trusted: the newest row is a certification made on this instance, for
-- these tables. Anything else - no certification at all, an invalidation
-- (revision 7), or a certification restored, copied or left behind by a
-- restart - is untrusted, and governed writes are refused. This is the
-- database's own view; command_request_continuity adds the deployment's
-- marker.
create or replace function command_ledger_trust(
    out trust_state text, out generation uuid, out certified_at timestamptz, out accepting_from timestamptz)
language plpgsql as $$
declare
    latest command_ledger_epochs;
    fp record;
begin
    select * into latest from command_ledger_epochs e order by e.seq desc limit 1;
    if not found then
        trust_state := 'uncertified_missing';
        return;
    end if;
    generation := latest.generation;
    certified_at := latest.certified_at;
    if latest.kind = 'invalidation' then
        trust_state := 'invalidated';
        return;
    end if;
    fp := command_ledger_fingerprint();
    -- An id that executed in an earlier segment was admitted no more than
    -- 5 minutes before its own issue time (the skew bound), and before this
    -- certification; so it was issued before certified_at + 5 minutes.
    accepting_from := latest.certified_at + interval '5 minutes';
    if fp.fp_system_identifier is distinct from latest.system_identifier
       or fp.fp_timeline is distinct from latest.timeline
       or fp.fp_database_oid is distinct from latest.database_oid
       or fp.fp_server_started_at is distinct from latest.server_started_at
       or fp.fp_ledger_relid is distinct from latest.ledger_relid
       or fp.fp_epochs_relid is distinct from latest.epochs_relid then
        trust_state := 'uncertified_boundary';
        return;
    end if;
    trust_state := 'trusted';
end
$$;

create or replace function command_ledger_epochs_stamp() returns trigger
language plpgsql as $$
declare
    fp record;
    latest_certified timestamptz;
    latest_admitted timestamptz;
begin
    fp := command_ledger_fingerprint();
    new.generation := gen_random_uuid();
    new.certified_at := clock_timestamp();
    new.system_identifier := fp.fp_system_identifier;
    new.timeline := fp.fp_timeline;
    new.database_oid := fp.fp_database_oid;
    new.server_started_at := fp.fp_server_started_at;
    new.ledger_relid := fp.fp_ledger_relid;
    new.epochs_relid := fp.fp_epochs_relid;
    -- The boundary rule compares issue times with this clock: refuse to
    -- certify on a clock behind anything the ledger has already recorded.
    select max(e.certified_at) into latest_certified from command_ledger_epochs e;
    select max(r.created_at) into latest_admitted from command_requests r;
    if new.certified_at <= latest_certified or new.certified_at <= latest_admitted then
        raise exception using errcode = 'P4E09', message = 'ledger_clock_regression';
    end if;
    return new;
end
$$;

drop trigger if exists trg_command_ledger_epochs_stamp on command_ledger_epochs;
create trigger trg_command_ledger_epochs_stamp
    before insert on command_ledger_epochs
    for each row execute function command_ledger_epochs_stamp();

create or replace function command_ledger_epochs_immutable() returns trigger
language plpgsql as $$
begin
    raise exception using errcode = 'integrity_constraint_violation',
        message = 'M-01: a ledger certification is immutable';
end
$$;

drop trigger if exists trg_command_ledger_epochs_immutable on command_ledger_epochs;
create trigger trg_command_ledger_epochs_immutable
    before update on command_ledger_epochs
    for each row execute function command_ledger_epochs_immutable();

drop trigger if exists trg_command_ledger_epochs_retained on command_ledger_epochs;
create trigger trg_command_ledger_epochs_retained
    before delete on command_ledger_epochs
    for each row execute function command_requests_retained();

drop trigger if exists trg_command_ledger_epochs_retained_truncate on command_ledger_epochs;
create trigger trg_command_ledger_epochs_retained_truncate
    before truncate on command_ledger_epochs
    for each statement execute function command_requests_retained();

-- Invalidation (revision 7) is the mandatory first step of any destructive
-- maintenance. It closes the current segment at once: every governed write,
-- from every deployment whatever its marker, is refused from its commit on.
-- It is allowed in any state. An in-place restore performed afterwards may
-- bring the old certification back; the deployments' markers, moved away
-- from the old generation in the next step, are what keep it closed.
create or replace function command_ledger_invalidate(
    p_operator_id integer, p_reason text, p_note text, p_expected_generation uuid)
returns table (generation uuid, invalidated_at timestamptz)
language plpgsql as $$
declare
    current_generation uuid;
    inserted command_ledger_epochs;
begin
    lock table command_ledger_epochs in share row exclusive mode;
    select e.generation into current_generation from command_ledger_epochs e order by e.seq desc limit 1;
    if current_generation is distinct from p_expected_generation then
        raise exception using errcode = 'P4E10', message = 'ledger_certification_conflict';
    end if;
    insert into command_ledger_epochs (kind, reason, certified_by, note)
    values ('invalidation', p_reason, p_operator_id, p_note)
    returning * into inserted;
    generation := inserted.generation;
    invalidated_at := inserted.certified_at;
    return next;
end
$$;

-- Certification opens a new segment, with a new generation, on the running
-- instance. It asserts nothing about earlier history; it is atomic, so an
-- interrupted certification leaves the ledger closed. Revision 7: it is
-- refused while the ledger still looks trusted (P4E13) - after an in-place
-- restore, too - so a new generation always follows an explicit
-- invalidation or a detected boundary. The caller names the generation it
-- reviewed (null for the first), so two operators cannot certify over each
-- other unseen.
create or replace function command_ledger_certify(
    p_operator_id integer, p_reason text, p_note text, p_expected_generation uuid)
returns table (generation uuid, certified_at timestamptz, accepting_from timestamptz)
language plpgsql as $$
declare
    current_generation uuid;
    inserted command_ledger_epochs;
begin
    lock table command_ledger_epochs in share row exclusive mode;
    select e.generation into current_generation from command_ledger_epochs e order by e.seq desc limit 1;
    if current_generation is distinct from p_expected_generation then
        raise exception using errcode = 'P4E10', message = 'ledger_certification_conflict';
    end if;
    if (command_ledger_trust()).trust_state = 'trusted' then
        raise exception using errcode = 'P4E13', message = 'ledger_invalidation_required';
    end if;
    insert into command_ledger_epochs (reason, certified_by, note)
    values (p_reason, p_operator_id, p_note)
    returning * into inserted;
    generation := inserted.generation;
    certified_at := inserted.certified_at;
    accepting_from := inserted.certified_at + interval '5 minutes';
    return next;
end
$$;

-- 7. One identity on every path that returns or acknowledges an outcome --------------
-- in_segment: no row means no execution in this segment (after waiting on the
-- unique key for an in-flight original). unverifiable: no row proves nothing
-- (unknown or stale generation, or an id issued before the boundary).
-- generation_missing: the caller supplied none. Any other value is an
-- untrusted state: the database's own, or marker_missing / marker_mismatch
-- when the deployment's marker is absent or is not the current generation.
create or replace function command_request_continuity(
    p_request_id uuid, p_request_generation uuid, p_ledger_marker uuid)
returns text
language plpgsql as $$
declare
    trust record;
begin
    trust := command_ledger_trust();
    if trust.trust_state <> 'trusted' then
        return trust.trust_state;
    end if;
    if p_ledger_marker is null then
        return 'marker_missing';
    end if;
    if p_ledger_marker <> trust.generation then
        return 'marker_mismatch';
    end if;
    if p_request_generation is null then
        return 'generation_missing';
    end if;
    -- The generation decides; the issue time can only refuse, never admit.
    if p_request_generation <> trust.generation
       or command_request_issued_at(p_request_id) < trust.accepting_from then
        return 'unverifiable';
    end if;
    return 'in_segment';
end
$$;

-- The command's own transaction calls command_request_claim after
-- authorize_current and before any operational lock. A surviving row (from
-- any segment) replays, identity-checked. Without a row, only an id from the
-- current segment may execute. A conflicting insert waits on the unique key
-- for an in-flight original; after it commits, the stored identity is
-- compared before anything is returned.
create or replace function command_request_claim(
    p_account_id integer, p_request_id uuid, p_command text, p_hash_version smallint, p_request_hash bytea,
    p_aggregate_type text, p_aggregate_id bigint, p_request_generation uuid, p_ledger_marker uuid)
returns table (request_state text, claim_id bigint, recorded_result jsonb)
language plpgsql as $$
declare
    existing command_requests;
    continuity text;
    window_state text;
begin
    if substr(p_request_id::text, 15, 1) <> '7'
       or substr(p_request_id::text, 20, 1) not in ('8', '9', 'a', 'b') then
        raise exception using errcode = 'P4E03', message = 'request_id_not_uuidv7';
    end if;
    continuity := command_request_continuity(p_request_id, p_request_generation, p_ledger_marker);
    if continuity = 'generation_missing' then
        raise exception using errcode = 'P4E12', message = 'request_generation_missing';
    end if;
    if continuity not in ('in_segment', 'unverifiable') then
        raise exception using errcode = 'P4E08', message = 'ledger_uncertified', detail = continuity;
    end if;
    window_state := command_request_window_state(command_request_issued_at(p_request_id), clock_timestamp());
    if window_state = 'request_expired' then
        raise exception using errcode = 'P4E01', message = 'request_expired';
    end if;
    if window_state = 'request_clock_skew' then
        raise exception using errcode = 'P4E02', message = 'request_clock_skew';
    end if;
    select * into existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if not found then
        if continuity = 'unverifiable' then
            raise exception using errcode = 'P4E07', message = 'ledger_continuity_unverifiable';
        end if;
        insert into command_requests (account_id, request_id, command, hash_version, request_hash,
                                      aggregate_type, aggregate_id)
        values (p_account_id, p_request_id, p_command, p_hash_version, p_request_hash, p_aggregate_type, p_aggregate_id)
        on conflict (account_id, request_id) do nothing
        returning id into claim_id;
        if claim_id is not null then
            request_state := 'claimed';
            return next;
            return;
        end if;
        select * into strict existing from command_requests cr
         where cr.account_id = p_account_id and cr.request_id = p_request_id;
    end if;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    if existing.kind = 'closed' then
        raise exception using errcode = 'P4E06', message = 'request_closed';
    end if;
    if existing.hash_version is distinct from p_hash_version
       or existing.request_hash is distinct from p_request_hash then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    request_state := 'replay';
    claim_id := existing.id;
    recorded_result := existing.result;
    return next;
end
$$;

-- Close: resolves an unresolved id without content, at any age after issue,
-- and returns an outcome only for the same identity. Without a row it is
-- definitive only for an id of the current segment.
create or replace function command_request_close(
    p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text, p_aggregate_id bigint,
    p_request_generation uuid, p_ledger_marker uuid)
returns table (request_state text, recorded_result jsonb)
language plpgsql as $$
declare
    inserted_id bigint;
    existing command_requests;
    continuity text;
begin
    if substr(p_request_id::text, 15, 1) <> '7'
       or substr(p_request_id::text, 20, 1) not in ('8', '9', 'a', 'b') then
        raise exception using errcode = 'P4E03', message = 'request_id_not_uuidv7';
    end if;
    continuity := command_request_continuity(p_request_id, p_request_generation, p_ledger_marker);
    if continuity = 'generation_missing' then
        raise exception using errcode = 'P4E12', message = 'request_generation_missing';
    end if;
    if continuity not in ('in_segment', 'unverifiable') then
        raise exception using errcode = 'P4E08', message = 'ledger_uncertified', detail = continuity;
    end if;
    if command_request_window_state(command_request_issued_at(p_request_id), clock_timestamp()) = 'request_clock_skew' then
        raise exception using errcode = 'P4E02', message = 'request_clock_skew';
    end if;
    select * into existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if not found then
        if continuity = 'unverifiable' then
            raise exception using errcode = 'P4E07', message = 'ledger_continuity_unverifiable';
        end if;
        insert into command_requests (account_id, request_id, command, kind, aggregate_type, aggregate_id,
                                      result, completed_at)
        values (p_account_id, p_request_id, p_command, 'closed', p_aggregate_type, p_aggregate_id,
                jsonb_build_object('closed', true), clock_timestamp())
        on conflict (account_id, request_id) do nothing
        returning id into inserted_id;
        if inserted_id is not null then
            request_state := 'closed';
            recorded_result := jsonb_build_object('closed', true);
            return next;
            return;
        end if;
        select * into strict existing from command_requests cr
         where cr.account_id = p_account_id and cr.request_id = p_request_id;
    end if;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    request_state := case
        when existing.kind = 'closed' and existing.result->>'reconciled' is not null then 'reconciled'
        when existing.kind = 'closed' then 'already_closed'
        else 'committed' end;
    recorded_result := existing.result;
    return next;
end
$$;

-- Lookup: read-only and available even while the ledger is uncertified (a
-- surviving row is a real commit). 'no_record' is returned only for an id of
-- the current segment with its generation and a valid marker, and is still
-- not proof (an original may be in flight); 'unverifiable' means no row can
-- be proof for this id. A legacy record with no generation (revision 7) gets
-- read-only recovery: a surviving row's outcome, otherwise 'unverifiable'.
create or replace function command_request_lookup(
    p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text, p_aggregate_id bigint,
    p_request_generation uuid default null, p_ledger_marker uuid default null)
returns table (request_state text, recorded_result jsonb)
language plpgsql stable as $$
declare
    existing command_requests;
begin
    select * into existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if not found then
        request_state := case
            when command_request_continuity(p_request_id, p_request_generation, p_ledger_marker) = 'in_segment'
            then 'no_record' else 'unverifiable' end;
        return next;
        return;
    end if;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    request_state := case
        when existing.kind = 'closed' and existing.result->>'reconciled' is not null then 'reconciled'
        when existing.kind = 'closed' then 'closed'
        else 'committed' end;
    recorded_result := existing.result;
    return next;
end
$$;

-- 8. Operator reconciliation of unverifiable requests (revision 6) -----------------
-- One report per (account, request id), carrying the identity the client
-- holds; the resolution is written once, by an operator, with evidence.
create table if not exists command_request_reconciliations (
    id bigint generated always as identity primary key,
    account_id integer not null references app_users (id) on delete restrict,
    request_id uuid not null,
    command text not null,
    aggregate_type text not null,
    aggregate_id bigint not null,
    reported_generation uuid not null references command_ledger_epochs (generation),
    reported_at timestamptz not null default clock_timestamp(),
    resolution text
        constraint command_request_reconciliations_resolution
        check (resolution in ('executed', 'not_executed', 'record_found')),
    resolved_by integer references app_users (id) on delete restrict,
    resolved_at timestamptz,
    evidence text,
    constraint command_request_reconciliations_key unique (account_id, request_id),
    constraint command_request_reconciliations_resolved_together
        check ((resolution is null) = (resolved_by is null and resolved_at is null and evidence is null)),
    constraint command_request_reconciliations_evidence_present
        check (evidence is null or length(btrim(evidence)) > 0)
);

create or replace function command_request_reconciliations_guard() returns trigger
language plpgsql as $$
begin
    if new.id is distinct from old.id
       or new.account_id is distinct from old.account_id
       or new.request_id is distinct from old.request_id
       or new.command is distinct from old.command
       or new.aggregate_type is distinct from old.aggregate_type
       or new.aggregate_id is distinct from old.aggregate_id
       or new.reported_generation is distinct from old.reported_generation
       or new.reported_at is distinct from old.reported_at
       or old.resolution is not null then
        raise exception using errcode = 'integrity_constraint_violation',
            message = 'M-01: a reconciliation''s identity is immutable and its resolution is recorded once';
    end if;
    return new;
end
$$;

drop trigger if exists trg_command_request_reconciliations_guard on command_request_reconciliations;
create trigger trg_command_request_reconciliations_guard
    before update on command_request_reconciliations
    for each row execute function command_request_reconciliations_guard();

drop trigger if exists trg_command_request_reconciliations_retained on command_request_reconciliations;
create trigger trg_command_request_reconciliations_retained
    before delete on command_request_reconciliations
    for each row execute function command_requests_retained();

drop trigger if exists trg_command_request_reconciliations_retained_truncate on command_request_reconciliations;
create trigger trg_command_request_reconciliations_retained_truncate
    before truncate on command_request_reconciliations
    for each statement execute function command_requests_retained();

-- The client reports an id that lookup, claim or close called unverifiable.
-- A surviving row or an id of the current segment is not reportable: the
-- state is returned instead, identity-checked. A legacy record may report
-- with no generation (revision 7); the deployment's marker is required.
create or replace function command_request_report_unverifiable(
    p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text, p_aggregate_id bigint,
    p_request_generation uuid, p_ledger_marker uuid)
returns table (request_state text, reconciliation_id bigint, resolution text)
language plpgsql as $$
declare
    looked record;
    report command_request_reconciliations;
begin
    if command_request_continuity(p_request_id, p_request_generation, p_ledger_marker)
       not in ('in_segment', 'unverifiable', 'generation_missing') then
        raise exception using errcode = 'P4E08', message = 'ledger_uncertified';
    end if;
    select * into looked from command_request_lookup(p_account_id, p_request_id, p_command, p_aggregate_type,
                                                     p_aggregate_id, p_request_generation, p_ledger_marker);
    if looked.request_state <> 'unverifiable' then
        request_state := looked.request_state;
        return next;
        return;
    end if;
    insert into command_request_reconciliations (account_id, request_id, command, aggregate_type, aggregate_id,
                                                 reported_generation)
    values (p_account_id, p_request_id, p_command, p_aggregate_type, p_aggregate_id,
            (command_ledger_trust()).generation)
    on conflict (account_id, request_id) do nothing
    returning id into reconciliation_id;
    select * into strict report from command_request_reconciliations rc
     where rc.account_id = p_account_id and rc.request_id = p_request_id;
    if report.command is distinct from p_command
       or report.aggregate_type is distinct from p_aggregate_type
       or report.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    request_state := 'reported';
    reconciliation_id := report.id;
    resolution := report.resolution;
    return next;
end
$$;

-- Operator resolution. The application authorizes the operator (operator
-- role, application/ boundary); the database records who resolved it. The
-- closed row waits on the unique key for any in-flight original: if a row
-- commits first, it is the answer ('record_found') and no resolution is
-- invented.
create or replace function command_request_reconcile(
    p_operator_id integer, p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text,
    p_aggregate_id bigint, p_resolution text, p_evidence text, p_ledger_marker uuid)
returns table (request_state text, recorded_result jsonb)
language plpgsql as $$
declare
    report command_request_reconciliations;
    inserted_id bigint;
    existing command_requests;
    outcome jsonb;
begin
    -- With no request generation, continuity answers 'generation_missing' exactly
    -- when the ledger is trusted and the deployment's marker is current.
    if command_request_continuity(p_request_id, null, p_ledger_marker) <> 'generation_missing' then
        raise exception using errcode = 'P4E08', message = 'ledger_uncertified';
    end if;
    if p_resolution not in ('executed', 'not_executed') or p_evidence is null or length(btrim(p_evidence)) = 0 then
        raise exception using errcode = 'invalid_parameter_value', message = 'reconciliation_needs_resolution_and_evidence';
    end if;
    select * into report from command_request_reconciliations rc
     where rc.account_id = p_account_id and rc.request_id = p_request_id
     for update;
    if not found then
        raise exception using errcode = 'P4E11', message = 'reconciliation_not_reported';
    end if;
    if report.command is distinct from p_command
       or report.aggregate_type is distinct from p_aggregate_type
       or report.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    if report.resolution is not null then
        request_state := 'already_reconciled';
        select cr.result into recorded_result from command_requests cr
         where cr.account_id = p_account_id and cr.request_id = p_request_id;
        return next;
        return;
    end if;
    outcome := jsonb_build_object('closed', true, 'reconciled', p_resolution, 'reconciliation_id', report.id::text);
    insert into command_requests (account_id, request_id, command, kind, aggregate_type, aggregate_id,
                                  result, completed_at)
    values (p_account_id, p_request_id, p_command, 'closed', p_aggregate_type, p_aggregate_id,
            outcome, clock_timestamp())
    on conflict (account_id, request_id) do nothing
    returning id into inserted_id;
    if inserted_id is not null then
        update command_request_reconciliations
           set resolution = p_resolution, resolved_by = p_operator_id, resolved_at = clock_timestamp(),
               evidence = p_evidence
         where id = report.id;
        request_state := 'reconciled';
        recorded_result := outcome;
        return next;
        return;
    end if;
    select * into strict existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    update command_request_reconciliations
       set resolution = 'record_found', resolved_by = p_operator_id, resolved_at = clock_timestamp(),
           evidence = p_evidence
     where id = report.id;
    request_state := 'record_found';
    recorded_result := existing.result;
    return next;
end
$$;
```

### 3.3 Rollback (default: retain the table)

M-01 adds a table that only the new application code uses. After the application code is rolled back nothing reads or writes it, so the default rollback **keeps the data**:

<!-- m01:rollback-retain -->
```sql
begin;
delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
commit;
```

Because the forward script is idempotent, re-applying it is then a no-op. The retained rows matter. If the ledger were dropped and later re-created, a client still holding a request ID issued in the last 24 hours could replay it as a *new* request. That is the same ABA hazard M-02's `row_revision_floor` guards against. Retaining the table closes it at no cost (D6). Expiration bounds the hazard in any case: an ID older than 24 hours is refused with or without a ledger. Revision 6 closes it completely. A re-created ledger has no certification, so it refuses every governed write. After it is certified, every ID issued before the certification is unverifiable (G1, G4).

### 3.4 Rollback (destructive; only with written owner approval)

Dropping the table also removes its foreign-key triggers on `app_users`, which needs **`ACCESS EXCLUSIVE` on `app_users`** (measured, R1). While that lock is held, every command's account check waits. The script therefore takes `app_users` and the three ledger tables at once, `NOWAIT`, never upgrading from a weaker lock, and within the same bounded budget. Run it only when no requests are in flight. *(Revision 4's 25-hour wait is no longer needed for safety: a re-created ledger refuses every pre-drop ID, as the next paragraph explains.)*

**Revision 6 consequence.** The ledger is the only record that resolves an unresolved request ID, and a drop destroys it. Revision 5 left it to procedure to send pre-drop pending operations to review. Revision 6 enforces that in the database. The drop removes the certifications with the ledger, and re-application creates both empty. Until an operator certifies (reason `ledger_recreated`), every governed write is refused (`P4E08`) and lookup answers `unverifiable`. After certification, every ID issued before it is unverifiable: never executed, never closed, only reported and reconciled by an operator (section 4.10; G1, G4; contract T2). The `TRUNCATE` trigger does not block `DROP TABLE`. This rollback remains owner-approved only.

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
            lock table app_users, command_requests, command_request_reconciliations, command_ledger_epochs
                in access exclusive mode nowait;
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
        message = 'M-01 rollback: app_users and the ledger tables were not all available within ' || budget::text
            || '; nothing was changed - retry when they are idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;
drop table if exists command_request_reconciliations;
drop table if exists command_requests;
drop table if exists command_ledger_epochs;
drop function if exists command_request_reconcile(integer, integer, uuid, text, text, bigint, text, text, uuid);
drop function if exists command_request_report_unverifiable(integer, uuid, text, text, bigint, uuid, uuid);
drop function if exists command_request_reconciliations_guard();
drop function if exists command_request_claim(integer, uuid, text, smallint, bytea, text, bigint, uuid, uuid);
drop function if exists command_request_close(integer, uuid, text, text, bigint, uuid, uuid);
drop function if exists command_request_lookup(integer, uuid, text, text, bigint, uuid, uuid);
drop function if exists command_request_continuity(uuid, uuid, uuid);
drop function if exists command_ledger_certify(integer, text, text, uuid);
drop function if exists command_ledger_invalidate(integer, text, text, uuid);
drop function if exists command_ledger_epochs_immutable();
drop function if exists command_ledger_epochs_stamp();
drop function if exists command_ledger_trust();
drop function if exists command_ledger_fingerprint();
drop function if exists command_requests_guard();
drop function if exists command_requests_completed();
drop function if exists command_requests_stamp();
drop function if exists command_requests_retained();
drop function if exists command_request_window_state(timestamptz, timestamptz);
drop function if exists command_request_issued_at(uuid);
delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
commit;
```

## 4. Transaction and replay contracts

### 4.1 Request identity and expiration

- **Format.** `request_id` is a **UUIDv7** (RFC 9562: 48-bit Unix milliseconds, version 7, variant `10`), generated by the client **once per logical request, at its first submission**, and reused unchanged for every retry of that submission.
  - **Web:** minted when the operator first presses submit, then recorded in a durable, same-origin pending-operation register before transmission. Closing a dialog, refreshing, remounting or signing in again as the same account does not discard an unresolved ID. It is not minted when a dialog opens, because the dialog can stay open for hours.
  - **Streamlit:** minted on the rerun that handles the first submit. Session state alone is insufficient: a supported Streamlit submission must retain the same minimal pending metadata in first-party browser persistence before transmission. A form reload must not turn an unresolved submission into a new ID. If that persistence is unavailable, the covered action must refuse submission with an actionable error until it is available.
  - **Helpers:** Python 3.13 (the project's runtime, measured) has no `uuid.uuid7`, and browsers' `crypto.randomUUID` produces v4, so both get a small local generator (timestamp plus `os.urandom` / `crypto.getRandomValues`). No new dependency.
- **Acceptance window (enforced).** A request is accepted only while `issued_at - 5 minutes ≤ claim_admitted_at ≤ issued_at + 24 hours`, where `issued_at` is the time inside the UUIDv7. `claim_admitted_at` is the database `clock_timestamp()` stamped in `created_at` by the `BEFORE INSERT` trigger. After current-account authorization, the application parses the ID and executes the claim statement; the trigger validates UUIDv7 first (`P4E03`, 422), then performs the **single authoritative time check**, before any conflict-row lookup. It returns SQLSTATE `P4E01` or `P4E02`, mapped to 422:
  - `request_expired` when the ID is more than 24 hours old;
  - `request_clock_skew` when the ID is more than 5 minutes ahead of the server.

  The trigger runs even on `INSERT ... ON CONFLICT DO NOTHING`: an expired ID is refused before replay lookup even if its row still exists. A transaction begun or authorized before expiry but reaching the claim after expiry is refused. A claim admitted within the window may complete afterward, with the outcome and business writes committed together. Both bounds are inclusive. Tests must cover the exact UUIDv7 millisecond at each bound and one millisecond on either side. The answer does not depend on whether a purge has run.
- **Clock skew.** Streamlit IDs use the server clock. Web IDs use the device clock, corrected by the server's time offset where the client has one. A device more than 5 minutes fast gets a clear skew refusal; one slow by up to 24 hours still works.
- **Scope.** A request ID is scoped to the account (`account_id`, not the email or the session), so another account's identical ID is simply a different request (measured, L4).
- **Required where covered.** For covered commands the field is required in the API schema and the command signature, as LC-01B.2 did for revisions; a missing or non-v7 ID gets 422. Transport is the request body field `request_id` (D2).

#### Unresolved-operation lifecycle (P2-02)

Before transmitting any of the three covered commands, the client durably records `{account_id, request_id, command, client_payload_fingerprint, aggregate_type, aggregate_id, first_submitted_at, state}`. IDs and BIGINTs are exact strings. The client fingerprint is a deterministic digest of the original transport payload (file bytes are represented by their digest and size); it binds the pending UI record to the same operator submission. It is distinct from the server's normalized canonical `request_hash` in section 4.2, which remains the authoritative replay comparison. Browser persistence contains no document bytes or names, message bodies, phone numbers, credentials or response contents. It is scoped by immutable `account_id`, never by email. A different signed-in account's UI does not show or act on it, and the server refuses its lookup; same-origin local storage is not treated as a confidentiality boundary on a shared device. Signing back in as the same current, authorized account restores it; losing authorization yields 403, including on the read-only lookup. The retention of this small client record extends through the seven-day ledger diagnostic window, or until explicit resolution, whichever comes first.

The states are **submitting**, **outcome unknown**, **committed**, **definitively refused**, **expired with outcome**, and **expired without recoverable outcome**. A network error, timeout, tab refresh, remount, dialog closure or supported same-account sign-in recovery leaves an unresolved record in **outcome unknown**; UI state must not mint a replacement ID for it. First try an authorized, account-scoped, read-only lookup by ID and original command. It is offered only for a locally retained pending record with its original client fingerprint, returns only the recorded result and status, and performs current-account authorization before reading the ledger. The server also checks the stored command; it never returns another account's outcome. If a committed result exists, show it, mark **committed** (or **expired with outcome**) and make no write. If no result exists and the ID is still valid, allow an **exact retry with the same ID** only after the operator re-enters or reselects the original inputs and the new client fingerprint equals the persisted one; the server still compares its canonical hash on replay. A file must be reselected and rehashed; no file bytes are retained. A mismatch cannot reuse the ID.

After expiry, the command endpoint always returns `request_expired` and never executes or replays. The separate read-only lookup may return a retained outcome at any later time (revision 5 retains every row); it cannot extend the write window. If no outcome is retained (including after purge), show **expired without recoverable outcome** and direct the operator to the authorized load, document, communication and audit views for manual reconciliation. Do not offer an automatic retry or silently create a new ID. An intentional new execution requires a separate, explicit operator action after reviewing the existing business record; it receives a fresh ID and is labeled as a new action, not a retry. The operator can explicitly resolve an unknown record after reconciliation; dialog closure and form reload are not resolution.

Web uses first-party same-origin persistence for this minimal record. Temporary governed Streamlit callers need equivalent first-party browser persistence before M-01 is enabled for them; `st.session_state` alone cannot meet refresh or sign-in recovery. The implementation must test both clients across refresh, remount, dialog close, sign-out and same-account sign-in. The account-scoped lookup is limited to these three covered commands and does not authorize a business mutation.

#### Closing an unresolved request (revision 4)

A read-only lookup cannot see an original that is still executing: its claim is admitted but not committed. Nor can it rule out a delayed original arriving later within the 24-hour window. Acting on "no outcome" by starting a new action could therefore execute twice. Revision 4 adds one resolution operation for the three covered commands:

- **`POST /api/v1/command-requests/{request_id}/close`** with `{command}`, no content. It authorizes the current account and the command's permissions (both permissions for ready-to-dispatch), then claims the same `(account_id, request_id)` with `kind = 'closed'`, no hash, and result `{"closed": true}`.
- **The claim waits on the unique key** for any in-flight original (measured, probe E):
  - if the original commits, the close inserts nothing and returns the original's outcome, so the operation is **committed**;
  - if the original rolls back or never arrived, the closed row commits, and the operation is **closed (not executed)**.
- **A closed ID can never execute.** An original that arrives later conflicts with the closed row, and the command returns **409 `request_closed`** with zero writes (probe F).
- **Close window (revision 5).** Closing is admitted **at any age** after issue; only the 5-minute future skew applies. It needs no time bound, because it serializes with an in-flight original on the unique key, however long that original runs. *(Revision 4 bounded it at issue + 25 hours.)* Closing was admitted until **issue + 25 hours**, one hour beyond command admission, so it can still serialize with an original admitted just before 24 hours. That original must commit within one hour of admission (`P4E04`), so after issue + 25 hours no original can still be executing.
- **Lookup is never proof of non-execution.** `no_record` may mean an original is still in flight, so only close gives a definitive answer, at any time. Ledger rows are retained, so a committed or closed row is always found.
- **Identity on every path (revision 5).** Close, repeated close, lookup and replay compare the stored `(command, aggregate_type, aggregate_id)`.
  - A different command or load gets `P4E05` (422 `request_id_reused`), with nothing returned or written; this holds after waiting for a concurrent original too.
  - A repeated close with the same identity returns `already_closed`.
  - A command claim on a closed ID with the same identity gets `P4E06` (409 `request_closed`).
- **Continuity (revisions 6 and 7).** Close, like a claim, needs a certified ledger and the deployment's current marker (`P4E08`, 503 `ledger_uncertified`), plus the request's generation (`P4E12`, 422 `request_generation_missing`; revision 7). Without a row, close is definitive only for an ID of the current continuity segment. For an older ID, or one carrying another generation, it returns `P4E07` (409 `ledger_continuity_unverifiable`) and writes nothing, and lookup answers `unverifiable`. That ID goes to operator reconciliation (section 4.10). A surviving row from any segment is answered exactly as above.

**Lifecycle states (revision 4)** add **closed (not executed)** to revision 3's states.
- **From outcome unknown,** the client tries the lookup first. Then, while the ID is still valid, either an exact retry (inputs re-entered and the fingerprint matches) or, at the operator's choice, **close**.
- **A new action is offered without extra review** only after **committed** (labeled "do again"), **definitively refused**, or **closed (not executed)**.
- **After expired without recoverable outcome,** a new action is offered only after the operator's audited review, as in revision 3.
- **Closing is the safe default** whenever the operator abandons an unknown request: it turns "unknown" into a definitive answer without storing or re-sending any content.

**Lifecycle states (revision 6)** add the following:
- **The pending record** also keeps the `generation` the server reported when the ID was minted. Revision 7 makes it mandatory for claim and close. A record with none, written earlier, gets **read-only legacy recovery**: lookup and a report for reconciliation, never claim or close (section 4.11).
- **Awaiting ledger certification:** the ledger is uncertified. The record is kept, nothing is decided, and recovery runs again after certification.
- **Needs reconciliation:** the ID is unverifiable and has been reported. The client shows the command and load and blocks a new action.
- **Reconciled (executed)** and **reconciled (not executed):** the operator's resolution. Either one allows a new action, which is labeled "do again" after the first.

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
outside the transaction:  validate request_id format; normalize parameters; compute request_hash (no I/O)
BEGIN
  1. authorize_current(conn, actor, permission)                 -- PR #40: first, always, even for a replay
     for ready-to-dispatch, authorize BOTH LOAD_READY_TO_DISPATCH and DRIVER_MESSAGE_SEND
  2. claim := INSERT INTO command_requests (...) ON CONFLICT (account_id, request_id) DO NOTHING RETURNING id
     -- the BEFORE INSERT trigger stamps and checks the authoritative admission instant;
     -- P4E01/P4E02 map to 422 before any existing-row lookup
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
- **Closed IDs and identity.** `command_request_claim` compares the stored identity first: a different command or load gets 422 `request_id_reused` (`P4E05`). A closed row of the same identity gets 409 `request_closed` (`P4E06`). Nothing is written either way. A closed ID is never replayed as a success and never executed.
- *(superseded in revision 5)* There is no commit deadline. An admitted claim may commit whenever its transaction ends, and no safety property depends on transaction lifetime or on when a deferred check runs. The completion check depends only on data, so firing it early on a claim without an outcome fails at once (Y1).
- **Two-permission command.** `mark_load_ready_to_dispatch` retains both current-account permission checks before the claim or replay; a previously issued session cannot replay after losing either capability.
- **The account is enforced by the key.** Another account cannot reach the row at all. A session whose `account_id` is not an integer is refused in step 1 (PR #40 `SESSION_NOT_BOUND`).

### 4.4 Replay contract

- **What a replay returns.** The recorded outcome, deserialized into the command's normal result type, plus `replayed: true`; the API returns 200 with the same body shape. It is the outcome **as of the original commit**, not the current state.
- **Expiry and lookup.** Replay through the command endpoint is available only within the admission window. The authorized, read-only lookup in section 4.1 may reveal a still-retained outcome after expiry without executing the command or advancing revisions. The server requires the same immutable account, current permission, request ID and command. The client requires its retained original payload fingerprint before presenting recovery or permitting a retry; the server's own canonical hash remains the replay guard. An expired request with no retained row has no recoverable ledger outcome and requires manual review before an intentional new action.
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

### 4.6 External delivery guarantees (separate from command idempotency)

Command idempotency and external delivery are different guarantees with different limits:

| # | Layer | Guarantee | Mechanism |
| --- | --- | --- | --- |
| G1 | Command | Per (account, request ID), within the acceptance window: at most one committed execution, and every retry gets that outcome | M-01 (sections 4.3, 4.4) |
| G2 | Enqueue | One committed request creates exactly one `dispatch_messages` row and one outbox event; a replay creates none | Outbox key `driver_dispatch_sms:request:<ledger id>`, in the command's transaction |
| G3 | Provider call | At most one **automatic** call per event that may have reached the provider. A call is retried automatically only when it provably did not reach the provider | Handler classification below (D4) |
| G4 | Delivery state | "Delivered" only on provider evidence (a message SID from the call or found by reconciliation) or an operator's confirmation | `dispatch_messages.delivery_status`, `provider_message_id` |
| G5 | Resend | A resend is always a **new** request (new request ID, new message row), never an automatic duplicate | Operator action through the normal command |
| G6 | Not guaranteed | End-to-end exactly-once delivery to the handset; carrier-level duplicates or losses | Out of the system's control |

Handler outcome classification (D4 approved; processor change only, no DDL, since both status columns are unconstrained text):

| Handler outcome | Classification | Action |
| --- | --- | --- |
| Provider accepted (message SID returned) | `delivered` | As today |
| Provider refused definitively (4xx such as an invalid number or opted-out recipient) | `failed` | Terminal, as today |
| Connection could not be established (nothing sent) | `retry` | Backoff and retry, as today |
| Read timeout, 5xx, reset after send, or a `processing` event reclaimed after a crash | **`uncertain`** | **No automatic resend.** `outbox_events.status = 'uncertain'`, `dispatch_messages.delivery_status = 'delivery_unknown'`, realtime event, operator list |

**Reconciliation of an `uncertain` event:**
1. **Provider lookup.** List messages filtered by recipient, sender and send date (Twilio documents `To`, `From`, `DateSent`, `DateSent<` and `DateSent>`), then compare body. These are **candidate evidence only**. Identical legitimate resends can produce the same fields. Associate a SID with this internal request only with request-specific evidence: the SID returned by this attempt, a verified provider callback carrying an approved opaque per-event correlation token, or an audited operator-provided record that uniquely establishes the association. A callback route and its signature verification require separate owner approval before use; none is assumed here. A matching body, phone and date alone, even a single returned candidate, does not establish correlation. If evidence is unavailable or ambiguous, keep `uncertain` / `delivery_unknown`; never choose the newest candidate or infer success from absence.
2. **Manual reconciliation.** Show the candidate set, internal request ID, send attempt time and available provider SIDs to an authorized operator without automatically joining them. The operator records the evidence and resolution in the audit trail. Driver confirmation may establish the operator's delivery resolution but must not assert an unproved provider SID association.
3. **Resend (G5).** Only an explicit operator decision creates a new request ID, message row and event. An uncertain event receives no second automatic provider call, including after worker reclaim or restart.

**Evidence integrity (revision 4):**
- **One SID, one message.** A provider SID is associated with at most one internal message. This is enforced by a partial unique index on `dispatch_messages (provider, provider_message_id) where provider_message_id is not null`, added in implementation step 5 (decision N3). A candidate SID already associated elsewhere is shown, but cannot be assigned again.
- **Absence proves nothing.** No provider match is evidence of neither delivery nor non-delivery: provider listings lag, and filters can miss. An `uncertain` record leaves that state only through request-specific evidence or an audited operator resolution.
- **Operator resolutions** (each records actor, time, evidence and an optional note in the audit trail):
  - `delivered_provider_proven`: a request-specific SID;
  - `delivered_operator_confirmed`: driver confirmation, with no SID asserted;
  - `not_delivered_operator_declared`: closes the event, with no automatic send;
  - `resent_as_new_request`: links the new request ID; the original stays as it was resolved or still uncertain.
- **At most one automatic call.** The outbox claim (`status = 'processing'`, committed before the handler runs) is the write-ahead marker for the provider call. A reclaimed `processing` event becomes `uncertain`, never `pending`. Automatic retry follows only a classification proving the call never reached the provider (connection not established).
- **Across a recovery boundary (revision 6).** A `pending` or `processing` event from an earlier continuity segment may already have been sent in history the restore discarded. Only events of the current trusted segment are sent automatically. Earlier ones become `uncertain` and follow these resolutions, and nothing is sent while the ledger is uncertified (section 4.10; contract T6).

**D5, Twilio capability, verified 2026-12-29 (documentation level).** Twilio's Messages resource reference (`twilio.com/docs/messaging/api/message-resource`) documents **no header parameters and no idempotency key** for creating a message. Twilio documents `Idempotency-Key` for other products, for example Conversation Orchestrator configuration operations with 24-hour retention, and third-party write-ups disagree about messages. The design therefore **does not rely on provider idempotency** for SMS. Re-check before implementing step 5; a documented key for message creation would let G3 retry uncertain sends safely. This was not tested against the live API: no credentials or production access were used.

**Synthetic contract scenarios for P2-02 and P2-03 (to become tests, not evidence of runtime behavior):**

| Scenario | Required result |
| --- | --- |
| Web submit commits, response is lost, dialog closes, page refreshes, component remounts, and the same account signs in again | The same pending ID and client fingerprint remain; authorized lookup returns the recorded outcome; zero new command writes |
| A different account signs in on the same device | Its UI hides the first account's pending operation; the server refuses lookup or retry under that account; minimal local metadata remains available for the original account's recovery |
| An unresolved upload is re-opened after refresh | No bytes or filename are persisted. Lookup is attempted first; if no outcome and still within the window, a reselected file must match the original fingerprint before the same ID is retried |
| The ID has expired while its ledger row remains | Command returns `request_expired` with zero writes; authorized read-only lookup returns its original outcome |
| The ID has expired and no row exists | The command returns `request_expired`; lookup returns `no_record` (not proof); **close** gives the definitive answer: the retained committed outcome, or `closed` (revision 5: rows are never purged) |
| Two intentional same-text SMS requests share sender, recipient and send-date filters | Both are distinct ledger and outbox events. Provider candidates alone cannot choose which SID belongs to either; both uncertain records remain unresolved until request-specific or manual evidence resolves them |
| Twilio times out after possible acceptance and the worker restarts | Event becomes `uncertain`; no automatic second send. Reconciliation either proves a unique request-specific association, records a manual resolution, or leaves it uncertain |
| Operator intentionally resends after reviewing an uncertain event | A fresh ID and event are created; the original event remains auditable and is not silently marked delivered |

Customer email (LC-07) will use the same layers. An SMTP timeout after `DATA` is `uncertain`, reconciled through the sent message's `Message-ID` in the sent folder.

### 4.7 Retention, purge safety, privacy and storage

**Revision 5 recommendation (R5-D1): retain every ledger row in the MVP.** There is no automatic purge; `DELETE` and `TRUNCATE` are refused by triggers (K1, K2). Three designs were evaluated against the requirement that nothing may depend on a maximum transaction lifetime:

| | **A. Retain, no purge (recommended MVP)** | B. Purge to tombstones after N days | C. Revision 4: commit deadline + 7-day purge |
| --- | --- | --- | --- |
| Safety assumption | None | None, if the tombstone keeps the full identity and the unique key | A maximum transaction lifetime, enforced by a deferred check that `SET CONSTRAINTS` defeats (R5-1b) |
| Close definitive at any age | Yes, the row is always there | Yes, if close and claim consult the tombstone | No: bounded at issue + 25 h; after a purge, a close could report "not executed" for an executed request |
| Expired ID revived | Never (window, and no deletion) | Never | Never, but only if the guard's lifetime bound held |
| Mechanics | Append-only table, two triggers | A compaction job keeping key and identity, nulling the outcome; an extra state everywhere | Deadline trigger, delete guard, purge job |
| Storage | Grows: 434 bytes per row measured at revision 6 (422 at revision 5); about 32 MB a year nominal, 95 MB at peak (estimated) | About 95 to 150 bytes per row after compaction | Bounded: about 0.6 to 1.8 MB |
| Rejected because | n/a | Complexity for little benefit at this volume; a future option | Unsound (R5-1) |

**Why A is safe without a lifetime bound:**
- **Command claims expire.** A command claim is refused after issue + 24 hours at the database's admission instant, whatever the transaction's age.
- **Close needs no time bound.** It is admitted at any age and waits on the unique key for any in-flight original, so its answer never depends on time.
- **No row disappears.** So "no row" plus a successful close always means "never executed", and a committed row is always found.
- **No timing escape.** The deferred completion check enforces only data (an outcome is present), so evaluating it early cannot bypass anything (Y1).

**Growth and review.** At the estimated volume, ten years is about 0.3 GB at nominal volume. Revisit when the table passes an agreed size (proposed: 1 GB) or after twelve months, whichever comes first. Any future purge is a **separate, owner-approved design** that must keep close definitive (for example option B), with its own migration review.

*(Superseded in revision 5:)* the revision 2 to 4 design below (expiration, 7-day purge, 25-hour delete guard) is kept for the review trail.

**The requirement.** Purging a ledger row must never make its request ID valid again. Two designs meet it:

| | Compact tombstones | Enforceable expiration (**recommended**) |
| --- | --- | --- |
| How | After N days, replace the full row with `(account_id, request_id)` kept indefinitely; a reused ID is refused | The ID carries its issue time (UUIDv7). The application refuses any request outside `[issued - 5 min, issued + 24 h]` before any lookup. The database refuses to claim one, and refuses to delete a row until `issued + 25 h` |
| Storage | Grows without bound: 95 bytes per request forever (measured); about 6.9 MB per year at the nominal volume (estimated) | Bounded: rows live 7 days, about 0.59 MB at the nominal volume (estimated) |
| Answer after purge | "Expired" (the outcome is gone) | "Expired", decided by the ID alone, identical before and after a purge |
| What enforces it | The tombstone's presence. Losing or truncating the tombstones reopens every old ID | Arithmetic on the immutable ID, plus a database check at claim and a delete guard. Nothing to lose |
| Client requirement | Any UUID | A UUIDv7 minted at first submission; a device clock no more than 5 minutes fast |
| Failure modes | Unbounded table; purge-to-tombstone conversion must be atomic | A badly skewed web device is refused with a clear message (Streamlit uses the server clock) |

Storage alone does not decide this: both are small at CaliTrans's volume (measured per-row sizes, estimated volumes). The decisive differences are elsewhere:
- **Enforcement.** Expiration is decided from the immutable ID at the database's claim-admission instant and enforced by its `BEFORE INSERT` trigger, including conflict attempts. Tombstones depend on a table whose loss, truncation or faulty purge would silently reopen every old ID.
- **Behaviour.** Expiration gives the same answer before and after a purge.
- **Growth.** Expiration does not grow without bound.

**Recommendation (D3, modified as requested): enforceable expiration, without tombstones.**
- **Window:** acceptance window 24 hours, maximum future skew 5 minutes.
- **Database guard:** no deletion until 25 hours after issue. A claim admitted before the 24-hour boundary may finish after it; a claim attempted after it is refused even if its transaction began earlier. The extra hour protects a normal admitted request from purge while it finishes. Revision 4 makes that hour a bound: an admitted claim must commit within one hour of admission (`P4E04`). By issue + 25 hours every row that will ever exist has committed, so the guard never races a pending commit. Revision 3's statement that a purge "cannot bypass row conflicts" did not hold, because a purge never sees an uncommitted row; the deadline replaces it.
- **Retention:** **7 days**, purged daily by a worker job (existing `worker_jobs`, idempotent per day) deleting by `created_at` in batches (the index exists).
- **Why 24 hours is enough for command replay:** web sessions last 12 hours (`application/auth/session_tokens.py`; the only issuer, `api/routers/auth.py`, uses the default), and ordinary retries happen within seconds to minutes. After 24 hours, read-only outcome lookup may still work while the ledger row is retained; it never extends command acceptance.
- **Why 7 days:** it leaves 6 days of diagnostics beyond the guard. The permanent operational record is the business tables and their audit rows, not the ledger.
- **Changing the window** changes the table's check constraint and guard, which is a migration on purpose. The purge horizon is a job setting that must stay at least 25 hours (the guard enforces the floor; P2, P3).

**Storage.**
- **Measured:** 434 bytes per ledger row at revision 6, which adds the `generation` column (422 at revisions 4 and 5 with the `kind` column; revision 3 measured 394 to 410), including its four indexes (primary key, unique key, `created_at`, aggregate), over 20,000 representative ready-to-dispatch rows. A compact tombstone with its primary key costs 95 bytes. The footprint estimates below are rounded.
- **Volume (estimated):** CaliTrans runs 10 to 20 drivers with one dispatcher. Assume 20 to 60 loads a day. Each load gives one ready-to-dispatch, about 2 to 5 logged communications and 1 to 3 documents, so about 200 covered requests a day nominally, up to about 600 at peak.
- **Footprint (estimated):**

| Retention | Nominal (200/day) | Peak (600/day) |
| --- | --- | --- |
| **Ledger, retained (revision 6), per year** | **31.7 MB** | **95.0 MB** |
| Ledger, 7 days (revision 2 to 4) | 0.59 MB | 1.8 MB |
| Ledger, 30 days (for comparison) | 2.5 MB | 7.6 MB |
| Tombstones, per year (not recommended) | 6.9 MB | 20.8 MB |

**Privacy.**
- **Stored:** account id, request id, its issue time, command name, a SHA-256, aggregate type and id, and the outcome's identifiers, revisions and statuses.
- **Never stored:** message bodies, phone numbers, email addresses, filenames, file content, tokens.
- **Plain hash:** a plain hash is sufficient (section 4.2).
- **Backups:** the ledger lives in the same database, so a restore keeps it consistent with the operational rows it describes. Because new claims depend on the ID's age at admission, a restore cannot revive an ID older than 24 hours either. A restored ledger may no longer contain a recent committed outcome; recovery must report that uncertainty rather than mint a replacement ID automatically. Revision 6 enforces this: a restored ledger is uncertified until an operator certifies it, and every ID from before that certification without a row goes to operator reconciliation (section 4.10).
- **Account deletion** is refused while rows exist (`ON DELETE RESTRICT`, D7). With retained rows (revision 5), an account that ever made a covered request is deactivated, never deleted, which matches today's practice.

### 4.8 Event identities for legitimate repeated actions (D10)

Every event key names the **occurrence** it describes, never a time window:

| Event | Today | Proposed key | Why repeats stay distinct and retries do not |
| --- | --- | --- | --- |
| `load.updated` | `time_bucketed_key("load.updated", load, fields)` | `load.updated:<load id>:r<row_revision after the write>` | Every committed write gets a new revision (M-02, atomic trigger). A retry after success gets 409 and emits nothing |
| `load.status_changed` | `time_bucketed_key(..., old, new)` | `load.status_changed:<load id>:r<row_revision after the write>` | A→B, B→A, A→B inside five minutes are three revisions, so three events; today the third is dropped |
| `load.assignment_changed` | `time_bucketed_key(..., driver, truck)` | `load.assignment_changed:<load id>:r<row_revision after the write>` | Same |
| `inbox.review_status_changed` | `time_bucketed_key(..., "Closed")` | `inbox.review_status_changed:<work item id>:r<work-item row_revision after the write>` | Close, reopen and close again are distinct; background bumps (owner decision 2 of M-02) only make revisions more distinct |
| `driver_dispatch_sms` (outbox) | load + phone + message + 5-minute bucket | `driver_dispatch_sms:request:<ledger id>` | One per committed request; a legitimate resend of the same text is a new request, so a new key (A10) |
| `communication.queued` (domain) | `communication.queued:<dispatch_message_id>` | Unchanged | Already one per message row |
| `document.file.finalize` (outbox) | `document_finalize:<document_id>` | Unchanged | Already one per document row; a replayed attach creates no row |

The revision in a key must be the one **returned by the statement that wrote the event's change** (`RETURNING row_revision`), not re-read later. A transaction that writes the same row twice emits each event with its own write's revision. Keys stay well within the existing `text` columns, so no DDL is needed.

### 4.9 Compatibility

**Current-account authorization (PR #40) precedes replay.** `authorize_current` is step 1 of every covered command, before the expiry check, the ledger lookup and any replay. A disabled account, or one whose role lost the permission, gets 403 even for a recorded ID (A6). The ledger binds the immutable `account_id`, never the email.

**M-02 row revisions (PR #41), verified compatible:**
- **Tables and triggers untouched.** M-01 does not touch `loads`, `order_intake`, `order_intake_drafts`, their row-revision triggers or `row_revision_floor` (measured, M1). The ledger's lock (`app_users`) is outside M-02's tables, so M-02's lock-order analysis is unchanged.
- **Expected revisions are part of the request.** They are in the canonical hash, so the same request ID with a different expected revision is refused (422). A retry carries the same revision and replays.
- **Replay returns the original revisions,** so the web re-pins exactly as after its own write (R2-P2-03). A later stale action gets 409, and the existing recovery applies (A9).
- **The claim comes before the revision check,** inside the same transaction. A refused revision rolls back the claim, so a 409 is never recorded and never replayed (D9).
- **No mutable revision in event keys.** Event keys use the revision returned by the write (section 4.8).

**EI-1A safe-retry contracts, preserved:** `create_load_from_work_item` (`ux_loads_source_intake_id`), `approve_container_movements` (`ux_loads_source_intake_movement` and the quantity guard), and `confirm_work_item_customer` (audit-proven retry) are **not** covered by M-01 and do not change. Their existing suites are acceptance criterion A12. If one of them ever takes a request ID, the ledger step sits between authorization and the intake lock, and the existing guard remains the inner proof.

### 4.10 Recovery after ledger loss, rollback or restoration (revision 6)

**The gap.** The ledger is the only evidence that a request did not execute. Revision 5 treats a missing row as that evidence once close has waited for any in-flight original. That holds only while the ledger has never lost history. Each of these events removes rows for requests that did execute:
- a destructive rollback followed by re-creation;
- a restore to an earlier backup;
- a point-in-time recovery;
- a failover to an asynchronous replica.

The external effects of those requests, such as an SMS sent or a file stored, are not rolled back. A close after such an event records "not executed" for a request that ran, and the new action it permits repeats it (reproduced on the revision-5 model, R6-1).

**Mechanism: certified continuity segments.** A *segment* is a period in which one server instance has served this ledger without interruption. An operator opens a segment with `command_ledger_certify(operator, reason, note, expected_generation)`. The certification records a new `generation`, the server's `certified_at`, and the instance fingerprint below. The database stamps all of these itself.

| Fingerprint component | Source | Changes on |
| --- | --- | --- |
| Server start time | `pg_postmaster_start_time()` | Every restart, crash recovery or failover. Every physical, snapshot or point-in-time restore, because a restored database must start a server (G7) |
| WAL timeline | `pg_walfile_name(pg_current_wal_lsn())` | Promotion, point-in-time recovery |
| Cluster system identifier | `pg_control_system()` | A new cluster: restore into a new instance or project, `pg_upgrade` |
| Database OID | `pg_database` | Restore as a new database, or a database copy (G8 copy) |
| Ledger and certification table OIDs | `to_regclass(...)` | Logical restore (`pg_restore --clean`), drop and re-creation (G4, G8 logical) |

All five sources are readable by an ordinary role without privileges on PostgreSQL 16.15 and 17.12 (R6-2).

**Trust states:**
- **Trusted:** the newest certification's fingerprint equals the running instance's.
- **`uncertified_missing`:** there is no certification, as with a fresh or re-created ledger.
- **`uncertified_boundary`:** the fingerprint differs.

**Untrusted behaviour.** While the ledger is untrusted:
- claim, close, report, reconcile and direct inserts are refused with `P4E08` (503 `ledger_uncertified`);
- lookup still answers: a surviving row is a real commit, and a missing one is `unverifiable` (G1).

**Why the marker cannot roll back silently.** The certification lives in the database, so a restore brings it back too. But it names the instance it was made on, and a restored database always runs on a different instance or in different tables. A restore cannot reproduce the server start time its backup was taken under. A restored certification therefore fails the comparison, and the restored ledger arrives uncertified without anyone having to remember a step (G7, G8; contract T3, T9). *Revision 7: this holds for every restore that replaces the instance or the tables. A privileged in-place data restore on the same instance keeps the fingerprint; it is covered by the supported boundary in section 4.11.*

The opposite mistake is also safe, because a certification vouches for nothing before it. Certifying, even by mistake, only opens a new segment, and every older ID stays unverifiable. A data-only restore into a migrated schema has two possible outcomes, and both are safe:
- it fails on the ledger's checks; or
- it re-stamps restored certification rows to the moment of the restore, which vouches only for the future.

**The rule: a missing row counts only inside the current segment.** An ID is *in segment* when both of these hold:
- its UUIDv7 issue time is at or after `certified_at + 5 minutes`, called `accepting_from`;
- the client's stored generation, when supplied, equals the current one. *(Revision 7: it must be supplied, and it decides. The issue time is only an extra bound that can refuse, never admit; section 4.11.)*

Any other ID is *unverifiable*.

The 5 minutes is the existing skew bound. An ID that ran in an earlier segment was admitted no more than 5 minutes before its issue time, and before this certification, so it was issued before `accepting_from`. The boundary is exact to the millisecond (G3). The client's generation is a second check that does not depend on any clock. A certification on a server clock behind any recorded certification or admission is refused (`P4E09`, G6).

For an unverifiable ID with no row:
- claim returns `P4E07` (409 `ledger_continuity_unverifiable`) and executes nothing;
- close returns `P4E07` and closes nothing;
- lookup answers `unverifiable`;
- a direct insert of a command row is refused by the trigger (G3 to G5).

Surviving rows from any segment replay, close and look up exactly as in revision 5, identity-checked, and a closed row from an earlier segment still blocks its ID. New IDs are accepted from `accepting_from`. The client gets `{generation, accepting_from}` from the server before minting an ID, and does not mint one earlier; the UI shows when commands resume.

**Explicit operator reconciliation:**
- **Report.** `command_request_report_unverifiable` queues an unverifiable ID under `(account_id, request_id)` with the identity the client holds. A surviving row or an in-segment ID is not reportable; its state is returned instead. A second report with another identity gets `P4E05` (G9).
- **Resolve.** `command_request_reconcile(operator, ..., resolution, evidence)` needs a report (`P4E11` otherwise), the same identity (`P4E05`) and non-empty evidence (22023). The operator role is authorized at the `application/` boundary, and the database records which account resolved it.
  - `executed` or `not_executed` writes a closed row whose result carries `reconciled`. The ID can never execute (`P4E06`), and close and lookup return `reconciled` with the resolution (G7, G8).
  - If an original commits first (the closed row waits on the unique key), the answer is `record_found` with the real outcome, and no resolution is invented (G10; contract T10).
  - A resolution is written once, and reports are never deleted (G9).
- **Evidence.** The operator uses the authorized load, document, communication and audit views. For SMS, only request-specific provider evidence counts (section 4.6, D4). A driver's or customer's confirmation is recorded as such.

**External effects.** Delivery events follow the rule in section 4.6: only the current trusted segment's events are sent automatically, and earlier non-terminal events become `uncertain` (contract T6). Implementation step 5 records the segment's generation on each outbox event. A document whose upload was lost with the history leaves an orphan stored file, which the existing storage reconciliation finds. Its retry cannot add a second document, because the old ID is refused.

**Establishing a new trusted boundary after a restore.** This runbook applies to every boundary; only the reason differs: `restart`, `failover`, `restore`, `ledger_recreated` or `maintenance`.
1. **Restore.** The ledger arrives uncertified. The three covered commands return 503 and the UI says they are paused; reads and every other command keep working.
2. **Verify** the restored database: migrations, row counts, and the backup's time. An interruption at any point, including inside the certification transaction, leaves the ledger uncertified (G2; contract T8).
3. **Certify.** An operator certifies with reason `restore`, a note naming the backup and its time, and the generation they reviewed. A stale view gets `P4E10`. Certification is atomic.
4. **Resume.** New commands are accepted from `accepting_from`, about 5 minutes later.
5. **Reconcile.** Work the queue as clients report. Delivery events from before the boundary are `uncertain`.

**An application restart is not a boundary.** A Streamlit or FastAPI process restart leaves the fingerprint unchanged. Its in-flight transactions roll back, and recovery and close behave as in revision 5 (contract T7).

**The cost of failing closed.** Every database server restart is a boundary, even a lossless one, because the database cannot tell a restart from a restore of a snapshot taken just before it (contract T9). The cost is small:
- Only unresolved IDs issued before the boundary are affected: requests whose response was lost around the restart, typically none or a few (**estimated**). Committed requests have rows and replay.
- The three covered commands pause until an operator certifies (decision R6-D2).

**Alternatives evaluated:**

| Option | Fails closed after every restore? | New infrastructure | Verdict |
| --- | --- | --- | --- |
| A. Certification bound to the instance fingerprint (chosen) | Yes: restart, database copy, logical restore and re-creation measured (G4, G7, G8) | None | Simplest sound option |
| B. Generation pinned in deployment secrets, compared on every write | Not alone: a restore to a backup taken in the same generation matches the pin | None | **Adopted in revision 7 together with A** as the independent marker, with the invalidation procedure (section 4.11) |
| C. External high-water mark (object storage or a second database) | Yes | A new service | Rejected: new infrastructure, not essential given A |
| D. Automatic recertification after a restart from WAL continuity | No: a snapshot restore looks like a restart from inside | None | Rejected: unsound |
| E. Treat rows older than some age as complete | Relies on a transaction-lifetime bound, revision 4's finding | None | Rejected |

**Residual limits:**
- A superuser who disables triggers can forge certifications or rows. That is outside what any database-enforced invariant can stop, as in revisions 2 to 5.
- A server clock that regresses across a boundary by less than the gap to the last recorded admission is not detected by `P4E09`. The client's stored generation still detects it. Only a pre-revision-6 client record without a generation relies on the clock alone.
- Fingerprint readability is measured here on community PostgreSQL. It must be confirmed for the production host's application role at step 1. If any source is unreadable, certification fails and the ledger stays closed; it never fails open.
- Effects outside the database are reconciled from evidence, not proven by the ledger.

### 4.11 Supported maintenance and restoration boundary (revision 7)

**The gap (R7 P2-01).** Revision 6 detects a restore by the instance fingerprint. A privileged in-place data restore changes none of it: triggers are disabled, the same tables are truncated and reloaded, and the server does not restart. The restored certification then matches, the ledger stays trusted, and close records "not executed" for a request that ran. This is reproduced at `6a7b0ce` on PostgreSQL 17.12 and 16.15 (R7-1). No signal inside the database reliably tells such a restore from normal operation, so more fingerprint components would only move the gap. Revision 7 instead defines a supported boundary, anchored outside the database.

**Two anchors and one governed procedure:**
- **The instance fingerprint** (section 4.10) still catches, automatically, every boundary that replaces the instance or the tables.
- **An independently maintained marker.** Each application deployment has the setting `COMMAND_LEDGER_GENERATION`. It lives in the deployment's own configuration (the Streamlit secrets and the API's environment), not in the database, so no database restore can change it. Every governed call passes it as `p_ledger_marker`. No new service, store or dependency is added.

**Trust.** A governed write is accepted only when all three of these hold:
- the newest certification row is a certification, not an invalidation;
- the fingerprint matches;
- the deployment's marker equals that certification's generation.

Otherwise it is refused with `P4E08`: the database's own state, or `marker_missing` or `marker_mismatch` in the detail.

**The supported procedure for destructive maintenance on the running instance.** This covers an in-place restore, a data repair, and anything else that rewrites ledger rows.

| Step | Action | Enforced by | If interrupted after this step |
| --- | --- | --- | --- |
| 1. Invalidate | `command_ledger_invalidate(operator, reason, note, expected_generation)`; confirm the status reads `invalidated` | The database: from its commit, every governed write from every deployment is refused, whatever marker it holds (`P4E08`, H2) | Closed. An invalidation that never committed changes nothing, so the procedure does not continue until the status confirms it (H2) |
| 2. Move the markers | Clear every deployment's marker and restart it; confirm that each one reports `marker_missing` | The deployment configuration, outside the database | Closed: step 1 is still in force |
| 3. Maintenance | For example, the in-place restore. It may bring back the old certification and remove the invalidation | Nothing new is needed | Closed: no deployment holds the restored generation (`P4E08`; H4, T13, T14) |
| 4. Re-invalidate if needed | If the status shows the ledger looks trusted again, invalidate again | The database refuses certification while the ledger looks trusted (`P4E13`) | Closed |
| 5. Certify | `command_ledger_certify` creates a new random generation | The database: the step is atomic, and a stale view gets `P4E10` | Closed: no deployment has the new generation yet (H3, T14) |
| 6. Set the markers | Set every deployment's marker to the new generation | The deployment configuration | Each deployment resumes once it is updated; a missing, stale or mistyped marker stays refused (H3, T15) |

**Restores that replace the instance or the tables** include a provider restore, point-in-time recovery, a restore into a new database, and a logical restore that re-creates tables. The fingerprint makes them safe without steps 1 and 2. Steps 5 and 6 still decide when writes resume. A planned restore of this kind should still begin with steps 1 and 2, so the deployments are isolated during the work.

**Why the procedure cannot silently restore trusted status:**
- After step 2, no deployment holds the old generation.
- A restore during the boundary can bring back only certifications created before step 5.
- Step 5's generation is created after the restore, so no restored certification can match any deployment's marker.
- Trusted status returns only through an operator's new certification and the markers being set to it.

**A new generation before governed writes resume.** Every certification creates a new generation. It is refused while the ledger looks trusted (`P4E13`), so it always follows an invalidation or a detected boundary. Governed writes then need that generation as the deployment's marker, and, for a request, as the request's own generation.

**Explicit generations (R7 P2-02).** Revision 6 accepted a claim or a close without a request generation and decided by issue time alone. Revision 7 changes this:
- **Claim and close need the request's generation.** Without it they return `P4E12` (422 `request_generation_missing`) and write nothing (H5, T16).
- **An unknown or stale generation** gets a surviving row's answer. With no row it gets `P4E07`, because the row's absence decides nothing.
- **The generation decides.** The issue time can still refuse an ID issued before `accepting_from`, but it never admits one, and the current generation is never inferred from it.
- **Read-only legacy recovery.** A pending record with no generation, written before revision 7, may use lookup only: it gets a surviving outcome, otherwise `unverifiable`. It may also report for reconciliation. It is never claimed or closed (H5, T16).
- **Operator reconciliation is a separate path.** It needs the deployment's current marker, not a request generation.
- **Minting.** The ledger-status endpoint returns a generation only while the ledger is trusted and the deployment's marker is current. A deployment that gets none mints no request IDs.

**The supported recovery guarantee.** For the three covered commands, no path concludes "not executed" (a definitive close, or a new action offered on that basis), and no ID executes twice, through any of the following:
- a restart, crash recovery, failover, point-in-time, snapshot or provider restore, a restore into a new database, a logical restore that re-creates tables, or a drop and re-creation. These are caught automatically by the fingerprint (G1 to G8);
- any destructive maintenance or in-place restore performed inside the six-step procedure (H4; R7-1 MEETS; T13);
- an interruption of the procedure at any step, which fails closed (H2, H3; T14);
- requests with a missing, unknown or stale generation, and deployments with a missing, stale or mistyped marker, all of which fail closed (H3, H5; T15, T16).

**Limits: outside the guarantee.**
- **Skipping the procedure.** An in-place restore or ledger-row modification that skips steps 1 and 2 is not detected (measured: R7-1 `LIMIT` on both versions; contract T12). It needs privileges that can disable triggers or truncate tables. Keep those with the maintainers only. Whether the application's database role should lose them is decision R7-D3; today the tables are owned by the migration role, which the application may share.
- **A deployment that was not updated.** Step 1 isolates such a deployment only until a restore removes the invalidation. If step 2's check is skipped, a deployment still holding the old generation would be accepted between step 3 and step 4. That check is made by the operator from each deployment's reported status; the database does not enforce it. Measured: such a deployment is refused before the restore and after certification (H2, H3; T15).
- **Superuser forgery.** A superuser can forge certifications or rows, as in revisions 2 to 6.
- **External effects** are reconciled from evidence.
- **Operating cost.** Every boundary, including a lossless database restart, now also needs the deployments' markers updated (decision R7-D2).

## 5. Migration safety assessment

PR #41's lessons, applied:

| Lesson (PR #41) | M-01 |
| --- | --- |
| Never wait while holding a lock others need (R3 deadlock) | The only existing table touched is `app_users`, taken `NOWAIT` inside a subtransaction and retried holding nothing. Nothing else is locked: measured, only `app_users` and the new tables (F1) |
| One budget from the transaction's start, checked before and after every attempt, capped sleeps (R4) | Same block as M-02's forward script; refusal raises 55P03 within budget and creates nothing (measured: 0.303 s against 300 ms, F4) |
| Lock modes are measured, not assumed | Forward on `app_users`: `SHARE ROW EXCLUSIVE` and `ACCESS SHARE`. Commands' `FOR SHARE` account checks proceed while it is held (F3). Destructive rollback: `ACCESS EXCLUSIVE` on `app_users`, taken up front so it never upgrades (R1); refuses cleanly while an account check is in flight (R0) |
| Conflicts | The forward script waits only for account management writes (create, activate or deactivate, password; `repositories/user_repo.py`); login writes nothing |
| No percent sign; one runner transaction per file; idempotent re-run | Measured: 0 `%`; re-run is a no-op (F2) |
| Trust nothing the client sends about time | `created_at` is stamped once with `clock_timestamp()` at claim admission; `issued_at` comes from the ID. The trigger checks the inclusive window before `ON CONFLICT`, the table check is a backstop, and deletion is guarded by a `BEFORE DELETE` trigger (P1). `TRUNCATE` and `DROP` bypass row triggers; they belong only to the owner-approved rollback (3.4) |
| A deferred trigger sees the row as of its event | The completion check re-reads the row at commit (L2) |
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

1. **M-01 migration.** Add `database/command_request_ledger_migration.sql` (section 3.2, verbatim) and append it to `MIGRATION_ORDER` after `row_revision_migration.sql`. **This step needs separate approval to change the runner.** Tests:
   - the evidence checks converted to integration tests;
   - a transaction authorized before expiry whose claim arrives afterward, a claim admitted before expiry whose outcome commits afterward, inclusive millisecond boundaries, and an expired `ON CONFLICT` attempt;
   - lock-budget tests (PR #41 T1 to T6 pattern) against an account writer;
   - the record-sync test;
   - revision 6: the G checks as integration tests, including a real server restart and a restore to an earlier backup on a disposable cluster. Confirm that the production application role can read every fingerprint source; if one is unreadable, governed writes stay closed.
2. **Ledger service.** Add `application/common/command_requests.py`:
   - `uuid7()` and `request_issued_at()`;
   - UUIDv7 syntax preflight; the database trigger is authoritative for claim time, with `P4E01`, `P4E02` and `P4E03` mapped to controlled 422 responses;
   - `canonical_request_hash`;
   - `claim_or_replay(conn, actor, request_id, command, hash, aggregate)`;
   - `record_outcome(conn, claim, result)`.

   Add the database functions `command_request_claim`, `command_request_close` and `command_request_lookup` (section 3.2, part 7), and the API **close** and **lookup** operations over them. Revision 6 adds the following:
   - the certification, report and reconcile functions (parts 6 and 8);
   - a read-only `GET /api/v1/command-requests/ledger-status` returning `{trust, generation, accepting_from}`;
   - an operator-only certify operation and reconciliation queue, authorized at the `application/` boundary;
   - revision 7: the operator-only invalidate operation; the `COMMAND_LEDGER_GENERATION` setting in each deployment, passed on every governed call and shown on the ledger-status page with the deployment's marker state; and the six-step runbook (section 4.11) in the operations documentation;
   - mappings `P4E07` → 409 `ledger_continuity_unverifiable`, `P4E08` → 503 `ledger_uncertified`, `P4E09` and `P4E10` → 409, `P4E11` → 409, `P4E12` → 422 `request_generation_missing`, and `P4E13` → 409 `ledger_invalidation_required`. Tests: an in-flight original that commits or rolls back; identity mismatch on every path, including after waiting; a repeated close; a late original after close (`P4E06`); close at any age; authorization before close and lookup.

   Also add the 422 mappings in `api/errors.py`, and a small UUIDv7 generator for the web (`web/lib/state/`), with no new dependency. Tests:
   - unit tests for canonicalization (exact BIGINTs, NFC, refused floats, sorted keys, golden vectors);
   - unit tests for the UUIDv7 generators and window edges;
   - integration tests for 4.3.
3. **Covered commands:**
   - `log_dispatch_communication`, then `attach_load_document`, then `mark_load_ready_to_dispatch` (its outbox key from the ledger);
   - API schemas get a required `request_id`, and `generated.ts` is regenerated;
   - the web mints one ID per submission and persists the minimal pending record before sending;
   - governed Streamlit callers provide equivalent durable first-party pending identity before enabling these commands. Session state alone is insufficient; until recovery support exists, fail closed with an actionable error rather than minting an untrackable ID.

   Each comes with replay, mismatch, concurrency, authorization-before-replay, BIGINT, zero-write and pending-operation recovery tests, including dialog closure, refresh, remount and supported same-account sign-in recovery. Clients store the server's generation with each pending record, mint no ID before `accepting_from` or without a generation, and implement the revision-6 states, including an offline client returning after a restore (contract T4). Revision 7: a record without a generation gets read-only legacy recovery only (contract T16).
4. **Event identities (D10, no M-01).** Replace the four `time_bucketed_key` uses with the revision-bound keys in section 4.8. Tests: repeated legitimate changes inside five minutes all emit; a refused retry emits nothing.
5. **Delivery guarantees (D4 approved).** Processor classification (G3), `uncertain` and `delivery_unknown` statuses, an operator list, and provider lookup that treats Twilio list-filter matches as candidates only. Require request-specific correlation before assigning a SID automatically; otherwise retain uncertainty for an audited manual decision. Re-check Twilio's message-create and callback documentation first (D5). Record the segment's generation on each outbox event; dispatch only the current trusted segment's events, and turn earlier non-terminal ones `uncertain` (section 4.10, R6-D4). Any callback-based correlation mechanism needs its own approval and tests. This must be in place before SMS is enabled in production.
6. *(Removed in revision 5)* There is no retention purge job in the MVP. Monitor the table size; a purge is a future, separately approved design (section 4.7).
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
| A14 | A committed claim without an outcome is impossible; identity (including command and aggregate) and outcome immutability; account deletion refused while rows exist; `DELETE` and `TRUNCATE` refused (revision 5) |
| A15 | The record-sync test keeps sections 3.2 to 3.4 identical to the migration file; exact-head hosted CI green; independent review by a session that did not write it |
| A16 | Expiration: the database `BEFORE INSERT` trigger stamps one `clock_timestamp()` admission instant and checks UUIDv7 first. A claim later than issue + 24 h gets `P4E01` / 422 `request_expired`; one earlier than issue - 5 min gets `P4E02` / 422 `request_clock_skew`; non-v7 gets `P4E03` / 422. These happen before conflict lookup and write nothing, **whether or not a row still exists**. Both bounds are inclusive, with adjacent milliseconds refused. A transaction or authorization begun before expiry cannot claim afterward; an admitted claim can finish afterward (E1 to E9) |
| A17 | No revival: a command claim after issue + 24 h is refused at the admission instant whatever the transaction's age. Rows are never deleted or truncated, so a retry of any old ID gets `request_expired` and close or lookup still find its row (revision 5) |
| A18 | `created_at` is the server's actual claim-admission `clock_timestamp()` and `issued_at` comes from the ID, whatever the client sends (E5) |
| A19 | Delivery: one committed ready-to-dispatch request makes exactly one provider call in the success path. A timeout, 5xx or reclaimed event becomes `uncertain` with no automatic second call. A definitive refusal is terminal. Connection-refused is retried. A SID is associated automatically only with unambiguous request-specific evidence; sender/recipient/date/body matches are candidates only. Manual resolution is audited. A resend is a new request |
| A20 | Event identities: A→B, B→A, A→B status changes within five minutes emit three `load.status_changed` events (likewise for the other three keys). A refused or replayed request emits none |
| A21 | Compatibility: M-02's triggers, floor and lock order are unchanged (M1, and the existing M-02 suites green). Authorization precedes the expiry check and replay (A6). EI-1A suites unchanged (A12) |
| A22 | Unresolved IDs survive dialog closure, refresh, remount and supported same-account sign-in recovery, bound to immutable account ID, command and original client payload fingerprint. A different account's UI does not show them and its lookup is refused; no browser-persisted document or communication content |
| A23 | Recovery tries the authorized read-only outcome lookup first. A retained expired result is viewable without execution; an expired or purged request cannot be retried. If no outcome exists while valid, the same ID is retried only after re-entry or file reselection proves the original fingerprint. An intentional new action has a visibly separate confirmation and fresh ID |
| A24 | Two identical legitimate SMS sends yield two internal events. Ambiguous provider candidates cannot be assigned to either request; both stay uncertain until request-specific or audited manual evidence resolves them. Worker restart never triggers an automatic second send for an uncertain event |
| A26 | No transaction-lifetime assumption (revision 5): no commit deadline exists; firing deferred checks early cannot bypass anything (Y1, Y2); close admitted 30 h and 30 days after issue (I8) still serializes with an in-flight original (I9 to I11, R5-1c) |
| A27 | Close: admitted at any age after issue, it waits for an in-flight original. Same identity committed: returns that outcome, records nothing. Original rolled back: records `closed`. A late original: same identity gets 409 `request_closed` (`P4E06`), another gets `P4E05`; zero writes. Authorization (both permissions for ready-to-dispatch) precedes it |
| A29 | Command identity (revision 5): claim and replay, close, repeated close and lookup each return or acknowledge an outcome only when the stored `(command, aggregate_type, aggregate_id)` equals the request's. A different command or load gets `P4E05`, with nothing disclosed or written, including when close waited for a concurrent original that then committed under another command (I2 to I7, I10; R5-2a to R5-2d; contract S12 to S14) |
| A28 | SMS evidence: a SID already associated with another message cannot be assigned (unique index). A missing provider match changes no state. Every operator resolution records actor, time and evidence. A reclaimed `processing` event becomes `uncertain`, never `pending` |
| A25 | The ready-to-dispatch command checks both current `LOAD_READY_TO_DISPATCH` and `DRIVER_MESSAGE_SEND` permissions before claim, read-only outcome lookup or replay |
| A30 | Continuity (revision 6): with no certification, or a certification made on another instance or for other tables, claim, close, report, reconcile and direct inserts are refused (`P4E08`), and lookup still reads surviving rows. This is measured after re-creation, a real server restart, and a restore to an earlier backup by database copy and by `pg_restore` (G1, G7, G8) |
| A31 | An ID issued before `certified_at + 5 min`, or carrying another or unknown generation, with no row, is never executed or closed (`P4E07`, zero writes) and looks up as `unverifiable`. The boundary is exact to the millisecond. A surviving row from any segment replays, closes and looks up identity-checked (G3 to G5, G7, G8; contract T0 to T5) |
| A32 | Certification is atomic, server-stamped and append-only. A stale expected generation gets `P4E10`; a clock behind the ledger gets `P4E09`. An interrupted certification leaves the ledger uncertified (G2, G6; contract T8) |
| A33 | Reconciliation requires a report and the same identity (`P4E05`, `P4E11`), an authorized operator and evidence. It writes a closed row (`P4E06` thereafter), is written once, is never deleted, and returns `record_found` when an in-flight original commits first (G7 to G10; contract T10, T11) |
| A34 | Clients keep the request ID, command identity and generation across offline periods and restores. They block a new action in *awaiting ledger certification* and *needs reconciliation*, and allow one after a reconciled resolution (contract T4) |
| A35 | Delivery events from an earlier segment are never sent automatically; nothing is sent while the ledger is uncertified. An application restart is not a boundary (contract T6, T7) |
| A36 | Supported boundary (revision 7): an invalidation refuses claim, close, report, reconcile and direct inserts from every deployment, whatever its marker; reads still work. An invalidation that never committed changes nothing (H2) |
| A37 | A privileged in-place restore inside the six-step procedure never yields a definitive close or a re-execution for a request whose row was lost. The kept row replays, and only an operator resolves the lost request. This is measured with the fingerprint unchanged (H4; R7-1; contract T13) |
| A38 | Interrupted maintenance fails closed at every step: invalidated and never certified; certification rolled back; restore done but markers not yet set; markers missing, stale or mistyped. Certification is refused while the ledger looks trusted (`P4E13`), and every certification creates a new generation (H1, H3, H4; contract T14, T15) |
| A39 | Explicit generation: claim and close without one get `P4E12` with zero writes; an unknown or stale one gets `P4E07` without a row; lookup without one returns a surviving outcome or `unverifiable`, never `no_record`, and never an inference from issue time; such records reach operator reconciliation (H5; R7-2; contract T16) |
| A40 | The stated limit is documented and measured: an in-place restore that skips steps 1 and 2 is not detected (R7-1 `LIMIT`, contract T12). The supported guarantee and its limits are in section 4.11 and the operations runbook |

## 8. Owner decision record (2026-12-29)

| # | Decision | Owner's decision | How this revision applies it |
| --- | --- | --- | --- |
| D1 | Architectural direction (sections 3 and 4) | **Approved, subject to independent design review** | Draft design PR for review; nothing implemented |
| D2 | Request ID transport | **Body field `request_id`** | Section 4.1 |
| D3 | Retention | **Modify the retention design** | Section 4.7: enforceable expiration (24 h window, 5 min skew, 25 h delete guard), 7-day retention, no tombstones; storage measured and estimated. **Revision 5 proposes superseding the 7-day retention and 25-hour guard with retention without purge (R5-D1)** |
| D4 | Uncertain SMS delivery reconciliation | **Approved** | Section 4.6, G3 to G5; implementation step 5, before SMS is enabled in production |
| D5 | Provider idempotency | **Verify Twilio before relying on it** | Verified at documentation level 2026-12-29: no idempotency key for message create, so the design does not rely on one; re-check before step 5 |
| D6 | Rollback | **Preserve the ledger by default** | Section 3.3. The drop rollback (3.4) needs separate written approval. Revision 6 enforces in the database what revision 5 left to procedure: a re-created ledger is uncertified, and every pre-drop ID goes to operator reconciliation |
| D7 | Accounts with ledger records | **Restrict deletion** | `ON DELETE RESTRICT` (L7) |
| D8 | Scope | **Three commands** | Section 2 |
| D9 | What is recorded | **Committed outcomes only** | Section 4.3 |
| D10 | Time-window event keys | **Replace all four** | Section 4.8 |

**Still needed before implementation:**
- the independent design review's verdict (D1);
- approval to add the migration to `MIGRATION_ORDER` (implementation step 1);
- owner approval of the account-scoped, read-only retained-outcome lookup and the client persistence approach for governed Streamlit callers; both remain within the three-command scope;
- owner approval of any provider callback correlation mechanism before its use; otherwise uncertain SMS outcomes require audited manual reconciliation;
- *(superseded)* **N1** (revision 4): the one-hour commit deadline, removed in revision 5;
- **R5-D1** (revision 5): approve **retaining all ledger rows without automatic purge** for the MVP, append-only. This supersedes the 7-day retention and 25-hour guard accepted under D3. Review at 1 GB or 12 months; any purge is a separate design;
- **R5-D2** (revision 5): approve the identity rule. Every row stores `(command, aggregate_type, aggregate_id)` (`NOT NULL`, immutable), and every outcome-returning path compares it in the database (`P4E05` on mismatch);
- **N2** (revision 4, amended in revision 5): approve the close operation and its `kind = 'closed'` row, admitted at any age after issue and identity-checked, within the three-command scope;
- **N3** (revision 4): approve the partial unique index on `dispatch_messages (provider, provider_message_id)` in implementation step 5. That is a change outside the M-01 table, so it needs its own migration review then;
- a re-check of Twilio's documentation before the delivery work (step 5);
- **R6-D1** (revision 6): approve **certified continuity segments**, in the same M-01 migration. This covers the `command_ledger_epochs` and `command_request_reconciliations` tables, the `generation` column, the trust, certify, report and reconcile functions, and SQLSTATEs `P4E07` to `P4E11` (sections 3.2, 4.10);
- **R6-D2** (revision 6): accept that **every database server restart, failover or restore is a boundary**. The three covered commands pause until an operator certifies the running instance, and new IDs are accepted 5 minutes after certification. The alternative, automatic recertification, is unsound (section 4.10);
- **R6-D3** (revision 6): name the roles that may **certify** and **reconcile**. The proposal is manager and administrator, not dispatcher, so the person who submitted a request does not resolve it. Reconciliation is audited with evidence;
- **R6-D4** (revision 6): approve the delivery rule. Only the current segment's events are sent automatically, and earlier non-terminal events become `uncertain` (step 5);
- **R7-D1** (revision 7): approve the **supported maintenance and restoration boundary**. This covers the `COMMAND_LEDGER_GENERATION` marker in each deployment, `command_ledger_invalidate`, the six-step procedure, `P4E12` and `P4E13`, and the stated limit that maintenance skipping steps 1 and 2 is outside the guarantee (section 4.11);
- **R7-D2** (revision 7): accept the operating cost. Every boundary, including a lossless database restart, ends only when an operator certifies **and** every deployment's marker is updated and the deployment restarted. Today that means two deployments: the Streamlit app and the API;
- **R7-D3** (revision 7): decide who holds privileges that can disable triggers or truncate the ledger tables. The recommendation is maintainers only, with the application's database role neither superuser nor table owner. If the application keeps owner privileges, the procedure-skipped limit also covers mistakes made through the application's credentials.

**Revision 3 P2 closure for independent review:** P2-01 is addressed by the single database admission instant and tested at and across the expiry boundary (E1-E9). P2-02 is addressed by the durable, account-bound pending-operation lifecycle and A22-A23, including expired-outcome retrieval. P2-03 is addressed by request-specific provider correlation, candidate-only fuzzy matches and A19/A24. The latter two are design scenarios, not implemented client or Twilio behavior. No command beyond the approved three is added.

## 9. P2 closure matrix (review of `e219f10`)

The probe results below are from disposable PostgreSQL 17.12 (`probe_m01_admission.py`, run against the SQL embedded in each revision of this record); at revision 4 the probes also pass on 16.15 ([evidence/lc01b3_design/p2_closure_probes.txt](evidence/lc01b3_design/p2_closure_probes.txt)). The SQL validator passes 40 of 40 checks on 17.12 and 16.15 (`validation_r4_pg17.txt`, `validation_r4_pg16.txt`). The 21 contract scenarios pass (`contract_scenarios_result.txt`). The contract results are from `contract_scenarios.py`, a synthetic reference model with no runtime code; S0 and R0 check the model itself.

| Finding | Requirement | `e219f10` | Revision 3 (`ac5dd1d`) | Revision 4 | Evidence |
| --- | --- | --- | --- | --- | --- |
| P2-01 | One database admission instant; authorized before expiry, claimed after it is refused | **Fails**: accepted, stamped at transaction start | Closed (`clock_timestamp()` trigger) | Closed | Probe A; validator E6 |
| P2-01 | Admitted before expiry may complete after it | Meets | Meets | Meets, within admission + 1 h | Probe B; E7 |
| P2-01 | Expired ID with retained row is refused before conflict lookup | Generic `23514` | `P4E01` | `P4E01` | Probe C; E8 |
| P2-01 | Exact inclusive boundaries | n/a | E9 | E9 plus close and commit bounds | Probe G; E9, X1 |
| P2-01 | 7-day retention and 25 h guard preserved, and the guard sound | Guard unsound (unbounded commit) | Same | **Closed**: commit deadline `P4E04` | Probe D; X2; contract S11 |
| P2-02 | Durable pending record across close, refresh, remount and same-account sign-in; account-bound; no contents | n/a | Designed (4.1) | Same | Contract S1 to S4 |
| P2-02 | Exact retry against an intentional new action | n/a | Designed | Plus close, for safe abandonment | Contract S5, S6 |
| P2-02 | Recovery while the original is in flight, or arrives late | n/a | **Fails**: lookup cannot see it; a new action could duplicate | **Closed**: close serializes, late original refused | Probes E, F; X3 to X6; contract S7, S8 |
| P2-02 | Expired with retained outcome; purged | n/a | Designed | Same, with definitive close-or-commit before 25 h | Contract S9, S10 |
| P2-03 | Unambiguous correlation only; candidates are evidence, not proof | Body match marked delivered | Closed | Closed, plus one SID per message and absence proves nothing | Contract R1 to R5, R8, R9 |
| P2-03 | At most one automatic send after uncertain acceptance | Designed (reclaim → `uncertain`) | Designed | Same, with the write-ahead claim made explicit | Contract R6, R7 |
| P2-03 | No reliance on Twilio idempotency | Not relied on | Not relied on | Not relied on (D5, documentation) | Section 4.6 |

## 10. R5 closure (review of `a661a7d`)

These results are from disposable PostgreSQL 17.12, and at revision 5 also 16.15 (`probe_m01_r5.py` against each revision's embedded SQL, results in `r5_probes.txt`). The validator passes 45 of 45 on both versions (`validation_r5_pg17.txt`, `validation_r5_pg16.txt`), and the contract model passes 24 scenarios (`contract_scenarios_result.txt`).

| Finding | Probe | `a661a7d` (revision 4) | Revision 5 |
| --- | --- | --- | --- |
| R5-1 | R5-1a: commit past the deadline, check at commit | Refused `P4E04` (the deadline works only when the check runs at commit) | No deadline exists; nothing relies on one |
| R5-1 | R5-1b: the same after `SET CONSTRAINTS ALL IMMEDIATE` | **Committed: bypass** | Nothing to bypass (Y1, Y2) |
| R5-1 | R5-1c: close an unresolved ID 30 h after issue | **Refused `P4E01`**: resolution relied on the deadline | Admitted; closes (I8); waits for in-flight originals at any age (I9 to I11) |
| R5-1 | R5-1d: delete a committed row | Refused only before issue + 25 h; purged later by design | Refused always; `TRUNCATE` refused (K1, K2) |
| R5-2 | R5-2a: close under another command, committed row | **Returned the other command's outcome** | `P4E05` |
| R5-2 | R5-2b: close, same command, another load | **Returned the outcome** | `P4E05` |
| R5-2 | R5-2c: repeated close under another command | **Acknowledged "already closed"** | `P4E05` |
| R5-2 | R5-2d: close waiting for a concurrent original of another command | **Waited, then returned its outcome** | Waits, then `P4E05` (I10) |
| control | R5-2e, R5-2f: matching identity | Committed outcome; already closed | Same |

The P2 closure in section 9 is preserved. Revision 4's rows that rely on the deadline (P2-01 "guard sound") and on the 25-hour close window are superseded by R5-1, and the identity rule strengthens P2-02's close.

## 11. R6 closure (review of `b52fb62`)

**The finding.** After ledger loss, a destructive rollback or a database restore, recovery read a missing row as proof of non-execution.

**Reproduced** on the revision-5 reference model at `b52fb62` (`probe_m01_r6.py`, `r6_probes.txt`). A request commits and sends its SMS. The ledger then loses its row, through a drop and re-creation or a restore. The client's recovery returns `closed_not_executed`, a new action is allowed, and that new action would send the SMS again.

**Evidence for revision 6:**
- The SQL validator passes all 56 checks on PostgreSQL 16.15 and all 55 on 17.12 (`validation_r6_pg16.txt`, `validation_r6_pg17.txt`). The logical restore runs only where a matching `pg_dump` is installed, which here is 16.15.
- The contract model passes 36 scenarios (`contract_scenarios_result.txt`).

| Required scenario | Revision 5 (`b52fb62`) | Revision 6 | Evidence |
| --- | --- | --- | --- |
| Intact ledger | Correct | Unchanged: all revision-5 checks pass, and close stays definitive within a segment | Validator F to I, K, RT, Y; contract S0 to S14, T1 |
| Ledger drop and re-creation | **Closes pre-drop IDs as "not executed"** | Uncertified until certified (`P4E08`). Then old IDs are unverifiable (`P4E07`) and reported | G1, G4; R6-1; T2 |
| Restore to an earlier backup | **Same** | The restored certification no longer matches, so the ledger is uncertified. A lost request is never re-executed or closed; a surviving one replays; the operator's `executed` reaches the client with one execution | G8 (copy, and logical on 16.15); R6-1; T3 |
| Offline client returning after restoration | **Closes and allows a new action** | Keeps account, command, load and generation. Reported; needs reconciliation; a new action only after the resolution | T4 |
| Missing or unknown recovery generation | n/a | No certification: writes refused, lookup `unverifiable`. Unknown client generation: `P4E07`. *(Superseded in revision 7: a missing client generation no longer falls back to the issue-time rule; it gets `P4E12`, section 12.)* | G1, G5; T5 |
| Previously committed external effect | **Re-sent after a new action** | Never repeated. Earlier-segment delivery events become `uncertain`; operator `executed` with provider evidence; no second send | G8; T0, T6 |
| Application restart without ledger loss | Correct | Not a boundary: same generation, close definitive | T7 |
| Maintenance interrupted before recovery certification | n/a | Stays uncertified: no execution or close. A stale certification is refused (`P4E10`) | G2; T8 |
| Additional: lossless database restart | **Same as restore** | A boundary by design (fail closed), measured with a real restart | G7; T9 |
| Additional: reconciliation against an original still in flight | n/a | Waits on the key and returns `record_found` with the real outcome | G10; T10 |
| Additional: authorization | Preserved | Account-scoped reports; identity-checked report and resolution; operator-only resolution; authorization before any state | G9; T11 |

Every earlier closure (sections 9 and 10) is preserved.

## 12. R7 closure (review of `6a7b0ce`)

The results come from disposable PostgreSQL 17.12 and 16.15 with synthetic data:
- **`probe_m01_r7.py`** runs the SQL embedded at `6a7b0ce` and at revision 7, with results in `r7_probes.txt`; both versions give identical outcomes.
- **The validator** passes all 60 checks on 17.12 and all 61 on 16.15 (`validation_r7_pg17.txt`, `validation_r7_pg16.txt`). The extra check on 16.15 is the `pg_dump` restore, which needs a matching `pg_dump`.
- **The contract model** passes 41 scenarios (`contract_scenarios_result.txt`).

| Finding | Check | `6a7b0ce` (revision 6) | Revision 7 |
| --- | --- | --- | --- |
| P2-01 | Privileged in-place restore (triggers off, same tables truncated and reloaded): the fingerprint is unchanged and the request committed after the backup is lost | **Trusted; lookup `no_record`; close `closed`: a false non-execution** (R7-1) | Inside the supported procedure: refused while the markers are moved (`P4E08`); certification refused until re-invalidated (`P4E13`); after the new generation, the lost request is never closed or re-executed (`P4E07`), the kept one replays, and an operator resolves the lost one (R7-1 MEETS, H4, T13) |
| P2-01 | The same restore with the procedure skipped | Same defect | **Not detected: the stated limit** (R7-1 `LIMIT`, T12) |
| P2-01 | Mandatory invalidation and isolation | None | An invalidation refuses every deployment, whatever its marker; one that never committed changes nothing (H2) |
| P2-01 | Interrupted maintenance | n/a | Fails closed at every step: never certified, certification rolled back, restore without certification, missing, stale or mistyped markers (H3, T14, T15) |
| P2-01 | A new generation before writes resume | Certification allowed while trusted | Refused while trusted (`P4E13`); every certification creates a new generation, which must become the deployment's marker (H1, H3) |
| P2-02 | Claim with no request generation | **Executed** (generation inferred from the issue time) (R7-2) | `P4E12`, zero writes (R7-2, H5, T16) |
| P2-02 | Close with no generation | Definitive close by issue time | `P4E12`, zero writes (H5) |
| P2-02 | Unknown or stale generation | `P4E07` | `P4E07` (G5, H5) |
| P2-02 | Legacy record without a generation | Treated as current by issue time | Read-only lookup (surviving outcome, otherwise `unverifiable`); report and operator reconciliation only (H5, T16) |
| control | Intact ledger (R5 behaviour) | Correct | Unchanged with explicit generations: validator F to K, RT, Y and contract S0 to S14 pass |

The closures in sections 9 to 11 are preserved. In section 11, the row on a missing client generation is superseded by P2-02.

Separately tracked, unchanged by this design: LC-08-SCHEMA-01, AUTH-READ-01, the remaining static coverage guard P3, backup restoration, and the legacy Streamlit inbox bypass.
