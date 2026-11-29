-- Phase 10D-4: owner-operator assignment safeguards. See
-- docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md Sec2.4/Sec2.4d
-- for the full design (D-03/D-05/D-06/E-04 corrections: one-outstanding-
-- per-load - approved, owner decision 1 - lifecycle status CHECK,
-- time-range CHECK). Requires owner_operator_identity_enrollment_
-- migration.sql (driver_enrollments) and the btree_gist extension -
-- confirmed feasible against the disposable QA target in the 10D-1A/1B
-- pass (docs/architecture/PHASE_10D_1_QA_PREP.md Sec R.4). Additive
-- only - no existing column/table is dropped, retyped, or renamed.
-- Safe to run more than once.

create extension if not exists btree_gist;

create table if not exists driver_assignments (
    id bigserial primary key,
    enrollment_id bigint not null references driver_enrollments(id),
    load_id bigint not null references loads(id),
    planned_starts_at timestamptz not null,
    planned_ends_at timestamptz not null,
    appointment_at timestamptz,
    actual_start_at timestamptz,
    actual_end_at timestamptz,
    status text not null default 'Proposed'
        check (status in ('Proposed','Accepted','Declined','Cancelled','Completed','Released')),
    decline_reason text,
    version integer not null default 1,
    created_at timestamptz not null default now(),
    responded_at timestamptz,
    constraint driver_assignments_valid_window
        check (planned_ends_at > planned_starts_at),
    constraint driver_assignments_no_overlap
        exclude using gist (
            enrollment_id with =,
            tstzrange(planned_starts_at, planned_ends_at) with &&
        )
        where (status in ('Proposed','Accepted'))
);

-- E-04 / owner decision 1 (approved, not pending): at most one
-- outstanding (Proposed or Accepted) assignment per load at a time.
create unique index if not exists uq_driver_assignments_one_outstanding_per_load
    on driver_assignments (load_id)
    where status in ('Proposed','Accepted');

create index if not exists idx_driver_assignments_enrollment
    on driver_assignments (enrollment_id);

create index if not exists idx_driver_assignments_load
    on driver_assignments (load_id);

create table if not exists assignment_rejection_log (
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

create index if not exists idx_assignment_rejection_log_enrollment
    on assignment_rejection_log (enrollment_id);
