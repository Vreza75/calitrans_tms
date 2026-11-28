-- Phase 10D-3 (DRAFT ONLY - not executed during 10D-1C, not registered
-- in scripts/run_migrations.py::MIGRATION_ORDER yet). See
-- docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md Sec2.3 for the
-- full design and the E-01/E-05 corrections this reflects (person-level
-- item types only, is_current + concurrent-first-insert protection).
-- Depends on owner_operator_identity_enrollment_migration.sql (drivers,
-- app_users already exist independently). Safe to run more than once,
-- once approved for execution.

create table if not exists compliance_item_types (
    item_type text primary key,
    display_name text not null,
    is_mandatory_for_dispatch boolean not null default false,
    description text
);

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

create unique index if not exists uq_driver_compliance_items_one_current
    on driver_compliance_items (driver_id, item_type)
    where is_current;

create table if not exists driver_compliance_alerts (
    id bigserial primary key,
    compliance_item_id bigint not null references driver_compliance_items(id),
    threshold_days integer not null,
    triggered_at timestamptz not null default now(),
    acknowledged_at timestamptz,
    acknowledged_by bigint references app_users(id),
    unique (compliance_item_id, threshold_days)
);
