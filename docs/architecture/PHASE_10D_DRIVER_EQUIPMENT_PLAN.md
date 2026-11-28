# Phase 10D — Owner-Operator Management and Compliance (Next.js/FastAPI)

**Revision note (2026-11-27, architecture-review pass):** this plan was
first revised from "Driver and Equipment Management" to "Owner-Operator
Management and Compliance" after an initial business-discovery session,
revised again after a second session that resolved the ten structural open
questions the first pass left standing (RESOLVED-1 through RESOLVED-10,
`BUSINESS_REQUIREMENTS.md`), and revised a **third** time after an
architecture review of that resolution (findings D-01 through D-06, plus
three additional dispositions) caught real design defects before any
migration was drafted: a backfill that would have silently reactivated
historical/inactive drivers, a driver-identity resolution scheme that
relied on ambiguous name matching, an eligibility check with a
check-then-act race, and an all-day default assignment window that would
have broken CaliTrans' confirmed multiple-moves-per-day workflow. All four
are corrected in this revision — see `BUSINESS_REQUIREMENTS.md` §12 for the
business-level disposition of each finding. **CaliTrans currently
contracts 10 owner-operators (growth target 25).** Task 1's audit is
unchanged from the first revision. Task 2 (design) is corrected throughout
per the review findings; Task 4 (development plan) reflects six bounded
subphases (10D-0 through 10D-6) with one new cross-subphase dependency
(10D-4's enforcement cannot activate in production before 10D-5's planned-
window UI ships, per finding #8). This document is **planning only** — no
migration SQL is drafted or run, no application code is written, no
production system is touched, no database is accessed or modified, PR #19
is untouched, and nothing in this phase is pushed or merged.

**Base:** `origin/master` @ `978ce8a` (Phase 10C merged, PR #26; PR #19 untouched).
**Mission:** give dispatcher/manager/admin a Next.js surface to manage owner-operator identity, their truck (with replacement history preserved), and the compliance/assignment rules that gate dispatch — replacing the only existing admin surface for this data, and closing a compliance/assignment-safety gap that exists in no form today.
**Out of scope (explicit exclusions, unchanged by this pass):** fleet maintenance/repair/depreciation (permanently out of scope per business rule — `BUSINESS_REQUIREMENTS.md` §1.3/§3.2); Motive integration itself (Phase 11); SMS/communications delivery and the driver-facing secure-link mechanics themselves (Phase 12, per RESOLVED-6); AI/dispatcher-feedback work; QuickBooks integration; chassis/container tracking (Phase 10G, per RESOLVED-7); any Streamlit deletion beyond what Task 3 classifies. **Streamlit is obsolete and is not treated as a required production fallback for this phase or any later one** (`BUSINESS_REQUIREMENTS.md` §11.11) — see `PRODUCTION_READINESS.md`'s revised rollback section.

---

## Task 1 — Current State Audit (unchanged from prior revisions)

### 1. Already available in Next.js / FastAPI
- `application/drivers/models.py::ActiveDriver` — 3-field DTO (`driver_name`, `phone`, `truck_number`) for the Dispatch Board assignment dropdown only.
- `application/drivers/queries.py::list_active_drivers()` — thin wrapper over `services/driver_roster_service.py::list_active_drivers()`, filters `status = 'Active'`, read-only, no permission check at this boundary.
- `api/routers/drivers.py::GET /drivers/active` — the only driver API endpoint that exists. Gated `READ_LOADS` (dispatcher/manager/admin/accounting).
- **`api/routers/loads.py::assign_driver_endpoint` → `application/loads/commands.py::transition_load` → `services/dispatch_transition_service.py::apply_transition`** — the Next.js-facing driver-assignment write path, and the **only** one `api/routers/loads.py` ever calls (confirmed by reading the full router file, 10D-1 pass):
  - Runs inside a single `with transaction() as conn:` block with a `SELECT ... FOR UPDATE` row lock on the target `loads` row.
  - Already implements optimistic concurrency via `expected_driver`/`expected_truck` parameters, compared against the row's current values read under that same lock — a mismatch raises `ConflictError` (409).
  - Already enforces `Permission.DISPATCH_TRANSITION` before any read/write.
  - Writes `loads."Driver Name"` / `loads."Truck Assigned"` and emits a `load.assignment_changed` domain event, all inside that one transaction.
  - **What it does not do today:** no compliance-eligibility check, no overlap/conflict check against any other assignment for that driver.
- **Second confirmed write path, Streamlit-only (10D-1's write-path audit — this was flagged as unverified in the prior draft and is now confirmed real):** `application/dispatch/commands.py::update_dispatch_assignment` — a driver/truck/chassis-only write with **no status change**, called only from `pages_app/dispatch_board.py`'s "Save Status Update" button for loads already past the pre-dispatch stage. It does **not** call `apply_transition` at all — it goes directly to `db_client.py::DispatchDatabaseClient.update_row_fields(..., expected_updated_at=...)`, a single conditional `UPDATE ... WHERE id=:id AND updated_at=:expected` statement with no preceding `SELECT ... FOR UPDATE`. Different concurrency shape (timestamp-compare-on-write, not lock-then-validate-then-write) from `apply_transition`'s. **This is a second, currently-unprotected driver-assignment write path that 10D-4's safeguards must also reach** — see Task 1 §9 and the write-path disposition in `docs/architecture/PHASE_10D_1_QA_PREP.md`.
- **Third, older, explicitly-known-gap write path:** `application/dispatch/commands.py::apply_legacy_status_update` — the pre-dispatch "legacy status tab"'s single `update_row_fields` call, bundling status + driver/truck/chassis + notes in one write, explicitly documented in its own docstring as predating Phase 5B's `validate_transition()` convergence and "not fixed here." Called only from `pages_app/dispatch_board.py::_render_legacy_status_tab`. A third place driver/truck can be written from, with the weakest validation of the three.
- `tests/test_application_drivers_queries.py`, `tests/test_api_drivers.py` — cover only the one active-drivers endpoint. `tests/test_dispatch_transition_service.py`, `tests/test_dispatch_transition_concurrency.py`, `tests/test_driver_assignment_concurrency.py` cover `apply_transition`'s and `update_dispatch_assignment`'s existing concurrency/atomicity behavior — both already have **real-Postgres** concurrency tests today, gated behind `MIGRATION_TEST_DATABASE_URL` (see `PHASE_10D_1_QA_PREP.md` §D for the full mechanism) — this convention is reused, not invented, for 10D's own concurrency tests.

### 2. Reusable application layer
- `application/admin/commands.py::create_driver(actor, driver_name, carrier_id=None, phone="", email="", truck_number="")` — the one *authorized* driver-write path (`Permission.MASTER_DATA_EDIT`, manager/admin only). Insert-only, no update, 5 of the `drivers` table's ~19 columns.
- `admin_pages.py::render_drivers_admin(principal)` — the live, routed Streamlit UI calling the command above.

### 3. Confirmed finding: a second, richer, but dead driver-write implementation exists
- `pages_app/admin.py::_upsert_driver()` writes the **full** `drivers` column set via raw `db_client.execute()` — no `AuthenticatedActor`, no `require_permission` call. Unreachable from the live app (no import site anywhere), yet has received a live security patch in the past (`BACKEND_BOUNDARY_PHASE_1.md`). See `TECH_DEBT.md` #1.
- `tests/test_direct_mutation_scanner.py` does not catch this pattern (regex covers `update_row_fields|add_row|attach_file_to_row|apply_transition|send_sms`, not raw `execute()`).

### 4. `drivers` table schema (full column set, `database/schema.sql` + `database/drivers_master_data_migration.sql`)
```
id, carrier_id, driver_name, phone, email, truck_number, created_at,
dashcam_number, connector_type, driver_license, dob, license_plate, vin,
truck_year, truck_make, truck_weight, truck_value, hire_date,
motive_id, motive_password (write-path already retired, column not dropped),
status, notes, updated_at (trigger-maintained)
```
No separate equipment/trailer/chassis table exists. `carriers` table (`mc_number`, company contact fields) exists and `drivers.carrier_id` references it — **retained, unchanged, per RESOLVED-4**.

### 5. Authorization model (`application/auth/permissions.py`)
- `Permission.MASTER_DATA_EDIT` — manager/admin only, not dispatcher, not accounting. Covers customer/warehouse/carrier/driver upserts today.
- No separate "view" vs. "edit" split exists anywhere in the codebase today for any master-data entity — this phase introduces the first one, for drivers/compliance/enrollments specifically (§3 below).

### 6. Dispatch Board integration points
- `AssignDriverDialog.tsx` / `useDispatch.ts` / `assign_driver_endpoint` — the live write path identified in #1 above. **This phase's canonical assignment safeguards must be enforced inside this exact path**, not as a separate, parallel endpoint the Dispatch Board happens not to call (`BUSINESS_REQUIREMENTS.md` §11.5). See §4 (Canonical assignment integration plan) below for exactly how.
- `GET /drivers/active` dropdown-population path is unaffected by this phase.
- `pages_app/dispatch_board.py` also calls `services.driver_roster_service.list_active_drivers()` directly (Streamlit side) — unaffected.

### 7. Motive integration prerequisites (forward-looking, Phase 11 depends on this)
- `motive_id` already exists as a column; `motive_password` stays write-never, no UI/API field ever, under any circumstance.

### 8. Gaps confirmed across both audit passes
- No driver list/detail/create/update screen; no compliance tracking of any kind; no driver-numbering concept; no assignment concept as data (today's `loads."Driver Name"` is a free-text field written by `apply_transition`, matched against `drivers.driver_name` client-side); no overlap/conflict detection; no chassis/container master data (Phase 10G).

---

## Task 2 — Phase 10D Design: Owner-Operator Management and Compliance

Schema changes below are **proposed, not approved** — per `CLAUDE.md` `#Database Safety`, no migration is drafted or run until this disclosure and the resolved decisions are explicitly signed off by a human, and even then only in the sequence Task 4's subphases define (QA-first, with a feasibility gate before the riskiest piece).

### 2.1 Person / enrollment identity model (RESOLVED-1, RESOLVED-9, D-01)

`drivers` stays the **person** record — no new `people` table, no change to existing `drivers.id` foreign keys.

**Design correction from the architecture review (D-01):** the prior draft of this section backfilled *every* current driver to `status='Active'`, which directly contradicts `BUSINESS_REQUIREMENTS.md` §2.4's requirement to preserve actual historical/inactive status — a real bug, not a style note. Fixed by splitting two concepts that were conflated onto one column:
- **`status`** (`Active` | `Ended`) — the enrollment *engagement period* itself. Governs the one-active-enrollment constraint and `driver_number` continuity.
- **`availability`** (`Active` | `Inactive`) — day-to-day operational dispatchability, independent of whether the person is still enrolled. A driver on leave is still enrolled (`status='Active'`) but not dispatchable (`availability='Inactive'`) — their `driver_number` and enrollment continuity are untouched.

**New table: `driver_enrollments`**
```sql
create table driver_enrollments (
    id bigserial primary key,
    driver_id bigint not null references drivers(id),
    driver_number integer not null unique,          -- from driver_number_seq; never reused
    started_at date,                                 -- nullable: D-01 — never invented; populate only from known data (e.g. hire_date), null if genuinely unknown
    started_at_unknown boolean not null default false, -- E-03: disambiguates "unknown" from "not yet applicable" — null alone is ambiguous across two meanings
    ended_at date,                                   -- null while active, or null if historically ended but no end date was ever recorded
    ended_at_unknown boolean not null default false,  -- E-03: true only when status='Ended' and no real end date exists; never true while status='Active'
    status text not null default 'Active'
        check (status in ('Active','Ended')),
    availability text not null default 'Active'
        check (availability in ('Active','Inactive')),
    version integer not null default 1,               -- optimistic concurrency (§2.9)
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (started_at is null or ended_at is null or ended_at >= started_at),
    check (not (ended_at is not null and ended_at_unknown)),
    check (not (status = 'Active' and ended_at_unknown))  -- an active enrollment can't simultaneously be "ended, date unknown"
);

create sequence driver_number_seq;

-- RESOLVED-1: exactly one active enrollment per person, enforced, not just conventionally true
create unique index uq_driver_enrollments_one_active
    on driver_enrollments (driver_id)
    where status = 'Active';
```
- A returning driver (§2.4 of `BUSINESS_REQUIREMENTS.md`) ends their prior enrollment (`status='Ended'`, `ended_at` set if known) and gets a **new row** with a new `driver_number` from `driver_number_seq` — never a reused value (the sequence plus the table-wide `unique` on `driver_number` prevent reuse even by a historical/Ended row, which is never deleted), never a second simultaneously-active row for the same `driver_id` (the partial unique index makes a second active row a constraint violation).
- Toggling `availability` (Active↔Inactive) is a dispatcher-reachable action (`DRIVER_OPERATIONAL_EDIT`, §2.7) and does **not** touch `status`/`ended_at`/`driver_number` — a different command, a different permission boundary, from `end_enrollment`.
- Truck fields are **not** on this table (see §2.2 — truck identity moved to its own history table so replacement doesn't lose data).

### 2.2 Vehicle identity, suitability, and replacement history (`BUSINESS_REQUIREMENTS.md` §11.1, E-03, E-05)

Earlier drafts of this plan kept truck fields on `drivers`/`driver_enrollments` and treated "replace the truck" as an in-place update — which silently destroys the record of the prior truck. The business has now confirmed replacement history must be preserved without becoming fleet-maintenance tracking. Resolution: a dedicated, append-only history table, one row per truck-in-use period.

**New table: `driver_vehicle_history`**
```sql
create table driver_vehicle_history (
    id bigserial primary key,
    enrollment_id bigint not null references driver_enrollments(id),
    truck_number text,
    vin text,
    license_plate text,
    truck_year integer,
    truck_make text,
    truck_weight numeric(12,2),
    truck_value numeric(12,2),                        -- descriptive only; no depreciation logic reads this
    registration_number text,
    registration_expires_on date,
    last_inspection_on date,
    inspection_result text,                            -- Pass | Fail | Conditional (exact values: BUSINESS_REQUIREMENTS §3.4, still open)
    suitability_status text not null default 'Pending Verification'
        check (suitability_status in ('Pending Verification','Verified','Rejected')),  -- E-05: a replacement truck never inherits eligibility; every new row starts unverified, same "never defaults to valid" principle as §2.3's compliance items
    suitability_verified_by bigint references app_users(id),
    suitability_verified_at timestamptz,
    started_at timestamptz,                             -- E-03: nullable, no invented dates — see started_at_unknown
    started_at_unknown boolean not null default false,
    ended_at timestamptz,                               -- null = current truck for this enrollment, UNLESS ended_at_unknown is true (see design correction below)
    ended_at_unknown boolean not null default false,     -- true only for a backfilled historical row with no recorded end date
    created_at timestamptz not null default now(),
    check (not (ended_at is not null and ended_at_unknown))  -- can't have both a known date and be marked unknown
);

-- Design correction: a plain `where ended_at is null` condition cannot
-- distinguish "this is the current truck" from "this is a historical
-- truck whose end date was never recorded" - both have ended_at = null,
-- and the bare condition would have let a backfilled unknown-end-date
-- historical row silently qualify as "current". The index condition must
-- exclude ended_at_unknown explicitly, not rely on ended_at's nullness
-- alone.
create unique index uq_driver_vehicle_history_one_current
    on driver_vehicle_history (enrollment_id)
    where ended_at is null and not ended_at_unknown;
```
- Truck replacement = `end_vehicle_record` (sets `ended_at` on the current row) + `start_vehicle_record` (inserts a new row, `suitability_status='Pending Verification'`), same `enrollment_id`, inside one transaction. The enrollment's `driver_number` is untouched (§2.1's continuity rule) and the prior truck's full identity/suitability snapshot remains queryable.
- **E-03 — ended enrollment must not have a current vehicle (constraint vs. command classification, extending §2.4d):** `end_enrollment` ends the enrollment's current `driver_vehicle_history` row (sets `ended_at`, propagating `ended_at_unknown` from the enrollment's own if the enrollment's end date itself is unknown) in the **same transaction**. This is command-enforced, not a static `CHECK` (cross-table), consistent with §2.4d item 5a — but it is now additionally a **backfill-time** rule, not only a live-command rule: see §2.13.
- **E-05 — suitability eligibility never inherits across a truck swap:** `get_dispatch_eligibility`'s vehicle-suitability sub-check reads **only** the enrollment's current (`ended_at is null`) `driver_vehicle_history` row. Because every new row starts `suitability_status='Pending Verification'`, a replacement truck is ineligible for dispatch until its own registration/inspection are entered and verified — it cannot ride on the prior truck's already-verified status.
- The existing `drivers.truck_number`/`vin`/`truck_year`/`truck_make`/`truck_weight`/`truck_value`/`license_plate` columns are **not dropped** in this phase — they become read-only legacy columns superseded by `driver_vehicle_history`, consistent with the non-destructive migration principle (§2.13/§2.14). A later phase can drop them once every reader is confirmed migrated.

### 2.3 Compliance tracking (RESOLVED-2, E-01, E-05, `BUSINESS_REQUIREMENTS.md` §11.2/§11.3)

**New reference table: `compliance_item_types`** — makes "which items are mandatory" data-driven, not hardcoded, so it can be corrected the moment the regulatory-verification items (§3.5/§4.7) are actually answered, without a schema migration.

**Corrected seed list (E-05 — ownership classification):** person-level items only — `CDL`, `TWIC`, `MEDICAL_CERT`. **`INSPECTION` is removed from this list** — it duplicated what `driver_vehicle_history.inspection_result`/`registration_expires_on` already model at the vehicle level (§2.2); a truck's inspection doesn't move with the person. **`INSURANCE` is deferred, not seeded at all** — its ownership (person/vehicle/CaliTrans-blanket-policy) is unresolved; seeding it here would silently encode a classification decision nobody has made.
```sql
create table compliance_item_types (
    item_type text primary key,                       -- 'CDL' | 'TWIC' | 'MEDICAL_CERT' — person-level only; see classification note above
    display_name text not null,
    is_mandatory_for_dispatch boolean not null default false,  -- starts false for every row until regulatory-verified (see seed note below)
    description text
);
```
**Seeding note (not executed in this pass):** every row this phase seeds starts with `is_mandatory_for_dispatch = false`. Flipping any item to mandatory-enforced is a data change requiring the same disclosure as a migration (`CLAUDE.md` `#Database Safety`) and should happen only after `BUSINESS_REQUIREMENTS.md` §3.5/§4.7's regulatory verification completes.

**New table: `driver_compliance_items`** — append-only per renewal cycle (`BUSINESS_REQUIREMENTS.md` §11.3), not updated in place:
```sql
create table driver_compliance_items (
    id bigserial primary key,
    driver_id bigint not null references drivers(id),
    item_type text not null references compliance_item_types(item_type),
    identifier text,                                   -- license/cert/policy number, nullable
    issued_on date,
    expires_on date,
    supersedes_item_id bigint references driver_compliance_items(id),  -- links a renewal to its prior cycle
    status text not null default 'Pending Verification',  -- Pending Verification | Verified | Rejected | Expired  (RESOLVED-2: never defaults to Valid/Verified)
    is_current boolean not null default true,           -- E-01: exactly one current row per (driver_id, item_type) — see the partial unique index below
    verified_by bigint references app_users(id),
    verified_at timestamptz,
    version integer not null default 1,                -- optimistic concurrency (§2.9)
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- E-01: prevents the missing-row/concurrent-first-insert race directly.
-- There is no existing row to SELECT ... FOR UPDATE when a driver has
-- never had a compliance item of this type before, so a row lock cannot
-- protect "two concurrent first-ever inserts for the same (driver_id,
-- item_type)" - this partial unique index is the only mechanism that can:
-- whichever of two concurrent INSERTs commits first wins, the second
-- gets a unique-violation and must retry/report a clean conflict, exactly
-- like the assignment-overlap EXCLUDE constraint's role for a different
-- resource.
create unique index uq_driver_compliance_items_one_current
    on driver_compliance_items (driver_id, item_type)
    where is_current;
```
- A renewal takes `FOR UPDATE` on the existing current row (if one exists), flips its `is_current` to `false`, and inserts the new row (`is_current=true`, `status='Pending Verification'` again, `supersedes_item_id` pointing at the prior row) — all in one transaction. This is what makes 90/60/30-day alerts "recur correctly" for the new cycle (§11.3): alerts key off `compliance_item_id`, and a renewal's new `id` is naturally alert-eligible again.
- "Current" item for a `(driver_id, item_type)` pair is now a direct, indexed column lookup (`is_current = true`), not a derived "no newer row points at me" inference — simpler, and the thing the new unique index actually protects.
- "Missing compliance record" (no row at all for a mandatory `item_type`) needs no lock to detect — `get_dispatch_eligibility` finds zero current rows and treats that as ineligible, same as an expired/rejected one.

**New table: `driver_compliance_alerts`** (90/60/30-day expiration alerts, unchanged shape from the prior draft):
```sql
create table driver_compliance_alerts (
    id bigserial primary key,
    compliance_item_id bigint not null references driver_compliance_items(id),
    threshold_days integer not null,                    -- 90 | 60 | 30
    triggered_at timestamptz not null default now(),
    acknowledged_at timestamptz,
    acknowledged_by bigint references app_users(id),
    unique (compliance_item_id, threshold_days)
);
```
Generated by a scheduled job on the existing `workers/processor.py` durable-queue pattern, idempotent by the unique constraint above.

**Eligibility check:** `application/compliance/queries.py::get_dispatch_eligibility(driver_id)` returns ineligible if, for any `item_type` where `compliance_item_types.is_mandatory_for_dispatch = true`, the driver's current item is missing, still `Pending Verification`, `Rejected`, or past `expires_on`. This is the single function every recheck point in §2.3a calls — one eligibility implementation, multiple call sites.

### 2.3a Eligibility recheck points (owner decision 7)

A driver eligible at proposal time is not guaranteed to stay eligible — a compliance item can be rejected, expire, or have its mandatory flag flipped between proposal and whenever the load actually dispatches. `get_dispatch_eligibility` is therefore re-invoked, not assumed still valid from an earlier call, at each of:

1. **Proposal** — `create_assignment`. Already specified (§2.4, §2.4b resource 2/3 locks).
2. **Acceptance** — `accept_assignment`. **New in this pass:** acceptance now also acquires the enrollment/compliance/mandatory-flag locks (§2.4b resources 1-3), not only the assignment row (resource 4) as the prior draft assumed — re-running eligibility here closes the gap where a driver eligible at proposal has since become ineligible by the time the acceptance is recorded. If ineligible, `accept_assignment` fails with a `ValidationError`; the assignment stays `Proposed`, not silently accepted.
3. **Dispatch release** — the `apply_transition` status transition into a dispatch-triggering stage (e.g. `Ready to Dispatch`/`Dispatched`, per `LOAD_STATUS_FLOW`). This is the last checkpoint before the driver is actually sent, and the one most worth re-checking given how much time can elapse between proposal/acceptance and actual dispatch. Implemented as an additional eligibility read inside `apply_transition`'s existing transaction, gated the same way as the proposal-time check (§2.11), scoped to loads where `OWNER_OPERATOR_FEATURES_ENABLED`/`ELIGIBILITY_ENFORCED` apply.
4. **Reassignment** — always a fresh `create_assignment` call for the new driver/window, which already re-checks by construction (point 1) — no separate mechanism needed.

This extends §2.4b's lock discipline: `accept_assignment` is no longer a resource-4-only command — it now also touches resources 1-3, in the same global order, for the same reason `create_assignment` does. No new deadlock risk is introduced, since the order itself doesn't change, only which commands participate in its earlier resources.

### 2.4 Assignments and conflict detection (RESOLVED-3, RESOLVED-10, D-03, D-05, D-06, `BUSINESS_REQUIREMENTS.md` §11.4/§11.8/§11.9)

**New table: `driver_assignments`**
```sql
create table driver_assignments (
    id bigserial primary key,
    enrollment_id bigint not null references driver_enrollments(id),  -- RESOLVED-1/D-05: assignment ties to the specific enrollment, resolved by id, never by name
    load_id bigint not null references loads(id),
    planned_starts_at timestamptz not null,             -- RESOLVED-3: planned window, used for overlap detection
    planned_ends_at timestamptz not null,
    appointment_at timestamptz,                          -- customer-facing appointment time, informational only, not used for overlap (RESOLVED-3)
    actual_start_at timestamptz,                         -- real execution timestamps, populated as the assignment progresses
    actual_end_at timestamptz,
    status text not null default 'Proposed'
        check (status in ('Proposed','Accepted','Declined','Cancelled','Completed','Released')),  -- D-06: lifecycle enum is a DB constraint, not just application discipline
    decline_reason text,
    created_at timestamptz not null default now(),
    responded_at timestamptz,
    check (planned_ends_at > planned_starts_at),         -- D-06: reject invalid/empty time ranges at the database level
    constraint driver_assignments_no_overlap
        exclude using gist (
            enrollment_id with =,
            tstzrange(planned_starts_at, planned_ends_at) with &&
        )
        where (status in ('Proposed','Accepted'))
);

-- E-04 (supersedes the second-session draft's "multiple Proposed allowed"
-- default): at most one OUTSTANDING (Proposed or Accepted) assignment per
-- load at a time. APPROVED (owner decision 1) - no longer pending.
create unique index uq_driver_assignments_one_outstanding_per_load
    on driver_assignments (load_id)
    where status in ('Proposed','Accepted');
```
**E-04 workflow consequence:** a dispatcher may not propose a second driver for a load while an existing proposal/acceptance is outstanding — "shopping" a load to multiple drivers simultaneously is not possible under this default. Declined/Cancelled rows remain historical (never deleted, per §2.4a). Reassignment is always a new row, created only once the prior one has left the outstanding set.
- **RESOLVED-10 — feasibility gate, not an assumption:** this constraint requires the `btree_gist` extension. **Subphase 10D-1 must verify `CREATE EXTENSION btree_gist` actually succeeds in the isolated QA Postgres project before this design is given final sign-off on the assignment table specifically** — not assumed available just because it's a standard Postgres extension. If it fails, the fallback is `SELECT ... FOR UPDATE` row-locking on the enrollment (serializing concurrent assignment attempts for the same enrollment) plus an application-level range-overlap check inside that lock, proven by a repeatable concurrency test that fires two genuinely concurrent conflicting requests and asserts exactly one succeeds — "weaker, accepted" is explicitly not an acceptable outcome; the fallback must demonstrate **equivalent** protection, or the gate fails and 10D-4 does not proceed until it's resolved.
- **Audit survives rollback (§11.8):** a conflicting insert's `EXCLUDE` (or one-outstanding-per-load) violation rolls back its own transaction — nothing written inside that transaction survives, including any audit row. `application/assignments/commands.py::create_assignment` therefore catches the constraint-violation exception, and in a **separate, freshly-opened transaction**, writes a row to a new, dedicated table:
```sql
create table assignment_rejection_log (
    id bigserial primary key,
    enrollment_id bigint not null references driver_enrollments(id),
    attempted_load_id bigint not null references loads(id),
    attempted_starts_at timestamptz not null,
    attempted_ends_at timestamptz not null,
    conflicting_assignment_id bigint references driver_assignments(id),
    reason text not null,
    actor_id bigint references app_users(id),
    rejected_at timestamptz not null default now()
);
```
This table is deliberately separate from the `domain_events`/outbox pipeline — that pipeline's contract is "same transaction as the business write" (see `REALTIME_EVENTS.md`'s STEP 6 reasoning), which is exactly the guarantee this audit record must *not* depend on, since the business write is the thing that failed.
- **Enrollment-termination block (§11.9):** `application/enrollments/commands.py::end_enrollment` queries `driver_assignments` for the enrollment with `status in ('Proposed','Accepted')` and raises `ValidationError` (listing the blocking load ids) if any exist. No override path in this phase — a dispatcher/manager must resolve (complete, cancel, or decline) every outstanding assignment first.
- Decline sets `status='Declined'`, `decline_reason`, `responded_at` — row is never deleted (audit trail). Re-opening the load for a different driver is a new `driver_assignments` row, not automatic.

### 2.4a Assignment lifecycle transition matrix (D-03)

Every transition command (`create_assignment`→Proposed, `accept_assignment`, `decline_assignment`, `cancel_assignment`, `complete_assignment`, `release_assignment`) takes `SELECT ... FOR UPDATE` on the specific `driver_assignments` row by id, checks the current status against the allowed-from set below, and **writes nothing** if the transition isn't allowed — an invalid transition fails cleanly, it never partially mutates state.

| From ↓ / To → | Accepted | Declined | Cancelled | Completed | Released |
|---|---|---|---|---|---|
| **Proposed** | ✅ dispatcher-recorded accept | ✅ dispatcher-recorded decline | ✅ dispatcher cancels | ❌ | ❌ |
| **Accepted** | — | ⚠️ **disabled by default** — `BUSINESS_REQUIREMENTS.md` §5.6 ("can a driver decline after accepting") is still `[OPEN]`; this transition stays rejected until that business question is answered, not silently allowed | ✅ dispatcher cancels an accepted assignment (e.g. load fell through) | ✅ **system-driven**: load reaches `Delivered`/`POD Received`, set inside the same `apply_transition` transaction that advances load status | ❌ |
| **Declined** | ❌ | — | ❌ | ❌ | ❌ |
| **Cancelled** | ❌ | ❌ | — | ❌ | ❌ |
| **Completed** | ❌ | ❌ | ❌ | — | ✅ explicit `release_assignment` call (settlement-readiness tie-in is Phase 10E+ scope; this phase only defines the state and the manual transition) |
| **Released** | ❌ | ❌ | ❌ | ❌ | — |

**Terminal states:** `Declined`, `Cancelled`, `Released`. `Completed` is semi-terminal — its only further move is `Released`.

- **Duplicate operations** (e.g. a double-submitted accept click): the second call re-reads the row under its own `FOR UPDATE` lock, finds status already `Accepted` (not in the allowed-from set for another accept), and returns a clean "already accepted" result rather than an error implying something broke — no state change, no ambiguity.
- **Concurrent accept/cancel on the same `Proposed` row:** the row lock serializes the two attempts — whichever transaction acquires the lock first proceeds and commits; the second re-reads the now-updated status and is evaluated against the matrix from there (e.g. if accept won, a following cancel is still legal per `Accepted→Cancelled` above; if the matrix disallowed it, the second call fails cleanly instead of racing).
- **Delayed driver response:** a response relayed late (after the dispatcher already cancelled the assignment for being unresponsive) is evaluated against the row's *current* status at write time, not against wall-clock assumptions — attempting `Accepted` on an already-`Cancelled` row fails cleanly. No automatic timeout/expiry-driven cancellation is introduced in this phase (not requested; flagged as a possible future enhancement only).
- **Reassignment** after `Declined`/`Cancelled` is always a brand-new `create_assignment` call (new row, possibly a different driver) — never a mutation of the old row.
- **Completion anomaly handling:** if a load reaches `Delivered`/`POD Received` while its assignment is still `Proposed` (never accepted), `apply_transition` does **not** silently force it to `Completed` — that combination is a data-integrity anomaly worth surfacing (logged/flagged for dispatcher attention), not papered over by an implicit transition the matrix doesn't actually define.

### 2.4b Concurrency design: transaction boundaries and lock ordering (D-02, E-01)

The resolved design's actual correctness risk is a **TOCTOU (check-then-act) race**: an eligibility check done before the assignment transaction, then trusted during it, can go stale if a compliance item is rejected/expires or a mandatory-rule flips in between. The fix is structural, not a wider test suite bolted onto the old design: **the eligibility check is not a pre-check — it is a lock-acquiring read inside the same transaction that later inserts the assignment and commits**, so nothing relevant can change out from under it between the check and the commit.

**Verified against the actual `apply_transition` implementation (`services/dispatch_transition_service.py`, re-read in full for this pass):** it already opens `with transaction() as conn:` and takes `SELECT ... FOR UPDATE` on the target `loads` row as its very first statement (`_load_row_for_update`), before reading or writing anything else. Because the new eligibility/overlap integration (§2.11) lives **inside that existing lock**, the `loads` row is the real, pre-existing first resource in the chain for any call that goes through `apply_transition` — the second-session draft's lock order started at `driver_enrollments` and omitted it. Corrected, complete order:

**Global lock acquisition order** (every command touching more than one of these resources acquires them in this order, never reversed — this is what prevents deadlock, not a hope):

0. `loads` row, `FOR UPDATE`, by `load_id` — already acquired first by `apply_transition` for any call that assigns a driver/truck (pre-existing behavior, unchanged by this phase). Nothing in 10D adds a new reason to lock `loads`; this position exists because `create_assignment`'s logic is embedded in `apply_transition`'s transaction, not because `create_assignment` itself independently needs it.
1. `driver_enrollments` row, `FOR UPDATE`, by `enrollment_id` — acquired by `create_assignment` (to confirm `status='Active'` and resolve the person), `end_enrollment`, `replace_truck`, `set_availability`.
2. `driver_compliance_items` rows relevant to eligibility for that driver — `FOR SHARE` by `create_assignment`'s eligibility read; `FOR UPDATE` by `verify_compliance_item`/`reject_compliance_item`/the expiration job. **Missing-row case:** if no row exists yet for a given `(driver_id, item_type)`, there is nothing to lock — `get_dispatch_eligibility` simply finds zero rows and treats that as ineligible; no race is possible on an absent row, only on two concurrent attempts to *create* the first one (see resource 2a).
2a. **Concurrent first-insert protection for `driver_compliance_items`** — not a row lock (none exists yet), but the `uq_driver_compliance_items_one_current` partial unique index (§2.3): two concurrent "create the first compliance record for this driver+item_type" inserts can only ever have one winner; the loser gets a unique-violation, surfaced as a clean conflict by the calling command, not a raw database error.
3. `compliance_item_types` rows for the mandatory flags being checked — `FOR SHARE` by `create_assignment`'s eligibility read; `FOR UPDATE` by the mandatory-configuration command.
4. `driver_assignments` — `INSERT` (protected further by the `EXCLUDE` and one-outstanding-per-load constraints) for `create_assignment`; row `FOR UPDATE` by id for every lifecycle-transition command (§2.4a).

Because every transaction that touches more than one of these resources acquires them in this same order, two transactions can only ever block each other in one direction (whoever asks for resource *N* first keeps it until resource *N+1*; nobody ever asks for *N* while already holding *N+1*) — the classic precondition for avoiding an AB-BA deadlock. Commands touching only one table in the chain (e.g. `verify_compliance_item` touching only `driver_compliance_items`) trivially respect the order since they never need to climb past the resource they hold, and never need to acquire the `loads` row at all.

**How this resolves the specific interactions named in the finding:**
- **Assignment creation vs. acceptance:** both are lifecycle-transition commands on the same `driver_assignments` row (resource 4). **Per owner decision 7 (§2.3a), `accept_assignment` also re-acquires resources 1-3** to re-run eligibility, not only resource 4 — the question §2.4b's earlier draft left open ("should acceptance re-check eligibility") is resolved: yes. No new deadlock risk — the order is unchanged, only the set of commands participating in its earlier resources grows.
- **Assignment creation vs. compliance verification/rejection:** `create_assignment`'s `FOR SHARE` on the relevant `driver_compliance_items` rows blocks a concurrent `verify_compliance_item`/`reject_compliance_item`'s `FOR UPDATE` on the same rows until `create_assignment` commits or rolls back — so the eligibility result it computed cannot be invalidated mid-transaction. Whichever transaction's commit lands first is authoritative for the other.
- **Concurrent insertion of compliance renewals:** a renewal's `FOR UPDATE` on the existing current row serializes against any other write to that same row (including a concurrent `create_assignment`'s `FOR SHARE`); the missing-row (first-ever record) case is covered by 2a above instead, since there's no row yet to lock.
- **Assignment creation vs. compliance expiration (the scheduled job):** same mechanism as verification — the job's `UPDATE ... status='Expired'` takes `FOR UPDATE` on the same row `create_assignment` holds `FOR SHARE` on; they serialize, never race silently.
- **Assignment creation vs. mandatory-rule changes:** a `compliance_item_types` row flip (`is_mandatory_for_dispatch`) takes `FOR UPDATE` on that type row, serializing against any `create_assignment` currently holding `FOR SHARE` on it.
- **Assignment creation vs. enrollment termination:** both acquire the `driver_enrollments` row `FOR UPDATE` **first** (resource 1), before anything else past it — whichever gets there first wins the race; the other blocks, then re-evaluates after the winner commits (if termination won, the waiting `create_assignment` re-checks `status='Active'` under its own now-acquired lock and aborts cleanly if the enrollment just ended; if assignment-creation won, termination's own open-assignment check will see the newly created row and block termination correctly).
- **Assignment creation vs. truck replacement / availability change:** both of those also take the enrollment lock first (resource 1, even though they don't modify the enrollment row's own core columns) — consistent position in the global order, so no deadlock is possible between them and assignment creation either.
- **Concurrent load updates (two different `apply_transition` calls on the same load, e.g. a status transition racing an assignment):** already solved, pre-existing, unmodified by this phase — resource 0's `FOR UPDATE` on `loads` is exactly the protection `apply_transition` already has (see its own docstring on the Phase 1 correction this implements). 10D adds nothing new here; it only composes with it by sitting inside the same lock.
- **Assignment lifecycle changes (accept/decline/cancel/complete/release) concurrent with any of the above:** resource 4's per-row lock, always a safe subset.

**Required tests:** every interaction pair above needs a **real PostgreSQL concurrency test** (two genuinely concurrent connections/transactions, not a single-threaded mock), reusing the repository's existing `MIGRATION_TEST_DATABASE_URL`-gated convention (`tests/test_dispatch_transition_concurrency.py`, `tests/test_driver_assignment_concurrency.py` are the existing examples to extend, not a new pattern to invent) — listed in full in `PHASE_10D_1_QA_PREP.md`'s concurrency test matrix (deliverable H). **No claim of deadlock elimination or eligibility correctness in this document is considered verified until those tests exist and pass against a real disposable Postgres** — the reasoning above is a design, not yet a proof.

### 2.4c Stable driver identity — reject name-based resolution (D-05)

The second-session design resolved a driver by matching `driver_name` text inside `apply_transition`, mirroring what `AssignDriverDialog.tsx` already does client-side. **Rejected on review**: a duplicate or renamed driver makes this ambiguous, and picking the first match on ambiguity is exactly the silent-wrong-answer failure mode to avoid.

**Corrected design:** identity resolution moves to the API/command boundary and is **always by id**, never by name:
- `application/drivers/models.py::ActiveDriver` (today: `driver_name`, `phone`, `truck_number` — **no id at all**) gains `driver_id` and `current_enrollment_id`. This is a pure additive field on an existing, already-versioned response shape — existing consumers that ignore the new field are unaffected.
- `AssignDriverDialog.tsx` already holds the full driver list in memory from this response; its `onChange`/select logic is updated to carry `driver_id` (and the resolved `current_enrollment_id`), not just the display name — the `drivers?.find(driver => driver.driver_name === name)` lookup it does today becomes unnecessary once the dropdown's own value *is* the id.
- `api/schemas/loads.py::AssignDriverIn` gains a `driver_id` field. `driver_name`/`expected_driver` are **kept**, but their role changes: they remain the existing optimistic-concurrency comparison value (what the dialog last displayed, compared against the row's current `"Driver Name"` text under the lock — unchanged behavior) and a human-readable audit/display value, never the lookup key.
- Inside `apply_transition`, resolution is `driver_id → driver_enrollments` (current active enrollment) — a direct, unambiguous foreign-key lookup. `loads."Driver Name"` is then **written** by looking up the name *from* the resolved `driver_id` (direction flipped from today) — name becomes a derived output of an id-based write, never an input used to find one. No duplicate-name ambiguity can arise under this design because name is never used as a search key.
- **Ambiguity in the backfill itself:** if two *existing* driver rows share the same `driver_name`, that's flagged in the 10D-1 backfill exception list (§2.13) for human resolution — the same "don't silently pick one" principle applied to migration data, not just live traffic.

**Every existing assignment write path, now confirmed by the 10D-1 audit (was flagged "not fully confirmed" in the prior draft):**
1. `api/routers/loads.py::assign_driver_endpoint` → `application/loads/commands.py::transition_load` → `services/dispatch_transition_service.py::apply_transition` — the Next.js-facing path, and the only one `api/routers/loads.py` calls. Gains `driver_id`-based resolution and the full eligibility/overlap integration (§2.11).
2. `application/dispatch/commands.py::update_dispatch_assignment` (Streamlit's `pages_app/dispatch_board.py` "Save Status Update" button, driver/truck/chassis-only branch) — **confirmed real, not hypothetical.** Does not call `apply_transition`; writes via `db_client.py::update_row_fields`'s own `expected_updated_at`-gated single statement. **Recommendation (not implemented in this pass):** converge this onto `apply_transition` the same way Phase 5B already converged two parallel status-transition implementations onto `transition_load` (per this function's own docstring, which documents that precedent) — i.e., have `pages_app/dispatch_board.py` call `transition_load(load_id, None, driver=..., truck=..., ...)` instead, exactly mirroring what `assign_driver_endpoint` already does — rather than re-implementing the eligibility/overlap check a second time against a different transaction shape. This convergence should land **before** 10D-4's `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` flag (§2.11/§2.14) is ever turned on, or a dispatcher using this Streamlit button bypasses the safeguard entirely.
3. `application/dispatch/commands.py::apply_legacy_status_update` (Streamlit's `pages_app/dispatch_board.py::_render_legacy_status_tab`) — same write mechanism as #2, explicitly documented as a pre-Phase-5B gap never fixed. Lower urgency than #2 only because it's scoped to loads still in the pre-dispatch stage (less likely to already have an active assignment to protect), but it is still a live path that can write `"Driver Name"`/`"Truck Assigned"` with zero eligibility/overlap awareness. Flagged for the same decision as #2 (converge or independently safeguard) — not resolved in this pass; carried to "Owner decisions required" in `PHASE_10D_1_QA_PREP.md`.
4. `pages_app/admin.py::_upsert_driver` (dead, Task 1 #3) — writes driver *record* fields, not assignments; irrelevant to this specific finding.

### 2.4d Database invariants — constraint vs. command classification (D-06)

| # | Invariant | Mechanism | Where |
|---|---|---|---|
| 1 | `planned_ends_at > planned_starts_at` | **DB `CHECK`** | `driver_assignments` (§2.4) |
| 2 | Lifecycle status is one of the six valid values | **DB `CHECK`** | `driver_assignments` (§2.4) |
| 3 | Enrollment `ended_at >= started_at` when both known | **DB `CHECK`** (tolerant of either being null, per D-01) | `driver_enrollments` (§2.1) |
| 4 | One active enrollment per person | **DB partial unique index** | `driver_enrollments` (§2.1) |
| 5 | One current (non-ended) vehicle-history row per enrollment | **DB partial unique index** | `driver_vehicle_history` (§2.2) |
| 5a | An ended enrollment must not leave a dangling "current" vehicle row | **Command-enforced** (`end_enrollment` ends the current vehicle-history row in the same transaction) — cross-table consistency isn't expressible as a single-table `CHECK`; handled in `application/` per `CLAUDE.md`'s architecture rule rather than a database trigger | `application/enrollments/commands.py::end_enrollment` |
| 6 | `driver_number` uniqueness and non-reuse | **DB `unique` constraint** (table-wide, not partial — covers Ended rows too, which are never deleted) **+ sequence semantics** | `driver_enrollments` (§2.1) |
| 7 | A compliance renewal's `supersedes_item_id` points at an older row for the *same* `(driver_id, item_type)` | **Command-enforced** (`upsert_compliance_item`'s renewal path, verified by test) — not expressible as a plain `CHECK` without a self-join; revisit as a trigger only if a command-level gap is later found | `application/compliance/commands.py` |
| 8 | An assignment can only be created against a currently-`Active` enrollment | **Command-enforced**, backed by the lock ordering in §2.4b — deliberately not a static `CHECK` (the "Active" state is mutable, not a fixed relationship a `CHECK` can express) | `application/assignments/commands.py::create_assignment` |
| 9 | At most one **outstanding** (`Proposed` or `Accepted`) assignment per load at a time (E-04 — **approved, owner decision 1**) | **DB partial unique index** | `driver_assignments` (§2.4) |
| 11 | Exactly one current compliance item per `(driver_id, item_type)`, including against a concurrent first-ever insert (E-01) | **DB partial unique index** | `driver_compliance_items` (§2.3) |
| 12 | A backfilled historical/`Ended` enrollment's vehicle-history row is never left as the "current" (`ended_at is null`) one (E-03) | **Command-enforced at backfill time**, verified by a dedicated test — cross-table, not a single-table `CHECK` | 10D-1 backfill script, `tests/integration/test_enrollment_backfill.py` |
| 10 | No invalid/empty assignment time range | **DB `CHECK`** (#1 above) + `not null` on both timestamp columns | `driver_assignments` (§2.4) |

### 2.5 Chassis and containers — moved to Phase 10G (RESOLVED-7)

No longer sketched inside this document. See `ROADMAP.md`'s Phase 10G entry. This phase's `loads` touches (none beyond what §4 below already requires of the existing assignment path) do not foreclose it.

### 2.6 Canonical command locations

- `application/drivers/commands.py` — driver (person) record writes, superseding `application/admin/commands.py::create_driver`.
- `application/enrollments/commands.py` — `create_enrollment`, `end_enrollment`, `replace_truck` (ends current `driver_vehicle_history` row, starts a new one), `list_enrollment_history`.
- `application/compliance/commands.py` / `queries.py` — `upsert_compliance_item` (always inserts a new cycle row per §2.3, never updates `expires_on` in place), `verify_compliance_item`, `list_compliance_items`, `list_expiring_items`, `get_dispatch_eligibility`.
- `application/assignments/commands.py` / `queries.py` — `create_assignment`, `accept_assignment`, `decline_assignment`, `complete_assignment`, `release_assignment`, `list_assignments`.

### 2.7 Permission matrix (RESOLVED-5, finding #7, D-06)

New `Permission` enum values (`application/auth/permissions.py`) — splitting operational driver management (dispatcher-reachable) from compliance approval and enrollment/vehicle authority (management-only), per the business's explicit instruction. **Updated from the prior draft** to reflect §2.1's status/availability split: "driver status" is no longer one ambiguous field — operational *availability* is dispatcher-editable, enrollment *status* (and the truck-replacement action tied to the enrollment) is not.

| Permission (new) | Covers | Dispatcher | Manager | Admin | Accounting |
|---|---|---|---|---|---|
| `DRIVER_OPERATIONAL_VIEW` | Read roster: name, phone, truck-in-use, `availability`, driver number, eligibility summary flag | ✅ | ✅ | ✅ | ✅ (read-only, matches today's `READ_LOADS` bundle parity) |
| `DRIVER_OPERATIONAL_EDIT` | Edit contact info; toggle `driver_enrollments.availability` (Active/Inactive, day-to-day only — **not** `status`); create assignments and record a driver's accept/decline/cancel as relayed by phone/in person | **✅ (new capability — see flag below)** | ✅ | ✅ | ❌ |
| `DRIVER_COMPLIANCE_VIEW_SUMMARY` | View eligibility flag + which item category is blocking (no identifiers, no dates, no documents) | ✅ | ✅ | ✅ | ❌ |
| `DRIVER_COMPLIANCE_VIEW_SENSITIVE` | View raw compliance identifiers, DOB, license number, exact dates, documents | ❌ | ✅ | ✅ | ❌ |
| `DRIVER_COMPLIANCE_VERIFY` | Mark a compliance item Verified/Rejected; flip `compliance_item_types.is_mandatory_for_dispatch` | ❌ | ✅ | ✅ | ❌ |
| `DRIVER_ENROLLMENT_MANAGE` | Create/end enrollment (`status`), truck replacement (`replace_truck`) | ❌ | ✅ | ✅ | ❌ |
| `DISPATCH_TRANSITION` (existing, reused) | Create an assignment (`create_assignment`) | ✅ | ✅ | ✅ | ❌ |

**Flag for explicit sign-off (unchanged from the prior draft, restated):** `DRIVER_OPERATIONAL_EDIT` granting dispatcher edit rights is a **capability expansion versus today's system** — today `MASTER_DATA_EDIT` excludes dispatcher from every driver field, full stop. Approved in principle by this review (finding #7), scoped now explicitly to contact info + availability + assignment actions, **not** enrollment status or truck replacement.

**Write-side field allowlists, not just read-side DTOs (finding #7):** `application/drivers/commands.py::update_driver` does not accept arbitrary `**fields` — it accepts an explicit, enumerated parameter list (contact fields only). Enrollment `status`, `driver_number`, and vehicle/truck fields are not parameters of `update_driver` at all — they live on entirely separate commands (`end_enrollment`, `replace_truck`) gated by `DRIVER_ENROLLMENT_MANAGE`, so a `DRIVER_OPERATIONAL_EDIT`-only caller has no code path capable of reaching them, by construction, not by a runtime field check that could be bypassed or forgotten.

### 2.8 Role-appropriate API response allowlists (`BUSINESS_REQUIREMENTS.md` §11.7)

Two DTO tiers per resource, chosen server-side by the caller's granted permission (not by a single shared shape with client-side hiding):

- `DriverOperationalOut` (requires `DRIVER_OPERATIONAL_VIEW`): `id`, `driver_name`, `phone`, `email`, `truck_number`, `status`, `driver_number`, `current_enrollment_id`, `eligibility_summary` (`eligible` | `ineligible:<category>`). No DOB, no license number, no VIN/registration/inspection detail, no `motive_password` ever.
- `DriverSensitiveOut` (requires `DRIVER_COMPLIANCE_VIEW_SENSITIVE`, superset of the operational fields): adds `dob`, `driver_license`, current `driver_vehicle_history` row's `vin`/`registration_number`/`registration_expires_on`/`last_inspection_on`/`inspection_result`, `motive_id` (never `motive_password`).
- `ComplianceSummaryOut` (requires `DRIVER_COMPLIANCE_VIEW_SUMMARY`): `item_type`, `status` (collapsed to eligible/not), no `identifier`/dates.
- `ComplianceDetailOut` (requires `DRIVER_COMPLIANCE_VIEW_SENSITIVE`): full row — `identifier`, `issued_on`, `expires_on`, `verified_by`, `verified_at`.

### 2.9 Optimistic concurrency (`BUSINESS_REQUIREMENTS.md` §11.6)

Driver, enrollment, and compliance-item edits require optimistic concurrency — mirroring the existing, proven convention in `apply_transition` (`expected_driver`/`expected_truck`, compared under a row lock, `ConflictError` on mismatch) rather than inventing a new pattern:
- `update_driver(actor, driver_id, expected_updated_at, **fields)` — reads the row under `FOR UPDATE`, compares `updated_at` to `expected_updated_at`; mismatch raises `ConflictError` (409), same shape as the existing load-assignment conflict.
- `driver_enrollments`/`driver_compliance_items` carry their own `updated_at` (trigger-maintained, matching the existing `drivers` pattern) and a `version` integer; commands accept `expected_version` and apply the same compare-under-lock pattern. (`driver_assignments` does not need this separately — its concurrency-sensitive case, overlap, is already covered by the `EXCLUDE` constraint from §2.4, which is a stronger guarantee than optimistic locking would provide for that specific case.)

### 2.10 Realtime (RESOLVED-8)

Minimal, invalidation-only, no sensitive payload — consistent with `REALTIME_EVENTS.md`'s existing invariant:
- `assignment.status_changed` — `{assignment_id, load_id, enrollment_id, status}`.
- `enrollment.status_changed` — `{enrollment_id, driver_id, status}`.
- `driver.availability_changed` — `{driver_id, status}` (Active/Inactive toggle).
- `driver.eligibility_changed` — `{driver_id, eligible: boolean}` — **no item-level detail, no dates, no identifiers** in the payload; a client that needs the "why" calls the authenticated `ComplianceSummaryOut`/`ComplianceDetailOut` endpoint, per the allowlist in §2.8.

Compliance-item and enrollment *field* edits (not status) stay unpublished, matching the existing convention for ordinary master-data edits.

### 2.11 Canonical assignment integration plan — the existing Dispatch Board path (`BUSINESS_REQUIREMENTS.md` §11.5, D-05, finding #8)

This is the piece earlier drafts underspecified, and the piece the architecture review found two real defects in: name-based identity resolution (fixed in §2.4c) and an all-day default planned window that would break CaliTrans' explicitly-confirmed multiple-moves-per-day workflow. Both are corrected below. The existing, live write path is `apply_transition` (Task 1 #1) — a single transaction, row-locked on `loads`, with its own optimistic concurrency already proven in production use. The new safeguards live **inside that same transaction**, not bypassing it with a second, parallel endpoint the Dispatch Board doesn't call.

**Integration shape:**
1. `AssignDriverDialog.tsx` submits `driver_id` (resolved from the now-id-bearing `ActiveDriver`, §2.4c) and an explicit **planned window** (new required input, this bullet's §8-finding fix — see below) alongside the existing `expected_driver`/`expected_truck` optimistic-concurrency values. `apply_transition` resolves `driver_id → driver_enrollments.id` (current active enrollment, by id, never by name) under the `FOR UPDATE` lock ordering in §2.4b.
2. Still inside the same transaction, holding the enrollment lock, it calls `application/compliance/queries.py::get_dispatch_eligibility(driver_id)` under the `FOR SHARE` reads in §2.4b. Ineligible → the whole `apply_transition` call fails with a `ValidationError` — no row is written, no event is emitted.
3. Still inside the same transaction, it attempts the `driver_assignments` insert for the resolved `enrollment_id` against this load, using the **dispatcher-supplied planned window from step 1** — not a derived default.
4. Overlap conflict (`EXCLUDE` or one-outstanding-per-load violation) → `apply_transition` fails with `ConflictError` (409) — the same error-shape class the dialog already handles for the existing optimistic-concurrency case, just a different reason string. The rejection is logged to `assignment_rejection_log` per §2.4, in a transaction opened *after* this one rolls back.
5. Success → `loads."Driver Name"`/`"Truck Assigned"` are written (name derived from the resolved `driver_id`, per §2.4c — direction flipped from today's "name is the input") and the new `driver_assignments` row is committed in the same transaction, followed by the existing `load.assignment_changed` event and the new `assignment.status_changed` event.
6. `loads."Driver Name"` remains the field the rest of the system already reads — a denormalized projection only `apply_transition`/`create_assignment` may write. Any other write site must be enumerated and repointed per §2.4c's required grep audit, not assumed absent.

**Planned-window decision — the all-day default is rejected as a production mechanism (finding #8, corrects the prior draft):** CaliTrans explicitly permits multiple nonoverlapping moves per driver per day (`BUSINESS_REQUIREMENTS.md` §5.2). A default window spanning the entire `load_date` (the prior draft's proposal) would make *any* second same-day assignment for the same driver always register as an overlap — directly contradicting a confirmed business rule, not a minor UX gap.
- The explicit planned-window input on `AssignDriverDialog.tsx` is **not deferred to 10D-5 as a follow-up** — it ships *together with* 10D-4's eligibility/overlap enforcement, because the enforcement is unsafe to activate against real dispatch traffic without it (see §2.14's flag model for exactly which flag this gates).
- An all-day default window **may** exist purely as an internal QA/test convenience for exercising the constraint mechanically before the real UI lands — if used at all, it must be clearly flagged as non-production and must never be the behavior a real dispatcher's click triggers.

**Note on the overlap constraint specifically (E-02):** the `driver_assignments` `EXCLUDE`/one-outstanding-per-load constraints are **structural database invariants**, not something any application-level flag can "disable" once their migration has run — there is no flag flip that can make Postgres permit a row an active `EXCLUDE` constraint rejects. §2.14's enforcement flag therefore only ever gates the *eligibility hard-block* (a compliance check the application performs before attempting the insert); it has never gated, and cannot gate, the overlap protection itself. If a genuine emergency ever required permitting an overlap, that would be a schema change to the constraint, requiring its own `CLAUDE.md` `#Database Safety` disclosure — not an operational toggle.

### 2.12 Acceptance tests (required)

1. Full driver roster list renders with role-appropriate field visibility (`DriverOperationalOut` for dispatcher, `DriverSensitiveOut` for manager/admin) — assert a dispatcher-scoped response never contains `dob`/`driver_license`/`motive_password`.
2. Create driver + first enrollment succeeds for manager/admin (`DRIVER_ENROLLMENT_MANAGE`); assigns the next sequential `driver_number` from `driver_number_seq`; rejected for dispatcher/accounting.
3. A second `create_enrollment` for a driver with an already-`Active` enrollment is rejected by the partial unique index (`uq_driver_enrollments_one_active`), not just by an application-level check — test hits the constraint directly.
4. Truck replacement ends the current `driver_vehicle_history` row (`ended_at` set) and inserts a new one, same `enrollment_id`; the prior row remains queryable with its original data intact.
5. Ending an enrollment and creating a new one for the same `driver_id` assigns a new, higher `driver_number`; prior enrollment, its vehicle history, and its compliance/assignment records remain queryable, unaffected. Repeated across an end/re-enroll cycle to prove no reuse.
6. `end_enrollment` is rejected with a listing of blocking load ids when the enrollment has any `driver_assignments` row in `Proposed`/`Accepted`; succeeds once those are resolved.
7. A compliance item's initial status is `Pending Verification`, never `Valid`/`Verified`, on insert. `verify_compliance_item` transitions it; a subsequent renewal inserts a **new** row (new id) back at `Pending Verification`, linked via `supersedes_item_id`.
8. 90/60/30-day alert generation is idempotent (`unique(compliance_item_id, threshold_days)`); a renewal's new item row is independently alert-eligible even though the prior cycle already triggered all three thresholds.
9. `get_dispatch_eligibility` returns ineligible only for item types where `compliance_item_types.is_mandatory_for_dispatch = true` and the driver's current item is missing/pending/rejected/expired; a non-mandatory item type being expired does not block eligibility.
10. **Feasibility gate (10D-1, blocking):** `CREATE EXTENSION IF NOT EXISTS btree_gist` succeeds against the isolated QA Postgres project. If it fails, the fallback row-lock mechanism is implemented and its own concurrency test (two genuinely concurrent conflicting requests, assert exactly one succeeds) passes before 10D-4 proceeds.
11. Two overlapping assignment attempts for the same enrollment: the second is rejected by the `EXCLUDE` constraint (or its proven-equivalent fallback) — tested against the real disposable QA Postgres, not a mock. `assignment_rejection_log` contains the rejection afterward, in a separate transaction from the failed insert.
12. Non-overlapping same-day and future-dated assignments for one enrollment both succeed.
13. The existing `AssignDriverDialog.tsx` / `assign_driver_endpoint` / `apply_transition` path, unmodified from the dispatcher's perspective, now rejects an assignment to an ineligible driver and rejects an overlapping assignment — proving the safeguard is live on the *existing* path, not only a new parallel one (`BUSINESS_REQUIREMENTS.md` §11.5).
14. The existing `expected_driver`/`expected_truck` optimistic-concurrency behavior on `apply_transition` is unaffected/still passes its existing test suite after this phase's changes.
15. `update_driver`/enrollment/compliance edits with a stale `expected_updated_at`/`expected_version` are rejected with a conflict, not silently overwritten.
16. Assignment reaches `Completed` when its load's status reaches `Delivered`/`POD Received`, set inside the same transaction as that status change. `release_assignment` is a distinct, separately callable action.
17. `motive_password` never appears in any API response payload, under any role, at any endpoint.
18. `GET /drivers/active` (Dispatch Board dropdown) is unaffected — same shape, same authorization, same test coverage as before this phase.
19. A rejected create/update (e.g. missing required `driver_name`) surfaces the server's `ValidationError` message verbatim.
20. **(D-01)** Backfilling a legacy `drivers.status='Historical'` row produces an enrollment with `status='Ended'`, never `'Active'`. A legacy `'Inactive'` row produces `status='Active'`/`availability='Inactive'`. A null/blank/unrecognized legacy status produces **no enrollment row** and appears on the exception-review list, not a guessed default.
21. **(D-01)** Toggling `availability` does not change `status`, `driver_number`, or trigger the one-active-enrollment constraint in any way — it's a fully independent write.
22. **(D-02)** Two concurrent transactions — one calling `create_assignment` (holding `FOR SHARE` on the relevant compliance rows), one calling `verify_compliance_item`/`reject_compliance_item`/the expiration job on the same rows (requiring `FOR UPDATE`) — serialize correctly: the second blocks until the first commits or rolls back; neither deadlocks; the eligibility result used by whichever commits second reflects the first's outcome, not a stale read. Run against the real disposable QA Postgres with genuinely concurrent connections.
23. **(D-02)** Same pattern for `create_assignment` vs. `end_enrollment` racing on the same `driver_enrollments` row, and `create_assignment` vs. a `compliance_item_types` mandatory-flag flip — both serialize without deadlock.
24. **(D-03)** Every disallowed cell in the transition matrix (§2.4a) is attempted and rejected without changing the row's status — including `Accepted→Declined`, which stays rejected pending `BUSINESS_REQUIREMENTS.md` §5.6. A duplicate accept call on an already-`Accepted` row is idempotent (no error implying failure, no state change).
25. **(D-05)** Two existing drivers sharing the same `driver_name`: `assign_driver_endpoint` resolves by the submitted `driver_id` correctly for both, never by matching the ambiguous name string. A backfill scenario with two same-named legacy rows is flagged for human review, not silently merged or arbitrarily picked.
26. **(D-06/E-04 — approved, owner decision 1)** A second outstanding (`Proposed` or `Accepted`) assignment attempt for a load that already has one outstanding is rejected by `uq_driver_assignments_one_outstanding_per_load`, regardless of which driver — this is confirmed policy, not pending.
27. **(Finding #8)** `OWNER_OPERATOR_ELIGIBILITY_ENFORCED=false` preserves today's `apply_transition` behavior for the compliance hard-block specifically (no eligibility check) — proving the flag is a genuine kill switch for that one concern, not cosmetic. The overlap/one-outstanding-per-load constraints are never gated by any flag (§2.14) and remain enforced regardless. With `OWNER_OPERATOR_FEATURES_ENABLED` on and no explicit planned window supplied by a non-UI caller (e.g. a test), the call is rejected rather than silently defaulting to an all-day window.
28. **(Owner decision 7)** `get_dispatch_eligibility` is re-invoked — not assumed still valid from an earlier check — at each of the four recheck points in §2.3a: proposal (`create_assignment`), acceptance (`accept_assignment`), dispatch release (the `apply_transition` status transition into a dispatch-triggering stage), and reassignment (a fresh `create_assignment` call, which already re-checks by construction). A driver who became ineligible between proposal and any later point is blocked at that later point, not only at proposal.

---

## Task 3 — Streamlit Retirement Plan (unchanged)

| Item | Classification | Dependency risk |
|---|---|---|
| `admin_pages.py::render_drivers_admin` (narrow, 5-field form) | **Superseded, not yet replaced** — repoint at the new `application/drivers/commands.py::create_driver` once it exists. | Shares the authorization pattern with the new command — no behavior change for existing users once repointed. |
| `application/admin/commands.py::create_driver` (old, narrow) | **To be deleted** once `admin_pages.py` is repointed and nothing else calls it. | Confirm via grep before deletion. |
| `pages_app/admin.py` (entire file, including `_upsert_driver`) | **Confirmed dead** — port its field list into the new design, then delete. | None — unreachable today; re-verify with `git grep` immediately before deleting. |
| `services/driver_roster_service.py` | **Required, not Streamlit** — zero `streamlit` imports. Unaffected. | None. |

**Deletion rule applied per CLAUDE.md:** no deletion executed in this planning pass.

---

## Task 4 — Phase 10D Development Plan: bounded subphases

Six bounded subphases, each independently gated by its own passing tests before the next begins — no subphase ships partial safety (e.g. 10D-4 does not ship the assignment table without its overlap-enforcement test passing). Numbered `10D-0` through `10D-6` to leave room for a design subphase (this document, `10D-0`) ahead of any schema work, and to avoid any numbering collision with the separately-sequenced chassis/container phase, which is renamed **Phase 10G** (sibling to 10A-10F) specifically so "10D-2" (a subphase of this phase) and the chassis phase's old placeholder name ("10D.2") can never be confused for each other.

**New cross-subphase dependency from this review (finding #8):** 10D-4's eligibility enforcement must not be *activated in production* (`OWNER_OPERATOR_ELIGIBILITY_ENFORCED=true`) before 10D-5's explicit planned-window UI has shipped — an all-day default window would silently break CaliTrans' confirmed multiple-moves-per-day workflow. 10D-4 may still be *built and tested* against QA (using a clearly-flagged, non-production test-only window mechanism) ahead of 10D-5; only the production flag flip waits. (The overlap/one-outstanding-per-load constraints are not flag-gated and are live the moment `OWNER_OPERATOR_FEATURES_ENABLED` is true, per §2.14.)

**Owner decision 2 (write-path disposition — supersedes the 10D-1 pass's "converge" recommendation):** `application/dispatch/commands.py::update_dispatch_assignment` and `apply_legacy_status_update` are to be **retired, not rebuilt or converged onto `apply_transition`**, once dependency verification confirms it's safe. Dependency verification is done (`PHASE_10D_1_QA_PREP.md` §C, re-confirmed by `git grep`): neither function has any caller outside `pages_app/dispatch_board.py` itself. Retirement follows the existing Task 3 Streamlit-retirement discipline (classify, confirm via grep immediately before deletion, delete only once confirmed dead) and is sequenced with 10D-4: the two Streamlit call sites in `pages_app/dispatch_board.py` must be repointed at `transition_load`/`apply_transition` (the one remaining canonical path) **before** these two functions are deleted — retiring the functions without first giving their UI callers a working replacement would break the Dispatch Board's Streamlit assignment UI outright. **No Streamlit code is deleted in this pass** (constraint) — this is a recorded decision for 10D-4/10F to execute, not an action taken now.

### 10D-0 — Design (this document)
Deliverable: this plan, `BUSINESS_REQUIREMENTS.md`, and the updated companion docs (`ROADMAP.md`, `DEFINITION_OF_DONE.md`, `TESTING_MATRIX.md`, `TECH_DEBT.md`, `PRODUCTION_READINESS.md`). Gate: human approval of this document, including the `DRIVER_OPERATIONAL_EDIT` role-expansion flag (§2.7), the corrected status/availability backfill mapping (§2.13), and the rejection of the all-day default window as a production mechanism (§2.11, finding #8).

### 10D-1 — QA safety and migration preparation
- **Feasibility spike (blocking, RESOLVED-10):** confirm `btree_gist` can be created in the isolated QA Postgres project. Document the result either way; if infeasible, design and test the fallback row-lock mechanism here, before 10D-4 is scheduled.
- **Synthetic manifest for engineering/QA work (owner decision 5):** 10D-1/10D-2 engineering development, feasibility testing, and QA-environment migration execution use a **synthetic** backfill manifest (fabricated driver numbers/dates, same spirit as `scripts/sample_data.py`'s existing synthetic driver profiles) — the real CaliTrans driver-number/status manifest (§2.13/`PHASE_10D_1_BACKFILL_MANIFEST_TEMPLATE.csv`) is required only before any **real-data** migration (production or a production-derived dataset), not before engineering development against QA. This removes manifest completion as a blocker for 10D-1 through 10D-6's QA work specifically.
- **Write-path audit (D-05, confirmed):** `git grep` confirms exactly three write sites touch `loads."Driver Name"`/`"Truck Assigned"` — `apply_transition` (canonical, kept), `update_dispatch_assignment` and `apply_legacy_status_update` (both to be retired per owner decision 2, not converged). See `PHASE_10D_1_QA_PREP.md` §C.
- Draft the non-destructive migration/backfill/rollback strategy (§2.13/§2.14) in full, including QA-only rollback SQL and the separate production rollback procedure, and dry-run the migration against the disposable QA Postgres only, using the synthetic manifest.
- Confirm (or add) an environment-identity guard so this subphase's own tooling cannot accidentally target anything other than the QA database, mirroring `scripts/sample_data.py`'s existing safeguard pattern.
- Add the four `OWNER_OPERATOR_*` feature flags (`WORKSPACE_VISIBLE`, `FEATURES_ENABLED`, `ELIGIBILITY_ENFORCED`, `MAINTENANCE_MODE`; all default off/false) as part of this subphase's deployment prep, per §2.14.
- Gate: feasibility spike result documented and signed off; synthetic backfill manifest exercised end-to-end; write-path audit complete (done); migration dry-run succeeds and is idempotent on a second run, against QA only.

### 10D-2 — Identity/enrollment
- `driver_enrollments` (with the `status`/`availability` split, §2.1) + `driver_vehicle_history` tables, `driver_number_seq`, one-active-enrollment constraint, migration executed against QA using the **synthetic** manifest (owner decision 5) — **exception-listed drivers get no enrollment row until resolved**, not a default one.
- `application/enrollments/{models,commands,queries}.py`; extend `application/drivers/{models,commands,queries}.py` with the enumerated write allowlist (§2.7).
- `Permission.DRIVER_OPERATIONAL_EDIT` / `DRIVER_ENROLLMENT_MANAGE` added; permission matrix (§2.7) implemented and tested, including the dispatcher-capability-expansion case and the write-allowlist separation.
- Optimistic concurrency (§2.9) on driver/enrollment edits; lock-ordering foundation (§2.4b resource 1) implemented here since every later subphase's commands depend on it.
- Gate: acceptance tests 2-6, 15, 20, 21 pass against QA.

### 10D-3 — Vehicle/compliance
- `compliance_item_types` (seeded, every row `is_mandatory_for_dispatch = false`), `driver_compliance_items`, `driver_compliance_alerts` tables.
- `application/compliance/{models,commands,queries}.py`, including `get_dispatch_eligibility`, implementing the `FOR SHARE`/`FOR UPDATE` lock discipline from §2.4b (resources 2-3).
- Compliance-alert scheduled job on `workers/processor.py`'s pattern.
- `Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY` / `DRIVER_COMPLIANCE_VIEW_SENSITIVE` / `DRIVER_COMPLIANCE_VERIFY`.
- Gate: acceptance tests 7-9, 15 pass against QA.

### 10D-4 — Assignment safeguards
- `driver_assignments` (with the `EXCLUDE`/`btree_gist` constraint or its proven fallback from 10D-1's gate, plus the lifecycle-status `CHECK`, time-range `CHECK`, and one-outstanding-per-load partial unique index from §2.4/§2.4d), `assignment_rejection_log` tables.
- `application/assignments/{models,commands,queries}.py`, implementing the full transition matrix (§2.4a) and the resource-4 lock discipline (§2.4b).
- **Integration into the existing `apply_transition` path** per §2.11 — `driver_id`-based resolution (§2.4c), the lock-ordered eligibility check (re-run at all four points in §2.3a, owner decision 7), the overlap check against a dispatcher-supplied planned window (no all-day default in production), the rejection-logging-after-rollback mechanism, the enrollment-termination block. Built and QA-tested behind `OWNER_OPERATOR_FEATURES_ENABLED`/`OWNER_OPERATOR_ELIGIBILITY_ENFORCED`.
- Retire `update_dispatch_assignment`/`apply_legacy_status_update` per owner decision 2, only after repointing `pages_app/dispatch_board.py`'s two call sites at `transition_load`.
- Gate: acceptance tests 10-14, 16, 19, 22-27 pass against QA, **including test 13 specifically** (the existing Dispatch Board path, exercised end-to-end, now enforces both safeguards) and the real-PostgreSQL concurrency tests (22-23) — mocked equivalents are not an acceptable substitute for this gate. **Production activation of the flag additionally requires 10D-5's planned-window UI to have shipped.**

### 10D-5 — Web workspace
- `web/app/app/drivers/{page.tsx,[id]/page.tsx}`, components, hooks across driver/enrollment/compliance/assignment domains, with role-based field visibility matching §2.8's allowlists (not client-side hiding of a shared payload).
- **Extend `AssignDriverDialog.tsx` with the explicit planned-window input — ships together with, not after, 10D-4's enforcement logic reaching production** (finding #8; see the cross-subphase dependency note above). `ActiveDriver`'s new `driver_id`/`current_enrollment_id` fields (§2.4c) are consumed here instead of the dialog's current name-based lookup.
- Realtime invalidation wiring for the four events in §2.10.
- Gate: test 1, Next.js unit/component tests, mocked-backend E2E (`web/e2e/owner-operator-management.spec.ts`, `web/e2e/assignment-conflict.spec.ts`), including a test that the dialog submits `driver_id` and an explicit window, never relying on a default.

### 10D-6 — Live certification
- Full live-acceptance E2E suite against the real disposable QA Postgres (extends the existing Inbox/Dispatch/Load-Workspace suites' pattern).
- `tests/integration/test_assignments_overlap.py` (or the fallback-mechanism equivalent), `tests/integration/test_enrollment_backfill.py` (verifies the backfill logic is correct against the **synthetic** manifest used for QA certification, per owner decision 5 — a separate, later gate verifies it again against the real manifest only once real-data migration is actually scheduled, not as part of this subphase), the full D-02 concurrency test suite (§2.4b), and the production-rollback dry run (§2.14) against a QA snapshot standing in for "post-real-records" state.
- Full `DEFINITION_OF_DONE.md` gate run, including the owner-operator-specific checklist additions.
- Gate: every acceptance test in §2.12 passes against the real QA Postgres (not mocked), full regression suite green, human sign-off recorded, `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` confirmed still off in production pending 10D-5 and this subphase's own sign-off (`OWNER_OPERATOR_FEATURES_ENABLED` may be on in production by this point — see §2.14 for why the two are not the same gate). This is certification of **this phase's** readiness, not the full production cutover (that remains Phase 14).

### Files to create (across subphases, consolidated)
- `application/{drivers,enrollments,compliance,assignments}/{models,commands,queries}.py`.
- `api/schemas/{drivers,enrollments,compliance,assignments}.py`, `api/routers/{enrollments,compliance,assignments}.py`.
- `database/owner_operator_compliance_migration.sql` — **not written in this pass**; drafted only after 10D-1's feasibility/backfill-collection gate passes.
- `workers/` — compliance-alert scheduled job handler.
- `web/app/app/drivers/*`, `web/components/drivers/*`, `web/lib/api/{useDrivers,useEnrollments,useCompliance,useAssignments}.ts`.
- `tests/test_application_{drivers,enrollments,compliance,assignments}_commands.py`, `tests/test_api_{enrollments,compliance,assignments}.py` (extend `tests/test_api_drivers.py`).
- `tests/integration/test_assignments_overlap.py`, `tests/integration/test_enrollment_backfill.py`.
- `web/e2e/owner-operator-management.spec.ts`, `web/e2e/assignment-conflict.spec.ts`.

### Files to modify
- `services/dispatch_transition_service.py::apply_transition` — the integration point in §2.11; the single most important modification in this phase, since it's where the existing live write path gains the new safeguards.
- `application/loads/commands.py::transition_load` — passes through to the extended `apply_transition`, likely no signature change needed (eligibility/overlap failures surface as the same `ValidationError`/`ConflictError` types it already raises).
- `application/drivers/queries.py`, `api/routers/drivers.py`, `admin_pages.py`, `web/components/AppShell.tsx`, `web/lib/api/queryKeys.ts`, `docs/architecture/REALTIME_EVENTS.md` (add the four new channel contracts from §2.10).

### Explicit exclusions (unchanged)
Fleet maintenance/repair/depreciation (permanent); chassis/container tracking (Phase 10G); Motive integration, SMS delivery, the driver-facing secure-link mechanics themselves (Phase 12), AI/dispatcher-feedback work, QuickBooks integration; deletion of `pages_app/admin.py` or the old `create_driver` within this phase's implementation.

---

## 2.13 Backfill validation strategy (D-01 — corrected; disclosure per `CLAUDE.md` `#Database Safety`, not approved, not executed)

**Purpose:** add owner-operator enrollment numbering with history preservation, vehicle replacement history, compliance tracking with expiration alerting, and assignment conflict prevention — none of which exist today.

**New objects:** `driver_enrollments`, `driver_vehicle_history`, `compliance_item_types`, `driver_compliance_items`, `driver_compliance_alerts`, `driver_assignments`, `assignment_rejection_log` — seven new tables, one new sequence (`driver_number_seq`), one new Postgres extension (`btree_gist`, pending 10D-1's feasibility confirmation), plus the one-outstanding-per-load and lifecycle/time-range `CHECK`/unique additions from §2.4/§2.4d. **No existing column is dropped, retyped, or renamed.** `drivers`' existing truck-attribute columns become superseded-but-present legacy columns (§2.2), not removed.

**Database impact:** additive only. Every new table references existing tables (`drivers`, `loads`, `app_users`) by foreign key; no existing table's row shape changes.

**Corrected existing-data mapping (D-01 fixes the prior draft's blanket "every driver becomes Active" error):** before any row is inserted, 10D-1 produces a **reviewed backfill manifest** — one entry per current `drivers` row — with columns: `driver_id`, `legacy_status` (the current `drivers.status` value, verbatim), `resolved_enrollment_status`, `resolved_availability`, `business_driver_number` (collected from CaliTrans, not invented), `started_at` (from `hire_date` if present, else left null — never defaulted to the backfill run date), `ended_at` (left null unless an actual end date is known), and `needs_human_review` (boolean). The mapping rule:

| Legacy `drivers.status` | `driver_enrollments.status` | `availability` | Notes |
|---|---|---|---|
| `Active` | `Active` | `Active` | Straightforward case. |
| `Inactive` | **`Active`** | **`Inactive`** | Still enrolled (keeps `driver_number`/continuity) but not dispatchable — this is the status/availability split from §2.1, and the specific case the prior draft got wrong by collapsing it into a blanket `Active`. |
| `Historical` | **`Ended`** | n/a | **Never backfilled to `Active`.** `ended_at` set only if a real end date exists in the current data; otherwise left null with `needs_human_review` noting "historical, end date unknown" — null here does not mean "still active," `status='Ended'` is the authoritative signal. |
| null / blank / any value outside the three above | **no enrollment row created** | — | Added to the exception list; a human resolves the correct mapping before any row is inserted for that driver. A driver with no backfilled enrollment cannot be assigned or dispatched until resolved — the safe failure direction. |

- **Ambiguous/duplicate names** (two existing `drivers` rows with the same `driver_name`, relevant to D-05's identity-resolution fix) are also added to the exception list — flagged for human disambiguation, never silently merged or auto-resolved by picking one.
- Every backfilled (non-exception) enrollment gets exactly one `driver_vehicle_history` row populated from that driver's existing `truck_number`/`vin`/etc. columns — a direct copy, not a reinterpretation. **E-03 correction:** the row's `ended_at` is **not** unconditionally left null. If the enrollment's `resolved_enrollment_status='Ended'` (the legacy-`Historical` case), the vehicle-history row is backfilled as already-ended too — `ended_at` set to the enrollment's own `ended_at` if known, otherwise `ended_at_unknown=true` with `ended_at` left null — never leaving an `Ended` enrollment pointing at a vehicle-history row that still reads as "current." Only a `resolved_enrollment_status='Active'` enrollment's vehicle-history row is left with `ended_at` genuinely null. `suitability_status` is backfilled as `'Pending Verification'` regardless (consistent with §2.2 — no truck inherits a presumed-valid status from legacy data that never tracked verification at all).
- `compliance_item_types` is seeded with person-level item types only — `CDL`, `TWIC`, `MEDICAL_CERT` (E-05, §2.3) — every row `is_mandatory_for_dispatch = false` until regulatory verification completes. `INSPECTION` is not seeded here (it's vehicle-level, already on `driver_vehicle_history`). `INSURANCE` is deferred, not seeded, pending ownership classification (owner decision 6 — reconfirmed, no change).
- No `driver_compliance_items` rows are backfilled speculatively — compliance records start empty and are populated going forward as each driver's actual documents are verified, consistent with "never defaults to Valid" (§11.2).
- **Validation before execution:** the manifest is reviewed by a human (not just generated and trusted) before 10D-2's migration runs against even the QA Postgres — row counts, the exception list, and the status/availability mapping are checked by eye against the actual current roster, not just by the script's own logic.

**Test plan:** `tests/integration/test_enrollment_backfill.py` asserts, per manifest row: the correct `status`/`availability` pair for each legacy value (including that no `Historical` row ever lands as `Active`), that exception-listed drivers get zero enrollment rows, and that re-running the migration a second time is a no-op (idempotent) — against the disposable QA Postgres, not a mock.

## 2.14 Non-destructive production rollback strategy, and flag semantics (D-04, E-02)

### Four distinct flags, not one (E-02)

The prior draft's single `OWNER_OPERATOR_SAFEGUARDS_ENABLED` boolean conflated four genuinely different concerns, each with different safety properties:

| Flag | Controls | Safe to flip off at any time? |
|---|---|---|
| `OWNER_OPERATOR_WORKSPACE_VISIBLE` | Whether the new Next.js driver/enrollment/compliance/assignment screens are linked from `AppShell.tsx`'s nav. Purely cosmetic — the underlying commands enforce their own permissions/constraints regardless. | Yes, always — no enforcement implication either way. |
| `OWNER_OPERATOR_FEATURES_ENABLED` | Whether the new tables/commands are live at all: enrollments and compliance items can be created, and — critically — whether `apply_transition` begins creating a `driver_assignments` row for every driver/truck write. Once this is `true` and real assignment records exist, `loads."Driver Name"` and `driver_assignments` are coupled; this flag must not be flipped back to `false` at that point without reconciling the two (see "post-authoritative" rollback below) — it is a one-way door for live data, not a simple toggle. | Yes, before any real record exists through it. **No**, once real records exist — see below. |
| `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` | Whether the compliance hard-block actually blocks `create_assignment`/`apply_transition`. Does **not** control whether an assignment record is created (that's `FEATURES_ENABLED`'s job) and — per §2.11's note — **cannot** control the overlap constraint, which has no flag at all. Requires `FEATURES_ENABLED=true` to mean anything; requires 10D-5's explicit planned-window UI to have shipped before it is ever turned on in production. | **Not a preferred mitigation, even though it is mechanically safe to flip.** Turning it off is a *blanket* compliance bypass across every driver and load, not a scoped fix for whatever actually broke — see the corrected priority order below. Reserve it for a confirmed defect in the eligibility-check logic itself, not as the default response to an incident. |
| `OWNER_OPERATOR_MAINTENANCE_MODE` | An orthogonal, independent break-glass switch: when `true`, every write command in the new domain (enrollments, compliance, assignments) raises a clean "system in maintenance" error; reads are unaffected. For incident response, not a rollback mechanism — it freezes the domain rather than reverting it. | Yes, at any time, by design — this is its entire purpose. |

### Why "disable the feature" is not simply "revert to pre-phase behavior" once real data exists

The finding is correct that a prior application version is not automatically rollback-compatible merely because the migration was additive, and that disabling a flag post-activation must not silently create inconsistency. Spelled out:

- **Before `FEATURES_ENABLED` has ever been `true` in production:** no `driver_assignments` rows exist. Turning everything off (or redeploying the prior application version) reproduces exactly the pre-phase system — trivially safe, the "additive migration" argument genuinely holds here because nothing yet depends on the new tables.
- **After `FEATURES_ENABLED` has been `true` and real assignments exist:** `loads."Driver Name"` is now driven by `driver_assignments` rows, not an independent fact. Simply flipping `FEATURES_ENABLED` back to `false` (reverting to the old write path that never touches `driver_assignments`) would let a subsequent assignment change `loads."Driver Name"` with **no corresponding `driver_assignments` row** — exactly the "legacy projection inconsistent with the authoritative record" failure the finding names. **Once `FEATURES_ENABLED` is `true` in production with real data, it does not get turned back off** — the only flag meant to be toggled post-activation is `ELIGIBILITY_ENFORCED`, which degrades enforcement strictness without ever stopping assignment-record creation or weakening the (non-toggleable) overlap constraint. This is deliberately a narrower, safer "off switch" than the prior draft's single boolean implied.

### Production rollback (D-04)

**QA (disposable) rollback — unchanged, dropping is fine:** in the isolated QA Postgres, the rollback script may `DROP` the seven new tables, the sequence, and the extension freely — this environment is synthetic and disposable by design, and this is the rollback exercised repeatedly during 10D-1 through 10D-6's development.

**Production rollback is a different procedure, not the same script pointed at a different database.** Split explicitly by whether real business records exist yet:

- **Before the first real enrollment/compliance/assignment record exists in production:** a drop-based rollback is *conditionally* acceptable, but only if separately re-authorized at that specific moment — not blanket-approved by this planning document now.
- **After any real business record exists, dropping is never the rollback mechanism**, full stop. **Design correction (owner directive): production rollback must never silently bypass mandatory compliance restrictions** — the corrected priority order below reflects that `ELIGIBILITY_ENFORCED=false` is now the *last* resort among the flag-level options, not the first, because it is the one option that is itself a compliance bypass:
  1. **Scoped, per-record action (preferred first response):** decline/cancel the specific problematic assignment, or correct the specific compliance record, using the existing commands — fixes the actual incident without touching any global flag or affecting any other driver/load. Available at any time, requires no flag at all.
  2. **`OWNER_OPERATOR_MAINTENANCE_MODE=true` (preferred for a systemic incident):** freezes all writes to the new domain while the actual problem is diagnosed. Does not bypass compliance for anyone — it stops new assignments from being made at all, which is a strictly safer failure mode than permitting an uncompliant one through.
  3. **Compatible application rollback:** because every migration in this phase is additive only (§2.13), the *previous* application version continues to function unmodified against the columns it always used — but see the warning above: this is only a clean rollback if `FEATURES_ENABLED` has never been `true` against real data, or if the reverted version is itself still aware of `driver_assignments` (i.e., "roll back to an earlier *10D* build," not "roll back to pre-10D entirely" once live data exists).
  4. **Forward correction:** bad data written through the new paths is fixed with a targeted, disclosed corrective `UPDATE` — scoped, reviewed, with its own purpose/impact/rollback statement — never a drop-and-recreate.
  5. **Verified backup/restore (point-in-time recovery):** the last-resort mechanism for genuine corruption, using the same production backup/restore capability `PRODUCTION_READINESS.md` already requires be drilled — confirmed to cover these new tables too.
  6. **`OWNER_OPERATOR_ELIGIBILITY_ENFORCED=false` (last resort, not a default response):** only once the above are confirmed insufficient or inapplicable, and only when the actual problem is a confirmed defect in the eligibility-check logic itself (e.g. a bug causing false-positive blocks across many drivers) — because this option bypasses the mandatory-compliance restriction for every driver and load, not just the affected one, it is the one option this design treats as a last resort rather than a convenience switch.
- **No Streamlit fallback at any point** (`BUSINESS_REQUIREMENTS.md` §11.11).

**This disclosure is provided so the schema, backfill mapping, and rollback shape can be reviewed now. No SQL file will be created and no migration will run until a human explicitly approves this disclosure, the resolved decisions below, and 10D-1's feasibility-spike and backfill-manifest results.**

---

## Resolved decisions — second session (approved by the business, reflected above — see `BUSINESS_REQUIREMENTS.md` for full reasoning)

1. **Person/enrollment separation** — approved, with one-active-enrollment enforcement, real-number backfill, and assignment-to-enrollment referencing. §2.1.
2. **Hard-block dispatch eligibility** for missing/unverified/expired *mandatory* items, mandatory-ness itself data-driven and regulatory-gated. §2.3.
3. **Assignment-level planned windows**, separate from appointment time and actual execution timestamps. §2.4.
4. **`carriers` table retained**, no owner-operator carrier record required, removal deferred. §1 (Task 1 #4).
5. **Permission split** — operational (dispatcher) vs. compliance-approval/enrollment-termination (management). §2.7.
6. **Secure links preferred, no mandatory accounts**; external driver interactions deferred to Phase 12. §2.6/§2.11 (dispatcher-recorded responses only, this phase).
7. **Chassis/container operations split to Phase 10G**, renamed from the earlier "10D.2" placeholder specifically to avoid colliding with this phase's own 10D-0..10D-6 subphase numbers. §2.5.
8. **Minimal realtime invalidation events** — four events, no sensitive payload. §2.10.
9. **Plain sequential integer driver numbers**, database-generated, never reused. §2.1.
10. **`btree_gist`/`EXCLUDE` preferred**, feasibility verified in QA before final sign-off on the assignment table design; fallback must prove equivalent protection, not just be accepted as weaker. §2.4, gated in 10D-1.

## Architecture review dispositions — third session (D-01 through D-06, plus findings #7-9)

Each closes a defect or underspecified area the second session's design left standing; see `BUSINESS_REQUIREMENTS.md` §12 for the business-level framing.

- **D-01 (backfill status preservation)** — corrected: `status`/`availability` split, exception-review manifest, no invented dates. §2.1, §2.13.
- **D-02 (compliance/assignment concurrency)** — global lock-acquisition order defined across all seven interacting commands; eligibility check is lock-acquiring inside the assignment transaction, not a stale pre-check. §2.4b.
- **D-03 (assignment lifecycle concurrency)** — full transition matrix, terminal states, row-lock-per-transition, duplicate/concurrent/delayed-response handling defined. §2.4a.
- **D-04 (non-destructive production rollback)** — QA-drop vs. production (flag/redeploy/forward-correction/backup-restore) split explicitly; no Streamlit fallback. §2.14.
- **D-05 (stable driver identity)** — name-based resolution rejected; `driver_id`/`enrollment_id` at the API/command boundary; every existing write path enumerated, one flagged for required verification rather than assumed. §2.4c.
- **D-06 (database invariants)** — twelve invariants classified constraint-vs-command (extended further by E-01/E-03/E-04 in this third pass: the compliance-items missing-row/concurrent-insert protection, the backfill vehicle-history consistency rule, and the outstanding-assignment uniqueness). §2.4d.
- **Finding #7 (dispatcher permission)** — approved in principle, restated against the now-separate availability field, with an explicit write-side allowlist requirement (not just read-side DTOs). §2.7.
- **Finding #8 (planned window)** — the all-day default is **rejected** as a production mechanism; the explicit window UI is now a hard co-dependency with 10D-4's production activation, not a 10D-5 follow-up. §2.11, Task 4 header.
- **Finding #9 (regulatory verification)** — restated, no change: `compliance_item_types.is_mandatory_for_dispatch` stays data-driven and false-by-default pending verification.

## Still open or regulatory-only (carried forward, not resolved by this pass)

- `BUSINESS_REQUIREMENTS.md` §3.4 (registration/inspection field completeness, document storage), §4.4 (full compliance-item enumeration), §4.5 (alert delivery channel/recipient), §5.6 (decline-workflow details — also keeps `Accepted→Declined` disabled in the transition matrix, §2.4a, until answered), §6.3/§6.4 (Motive mechanism, Phase 11), §9.6 (deduction categories/settlement automation).
- §3.5, §4.7, §9.7 (regulatory verification — outside this document's authority to resolve; §4.7 specifically gates which `compliance_item_types` rows may ever be flipped to `is_mandatory_for_dispatch = true`).

---

## Deliverables index (this review's requested outputs A-K)

| Deliverable | Location |
|---|---|
| A. Updated architecture findings and dispositions | "Architecture review dispositions" above; `BUSINESS_REQUIREMENTS.md` §12 |
| B. Revised schema invariants | §2.4d (classification table); `CHECK`/unique additions throughout §2.1-§2.4 |
| C. Transaction and concurrency design | §2.4b |
| D. Assignment lifecycle transition matrix | §2.4a |
| E. Corrected backfill strategy | §2.13 |
| F. Non-destructive production rollback strategy | §2.14 |
| G. Updated permission matrix | §2.7 |
| H. Revised Phase 10D subphase dependencies | Task 4 header note + each subphase's updated gate |
| I. Updated acceptance and concurrency test matrix | §2.12 (tests 20-27 added), `TESTING_MATRIX.md` |
| J. Remaining business or regulatory decisions | "Still open or regulatory-only" above |
| K. Recommendation for Phase 10D-1 readiness | Below |

## K. Recommendation for Phase 10D-1 readiness

**Ready to proceed to 10D-1, conditional on explicit sign-off of this revision** — specifically: the status/availability split and backfill-exception process (§2.13), the rejection of the all-day default window as a production mechanism and the resulting 10D-4/10D-5 production-activation dependency (§2.11, Task 4), the `driver_id`-based identity resolution replacing name matching (§2.4c), the lock-ordering design (§2.4b), and the `DRIVER_OPERATIONAL_EDIT` capability-expansion flag (§2.7). None of these require further business input to begin 10D-1's work — they are engineering corrections to the *mechanism*, not new business questions. 10D-1 itself has two blocking deliverables before 10D-2 can start: the `btree_gist` feasibility spike and the human-collected driver-number/status backfill manifest — neither is something this planning pass can produce (one requires hands-on-QA-database verification, the other requires CaliTrans' own records), so 10D-1 is where this phase's first real dependency on the business/ops team outside this document sits. No code, migration, or database access has occurred in producing this document.
