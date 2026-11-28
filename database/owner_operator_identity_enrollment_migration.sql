-- Phase 10D-2: owner-operator identity/enrollment and vehicle-history
-- foundation. See docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md
-- Sec2.1/Sec2.2 for the full design and the D-01/E-01/E-03 corrections
-- this reflects (status/availability split, unknown-date markers, the
-- one-current vehicle-history index fix). Additive only - no existing
-- column on drivers/loads/any other table is dropped, retyped, or
-- renamed. Safe to run more than once.

create sequence if not exists driver_number_seq;

create table if not exists driver_enrollments (
    id bigserial primary key,
    driver_id bigint not null references drivers(id),
    driver_number integer not null unique,
    started_at date,
    started_at_unknown boolean not null default false,
    ended_at date,
    ended_at_unknown boolean not null default false,
    status text not null default 'Active'
        check (status in ('Active','Ended')),
    availability text not null default 'Active'
        check (availability in ('Active','Inactive')),
    version integer not null default 1,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint driver_enrollments_date_order
        check (started_at is null or ended_at is null or ended_at >= started_at),
    constraint driver_enrollments_no_date_if_unknown
        check (not (ended_at is not null and ended_at_unknown)),
    constraint driver_enrollments_active_not_unknown_ended
        check (not (status = 'Active' and ended_at_unknown))
);

create unique index if not exists uq_driver_enrollments_one_active
    on driver_enrollments (driver_id)
    where status = 'Active';

create or replace function set_driver_enrollments_updated_at()
returns trigger as $$
begin
    new.updated_at = now();
    return new;
end;
$$ language plpgsql;

drop trigger if exists trg_driver_enrollments_updated_at on driver_enrollments;
create trigger trg_driver_enrollments_updated_at
before update on driver_enrollments
for each row
execute function set_driver_enrollments_updated_at();

create table if not exists driver_vehicle_history (
    id bigserial primary key,
    enrollment_id bigint not null references driver_enrollments(id),
    truck_number text,
    vin text,
    license_plate text,
    truck_year integer,
    truck_make text,
    truck_weight numeric(12,2),
    truck_value numeric(12,2),
    registration_number text,
    registration_expires_on date,
    last_inspection_on date,
    inspection_result text,
    suitability_status text not null default 'Pending Verification'
        check (suitability_status in ('Pending Verification','Verified','Rejected')),
    suitability_verified_by bigint references app_users(id),
    suitability_verified_at timestamptz,
    started_at timestamptz,
    started_at_unknown boolean not null default false,
    ended_at timestamptz,
    ended_at_unknown boolean not null default false,
    created_at timestamptz not null default now(),
    constraint driver_vehicle_history_no_date_if_unknown
        check (not (ended_at is not null and ended_at_unknown))
);

-- Design correction (owner-directed, 2026-11-28): a plain `ended_at is
-- null` condition cannot distinguish "current truck" from "historical
-- truck, end date unknown" - both have ended_at = null. The index
-- condition excludes ended_at_unknown explicitly.
create unique index if not exists uq_driver_vehicle_history_one_current
    on driver_vehicle_history (enrollment_id)
    where ended_at is null and not ended_at_unknown;

create index if not exists idx_driver_vehicle_history_enrollment
    on driver_vehicle_history (enrollment_id);
