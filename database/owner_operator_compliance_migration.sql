-- Phase 10D-3: owner-operator compliance tracking, expiration alerting,
-- and vehicle-suitability-verification concurrency support. See
-- docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md Sec2.3 for the
-- full design and the E-01/E-05 corrections this reflects (person-level
-- item types only, is_current + concurrent-first-insert protection).
-- Depends on owner_operator_identity_enrollment_migration.sql (drivers,
-- driver_vehicle_history, app_users already exist independently).
-- Additive only - no existing column on drivers/driver_enrollments/
-- driver_vehicle_history/any other table is dropped, retyped, or
-- renamed. Safe to run more than once.

create table if not exists compliance_item_types (
    item_type text primary key,
    display_name text not null,
    is_mandatory_for_dispatch boolean not null default false,
    description text
);

-- Every row starts is_mandatory_for_dispatch = false. Flipping any row to
-- true is a data change requiring the same CLAUDE.md #Database Safety
-- disclosure as a migration, and should happen only after
-- BUSINESS_REQUIREMENTS.md Sec3.5/Sec4.7's regulatory verification
-- completes - unresolved as of this migration. Nothing in this file, and
-- no command this phase adds, flips any row to true.
insert into compliance_item_types (item_type, display_name, is_mandatory_for_dispatch, description)
values
    ('CDL', 'Commercial Driver''s License', false, 'Person-level. Mandatory-for-dispatch pending BUSINESS_REQUIREMENTS.md Sec4.7 regulatory verification.'),
    ('TWIC', 'Transportation Worker Identification Credential', false, 'Person-level. Mandatory-for-dispatch pending regulatory verification.'),
    ('MEDICAL_CERT', 'DOT Medical Certification', false, 'Person-level. Mandatory-for-dispatch pending regulatory verification.')
on conflict (item_type) do nothing;

create table if not exists driver_compliance_items (
    id bigserial primary key,
    driver_id bigint not null references drivers(id),
    item_type text not null references compliance_item_types(item_type),
    identifier text,
    issued_on date,
    expires_on date,
    supersedes_item_id bigint references driver_compliance_items(id),
    status text not null default 'Pending Verification'
        check (status in ('Pending Verification','Verified','Rejected','Expired')),
    is_current boolean not null default true,
    verified_by bigint references app_users(id),
    verified_at timestamptz,
    version integer not null default 1,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- E-01: prevents the missing-row/concurrent-first-insert race directly -
-- there is no existing row to SELECT ... FOR UPDATE when a driver has
-- never had a compliance item of this type before, so a row lock cannot
-- protect two concurrent first-ever inserts; this partial unique index
-- is the only mechanism that can (whichever INSERT commits first wins,
-- the second gets a unique-violation, surfaced by
-- application/compliance/commands.py as a clean ConflictError).
create unique index if not exists uq_driver_compliance_items_one_current
    on driver_compliance_items (driver_id, item_type)
    where is_current;

create index if not exists idx_driver_compliance_items_driver
    on driver_compliance_items (driver_id);

create or replace function set_driver_compliance_items_updated_at()
returns trigger as $$
begin
    new.updated_at = now();
    return new;
end;
$$ language plpgsql;

drop trigger if exists trg_driver_compliance_items_updated_at on driver_compliance_items;
create trigger trg_driver_compliance_items_updated_at
before update on driver_compliance_items
for each row
execute function set_driver_compliance_items_updated_at();

create table if not exists driver_compliance_alerts (
    id bigserial primary key,
    compliance_item_id bigint not null references driver_compliance_items(id),
    threshold_days integer not null,
    triggered_at timestamptz not null default now(),
    acknowledged_at timestamptz,
    acknowledged_by bigint references app_users(id),
    -- Idempotency for the scheduled alert sweep (workers/compliance_handlers.py):
    -- re-running the sweep any number of times for the same item/threshold
    -- pair inserts at most one row - see application/compliance/commands.py
    -- ::run_compliance_alert_sweep's ON CONFLICT DO NOTHING.
    unique (compliance_item_id, threshold_days)
);

create index if not exists idx_driver_compliance_alerts_item
    on driver_compliance_alerts (compliance_item_id);

-- 10D-3 addition to the certified 10D-2 table, additive only: a version
-- column so application/compliance/commands.py::verify_vehicle_suitability
-- can apply the same required-optimistic-concurrency-token discipline
-- Codex finding #3/#4 established for driver_enrollments - this column
-- did not exist when driver_vehicle_history was created, because nothing
-- in 10D-2 updated an existing vehicle-history row's own fields in
-- place (replace_truck only ends a row via ended_at/ended_at_unknown,
-- never touches suitability_status). Default 1 backfills every existing
-- row safely; no 10D-2 command reads or writes this column, so the
-- certified 10D-2 behavior (replace_truck, end_enrollment) is unchanged.
alter table driver_vehicle_history add column if not exists version integer not null default 1;
