# M-02: database-managed row revisions

Canonical review record for LC-01B.2-P2-CLOSURE, LC-01B.2-R2-CLOSURE, LC-01B.2-R3-DEADLOCK-CLOSURE and LC-01B.2-R4-TIMEOUT-CLOSURE (PR #41). It covers the design, forward SQL, rollback SQL, test plan, acceptance criteria and evidence.

- **Status:** implemented on `feat/lc-01b-2-identifiers-concurrency`.
- **Reviewed heads:**
  - `c85982cc0622fa95251ff27810d5efd597f512a5`: held by the first independent review with four P2 findings (section 1).
  - `8e6ea09bf2b8b4676f797f1c31d8be4b36e7e69c`: held by the second review (R2). It confirmed those four closed and raised three P2 findings and one P3 (section 1A). The M-02 architecture is retained.
  - `658898efa88f39e9ad44a58eebae4c0f66a92935`: held by the third review (R3) with one P2. The migration could deadlock with business commands (section 1B).
  - `1de3e0b35bca201ea2ed2bc385594e2c9e606b09`: held by the fourth review (R4) with one P2. The lock-acquisition loop could finish past its budget without refusing (section 1C).
- **Owner decisions (2026-12-28):**
  1. The M-02 direction is approved, with bounded implementation and disposable-database testing.
  2. Every work-item update increments its row revision.
  3. Existing create-load, container-movement approval and customer-confirmation guards and safe-retry contracts are preserved.
  4. The names `row_revision`, `expected_row_revision` and `expected_load_row_revision` are approved.

No production migration has been run. This record does not authorize one.

## 1. Findings closed

| Finding | Defect at `c85982c` | Closure |
| --- | --- | --- |
| P2-01 | `updated_at` is the transaction start time, so repeated updates in one transaction share it. `close_work_item` compared `review_status`, so Open → Attached → Open passed as unchanged (ABA). | `row_revision` +1 on every row update, by trigger; every contract uses it. |
| P2-02 | Streamlit read the version from `load_tms_data()`, a shared 45-second TTL cache that any session's write clears. A submit after a refresh sent the *new* version with the *old* form values. | `ui_components/revision_snapshot.py` keeps the revision (and expected driver, truck, status) captured when the operator first opened the record. Submits use it. A stale refusal is kept until the operator chooses **Reload this record**. |
| P2-03 | `link_work_item_to_load` and `update_load_from_work_item` checked only the target load. Two links of one item to different loads both succeeded. | Both require the work item's `expected_row_revision` and the target's `expected_load_row_revision`, checked under row locks in EI-1A order. |
| P2-04 | `update_dispatch_assignment` and `apply_legacy_status_update` returned before their transaction on an empty update, so a stale no-op was accepted. `update_row_fields` returned before its guard when nothing remained to write. | Every guarded command compares the revision first, then filters no-ops, writes, and emits audit rows, events and outbox entries. A current no-op returns the unchanged revision and writes nothing. |

Reproductions and their output at the reviewed head are in [evidence/lc01b2_p2/](evidence/lc01b2_p2/): all seven fail there. The same scenarios under the new contracts are `tests/integration/operations_inbox/test_lc01b2_p2_closure.py`: all pass.

## 1A. R2 findings closed (LC-01B.2-R2-CLOSURE)

| Finding | Defect at `8e6ea09` | Closure |
| --- | --- | --- |
| R2-P2-01 | Snapshots were kept per form scope, not per record. A booking's container tabs render one dispatch workspace each in the same run, so each replaced the other's snapshot and re-captured it from the current row on every rerun, and a stale save was accepted. A release (successful save or **Reload this record**) dropped the snapshot but kept the keyed widgets. Active Status keeps the workspace on screen, so it resubmitted the operator's old values with the fresh revision. | `ui_components/revision_snapshot.py` keeps snapshots, stale notices and a release generation per (scope, record). Releasing advances the generation. Dispatch workspace widget keys carry it (`_wk(load_id)`), so after a release the widgets restart from the current row. Other records' snapshots and widgets are untouched. |
| R2-P2-02 | The rollback sampled `max(row_revision)` with writers still running. A writer in flight when the rollback started, or one arriving after the sample, committed a revision above the recorded floor. Re-application then seeded rows at a revision a client already held, so the obsolete request matched again. The drops also ran in the reverse table order from the forward migration. | Forward and rollback both take `ACCESS EXCLUSIVE` on `loads`, `order_intake` and `order_intake_drafts` first, in that order. The rollback samples the floor only after taking those locks, and drops in the forward order. The ALTER and DROP statements needed that lock anyway, so lock strength is unchanged and there are no upgrades. Trigger and function bodies are unchanged and no GRANT changes. |
| R2-P2-03 | After its own successful write, the Web Inbox waited for a refetch to show a *different* revision. An update that skips every field (fill blank only) advances the work item but not the load, so the target pin never came back and **Update Load** stayed disabled. | Update-load, link and close return the revisions their transaction left (`work_item_row_revision`, `load_row_revision`), read while it still holds the row locks. The web re-pins to them (`useOpenedSnapshot.repin`, `usePinnedLoadVersion.repinTo`, which applies only to the load the write was sent for). Conflict recovery still waits for the refresh, and snapshots stay isolated per operator. |
| R2-P3-01 | The browser mock checked only the work item's revision on link, never `expected_load_row_revision`. The suite asserted that a link with a stale target *succeeded*. | The mock checks the work item first, then the target load, in EI-1A order, and supports update-load. Scenarios cover a stale target, a stale work item and the informed retry. |

Reproductions and their output at `8e6ea09` are in [evidence/lc01b2_r2/](evidence/lc01b2_r2/). R2-P2-01 S1 and S2, R2-P2-02 M8a and M8b, and R2-P2-03 on desktop and phone all fail there. S2b, a control, passes there.

## 1B. R3: migration deadlock (LC-01B.2-R3-DEADLOCK-CLOSURE)

**Defect at `658898e`.** The forward migration and its rollback began with a blocking `lock table loads, order_intake, order_intake_drafts in access exclusive mode`. PostgreSQL takes the listed tables one at a time. The migration could therefore hold `loads` while waiting for `order_intake`. A link command that had already locked its intake row (EI-1A step 1) then needed `loads`, at first only its `ACCESS SHARE`, for the existence check. That closes a wait cycle, and PostgreSQL aborts one side with `40P01 deadlock detected`. This was reproduced deterministically on PostgreSQL 17.12, by pausing the real link command after its intake lock:
- the forward migration (L1);
- the rollback (L2);
- a fresh runner application against an intake-then-loads writer (L3);
- a drafts-first writer (L4);
- a mixed-order stress run (L7), where the writer was the victim.

**Lock inventory.** Every statement takes at least `ACCESS SHARE` on each table it touches, and `ACCESS EXCLUSIVE` conflicts with all of them. So the table order that matters is the order in which a transaction first touches the tables, not just its row locks.

| Transaction | First touches, in order |
| --- | --- |
| Link (`application/work_items/commands.link_work_item_to_load`) | `app_users` (current account), `order_intake` (row, FOR UPDATE), `loads` (existence check), `customers` + `loads` (EI-1A email guard), `loads` (row, FOR SHARE) |
| Update-load (`services/operations_inbox_service.update_load_from_inbox_item`) | `app_users`, `order_intake` (row), `customers` + `loads` (guard), `loads` (row, FOR UPDATE), then writes |
| Create-load (`services/order_intake.create_load_from_intake_with_status`) | `order_intake` (row), `loads` (reads), guard, `loads` insert (trigger re-locks the intake row) |
| Movement approval (`application/work_items/movement_commands.py`) | `order_intake_drafts` (row), `order_intake` (row), `loads` (FOR SHARE) |
| Movement-identity trigger (`trg_loads_source_movement_identity`) | `loads` (INSERT/UPDATE of source columns), **then** `order_intake` (row, FOR UPDATE) |
| Dispatch, Streamlit edits, driver assignment | `loads` only |
| Reads and joins (API, Streamlit, workers) | `ACCESS SHARE` on each table, in planner order |

**Decision.** Business transactions do not share one table order: link goes intake then loads, the trigger goes loads then intake, and joins are unordered. So **no** blocking order for the migration is safe. Swapping the list to the business order (`order_intake_drafts`, `order_intake`, `loads`) was tested. It removes L1 to L3 but deadlocks the `loads`-first writer (L4, the trigger's order) and the mixed-order run (L7). See [evidence/lc01b2_r3/swapped_blocking_order_counterexample.txt](evidence/lc01b2_r3/swapped_blocking_order_counterexample.txt).

Both directions take all three tables with `LOCK TABLE ... NOWAIT` inside a PL/pgSQL subtransaction. A failed attempt releases whatever it took before sleeping and retrying. The migration never queues an `ACCESS EXCLUSIVE` request ahead of business traffic on these tables. This avoids the acquisition cycle across opposing command orders. Section 1D extends the attempt to registration and defines which later waits can still hold these locks.

The wait is bounded by `lock_timeout`, or 30 s when that is unset, enforced as section 1C describes. Past it, the script raises `55P03` with an M-02 message. The runner's per-file transaction, or the rollback's, then rolls back, changing nothing; retry when the tables are idle. The tables are listed in business order (drafts, intake, loads) for readability only; with all-or-nothing acquisition the order is immaterial.

**Preserved.** Trigger and function bodies are unchanged, so atomic increments are unchanged. Transaction semantics are unchanged: one runner transaction per file, and the rollback runs as one transaction. Floor correctness is unchanged: the rollback still holds all three tables before sampling (M8a, M8b). Obsolete requests are still refused after rollback and reapply (M7, M8b). EI-1A command order, PR #39 and PR #40 are untouched, because no application code changes.

## 1C. R4: the acquisition budget (LC-01B.2-R4-TIMEOUT-CLOSURE)

**Defect at `1de3e0b`.** The loop could finish past its budget without refusing:
- the deadline was checked only after a *failed* attempt;
- each back-off was a fixed 50 ms, whatever remained;
- a successful attempt was accepted without checking the deadline;
- the deadline started at the DO block, not the transaction.

With a 20 ms budget, a blocker released during the first back-off let the retry at about 50 ms succeed. The reported "20 ms budget, 66 ms success" was reproduced on PostgreSQL 17.12: T1 forward 65 ms, rollback 58 ms, in two consecutive runs. T5 also reproduced: a budget already spent in the transaction was ignored. See [evidence/lc01b2_r4/repro_budget_at_1de3e0b.txt](evidence/lc01b2_r4/repro_budget_at_1de3e0b.txt).

**Both directions use the same budget checks.**
- **One budget:** `lock_timeout`, else 30 s, counted from the start of the migration's transaction (`now()`). It covers every attempt.
- **Elapsed time only grows.** PostgreSQL exposes no monotonic clock to SQL, so elapsed time is summed from `clock_timestamp()` steps floored at zero. It never decreases. A wall-clock step forward can only make the refusal earlier; a step backward adds nothing.
- **Checked four ways.** Expiry is checked:
  - before every attempt (the first, and every retry);
  - after every attempt, failed or successful. A success past the budget is refused, and the locks it took go with the transaction's rollback.
- **Sleeps never pass the budget:** each back-off is `least(50 ms, remaining)`, and is followed by the before-attempt check.
- **On expiry:** `55P03` with an M-02 message. The DO statement fails, the transaction (the runner's per-file transaction, or the rollback's) rolls back, and every lock taken, partial or complete, is released. No schema, trigger, floor or `schema_migrations` change survives (T1, T3 to T6 check this, including that the session holds none of the three tables afterwards).
- **Unchanged:** all-or-nothing `NOWAIT` acquisition, the listed table order, trigger and function bodies (revision integrity), and ordinary writes (T6: an update after a refusal increments normally).

**Test hygiene found on the way.** The budget follows `lock_timeout`, so a test connection carrying another test's `lock_timeout` changes the migration's budget. The shared engine pools connections, and earlier tests set `lock_timeout` and `application_name` at session level. The helpers now `RESET ALL` before and after use, the M8b and L5 writers reset theirs, and the shared `rollback()` helper pins the default budget. Session lookups go by pid or put the wait condition in SQL, because pooled idle sessions keep old application names. Without this, L4 (drafts first) failed whenever it ran after the budget tests.

## 1D. MIG-SAFETY-01 – registration and deregistration

At `fddb7f1`, the runner could finish the DDL and then queue indefinitely on its registration INSERT while retaining all three operational locks. Rollback could likewise queue on its final DELETE. Both now use the M-01 registration protections from PR #43.

- Each attempt takes the three operational tables in the existing order, then `SHARE ROW EXCLUSIVE NOWAIT` on `schema_migrations`. This permits ordinary readers and conflicts with concurrent writers, including an uncommitted registration. Standalone forward SQL skips this step only if the tracking table is absent. The runner always creates it first.
- Rollback also takes `FOR UPDATE NOWAIT` on the M-02 registration in the same attempt. The table lock alone is compatible with a row locker. Nothing samples or changes the floor until the complete attempt succeeds within the section 1C budget.
- After acquisition, each later lock wait, including a wait on the registration sequence, has the caller's nonzero `lock_timeout` or a transaction-local 30 s default. Operational locks can remain held during these waits. The budget covers acquisition, and the later timeout applies separately to each lock. Neither caps total statement runtime or commit duration. The runner's preliminary tracking reads precede M-02 and hold no M-02 operational locks.
- Registration commits with the forward DDL. Deregistration commits with floor capture and column removal. On refusal roll back the transaction and retry after contention clears. An already registered installation is skipped as before.

See the [measurements and migration inventory](evidence/mig_safety_01/README.md).

## 2. Design

| Requirement | How it is met |
| --- | --- |
| Atomic increments | A `BEFORE INSERT OR UPDATE` row trigger (`bump_row_revision()`) is the only writer. Updates set `old.row_revision + 1`, reading `old` under the row lock the `UPDATE` already holds. Inserts take the base revision passed as the trigger argument, so application code cannot choose or rewind a revision. |
| Timestamp collisions | The revision counts writes, not time. Repeated updates in one transaction get consecutive values (measured). |
| ABA | Revisions only increase. The BIGINT ceiling cannot be reached at one per write. |
| Rollback and re-application | `row_revision_floor` records the highest revision ever issued. The rollback first takes all three tables (all or nothing, R3), so no writer is in flight or can commit while it runs (R2-P2-02). It then writes the floor **before** dropping the columns, and keeps the table. Re-application starts every existing row and every new insert at `floor + 1`. Every pre-rollback revision is ≤ floor and every later one is > floor, so an obsolete request can never match. The database enforces this, independent of any client session reload (measured through the API, see section 5). |
| Mutation outcomes | Update-load, link and close return `work_item_row_revision`, and update-load and link also return `load_row_revision`. These are read in the write's transaction under its locks, so the client re-pins to the outcome even when a revision did not change (R2-P2-03). |
| Streamlit snapshots | One snapshot per (scope, record), captured at first view. Every workspace and form on a page keeps its own snapshot. Releasing one (save or reload) advances its generation, so its widgets restart from the current record (R2-P2-01). |
| Exact representation | The API carries revisions as canonical decimal strings: `RevisionIn` / `RevisionOut` in `api/schemas/versions.py`, built on the BIGINT identifier rules. The web keeps them as strings and compares for equality only. Streamlit holds the integer from its frame. Floats, booleans and non-canonical spellings get 422. |
| Existing data | A constant-default column add is metadata-only. No `UPDATE` runs, so no `updated_at` changes (measured). |
| Audit timestamps | `updated_at` and both `updated_at` triggers are untouched. `updated_at` stays in every response as an audit field and is never a version again. |
| Transactional enforcement | A guarded `UPDATE ... and row_revision = :expected returning row_revision`, or a compare under the row lock the command already takes, inside the write's own transaction. A mismatch is `StaleVersionError` (409, `details.reason = "stale_version"`, `details.record` = `load`, `work_item` or `order_draft`) and rolls back everything. |
| Lock order | The three operational tables and registration are acquired together before accessing the floor. Sections 1B–1D specify modes, retry timing and later wait limits. The trigger reads and locks no other table. Inbox update and link lock the intake row first, then the EI-1A email guard runs (customer master, then load ownership), then the target load row. This is EI-1A's order (intake row, customer master, load row). Close locks only the intake row. |

**Background writers:** by owner decision, every work-item update increments, including attachment processing, classification and inbox sync. An operator whose open item was re-processed gets a 409 and sees the refreshed item. One no-op `UPDATE` (the case-to-load sync in `services/operations_case_service.py`) now skips rows whose value would not change, so unlinking a case does not bump its items' revisions.

**Names:** the column and response field is `row_revision`. Requests send `expected_row_revision` for the record in the path and `expected_load_row_revision` for a target load. These names avoid PR #39's `expected_revision`, which is the customer-confirmation id.

## 3. Affected tables and commands

| Table | Column | Trigger |
| --- | --- | --- |
| `loads` | `row_revision bigint not null`, check ≥ 1 | `trg_loads_row_revision` |
| `order_intake` | same | `trg_order_intake_row_revision` |
| `order_intake_drafts` | same | `trg_order_intake_drafts_row_revision` |
| `row_revision_floor` (new) | `floor_revision bigint` (one row) | none; kept by rollback |

| Command | Contract |
| --- | --- |
| `transition_load` (status) | `expected_status`, `expected_row_revision` |
| `transition_load` (assignment), `update_dispatch_assignment` | `expected_driver`, `expected_truck`, `expected_row_revision` |
| `update_load_fields`, `save_load_note`, `mark_load_missing_info`, `verify_load_booking`, `cancel_load`, `mark_load_ready_to_dispatch`, `apply_legacy_status_update`, `save_dispatch_progress`, `mark_load_ready_for_billing` | `expected_row_revision` (the load) |
| `update_load_from_work_item`, `link_work_item_to_load` | `expected_row_revision` (work item) and `expected_load_row_revision` (target) |
| `close_work_item` | `expected_row_revision` (work item) |
| `update_order_draft` | `expected_row_revision` (draft) |

Unchanged by owner decision: `create_load_from_work_item`, `approve_container_movements` and `confirm_work_item_customer` keep their durable or audit-proven guards and safe-retry contracts. They bump revisions as a side effect of their writes.

## 4. Forward SQL

File: [`database/row_revision_migration.sql`](../../database/row_revision_migration.sql), immediately before M-01 in `MIGRATION_ORDER` (`scripts/run_migrations.py`). It is idempotent; the runner applies it in one transaction and records it in `schema_migrations`. The file contains no `%`, because the runner passes it through the driver's parameter formatting.

```sql
-- row_revision_migration.sql  (M-02, LC-01B.2-P2-CLOSURE)
--
-- Purpose: database-managed BIGINT row revisions for optimistic concurrency
-- on loads, order_intake (work items) and order_intake_drafts. They replace
-- updated_at / review_status as version tokens. updated_at stays an audit
-- timestamp and is not touched by this migration.
--
-- Design record: docs/architecture/M02_ROW_REVISIONS.md (canonical).
--
-- Existing data: metadata-only column add (constant default) - no UPDATE
-- runs, so no updated_at value changes. Every existing row starts at the
-- base revision (1 on first application).
--
-- Rollback/reapply safeguard: row_revision_floor records the highest
-- revision ever issued. The rollback (bottom of this file) writes it
-- before dropping the columns and deliberately KEEPS the table. A later
-- re-application starts every row - and every new insert - at floor + 1,
-- so no revision held from before the rollback can ever match again.
--
-- Idempotent: re-running it (manually) changes nothing; the base is
-- re-derived from the same floor and existing columns are kept.
--
-- Locking (LC-01B.2-R3-DEADLOCK-CLOSURE): this file and its rollback first
-- take ACCESS EXCLUSIVE on order_intake_drafts, order_intake and loads -
-- all three or none. The ALTER/DROP statements need that lock anyway, so
-- this adds no lock strength. Business transactions do not share one table
-- order (link and update-load: order_intake then loads; movement approval:
-- drafts, intake, loads; the movement-identity trigger: loads then
-- order_intake; reads and joins in planner order), so blocking on one table
-- while holding another can close a wait cycle whatever order is listed.
-- Instead each attempt is NOWAIT inside a subtransaction: a failed attempt
-- releases what it took, and the script sleeps holding none of the locks
-- before retrying. It never queues ahead of business traffic for these tables.
--
-- MIG-SAFETY-01: include schema_migrations in that attempt. SHARE ROW
-- EXCLUSIVE admits readers and excludes writers, including uncommitted
-- registrations. Rollback also locks the row it will delete, since a
-- SELECT FOR UPDATE can coexist with the table lock. As in M-01, bound
-- each later lock wait (including the runner's registration sequence)
-- through transaction end by the caller's lock_timeout or a local 30 s
-- default. This does not limit overall statement execution or commit time.
--
-- Budget (LC-01B.2-R4-TIMEOUT-CLOSURE): one elapsed-time budget covers every
-- attempt - lock_timeout, or 30 s when unset - counted from the start of
-- the migration's transaction. It is checked before every attempt (so
-- before every retry) and after every attempt, failed or successful, and
-- each back-off sleeps at most what remains. PostgreSQL offers SQL no
-- monotonic clock, so elapsed time is summed from clock_timestamp() steps
-- floored at zero: it never decreases, and a clock step forward can only
-- make the refusal earlier. Past the budget the script fails with SQLSTATE
-- 55P03 and its transaction - the runner's, one per file - rolls back,
-- releasing any lock it took and changing nothing.

-- 0. Operational tables and registration, all or nothing --------------------
do $$
declare
    budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
    elapsed interval := interval '0';   -- only ever grows (see "Budget" above)
    mark timestamptz := now();          -- the budget counts from the transaction's start
    tick timestamptz;
    acquired boolean;
begin
    loop
        -- Before every attempt, the first and every retry.
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;

        acquired := false;
        begin
            lock table order_intake_drafts, order_intake, loads in access exclusive mode nowait;
            -- A standalone installation may have no runner tracking table.
            if to_regclass('schema_migrations') is not null then
                lock table schema_migrations in share row exclusive mode nowait;
            end if;
            acquired := true;
        exception when lock_not_available then
            null;  -- the subtransaction released whatever this attempt took
        end;

        -- After the attempt, failed or successful: a success past the budget
        -- is refused too (the locks go with the transaction's rollback).
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;
        if acquired then
            if current_setting('lock_timeout') = '0' then
                perform set_config('lock_timeout', '30s', true);
            end if;
            return;
        end if;

        -- Back off holding none of the attempted locks, never past the budget.
        perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
    end loop;
    raise exception using
        errcode = 'lock_not_available',
        message = 'M-02: operational tables and schema_migrations were not all acquired within '
            || budget::text || '; nothing was changed - retry when they are idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;

-- 1. The safeguard: highest revision issued before any rollback ------------
create table if not exists row_revision_floor (
    singleton boolean primary key default true check (singleton),
    floor_revision bigint not null check (floor_revision >= 0),
    recorded_at timestamptz not null default now()
);

-- 2. Trigger function: the only writer of row_revision ----------------------
-- INSERT: the base revision given as the trigger's argument (application
--   code cannot choose or rewind a revision).
-- UPDATE: old + 1, read under the row lock the UPDATE already holds, so
--   concurrent and repeated (same-transaction) updates get distinct values.
-- It touches only its own row: no other table is read or locked, so it
-- cannot change any lock order.
create or replace function bump_row_revision()
returns trigger
language plpgsql
as $$
begin
    if tg_op = 'INSERT' then
        new.row_revision := tg_argv[0]::bigint;
    else
        new.row_revision := old.row_revision + 1;
    end if;
    return new;
end;
$$;

do $$
declare
    base bigint := coalesce((select floor_revision from row_revision_floor where singleton), 0) + 1;
    t text;
begin
    foreach t in array array['loads', 'order_intake', 'order_intake_drafts'] loop
        -- 3. Column: constant default = base, so the add is metadata-only.
        if not exists (
            select 1 from information_schema.columns
            where table_schema = current_schema() and table_name = t and column_name = 'row_revision'
        ) then
            execute 'alter table ' || quote_ident(t) || ' add column row_revision bigint not null default ' || base;
        end if;

        -- 4. Positive-revision check.
        if not exists (
            select 1 from pg_constraint
            where conrelid = t::regclass and conname = t || '_row_revision_positive'
        ) then
            execute 'alter table ' || quote_ident(t) || ' add constraint '
                || quote_ident(t || '_row_revision_positive') || ' check (row_revision >= 1)';
        end if;

        -- 5. Trigger (default ENABLE mode: a restore or replication apply under
        -- session_replication_role = replica keeps stored revisions). Inserts start at base (passed as the trigger argument,
        -- so the function reads no other table); updates add one.
        execute 'drop trigger if exists ' || quote_ident('trg_' || t || '_row_revision') || ' on ' || quote_ident(t);
        execute 'create trigger ' || quote_ident('trg_' || t || '_row_revision')
            || ' before insert or update on ' || quote_ident(t)
            || ' for each row execute function bump_row_revision(' || quote_literal(base::text) || ')';
    end loop;
end
$$ language plpgsql;
```

## 5. Rollback SQL

Roll back the application code first. Run the following SQL in one transaction. It acquires all three tables and the registration together under sections 1C and 1D. On `55P03`, roll the transaction back explicitly before retrying. This is the commented rollback at the end of the migration file.

```sql
begin;
do $$
declare
    budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
    elapsed interval := interval '0';   -- only ever grows (see "Budget" above)
    mark timestamptz := now();          -- the budget counts from the transaction's start
    tick timestamptz;
    acquired boolean;
begin
    loop
        -- Before every attempt, the first and every retry.
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;

        acquired := false;
        begin
            lock table order_intake_drafts, order_intake, loads in access exclusive mode nowait;
            lock table schema_migrations in share row exclusive mode nowait;
            perform 1 from schema_migrations where filename = 'row_revision_migration.sql'
                for update nowait;
            acquired := true;
        exception when lock_not_available then
            null;  -- the subtransaction released whatever this attempt took
        end;

        -- After the attempt, failed or successful: a success past the budget
        -- is refused too (the locks go with the transaction's rollback).
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;
        if acquired then
            if current_setting('lock_timeout') = '0' then
                perform set_config('lock_timeout', '30s', true);
            end if;
            return;
        end if;

        -- Back off holding none of the attempted locks, never past the budget.
        perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
    end loop;
    raise exception using
        errcode = 'lock_not_available',
        message = 'M-02: operational tables and schema_migrations registration were not all acquired within '
            || budget::text || '; nothing was changed - retry when they are idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;
insert into row_revision_floor (singleton, floor_revision)
select true, greatest(
    coalesce((select max(row_revision) from loads), 0),
    coalesce((select max(row_revision) from order_intake), 0),
    coalesce((select max(row_revision) from order_intake_drafts), 0))
on conflict (singleton) do update
    set floor_revision = greatest(row_revision_floor.floor_revision, excluded.floor_revision),
        recorded_at = now();
drop trigger if exists trg_loads_row_revision on loads;
drop trigger if exists trg_order_intake_row_revision on order_intake;
drop trigger if exists trg_order_intake_drafts_row_revision on order_intake_drafts;
drop function if exists bump_row_revision();
alter table loads drop constraint if exists loads_row_revision_positive;
alter table order_intake drop constraint if exists order_intake_row_revision_positive;
alter table order_intake_drafts drop constraint if exists order_intake_drafts_row_revision_positive;
alter table loads drop column if exists row_revision;
alter table order_intake drop column if exists row_revision;
alter table order_intake_drafts drop column if exists row_revision;
delete from schema_migrations where filename = 'row_revision_migration.sql';
commit;
```

- **Kept on purpose:** `row_revision_floor`. It is the reapply safeguard. Drop it only with written owner approval, and only if M-02 will never be applied to that database again.
- **Data impact:** only the M-02 columns, triggers, function and constraints are removed. Operational columns, `updated_at` values and both `updated_at` triggers are unchanged (measured).
- **Re-application:** run the migration again (the runner applies it, since rollback removed its `schema_migrations` row). Revisions restart at `floor + 1`.

## 6. Test plan and acceptance

| ID | Test | File |
| --- | --- | --- |
| R1a–R4b | Reproductions at `c85982c` (all fail there) | `docs/architecture/evidence/lc01b2_p2/repro_at_c85982c.py` |
| R1a–R4e | The same scenarios under the new contracts, plus stale no-ops with zero side effects, competing links, link racing update-load | `tests/integration/operations_inbox/test_lc01b2_p2_closure.py` |
| M1–M7 | Runner, idempotency, insert base, client-set revisions overridden, same-transaction and concurrent increments, adjacent ids, rollback, reapply safeguard (two cycles) | `tests/integration/operations_inbox/test_m02_row_revision_migration.py` (PostgreSQL 16.15 and 17.12) |
| Contracts | 16 rows required, revisions as decimal strings, no timestamp contract anywhere, stale record named | `tests/test_lc01b2_contracts.py` |
| Regression | Exact ids and revisions above 2^53, missing/stale/current matrix with zero-write snapshots, competing writers, Streamlit page frame | `tests/integration/operations_inbox/test_lc01b2_concurrency.py` |
| Web | Pins at open or selection, own-write re-pin, stale notices, isolation; desktop and phone | `web/tests/lc01b2-version-pinning.test.tsx`, `web/e2e/lc01b2-version-isolation.spec.ts` |
| R2 repro | Reproductions at `8e6ea09` (S1, S2, M8a, M8b and the skipped-fields Update Load case fail there) | `docs/architecture/evidence/lc01b2_r2/` |
| S1–S3, API | Container tabs keep separate snapshots; Active Status reload and save restart the form from the current record; releasing one record leaves the others; update-load, link and close return authoritative revisions, the skipped-fields case included | `tests/integration/operations_inbox/test_lc01b2_r2_closure.py` |
| M8a, M8b | A writer in flight when the rollback starts is covered by the floor. A writer arriving after the sample waits. Writes between rollback and re-application; the obsolete revision is refused; table ACLs are preserved | `tests/integration/operations_inbox/test_m02_row_revision_migration.py` (PostgreSQL 16.15 and 17.12) |
| R3 repro | L1, L2, L3, L4 (drafts first), L6 and L7 fail at `658898e` (deadlocks; L6 only lacks the bounded, explained refusal). With the blocking order swapped to the business order, L4 (`loads` first) and L7 still deadlock | `docs/architecture/evidence/lc01b2_r3/` |
| L1–L7 | Link paused after its intake lock vs the forward migration (L1) and the rollback (L2). A fresh runner application vs an intake-then-loads writer (L3). Loads-first and drafts-first writers vs both directions (L4). Writers arriving during the migration wait and then get a fresh revision (L5). Bounded clean refusal with nothing changed (column, floor, `schema_migrations`), both directions (L6). Mixed-order writers across three forward/rollback/re-apply cycles: no deadlock, every attempt completes or is refused cleanly (L7) | `tests/integration/operations_inbox/test_m02_lock_order.py` (PostgreSQL 16.15 and 17.12) |
| R4 repro | T1 (both directions: acquired after 65 and 58 ms against a 20 ms budget) and T5 (both directions) fail at `1de3e0b`; T2 to T4 and T6 pass there | `docs/architecture/evidence/lc01b2_r4/` |
| MIG-SAFETY-01 | Registration table, concurrent insert, sequence, deregistration table and row conflicts. Verify rollback, operational writes, caller timeout restoration and retry through the runner. | `tests/integration/operations_inbox/test_m02_registration.py` |
| T1–T6 | Blocker released during the first back-off with a 20 ms budget: refused, never acquired late (T1). Blocker released before the deadline: acquired (T2). Blocker held past the deadline: refused within budget + 100 ms (T3). Repeated failed NOWAIT attempts: refused at 600 to 700 ms, with no table held at any sampled back-off (T4). Budget already spent in the transaction: refused before any attempt (T5). Ordinary write after a refusal (T6). All in both directions, with no locks, schema, trigger, floor or `schema_migrations` change after a refusal | `tests/integration/operations_inbox/test_m02_lock_budget.py` (PostgreSQL 16.15 and 17.12) |
| R2 web | `repinTo` adopts an unchanged returned revision and ignores another load's. The mock enforces both contracts: stale target, stale item, informed retry, Update Load after skipped and ordinary updates | `web/tests/lc01b2-version-pinning.test.tsx`, `web/e2e/lc01b2-version-isolation.spec.ts` |

Acceptance criteria:

- [x] Every reproduction fails at `c85982c` and its closure test passes at the new head.
- [x] M-02 is applied only to disposable databases, verified on PostgreSQL 16.15 and 17.12, rollback and reapply included.
- [x] No `updated_at` or `review_status` version contract remains in commands, API schemas, web or Streamlit (static check in `tests/test_lc01b2_contracts.py`).
- [x] All 16 rows require their revision contracts; link and update-load require both.
- [x] A missing revision is 422 before any transaction. A stale one is 409 with zero writes, no-ops included.
- [x] Revisions and ids above 2^53 round-trip exactly.
- [x] A stale Streamlit form is refused; the expected revision is the one captured at open.
- [x] Of competing links to different loads, exactly one succeeds.
- [x] EI-1A lock-order, PR #39 and PR #40 suites pass.
- [x] Requests held across a rollback and re-application are refused, through the API.
- [x] R2: every reproduction fails at `8e6ea09`, except S2b, a control, and its closure passes at the new head.
- [x] R2-P2-01: container tabs keep separate snapshots; widgets reset on release, in the dispatch workspace and Active Status.
- [x] R2-P2-02: the rollback is serialized against writers before sampling. Lock order is consistent. The forward migration, idempotent re-run and ACLs are preserved, on PostgreSQL 16.15 and 17.12.
- [x] R2-P2-03: Update Load stays usable after all-fields-skipped and ordinary updates; conflict recovery is unchanged.
- [x] R2-P3-01: the browser mock enforces both revision contracts.
- [x] R3: the reported deadlock and its siblings reproduce at `658898e`, and a swapped blocking order still deadlocks. All of L1 to L7 pass at the new head, with no deadlock in any run.
- [x] R3: atomic increments, transaction semantics, floor correctness and obsolete-request refusal are preserved (M1 to M8b). EI-1A order, PR #39 and PR #40 are unchanged (no application code change).
- [x] R4: T1 and T5 reproduce the budget overrun at `1de3e0b`. All of T1 to T6 pass at the new head in both directions. The budget is checked before and after every attempt, sleeps are capped, and a refusal leaves nothing behind.
- [x] R4: the all-or-nothing NOWAIT strategy, table order, revision integrity (M1 to M8b), the lock-order regressions (L1 to L7) and ordinary writes are preserved.
- [ ] Independent review of the remediation (the implementer cannot certify it).

## 7. Outstanding

- **LC-08-SCHEMA-01 (separate, outstanding):** no repository migration creates the `loads` columns `current_location`, `eta`, `live_load_status`, `live_unload_status` and `last_driver_update` that `save_dispatch_progress` writes. The command carries the revision contract and is tested with a mocked connection, plus its missing-revision refusal on PostgreSQL. It is **not** fully certified. A fix needs its own migration and approval.
- **Ungoverned Streamlit inbox path:** `pages_app/operations_inbox.py` calls `update_load_from_inbox_item` directly, not through the command. The revision parameters are optional there, so that page is unchanged and unprotected by them. This predates the change; migrating it is follow-up work.
- **AUTH-READ-01 (separate, outstanding):** carried from LC-01B.2, unchanged by this closure.
- **Production PostgreSQL version:** not assumed. The migration is certified on 16.15 and 17.12 only.
- **Restore from backup (not covered automatically):** a point-in-time restore brings back older revisions *and* an older `row_revision_floor`, so the database cannot tell which revisions clients may still hold. Procedure, not yet automated:
    1. Before restoring, record the current highest `row_revision` across the three tables.
    2. After restoring, run the rollback block.
    3. Set `row_revision_floor.floor_revision` to at least the recorded value.
    4. Re-apply the migration.
