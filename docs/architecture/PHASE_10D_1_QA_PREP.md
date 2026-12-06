# Phase 10D-1 — QA Safety, Source Verification, and Migration Preparation

Bounded preparation pass for subphase 10D-1 (`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s Task 4). **Planning and read-only discovery only** — no SQL executed, no database accessed or modified, no migration run, no application code changed, no Streamlit code deleted, nothing committed or pushed, PR #19 untouched, no work past 10D-1 begun. Architecture decisions already approved in principle (`BUSINESS_REQUIREMENTS.md` §12, `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s "Resolved decisions"/"Architecture review dispositions") are carried forward unchanged except where this pass's findings (E-01 through E-05) found concrete evidence of a defect — those corrections are made directly in the plan doc, not reopened here as a debate.

---

## A. Verified repository baseline

```
Repo root:      C:/GitHub/calitrans_tms_postgres_upgrade_clean
Branch:         master
Remote:         https://github.com/Vreza75/calitrans_tms.git
origin/master:  978ce8abdd69dac47fa155cb29b4147542bb5371  (2026-11-23 08:49:10 -0600)
Local HEAD:     978ce8a  — matches origin/master exactly, confirmed by `git fetch` + `git rev-parse`.
```
The reported base (`978ce8a`, Phase 10C merged, PR #26) is **confirmed accurate**, not assumed. `git status --short` shows only this session's own planning-doc edits (all under `docs/architecture/`, all `??` untracked, none destructive) — no other uncommitted work exists anywhere in the tree to preserve or lose. PR #19 was not touched by any command in this pass (no `git` command referenced it).

---

## B. E-01 through E-05 dispositions

All five are corrected directly in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` (schema/flag/constraint changes, not a rewrite of the surrounding design). Summary:

- **E-01 (concurrency design):** extended the global lock order to include the `loads` row as position 0 — verified against the actual `apply_transition` source, which already locks it first; the design composes with that existing lock rather than duplicating it. Added the missing-row/concurrent-first-insert race case for `driver_compliance_items` (no row exists yet to lock, so a new partial unique index — `uq_driver_compliance_items_one_current` — is the only mechanism that can serialize two concurrent "create the first record" attempts) and an `is_current` column to make "current item" a direct lookup instead of a derived inference. See plan §2.3, §2.4b.
- **E-02 (flag semantics):** replaced the single `OWNER_OPERATOR_SAFEGUARDS_ENABLED` boolean with four independent flags (`WORKSPACE_VISIBLE`, `FEATURES_ENABLED`, `ELIGIBILITY_ENFORCED`, `MAINTENANCE_MODE`), each with explicit pre-/post-real-data safety semantics. Key correction: the overlap constraint has **no** flag at all (a database `EXCLUDE`/unique constraint can't be toggled by application config); only the eligibility hard-block is genuinely flag-gated post-activation. See plan §2.14.
- **E-03 (vehicle backfill):** added `started_at_unknown`/`ended_at_unknown` boolean markers to both `driver_enrollments` and `driver_vehicle_history` (disambiguating "unknown" from "still current," which a bare null cannot do across two meanings), and fixed the backfill rule so an `Ended` enrollment's vehicle-history row is backfilled as already-ended too, never left reading as "current." See plan §2.1, §2.2, §2.13.
- **E-04 (outstanding assignment policy):** tightened the default from "multiple simultaneous `Proposed` offers allowed" to "at most one outstanding (`Proposed` or `Accepted`) assignment per load" — **explicitly not finalized**, a recommended default pending the owner's confirmation (see §J below). See plan §2.4, §2.4d.
- **E-05 (compliance ownership):** removed `INSPECTION` from the person-level `compliance_item_types` seed list (it duplicated `driver_vehicle_history`'s own registration/inspection fields) and deferred `INSURANCE` entirely (ownership — person/vehicle/company-policy — is unclassified; seeding it would have silently encoded an unmade decision). Added `driver_vehicle_history.suitability_status` (defaults `Pending Verification`, same "never defaults to valid" principle as compliance items) so a replacement truck cannot inherit the prior truck's verified status. See plan §2.2, §2.3.

---

## C. Complete assignment write-path inventory

Read-only source audit, `git grep` across the full repository. **No code modified.**

| Path | Classification | Notes |
|---|---|---|
| `api/routers/loads.py::assign_driver_endpoint` / `transition_load_endpoint` → `application/loads/commands.py::transition_load` → `services/dispatch_transition_service.py::apply_transition` | **Canonical — requires migration (10D-4 integration target).** The only driver-assignment write path `api/routers/loads.py` ever calls (verified by reading the full router file). Already has `FOR UPDATE` row locking and `expected_driver`/`expected_truck` optimistic concurrency. | 10D-4 extends this exact function — see plan §2.11. |
| `application/dispatch/commands.py::update_dispatch_assignment` (called only from `pages_app/dispatch_board.py`'s "Save Status Update" button, driver/truck/chassis-only branch) | **Requires migration — newly confirmed in this pass, not accounted for by the second-session plan.** Writes via `db_client.py::update_row_fields`'s single conditional `UPDATE`, no preceding row lock. Does not call `apply_transition`. | **Recommended disposition (not implemented, requires sign-off — see §J):** converge onto `apply_transition`, mirroring the precedent this function's own docstring documents (Phase 5B already did the same convergence for status transitions). Must happen before `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` is ever turned on, or this button bypasses the safeguard. |
| `application/dispatch/commands.py::apply_legacy_status_update` (called only from `pages_app/dispatch_board.py::_render_legacy_status_tab`) | **Requires migration or explicit retirement decision.** Same write mechanism as above, documented in its own docstring as a pre-Phase-5B gap "not fixed here." Lower traffic (pre-dispatch-stage loads only) but still live. | Flagged for the same decision as the row above — see §J. Not resolved in this pass. |
| `application/dispatch/commands.py::save_dispatch_progress`, `mark_load_ready_for_billing`, `log_dispatch_communication` | **Read-only with respect to this finding / confirmed dead-end.** None write `"Driver Name"`/`"Truck Assigned"` — `save_dispatch_progress` writes location/ETA/live-load-status fields; `mark_load_ready_for_billing` writes `Status` only; `log_dispatch_communication` writes to `dispatch_messages`, not `loads`. | No action needed. |
| `pages_app/admin.py::_upsert_driver` | **Confirmed dead** (Task 1 #3, prior audit, re-confirmed: no import site anywhere). Writes driver *record* fields (license, DOB, truck attributes), not assignments. | Out of scope for the assignment-specific finding; tracked separately in `TECH_DEBT.md` #1. |
| `pages_app/orders_management.py`, `pages_app/port_houston_integration.py`, `pages_app/active_status.py`, `pages_app/dashboard.py`, `services/tms_data_service.py`, `services/profittools_export.py`, `services/load_matching_service.py`, `services/dispatch_card_view_model.py`, `services/customer_status_email_service.py`, `services/workflow_status.py`, `repositories/load_repo.py`, `repositories/load_query_repo.py` (all appeared in the broad `"Driver Name"`/`driver_name` grep) | **Read-only.** Every one of these reads `driver_name`/`"Driver Name"` (display, matching, export, status derivation) — none issues an `UPDATE`/`INSERT` touching it. Verified by inspecting each match, not assumed from the filename alone. | No action needed. |
| `scripts/sample_data.py` | **Read-only with respect to live assignment data; writes only synthetic QA rows.** Inserts fictional driver profiles tagged `SYNTHETIC-CALITRANS-QA::<dataset>` under its own three-factor safety gate — not a production write path. | No action needed; this is the existing QA data-seeding tool 10D-1/10D-6 reuse, not a gap. |
| `admin_pages.py::render_drivers_admin` | **Canonical for driver-record creation (not assignment)** — writes via `application/admin/commands.py::create_driver`, the narrow 5-field path already flagged for supersession in Task 3. Does not touch `"Driver Name"`/`"Truck Assigned"` on `loads`. | Unrelated to the assignment-write-path finding; tracked in Task 3/`TECH_DEBT.md` #1-#2. |
| Workers (`workers/processor.py`), bulk imports, administrative scripts (`scripts/*.py` beyond `sample_data.py`/`run_migrations.py`/`verify_schema.py`) | **No driver-assignment write path found.** Grepped for `"Driver Name"`/`"Truck Assigned"`/`driver_name=`/`truck_assigned` across `workers/`, `scripts/`; no match beyond `sample_data.py` (synthetic-only, above) and `run_migrations.py`/`verify_schema.py` (schema tooling, not row-data writes). | No unresolved path found here. If a future script is added that writes these columns, it must route through the canonical command, not a direct `execute()`. |

**Bottom line:** three live write paths touch `loads."Driver Name"`/`"Truck Assigned"` (one Next.js-facing, two Streamlit-facing), not one. This is a correction to the prior plan draft, which had flagged the second/third paths as "not fully confirmed" rather than stating them as fact. See §J for the required owner decision on paths #2/#3.

---

## D. QA database isolation assessment

**Read-only discovery only — no database contents accessed, no SQL executed.**

The repository already has a mature, two-layer QA/disposable-database safety system. Nothing new needs to be built; 10D-1 reuses it.

**Layer 1 — connection-time guard (`db_client.py::_enforce_qa_database_safety`, wired into `get_engine()`):**
- Opt-in via `CALITRANS_ALLOW_QA_DATA=YES_I_UNDERSTAND_QA_DATA_ONLY` — a no-op (zero behavior change) when unset, which is every normal production/dev run.
- Requires a second, independent env var, `CALITRANS_QA_DATABASE_IDENTITY`, to exactly match the target's `host[:port]/database` string (no credentials in this value) — a `qa`/`test`/`dev`-shaped name alone is not sufficient.
- Loopback-host-only allowlist (`127.0.0.1`, `[::1]`) — rejects any remote host even with a QA-shaped database name.
- Rejects query-string/libpq-environment-variable connection-target overrides (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGSERVICE`, `PGSERVICEFILE`, and in-URL `host=`/`hostaddr=`/`port=`/`dbname=`/`service=` query params) — closes DNS-rebinding-style and multi-host/unix-socket bypass attempts.
- Pins the validated loopback address as `hostaddr` on the created `Engine` so a later environment change cannot retroactively redirect an already-built connection.
- Covered by 60+ existing tests in `tests/test_database_url_safety.py` — this is a hardened, already-adversarially-tested mechanism, not something to second-guess or duplicate.

**Layer 2 — data-seeding guard (`scripts/sample_data.py::assert_safe_target`):** independent three-factor check (exact `ALLOW_VALUE` acknowledgement, exact identity match, dataset-name allowlist regex) before any write; every seeded row tagged `SYNTHETIC-CALITRANS-QA::<dataset>`. Documented in `docs/SAMPLE_DATA_GUIDE.md`.

**Layer 3 — real-Postgres concurrency test convention (`MIGRATION_TEST_DATABASE_URL`):** `tests/test_dispatch_transition_concurrency.py` and `tests/test_driver_assignment_concurrency.py` already exist and already exercise genuine two-thread concurrency against a real disposable Postgres, gated by this env var. Its own fixture refuses to run if the value equals the app's configured `DATABASE_URL` — a weaker, single-factor check than Layer 1's. **Observation (not a 10D defect, a pre-existing property):** this convention does not itself set `CALITRANS_ALLOW_QA_DATA`/`CALITRANS_QA_DATABASE_IDENTITY`, so Layer 1's guard is a no-op for these specific tests today. **Recommendation for 10D's own concurrency tests (§H):** additionally set the Layer 1 env vars alongside `MIGRATION_TEST_DATABASE_URL`, for defense-in-depth, rather than relying on the single self-check alone — a small, additive improvement to the existing pattern, not a new mechanism.

**What target currently exists, per documentation:** `docs/SAMPLE_DATA_GUIDE.md`/`TESTING_MATRIX.md` reference `127.0.0.1:5433/calitrans_qa` as the project's standing disposable QA Postgres target. **This pass did not connect to it or verify it is currently running** (explicitly restricted) — only that the documentation describes it and that the guard code correctly validates a connection string shaped like it.

**What provisioning mechanism exists:** **none, found by this audit.** No `docker-compose.yml` or equivalent exists anywhere in the repository (confirmed by glob — zero matches). The `127.0.0.1:5433/calitrans_qa` target is assumed already running on whatever machine runs these tests/scripts; nothing in this repo can stand it up automatically. This matches `TESTING_MATRIX.md`'s own prior finding ("no documented provisioning/teardown runbook for the QA Postgres instance itself").

**Explicit, important boundary restated:** the developer's current local/dev database, whatever it is, **must not be assumed disposable**. Only a target that (a) a human has independently confirmed is disposable, (b) is loopback-only, and (c) is positively acknowledged via both `CALITRANS_ALLOW_QA_DATA` and `CALITRANS_QA_DATABASE_IDENTITY` passes Layer 1's guard — and even then, Layer 1 being satisfied is a necessary, not sufficient, confirmation that the *human* intends that specific database to be written to by this phase's feasibility spike or tests.

**Isolation verdict for 10D-1: not yet independently confirmed — requires a human to either (a) confirm `127.0.0.1:5433/calitrans_qa` is currently running, accessible, and genuinely disposable, or (b) stand up a fresh disposable Postgres instance meeting the same criteria.** Neither action is taken by this planning pass. If (b) is needed, exact requirements: PostgreSQL (version to be confirmed by whoever provisions it — see §E's version-check SQL), loopback-bound (`127.0.0.1` or `::1`), a database name containing one of `dev`/`development`/`test`/`testing`/`qa`/`sandbox`/`scratch`/`disposable` (per `scripts/sample_data.py::SAFE_NAME_TOKENS`), **not** a generic name like `postgres`, with credentials distinct from any production credential set, and `btree_gist`-capable (superuser or an equivalent extension-creation grant on that instance). **Request for separate authorization:** if no such instance currently exists and reachable, authorization is needed to provision one (locally or via an ephemeral cloud instance) before 10D-1's feasibility spike (§E) can actually run.

---

## E. PostgreSQL feasibility spike procedure (prepared, not executed)

**This SQL is not run by this pass.** It is provided for a human to execute, by hand or via a reviewed script, against the QA target confirmed/provisioned per §D — after separate authorization, per the task's own restriction.

```sql
-- Spike 1: PostgreSQL version.
select version();

-- Spike 2: btree_gist availability and extension-creation permission.
select * from pg_available_extensions where name = 'btree_gist';
create extension if not exists btree_gist;
select * from pg_extension where extname = 'btree_gist';  -- confirm it actually landed

-- Spike 3: minimal EXCLUDE-constraint behavior, isolated from the real schema
-- (a throwaway table, not driver_assignments itself - this spike only proves
-- the mechanism works on this Postgres instance, independent of 10D's actual
-- migration).
create table if not exists _spike_assignments (
    id bigserial primary key,
    resource_key text not null,
    window_range tstzrange not null,
    status text not null default 'Proposed',
    constraint _spike_no_overlap
        exclude using gist (resource_key with =, window_range with &&)
        where (status in ('Proposed','Accepted'))
);

-- Spike 4: concurrent overlapping assignment rejection.
-- Run as two separate, genuinely concurrent sessions/transactions (not
-- sequential in one psql session) - e.g. two terminals, or a script opening
-- two connections:
--   Session A:
begin;
insert into _spike_assignments (resource_key, window_range)
values ('driver-1', tstzrange('2026-12-01 08:00+00', '2026-12-01 10:00+00'));
-- (hold open, do not commit yet)
--   Session B, started while A is still open:
insert into _spike_assignments (resource_key, window_range)
values ('driver-1', tstzrange('2026-12-01 09:00+00', '2026-12-01 11:00+00'));
-- Expected: Session B either blocks until A commits/rolls back, then raises
-- a unique_violation/exclusion_violation on commit; or raises immediately
-- depending on lock timing. Either way, exactly one of A/B must succeed.
--   Session A:
commit;

-- Spike 5: adjacent non-overlapping assignment acceptance (must succeed, not
-- be falsely rejected by an off-by-one range-boundary mistake).
insert into _spike_assignments (resource_key, window_range)
values ('driver-1', tstzrange('2026-12-01 10:00+00', '2026-12-01 12:00+00'));
-- Expected: succeeds - tstzrange's default [) bounds make 10:00 the start of
-- this window and the end of the prior one, which do not overlap.

-- Spike 6: invalid time-range rejection (mirrors the planned
-- `check (planned_ends_at > planned_starts_at)` constraint - test it
-- directly, not just the EXCLUDE behavior).
create table if not exists _spike_range_check (
    id bigserial primary key,
    starts_at timestamptz not null,
    ends_at timestamptz not null,
    check (ends_at > starts_at)
);
insert into _spike_range_check (starts_at, ends_at)
values ('2026-12-01 10:00+00', '2026-12-01 09:00+00');  -- expected: raises check_violation
insert into _spike_range_check (starts_at, ends_at)
values ('2026-12-01 10:00+00', '2026-12-01 10:00+00');  -- expected: raises check_violation (zero-length window)

-- Spike 7: one-outstanding-assignment-per-load constraint - SUBJECT TO E-04'S
-- OWNER APPROVAL (§J). Do not treat a passing result here as authorization
-- to build this constraint for real - it only proves the mechanism works if
-- and when the business confirms the policy.
alter table _spike_assignments add column load_key text;
update _spike_assignments set load_key = 'LOAD-1';
create unique index _spike_one_outstanding_per_load
    on _spike_assignments (load_key)
    where status in ('Proposed', 'Accepted');
-- Then repeat spike 4's two-session pattern with the same load_key and two
-- different resource_key values, to prove a second concurrent *load*-level
-- outstanding assignment is rejected even for a different driver.

-- Cleanup (run after the spike, same disposable target only):
drop table if exists _spike_assignments;
drop table if exists _spike_range_check;
-- Leave btree_gist installed if it was newly created and the result was
-- positive - 10D-2 onward will need it. Document whether it was already
-- present or newly created by this spike, either way.
```

**If `btree_gist` is unavailable** (spike 2 fails — extension not permitted on the hosting project): the equivalent concurrency-protection design is `SELECT ... FOR UPDATE` on the `driver_enrollments` row (already position 1 in the lock order, §2.4b) plus an application-level range-overlap query (`SELECT ... WHERE enrollment_id = :id AND status IN ('Proposed','Accepted') AND tstzrange(planned_starts_at, planned_ends_at) && tstzrange(:new_start, :new_end)`) run **inside** that same lock, before the insert — since the enrollment row is already exclusively locked by resource-1 of the existing order, no second assignment attempt for that same enrollment can be mid-flight concurrently, making the overlap check race-free by construction rather than by a database constraint. Test plan for this fallback: the same spike-4-style two-session test, but asserting the *second* session blocks on the enrollment lock (not the insert itself) and then, after the first commits, correctly sees the first's row and raises an application-level conflict — proving the equivalence the review required, not just asserting it.

---

## F. Driver backfill manifest template

Blank template created: `docs/architecture/PHASE_10D_1_BACKFILL_MANIFEST_TEMPLATE.csv`. Columns, and who fills each:

| Column | Filled by | Notes |
|---|---|---|
| `drivers_id` | A separately-authorized **read-only** export (`select id, driver_name, status from drivers order by id` run against the actual current application database, by someone with that access — not run by this planning pass) | Needed to tie the manifest back to real rows at migration time. |
| `driver_name` | Same export as above | Cross-checked against `duplicate_or_ambiguous_name` below. |
| `calitrans_driver_number` | **CaliTrans (the owner/dispatcher), not invented.** | The actual, real-world number already in use for this driver — per `BUSINESS_REQUIREMENTS.md` §2.1/RESOLVED-1, never guessed from row order. |
| `relationship_status` | CaliTrans | Plain-language current status (e.g. "active," "on leave," "left company 2026"), mapped by 10D-2's migration script into `driver_enrollments.status`/`availability` per the table in plan §2.13 — not pre-coded into this column itself, so the owner doesn't need to know the schema's internal vocabulary. |
| `operational_availability` | CaliTrans | Whether currently dispatchable, independent of the above (a driver "on leave" is still enrolled but unavailable). |
| `enrollment_started_at` / `enrollment_started_at_unknown` | CaliTrans, from records if available | Leave the date blank and set `_unknown` to `TRUE` if genuinely not known — never leave both blank (ambiguous). |
| `enrollment_ended_at` / `enrollment_ended_at_unknown` | CaliTrans, only for a driver who has left | Same unknown-marker convention. |
| `current_truck_identifier` | CaliTrans | Truck number/VIN as currently on file informally. |
| `duplicate_or_ambiguous_name` | Filled in during review if two rows share a name | Per D-05 — flagged for disambiguation, never silently merged. |
| `exception_notes` | Whoever reviews the completed manifest | Free text for anything that doesn't fit the mapping cleanly. |
| `owner_verified` | CaliTrans (owner), set to `TRUE` only after reviewing the completed row | **10D-2's migration must not run against any row where this is not `TRUE`** — this is the human-review gate the plan's §2.13 refers to. |

**Sequence initialization (so new numbers cannot collide with historical/backfilled ones):** `driver_number_seq` is created with its starting value set to `(max(calitrans_driver_number) across every owner-verified manifest row) + 1`, computed once the manifest is complete — **not** `1` and **not** guessed in advance of having the real numbers. If any manifest row's `calitrans_driver_number` is later found to be wrong after the sequence is already initialized, correcting it is a disclosed forward-correction (per plan §2.14), not a sequence reset.

---

## G. Revised migration specification (non-destructive; not drafted as an executable file)

Consolidates the schema shape across `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.1-§2.4 as corrected by E-01/E-03/E-04/E-05, for review as one spec. **No `.sql` file is created by this pass.**

**Database objects (additive only):**
- New tables: `driver_enrollments`, `driver_vehicle_history`, `compliance_item_types`, `driver_compliance_items`, `driver_compliance_alerts`, `driver_assignments`, `assignment_rejection_log`.
- New sequence: `driver_number_seq` (initialized per §F above, not at `1`).
- New extension (conditional on §E's spike result): `btree_gist`.
- No column on any existing table (`drivers`, `loads`, etc.) is dropped, retyped, or renamed.

**Foreign keys:** `driver_enrollments.driver_id → drivers.id`; `driver_vehicle_history.enrollment_id → driver_enrollments.id`; `driver_compliance_items.driver_id → drivers.id`, `.item_type → compliance_item_types.item_type`, `.supersedes_item_id → driver_compliance_items.id` (self-referential), `.verified_by → app_users.id`; `driver_compliance_alerts.compliance_item_id → driver_compliance_items.id`, `.acknowledged_by → app_users.id`; `driver_assignments.enrollment_id → driver_enrollments.id`, `.load_id → loads.id`; `assignment_rejection_log.enrollment_id → driver_enrollments.id`, `.attempted_load_id → loads.id`, `.conflicting_assignment_id → driver_assignments.id` (nullable), `.actor_id → app_users.id`.

**Unique constraints:** `driver_enrollments.driver_number` (table-wide); `uq_driver_enrollments_one_active (driver_id) where status='Active'`; `uq_driver_vehicle_history_one_current (enrollment_id) where ended_at is null`; `uq_driver_compliance_items_one_current (driver_id, item_type) where is_current`; `driver_assignments_no_overlap` (`EXCLUDE` constraint, or its fallback per §E); `uq_driver_assignments_one_outstanding_per_load (load_id) where status in ('Proposed','Accepted')` — **pending §J's E-04 confirmation**; `driver_compliance_alerts (compliance_item_id, threshold_days)`.

**`CHECK` constraints:** `driver_enrollments`: `status in ('Active','Ended')`, `availability in ('Active','Inactive')`, `started_at is null or ended_at is null or ended_at >= started_at`. `driver_vehicle_history`: `suitability_status in ('Pending Verification','Verified','Rejected')`. `driver_compliance_items`: `status in ('Pending Verification','Verified','Rejected','Expired')`. `driver_assignments`: `status in ('Proposed','Accepted','Declined','Cancelled','Completed','Released')`, `planned_ends_at > planned_starts_at`.

**Indexes (beyond the unique ones above):** none additionally required at this phase's scale (10-25 owner-operators) — flag for revisit only if query plans against real QA data show a need.

**Transaction boundaries:** every multi-statement write (backfill batch, `create_assignment`, `end_enrollment`, renewal, etc.) runs inside one `db_client.transaction()` block, matching the existing `apply_transition` convention — never auto-committed statement-by-statement.

**Backfill manifest validation:** 10D-2's migration script refuses to insert any row where the manifest's `owner_verified` column is not `TRUE` (§F) — a partial, honest backfill (some drivers resolved, some still pending) is acceptable; a silent guess is not.

**Idempotency:** every `CREATE TABLE`/`CREATE INDEX`/`CREATE EXTENSION` uses `IF NOT EXISTS`; the backfill insert loop checks for an existing `driver_enrollments` row for a given `driver_id` before inserting (keyed by the manifest's `drivers_id`), so a second run against the same target is a no-op, consistent with every existing migration file's own convention (`database/*.sql` already uses this pattern throughout).

**Migration ordering:** appended to the end of `scripts/run_migrations.py::MIGRATION_ORDER` as a new filename once drafted (future pass) — no reordering of existing entries needed since every new table only references `drivers`/`loads`/`app_users`, all of which already exist earlier in that list.

**QA-only rollback:** `DROP TABLE IF EXISTS` for all seven new tables (reverse FK order), `DROP SEQUENCE IF EXISTS driver_number_seq`, `DROP EXTENSION IF EXISTS btree_gist` (only if newly created by this phase, not if it pre-existed for another reason) — QA target only, per plan §2.14.

**Production-compatible recovery:** per plan §2.14's four-flag model and priority-ordered recovery list — not a drop, ever, once real records exist.

**Required backup/restore verification:** confirm (not newly build) that the production Postgres backup/restore drill `PRODUCTION_READINESS.md` already requires covers these new tables once they exist — a configuration/scope check on an existing process, not a new mechanism.

---

## H. Real PostgreSQL concurrency test matrix

Extends the existing `MIGRATION_TEST_DATABASE_URL` convention (`tests/test_dispatch_transition_concurrency.py`, `tests/test_driver_assignment_concurrency.py` are the templates). **Recommendation from §D:** also set `CALITRANS_ALLOW_QA_DATA`/`CALITRANS_QA_DATABASE_IDENTITY` in these tests' fixtures for the additional Layer-1 guard, not relying solely on the existing single self-check.

| # | Test | What it proves |
|---|---|---|
| 1 | Two concurrent overlapping `create_assignment` calls for the same enrollment | Exactly one succeeds; the `EXCLUDE` constraint (or fallback, §E) fires under real concurrency, not just a mock. |
| 2 | Adjacent, non-overlapping assignments for the same enrollment, submitted concurrently | Both succeed — no false-positive rejection from an off-by-one range boundary. |
| 3 | `create_assignment` concurrent with `verify_compliance_item`/`reject_compliance_item` on the same driver's relevant item | Serializes correctly per §2.4b's lock order; no stale eligibility result wins. |
| 4 | `create_assignment` concurrent with the compliance-expiration scheduled job on the same item | Same as #3, different writer. |
| 5 | `create_assignment` concurrent with a `compliance_item_types.is_mandatory_for_dispatch` flip | Same lock-order protection, resource 3. |
| 6 | `create_assignment` concurrent with `end_enrollment` on the same enrollment | Whichever wins the enrollment lock is authoritative; the loser either aborts cleanly (enrollment ended) or is correctly seen by the termination check (assignment exists, termination blocked). |
| 7 | `create_assignment` concurrent with `replace_truck`/`set_availability` on the same enrollment | No deadlock; both serialize through the same first-lock position. |
| 8 | Two concurrent **first-ever** `upsert_compliance_item` inserts for the same `(driver_id, item_type)` with no prior row | `uq_driver_compliance_items_one_current` rejects exactly one — the missing-row race case with no row to lock (§2.4b resource 2a). |
| 9 | Existing `apply_transition` concurrency test suite (`tests/test_dispatch_transition_concurrency.py`) re-run unmodified after 10D-4's integration | Still green — the existing `loads`-row-lock protection is unaffected by the new logic composed inside it. |
| 10 | Existing `update_dispatch_assignment` concurrency test suite (`tests/test_driver_assignment_concurrency.py`) re-run after any convergence onto `apply_transition` (§J decision) | Still green, or superseded by an equivalent new test if the function itself is retired. |
| 11 | Two concurrent "propose this load to a driver" attempts for the same `load_id`, different drivers — **subject to E-04's confirmation (§J)** | If the one-outstanding-per-load policy is approved: the second is rejected by `uq_driver_assignments_one_outstanding_per_load`. If the owner instead confirms simultaneous offers are wanted, this test is replaced by one asserting both succeed and only a subsequent double-*accept* is rejected. |
| 12 | A rejected overlap/conflict's audit row (`assignment_rejection_log`) is queryable from a fresh connection after the conflicting transaction rolls back | Proves the rollback-survives-audit design (§11.8) under real transaction rollback, not a mocked exception path. |

---

## I. Regulatory verification dependencies (unchanged from the prior pass, restated)

- `BUSINESS_REQUIREMENTS.md` §3.5, §4.7, §9.7 — outside this document's authority. §4.7 specifically gates which `compliance_item_types` rows (now `CDL`/`TWIC`/`MEDICAL_CERT` only, per E-05) may ever be flipped to `is_mandatory_for_dispatch = true`.
- **New, from E-05:** `INSURANCE`'s ownership classification (person/vehicle/company-policy) is itself unresolved and is not seeded into `compliance_item_types` at all until classified — a business/regulatory question, not an engineering one.

---

## J. Owner decisions — resolved 2026-11-28, and what's still a pure execution gate

Items 1, 2, and 5 below are **resolved** (owner decisions, this date). Items 3 and 4 are **execution gates**, addressed directly by this pass's §K-M below — they are confirmations/authorizations to verify and act on, not open design questions.

1. ~~E-04 confirmation~~ — **Resolved:** one outstanding `Proposed`/`Accepted` assignment per load, approved as final.
2. ~~Write-path convergence~~ — **Resolved, disposition changed:** `update_dispatch_assignment`/`apply_legacy_status_update` are to be **retired** (not converged/rebuilt) after dependency verification — confirmed done, neither has a caller outside `pages_app/dispatch_board.py`.
3. **QA environment** — addressed in this pass's §K (verification executed, see result).
4. **Feasibility spike execution** — authorized by the owner against a verified disposable QA target only; addressed in this pass's §L.
5. ~~Backfill manifest completion~~ — **Resolved, scope narrowed:** synthetic manifests are sufficient for all 10D-1 through 10D-6 engineering/QA work (owner decision 5). The real manifest is required only before real-data migration — no longer a blocker for this subphase's execution.
6. Everything already resolved in `BUSINESS_REQUIREMENTS.md` §12/§13 and the plan's "Resolved decisions"/"Architecture review dispositions" stands unchanged.

---

## K-M. 10D-1A/1B execution — 2026-11-28, owner-authorized attempt

This document's original A-J content stands as the design/preparation record. This addendum is the actual execution attempt, run under the owner's decisions 1-7.

### K. QA environment verification (executed before any SQL, per the task's own stop condition)

| Check | Command (read-only) | Result |
|---|---|---|
| QA-pointing env vars | `env \| grep -iE "DATABASE_URL\|CALITRANS\|MIGRATION_TEST"` | **None set.** No `CALITRANS_ALLOW_QA_DATA`, no `CALITRANS_QA_DATABASE_IDENTITY`, no `DATABASE_URL`, no `MIGRATION_TEST_DATABASE_URL` in this session. |
| Documented QA target reachability | TCP probe of `127.0.0.1:5433` (loopback only, no credentials, no query) | **Connection refused — nothing listening.** The documented `127.0.0.1:5433/calitrans_qa` target (`docs/SAMPLE_DATA_GUIDE.md`, `TESTING_MATRIX.md`) is not currently running in this environment. |
| Containerized alternative | `docker ps -a` (inspection only) | Docker Desktop is installed (`29.5.3`) but its daemon is **not running** — cannot even enumerate containers, let alone confirm a disposable Postgres exists in one. |
| Local secrets/config inspection | attempted `.env`/`.streamlit/secrets.toml` existence check | **Blocked by the harness's own permission system** before it ran — correctly treated as secrets-adjacent. Not bypassed. This means a differently-configured local target *could* exist that this check can't rule out, but nothing in the explicitly-permitted checks above found one. |

**Verdict: QA environment cannot be safely verified — no disposable PostgreSQL target is currently reachable or configured.** Per this task's own instruction, stopping here. **No SQL was executed. No `CREATE EXTENSION`, no spike tables, no concurrency tests ran.**

### L. Feasibility test results — NOT RUN (blocked by K)

### M. Concurrency test results — NOT RUN (blocked by K)

### N. Cleanup verification — N/A, nothing was created against any database. `docs/architecture/PHASE_10D_1_QA_PREP.md` §E's spike SQL remains exactly as prepared, unexecuted.

### O. Owner-decision design corrections applied this pass (independent of the blocked execution)

All recorded directly in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` and `BUSINESS_REQUIREMENTS.md`:
- Decisions 1, 2, 5, 6, 7 resolved (§J above); decision 3/4 are the execution gate this addendum hit.
- `driver_vehicle_history`'s `uq_driver_vehicle_history_one_current` index corrected — it previously keyed only on `ended_at is null`, which could not distinguish a genuinely-current row from a backfilled historical row with an unknown end date (both have `ended_at = null`). Fixed to `where ended_at is null and not ended_at_unknown`, plus a `CHECK` preventing the nonsensical combination of a known `ended_at` and `ended_at_unknown=true`. Same `CHECK` pattern added to `driver_enrollments`.
- Production rollback priority reordered (`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.14): scoped per-record action, then `MAINTENANCE_MODE`, then compatible rollback, then forward correction, then backup/restore — with `ELIGIBILITY_ENFORCED=false` moved to **last resort**, since it is a blanket compliance bypass, not a scoped fix. This directly satisfies "production rollback must not silently bypass mandatory compliance restrictions."
- New §2.3a (eligibility rechecked at proposal/acceptance/dispatch-release/reassignment) — `accept_assignment` now participates in the §2.4b lock chain at resources 1-3, not only resource 4.
- All stale `OWNER_OPERATOR_SAFEGUARDS_ENABLED` references (single-flag model) reconciled to the four-flag model across `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`, `DEFINITION_OF_DONE.md`, `PRODUCTION_READINESS.md`, `ROADMAP.md`, `TESTING_MATRIX.md`. Stale `compliance_item_types` seed-list mention (still listing `INSURANCE`/`INSPECTION`) corrected to match the person-level-only (`CDL`/`TWIC`/`MEDICAL_CERT`) seed list.

### P. Remaining blockers

1. **No verified disposable QA Postgres target exists in this environment right now.** Options, for the owner to choose: (a) confirm a target exists elsewhere (a different machine/environment this session has no access to) and run §E's prepared spike there under the same safety discipline; (b) authorize standing up a fresh disposable instance — e.g. start Docker Desktop's daemon and run a throwaway `postgres` container bound to loopback only, with a `qa`/`test`/`disposable`-shaped database name — which this session can do once explicitly authorized, since decision 3 ("use existing") didn't anticipate none being reachable; (c) run the spike manually, outside this session, following §E's exact prepared commands.
2. Everything else from the original §J is resolved or no longer blocking (see §J above).

### Q. PASS/HOLD for proceeding to migration development (as of the 10D-1A/1B attempt, superseded below)

**HOLD** at the time of this addendum. See the 2026-11-28 provisioning addendum (§R onward) for the resolution — a dedicated disposable environment was provisioned and the blocked execution was completed.

---

## R. Provisioning addendum — dedicated disposable QA Postgres (2026-11-28, owner-authorized)

Executed under explicit owner authorization to provision `calitrans-tms-qa-postgres` via Docker Desktop, reusing existing QA safety mechanisms, after the prior addendum's HOLD.

### R.1 Pre-provisioning inventory (read-only, before touching anything)

`docker ps -a` / `docker volume ls` / `docker network ls` were run first. Findings:
- **A live local Supabase dev stack for this exact project is running:** `supabase_db_calitrans_tms_postgres_upgrade_clean` (Postgres 17.11.0.018, port `64322`) plus its Studio/Kong/REST/Realtime/pg_meta sidecars. **Not touched, not connected to, not referenced by any command in this addendum** — this is the "existing development database" the constraints exclude.
- Several other unrelated Supabase stacks (`victor-ai-os`, `sb2`, `victor-pr24-disposable`, `victor-topic-disposable`, `victor-security-20261123-9eba6028-*`) — untouched.
- Two pre-existing, already-**stopped** containers near the target port/name space: `calitrans-postgres-scratch` (`postgres:16`, previously mapped `0.0.0.0:5433`, i.e. not loopback-restricted) and `calitrans_test_pg` (`postgres:16-alpine`, port `55433`). **Neither started, modified, nor removed** — the task specified a new, distinctly-named container (`calitrans-tms-qa-postgres`), not reuse of these. Their continued existence (stopped) is noted, not acted on, per "do not modify or delete unrelated resources."
- Port `5433` on loopback was confirmed free (prior turn's TCP probe: connection refused) before binding it.
- Orphaned volumes (`supabase_db_calitrans-qa-supabase`, etc., with no matching running container) were observed and left untouched — out of scope, not created by this session.

### R.2 Provisioned environment

```
Container:  calitrans-tms-qa-postgres
Image:      postgres:17 (official, matches the live dev Supabase stack's major version, 17.x)
Port bind:  127.0.0.1:5433 -> 5432/tcp   (confirmed via `docker port` and `docker ps` — loopback only, not 0.0.0.0)
Database:   calitrans_qa
User:       calitrans_qa_user
Password:   generated at creation time (random, synthetic), not written to any file or committed anywhere
Volume:     calitrans-tms-qa-postgres-data (dedicated, created fresh — not a reused/shared volume)
```

### R.3 Safety-guard confirmation against the real, live target

Ran the repository's **existing, unmodified** `db_client.py` guard directly (no application code changed):
```
$ export DATABASE_URL="postgresql+psycopg2://calitrans_qa_user:<redacted>@127.0.0.1:5433/calitrans_qa"
$ export CALITRANS_ALLOW_QA_DATA="YES_I_UNDERSTAND_QA_DATA_ONLY"
$ export CALITRANS_QA_DATABASE_IDENTITY="127.0.0.1:5433/calitrans_qa"
$ python -c "import db_client; ..."
GUARD_PASS_REAL_CONNECTION: calitrans_qa
database_identity(): 127.0.0.1:5433/calitrans_qa
```
Negative control — mismatched identity, same real connection string:
```
GUARD_CORRECTLY_REJECTED_MISMATCH: CALITRANS_ALLOW_QA_DATA is set but CALITRANS_QA_DATABASE_IDENTITY does not match the resolved target. Refusing to connec[t...]
```
**Confirmed: the existing guard accepts the real provisioned target when correctly acknowledged, and rejects it when the identity doesn't match — against a live connection, not a mock.**

### R.4 Feasibility spike — executed, actual results

```sql
create extension if not exists btree_gist;
-- -> CREATE EXTENSION; pg_extension confirms btree_gist 1.7 installed.
```
A throwaway table mirroring `driver_assignments`' real constraints (`_spike_assignments`: `EXCLUDE USING gist (enrollment_key WITH =, window_range WITH &&) WHERE (status IN ('Proposed','Accepted'))`, plus `_spike_one_outstanding_per_load` partial unique index on `load_key`, plus a `_spike_range_check` table for the time-range `CHECK`) was created successfully. **`btree_gist`/`EXCLUDE` is confirmed feasible on this target — the fallback design in plan §2.4b/§E is not needed.**

Invalid time range (`ends_at < starts_at`): correctly rejected —
```
ERROR: new row for relation "_spike_range_check" violates check constraint "_spike_range_check_check"
```

### R.5 Concurrency test results (real, two-session, not sequential/mocked)

| Test | Setup | Result |
|---|---|---|
| Overlap rejection under genuine concurrency | Session A: `BEGIN; INSERT (driver-9, load-X, 08:00-10:00, Proposed); SELECT pg_sleep(2); COMMIT;` held open. Session B started 0.5s later: `INSERT (driver-9, load-Y, 09:00-11:00, Proposed)` — overlapping window, same driver. | Session B **blocked for 1.77 real wall-clock seconds** (proving it waited on A's open transaction, not an instant single-session check), then received `conflicting key value violates exclusion constraint "_spike_no_overlap"` and rolled back. **No deadlock.** |
| Non-overlapping acceptance under genuine concurrency | Session C: same pattern, `driver-10`/`load-N1`/08:00-10:00, held open 1.5s. Session D started 0.3s later: `driver-10`/`load-N2`/10:00-12:00 (adjacent, non-overlapping). | **Both committed successfully.** No false-positive rejection from the range boundary. |
| One-outstanding-per-load under genuine concurrency, independent of time-window overlap | Session E: `driver-11`/`load-SHARED`/08:00-10:00, held open 1.5s. Session F started 0.3s later: `driver-12`/`load-SHARED`/14:00-16:00 — **different driver, non-overlapping time window**, same load. | Session F **rejected**: `duplicate key value violates unique constraint "_spike_one_outstanding_per_load"`. Confirms this constraint fires on `load_key` + outstanding status alone, independent of the time-window overlap check — exactly the E-04/owner-decision-1 policy. |
| Scheduling-capacity release | Sequential (same session, deterministic): insert `driver-1`/`load-A` (Proposed) → second driver for `load-A` rejected (one-outstanding) → `UPDATE ... SET status='Cancelled'` on the first → a new assignment for `load-A` (different driver, overlapping time window vs. the cancelled one) → **succeeds**. | Confirms cancelling/declining an assignment releases the load's scheduling capacity for reassignment — the constraints correctly scope to `status IN ('Proposed','Accepted')` only, not all rows ever created for that load. |

**No deadlock occurred in any test.** Every session completed (committed or cleanly rolled back) without hanging.

### R.6 Cleanup verification

```sql
drop table if exists _spike_assignments;
drop table if exists _spike_range_check;
select table_name from information_schema.tables where table_name like '_spike_%';  -- 0 rows
select count(*) from information_schema.tables where table_schema = 'public';        -- 0
```
**Confirmed: zero test artifacts remain in `calitrans_qa`.** The database is otherwise empty — no application schema was ever applied (none was needed; the spike used self-contained throwaway tables, per the original §E design). `btree_gist` was deliberately **left installed** (not a test artifact — it's needed for 10D-2 onward's real migration). Local host-side temp files (the generated password, session logs) were deleted after use; nothing was committed.

**Unrelated resources re-verified unchanged after provisioning:** the same 17 pre-existing `victor*`/`supabase*` containers are still present, untouched, in the same states as the pre-provisioning inventory (§R.1).

### R.7 Reusable QA startup / shutdown / reset commands

```bash
# Start (if the container already exists and is stopped):
docker start calitrans-tms-qa-postgres

# Stop (container and its data persist; nothing is lost):
docker stop calitrans-tms-qa-postgres

# Verify it's up and reachable before running anything against it:
docker exec calitrans-tms-qa-postgres pg_isready -U calitrans_qa_user -d calitrans_qa
docker port calitrans-tms-qa-postgres   # must show 127.0.0.1:5433 only - never 0.0.0.0

# Run SQL against it (unix socket inside the container, no password needed):
docker exec -i calitrans-tms-qa-postgres psql -U calitrans_qa_user -d calitrans_qa

# Full reset (destroys all data in this QA instance only - confirmed synthetic/empty
# at every point this session touched it; never run against anything else):
docker rm -f calitrans-tms-qa-postgres
docker volume rm calitrans-tms-qa-postgres-data
docker volume create calitrans-tms-qa-postgres-data
docker run -d --name calitrans-tms-qa-postgres \
  -p 127.0.0.1:5433:5432 \
  -e POSTGRES_USER=calitrans_qa_user \
  -e POSTGRES_PASSWORD="<generate a fresh synthetic value, do not reuse a prior one>" \
  -e POSTGRES_DB=calitrans_qa \
  -v calitrans-tms-qa-postgres-data:/var/lib/postgresql/data \
  postgres:17

# Connect the app's own tooling (e.g. scripts/run_migrations.py, scripts/sample_data.py)
# to this instance for 10D-1C onward - the existing guard requires BOTH:
export DATABASE_URL="postgresql+psycopg2://calitrans_qa_user:<password>@127.0.0.1:5433/calitrans_qa"
export CALITRANS_ALLOW_QA_DATA="YES_I_UNDERSTAND_QA_DATA_ONLY"
export CALITRANS_QA_DATABASE_IDENTITY="127.0.0.1:5433/calitrans_qa"
```
The password set at creation time was not persisted to any file or document (consistent with `docs/SAMPLE_DATA_GUIDE.md`'s existing convention of never writing credentials into docs). If it's lost, use the reset sequence above rather than guessing — this is a disposable instance by design.

### R.7a Credential-reuse procedure (used throughout 10D-1C)

The container's `POSTGRES_PASSWORD` is retrieved on demand, never written to a file:
```bash
QA_PW=$(docker exec calitrans-tms-qa-postgres printenv POSTGRES_PASSWORD)
export DATABASE_URL="postgresql+psycopg2://calitrans_qa_user:${QA_PW}@127.0.0.1:5433/calitrans_qa"
```
This is the procedure every command in §S below actually used.

---

## S. Phase 10D-1C — migration development and recovery testing (2026-11-28)

Executed on branch `phase-10d-owner-operator-management` against the `calitrans-tms-qa-postgres` container provisioned in §R. **Identity/isolation/guards re-verified before any operation** (container running, `docker port` confirmed `127.0.0.1:5433` only, `db_client`'s guard re-exercised — same positive/negative result as §R.3).

### S.1 Version / image / resource evidence
```
PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1)
Image digest: postgres@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9
Resource usage at time of testing: CPU 0.00%, Mem 38.32MiB / 15.48GiB, volume disk 48.81MB
```

### S.2 Baseline schema installation
`python scripts/run_migrations.py --database-url "$DATABASE_URL"` applied all 21 pre-existing migrations (`schema.sql` through `operations_ai_feedback_idempotency_migration.sql`) cleanly: `21 newly applied, 0 already applied, 21 total`. Re-run: `0 newly applied, 21 already applied` — confirmed idempotent via the tool's own tracking table.

### S.3 Migration files created

| File | Status | Registered in `MIGRATION_ORDER`? |
|---|---|---|
| `database/owner_operator_identity_enrollment_migration.sql` (10D-2: `driver_number_seq`, `driver_enrollments`, `driver_vehicle_history`) | **Executed against QA this subphase.** | Yes — appended. |
| `database/drafts/owner_operator_compliance_migration.sql` (10D-3: `compliance_item_types`, `driver_compliance_items`, `driver_compliance_alerts`) | **Drafted only, not executed.** | No — deliberately kept out of `database/` so the repo's own `tests/test_migration_runner.py::test_every_sql_file_on_disk_is_in_migration_order` invariant (pre-existing, found during this pass) doesn't require it to run yet. |
| `database/drafts/owner_operator_assignment_migration.sql` (10D-4: `driver_assignments`, `assignment_rejection_log`, `btree_gist` `EXCLUDE`) | **Drafted only, not executed.** | No — same reason. |
| `scripts/run_migrations.py` | Modified — one line appended to `MIGRATION_ORDER`, plus a comment explaining why the 10D-3/10D-4 drafts aren't listed yet. | — |

### S.4 Synthetic backfill manifest and backfill script

`docs/architecture/PHASE_10D_1_SYNTHETIC_BACKFILL_MANIFEST.csv` — 9 synthetic drivers (seeded via the existing `scripts/sample_data.py`, 3 rows, plus 6 added directly, still `SYNTHETIC-CALITRANS-QA::phase10d-1c`-tagged) deliberately covering every mapping case from plan §2.13: `Active`/`Active`, `Active`/`Inactive`, `Historical` with a known end date, `Historical` with an **unknown** end date, a duplicate-name pair (held as an exception), and a blank/unrecognized legacy status (held as an exception).

`scripts/backfill_owner_operator_enrollments.py` (new) — reads the manifest, applies the `BUSINESS_REQUIREMENTS.md`/plan §2.13 mapping rules, inserts `driver_enrollments`+`driver_vehicle_history` in one transaction per run, advances `driver_number_seq` past the manifest's max number, skips `owner_verified != TRUE` rows entirely (no row inserted), skips already-backfilled drivers on re-run. Reuses `db_client`'s existing QA guard — refuses the same connections the guard would refuse.

Driver numbers used (47, 12, 88, 5, 3, 9) are deliberately **non-sequential relative to `drivers.id`** — proving the backfill preserves manifest-supplied numbers rather than inventing them from row order.

### S.5 Test results

| Test | Result |
|---|---|
| Forward migration | `owner_operator_identity_enrollment_migration.sql` applied cleanly via the tool. |
| Idempotency (tool-level) | Re-run: `0 newly applied, 22 already applied`. |
| Idempotency (raw-SQL-level, bypassing the tool's tracking table) | Re-executed the file directly via `psql`: every statement returned `NOTICE: ... already exists, skipping`, exit 0 — the SQL itself is idempotent, not just the runner. |
| Backfill forward + idempotency | First run: 6 applied, 3 correctly skipped (unverified/exception). Re-run: 0 applied, same 6 correctly reported as already-backfilled, 0 errors. |
| Existing-data preservation | `drivers` row count and values unchanged throughout (verified before/after backfill, before/after the existing concurrency tests' `loads`/`status_events` truncate — which, as designed, never touches `drivers`/`driver_enrollments`/`driver_vehicle_history`). |
| Sequential numbering / non-reuse | `nextval('driver_number_seq')` returned `89` immediately after backfill (manifest max was 88) — never collides with a backfilled number. |
| One active enrollment per driver | A second `Active` enrollment insert for an already-enrolled driver was **rejected**: `duplicate key value violates unique constraint "uq_driver_enrollments_one_active"`. |
| Current vs. historical vehicle records (the specific bug fixed after the prior review) | Driver with a historical, **unknown-end-date** vehicle row: inserting a genuinely new *current* row for the same enrollment **succeeded** (the fixed index correctly excludes `ended_at_unknown` rows from "current"). Test row immediately deleted after confirming. |
| Foreign keys and constraints | Nonexistent `driver_id` → FK violation, rejected. `ended_at < started_at` → `CHECK` violation, rejected. `status='Active'` with `ended_at_unknown=true` → `CHECK` violation, rejected. Second *current* vehicle-history row for an already-populated enrollment → unique-index violation, rejected. |
| Migration failure recovery | Deliberately crafted a manifest with one row reusing an existing `driver_number` (unique-constraint collision) alongside one otherwise-valid new row. The run raised `IntegrityError` and **the entire transaction rolled back — the otherwise-valid row was not inserted either.** Confirmed zero enrollment rows for either driver afterward. Fixed the manifest, re-ran: both rows backfilled cleanly, 0 errors. |
| QA rollback and backup restoration | `pg_dump -Fc` backup taken post-backfill. QA-only rollback executed (`DROP` the 10D-2 trigger/function/tables/sequence) — confirmed zero remaining objects, `drivers` table (11 rows at that point) untouched. `pg_restore --clean --if-exists` from the backup — confirmed full recovery: 8 enrollments, 8 vehicle-history rows, `driver_number_seq` correctly continuing at 202, identical to pre-rollback state. |
| Existing application compatibility | `application/drivers/queries.py::list_active_drivers()` (existing, unmodified code) run directly against the post-restore QA database — returned 7 active synthetic drivers correctly, with zero awareness of or interference from the new tables. |
| Full regression suite | `python -m compileall` and `python -m pytest -q`: **1604 passed, 112 skipped**, both before and after all of the above. One pre-existing repo invariant (`test_every_sql_file_on_disk_is_in_migration_order`) initially failed because the two draft `.sql` files were first created directly under `database/` — fixed by relocating them to `database/drafts/` (§S.3); not a defect in the invariant, a correction to where drafts belong. |
| Real-Postgres concurrency regression | `tests/test_dispatch_transition_concurrency.py` + `tests/test_driver_assignment_concurrency.py` (existing, `MIGRATION_TEST_DATABASE_URL`-gated) run against this same QA target: **4 passed** — the live Dispatch Board assignment path's existing concurrency protection is unaffected by the new tables' presence. |

### S.6 Reproducible procedures

```bash
# --- Install baseline schema (idempotent) ---
QA_PW=$(docker exec calitrans-tms-qa-postgres printenv POSTGRES_PASSWORD)
export DATABASE_URL="postgresql+psycopg2://calitrans_qa_user:${QA_PW}@127.0.0.1:5433/calitrans_qa"
export CALITRANS_ALLOW_QA_DATA="YES_I_UNDERSTAND_QA_DATA_ONLY"
export CALITRANS_QA_DATABASE_IDENTITY="127.0.0.1:5433/calitrans_qa"
python scripts/run_migrations.py --database-url "$DATABASE_URL"

# --- Backfill from a manifest (synthetic or, eventually, real) ---
python scripts/backfill_owner_operator_enrollments.py \
  --manifest docs/architecture/PHASE_10D_1_SYNTHETIC_BACKFILL_MANIFEST.csv \
  --database-url "$DATABASE_URL"

# --- QA-only rollback of the 10D-2 objects ---
docker exec -i calitrans-tms-qa-postgres psql -U calitrans_qa_user -d calitrans_qa <<'SQL'
drop trigger if exists trg_driver_enrollments_updated_at on driver_enrollments;
drop function if exists set_driver_enrollments_updated_at();
drop table if exists driver_vehicle_history;
drop table if exists driver_enrollments;
drop sequence if exists driver_number_seq;
SQL

# --- Backup ---
docker exec calitrans-tms-qa-postgres pg_dump -U calitrans_qa_user -d calitrans_qa -Fc > calitrans_qa_backup.dump

# --- Restore ---
cat calitrans_qa_backup.dump | docker exec -i calitrans-tms-qa-postgres pg_restore \
  -U calitrans_qa_user -d calitrans_qa --clean --if-exists --no-owner --no-privileges

# --- Full reset (destroys everything in this disposable instance only) ---
docker rm -f calitrans-tms-qa-postgres && docker volume rm calitrans-tms-qa-postgres-data
# then re-provision per SR.2/R.7, then re-run the two commands at the top of this block.
```

### S.7 Remaining blockers

None for 10D-2's own scope. Carried forward, unchanged, not reopened here: 10D-3/10D-4's drafted migrations await their own subphase's execution; `compliance_item_types`/`driver_assignments` remain unexecuted by design this subphase; the real (non-synthetic) CaliTrans driver manifest is still required only before real-data migration (owner decision 5), not before 10D-2's QA work, which is now complete.

### S.8 PASS/HOLD for Phase 10D-2

**Note on naming:** this addendum's QA execution work *is* "Phase 10D-2" scope (identity/enrollment + vehicle-history foundation) already completed against QA — the subphase label in the roadmap (`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s Task 4 table) should be read as satisfied by this addendum, pending the real-manifest/production gates in `BUSINESS_REQUIREMENTS.md` §13.4 before any real-data application. **PASS to continue into 10D-3 (vehicle/compliance) drafting-to-execution, using the same container and the same reproducible procedures.**

### R.8 PASS/HOLD — supersedes §Q

**PASS for proceeding to Phase 10D-1C.** The environment is provisioned, loopback-isolated, confirmed distinct from every running production/dev/unrelated resource, the existing safety guard is confirmed working against it (positive and negative), the `btree_gist`/`EXCLUDE` design is confirmed feasible (no fallback needed), all four required concurrency properties (overlap rejection, non-overlapping acceptance, one-outstanding-per-load, scheduling-capacity release) are confirmed under genuine concurrent transactions with no deadlock, and cleanup left the instance in an empty, artifact-free state. Nothing in this addendum touched production, the shared local dev Supabase stack, any other unrelated container/volume, PR #19, or migrated any real business data — and no permanent application schema change was made (the spike used self-contained throwaway tables only).

---

## T. Phase 10D-2 application layer (2026-11-28, on branch phase-10d-owner-operator-management)

Implements the remaining 10D-2 scope on top of the database foundation in §S: `application/drivers/{models,queries,commands}.py` (create_driver atomic with its first enrollment, update_driver_profile/update_driver_contact with explicit write allowlists, get_driver_detail/list_drivers), `application/enrollments/{models,queries,commands}.py` (create_enrollment, end_enrollment - also ends the current vehicle row, set_driver_availability, replace_truck - preserves enrollment number/history, never inherits suitability), three new `Permission` values (`DRIVER_OPERATIONAL_VIEW`/`EDIT`, `DRIVER_ENROLLMENT_MANAGE`) wired into `ROLE_PERMISSIONS`, `api/routers/drivers.py` (extended) + `api/routers/enrollments.py` (new), `api/schemas/drivers.py`/`enrollments.py`.

**Deviations (documented, not silent):**
- `end_enrollment` does not yet check for outstanding assignments (driver_assignments doesn't exist until 10D-4) - flagged in the command's own docstring.
- Sensitive driver/vehicle fields (DOB, license, registration/inspection) are gated by `MASTER_DATA_EDIT` rather than the plan's forward-referenced `DRIVER_COMPLIANCE_VIEW_SENSITIVE` (10D-3 scope, doesn't exist yet) - same practical effect (manager/admin only).
- `services/driver_roster_service.py::list_active_drivers()` gained only `driver_id` (not `current_enrollment_id`) - a join to `driver_enrollments` in this production-critical, always-on query would break the live Dispatch Board dropdown in every environment the 10D-2 migration hasn't reached (i.e. everywhere but this QA target).
- No `web/lib/api/generated.ts` regeneration - explicitly frontend-workspace scope, excluded by this task's constraints; 10D-5 picks this up.

**Tests:** `tests/integration/test_owner_operator_enrollment_application.py` (9 tests, real QA Postgres via `MIGRATION_TEST_DATABASE_URL`) - atomic driver+enrollment creation, unique/non-reused driver numbers (including after an end/re-enroll cycle), one-active-enrollment, ended enrollment ends its vehicle record and blocks further vehicle changes, truck replacement preserves the enrollment number and prior history without inheriting suitability, stale optimistic-concurrency writes rejected, dispatcher correctly blocked from enrollment-management/profile actions but allowed availability toggles (and blocked on an Ended enrollment), `motive_password` absent from every driver-detail field. Existing real-Postgres concurrency tests (`test_dispatch_transition_concurrency.py`, `test_driver_assignment_concurrency.py`) re-verified passing against the same target. Fixed two pre-existing tests whose exact-shape assertions the additive `driver_id` field and three new permissions legitimately changed (`test_api_drivers.py`, `test_permissions.py`). Full suite: **1616 passed, 121 skipped**.

**PASS for 10D-2 completion.**

## U. Phase 10D-2 remediation and closure (2026-11-29)

An independent Codex review of §T's application layer found 9 confirmed P1/P2 defects before this work could be certified:

1/2. **Sequence integrity** — `create_driver`/`create_enrollment` accepted a caller-suppliable `driver_number`, bypassing `nextval('driver_number_seq')`; no lock serialized the live API's number allocation against `scripts/backfill_owner_operator_enrollments.py`'s own manual numbering and sequence resync, so the two could race and collide.
3/4. **Optimistic concurrency** — `expected_updated_at`/`expected_version`/`expected_enrollment_version` were optional parameters a caller could omit to skip the check; `replace_truck` did not return the enrollment's new version, forcing a caller's next write to use a stale token.
5. **Roster consistency** — `drivers.status`/`drivers.truck_number` (the legacy projection `GET /drivers/active` still reads) were written inline, separately, at four different call sites, with drifting logic between them.
6. **Backfill atomicity** — a manifest with one invalid `owner_verified` row applied every valid row before discovering the invalid one, instead of validating the whole manifest first.
7. **Database safety** — the backfill script's QA-target guard compared the configured `DATABASE_URL` string for equality, not the database's actually-resolved identity; a routing-layer override (e.g. a `host=` query parameter or `PGHOSTADDR`) could point the "verified" string at a different real server.
8. **Vehicle data preservation** — the backfill's initial `driver_vehicle_history` row did not copy `vin`/`truck_make`/etc. from the legacy `drivers` row it was superseding.
9. **API contract** — `web/lib/api/generated.ts` had not been regenerated against the schema changes.

**Remediation (`878d755`, `3cea5b7`):** `driver_number` removed from every create-request schema (`extra="forbid"` added so an extra field 422s instead of silently being ignored); a `pg_advisory_xact_lock` (`application/enrollments/persistence.py::lock_driver_number_allocation`) now serializes every numbering path — live API and backfill script alike — acquired before any row lock; every concurrency token is a required, non-Optional field; `replace_truck` returns the bumped version; all four roster-projection write sites collapsed into one shared `sync_roster_projection()` helper, called in the same transaction as the authoritative write; the backfill validates the entire manifest before any write; `db_client.require_disposable_qa_target()` resolves the actual identity (not a string compare) and is shared by both the backfill script and the test fixture; the backfill copies vehicle columns into the first `driver_vehicle_history` row; `generated.ts` regenerated.

**Independent re-verification (this entry, read-only review against HEAD `3cea5b7`):** ran the full integration suite directly against the live disposable QA Postgres container (`calitrans-tms-qa-postgres`, `127.0.0.1:5433/calitrans_qa`) rather than trusting the remediation commit's own claims — all 15 tests in `tests/integration/test_owner_operator_enrollment_application.py` passed, including three real-concurrency tests added by the remediation itself: `test_concurrent_truck_replacement_conflicts` (two threads racing `replace_truck`, exactly one wins), `test_actual_backfill_concurrent_with_number_allocation` (backfill holds the advisory lock; a concurrent `create_driver` blocks until release, then allocates a number above the manifest's), `test_actual_backfill_rolls_back_on_database_conflict` (a manifest row colliding on `driver_number` rolls back the whole backfill transaction, zero rows written). `tests/test_backfill_owner_operator_enrollments.py` + `tests/test_owner_operator_create_http.py` (11 tests) also passed. Full regression: **1627 passed, 127 skipped**. `web/` `tsc --noEmit`: clean.

**CLOSED — PASS.** All 9 findings confirmed remediated and independently re-verified with real-Postgres evidence, not taken on the remediation commit's word. Not reopened by 10D-3 or later subphases; 10D-3 preserves every safeguard listed above unmodified.

## V. Phase 10D-3 — vehicle/compliance (2026-11-29, on branch phase-10d-owner-operator-management)

Implements the full 10D-3 scope on top of §T/§U's certified foundation: `database/owner_operator_compliance_migration.sql` (`compliance_item_types` seeded false, `driver_compliance_items`, `driver_compliance_alerts`, plus an additive `version` column on the certified `driver_vehicle_history` table - see deviation below), registered in `scripts/run_migrations.py::MIGRATION_ORDER`; `application/compliance/{models,queries,commands,persistence}.py` (`upsert_compliance_item` - renewal chain, never updates in place; `verify_compliance_item`/`verify_vehicle_suitability` - required `expected_version`; `set_item_type_mandatory` - required `expected_is_mandatory`; `get_dispatch_eligibility` - FOR SHARE-capable for 10D-4's future lock-ordered call, plain read otherwise; `run_compliance_alert_sweep` - idempotent 90/60/30-day sweep); three new `Permission` values wired into `ROLE_PERMISSIONS` (dispatcher: summary view only; manager/admin: full); `api/routers/compliance.py` + `api/schemas/compliance.py`; `workers/compliance_handlers.py` registered in `workers/processor.py::JOB_HANDLERS` + `scripts/enqueue_compliance_alerts.py` daily producer; `web/lib/api/generated.ts` regenerated.

**Preserves every certified 10D-2 safeguard unmodified** - no command in this module accepts a driver_number/enrollment/vehicle-identity field; `replace_truck`/`end_enrollment`/`create_enrollment`/`create_driver` are untouched; the only edit to certified 10D-2 surface area is `api/routers/drivers.py::_project`'s gating permission (`MASTER_DATA_EDIT` -> `DRIVER_COMPLIANCE_VIEW_SENSITIVE`, both manager/admin-only in practice - §T's own docstring flagged this as a temporary stand-in pending 10D-3) and the additive `driver_vehicle_history.version` column (no 10D-2 command reads or writes it).

**Deviations (documented, not silent):**
- `DriverOperationalOut`/`DriverSensitiveOut` gained an `eligibility_summary` field (plan Sec2.8) computed by `api/routers/drivers.py`, not inside `application/drivers/` - kept the compliance domain out of the drivers application module; a cross-domain query call at the API layer instead.
- `driver_vehicle_history` had no `version` column in 10D-2 (nothing updated an existing row's own fields in place). Added it here, additive, default 1, so `verify_vehicle_suitability` can require a mandatory concurrency token like every other edit in this phase - not a 10D-2 defect, a genuinely new need this phase introduces.
- `set_item_type_mandatory` exists (plan Sec2.7 describes `DRIVER_COMPLIANCE_VERIFY` as covering it) but is never called with `is_mandatory=True` by any command, migration, seed, or test in this phase - `BUSINESS_REQUIREMENTS.md` Sec3.5/Sec4.7's regulatory verification remains unresolved and is not treated as complete by this work. Every seeded `compliance_item_types` row stays `is_mandatory_for_dispatch=false`.
- No "acknowledge alert" command/endpoint - out of this phase's explicit scope (generation + idempotency only); the column exists on `driver_compliance_alerts` for a later phase.
- `get_dispatch_eligibility`'s FOR SHARE lock path is implemented and exists for 10D-4's `create_assignment`/`accept_assignment` to call inside their own transaction; no caller does that yet (10D-4 is out of scope here) - today's only caller (the driver-detail projection) uses the unlocked, standalone-connection path, documented in the function's own docstring as a point-in-time display value, not a transactional guarantee.

**Tests:** `tests/integration/test_owner_operator_compliance_application.py` (7 tests, real QA Postgres) - renewal chain starts Pending Verification and preserves history; stale-version and superseded-record rejection; dispatcher blocked from every compliance write while retaining summary-view permission; `get_dispatch_eligibility` blocks only on mandatory item types (missing/pending/rejected/expired), never on a non-mandatory one; a genuine two-connection concurrency test proving the `uq_driver_compliance_items_one_current` index resolves a true concurrent first-insert race (one `ConflictError`, one success - required a small testability refactor, `_select_current_for_update`, mirroring 10D-2's `lock_driver_number_allocation` test-hook pattern); a genuine two-connection concurrency test proving `verify_vehicle_suitability`'s row lock serializes against `replace_truck`'s row lock with no corrupt outcome possible; alert-sweep idempotency across two consecutive runs plus independent re-triggering after a renewal. `tests/test_owner_operator_compliance_http.py` (13 tests) - every new write schema rejects an extra field (422), every new endpoint requires authentication (401). `tests/test_permissions.py` extended with the 12 new (role, permission) matrix entries its own exhaustiveness check requires. Full `tests/integration/` + the new/adjacent unit files: **158 passed, 49 skipped, 0 errors**. Default `pytest -q` (no `MIGRATION_TEST_DATABASE_URL`, the normal CI/dev gate): **1652 passed, 134 skipped**.

**Integration-environment observation:** a whole-suite invocation with `MIGRATION_TEST_DATABASE_URL` set produced connection/fixture errors in several other test modules. A similar failure was observed at pre-10D-3 HEAD `8c3012e`; that observation alone does not establish the precise cause or establish that every failure is unrelated to later changes. Until independently investigated, run the default backend suite without that variable and the real-PostgreSQL integration gates in a separate, verified disposable environment; report both outcomes and any skips.

### 10D-3 eligibility correction

Eligibility now has three outcomes: `ELIGIBLE`, `INELIGIBLE`, and `UNCONFIGURED`. The existing `eligible` boolean is true only for `ELIGIBLE`; structured, non-sensitive blocker codes retain known enrollment, vehicle, and mandatory-item failures even when requirements are unconfigured. The current vehicle must be verified; a replacement starts pending. A new singleton configuration marker defaults unapproved. An explicitly approved empty list differs from an unconfigured list, and changes to mandatory flags invalidate approval. No requirements are approved or activated by this migration. Approval is a separate business/regulatory operation and has no new API in this phase. For future write callers, locks are acquired in enrollment, current vehicle, compliance items, requirement types, and configuration order and held for the caller's transaction. Assignment enforcement remains 10D-4 scope.

`npm run api:generate` re-run; `web/` `tsc --noEmit` clean; `npx vitest run` - 96 passed (15 files), no web/ regression.

**PASS for 10D-3 completion, pending independent Codex review per this session's instruction.**

## W. Phase 10D-3 independent review, two confirmed-defect rounds, and closure (2026-11-29)

Two independent read-only review rounds against §V's implementation found and closed 3 confirmed defects before 10D-3 could certify:

**Round 1 findings (against HEAD `6736b04`):**
1. **P1 — vehicle suitability never fed dispatch eligibility.** `get_dispatch_eligibility` only ever read `driver_compliance_items`/`compliance_item_types`; `driver_vehicle_history.suitability_status` was written (verify command) and displayed (DTOs) but never consulted by eligibility, contradicting plan Sec2.2/E-05's explicit requirement. Live-reproduced: an unverified replacement truck showed `eligible=True`.
2. **P2 — eligibility could not distinguish "verified eligible" from "nothing configured."** Zero mandatory item types (the real seeded state, pending unresolved regulatory verification) short-circuited to `eligible=True` with no signal anywhere in the output contract that nothing had actually been checked - live-reproduced on a driver with zero compliance records ever submitted, visible on the already-shipped driver roster.

**Remediation (`82d177e`):** `get_dispatch_eligibility` rewritten to evaluate enrollment → vehicle → compliance-item → item-type → configuration, under a consistent lock order, returning a structured `decision` (`ELIGIBLE`/`INELIGIBLE`/`UNCONFIGURED`) and a `blocking_reasons` list (vehicle/enrollment/compliance/configuration categories) instead of a single collapsed boolean. New `compliance_requirement_configuration` singleton (`approved`, default `false`, auto-invalidated by trigger on any `compliance_item_types` change) is a regulatory-approval gate independent of per-item mandatory flags - `eligible` can only be `true` when both zero blockers exist AND this gate is explicitly approved. No command anywhere sets it `true` - correctly left to a future regulatory-activation phase, mirroring `set_item_type_mandatory`'s existing deferral.

**Round 1 re-verification:** both defects independently live-reproduced as fixed; `application/`, `database/`, `scripts/`, `workers/`, `db_client.py` confirmed zero-diff (fix scoped to query logic + schema + migration + tests only, no certified command/permission/concurrency code touched). **New regression found during this same review**: the richer `decision`/`blocking_reasons` shape broke an *unrelated, unchanged* call site - `api/routers/drivers.py::_eligibility_summary` indexed `blocking_item_types[0]`, which is now legitimately empty for any vehicle/enrollment/configuration-only block (i.e. the system's actual default state) - live-reproduced `IndexError: list index out of range` on both `GET /api/v1/drivers` and `GET /api/v1/drivers/{id}`, 500ing the entire driver roster for its out-of-the-box default state, for every role. Zero test coverage existed for either route at the time (grepped - only `POST /drivers` and `/drivers/active` were tested anywhere), which is why it wasn't self-caught.

**Remediation (`1cafc7c`):** `_eligibility_summary` rewritten to branch on `decision` and filter `REQUIREMENTS_UNCONFIGURED` out of the reason loop, with a safe `"ineligible"` fallback if nothing else remains - no list indexing anywhere. Also closed a latent, previously-unnoticed permission gap: `eligibility_summary` is now `"restricted"` for any role without `DRIVER_COMPLIANCE_VIEW_SUMMARY` (accounting), rather than unconditionally computing and returning a real value regardless of the caller's compliance permission. New test coverage: `tests/test_driver_eligibility_projection.py` (5 unit cases, direct empty-collection/decision-branch coverage) and a new real-HTTP integration test, `test_driver_http_eligibility_summaries_and_role_projections` - genuine `TestClient` + bearer-token auth (not dev-mode bypass) for all 4 roles, both `GET /drivers` and `GET /drivers/{id}`, across every eligibility state including a monkeypatched empty-collections edge case, closing the zero-coverage gap directly.

**Round 2 re-verification (final, against HEAD `1cafc7c`):** my own original crash repro re-run - `200` on both routes, no `IndexError`. New HTTP integration test re-run live against real QA Postgres - passed. Full regression: `pytest -q` **1661 passed, 138 skipped**; scoped integration + adjacent HTTP/unit files **174 passed, 49 skipped**, 0 errors; `tsc --noEmit` clean; `npm run lint` clean (new check); `npm run api:generate` byte-identical.

**CLOSED — PASS.** All 3 confirmed defects (2 original + 1 introduced by the first fix, itself caught by the same review discipline) remediated and independently re-verified with live reproduction, not taken on any commit message's word. Certified HEAD: `1cafc7c7b0ca1bf2d7e6122a2be5d228524b39e4`. Not reopened by 10D-4 or later subphases.

## Phase 10D-4R1 remediation checklist — INCOMPLETE

This records implementation evidence, not independent certification. The earlier WIP changes are retained.

- [ ] **F01:** The canonical HTTP test rejects an omitted identity/window. The writer inventory found additional direct `DispatchDatabaseClient.update_row_fields` calls in `pages_app/orders_management.py`, `services/dispatch_data_service.py`, and `application/port_houston/commands.py`; the quick-status and application Port Houston paths now reject protected writes when enabled, but the remaining direct paths and their reachability still require disposition and tests.
- [ ] **F02:** Integrated writes validate identity and truck; standalone proposals now write their load projection in the same transaction. The same-load two-writer test checks the winner against the projection. Full writer and feature-flag coverage remains open.
- [ ] **F03:** Existing tests cover proposal and acceptance checks and an HTTP dispatch-release rejection; a replacement-vehicle test checks release projection consistency. Required pairwise concurrency coverage remains incomplete.
- [ ] **F04:** Standalone proposal, decline and re-proposal preserve history and synchronize the projection; load cancellation refuses an outstanding assignment until it is cancelled with its version token. The complete lifecycle matrix and completion/reassignment concurrency gates remain open.
- [ ] **F05:** Legacy application dispatch and general load field writes are guarded, but the additional direct writers in F01 are not yet disposed of.

Focused evidence: the Phase 10D-4 assignment and dispatch concurrency suite ran against a newly created loopback-only PostgreSQL container with an initially empty schema; 22 tests passed. The focused dispatch/authorization suite passed 46 tests. No operational QA dataset was used. These results do not establish closure of the unchecked items.

## Phase 10D-4R2 implementation evidence — F06/F07

- **F06:** The common maintenance guard covers driver, enrollment, compliance, assignment and scheduled alert commands. The legacy admin driver command, admin import helper, backfill entry point and legacy load-assignment persistence also invoke it. Real-Postgres tests exercise the command boundaries, integrated assignment HTTP request, scheduled worker, authorized read access and authorization-before-maintenance behavior. The guard is independent of the feature and eligibility flags. This is implementation evidence, not independent certification.
- **F07:** Assignment lifecycle, enrollment, availability and eligibility events are persisted in the business transaction. Eligibility payloads contain exactly `driver_id` and a boolean `eligible`; global requirement edits produce per-driver events. The eligibility event snapshot uses the same evaluator without acquiring locks after mutation locks; dispatch checks retain the certified locking path. The existing Dispatch Board subscribes to the driver and enrollment channels, and its active-driver cache is invalidated by these event types. Real-Postgres tests exercise all assignment statuses, actual channel resolution and publisher delivery, transient failure/retry, true and false eligibility payloads and rollback when enqueue fails. Focused frontend invalidation tests and existing publisher tests pass.
- **Test isolation:** A new loopback-only PostgreSQL container with its own volume and an empty public schema was verified before existing migrations or synthetic fixture truncations. No operational QA dataset was used. F01–F05 remain as recorded above and are not claimed closed by this stage.
- **Focused results:** 58 Phase 10D-2/3/4 PostgreSQL integration tests passed; 105 focused backend unit/HTTP/realtime tests passed; 16 focused frontend realtime tests passed, and frontend lint and typecheck passed.

## Phase 10D-4R3 destructive-test runbook and gate reconciliation

Persistent operational QA (`127.0.0.1:5433/calitrans_qa`) is not a destructive test target. Pytest now requires the existing QA routing/identity checks, a database named `calitrans_disposable_<32 lowercase hex characters>`, a matching `CALITRANS_DESTRUCTIVE_TEST_TOKEN`, and a matching singleton marker in `calitrans_test_guard.identity`. Port 5433 is reserved and rejected even with a disposable-looking name. These controls apply before collection when `MIGRATION_TEST_DATABASE_URL` is supplied; directly destructive fixtures also check the marker immediately before their work. The marker is not an authorization to use real data: provision a new empty instance and verify it independently.

Example PowerShell setup (choose an unused loopback port; this creates a new synthetic instance):

```powershell
$token = [guid]::NewGuid().ToString('N')
$db = "calitrans_disposable_$token"
docker run -d --name calitrans-disposable-test -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=synthetic_only -e "POSTGRES_DB=$db" -p 127.0.0.1:55447:5432 postgres:17
docker inspect calitrans-disposable-test --format '{{json .HostConfig.PortBindings}} {{json .Mounts}}'
docker exec calitrans-disposable-test pg_isready -U test_user -d $db
docker exec calitrans-disposable-test psql -U test_user -d $db -Atc "select current_database(), (select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema'))"
# Proceed only if the name, loopback mapping, isolated volume and zero-table count are correct.
docker exec calitrans-disposable-test psql -v ON_ERROR_STOP=1 -U test_user -d $db -c "create schema calitrans_test_guard; create table calitrans_test_guard.identity (singleton boolean primary key default true check (singleton), token text not null); insert into calitrans_test_guard.identity(token) values ('$token');"
$env:MIGRATION_TEST_DATABASE_URL = "postgresql://test_user:synthetic_only@127.0.0.1:55447/$db"
$env:CALITRANS_ALLOW_QA_DATA = 'YES_I_UNDERSTAND_QA_DATA_ONLY'
$env:CALITRANS_QA_DATABASE_IDENTITY = "127.0.0.1:55447/$db"
$env:CALITRANS_DESTRUCTIVE_TEST_TOKEN = $token
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q tests/integration/test_owner_operator_assignment_application.py tests/integration/test_owner_operator_enrollment_application.py tests/integration/test_owner_operator_compliance_application.py tests/test_dispatch_transition_concurrency.py
# After inspecting results, remove only the container explicitly created above and its anonymous volume:
docker rm -f -v calitrans-disposable-test
```

Fixtures apply the existing versioned migrations and may truncate or recreate synthetic tables. Run table-recreating repository tests in a second separately initialized disposable database, not concurrently with the owner-operator suite. The marker schema remains separate from application tables. The actual R3 run used two verified empty databases in one newly created loopback-only container, with distinct tokens. The container was stopped afterward; no persistent QA data was modified, and schema restoration is not evidence of restoration of previously lost data.

R3 results: default backend **1666 passed, 167 skipped** (database-gated and other skipped cases were not represented as passing); 10D PostgreSQL suites **59 passed**; isolated load-query/domain-event/outbox/worker mixed SQLite/PostgreSQL suites **67 passed**; database and Inbox safety controls **75 passed**; frontend lint and typecheck passed and Vitest **100 passed**. Independent OpenAPI generation to a temporary directory produced no generated-type difference. An actual pytest invocation aimed at the persistent QA identity failed at the guard before fixture setup; separate unit controls prove no engine call occurs, including both Inbox reset entry points.

Acceptance reconciliation: **F01–F05 remain open** for the direct-writer disposition and missing lifecycle, flag and pairwise-concurrency acceptance tests recorded in the R1 checklist. F06/F07 have the R2 implementation and test evidence above, but have not received independent verification. In particular the approved full disallowed lifecycle matrix, every listed pairwise concurrency case, duplicate-name identity and all flag combinations have not been demonstrated by these runs. This is **HOLD**, not a Phase 10D-4 release certification.

## Phase 10D-4R4A — assignment enforcement and writer disposition

This section supersedes the R1/R3 status for F01, F02 and F05 on implementation evidence; independent verification is still pending. F04 lifecycle and F06/F07 were outside this stage.

Assignment-writer inventory:

| Path | Enabled-state disposition |
|---|---|
| HTTP `assign-driver`/`transition` → `application.loads.transition_load` → `apply_transition` | Canonical transaction: locks load, resolves `driver_id` to active enrollment/current truck, checks supplied identity and explicit window, invokes `create_assignment`. Release and operational-stage override paths require an accepted matching assignment; eligibility is rechecked at release when enabled. |
| Standalone `application.assignments.create_assignment` | Locks load then enrollment, checks current vehicle and eligibility, inserts the assignment and projection atomically. Acceptance rechecks identity and eligibility; a new assignment after cancellation/decline rechecks eligibility. |
| `DispatchDatabaseClient.update_row_fields` callers: legacy dispatch, Order Detail/Booking Review, Port Houston core/PIN, generic application load/Port Houston commands | Driver/truck and operational-stage writes reject unless the internal canonical service supplies its transaction capability. Non-dispatch fields retain their prior path. `apply_legacy_status_update` and generic application commands also have their existing enabled-state checks. |
| `DispatchDatabaseClient.add_row`: manual document load and `services.order_intake`/Inbox creation | A new row cannot carry an unguarded driver/truck or operational stage while enabled; normal new-booking creation remains available. |
| Port Houston `_update_load_columns_if_present` / `apply_port_houston_extra_columns` | Dynamic SQL path now rejects protected assignment/operational-stage fields before reading or writing. |
| `repositories.load_repo.update_load_from_parsed`, `services.operations_attachment_service.update_load_from_operations_parsed` | Their static write maps contain booking fields only, no driver/truck/status assignment fields. Other raw SQL in dispatch progress, port notes and attachment paths writes non-assignment fields. |
| `scripts.sample_data.seed` | QA-only synthetic seed writes a legacy preassigned load directly; it now rejects while owner-operator safeguards are enabled. Existing feature-off seed remains unchanged. |
| Enrollment/vehicle roster projection, migrations/backfill | Maintain driver roster or historical records, not load assignment; dispatch identity is read from current enrollment/vehicle. |
| Direct Inbox cancellation/status lifecycle paths | Cancellation/lifecycle consistency remains F04 and is not certified by R4A. |

- **F01:** Existing HTTP shape with omitted driver identity or omitted window is rejected when enabled; feature-off legacy HTTP shape still succeeds. Direct generic update, legacy command, new-row and dynamic Port Houston bypass attempts reject without writes. Override into a later operational stage without an accepted assignment rejects.
- **F02:** HTTP mismatch checks reject wrong names/trucks, including same-name drivers with different vehicles. Two same-named drivers were assigned by their submitted IDs to separate loads; tests join load, assignment and enrollment to verify driver and current-truck projection. Existing same-load concurrency test checks winner/projection alignment.
- **F03:** Actual application/HTTP tests exercise proposal, acceptance after a real suitability rejection, release after rejection or truck replacement, and a fresh reassignment after rejection. These rechecks pass. The approved full pairwise concurrency matrix remains an acceptance gap; F03 is not claimed fully closed until that evidence exists.
- **F05:** The enabled legacy, generic, dynamic Port Houston and synthetic-seed bypasses above are blocked; feature-off compatibility remains tested. F04's direct cancellation/lifecycle paths remain separately open.
- **Flags:** HTTP tests cover all four feature/eligibility flag combinations; with eligibility disabled a pending vehicle can be proposed/accepted/released, but an accepted assignment is still required and overlapping windows still conflict.
- **Focused execution:** 71 real-PostgreSQL 10D-2/3/4 and dispatch-concurrency tests passed in a new empty loopback-only disposable instance; 149 focused backend tests passed and one PostgreSQL-gated test was skipped in the no-database invocation. No persistent QA dataset was accessed.

## Phase 10D-4R4B — lifecycle and concurrency evidence

This entry records implementation and test evidence, not independent certification. R4A remains the writer inventory and evidence for **F01, F02 and F05**; the new lifecycle work does not supersede those findings' scope. **F06 and F07** retain the R2 evidence above and remain pending independent verification. R3's isolation controls were used without redesign.

- **F03:** Real two-connection tests hold either assignment creation or the competing transaction first, and verify blocking and the subsequent outcome for enrollment termination, vehicle replacement, availability, compliance verification/rejection, mandatory-type changes, suitability and renewal. Existing HTTP/application tests cover the four eligibility recheck points and flag combinations. The alert sweep creates alerts rather than writing an `Expired` status; its concurrent execution was tested, but the plan's specifically described expiration-job row-update race cannot be demonstrated with that implementation and remains an acceptance clarification, not evidence of a tested writer.
- **F04:** Standalone and integrated proposal tests check the persisted load projection; lifecycle tests exercise decline, cancellation, re-proposal and completion. A full command/status matrix checks permitted, disallowed, idempotent and stale-version cases, and concurrent acceptance/cancellation checks a single valid winner. Duplicate acceptance now returns the locked row's actual version. The Inbox cancellation entry point uses the guarded cancellation command when the feature is enabled, so an outstanding assignment prevents the load cancellation; feature-off behavior is retained. The existing system-completion behavior logs and preserves a still-Proposed assignment as an anomaly.
- **Failed reassignment:** A failed new proposal while a prior proposal remains outstanding preserves the prior assignment, load projection and event count, and writes the durable rejection audit. The approved workflow requires the prior assignment to leave the outstanding set before creating a new row; cancellation followed by a separate failed proposal is two transactions and is not an atomic replacement of the cancelled assignment.
- **Events and rollback:** Tests inject failures in assignment and load event publication and verify that the assignment, projection and transactional events roll back. R2's publisher/channel/retry tests remain the evidence for delivery. Concurrent same-load creation checks one winner and its corresponding projection.
- **Regression:** The default backend suite passed 1,667 tests with 199 skipped. Its first run exposed two stale line-specific scanner entries caused by R4A's earlier insertion; their line numbers were updated without widening the allowlist, and the full suite was rerun. Frontend lint and typecheck passed; Vitest passed 100 tests across 15 files. Independent temporary OpenAPI/type generation matched the checked-in contract. The isolated assignment/dispatch concurrency run passed 66 tests; the combined assignment, enrollment, compliance and dispatch concurrency run passed 92 tests. An intermediate PostgreSQL run had one test assertion failure because the completion helper returns the Proposed row ID while preserving its status; the assertion was corrected to match that documented anomaly behavior and the suite rerun.
- **Isolation:** A newly provisioned PostgreSQL container on loopback port 55449, with its own volume and an initially empty application schema, was checked before creating the disposable identity marker and running migrations. Only synthetic data was used; persistent operational QA was not accessed.

**Gate status: HOLD pending independent verification and resolution of the expiration-job acceptance wording above.** This evidence does not claim an atomic multi-command reassignment or production activation; 10D-5 and regulatory approval remain deferred.

## Phase 10D-4R5 — independent review closure (engineering), production release remains separate

An independent read-only review (HEAD `d1b35e19ed2be4948165efc7d81ff3d6b419b8ee`) reproduced F01–F07 closure evidence directly: a newly provisioned, verified-empty, loopback-only disposable PostgreSQL container (own volume, own guard marker, destroyed after use — persistent QA on port 5433 confirmed untouched and confirmed rejected by `require_destructive_test_target` before any fixture ran) was used to re-run every real-Postgres suite rather than trusting commit messages. Code-level checks (not just test results) confirmed: the writer inventory in R4A/R4B against the current tree, `assert_owner_operator_writable()`'s actual call sites (`application/{admin,assignments,compliance,drivers,enrollments}/commands.py`, `pages_app/admin.py`, `scripts/backfill_owner_operator_enrollments.py`, `db_client.py` line 864 for legacy driver/truck writes — matches F06's claimed coverage exactly), the four eligibility-recheck points named in plan Sec2.3a/owner-decision-7 (proposal, acceptance, dispatch release, reassignment-by-construction), and the frontend invalidation map's subscriptions (`enrollment.status_changed`/`driver.availability_changed`/`driver.eligibility_changed` → driver-key invalidation; `assignment.status_changed` → load-key invalidation, matching F07).

**This entry records Phase 10D-4 engineering closure. It is explicitly separate from, and does not grant, production release certification** — `OWNER_OPERATOR_ELIGIBILITY_ENFORCED`/`OWNER_OPERATOR_FEATURES_ENABLED` activation against a real deployment target remains gated on 10D-5 (workspace UI) and 10D-6 (live certification, human sign-off) per `ROADMAP.md`. No regulatory/compliance-approval activation is implied or performed by this entry.

**Clarification 1 (expiration) — accepted, no remaining material gap.** `application/compliance/queries.py` line 177 evaluates `row.status == "Expired" or (row.expires_on is not None and row.expires_on < date.today())` — date-driven at read time, consulted at every recheck point, requiring no worker execution for the eligibility decision itself (only alert *generation* is job-driven, and that is schedule-triggered, not dispatch-blocking). The plan's description of a scheduled job physically writing a row to `'Expired'` is superseded by this design and is not reintroduced solely to match outdated test wording. Concurrent-sweep-vs-assignment-creation is tested live (`test_alert_sweep_can_run_during_assignment_without_changing_eligibility`) and passed.

**Alert-sweep-vs-alert-sweep concurrency — recorded as nonblocking technical debt, not an open finding.** No test drives two concurrent `run_compliance_alert_sweep()` calls against each other. `driver_compliance_alerts unique(compliance_item_id, threshold_days)` with `ON CONFLICT DO NOTHING` (`database/owner_operator_compliance_migration.sql`) makes the duplicate-insert race structurally impossible regardless of test coverage; a dedicated two-thread test is still worth adding for completeness but does not block any gate. Tracked in `TECH_DEBT.md`.

**Clarification 2 (reassignment) — accepted, no unmet approved requirement.** `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` lines 252/328/497 specify reassignment as "always a new `create_assignment` call... never a mutation of the old row," re-checking eligibility by construction — the plan never requires atomic multi-command replacement. Cancellation followed by a separate proposal is correctly two transactions, and this entry (consistent with R4B) does not describe it as atomic. `test_failed_reassignment_keeps_existing_assignment_projection_and_events` confirms a failed second proposal leaves the first assignment, its load projection, and its event count untouched.

**Independent test-count reconciliation:**

| Suite | R4B claim | Independently reproduced |
|---|---|---|
| Combined assignment/enrollment/compliance/dispatch-concurrency (real Postgres, disposable) | 92 passed | **92 passed** |
| Default backend suite (no `MIGRATION_TEST_DATABASE_URL`) | 1,667 passed, 199 skipped | **1,667 passed, 200 skipped** — passed-count matches exactly; skip-count off by one, immaterial (environment-dependent optional-dependency skip, not a hidden failure) |
| Frontend Vitest | 100 passed, 15 files | **100 passed, 15 files** |
| Frontend `tsc --noEmit` / `eslint` | clean | **clean** |

**Engineering verdict: F01–F07 CLOSED (engineering).** **Release gate: HOLD (unchanged)** — production activation, regulatory approval, and 10D-5/10D-6 remain deferred exactly as R4B stated. This entry does not reopen or relax any certified 10D-2/10D-3 safeguard.

## Phase 10D-5A closure (workspace navigation, read-only roster)

Certified HEAD `d5b13d6ff91a1fecd8cd6a2c5204c0eeb47012ad`, independently accepted. Delivered: `OWNER_OPERATOR_WORKSPACE_VISIBLE` flag (fourth plan-Sec2.14 flag, default off), `MeOut.owner_operator_workspace_visible`, `web/app/app/drivers/page.tsx` read-only roster consuming the existing `GET /api/v1/drivers` (role-projected, search server-side), `AppShell.tsx` nav entry omitted (not disabled) while the flag is off, `driverKeys.list()/detail()` nested under the existing broad-invalidation key with zero changes to `invalidationMap.ts`. Tests: `driver-roster.test.tsx` (feature visibility, operational-vs-sensitive projection, mixed eligibility states, search/loading/error/empty) plus one backend `/me` flag test. Full regression at closure: backend 1668 passed/200 skipped; frontend 114 passed/16 files; `tsc`/`eslint` clean.

**No mutation surface shipped in 10D-5A** — driver creation, profile/contact edit, availability, enrollment lifecycle, and vehicle/truck-replacement UI are explicitly 10D-5B+ scope, not yet built as of this entry.

**CLOSED — PASS** for 10D-5A's own bounded scope. Does not itself satisfy the plan's "10D-5 gate" (mocked E2E across the full workspace) — that remains open until 10D-5B-E land. Production activation and regulatory approval remain untouched by this entry.

## Phase 10D-5B implementation evidence (driver/enrollment/vehicle mutation UI)

Builds on 10D-5A's certified HEAD `d5b13d6`. Every mutation below is a thin UI wrapper over an already-certified `application/{drivers,enrollments}/commands.py` function from 10D-2 (not new business logic) — the only new backend surface is one additive, read-only `GET /api/v1/enrollments/{enrollment_id}/vehicle-history` endpoint wrapping the already-tested `application.enrollments.queries::list_vehicle_history`, gated by `DRIVER_COMPLIANCE_VIEW_SENSITIVE` (same sensitivity tier as the current-vehicle fields already exposed on `DriverSensitiveOut`), plus a `PATCH` method added to the frontend's generic `apiClient` (the two existing profile/contact endpoints were never consumed from the frontend before this phase).

**Delivered:**
- `web/app/app/drivers/[id]/page.tsx` — driver detail workspace (Profile/Enrollment/Vehicle tabs), linked from the roster table and an "Add Driver" link (manager/admin only).
- `web/app/app/drivers/new/page.tsx` + `DriverCreateForm.tsx` — driver creation (`create_driver`), atomic with the first enrollment per the certified command's own contract; never collects a caller-supplied `driver_number` (schema still `extra="forbid"`); vehicle fields deliberately deferred to the Vehicle tab's replace-truck action rather than duplicated here.
- `DriverContactForm.tsx` / `DriverProfileForm.tsx` — contact (dispatcher+) and full-profile (manager/admin only) edits. Dirty-field tracking and version-pin-at-edit-start mirror `load-workspace/EditForm.tsx` exactly: an untouched field always derives from the live prop, a touched field keeps the user's input, `expected_updated_at` is pinned once at first keystroke and never silently swapped by a background realtime refresh.
- `DriverAvailabilityControl.tsx` — `set_driver_availability`, enrollment-scoped, `driver:operational_edit`, disabled when the enrollment isn't Active.
- `EnrollmentPanel.tsx` + `EnrollmentHistoryList.tsx` — `end_enrollment` (explicit end-date-or-unknown, never invented), `create_enrollment` for both first-enroll and re-enroll after Ended (same command, by construction, per the certified contract), and full history display. `driver_enrollment:manage` only.
- `VehiclePanel.tsx` + `VehicleHistoryList.tsx` — current-vehicle display (role-projected: full detail for the sensitive shape, `truck_number` only for operational) and `replace_truck`, `driver_enrollment:manage` only, active-enrollment only.
- Every mutation hook (`useDriverWorkspace.ts`) invalidates `driverKeys.all` on success **and on a 409**, so a stale-conflict refresh behaves identically to a successful save for every other open view of the same driver — same pattern `useLoadWorkspace.ts` already established, no new invalidation design.

**Preserved, unmodified:** mandatory `expected_updated_at`/`expected_version` tokens on every edit path (never optional), stale-conflict → `ConflictError`/409 surfaced verbatim, role restrictions (`master_data:edit`/`driver:operational_edit`/`driver_enrollment:manage`/`driver_compliance:view_sensitive`) enforced server-side via the same `require_permission` calls as 10D-2/10D-3 (client-side `hasPermission` checks are cosmetic only, per `DEFINITION_OF_DONE.md`), `assert_owner_operator_writable()` maintenance-mode guard (unchanged, already called inside every command this UI now drives), and server-generated `driver_number` (`nextval('driver_number_seq')` — no form anywhere collects this field).

**Tests:**
- `tests/test_owner_operator_vehicle_history_http.py` (backend, new) — 401 unauthenticated, role-matrix 403 (dispatcher/accounting) vs 200 (manager/admin), empty-list shape.
- `web/tests/use-driver-workspace.test.tsx` — all 7 mutation hooks invalidate `driverKeys.all` on success; a 409 also invalidates (stale-conflict realtime refresh); a non-409 failure does not; enrollment/vehicle-history queries hit the correct URLs.
- `web/tests/driver-detail-forms.test.tsx` — per component: unauthorized actions render nothing (`DriverContactForm`, `DriverProfileForm`, `DriverAvailabilityControl`, `EnrollmentPanel`), stale/dirty-field edit tracking across a prop refresh, pinned-version submission, 409 conflict message + discard-and-reload, disabled-while-pending + duplicate-submit-ignored, failed non-conflict requests, enrollment create/end/re-enroll payload correctness including the never-enrolled-vs-Ended distinction, replace-truck numeric-field conversion, and `DriverCreateForm`'s validation/payload/`onCreated` callback.
- `web/tests/dispatch-query-keys.test.ts` (extended) — `enrollmentHistory()`/`vehicleHistory()` key nesting and distinctness.

**Regression at this entry:** backend `pytest -q` **1674 passed, 200 skipped** (1668→1674: the 6 new vehicle-history HTTP tests; no regressions); `python -m compileall` clean; frontend `vitest run` **152 passed, 18 files**; `tsc --noEmit` clean; `eslint` clean.

**Explicitly not shipped (out of this subphase's scope, per instruction):** compliance verification workspace (10D-5C), Dispatch Board planned-window dialog extension (ships with 10D-4's production activation per plan Sec2.11/finding #8, not this UI pass), `web/e2e/*.spec.ts` (10D-5E), regulatory activation, production access. No page-level routing test for `drivers/[id]/page.tsx` itself was written — mirrors this codebase's existing precedent (`loads/[id]/page.tsx` is likewise untested at the routing layer; its sub-components `EditForm`/`NotesEditor`/`QuickActions` are tested directly, exactly as this entry's components are).

**CLOSED — PASS** for 10D-5B's own bounded scope (driver detail/creation/profile/contact, availability, enrollment lifecycle, vehicle/truck-replacement UI). Does not by itself satisfy the plan's full "10D-5 gate" — 10D-5C (compliance verification workspace) and 10D-5D/E (assignment UI, planned-window extension, e2e specs) remain open. Production activation and regulatory approval remain untouched.

## Phase 10D-5B independent review remediation

Review baseline: c3e3bf6d6e94cf5461427e231fe084454a7be40e on phase-10d-owner-operator-management.

| Finding | Correction and regression evidence |
|---|---|
| B01 (P1) | VehiclePanel snapshots enrollment ID and version with the first input change. Component tests refresh the same enrollment before submit and verify the old version reaches the API. They replace the active enrollment mid-draft and verify submission is blocked and the draft remains visible. A 409 requires explicit discard before a new draft can use a refreshed version. |
| B02 (P1) | EnrollmentPanel snapshots enrollment ID and version when the end date or explicit unknown control changes. Component tests cover refresh, stale submission, changed enrollment identity, and discard followed by a fresh draft. |
| B03 (P2) | Driver detail requires workspace visibility, operational-view permission, and a positive safe decimal ID before fetching or subscribing. Page tests verify zero detail requests for hidden, unauthorized, and invalid routes, a scoped 404 message for a valid missing ID, and a permission notice on the direct create route. |
| B04 (P2) | Enrollment History links authorized users to each enrollment's read-only vehicle history. Page tests open a former enrollment, verify the correct endpoint and absence of a mutation form, and return to the latest enrollment. Dispatcher and accounting sessions have no vehicle-history action or fetch. |
| B05 (P2) | Profile/contact keep their edit-start token and preserve the draft on 409. Save stays disabled until explicit discard. Both component tests verify stale retries are blocked and a new edit captures the refreshed token. The 409 hook awaits driver-workspace query invalidation. |
| Session cache (P1) | The persistent QueryClient clears at sign-out and credential changes. Same-tab tests exercise the actual AuthProvider, QueryProvider, and driver page for manager-to-dispatcher and manager-to-accounting transitions. They verify manager detail and vehicle history are evicted and the new role receives its own projection. |
| Cross-origin PATCH (P2) | Added PATCH to the configured-origin CORS methods after both edit preflights reproduced method rejection. HTTP tests exercise both profile and contact preflights with the authorization and content-type headers. |

The two enrollment forms require an input change to start a draft. Contact and profile conflict recovery requires an explicit discard and a new edit. The earlier implementation evidence understated driver creation (optional truck number) and overstated the replacement form's editable fields. Weight, value, last inspection date, and inspection result remain outside this remediation.

Driver, enrollment, and assignment commands, server-side permissions, maintenance mode, and database safeguards retain their certified implementations. The generated API contract matched independent regeneration. Backend regression used a tracked-files-only export with the API and test changes applied, excluding checkout-local configuration and credentials. Browser E2E certification remains deferred to 10D-5E/6.

**Regression results.** Backend pytest: 1676 passed, 200 skipped (including both new preflight tests in the passing count). Frontend Vitest: 172 passed across 19 files. Python compilation, ESLint, TypeScript, OpenAPI comparison, and git diff checks passed.

**Engineering disposition.** PASS for 10D-5B remediation. The full 10D-5 and production release gates remain HOLD pending the deferred certification.

## Phase 10D-5B closure baseline — independently accepted

HEAD `83c988a59b09c22912b964665fa6b012cc368f8b` on `phase-10d-owner-operator-management` is the independently accepted closure baseline for 10D-5B (driver detail/creation/profile/contact, availability, enrollment lifecycle, vehicle/truck-replacement UI, plus the B01-B05/session-cache/cross-origin-PATCH remediation above). 10D-5C work proceeds from this HEAD. The four lessons this remediation produced — edit-start snapshot timing, mandatory-discard conflict recovery, all-guards-before-fetch route gating, and session-boundary cache isolation — are generalized into standing rules in `DEFINITION_OF_DONE.md` ("Web/Next.js phases additionally") and `.claude/rules/frontend-web.md`, so 10D-5C and later subphases apply them by default rather than rediscovering them.

## Phase 10D-5C implementation evidence (compliance overview/detail workspace)

This entry describes the original review HEAD. The remediation below supersedes its concurrency, status, and realtime design claims.

Builds on 10D-5B's closure baseline (HEAD `83c988a`). Every mutation and query below is a thin UI wrapper over an already-certified `application/compliance/{commands,queries}.py` function from 10D-3 (not new business logic). Two small additive backend gaps, both pre-existing from 10D-2/10D-3 and surfaced only by building this UI, were closed:

- `driver_vehicle_history.version` was never projected past the database (`application/enrollments/models.py::VehicleRecord`, `queries.py`, `api/schemas/enrollments.py::VehicleRecordOut`) even though `verify_vehicle_suitability` has required an `expected_version` since 10D-3 — there was no way for any client to ever supply one. Added as a plain additive field (no behavior change to any existing command).
- `GET /api/v1/drivers/{driver_id}/compliance/alerts` — the only new backend endpoint, wrapping the already-tested `application.compliance.queries::list_compliance_alerts`, gated `DRIVER_COMPLIANCE_VIEW_SENSITIVE` (same tier as compliance history, since `triggered_at` is a date).

**Delivered:**
- `web/components/drivers/CompliancePanel.tsx` — overview: one row per configured `compliance_item_types` row (data-driven, never hardcoded), cross-referenced against the driver's current records so a mandatory item type with zero records ever created still shows "No record" instead of silently disappearing. Dispatcher (`driver_compliance:view_summary`) sees item type + collapsed eligible/not boolean only, no identifiers or dates, no Actions column — the server already picked that shape (`ComplianceItemSummaryOut`); this component never re-derives it. Manager/admin (`driver_compliance:view_sensitive` + `driver_compliance:verify`) additionally see identifier/issued/expires, and per-row Add Record / Renew (`upsert_compliance_item` — no `expected_version` parameter exists on that command, since it is always an insert, never an in-place update, so no snapshot is pinned for it) and Verify/Reject (`verify_compliance_item`, reading `expected_version` from the live query data at click time rather than a stored snapshot, since a single immediate action has no multi-field draft that can go stale between render and click — see the generalized rule in `DEFINITION_OF_DONE.md`).
- `web/components/drivers/ComplianceHistoryList.tsx` + `ComplianceAlertsList.tsx` — full renewal history and 90/60/30-day alerts, both `driver_compliance:view_sensitive`-gated, render nothing and fetch nothing below that tier.
- `web/components/drivers/EligibilityDetail.tsx` — the full `get_dispatch_eligibility` decision plus category-only blocking reasons (no dates/identifiers), visible at the `view_summary` tier per plan Sec2.8, consuming the already-existing `GET /drivers/{id}/eligibility` endpoint (no new backend surface).
- `web/components/drivers/VehiclePanel.tsx` extended — current-vehicle suitability Verify/Reject, fetched via the already-existing `useVehicleHistory` hook (gated on `driver_compliance:view_sensitive` before the request fires, per the route-gating rule), shown only when `driver_compliance:verify` is granted and the current record's `suitability_status` is `Pending Verification`.
- `web/lib/api/useCompliance.ts` — every query/mutation nested under `driverKeys.all` (item types, compliance, history, alerts, eligibility), so the existing wholesale `driver.eligibility_changed` invalidation (`lib/realtime/invalidationMap.ts`, unchanged) continues to cover all of it with zero changes to that map, matching 10D-5A/B's established pattern.

**Explicitly not shipped (out of this subphase's scope, per instruction):** no frontend eligibility recalculation (the decision is always read from the server), no regulatory activation of any `compliance_item_types.is_mandatory_for_dispatch` flag, no insurance item type (still deferred per plan Sec2.3/owner decision 6), no alert-acknowledgement UI (no certified command exists for it — `driver_compliance_alerts` has no acknowledge command in `application/compliance/commands.py`, and none was added here), 10D-5D/E (assignment UI, `AssignDriverDialog.tsx` planned-window extension, `web/e2e/*.spec.ts`), production flag activation, regulatory approval, 10D-6 live certification.

**Tests:** `tests/test_owner_operator_compliance_alerts_http.py` (401/403/200 role matrix, empty list, confirms `unacknowledged_only` defaults to `false` for this endpoint specifically — the full-history view, not the underlying query function's own `True` default); `tests/test_owner_operator_vehicle_history_http.py` extended to assert `version` is present; `web/tests/use-compliance.test.tsx` (every query consumer's URL/params, every mutation's success/409 invalidation of `driverKeys.all`, disabled-fetch when `driverId` is `null`); `web/tests/compliance-panel.test.tsx` (permission-tiered rendering for dispatcher vs. manager, missing-record "No record" display, renewal payload, verify/reject payload reading the live version, 409 conflict message, already-Verified items hide their action buttons, sensitive-tier gating for history/alerts, `EligibilityDetail` rendering); `web/tests/driver-detail-forms.test.tsx` extended for `VehiclePanel`'s suitability control (no fetch without `view_sensitive`, live-version submission, 409 conflict, hidden once already Verified); `web/tests/dispatch-query-keys.test.ts` extended for the five new nested key shapes.

**Regression at this entry:** backend `pytest -q` **1683 passed, 200 skipped** (1676→1683: 7 new compliance-alerts HTTP tests; no regressions); `python -m compileall` clean; frontend `vitest run` **202 passed, 21 files** (172→202: 30 new); `tsc --noEmit` clean; `eslint .` clean; `openapi-typescript` regeneration diff reviewed and confirmed additive-only (one new path, one new schema, one new field).

**Independent disposition at `62109636f96978171a08ce9ff68556e28ac360ef`: HOLD.** The implementation entry's premature PASS was superseded by C01–C06. 10D-5D/E and production certification remain open.


## Phase 10D-5C independent review remediation (C01–C06)

Review baseline: `62109636f96978171a08ce9ff68556e28ac360ef`. The accepted 10D-5B baseline remains `83c988a59b09c22912b964665fa6b012cc368f8b`.

| Finding | Correction and verification |
|---|---|
| C01 (P1) | Compliance creation requires explicit expected absence or the current cycle's ID and version. The command checks them under `FOR UPDATE` before retiring a row and retains the first-insert unique constraint. The form pins on first input and retains the draft until discard on a detected refresh conflict or HTTP 409. Real PostgreSQL races exercised first inserts, competing renewals, and both commit orders for renewal versus verification and rejection. The competing writers in the latter races were observed waiting via `pg_blocking_pids`. Losing writes produced no history or event changes. Real HTTP and mounted route tests cover stale Add Record and stale renewal, including initial refresh on an untouched form. |
| C02 (P2) | Manager/admin can reverse or reverify the current item and current vehicle. The application still enforces the version, permissions, maintenance and historical-row guards. Component actions and real HTTP reversals used refreshed versions. |
| C03 (P2) | The server computes `effective_status` using the same date/status rules as dispatch eligibility. Sensitive detail still carries the recorded `status`, which history displays. Real HTTP coverage verifies a past expiration with a recorded `Verified` decision and a dispatcher summary of ineligible. |
| C04 (P2) | Sensitive alerts include `item_type` and `is_current`. The UI identifies each cycle and puts current alerts first. Real sweep renewal coverage preserves and distinguishes alerts from each cycle. The alerts HTTP role matrix and acknowledgement filter remain covered. |
| C05 (P2) | The sweep writes one `driver.compliance_alerts_changed` outbox event per affected driver per transaction with empty metadata. Idempotent repeats write no events. The synthetic PostgreSQL test verifies rollback of alerts and events together and publication through the existing `drivers` channel with a mocked broadcast transport. An injected event refetches a mounted alert query through the actual subscription and invalidation hooks. |
| C06 (P2) | The API client scopes responses to the request's originating credential generation, including attachment responses and delayed body parsing. The same-tab page tests hold a manager write 401 and a sensitive history success across a dispatcher sign-in. The obsolete responses leave the dispatcher signed in with no prior history in cache. A current-session 401 still signs out. Transport tests include reuse of the same token. |

**Caller inventory.** The driver compliance POST and its web mutation/form now supply the required precondition pair. In-repository direct command callers are the compliance and assignment integration suites. Current and historical compliance GETs and the web overview/history consume the detail projection. The driver alerts GET and its web list consume the alert cycle projection. The sweep worker retains the same command and job contract. The driver subscription consumes the new outbox event via the existing driver invalidation group. The shared API client applies the response guard to JSON calls and attachment downloads. The contract delta is two required nullable request fields and three additive response fields. No migration or flag changes are required.

**Regression results.** Default backend pytest: 1,689 passed, 207 skipped. Verified disposable PostgreSQL 17 owner-operator compliance, assignment, enrollment and dispatch-concurrency suites: 99 passed. The clean loopback instance had its own volume and guard marker and was removed after testing. Frontend Vitest: 213 passed across 21 files. Python compilation, ESLint, TypeScript, independent OpenAPI regeneration from a credential-free source export, and git diff checks passed.

**Disposition.** PASS for the local C01–C06 remediation gates. Formal independent acceptance of this remediation and the full 10D-5 release gates remain HOLD. Browser E2E and live transport certification remain deferred to 10D-5E/6. Persistent operational QA and production were not used.

## Phase 10D-5C engineering closure — independently verified

An independent closure review (reviewed baseline `62109636f96978171a08ce9ff68556e28ac360ef`, certified HEAD `3c18734bd74680d6eaaf4bfe54f2b14b1c0a7c54`) reproduced every C01–C06 claim directly rather than trusting the remediation's own report: a freshly provisioned, verified-empty, loopback-only disposable PostgreSQL 17 container (own volume, own guard marker, destroyed after use — persistent QA on port 5433 confirmed `Exited` throughout, never started) re-ran the full owner-operator concurrency suite (**99 passed**, matching the claim exactly), including all 5 parametrized directions of the renewal-vs-decision race (each independently confirmed to actually block via `pg_blocking_pids`, not merely a timing assumption) and the alert-sweep rollback/idempotency/channel-routing test. Default backend suite reproduced at **1,689 passed, 207 skipped** (the +7 skip delta reconciled exactly to the 7 new disposable-Postgres-gated tests this remediation added, nothing else). Frontend `vitest run` reproduced at **213 passed/21 files**; `tsc`/`eslint` clean. An independent OpenAPI regeneration byte-matched the committed `generated.ts` exactly — zero contract drift.

C01 (precondition/locked comparison/stale-draft rejection/rollback/caller compatibility), C02 (decision reversal), C03/C04 (effective expiration, current/historical alert accuracy), C05 (transactional alert events, idempotency, channel routing, invalidation), and C06 (obsolete-session responses cannot affect current auth/sensitive caches) were each independently confirmed against the actual code and actual test execution, not only against the remediation's own prose. Two nonblocking items surfaced during this review and are tracked in `TECH_DEBT.md` (#14, #15) rather than blocking closure: `openAttachment`'s session-generation guard (`web/lib/api/client.ts`) has no dedicated test for a mid-download credential change (the code path is structurally identical to every other already-tested `openAttachment` failure path, so this is a coverage gap, not a demonstrated defect); and one cosmetic React `act()` warning in `compliance-panel.test.tsx`'s renewal-submission test (the test still asserts correctly).

**Engineering verdict: 10D-5C CLOSED — PASS, independently verified.** **Full 10D-5 release gate and production certification: HOLD, unchanged** — 10D-5D/E, browser E2E, live realtime transport, and regulatory approval remain exactly as deferred. No certified 10D-2/10D-3/10D-4 architecture was reopened.

## Phase 10D-5D implementation evidence (assignment dialog extension)

Builds on 10D-5C's independently-verified closure HEAD `3c18734`. **Entry point inventory (exhaustive):** `web/components/dispatch/AssignDriverDialog.tsx`, rendered only from `DispatchCard.tsx`, is the sole active assignment UI entry point in this codebase — confirmed by grepping the whole frontend for `assign-driver`/`useAssignDriver`/`AssignDriverDialog`/`useActiveDrivers` usage. No other dialog, page, or card proposes, accepts, declines, cancels, or releases an assignment. `DispatchCard.tsx`'s existing `dispatch:transition` cosmetic gate (server-enforced via `Permission.DISPATCH_TRANSITION`, the same permission every command in `application/assignments/commands.py` requires) is unchanged and continues to be the only way this dialog ever renders.

**Backend (additive only, zero business-logic change):** `api/schemas/auth.py::MeOut` gains `owner_operator_features_enabled`/`owner_operator_eligibility_enforced` (both already-certified `application/assignments/flags.py` reads, just not previously exposed to the client — the same gap-closing pattern as 10D-5A's `owner_operator_workspace_visible` and 10D-5C's `version`/alerts-endpoint additions), wired in `api/routers/auth.py`. Creation still goes through the existing, certified `POST /loads/{id}/assign-driver` → `transition_load` → `apply_transition` → `create_assignment` path (`api/schemas/loads.py::AssignDriverIn` already carried `driver_id`/`planned_starts_at`/`planned_ends_at` since 10D-4 — this dialog is simply the first caller to populate them). Lifecycle actions reuse the existing `api/routers/assignments.py` endpoints (accept/decline/cancel/release) and `GET /loads/{id}/assignments` unmodified. No migration, no schema change, no new endpoint beyond the two `/me` fields.

**Frontend:**
- `web/lib/datetime.ts` (new) — `localDateTimeInputToIso`/`isoToLocalDateTimeInputValue`, the only place the `<input type="datetime-local">` (local wall-clock, no offset) ↔ `timestamptz` (UTC instant) conversion happens. Verified across four timezones (`America/Chicago`, `Asia/Tokyo`, `UTC`, `Pacific/Auckland`) by forcing `process.env.TZ` mid-test — Node/V8 re-reads it per `Date` construction — proving the conversion is a genuine timezone transform, not an accidental identity function tied to the host's own zone.
- `web/components/dispatch/AssignDriverDialog.tsx` (rewritten) — driver selection keyed by `driver_id` (falling back to a `name:`-prefixed option only for the no-id-yet edge case), closing the exact ambiguous-name-lookup gap plan Sec2.4c/D-05 flagged for this dialog specifically; an explicit planned start/end window (required together, no all-day default, client-side end-after-start check ahead of the server's own `CHECK` constraint) shown only when `owner_operator_features_enabled`; authoritative availability/eligibility/current-vehicle display via the already-certified `useDriverDetail` (reusing `EligibilityBadge`, no eligibility recomputed client-side — only displayed); the load's outstanding (`Proposed`/`Accepted`) assignment's lifecycle actions (Accept/Decline-with-reason/Cancel, Decline hidden once `Accepted` per the plan's still-disabled `Accepted→Declined` cell) and full history table; cancelling an outstanding assignment returns to a blank propose form rather than auto-refilling the cancelled driver (two separate actions, matching the plan's "never atomic" reassignment design). The propose form's `expected_driver`/`expected_truck` are now pinned at first edit (closing a latent gap in the original Phase 10B dialog, which re-read the live `load` prop at submit time instead of a snapshot — the exact class of bug 10D-5B's B01/B02 findings fixed elsewhere); lifecycle actions read `expected_version` from the live query data at click time (no snapshot needed — no multi-field draft to protect, same reasoning as compliance verify/reject).
- `web/lib/api/useAssignments.ts` (new) — `useLoadAssignments` query plus accept/decline/cancel/release mutations, each invalidating the load's list/detail/timeline/assignments keys on success and on a 409.
- `web/lib/api/queryKeys.ts` — `loadKeys.assignments(loadId)`, nested under `loadKeys.all`. `web/lib/realtime/invalidationMap.ts` — `assignment.status_changed` now additionally invalidates this key (it already invalidated load list/detail/timeline); no new channel subscription needed anywhere, since `driver_assignment` already routes to the `drivers`-board's already-subscribed `loads` channel (`realtime/channels.py`) and the Dispatch Board page already subscribes to it.

**Feature-off / flag-independence verified:** with `owner_operator_features_enabled=false`, the dialog renders byte-identical to the pre-10D-5D form (no window inputs, no eligibility/vehicle panel, no lifecycle UI, no `/assignments` fetch) while still resolving and sending `driver_id` (harmless — the server only acts on it when the flag is on, confirmed by re-reading `apply_transition`'s `actor=actor if driver_id is not None else None` call-site gating in `application/loads/commands.py::transition_load`, which makes the flag-off path a true no-op for every pre-existing caller). `owner_operator_eligibility_enforced` is read independently of `owner_operator_features_enabled` (verified both backend-independently via `test_me_reflects_owner_operator_features_and_eligibility_flags_independently`'s four flag combinations, and frontend-visually via the dialog's "(not enforced)" hint, which never changes the eligibility decision shown — only whether a note says it is currently acted on).

**Tests:** `tests/test_api_auth_login_me.py` extended (4-combination flag-independence test). `web/tests/datetime.test.ts` (5, timezone correctness). `web/tests/use-assignments.test.tsx` (8, query/mutation/invalidation/409 behavior). `web/tests/assign-driver-dialog.test.tsx` (23) — feature-off compatibility and obsolete-request-contract tolerance, duplicate-driver-name resolution by id (including which id's truck populates), planned-window required/invalid-order validation, timezone-correct submission, authoritative availability/eligibility/vehicle display under both enforcement states, outstanding-assignment lifecycle (Proposed vs. Accepted action sets, live-version accept, reason-gated decline, full history including terminal rows, empty-history message), cancel-then-blank-reassignment, scheduling/eligibility/maintenance/authorization conflict messages surfaced verbatim, stale-draft pinning across a background prop refresh with mandatory explicit discard on a 409, and a realtime-invalidation-driven refetch that submits the refetched version, not the one read at mount. `web/tests/query-keys.test.ts`/`realtime-invalidation.test.ts` extended for the new key and its invalidation.

**Explicitly not shipped (out of this subphase's scope, per instruction):** 10D-5E (browser E2E specs), Motive integration, SMS, regulatory activation (no `compliance_item_types.is_mandatory_for_dispatch` flipped), production access, PR #19 changes. No disposable-PostgreSQL run was performed for this subphase — unlike 10D-5C, no backend assignment/compliance logic changed (the only backend change is two additive, already-certified flag reads exposed on `/me`), so the default backend suite (which already exercises that endpoint) is the complete and sufficient backend gate; disposable Postgres remains reserved for subphases that touch `application/assignments`, `application/compliance`, or their migrations.

**Regression at this entry:** backend `pytest -q` **1,690 passed, 207 skipped** (1,689→1,690: the one new `/me` flag test; skip count unchanged — no new DB-gated tests this subphase); `python -m compileall` clean; frontend `vitest run` **251 passed, 24 files** (213→251: 38 new, across the extended/new files above); `tsc --noEmit` clean; `eslint .` clean; `openapi-typescript` regeneration diff reviewed as additive-only (two new boolean fields on `MeOut`).

**Independent disposition at `a5eb8c817e2e684d51dc2ca9e3f166710becc0bc`: HOLD.** The initial implementation entry's PASS was superseded by D01–D07. The certified 10D-5C baseline remains `3c18734bd74680d6eaaf4bfe54f2b14b1c0a7c54`.


## Phase 10D-5D remediation (D01–D07)

| Finding | Change and evidence |
|---|---|
| D01 (P1) | The outstanding panel can close without cancelling. The feature-enabled Transition menu advances Booking Verified to Ready to Dispatch with the normal transition request. Completed assignments expose the existing versioned Release Assignment endpoint. The mounted DispatchCard test covers proposal, acceptance, ordinary transition and release. A disposable PostgreSQL HTTP test advances from Booking Verified through Completed and Released and checks dispatch is refused before acceptance. |
| D02 (P1) | A decline reason pins assignment ID and version on first input. The draft lives above the outstanding row and survives replacement or disappearance. Changed targets and conflicts require explicit discard. Mounted consumers exercise version, identity, and terminal-state refreshes. |
| D03 (P1) | Untouched proposal fields derive from the current load. Edited proposals keep the original load preconditions. Tests exercise both feature modes and the first-edit snapshot across a load refresh. |
| D04 (P2) | Planned inputs use America/Chicago. The approved Phase 10D plan and business requirements specify explicit windows and unambiguous persisted instants. They specify no competing operational timezone. The original QA entry's viewer-local choice was implementation behavior. Gaps are rejected and folds require an explicit occurrence. Display includes the offset and seconds. Tests round-trip both fold instants and exercise a gap and later fold occurrence through the actual form. |
| D05 (P2) | Proposal success and conflicts directly invalidate load assignments. A mounted card can immediately reopen and accept its own proposal without receiving a broadcast. |
| D06 (P2) | Guarded mode filters choices by stable ID, requires a valid window and checks the current enrollment and truck. The selection pins enrollment ID/version, and changed identity requires explicit reselection. The lock-protected write accepts the optional pair for existing API clients and verifies it when supplied. Vehicle replacement increments the same enrollment version even when the truck number is reused. A PostgreSQL HTTP test verifies that a same-number replacement invalidates the old selection. |
| D07 (P2) | The existing conflict envelope carries a reason for overlap, outstanding proposal, stale load projection or stale selected identity. The UI preserves editable windows for overlap, requires reselection for identity change, and requires discard for stale load edits. PostgreSQL HTTP tests assert the authoritative overlap and stale reason codes. |

**Caller inventory.** The Next.js board continues to send proposals through `POST /loads/{id}/assign-driver` and dispatch stage changes through `POST /loads/{id}/transition`. The proposal body adds two optional enrollment preconditions. The release control uses `POST /assignments/{id}/release` with the displayed version. The shared conflict envelope retains the HTTP status and error code. Streamlit and direct command callers can omit the new proposal preconditions. The certified eligibility, lifecycle, overlap, authorization and maintenance safeguards retain their existing entry points.

**Regression results.** Default backend pytest: 1,690 passed and 208 skipped. Guarded disposable PostgreSQL 17 assignment and dispatch-concurrency suites: 67 passed. The local instance was verified empty before initialization and removed afterward. Frontend Vitest: 260 passed across 25 files, including a same-tab role switch while assignment history was in flight. The four Chicago datetime tests also passed with the process timezone set to Asia/Tokyo. Python compilation, ESLint, TypeScript, git diff checks and independent OpenAPI regeneration from a credential-free staged export passed.

**Disposition.** PASS for local D01 through D07 remediation. Independent acceptance and the full 10D-5 release gate remain HOLD. Browser E2E and live broadcast certification remain deferred to 10D-5E/6. No migration, flag activation or production access was required.

## Phase 10D-5E — mocked browser acceptance, feature freeze (2026-12-02)

Resumed from in-progress, uncommitted work on `phase-10d-owner-operator-management` at verified HEAD `22e22985c18f0d8b7fe94c0d6a562370bd6509d5` (= `22e2298`, the 10D-5D D01–D07 remediation commit above). Working tree at resume held exactly two untracked files: `web/e2e/owner-operator-management.spec.ts`, `web/e2e/assignment-conflict.spec.ts` (plus an unrelated, pre-existing untracked `docs/reports/` directory, left untouched — out of this phase's scope). No other uncommitted changes existed. This entry's own verification, not the resuming session's self-report, is what the numbers below reflect.

**10D-5D closure status, verified independently before any new work:** no "independently verified" closure entry for 10D-5D exists anywhere in this document, unlike 10D-5C's own dedicated closure section above. The 10D-5D remediation at `22e2298` is **local-only (D01–D07 self-report), not independently re-verified** — this entry does not change that; it is restated here only so a later reader does not mistake 10D-5E's own closure (below) for also certifying 10D-5D. The full 10D-5 release gate remains HOLD for that reason alone, independent of anything found by 10D-5E.

**Initial state (before this entry's fixes):** 19 tests across the two files (not 20 — the reported "20 browser tests, 17 reportedly passing" was not reproduced; the files as found contained 19). Running them: 13/19 passed, 6 failed. After confirming the dev server's first-compile latency under full parallelism was itself responsible for some non-determinism (re-ran against a pre-warmed `next dev`, isolated single-worker re-runs of the flakiest case 3/3 clean in under 3s each), a clean warm-server run surfaced 7 reproducible failures total (one additional one — the enrollment-lifecycle race — only manifests once dev-server-compile latency stops masking it). Each of the 7 was investigated to its root cause before any fix was written, per this task's own instruction not to weaken or mask a failure:

| # | Test | Root cause | Classification |
|---|---|---|---|
| 1 | `assignment-conflict.spec.ts` "full proposal, accept, dispatch progression..." | `mockAssignmentBackend` never registered a route for `POST /loads/50/assign-driver` or `POST /assignments/100/accept` — the request fell through to a real, nonexistent backend, producing a generic (non-`ApiError`) rejection instead of success. | **Test/mock defect.** Added the missing success routes. |
| 2 | `assignment-conflict.spec.ts` "decline requires an explicit reason..." | Same class of defect: no route registered for `POST /assignments/101/decline`. | **Test/mock defect.** Added the missing route. |
| 3 | `assignment-conflict.spec.ts` "scheduling overlap and stale-draft conflicts..." | The test asserted an `assignment_overlap` rejection must disable the Assign button and require an explicit "Discard this draft" click — but the already-certified D07 remediation (`application/assignments/commands.py` line 187, `AssignDriverDialog.tsx`'s `conflict` check, and `web/tests/assign-driver-dialog.test.tsx`'s own "displays a scheduling-overlap conflict verbatim" unit test) deliberately keeps the planned window **editable** for this specific reason code — only `stale_assignment`/`assignment_outstanding` require the hard discard flow. Confirmed by reading the already-passing, already-certified unit test before touching anything, not merely asserted. | **Test defect — wrong expected behavior, contradicted an already-certified design.** Rewrote the test to assert the certified behavior (window stays editable, direct corrected resubmission succeeds) instead of weakening or removing the assertion. |
| 4 | `assignment-conflict.spec.ts` "DST: a nonexistent spring-forward local time..." | Same missing-mock class as #1/#2: no success route for `assign-driver`. | **Test/mock defect.** Added the missing route. |
| 5 | `owner-operator-management.spec.ts` "driver roster to detail: enrollment, vehicle, and compliance tabs..." | `getByText("TX-700")` is ambiguous — it matches both the current-vehicle `<dd>` and the vehicle-history `<td>` row for the same truck number, a genuine strict-mode violation once the dev server was warm enough for the test to reach that assertion at all. | **Test/locator defect.** Scoped with `.first()`; confirmed the underlying data/navigation was already correct (same flow passes in isolation with `--workers=1`, 3/3). |
| 6 | `owner-operator-management.spec.ts` "enrollment lifecycle: end the current enrollment, then re-enroll..." | The test mutated its own mock `state.enrollments`/`state.detail` **after** `await`-ing the end-enrollment response, racing the app's own `invalidateQueries`-triggered refetch of the same endpoints (which can fire before the test's next line runs) — the refetch could read the still-old state, permanently stranding the UI on the "Active" form. | **Test/mock defect — classic update-after-await race.** Moved the state mutation inside the `page.route` handler for `/enrollments/20/end`, synchronously with the fulfilled response — the same pattern `assignment-conflict.spec.ts`'s own "cancelling a proposal" test already used correctly. |
| 7 | `owner-operator-management.spec.ts` "session change: signing in as a different role..." | Same ambiguous-locator class as #5, for the VIN text. | **Test/locator defect.** Scoped with `.first()`. |

**Zero of the 7 were application defects.** Nothing in `application/`, `api/`, or the owner-operator/assignment `web/components`/`web/lib` was touched to make these pass — confirmed by `git status`/`git diff` showing only the two spec files changed for all of #1–#7, and by this entry's own regression run below.

**Final state, confirmed stable:** both files, 19/19 passing, repeated 3 times consecutively (no flakes) after warming the dev server once.

**Full-suite discovery (not part of 10D-5E's own deliverable, but surfaced by running it):** the complete `web/e2e/*.spec.ts` suite (all files, not only the two new ones) was run once, for the first time since 10D-4, to confirm this phase's changes caused no regression elsewhere. Beyond the expected live-backend failures (`inbox-acceptance-live.spec.ts`, `inbox-acceptance-round3.spec.ts`, `inbox-attachment-link.spec.ts`, `inbox-realtime.spec.ts` — no disposable QA Postgres/live FastAPI is running in this environment, consistent with this task's restriction against persistent QA access, and consistent with `TESTING_MATRIX.md`'s own documented mocked-vs-live split), three `dispatch-board.spec.ts` tests failed, reproducibly, in isolation, unrelated to anything this session touched. Root-caused to a pre-existing (10D-4-era) incompatibility between that file's legacy no-`driver_id` mock fixture and `AssignDriverDialog.tsx::optionValue()`'s id-based option values — see `TECH_DEBT.md` #16 for the full analysis and the two possible dispositions, neither implemented here (an owner/reviewer decision, not guessed at). This is a real, demonstrated, previously-undetected gap in prior subphases' regression evidence, disclosed rather than silently left for a future session to rediscover.

**TECH_DEBT #14/#15 targeted regression coverage, closed this entry:**
- **#14** (`openAttachment` session-generation guard, no dedicated mid-download test): added to `web/tests/open-attachment.test.ts`, mirroring `api-client.test.ts`'s existing delayed-body pattern. Verified the test actually catches a regression — temporarily removed the guard's call site, confirmed the test fails ("promise resolved instead of rejecting"), restored it, confirmed `git diff` on `client.ts` is empty.
- **#15** (cosmetic `act()` warning in `compliance-panel.test.tsx`): root-caused to three raw DOM `.click()` calls in that file (an outlier against this codebase's `fireEvent.click()` convention elsewhere). Replaced with `fireEvent.click()`. Reproduced the warning 3/3 times before, confirmed 0/1 after.

**Regression at this entry:** backend `pytest -q` **1,690 passed, 208 skipped** (unchanged from the 10D-5D entry above — no backend file was touched this phase); `python -m compileall` clean; frontend `vitest run` **261 passed, 25 files** (260→261: the one new TECH_DEBT #14 test; no file count change, no regressions); `tsc --noEmit` clean; `eslint` clean; the two 10D-5E mocked E2E spec files **19 passed, 19 total**, confirmed 3 consecutive clean runs. No OpenAPI regeneration was needed (no backend route/schema changed).

**Coverage against the approved plan's acceptance tests (§2.12), browser layer only:** tests 13 (existing Dispatch Board path rejects ineligible/overlapping assignments — UI-surfacing half only, confirmed via `assignment-conflict.spec.ts`'s "scheduling overlap" and the DST/identity-changed tests; the actual constraint enforcement is 10D-4's already-certified real-Postgres evidence, not re-proven here), 16 (assignment reaches Completed, `release_assignment` distinct — UI affordance only; the lifecycle lives in `AssignDriverDialog.tsx`'s history table, exercised at the component-test layer in `assign-driver-dialog.test.tsx`, not re-driven end-to-end through Completed/Released in the mocked browser suite, which only opens the Transition menu and stops — this is a depth gap in the browser layer specifically, covered at the Vitest/backend layers instead, not a missing requirement), 17 (`motive_password` never in a response — not a browser-layer concern, already covered at the API test layer), D-05 (duplicate-name resolution by id — `assign-driver-dialog.test.tsx`, not duplicated in the browser suite). No plan acceptance test required and lacked *some* layer of coverage; the browser layer specifically is intentionally the thinnest of the three (mocked E2E, Vitest, backend pytest), consistent with 10D-5A through 10D-5D's own established depth.

**Explicitly not done, not claimed, not implied by this entry:** 10D-5D independent closure (remains HOLD, see above — this entry is not that verification and does not substitute for it); 10D-6 live/transport certification; any fix to `TECH_DEBT.md` #16 (`dispatch-board.spec.ts`); production access; regulatory activation; PR #19 changes; any push or merge. This commit is local only.

**Disposition.** **PASS** for 10D-5E's own bounded scope (mocked browser acceptance for the owner-operator workspace and the assignment dialog, plus `TECH_DEBT.md` #14/#15 closure) and for this feature-freeze regression pass finding no application-code defects in the two new spec files' subject matter. **HOLD, unchanged** for: the full 10D-5 release gate (10D-5D still lacks independent closure), production/regulatory activation, and 10D-6. **New, disclosed finding, not blocking this entry's own PASS:** `TECH_DEBT.md` #16 (`dispatch-board.spec.ts`, pre-existing, dates to 10D-4) — requires an owner disposition before it is fixed.

## Phase 10D-5E follow-up — TECH_DEBT #16 closure, completed lifecycle test, flake fix, testing-infra correction (2026-12-03)

Resumed from HEAD `f8f3c190c7309414b74573a7c3fa48330a54d8bf` (the 10D-5E commit above). Working tree at resume held no uncommitted changes (clean except the same pre-existing, untouched `docs/reports/`). This entry addresses five items, each verified independently before being counted as done — none involved touching `application/`, `api/`, or any owner-operator/assignment component logic.

### 1. `TECH_DEBT.md` #16 closed — owner-approved disposition (a)

Read QA_PREP, `TESTING_MATRIX.md`, and `TECH_DEBT.md` #16's full root-cause analysis first, per instruction, before changing anything. The approved direction confirmed disposition (a) (stable ids + corrected selectors, name-only selection retained only as a dedicated feature-off fallback test, no restoration of name-based application logic — `AssignDriverDialog.tsx` was not touched).

`dispatch-board.spec.ts`'s shared `mockBackend` driver fixture now carries `driver_id: 7`; the three previously-failing tests (`"dispatcher can assign a driver..."`, `"P1 fix: a stale assignment conflict..."`, `"P1 fix: a driver can be assigned... (New)"`) select by `"7"` instead of the stale `"Joe Driver"` label value. A new test, `"feature-off fallback: a driver without a backfilled driver_id can still be selected by name"`, uses its own route override (a driver fixture with no `driver_id`) and asserts the rendered `<option>`'s `value` attribute is literally `"name:No-Id Driver"` before selecting it — proving the fallback mechanism directly, not just that an end-to-end flow happens to still work. All original regression assertions (resulting UI state after assignment: `"Driver: Joe Driver"`/`"Driver: Someone Else"` visible, as each test already checked) are preserved unchanged.

`dispatch-board.spec.ts`: **14 passed, 14 total**, confirmed on a fully cold dev-server start (no prior `.next` cache, no other test having warmed any route) and on 3 subsequent warm runs.

### 2. `assignment-conflict.spec.ts`'s full-lifecycle test completed through Completed and Released

The test previously stopped after opening the Transition menu once and asserting the "Advance to..." button existed — it never actually drove the load to completion or exercised Release, despite its own name claiming "dispatch progression, completion, and release lifecycle." Completed per instruction:

- Every mutation route (`assign-driver`, `accept`, `transition`, `release`) now updates its own closed-over `state` object **inside** the route handler, synchronously with the fulfilled response — not after the test has already `await`-ed it (the same anti-pattern already fixed in the prior 10D-5E entry's enrollment-lifecycle test, now applied consistently here too).
- The test loops through all 6 stages (`Ready to Dispatch` through `Completed`), opening the Transition menu and clicking "Advance to" each time, asserting the dispatch board card's own `.status-badge` text after each step — a real stage-by-stage progression, not a single jump to the end state.
- On reaching `Completed`, the transition route handler also flips the mocked assignment to `Completed` (mirroring the certified real-Postgres behavior that `tests/test_dispatch_assignment_p1_fixes.py` already proves against a real database — not re-proven here, only surfaced at the UI layer).
- Release is exercised as its own, separately-mocked action; the test asserts the assignment-history table's `Completed` cell before releasing and the `Released` cell (and the Release button's disappearance) after.
- **Investigated, not guessed:** the first attempt at this failed because `useTransitionLoad`'s own invalidation (`lib/api/useDispatch.ts::useInvalidateLoad`) only invalidates the load list/detail/timeline, not the assignment-list query — in production that refresh comes from a realtime event, which this mocked suite deliberately has none of. Confirmed by reading the hook's source rather than assuming; fixed by reusing the same "local, non-broadcast refresh" hard-reload (`page.goto`) idiom this suite's own propose step already established, immediately before re-checking the assignment history, rather than waiting on a cache behavior the mocked environment cannot produce.

Verified passing in isolation and as part of the full suite (below).

### 3. Timing flake investigated and fixed without a timeout bump

`owner-operator-management.spec.ts`'s "driver roster to detail" test was root-caused using the actual Playwright trace (network + action timeline), not assumed:

- The link click and the resulting RSC navigation to `/app/drivers/7` both completed in under 1 second, every time, including in the failing run's own trace — ruling out "click doesn't register"/hydration-race theories.
- The failure was downstream: the detail route's own JS chunk (`_1y6_tjq._.js` in the captured trace) took 2.2s+ to fetch alone under 6-way parallel-worker contention, before the `DriverDetailPage` component could even mount and fire its first `GET /api/v1/drivers/7` — exceeding the remaining budget inside the default 5s assertion timeout. No request to `/api/v1/drivers/7` appears anywhere in the failing trace's network log at all, confirming the component never got the chance to mount, let alone that its data fetch was slow.
- Fix: `await page.waitForLoadState("networkidle")` immediately after the click, before the heading assertion — an event-based wait for the actual condition that's slow (chunk + API fetch), not a larger guessed fixed duration for an unrelated assertion.
- Confirmed via a deliberately cold dev-server restart (fresh `.next`, no cache) plus repeated full-suite runs under default 6-way parallelism: this specific test passed every time afterward, including the cold run. One *different*, unrelated, pre-existing test (`login-to-load-detail.spec.ts`, untouched by this phase) flaked exactly once under the same cold-start contention and passed cleanly on every subsequent run — the same generic class, not a new regression, and not the test this task named.

### 4. `TESTING_MATRIX.md` corrected: `127.0.0.1:5433/calitrans_qa` is persistent, not disposable

Every characterization of this specific standing address as a "disposable"/"real disposable DB" target was corrected to "persistent operational QA Postgres," with an explicit correction note explaining the distinction and why it matters (gating/tagging make additive synthetic writes safe on persistent infrastructure; they do not make the infrastructure disposable). Rows describing genuinely destructive/migration/concurrency operations were re-labeled to require a **separately provisioned, dedicated disposable instance** instead — the same pattern already used correctly in some 10D sessions (a freshly created, distinctly-named, verified-empty Docker container, destroyed after use, with the persistent target confirmed untouched throughout). The "Proposal: disposable acceptance environment" section's premise (that one already exists at this address) was corrected to state plainly that it does not, and that building one is a genuinely new provisioning task, not a formalization of the existing persistent target.

### 5. Full mocked Playwright suite run, live-only specs excluded via configuration

`web/playwright.config.ts` gained a `testIgnore` list naming the four live-only specs (`inbox-acceptance-live.spec.ts`, `inbox-acceptance-round3.spec.ts`, `inbox-attachment-link.spec.ts`, `inbox-realtime.spec.ts` — the same set `TESTING_MATRIX.md`'s own corrected classification names), so a plain `npx playwright test` now runs the mocked suite by default without hand-picking files on the CLI. Running it (all files except those four): **53 passed, 53 total**, confirmed on 3 consecutive runs (one of which followed a fully cold dev-server restart, where the one unrelated flake described in §3 above occurred and was not repeated).

**Regression at this entry:** backend `pytest -q` **1,690 passed, 208 skipped** (unchanged — no backend file touched); `python -m compileall` clean; frontend `vitest run` **261 passed, 25 files** (unchanged — no Vitest file touched this entry); `tsc --noEmit` clean; `eslint` clean; mocked Playwright suite **53 passed, 53 total**, stable across repeated runs including one cold start.

**Explicitly not done, not claimed, not implied by this entry:** 10D-5D independent closure (remains HOLD — unchanged by this entry); 10D-6 live/transport certification; any live-database access (no QA Postgres connection of any kind was made — the `testIgnore` exclusion means the live-only specs were not run, consistent with this task's restriction against persistent QA access); production access; regulatory activation; PR #19 changes; any push or merge. This commit is local only.

**Disposition.** **PASS** for all five items above. `TECH_DEBT.md` #16 closed with passing evidence (14/14, cold and warm). The full 10D-5 release gate remains **HOLD** — 10D-5D still lacks an independent closure entry, exactly as before this session; nothing here certifies it. 10D-6 and production/regulatory activation remain untouched and HOLD.

---

## Phase 10D-5E — Codex independent acceptance review at HEAD `4eeb378`, findings E01–E04 remediated (2026-12-03)

Final Codex independent acceptance review of the entry above returned **HOLD** — zero P1s, four confirmed P2s (E01–E04, this phase's own numbering, distinct from the unrelated `B.`-section "E-01 through E-05" 10D-1 plan-review findings earlier in this document). Recorded per instruction before any remediation began: HEAD was `4eeb3782cf88c6982cd8cc8589aacbba705c60ba`, `git status --short` showed only an unrelated untracked `docs/reports/` directory (PDF/MD implementation reports, not touched), no uncommitted work to resume or duplicate.

**E01 — Completion-consistency defect (confirmed, fixed).** `useTransitionLoad` (`web/lib/api/useDispatch.ts`) invalidated load list/detail/timeline on success but never the assignment-list query (`loadKeys.assignments`) — unlike `useAssignDriver`, which already did. A load reaching its completion status completes the outstanding assignment server-side in the same transaction (`services/dispatch_transition_service.py::apply_transition` → `application/assignments/commands.py::complete_assignment_for_load`, which does publish `assignment.status_changed`), but with no live realtime channel (as in this mocked suite, and as in any session without `NEXT_PUBLIC_SUPABASE_*` configured) the dispatcher's own screen never picked that up — Release stayed unavailable without a broadcast or a manual page reload. Fixed by adding the missing invalidation to the shared `useInvalidateLoad` helper (now matching `useAssignments.ts::useInvalidateLoadAssignments`'s existing shape exactly). `assignment-conflict.spec.ts`'s full-lifecycle test's `page.goto("/app/dispatch")` hard-reload stand-in before the Release step (added by the prior 10D-5E entry specifically because this gap existed — see §2 above) was removed; the test now proves Completed → Released with no reload, no broadcast, and no cache-reset navigation, confirmed passing in isolation.

**E02 — Browser coverage and stability (confirmed, fixed).**
- `login-to-load-detail.spec.ts`'s cold-start navigation instability (the independent evidence below) was root-caused as the same class TECH_DEBT #16 §3 already fixed for `owner-operator-management.spec.ts`: the detail route's own JS chunk fetch under worker contention, delaying the client-side navigation itself past the default assertion timeout. Fixed the same way — `await page.waitForLoadState("networkidle")` after the click, an event-based wait for the actual slow condition, not a bigger guessed timeout.
- Decline, re-enrollment, truck-replacement, and compliance tests were strengthened to assert resulting UI state after the mutation's own refetch, not only the outgoing request body: `owner-operator-management.spec.ts`'s enrollment-lifecycle test now asserts the Enrollment-row status flips Ended→Active across both actions and the panel swaps End/Re-enroll forms accordingly; its truck-replacement test now asserts the current-vehicle display shows the new truck number and its Pending-Verification suitability, plus both the newly-ended previous row and the new current row in vehicle history; its compliance-lifecycle test now asserts the CDL row shows Rejected (and Reject becomes disabled) and the new TWIC row shows Pending Verification with its identifier and its own Verify/Reject actions. Each required the corresponding mock route to actually update its closed-over `state` (previously canned, non-stateful responses — a "test/mock defect" in the same sense TECH_DEBT #16 named, not an application defect) so the post-invalidation refetch had real new data to return.
- Decline target/version changes are now exercised directly: a new test (`assignment-conflict.spec.ts`, "decline target/version change: accepting mid-draft invalidates the pinned decline target") pins a decline draft, then accepts the same assignment — the simplest single-browser way to change its live version/status out from under that pinned draft — and asserts the `declineTargetChanged` banner fires with the stale reason still shown (not silently dropped), the inner Decline control is gone (status no longer Proposed), and Discard clears it. The original happy-path decline test was also fixed to update its route's mocked state and now asserts the resulting UI returns to a blank proposal form, matching the existing cancel test's own idiom.
- No timeouts were increased, no assertions weakened, and no retries added anywhere in this remediation — every fix is an event-based wait, a corrected mock, or a new assertion/test.

Independent evidence this entry was asked to incorporate, reproduced here for the record: warm suite 53/53; cold six-worker suite 45/53; manual six-worker suite 52/53 (failing `login-to-load-detail.spec.ts:81`); isolated login suite 2/2; five isolated repetitions, one worker, zero retries, 10/10. All consistent with the single cold-start-contention root cause identified and fixed above.

**Evaluated: prebuilt Next.js execution and controlled worker counts.** Measured, not assumed. Two cold, 6-worker, zero-retry runs of the full mocked suite against a prebuilt production server (`next build && next start`) both passed clean (54/54 at the time of this specific comparison, before later additions in this same entry), ~40s total, 2–7s per test. The equivalent cold dev-server (`next dev`) run also passed 54/54 but took 3.1 minutes (4.6x slower, 11–20s per test) — `next dev` compiles each route on first request, which is exactly the cold-start contention class both this entry's E02 fix and TECH_DEBT #16 §3 root-caused; prebuilt removes that latency class structurally rather than relying solely on per-route `networkidle` waits to catch every future instance of it. Adopted: `web/playwright.config.ts`'s `webServer.command` now runs the prebuilt server (falls back to a developer's already-running `npm run dev` via `reuseExistingServer` for local iteration), and `workers` is now an explicit number (6 local / 4 CI) instead of Playwright's own CPU-derived default, so the suite's concurrency profile doesn't silently change with the machine. A later same-day re-run of the full suite (now 54 tests, after this entry's own additions) against the adopted config passed 54/54 twice more but took ~2 minutes both times, markedly slower than the initial ~40s measurement with no config difference between the two — most likely transient machine contention from this same session's own heavy concurrent tool usage rather than a regression in the prebuilt-vs-dev comparison itself (which was isolated, back-to-back, on an otherwise idle machine). Recorded honestly rather than omitted: every run at every measurement, cold or otherwise, passed with zero retries — the timing variance did not produce a single additional failure, flake, or retry-masked pass.

**E03 — Browser execution and CI (confirmed, fixed).** `web/playwright.config.ts` is now explicitly the MOCKED config (comment updated); a new `web/playwright.live.config.ts` is the separate, executable LIVE config, `testMatch`-scoped to exactly the four live-only specs, with a new `web/e2e/live-global-setup.ts` that fails the entire run closed — before any test executes — unless both an explicit human opt-in (`CALITRANS_E2E_LIVE_CONFIRMED=1`) and a live TCP check against `127.0.0.1:5433` succeed; verified by actually running it both without the opt-in (failed closed, correct error, zero tests run) and with the opt-in set but the port unreachable in this sandbox (failed closed, correct error, zero tests run) — never by assuming the gate would work. `package.json` gained `test:e2e:mocked` and `test:e2e:live` scripts alongside the existing `test:e2e` (unchanged, still mocked). Test discovery was verified without executing live certification: `npx playwright test --config=playwright.live.config.ts --list` discovered all 21 tests across the 4 live files correctly (Playwright's `--list` never runs `globalSetup` or any test body) — the only interaction this remediation had with "live" configuration at all; no live Postgres, Supabase, or FastAPI connection was made anywhere in this entry. `.github/workflows/pr-validation.yml` gained a new `e2e-mocked` job (install Playwright Chromium, `npm run test:e2e:mocked`, upload report on failure) — the mocked browser regression is now part of the automatic PR gate; the live suite is explicitly and permanently excluded from CI (no persistent QA Postgres exists there), with the job's own comment and this doc both pointing at `test:e2e:live`'s fail-closed gate for anyone tempted to add it later.

**E04 — Database safety (confirmed, fixed).** `TESTING_MATRIX.md`'s own port-5433 correction (prior entry, §4 above) was not propagated to several files it should have reached: `web/e2e/fixtures/qa-sample-data.ts`'s header and two inline comments, and all four live-only spec files' own header comments (`inbox-acceptance-live.spec.ts`, `inbox-acceptance-round3.spec.ts`, `inbox-realtime.spec.ts` ×3 occurrences, `inbox-attachment-link.spec.ts` left unchanged — its one "disposable" use describes the old fixed-id fixture being discardable, not the database engine, consistent with `TESTING_MATRIX.md`'s own scoping of the correction to claims about the standing address itself) still called the persistent operational QA Postgres "disposable." All corrected to "persistent operational QA Postgres (safety-gated, not disposable)" with a pointer back to `TESTING_MATRIX.md`. `docs/SAMPLE_DATA_GUIDE.md`'s setup section presented `127.0.0.1:5433/calitrans_qa` as the literal example directly under a "use a disposable database" heading, inviting exactly this conflation — added an explicit paragraph stating the address is the existing persistent target, not a disposable one, with destructive/constraint/migration/concurrency testing requiring a separately provisioned instance instead. No code change: every existing guard (`CALITRANS_ALLOW_QA_DATA`, the `CALITRANS_QA_DATABASE_IDENTITY` exact-match check, `SYNTHETIC-CALITRANS-QA::<dataset>` row tagging, `db_client.py`'s own identity guard, `scripts/sample_data.py::assert_safe_target`'s three independent checks) is untouched and unmodified — this was a mischaracterization-and-fixture-routing-comment fix, not a safety-logic change. `database/owner_operator_assignment_migration.sql`'s one "disposable QA target" comment (describing a historical 10D-1A/1B feasibility check) was left as-is, not edited speculatively without independently confirming what target that specific historical pass actually used.

**Regression at this entry:** backend `python -m pytest -q` **1,690 passed, 208 skipped** (unchanged — no backend file touched this entry); `python -m compileall` clean; frontend `npx tsc --noEmit` clean; `npm run lint` clean; `npx vitest run` **261 passed, 25 files** (unchanged — no Vitest-covered file touched this entry); mocked Playwright suite (`npx playwright test`, prebuilt server, 6 workers) **54 passed, 54 total**, confirmed across 4 cold runs with zero retries (2 before this entry's final test-count settled, 2 after — see the prebuilt-evaluation paragraph above for the honest timing-variance note).

**Explicitly not done, not claimed, not implied by this entry:** 10D-5D independent closure (remains HOLD, unchanged); 10D-6 live/transport certification; any live-database, live-Supabase, or production access of any kind (the live-global-setup fail-closed gate was verified failing, never bypassed); regulatory activation; PR #19 changes; any push or merge — this commit is local only, same as every entry before it.

**Disposition.** **PASS** for E01–E04. `TECH_DEBT.md` #14–#16 remain closed, not reopened — none of this entry's changes touched the code those closures certified. The full 10D-5 release gate remains **HOLD**, unchanged by this entry — 10D-5D still lacks independent closure.

---

## Phase 10D-5E — outstanding E02–E04 requirements completed, continuing from HEAD `cbeea5b` (2026-12-03)

Resumed per instruction: confirmed `git rev-parse HEAD` matched `cbeea5b` exactly, `git status --short` showed no uncommitted work before starting. E01 was not reopened or re-touched. The items below are additions to the E02–E04 remediation above, not a redo of it.

**E02 — the three still-outstanding assertions.**
- **New enrollment identity/number after re-enrollment.** The UI has no field that prints an enrollment's numeric `id` directly, so "new enrollment identity, not a mutated row" is proven the only way the UI actually exposes it: `EnrollmentHistoryList` is keyed by `enrollment.id` and lists every row for the driver, not just the current one. The enrollment-lifecycle test's mock now keeps the ended enrollment (`#20`) in `state.enrollments` instead of replacing it, and asserts the history table grows to exactly 2 rows (Ended, then Active) after re-enrollment — a reactivation of the same row would still show 1 row, so row count is the only UI-visible proof a second, genuinely distinct enrollment record exists.
- **Actual compliance renewal and superseded history, exercised, not assumed.** The compliance-lifecycle test previously only created a never-before-existing TWIC record; it never renewed an *existing* (CDL) item, and `state.complianceHistory` was never populated, so `ComplianceHistoryList` had nothing to assert against. Fixed on both sides: `state.compliance` now models the real overview contract correctly (current-only, one row per item_type) separately from `state.complianceHistory` (every cycle, current and superseded — matching that component's own doc comment), and the mock's renewal branch moves the superseded CDL row into history with `is_current: false` while the new cycle becomes current. The test now actually clicks "Renew" on the (Rejected) CDL row, submits a new identifier, and asserts both tables: the overview shows the new cycle only, and the history table shows the superseded row (`CDL-1`, Rejected, Current: No) alongside the new one (`CDL-2`, Pending Verification, Current: Yes).
- **Declined assignment history after decline.** The happy-path decline test asserted the form returned to blank but never looked at `AssignDriverDialog.tsx`'s `AssignmentHistory` table, which renders unconditionally alongside the form. Added an assertion that the history table's row now shows `Declined` and the actual reason sent (`Driver unavailable`), not merely that the outstanding-proposal view disappeared.
- All three required re-scoping some row locators to a specific `.data-table` (the Overview table specifically, via `.first()`) once `state.complianceHistory` started non-empty — a page-wide `tr`/`row` search became ambiguous the moment a second table with matching text existed. Caught by Playwright's own strict-mode violation on the first run, not missed silently.
- Full regression for the touched files: `owner-operator-management.spec.ts` 11/11, `assignment-conflict.spec.ts` 9/9, confirmed in isolation and as part of two consecutive full cold runs below. No existing passing assertion was weakened or removed to make room for these.

**E03 — identity verification, strict-vs-developer separation, first-attempt certification.**
- **Effective target identity, not merely TCP reachability.** `live-global-setup.ts` previously only opened and closed a TCP socket against port 5433 — proof *something* is listening, not proof it is the QA Postgres. It now: (1) requires `CALITRANS_QA_DATABASE_IDENTITY` to be explicitly declared and exactly equal to `127.0.0.1:5433/calitrans_qa` (a declared-intent check, checked first since it's free); (2) dials the host/port parsed from the actual DSN it is about to use (not a separate literal, so an override can't silently disagree with itself); (3) actually connects via the venv's `psycopg2` and runs `select current_database()`, rejecting a generic/production name (same rule as `scripts/sample_data.py::assert_safe_target`) and rejecting any name other than `calitrans_qa` — proving the live identity, not just the declared one. FastAPI identity is verified by an unauthenticated request to the real app's own `/api/v1/me` and requiring exactly the 401 `require_auth` already returns — no endpoint exists yet that reveals which database FastAPI is bound to (`TESTING_MATRIX.md`'s own documented gap #4, a Phase 14 task, not built here), so this is a real but partial identity check, reported honestly as such rather than oversold. Supabase identity is verified by an unauthenticated request to the configured stack's own `/rest/v1/` REST root and requiring a 2xx response.
- **Strict certification separated from developer-server reuse.** `playwright.live.config.ts`'s `webServer.reuseExistingServer` is now `!process.env.CALITRANS_E2E_LIVE_CERTIFY` — developer mode (`npm run test:e2e:live`) may reuse an already-running `npm run dev`; certification mode (`npm run test:e2e:live:certify`) forces a fresh boot every time, so a developer's differently-configured leftover server can never be silently credited with a certification result.
- **First-attempt PASS, zero retries.** Unchanged from the prior entry (`retries: 0`, `forbidOnly` on CI) — now explicitly called out in both the config's own comment and this entry as the certification contract, not an incidental default.
- **Unsafe/missing target rejection verified without touching persistent QA or production**, same discipline as the prior entry's TCP-only check: (1) no opt-in → fails closed, zero tests run; (2) opt-in with a wrong declared identity (`"wrong:1/wrong"`) → fails closed at the declared-intent check, zero tests run, zero network calls made; (3) opt-in with the correct declared identity but nothing listening → fails closed at the dial step (`ECONNREFUSED`), zero tests run. The FastAPI-identity function's own rejection logic (unreachable → caught fetch error; reachable-but-wrong-identity → status mismatch, not 401) was verified in isolation against a disposable local dummy HTTP server on a throwaway port (`python -m http.server`, torn down immediately after) and an unreachable port — never against `localhost:8000` or any real backend. `--list` against the live config still discovers all 21 tests across the 4 files with zero execution, unchanged from the prior entry.

**E04 — the remaining four items.**
- **Overlap-constraint and rollback-audit rows corrected.** `TESTING_MATRIX.md`'s "Database-constraint integration" and "Rollback-survives-audit integration" rows previously targeted the persistent operational QA Postgres, reasoned safe because the specific violating transaction rolls back cleanly. That reasoning doesn't change the test's own category: both rows deliberately trigger a constraint violation, which this document's own port-5433 correction note already names as requiring a dedicated disposable instance regardless of post-hoc rollback safety. Both rows corrected to require one, with an explicit dated correction note on each explaining why the prior "rollback-safe against shared infrastructure" framing was insufficient. (Neither row's named test file, `tests/integration/test_assignments_overlap.py`, exists under that name — the actual coverage lives in `test_owner_operator_assignment_application.py`, already confirmed in a prior entry to use an env-var-configurable target, not a hardcoded one; this was a doc-only correction, no test code needed a target-routing fix.)
- **Hard-coded live fixture connection settings and machine-specific paths replaced with guarded configuration.** New `web/e2e/fixtures/live-env.ts` is now the single source for the Python interpreter path, the QA Postgres DSN (both SQLAlchemy- and psycopg2-style), the Supabase URL, and the Supabase local-stack service-role key — every one of them an env-var override with the previously-hardcoded value kept as the default, so no developer's existing workflow changes unless they choose to override something. The absolute path `C:/GitHub/calitrans_tms_postgres_upgrade_clean/.venv/Scripts/python.exe`, previously duplicated identically in three files, is now derived from `process.cwd()` (Playwright always runs with cwd = `web/`) — a clone at a different path or drive letter no longer silently breaks every live spec. `qa-sample-data.ts`, `inbox-realtime.spec.ts`, and `live-global-setup.ts` all now import from this one module instead of each keeping its own copy. The one deliberate exception: `live-global-setup.ts`'s *expected* identity literals (`127.0.0.1:5433/calitrans_qa`, `calitrans_qa`) stay hardcoded in that file specifically, not imported — it exists to verify the target matches that exact address, so it must not be satisfiable by someone else's overridden "guarded" default.
- **Direct database event tests classified by actual behavior.** `inbox-realtime.spec.ts` bundles one full-stack browser test ("worker-to-UI and cross-window realtime") with eight direct-Postgres-only tests ("domain event polling", "command-event cleanup" — no browser, no FastAPI, no Supabase, by that file's own pre-existing comment) under one spec file and one Playwright config. `TESTING_MATRIX.md`'s live-acceptance row now says so explicitly, so the infrastructure requirement is read correctly per-test rather than assumed uniform across the file. **Known, disclosed limitation:** `live-global-setup.ts` still requires all three targets (Postgres, FastAPI, Supabase) for the whole live config regardless of which specific tests are selected — splitting global setup per-test would need per-project Playwright configuration, which was judged out of scope for this remediation (not a new feature request, but a larger structural change than this fix warranted). Running only the Postgres-only tests today still requires the FastAPI/Supabase checks to pass, which is stricter than necessary but never less safe.
- **Existing executable database guards preserved.** No change to `db_client.py`'s identity guard, `scripts/sample_data.py::assert_safe_target`'s three independent checks, or the `SYNTHETIC-CALITRANS-QA::<dataset>` tagging convention — confirmed by `git diff` touching only `docs/`, `web/e2e/`, and `web/playwright*.config.ts`/`web/package.json` this entry, zero Python files.

**Regression at this entry:** `npx tsc --noEmit` clean; `npm run lint` clean (one `eslint-disable` comment added then removed again after confirming the rule it guarded against isn't even enabled); `npx vitest run` **261 passed, 25 files** (unchanged — no Vitest-covered file touched); mocked Playwright suite (`npx playwright test`) **54 passed, 54 total**, confirmed across 2 consecutive cold runs at ~46s each (consistent with the prior entry's fast prebuilt measurement, not the transient slow runs recorded there — supporting that earlier reading of machine contention rather than a real regression). Backend untouched this entry — no Python file in the diff — so `pytest -q`/`compileall` were not re-run; both were last confirmed green in the prior entry at a HEAD with no backend changes since.

**New devDependency:** `cross-env@^10.1.0`, added so `test:e2e:live:certify`'s inline env var works identically whether invoked through PowerShell/cmd.exe (this project's primary local shell) or bash/CI — `npm`'s own script shell on Windows is `cmd.exe`, where the POSIX `FOO=1 cmd` prefix form does not work.

**Explicitly not done, not claimed, not implied by this entry:** 10D-5D independent closure (remains HOLD, unchanged); 10D-6 live/transport certification; any live-database, live-FastAPI, live-Supabase, or production access of any kind — every identity-verification function was exercised only against its own rejection paths (unreachable addresses, a disposable local dummy server, deliberately wrong declared values), never against `127.0.0.1:5433`, `localhost:8000`, or any real Supabase stack; regulatory activation; PR #19 changes; any push or merge — this commit is local only.

**Disposition.** **PASS** for the E02–E04 items listed above. `TECH_DEBT.md` #14–#16 remain closed, untouched by this entry. The full 10D-5 release gate remains **HOLD**, unchanged — 10D-5D still lacks independent closure. The one disclosed limitation (Supabase/FastAPI required for the whole live config, not scoped per-test) is a known simplification, not a safety gap — it only makes the gate stricter than the bare minimum, never looser.

---

## Phase 10D-5E — four confirmed blockers remediated, continuing from HEAD `b02a6f2` (2026-12-04)

Independent verdict recorded per instruction before touching anything: **10D-5D PASS**, **E01/E02 PASS** (neither reopened, neither re-touched below), **10D-5E HOLD** on four confirmed findings (E03-A/E04-A P1, E03-B/E04-B P2). `git rev-parse HEAD` confirmed `b02a6f254dd25e39bc2b369d5440a6c98e5c27dd`, `git status --short` clean (only the unrelated pre-existing `docs/reports/`).

**Key discovery driving this entry's whole approach:** `db_client.py` already has `require_disposable_qa_target()` / `_enforce_qa_database_safety()` / `require_destructive_test_target()` — a far more rigorous, already-tested (`tests/test_destructive_database_guard.py`, `tests/test_database_url_safety.py`) safety mechanism than the hand-rolled TypeScript identity checks the prior entry built from scratch. Rejects DSN query-string routing overrides (`?host=`/`?hostaddr=`/`?port=`/`?dbname=`/`?service=`) and `PGHOST*`/`PGSERVICE*` env overrides, cross-checks SQLAlchemy's actual effective connect args, enforces loopback-only hosts, and (for destructive tests specifically) rejects port 5433 outright by name. Every fix below routes through this existing mechanism instead of re-deriving a weaker equivalent — the gap Codex's findings were actually pointing at.

**E03-A (P1) — effective target verification.** `live-global-setup.ts::verifyEffectiveDatabaseIdentity` now shells into a python snippet that calls `db_client.require_disposable_qa_target()` once for the psycopg2 DSN and once for the SQLAlchemy DSN, requires their returned identities to agree, then connects via `db_client.get_engine()` and queries `current_database()`. FastAPI binding is established (not just "FastAPI answered") by seeding a uniquely-marked row into the just-verified Postgres via the existing `seedDataset()` and confirming FastAPI's real `/api/v1/work-items` search finds it, authenticated as the existing synthetic dispatcher account. Supabase identity is established by requesting a known CaliTrans table (`domain_events`) through its REST API rather than accepting any 2xx. **Verified live, not just asserted:** ran the actual Playwright process four times with different bad inputs and captured full output each time — no opt-in (fails before any check); opt-in with a `?host=evil.example.com` query override (rejected by `db_client.py` with "connection parameter... Refusing to connect", before any network access); opt-in with a mismatched SQLAlchemy-vs-psycopg2 database name (rejected); opt-in with everything correct but nothing listening (`psycopg2.OperationalError: Connection refused`, the real failure mode in this sandbox) — and `grep -c qa_pw` against the full captured output of that last run returned `0`, confirmed directly, not assumed.

**E04-A (P1) — direct database writes.** New `qa-sample-data.ts::requireDestructiveTestTarget()` reuses `db_client.require_destructive_test_target()` (`MIGRATION_TEST_DATABASE_URL` + `CALITRANS_DESTRUCTIVE_TEST_TOKEN`, the exact mechanism `conftest.py`/`test_dispatch_transition_concurrency.py` already require on the Python side). `insertDomainEvent`/`updateDomainEventStatus`/`deleteDomainEvent`/`domainEventStatus`/`findCommandDomainEventIds`/`cleanupCommandDomainEvents`/`waitForDomainEventPublished` all gained an optional `dsn` parameter (defaulting to the persistent target, preserving the one full-stack test's existing behavior — it only ever reads events a real command already wrote there). `inbox-realtime.spec.ts`'s seven direct-event tests (corrected count: three "domain event polling" + four "command-event cleanup", not eight as a prior entry misstated) now resolve `requireDestructiveTestTarget()` once each and thread it through every call, including `runRealtimePublisher()` (now parameterized). The persistent target is structurally unreachable for these seven going forward — `require_destructive_test_target()` raises "persistent operational QA Postgres is reserved" before any connection, reproduced directly.

**E03-B (P2) — strict certification.** `playwright.config.ts`'s `retries: process.env.CI ? 1 : 0` corrected to an unconditional `0` — PR CI was the one place a retry-masked PASS could have silently occurred. Both configs gained a `*:certify` npm script (`test:e2e:mocked:certify`/`test:e2e:live:certify`, via `cross-env`) that sets `CALITRANS_E2E_MOCKED_CERTIFY`/`CALITRANS_E2E_LIVE_CERTIFY`, forcing `reuseExistingServer: false` even locally — a certification run never silently credits whatever a developer happened to leave running.

**E04-B (P2) — credential protection.** New `web/e2e/fixtures/python-exec.ts::runPythonSnippet()` is now the one path every python -c invocation in `qa-sample-data.ts`/`live-global-setup.ts` goes through: the DSN travels via an environment variable, never `sys.argv` (visible in a process listing for the subprocess's lifetime), and any thrown error is sanitized (`sanitizeForDiagnostics()`, a credential-pattern regex) before it can propagate into a test-failure report. `qa-sample-data.ts::runSampleData()` (the one remaining call site whose DSN-as-argv is `scripts/sample_data.py`'s own pre-existing, documented CLI contract - out of scope to redesign) still gets its failure path sanitized the same way. Verified live: the E03-A connection-refused run above never printed `qa_pw` anywhere across its full captured output.

**Executable negative controls.** New `web/tests/live-safety-negative-controls.test.ts` (17 tests, runs on every `npm test`): credential-sanitization (pure function + a forced-failure subprocess call proving the real DSN password never leaks), `requireDestructiveTestTarget` rejecting a missing env var and rejecting port 5433 even with an otherwise disposable-shaped name, `verifyEffectiveDatabaseIdentity` rejecting the `?host=` override and the SQLAlchemy/psycopg2 mismatch and an unreachable target, `verifyFastApiIsTheRealApp`/`verifySupabaseTargetIdentity` rejecting unreachable addresses and (via a real disposable local HTTP server spun up and torn down within the test) an unrelated-but-reachable responder, and both configs' zero-retries/no-reuse-under-certify settings. None of these seventeen ever connects to real infrastructure - confirmed by construction (every target is either a pure function, an unreachable port, or a disposable local server created and destroyed within the test itself).

**Regression:** `npx tsc --noEmit` clean; `npm run lint` clean; `npx vitest run` **274 passed, 26 files** (see "Documentation correction" entry below, 2026-12-05: a prior version of this line claimed 278, not reproduced by direct rerun); mocked Playwright (`npx playwright test`) **54 passed, 54 total**, zero retries; live config `--list` still discovers 21 tests across 4 files with zero execution. Backend untouched this entry (no Python file in the diff) — `pytest`/`compileall` not re-run, last green at a HEAD with no backend changes since.

**Explicitly not done:** 10D-6; any live-database/FastAPI/Supabase/production access (every verification above was exercised only against rejection paths — unreachable addresses, deliberately-wrong values, a disposable local dummy server created and destroyed within the test run); regulatory activation; PR #19 changes; push or merge — local commit only.

**Disposition. PASS** for E03-A, E03-B, E04-A, E04-B. 10D-5D PASS (independent, recorded, not re-verified by this entry). E01/E02 remain PASS, untouched. `TECH_DEBT.md` #14–#16 remain closed. 10D-6/production/regulatory remain untouched.

## Phase 10D-5E bounded remediation after independent HOLD at 970d9cb

Baseline: `970d9cb2124b59274eee365fc651d6a73c0d99e5`. Independent 10D-5E and full 10D-5 acceptance are HOLD. 10D-5D, E01/E02, D01-D07 and TECH_DEBT #14-#16 retain closure.

- E03-A (P1): synthetic HTTP responders passed with an unrelated FastAPI row and non-PostgREST body. The latter received a synthetic service-role credential before authentication of the destination. The preflight also required a persistent QA identity, excluding a verified disposable database. Require consistent effective routing, exact seeded identity and marker, and project-authenticated transport before privileged requests.
- E04-A (P1): guarded disposable insert/update/delete worked, but the same operations worked after dropping the verification token and omitting the DSNs. A synthetic subprocess interception showed the persistent-shaped fallback without connecting. Enforce disposable verification on the connection used for each applicable write.
- E03-B (P2): the no-retry/no-reuse certification settings passed. The Ubuntu frontend job has no Python environment for the new Vitest tests. A missing-interpreter negative control reproduced ENOENT. One test assumes the persistent QA address will not answer. Provision interpreter and dependencies, and remove that assumption.
- E04-B (P2): sample-data subprocess argv contained the synthetic credential, and a standalone synthetic password survived subprocess error sanitization. Supply explicit secret input outside argv, with no ambient DATABASE_URL fallback, while retaining CLI safety checks.

Scope: these four findings only. Permitted execution uses synthetic negative controls and verified, run-specific disposable infrastructure. No persistent QA, production, 10D-6, regulatory activation, PR #19 changes, push or merge.


### Implementation and local verification

- **E03-A:** One canonical disposable DSN feeds the Python routing and marker guard. Conflicting overrides and libpq routing controls fail before connecting. FastAPI search must return the exact seeded ID and full subject, including a random suffix withheld from the query. Supabase preflight and publisher require the authorized HTTPS loopback origin, certificate pin and explicit key. The preflight matches the event ID, dataset and synthetic marker.
- **E04-A:** Each direct write uses the SQLAlchemy connection that checked the marker. The sample-data CLI also verifies inside each disposable write transaction. Negative controls invoked insert, update and delete with omitted configuration, missing/wrong token and a persistent-shaped target.
- **E03-B:** The PR frontend job installs Python 3.11 and hash-locked dependencies. Local CI-mode Vitest used an interpreter resolved from PATH and passed 274 tests in 26 files. The PR workflow parses and the strict mocked command passed 54/54 with a fresh server, four workers and zero retries. Live discovery found 21 tests in four specs.
- **E04-B:** The actual seed command was intercepted with a synthetic DSN. It used stdin, the secret was absent from argv, and standalone raw and percent-encoded passwords in the forced diagnostic were redacted. A real subprocess covered embedded forms and backend CLI tests covered explicit stdin and refusal to use ambient DATABASE_URL.

TypeScript and ESLint passed. The targeted database guard, sample-data and publisher regression passed 138 tests. The full hash-locked dependency install succeeded in a clean Linux Python 3.11 container and imported pandas, SQLAlchemy and psycopg2. The complete lock includes Linux-only uvloop, so the separate Windows 3.11 safety run used the relevant hash-locked dependency subset. The first cold run exceeded the 15-second safety-test budget while loading Python dependencies. With a 60-second per-test budget the rerun passed all 13 controls. The hosted PR job was not dispatched. No live browser certification or 10D-6 was run.


A new PostgreSQL 17 Docker instance bound only to loopback had a dedicated volume. The harness verified it was empty before installing the guard marker and running migrations. Real FastAPI authenticated the synthetic dispatcher and found the exact seeded ID and nonce-bearing subject. The synthetic HTTPS gateway looked up the event in that same database. A wrong TLS pin resulted in zero HTTP requests, and an authenticated gateway response with an unrelated row was rejected. On the permitted path, fixtures inserted, updated, read and deleted disposable rows. The real worker published an event through the pinned HTTPS transport, and PostgreSQL recorded it as published. The harness removed its Docker instance and volume. Supabase was represented by a synthetic TLS/PostgREST and broadcast responder.

**Local remediation PASS** for E03-A/B and E04-A/B. Independent 10D-5E and full 10D-5 engineering acceptance remain pending. The prior 10D-5D, E01/E02, D01-D07 and TECH_DEBT #14-#16 closures stand.

---

## Phase 10D-5D — independent closure (recorded, 2026-12-04)

Records the independent acceptance verdict for 10D-5D (local D01–D07 remediation, HEAD `22e2298`) that was given as a standing instruction before the two "10D-5E" entries above began, and carried forward unmodified through both of them: **10D-5D PASS** at HEAD `b02a6f254dd25e39bc2b369d5440a6c98e5c27dd`, recorded at the start of the "four confirmed blockers remediated" entry ("Independent verdict recorded per instruction before touching anything: **10D-5D PASS**..."), and reaffirmed unretouched at that same entry's own disposition line ("10D-5D PASS (independent, recorded, not re-verified by this entry)"). This entry supplies the dedicated closure record 10D-5D lacked — matching the shape of 10D-5C's own "engineering closure — independently verified" entry above — and is not a new review. No 10D-5D code, test, or doc was re-examined to produce it.

**Disposition. CLOSED — PASS**, independently verified (Codex), certified HEAD `b02a6f254dd25e39bc2b369d5440a6c98e5c27dd`. Supersedes the HOLD recorded in "Phase 10D-5D remediation (D01–D07)" above. Not reopened by any 10D-5E entry.

---

## Phase 10D-5E — independent closure at HEAD `81f8d69` (Claude independent review, 2026-12-04)

Independent review of the "four confirmed blockers remediated" entry's implementation (E03-A/E04-A P1, E03-B/E04-B P2) and the bounded correction that followed it (baseline `970d9cb`, landing at `81f8d69a5205aa71468ef289d077848b3798fcb1`). Confirmed against the diff and the regression evidence already recorded above, not re-derived:

- **E03-A/E04-A (P1):** effective-target verification routes through `db_client.py`'s existing `require_disposable_qa_target()`/`require_destructive_test_target()` mechanism (already covered by `tests/test_destructive_database_guard.py`/`tests/test_database_url_safety.py`), not a hand-rolled equivalent. Of the four live-captured negative-control runs recorded above, three (no opt-in; `?host=` override; SQLAlchemy/psycopg2 identity mismatch) failed closed **before any network access** — pure DSN parsing/validation, no socket opened. The fourth (opt-in, correct identity, nothing listening) is a **network-level rejection**: a real TCP connection attempt was made and refused (`ECONNREFUSED`/`psycopg2.OperationalError: Connection refused`), not a pre-network check — see the "Documentation correction" entry below (2026-12-05) for why this file's own earlier phrasing ("each failed closed before any write or network access") overstated that fourth case. `grep -c qa_pw` against the full captured output of that connection-refused run returned `0`.
- **E03-B (P2):** `retries` is unconditionally `0` in both Playwright configs (no CI-only exception); the `*:certify` scripts force `reuseExistingServer: false`; the PR frontend CI job provisions Python 3.11 and hash-locked dependencies so the new Vitest safety tests have an interpreter in CI.
- **E04-B (P2) — credential protection, explicitly confirmed:** the sample-data CLI invocation supplies the DSN via **stdin**, not `argv` — confirmed by the recorded subprocess interception showing the secret absent from the process argument list — with no ambient `DATABASE_URL` fallback, and both raw and percent-encoded password forms are **redacted from the forced diagnostic output**, verified against a real subprocess, not a mock. `python-exec.ts::runPythonSnippet()` carries every other `python -c` DSN via an environment variable (never `argv`) and sanitizes any thrown error through `sanitizeForDiagnostics()` before it can reach a test report.
- **Executable negative controls:** `web/tests/live-safety-negative-controls.test.ts` (17 tests) exercises every rejection path above without ever touching real infrastructure — confirmed by construction (pure functions, unreachable ports, or a disposable local server created and destroyed within the test).
- **Regression at this HEAD:** `npx tsc --noEmit` clean; `npm run lint` clean; `npx vitest run` 274 passed/26 files (corrected 2026-12-05, see below); mocked Playwright 54/54, zero retries; live config `--list` discovers 21/21 with zero execution. Backend untouched by this diff (no Python file changed) — the last-recorded `pytest` result (1,690 passed/208 skipped) stands; no backend regression is possible from a frontend/doc-only change.

No new finding surfaced. The prior entries' own "Local remediation PASS" is upgraded to independent closure on this evidence — no code was re-touched to produce this disposition.

**Disposition. CLOSED — PASS**, independently verified (Claude), certified HEAD `81f8d69a5205aa71468ef289d077848b3798fcb1`. `TECH_DEBT.md` #14–#16 remain closed, untouched. 10D-6 live/transport certification and production/regulatory activation remain outside this entry's scope and **HOLD**.

---

## Full 10D-5 engineering disposition (2026-12-04)

With 10D-5A, 10D-5B, 10D-5C, 10D-5D, and 10D-5E each independently closed — PASS — and no confirmed P1/P2 finding outstanding against any of them:

**Full 10D-5 engineering gate: PASS.** Certified HEAD `81f8d69a5205aa71468ef289d077848b3798fcb1`. This is an engineering-acceptance disposition only — it certifies the mocked-evidence implementation across 10D-5A–E, not a production release and not 10D-6's live/transport certification, both of which remain **HOLD** pending real QA-Postgres/FastAPI/Supabase execution, human sign-off, and regulatory activation. D01–D07 and `TECH_DEBT.md` #14–#16 retain closure, untouched by this declaration.

---

## Documentation correction (2026-12-05)

Doc-only pass, no code touched, requested to fix recording errors in the two 10D-5E entries above ("four confirmed blockers remediated" and the independent closure at `81f8d69`). Does not reopen or re-touch the **Full 10D-5 engineering gate: PASS** disposition above — nothing here contradicts that verdict; it corrects how two pieces of evidence for it were recorded.

- **Vitest count corrected: 278 → 274 passed, 26 files.** Both entries' "Regression" lines claimed `npx vitest run` **278 passed, 26 files** (261/25 prior + 17 new). Reran `npx vitest run` at current HEAD (`3e38658`, no Vitest-covered file changed since `81f8d69`): **274 passed (274), 26 passed (26)** — reproduced directly, not assumed. 278 was never reproduced; 274/26 is now the recorded figure in both corrected lines above.
- **Safety controls (13) and Python-side targeted remediation tests (138) were already recorded correctly** in the "E03-B"/"E04-B" PR-CI paragraph above (Linux Python 3.11 container run: "the targeted database guard, sample-data and publisher regression passed 138 tests" / "the rerun passed all 13 controls") — no change needed to those two figures.
- **`db_client.py`'s actual change (`970d9cb` → `81f8d69`, 25 insertions/8 deletions) recorded precisely:** `require_destructive_test_target()` previously verified the disposable-database marker on one connection, returned an identity string, and closed that connection — any caller then opened a **separate, unverified** connection to do its actual write, a verify-then-use gap (this is what E04-A's finding meant by "the same operations worked after dropping the verification token"). The fix adds `verified_destructive_test_connection()`/`verified_destructive_test_transaction()` (new `@contextmanager` functions) that **yield the same connection used to check the marker** for the caller's write — the connection is "pinned": verification and write happen on one connection, not two, closing the gap. `require_destructive_test_target()` itself is kept as a thin wrapper over `verified_destructive_test_connection()` for existing callers that only need the identity string.
- **Pinned-connection usage, concretely:** `scripts/sample_data.py` gained a `--disposable-test` flag; when set, `seed()`/`cleanup()` take a `transaction` callable defaulting to `verified_destructive_test_transaction(database_url)` instead of a bare `engine.begin()` — the write transaction *is* the verified connection. Without `--disposable-test`, behavior (and risk surface) is unchanged from before `81f8d69`.
- **Exact seeded-record verification, concretely (not "a 2xx" or "a non-empty result"):** `live-global-setup.ts::verifyWorkItemIdentity()` requires FastAPI's search response to contain an item whose `id` **and** `source_subject` (including a random 16-byte hex suffix generated per run and withheld from the search query) match the row just seeded — a wrong-database FastAPI instance returning any other non-empty result still fails this check. `verifySupabaseTargetIdentity()` requires Supabase's REST response for the seeded event `id` to also match `aggregate_id === dataset` and `payload.dataset_id === dataset && payload.synthetic === true` — again an exact-match check against the just-written row, not a bare success status.
- **Synthetic Supabase gateway testing vs. actual Supabase Realtime certification — distinguished explicitly, since the two entries above did not consistently separate them:**
  - `web/e2e/fixtures/live-targets.ts::readSupabaseRow()`/`supabaseTarget()` is written to call a **real** Supabase project over HTTPS with TLS certificate pinning (`checkServerIdentity` against `CALITRANS_E2E_SUPABASE_CERT_SHA256`) — this code path is capable of real Supabase REST access, it is not itself a mock.
  - However, **no run recorded in either 10D-5E entry above ever reached a real Supabase project on a passing path.** The local/live-captured runs (four Playwright invocations under "E03-A (P1)") exercised only rejection paths — no opt-in, a bad `?host=` override, an identity mismatch, and an unreachable target — none of which get far enough to contact Supabase at all. The one run that exercised the success path end-to-end (the Linux-container PR-CI entry, "138 tests"/"13 controls" paragraph) explicitly used "a synthetic TLS/PostgREST and broadcast responder" standing in for Supabase, per that paragraph's own closing summary — a disposable local HTTPS server impersonating the Supabase REST contract, not the genuine Supabase project or its Realtime (websocket broadcast) service.
  - **Net effect: zero evidence in this document shows genuine Supabase Realtime (live websocket broadcast, cross-window/worker-to-UI delivery) being exercised anywhere in 10D-5E.** That remains explicitly 10D-6 scope, consistent with both entries' own "Explicitly not done: ... any live-database/FastAPI/Supabase/production access" / "No live browser certification or 10D-6 was run" disclosures — this correction makes that gap unambiguous rather than leaving it inferable only from reading both paragraphs together.
- **Network-rejection claim corrected:** the independent-closure entry's bullet summary stated the four negative-control runs "each failed closed before any write or network access." Reproduced via `db_client.py` read above: three of the four (no opt-in; `?host=` override; SQLAlchemy/psycopg2 mismatch) are pure parse-time rejections in `_enforce_qa_database_safety()`/`require_disposable_qa_target()` — no socket is opened, confirmed by reading `db_client.py`'s own `make_url()`-based checks. The fourth ("everything correct but nothing listening") is **not** a pre-network rejection — a real TCP connect was attempted and the kernel/stack returned `ECONNREFUSED`; that is network access that failed, not an absence of network access. The bullet in the independent-closure entry above has been corrected in place to separate these two cases.

No code, test, or application behavior was changed to produce this entry. **Full 10D-5 engineering gate: PASS** (declared above, HEAD `81f8d69a5205aa71468ef289d077848b3798fcb1`) stands unmodified. 10D-6 live/transport certification and production/regulatory activation remain **HOLD**, unchanged.

## Phase 10D-6 — proposed live certification plan

**Disposition: HOLD, pending owner approval.** Planning baseline `ad7de96df979154a074a07fa48bc108e46401584` on `phase-10d-owner-operator-management`. Draft PR #27 records three green hosted checks (backend, frontend, and mocked Playwright). Full 10D-5 engineering acceptance is closed. Approval for this plan would scope a separate execution pass. Production release and regulatory activation retain their own gates.

### Inventory at the planning baseline

| Area | Reuse and limitations |
| --- | --- |
| Disposable PostgreSQL | The 10D-4R3 runbook records fresh loopback PostgreSQL 17, independent empty-instance verification, a run-specific `calitrans_disposable_<32 lowercase hex characters>` database, and a matching singleton `calitrans_test_guard.identity` token. Reuse `scripts/run_migrations.py`, the migration suite's bootstrap, `scripts/verify_schema.py`, and the existing enrollment, compliance, assignment and dispatch-concurrency tests. Some fixtures truncate or recreate tables. Keep their database separate from the browser database and run those suites serially. |
| Safety and fixtures | Reuse the root pytest guard, `db_client.py` routing/identity checks and pinned destructive-test transactions, and the live fixtures under `web/e2e/fixtures/`. `scripts/sample_data.py` already supports guarded seed, validate and cleanup, with dataset markers and disposable-mode DSN via stdin. It seeds legacy assignments and refuses to seed with owner-operator features enabled. Its cleanup covers its own rows, with command-event cleanup handled separately where implemented. Use it for the existing binding and legacy specs. Use supported commands and narrow fixture setup for 10D data. |
| Browser, API and auth | The live config and `test:e2e:live:certify` already provide opt-in, real FastAPI login, exact seeded-record binding checks and a fresh Next.js server with zero retries. Existing live Inbox, attachment and Realtime specs provide transport and isolation patterns. The owner-operator and assignment specs are mocked. The PostgreSQL-backed owner-operator integration tests exercise commands and constraints, with some HTTP cases using in-process `TestClient`. Reuse the application session login and user bootstrap pattern for disposable manager, dispatcher and accounting users. |
| Supabase and queues | `supabase/config.toml` enables real Realtime in a local CLI stack, with TLS disabled in the checked-in configuration and the stack's database intended for broadcast infrastructure. The live global setup requires pinned HTTPS and an exact seeded `domain_events` row via PostgREST. The worker and domain-event CLIs are already implemented. The scheduled workflow uses repository secrets and can touch mailbox, SMS and other integrations. Use local one-shot commands for only the required queues. |
| Operational evidence | Existing mocked flows, QA_PREP closure entries, the testing matrix and business requirements provide expected behavior and role boundaries. The 10D-5E passing preflight used a synthetic gateway. It supplies guard regression evidence, with genuine websocket delivery and human workflow acceptance still pending. |

### A. Minimal reusable isolated harness

- **Reuse and missing work.** Use the existing 10D-4R3 database setup and live Playwright entry point. Add one short local runbook with run-owned resource IDs, bootstrap order, environment profiles, command sequence and teardown. Add a thin wrapper only for steps that need repeatable identity checking or reliable cleanup across failure. Keep the PostgreSQL integration database separate from the browser/worker database. Prefer a run-specific local Supabase stack and HTTPS/WSS gateway. The gateway must route the REST binding check to real PostgREST backed by the guarded browser database, and the broadcast and websocket endpoints to genuine Realtime in that run's stack. First verify whether the local stack can provide both bindings directly. If its default REST service stays on a separate database, point a run-local PostgREST instance at the guarded browser database behind the same gateway. Do not waive or simulate the exact row check.
- **Infrastructure and synthetic data.** Docker, PostgreSQL 17 with `btree_gist`, Python 3.11 with repository dependencies, Node/npm with lockfile, Chromium, local Supabase CLI/service images, loopback ports and a browser-trusted run certificate. Use an exact guard marker per database, a tagged binding dataset with its nonce-bearing work item and synthetic event, and run-only application session and Supabase credentials. Keep application roles in FastAPI auth with dev bypass off.
- **Executable acceptance.** Independently inspect container IDs, mounts, port bindings, database names and empty application schemas before guard creation or application migration. Bootstrap, migrate and verify schema on the correct targets. Run disposable guard controls for missing opt-in, persistent port 5433, unsafe DSN routing overrides, mismatched SQLAlchemy/psycopg2 identity and absent/wrong marker. Check that wrong API binding or certificate/REST binding fails closed. Prove unauthorized FastAPI returns 401 and the correct services return the exact seeded rows. Use the existing sample-data CLI in disposable mode for a seed/validate/cleanup round trip and verify its marker and event are absent afterward. Validate teardown after both a smoke pass and a controlled setup failure.
- **Safety and cleanup.** Start from a clean checkout free of local `.env*` and Streamlit secrets, use an explicit environment allowlist, and verify effective targets for migrations, fixtures, API, browser, worker and publisher before enabling writes. Keep PostgREST's verification route local and privileged. Keep service-role credentials server-side, use existing pinned connections for fixture writes and stdin for the seed DSN, verify TLS before privileged headers, and redact diagnostics and traces. Disable external mail, SMS, Motive, AI and remote storage integrations. Treat any unknown target, project, port, volume or credential origin as HOLD. Teardown only recorded run-owned processes, containers, networks, volumes, certificates and credentials. Verify their removal and clip retained evidence to sanitized results.
- **Completion and owner decision.** A second clean invocation must be possible from the runbook, with exact bindings, expected guard rejections, zero retries, and verified teardown. Approve the execution machine and local stack approach, including whether the extra loopback PostgREST route is acceptable if needed. Keep provisioning on HOLD if Docker, port isolation or genuine services cannot be verified there.

### B. Live driver, vehicle, compliance and assignment workflows

- **Reuse and missing work.** Run the enrollment, compliance and assignment PostgreSQL suites and dispatch-transition concurrency suite listed in 10D-4R3. Adapt the existing mocked driver and assignment scenarios into a small live spec set using the real browser API and real login. Keep narrow edge cases in the existing PostgreSQL and other regression suites, with a checklist mapping each 10D write to its acceptance evidence. Run the existing live Inbox/attachment regression and its binding fixtures in the legacy flag profile. For the 10D profile, start the API with the intended flags and keep the legacy binding seed/cleanup subprocess explicitly feature-off against the same guarded database. Run both exact binding checks against the actual enabled API and gateway, then clean up the binding dataset before creating the 10D fixture state with normal commands. Keep legacy regression runs and enabled scenario runs sequential.
- **Executable acceptance.**
  - **B1 Driver and enrollment.** Manager creates a driver with an initial enrollment, edits profile and availability, ends enrollment and explicitly re-enrolls. Check persisted versions, stable driver number, history and current vehicle state. Race a stale profile update and verify the conflict preserves the winning value. Confirm duplicate display names resolve by ID and role restrictions hold in both UI and direct HTTP requests.
  - **B2 Vehicle.** Register and replace a truck, including a same-number replacement with a new history ID. Record suitability, confirm old history stays visible and the current vehicle/version changes, and prove a stale assignment selection requires reselection.
  - **B3 Compliance.** Exercise shipped unapproved defaults first, then a synthetic approved configuration confined to this database. Create, verify, reverse and renew a record. Check effective expiry and history, optional vs. mandatory reasons, server-calculated eligibility, stale/current-version conflicts and dispatcher summary redaction. Check the lower-privilege session cannot retrieve restricted data or submit the writes.
  - **B4 Assignment.** From Dispatch Board and Load Workspace, propose with an explicit planned window, accept, advance dispatch, complete and release. Exercise decline with reason, cancellation and explicit reassignment on separate records. Race overlapping windows for the same driver or vehicle and verify one committed winner, a recoverable conflict and no partial transition. Change suitability or compliance after proposal and again before dispatch-stage release to verify eligibility rechecks at both gates. Verify the maintenance, feature-off and enforcement-off profiles separately through existing integration coverage and live smoke checks, including reads during maintenance and preservation of overlap protection. Cover DST fold/gap and boundary-adjacent windows through the existing targeted tests, with the operator-facing recovery also exercised in D.
- **Infrastructure and synthetic data.** Use A's real FastAPI, Next.js and disposable PostgreSQL with independent sessions. Seed one carrier/customer and the minimum related load records, duplicate-name drivers, an inactive driver, current and historical trucks, eligible and blocked cases, compliance dates relative to a known test date, and loads with overlapping and adjacent windows. Use fictional identifiers, reserved contact values and exact returned IDs.
- **Safety and cleanup.** Apply profile changes only to run-owned processes and configuration fixtures. Keep SMS and other side effects off and assert no outbound delivery. Check database state through guarded readback, track generated IDs and use exact-ID fixture cleanup where needed. Drop the run-owned resources at the end, including generated history, test-user data and queue rows.
- **Completion and owner decision.** All mandatory live workflows and corresponding database invariants pass with real role sessions. Report first-attempt results, retries, skips and evidence per scenario. Approve the synthetic compliance rule and role matrix for this run, including any required browser beyond the existing Chromium target.

### C. Genuine Realtime, workers and multiuser synchronization

- **Reuse and missing work.** Extend the existing `inbox-realtime.spec.ts` pattern, event polling helpers, `realtime/channels.py`, client invalidation map and worker/publisher CLI diagnostics. The existing cross-window spec uses two contexts sharing one dispatcher account. Add proof with distinct users plus correlation from the exact committed event to observed websocket frame, HTTP refetch and visible result. Reuse the compliance alert idempotency tests and publisher retry tests for lower-level failure cases.
- **Executable acceptance.**
  - **C1 Transport and assignment.** First run the existing Inbox websocket smoke against genuine Realtime in its compatible profile. In the 10D profile, subscribe two separately authenticated sessions to the relevant screens. Propose or accept in one session. Capture the exact committed `assignment.status_changed` row and drain via `python scripts/process_realtime_events.py process` with `REALTIME_ENABLED=true`. Verify topic, event ID, corresponding API refetch and current assignment/timeline in the observer without refresh, focus changes or navigation. Pause the publisher before drain to show the observer stays unchanged while the event is pending. Exercise stale decline or assignment selection in the observer and confirm a safe, explicit recovery.
  - **C2 Worker to UI.** With synthetic compliance dates exercising 90/60/30-day thresholds, run `python scripts/enqueue_compliance_alerts.py enqueue`, then `python scripts/process_worker_jobs.py process`, then the real event publisher. Correlate the specific queued job, alert rows, `driver.compliance_alerts_changed` event and manager's updated compliance view. Repeat the sweep and verify one alert per item and threshold, then renew and verify the new item's independent alert cycle. Verify an eligibility-changing edit also refreshes the authorized driver's view through its driver event. Check that broadcasts contain identifiers and allowed metadata only and that each session's refetch preserves role-based visibility.
  - **C3 Recovery.** Interrupt the run-local broadcast route for one identified event, verify the retryable state and absence of a false UI success, then restore it and process that specific event on its next eligible attempt using existing controls. Verify publication and convergence without duplicate business rows. Reconnect a disconnected browser and check recovery to authoritative state on the supported refetch path. Record which convergence came from delivery and which came from reconnect/refetch.
- **Infrastructure and synthetic data.** A's verified HTTPS PostgREST and genuine WSS stack, B's browser and worker database, two independent authenticated users, isolated queues, one dispatchable load and due/renewed compliance items. Use one-shot drains with explicit limits and bounded waits. Reuse the exact-event status polling rather than reading worker stdout as the verdict.
- **Safety and cleanup.** Seed only the selected queues and events, never dispatch the scheduled workflow or use provider secrets. Route any failure injection to the run's gateway only. Do not run inbox-fetch or outbox delivery jobs. Retain sanitized job/event IDs, transition states, frame metadata and timestamps. Close both contexts, stop processors and remove the run-owned stack and credentials.
- **Completion and owner decision.** PASS requires exact queue and event evidence, genuine websocket delivery and observer convergence, including recovery and role-safe data. A REST response, a published row or a connected badge alone is insufficient. Approve a bounded lab convergence window (proposed 20 seconds after publisher drain, separate from retry backoff) and who reviews the transport evidence.

### D. Human operational acceptance

- **Reuse and missing work.** Use the existing workspace, B/C scenario IDs and business requirements to make a short operator checklist and decision record. The missing evidence is signed observation by the people who use or own the workflows.
- **Executable acceptance.** Manager onboards a fictional operator, replaces a truck, reviews expiring compliance and explains the eligibility reasons. Dispatcher uses two simultaneous sessions to schedule and release a load, handles an overlap or stale-selection conflict, and completes a decline or reassignment with the recorded reason. Accounting verifies the approved read-only view and absence of write controls. Have the operator explain the next step after a maintenance or eligibility block and confirm the timeline identifies the actor and outcome. Capture expected result, observed result, operator, timestamp and issue disposition per item.
- **Infrastructure and synthetic data.** Prefer a time-boxed disposable demo rebuilt from the approved runbook, with independent role accounts and a small fictional dispatch board prepared for the walkthrough. Any use of persistent operational QA, including read-only access, requires separate authorization covering target, users, operations, data lifetime and cleanup. Automated certification stays on disposable infrastructure.
- **Safety and cleanup.** Restrict access to named reviewers, use fictional records and sanitized screenshots, close sessions and retire credentials and resources after the walkthrough. Any separately authorized persistent exercise must follow its own synthetic-data and scoped cleanup agreement.
- **Completion and owner decision.** Name the manager, dispatcher, accounting reviewer and final approving owner. Approve the walkthrough target and review window. Record each role's disposition and resolve blocking findings before the owner signs the combined certification verdict.

**Decision gate.** Execute A before B/C, and take B/C evidence into D. Record baseline, service versions, target verification, scenario counts, first-attempt results, failures, skips, evidence IDs and teardown per run. A missing guard, unverified binding, failed required scenario, missing genuine transport evidence, incomplete teardown or absent human acceptance keeps 10D-6 on HOLD. Any fix beyond the agreed test/runbook scope needs a separately scoped change. The broader reusable milestone environment, hosted orchestration, load/performance work, monitoring, backup/restore and cutover remain Phase 14 work. This proposal records scope only and grants no execution or release approval.

### 10D-6A owner authorization and acceptance

Approved on 2026-12-05 against `ad7de96df979154a074a07fa48bc108e46401584`. Use the current development workstation subject to readiness, run-specific disposable PostgreSQL 17, isolated local Supabase Realtime, and a verified loopback PostgREST route if required. Use only synthetic data, the existing pinned connection and disposable guards, exact service-binding checks and strict Playwright certification. Claude will independently review the implementation.

Local PASS requires independent empty-instance and resource ownership checks, authenticated FastAPI and PostgREST matches for the exact seeded database records, a genuine Realtime websocket smoke, unchanged guard enforcement, repeatable startup and verified teardown on success and controlled failure, and executable follow-on instructions. The database impact is limited to fresh run-owned infrastructure. Use the existing versioned migrations and guard bootstrap. Recovery removes only resources created by the run. Persistent QA, production, B/C/D certification, Phase 14 work, PR changes, pushes and merges are excluded.

### 10D-6A local implementation and verification

**Local PASS on 2026-12-05. Independent Claude review pending.** The [10D-6A runbook](PHASE_10D_6A_RUNBOOK.md) documents setup, the failure control and shutdown. The local runner reuses the existing migrations, schema verification, synthetic login, pinned sample-data transactions, exact FastAPI/PostgREST preflight, strict live Playwright configuration and existing Inbox event smoke. The additional components are an isolated stack lifecycle runner and a narrow loopback TLS gateway to genuine Supabase Realtime and PostgREST. No application behavior, production configuration or scheduled workflow changed.

- Docker 29.9.2, PostgreSQL 17, local Supabase Realtime v2.177.1, PostgREST v14.5, Nginx 1.28 Alpine, Python 3.11 and Chromium. Fresh empty application database and disposable marker verified independently. All 25 migrations applied. Schema verification covered 40 tables, 113 indexes and six triggers. The synthetic seed/validate/cleanup round trip removed the work-item marker and event.
- Two fresh runs passed the strict Inbox transport smoke, one worker and zero retries each. Preflight matched the exact FastAPI work item ID and nonce-bearing subject and the exact PostgREST event ID and synthetic payload. In both runs the worker published the test's `inbox.review_status_changed` event (local row ID 4), and both subscribed browser contexts updated without a refresh. Their common synthetic login is sufficient for the A transport smoke. Distinct users and 10D-specific events remain Stage C.
- Normal teardown and the intentional failure after PostgreSQL setup verified absence of the owned containers, volumes, network, app listeners and temporary credential directory. Early bring-up failed once because Realtime needed its own `realtime` schema and once because Chromium was still downloading. Both attempts removed their disposable resources before the successful runs.
- Backend compile and pytest passed with 1,691 passed and 208 skipped in the default no-database suite. The targeted safety and publisher subset passed 138 tests. Next route type generation, TypeScript and lint of the changed Playwright config passed. Vitest passed all 274 tests, including 13 live safety controls. The initial Vitest command selected system Python without repository dependencies and failed eight controls. The documented Python 3.11 environment corrected that run configuration.

10D-6B/C/D, independent 10D-6A acceptance, and release remain pending. No persistent QA or production service was used.

### 10D-6A independent acceptance

**Independent PASS at `74fc1cb328de264664feabe3f3c4fed38836635d`.** Claude completed static review and regression testing with zero confirmed P1/P2 defects. Windows/Linux incompatibility blocked that review's live execution. Independent execution on managed Linux completed the three remaining checks at the exact certified revision.

| Execution | Exit | Evidence |
| --- | ---: | --- |
| Fresh certification harness | 0 | Exact nonce-bearing FastAPI work item and exact PostgREST event matched. Genuine Supabase Realtime delivered the published Inbox event to both browser contexts. One worker, zero retries. |
| Controlled failure after disposable database setup | 1 (expected) | Run-owned PostgreSQL container, volume, network and temporary credentials were removed. |
| Fresh repeat | 0 | The same binding and transport assertions passed on a distinct disposable stack. One worker, zero retries. |

The reviewer independently observed distinct Docker networks and PostgreSQL volumes, loopback-only published ports and removal of the run-owned containers, networks and volumes. The harness verified listener and temporary credential cleanup. Both unauthenticated PostgREST HTTPS probes returned 401. The TLS private key had no group or other permission bits, and the captured logs contained no JWT, unmasked password DSN or private key. No confirmed P1/P2 defects remained.

Draft [PR #27](https://github.com/Vreza75/calitrans_tms/pull/27) was fast-forwarded from `ad7de96df979154a074a07fa48bc108e46401584` to the exact certified revision. All three hosted checks passed at the certified revision in [PR Validation run 13](https://github.com/Vreza75/calitrans_tms/actions/runs/47589255751). This documentation record is local so the PR head stays at the certified revision.

**Remaining scope:** Stage B covers live driver, vehicle, compliance and assignment workflows. Stage C covers distinct-user synchronization and compliance-worker processing. The Stage A Inbox smoke used two contexts with one synthetic identity. Stage D covers human operational acceptance and owner sign-off. Each remaining stage awaits owner authorization. Persistent operational QA, production and release remain outside this acceptance.

### 10D-6B authorization and acceptance

Owner authorized Stage B only from certified PR #27 HEAD `74fc1cb328de264664feabe3f3c4fed38836635d`. Certify the driver, enrollment, vehicle, compliance, eligibility and assignment lifecycles against real FastAPI and disposable PostgreSQL. Require guarded SQL and browser readback, stale-write and overlapping assignment controls, real synthetic role sessions and zero browser retries. Use the Stage A bootstrap and teardown and keep the destructive SQL suite on a separate disposable target. 10D-5 and 10D-6A retain independent PASS. Stage C, Stage D, persistent QA, production, push and merge are excluded.

Run the Linux commands below after the dependency setup in the [Stage A runbook](PHASE_10D_6A_RUNBOOK.md). Each invocation creates its own disposable PostgreSQL 17 instance, validates its identity and removes run-owned resources on exit.

```bash
.venv/bin/python scripts/certify_10d6a.py --stage-b-db
.venv/bin/python scripts/certify_10d6a.py --stage-b-legacy
.venv/bin/python scripts/certify_10d6a.py --stage-b
```

The browser profile checks the enabled FastAPI against the exact feature-off binding seed and cleans it up before the 10D workflow. It uses real synthetic manager, dispatcher and accounting sessions, the existing command endpoints, a narrowly scoped synthetic compliance approval, and pinned SQL for fixtures and readback. Realtime publishing and browser subscriptions are disabled for the Stage B spec. The existing legacy profile runs Inbox and attachment checks separately. The default harness and intentional failure entry points still exercise Stage A.

| Scope | Evidence in the committed tests |
| --- | --- |
| Driver and vehicle | Real profile/contact writes, stale contact rejection, availability, browser end and re-enroll, persisted separate enrollment numbers, same-number truck replacement and historical/current vehicle identities. |
| Compliance | Unconfigured and mandatory-blocked decisions, expired effective status, verify/reverse/renew, stale verification conflict, separate renewal records, role-filtered browser and API reads and a denied write. |
| Dispatch | Same-name driver identity, stale truck selection rejection, concurrent overlapping proposals with one winner and an unchanged losing load, eligibility rechecks before acceptance and operational dispatch, decline reason, cancellation and separate reproposal. Browser proposal, acceptance, dispatch progression, completion and release, persisted assignment and status history, Load Workspace timeline and accounting read-only dispatch view. |
| Narrow edge cases | Existing PostgreSQL suites cover flag combinations, maintenance, enrollment/compliance contention, overlap protection and transition concurrency. Existing unit and mocked suites cover browser scheduling details. |

#### 10D-6B local execution evidence

- Linux managed Docker 29.9.2, PostgreSQL 17, Python 3.11 and Chromium. The enabled browser run exited 0, one scenario with three workflow steps, one worker, zero retries and no skips. The final run took 20.6 seconds in Playwright. It verified exact FastAPI and PostgREST binding, one committed overlapping proposal, no losing-load assignment or projection, actual browser release with persisted completion time, durable transition history and an empty outbound queue.
- The separate PostgreSQL run passed 100 tests in 13.62 seconds, with no skips. Its enrollment, compliance, assignment and dispatch concurrency tests used a distinct disposable database. The 119 targeted Python safety and sample-data tests, 274 Vitest tests, Python compilation, Next route type generation, TypeScript and changed-file ESLint passed. Strict mocked Playwright passed all 54 tests across eight files with zero retries and excluded the Stage B live spec.
- The Stage A smoke passed with one worker, zero retries and real Realtime. Its controlled failure exited 1 as designed. The harness verified removal of run-owned resources and temporary credentials on success and controlled failure.
- Four initial Stage B attempts exited 1 before the final pass. The setup approved the compliance configuration before a change that revokes approval, one locator used the item code in place of its display label, one submit locator selected another load card, and one exploratory assertion expected a non-null `actual_start_at`. The certified application records load movement in status history and sets `actual_end_at` on completion. It leaves `actual_start_at` null in this path, an existing limitation outside the required transition and completion checks. No application change was made. The initial legacy browser run passed 12 of 13 cases, with the remaining case exposing the missing synthetic accounting login in that profile.
- The corrected feature-off legacy run exited 0 with 13 of 13 Inbox and attachment checks passed in 40.0 seconds, one worker, zero retries and verified teardown. It used the existing synthetic accounting credentials and confirmed the expected Inbox 403 responses.

**10D-6B local workflow verdict: PASS.** No confirmed P1/P2 findings in the Stage B acceptance scope. The [independent acceptance record](#10d-6b-independent-acceptance) below records the separately reproduced results.

#### 10D-6B independent acceptance

**Independent PASS at `54c6015eb7716016b4bf0125c86a624601ff51bc`.** The reviewer carried forward independent Stage A evidence at `74fc1cb328de264664feabe3f3c4fed38836635d` and ran the three documented Stage B commands on Linux with Python 3.11, PostgreSQL 17 and Chromium.

| Mode | Exit | Independent result |
| --- | ---: | --- |
| `--stage-b-db` | 0 | 100 passed in 13.60 seconds. One Starlette TestClient deprecation warning. |
| `--stage-b-legacy` | 0 | 13 passed in 45.6 seconds, including the feature-off Inbox, accounting denial and attachment checks. |
| `--stage-b` | 0 | One live Chromium scenario with three workflow steps passed in 21.9 seconds. |

All three commands passed on the first invocation without skips. Both browser runs used one worker with zero retries and verified exact FastAPI and PostgREST binding. Each run had its own initially empty loopback PostgreSQL instance, guard token, data volume and network. The harness verified teardown of the run-owned resources, listeners and temporary credentials. Independent Docker inspection found no run-owned resources remaining.

The live runs and PostgreSQL suite verified enrollment and vehicle history, compliance renewal and role-filtered access, eligibility rechecks, assignment lifecycle, stale-write rejection and overlap protection. No P1/P2 findings were confirmed. A guarded read-only query confirmed the released assignment retained a null `actual_start_at` and a populated `actual_end_at`. The required transitions, completion, release and durable history passed. The lifecycle requirements specify no transition that sets `actual_start_at`. This remains a nonblocking Stage B limitation.

Draft [PR #27](https://github.com/Vreza75/calitrans_tms/pull/27) was fast-forwarded from the certified Stage A revision to the exact certified Stage B commit. [PR Validation run 14](https://github.com/Vreza75/calitrans_tms/actions/runs/47593969692) passed backend and frontend static/unit checks on attempt 1. Mocked Playwright had 53 passes and one failure during attachment-test setup. The expected Inbox heading did not appear within five seconds. Attempt 2 at the same SHA passed 53 tests and failed a different case, `inbox.spec.ts:108`, when the Close button did not appear within five seconds during the read-only role check. The hosted mocked browser check failed on both attempts. The independent live Stage B verdict remains PASS. This documentation record is local to preserve the exact remote PR HEAD.

The [Stage C record](#10d-6c-local-certification) tracks the follow-on engineering certification. Stage D human operational acceptance and owner sign-off await separate authorization. Persistent operational QA, production, regulatory activation and merge remain outside this acceptance.

#### Mocked Inbox navigation readiness correction

Independent review accepted `2673268cca4a986a917189cb48171f6078481d5e`, a direct child of the certified Stage B revision. In both failures in [PR Validation run 14](https://github.com/Vreza75/calitrans_tms/actions/runs/47593969692), Playwright opened the protected Inbox route before the login session finished initializing. The traces and error contexts showed the app returning to sign-in before the Inbox requests ran. The attachment case received a login HTTP 200 without a subsequent `/me` request. The read-only role case had no completed login response.

The correction waits for the authenticated redirect to `/app/loads` before opening the protected Inbox routes in the two affected Playwright specs. The authorization and attachment-security assertions are preserved. Independent review passed 54/54 strict mocked tests and 120/120 repeated focused cases on a prebuilt Next.js server with four Chromium workers and zero retries. No defects were confirmed.

[PR #27](https://github.com/Vreza75/calitrans_tms/pull/27) was fast-forwarded to the exact accepted correction and remains open and draft. [PR Validation run 15](https://github.com/Vreza75/calitrans_tms/actions/runs/47596901790) passed all three hosted checks at this exact SHA on attempt 1: backend compile and pytest, frontend TypeScript/ESLint/Vitest, and mocked Playwright. Stage A and B retain independent PASS, and the released assignment's null `actual_start_at` remains a nonblocking Stage B limitation.

### 10D-6C local certification

Certified baseline and current draft PR #27 HEAD `2673268cca4a986a917189cb48171f6078481d5e`. Stage A and B retain independent PASS. Stage C uses the existing disposable harness, separate synthetic manager and dispatcher identities, and real FastAPI, PostgREST, Supabase Realtime and Chromium. Stage B's null `actual_start_at` remains a documented nonblocking limitation.

| Existing contract | Producer and payload | UI subscription and authoritative read |
| --- | --- | --- |
| `assignment.status_changed` | Assignment commands emit transactionally for proposal and lifecycle changes. `driver_assignment` aggregate with assignment, load and enrollment IDs and status. | `loads` collection on Dispatch Board and Load Workspace. Invalidation covers load lists, detail, timeline and assignment history. |
| `driver.eligibility_changed` | Driver, enrollment and compliance mutations emit a driver ID and eligibility boolean snapshot. | `drivers` collection on the driver workspace. Eligibility and compliance refetch through FastAPI with role-filtered projections. |
| `driver.compliance_alerts_changed` | `compliance.check_expirations` worker invokes the sweep and commits an empty metadata object for each affected driver. | Same driver invalidation, including the manager-only expiration alert query. The dispatcher can receive the invalidation frame and receives HTTP 403 on the restricted read. |

The producer command enqueues one daily job. The actual worker CLI processes it once per invocation, and the sweep deduplicates per item ID and threshold. Assignment commands write directly to the durable domain-event queue. The separate Realtime publisher delivers those events, as well as the compliance events, over the same pinned gateway. The browser uses anonymous Realtime invalidations and authenticated FastAPI authorization. No broker-side role separation or missed-frame replay is part of this contract.

Run `.venv/bin/python scripts/certify_10d6a.py --stage-c` using the [disposable runbook](PHASE_10D_6A_RUNBOOK.md#stage-c-distinct-user-realtime-and-compliance-worker). Run-local synthetic approval and an isolated repeat sweep exercise the idempotency and renewal thresholds. The worker restart fixture uses the normal claim operation and the existing reclaim option.

**Execution evidence.** The first Stage C invocation exited 1 because the spec tried to read an unfiltered browser response across navigation. The second exited 1 because the restrictive umask prevented the gateway worker from seeing the fault sentinel. Both attempts verified teardown. The third fresh invocation exited 0 with one Chromium scenario, one worker, zero Playwright retries, and no skips (46.7 seconds for the scenario, 52.1 seconds in Playwright). The wrapper verified exact FastAPI/PostgREST binding, run-owned resource removal, stopped listeners and removal of temporary credentials.

- Load 9 and assignment 1 committed acceptance at the expected version. Event 12 remained pending after the gateway returned a failure and the observer stayed on the prior state. A new one-shot publisher invocation processed it when the persisted backoff elapsed. Both browser sockets received its exact ID and allowlisted metadata, and the manager's open assignment history updated through the authenticated API refetch. Repeating acceptance and the publisher produced no duplicate assignment event. A stale decline was rejected.
- Daily job 3 generated exactly the 30/60/90-day alert rows for the original CDL item. Both sockets observed driver 7's event 13 with empty metadata. The manager's active alert query refetched those exact thresholds and item ID. The dispatcher received the invalidation but had no alert rows in the UI, and restricted alerts and history returned HTTP 403. After rejection, event 14 caused an authorized dispatcher refetch returning only the expected compliance summary, and the screen showed the ineligible decision.
- Duplicate daily enqueue kept one job. A separate repeated sweep created no duplicate alert or alert event. The renewal sweep was claimed using the real repository operation and left unfinished by the fixture. A new worker invocation reclaimed and completed that exact job through the existing CLI option. The old and renewed items retained separate 30/60/90-day sets and the expected supersession link. Event 17 was published while the manager tab was away. Returning that same authenticated tab to the workspace opened a fresh websocket subscription and read both alert cycles from FastAPI. No outbound records were created.
- Browser recovery used a same-tab disconnect and remount. Missed-frame replay and a refetch triggered solely by an in-place socket resubscribe were not demonstrated. The assignment observation exercised Dispatch Board assignment history. The original run covered Dispatch Board assignment history. The dedicated Timeline refetch is covered in the C1 follow-up below. Acceptance does not create a Load Workspace timeline entry. The existing invalidation-map and hook tests cover query routing. The worker crash fixture demonstrates reclaim of an already committed claim, without killing a live worker process.

Targeted Python publisher, event, worker and sample-data regressions reported 104 passed and 10 database-gated skips without a database. The disposable Stage B database regression passed 100 tests with the existing Starlette deprecation warning. The controlled failure after DB creation exited 1 as designed and verified cleanup. The targeted frontend Realtime and live safety tests passed 34 tests, and changed-file ESLint and TypeScript checks passed.

The default Stage A transport smoke and enabled Stage B browser regression both passed on their first invocation after the Stage C changes (12.5 and 22.6 seconds in Playwright). Both verified teardown with zero retries. Mocked certification discovery retained 54 tests in eight files. A final Docker and temporary-directory inspection found no certification resources remaining.

**Local Stage C verdict: PASS.** No confirmed P1/P2 product findings. Independent Stage C review and separately authorized Stage D human acceptance remain pending.

#### C1 dedicated Load Workspace Timeline evidence

Baseline `9e2a74a99cd232a73fe987f62be61fd925884b4e`. Independent static review reported zero P1/P2 findings, with 1,691 backend, 274 Vitest and 54 strict mocked Playwright passes. The approved C1 case permits either proposing or accepting. This distinction matters for the Timeline.

The Load Workspace subscribes to `loads`. The `assignment.status_changed` handler invalidates the load's Timeline query. `TimelineTab` renders the paginated FastAPI result, whose repository reads `status_events` and `dispatch_messages`. Acceptance updates `driver_assignments` and emits the domain event without adding a Timeline row. A proposal that changes the driver or truck also updates the load projection. The canonical `DispatchDatabaseClient.update_row_fields` writes the resulting driver/truck change audit to `status_events`, even with the same load status. That audit is existing product behavior and provides a visible proposal consequence in the dedicated Timeline.

The live spec opens the empty Timeline in the manager session before the dispatcher proposes. It verifies the committed proposed assignment, exact event and status audit, and checks that the observer remains unchanged before publishing. The pinned test publisher then drains only the proposal event so its sibling load events cannot account for the Timeline refetch. The spec checks the exact frame in both sessions and matches the refreshed API row and rendered audit details to PostgreSQL. The existing acceptance, recovery, compliance and role checks still run. No lifecycle Timeline entries or application behavior were added.

Reproduce with `.venv/bin/python scripts/certify_10d6a.py --stage-c`.

**C1 follow-up local PASS.** The first disposable invocation exited 0 with one Chromium worker, zero Playwright retries and no skips. The live scenario took 45.7 seconds (52.5 seconds in Playwright). Run-local load 9, assignment 1, proposal event 9 and status audit 1 correlated the initially empty Timeline to the rendered driver/truck audit after the exact broadcast. The existing checks also passed for recovered acceptance event 12, compliance job 3, alert events 13 and 17, and eligibility event 14. The wrapper verified exact FastAPI/PostgREST binding, removal of listeners and run-owned resources, and temporary credential cleanup. Final inspection found no remaining certification containers, networks, volumes or temporary directories. TypeScript and changed-file ESLint passed. No new P1/P2 findings. Stage A/B retain independent PASS.
