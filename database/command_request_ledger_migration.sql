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
-- Revision 8 (simplified MVP, SD1): close separates blocking from proof.
-- * Close always blocks the id for good (a closed row under the unique
--   key). It answers "closed" - no execution - only for an id issued at or
--   after the latest recovery boundary + 5 minutes. For an older id with no
--   row it still blocks, but answers 'outcome_unknown': history from before
--   a boundary may be incomplete, so absence proves nothing.
-- * A recovery boundary (command_ledger_boundaries, section 7) is recorded
--   by the migration itself (so a re-created ledger starts one) and by a
--   manager or administrator after every supported restore, rollback or
--   ledger repair, while the deployments, workers and scheduled jobs are
--   stopped; recording it is refused while any governed transaction is in
--   flight (55P03) or on a clock behind the ledger (P4E09).
-- * A claim for an id issued before the boundary that has no committed row
--   is refused (P4E07): an execution lost with the restored history can
--   never run again by exact retry. Surviving rows replay as before.
-- * The 5 minutes is the admission skew bound: an id that ran before a
--   boundary was admitted at most 5 minutes before its issue time, and
--   before the boundary, so it was issued before boundary + 5 minutes.
-- * Ordering (revision 8.1): claim and close take the ledger's write lock
--   (ROW EXCLUSIVE, which conflicts with the boundary's SHARE lock) before
--   anything reads the boundary, and only under READ COMMITTED (P4E16), so
--   the boundary they judge by is the one committed when they hold the lock;
--   no boundary can commit until they finish. Every lock wait inside claim
--   and close - the table lock and the wait for an uncommitted original with
--   the same id (revision 8.2) - is bounded by the caller's lock_timeout, or
--   5 s when it has none (55P03).
-- * An outcome_unknown id is resolved only by an active manager or
--   administrator, with evidence, written once (section 8); a repeat is a
--   new request. Revision 6/7 machinery (fingerprint, certification,
--   generations, deployment markers, invalidation) is not part of the MVP.
--
-- The row is inserted by the command's own transaction, after the current
-- account is authorized and before any operational lock, and completed in
-- that same transaction - so a committed row always carries its outcome
-- (checked at commit by trg_command_requests_completed), and a failed or
-- refused request leaves no row at all.
--
-- Locking (PR #41 lessons, R3/R4; LC-01B.3A-R1, R2): section 0 takes every
-- lock this transaction needs on an existing table before anything else,
-- measured on a fresh install and on reapplication over a retained ledger:
-- * app_users - the foreign keys need SHARE ROW EXCLUSIVE on it, which every
--   command's FOR SHARE account check (ROW SHARE) does not conflict with, but
--   account writes (ROW EXCLUSIVE) do;
-- * on reapplication after the default (retaining) rollback, the ledger
--   tables that already exist - re-creating their triggers needs ACCESS
--   EXCLUSIVE, which conflicts with every ledger reader and writer;
-- * schema_migrations, when it exists - the runner registers this file there
--   in this same transaction, after the last statement below and with every
--   lock above still held. SHARE ROW EXCLUSIVE conflicts with any other
--   writer, so no uncommitted registration can be in the way either; plain
--   reads of the table continue.
-- All of them are taken NOWAIT inside one subtransaction, so a refusal of
-- any one releases the others and the script retries holding nothing,
-- within one budget: lock_timeout (30 s when unset) counted from the start
-- of this transaction, checked before and after every attempt, sleeps
-- capped at what remains. Past it: SQLSTATE 55P03, and the runner's
-- per-file transaction rolls back, changing nothing. No later statement
-- waits on a table lock, the registration included: the tables it creates
-- are new, and it needs nothing stronger on the others.
--
-- What is left - a lock on something else, such as the sequence behind
-- schema_migrations.id - is bounded by lock_timeout through the end of the
-- transaction: the caller's own when it has one, otherwise 30 s, set for
-- this transaction only once the locks are held. Scope: lock_timeout bounds
-- each lock wait, not the time statements or the commit itself take.
-- The file contains no percent sign (the runner passes it through psycopg's
-- pyformat).
--
-- Idempotent: re-running it changes nothing.

-- 0. Every lock on an existing table, bounded, all-or-nothing, never queued ---
do $$
declare
    budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
    elapsed interval := interval '0';
    mark timestamptz := now();
    tick timestamptz;
    acquired boolean;
    retained text;
begin
    loop
        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;

        acquired := false;
        begin
            lock table app_users in share row exclusive mode nowait;
            -- The ledger tables a retaining rollback left behind, in the
            -- destructive rollback's order.
            select string_agg(quote_ident(t), ', ' order by o) into retained
            from unnest(array['command_requests', 'command_request_resolutions', 'command_ledger_boundaries'])
                with ordinality as u(t, o)
            where to_regclass(t) is not null;
            if retained is not null then
                execute 'lock table ' || retained || ' in access exclusive mode nowait';
            end if;
            -- Where the runner registers this file before it commits.
            if to_regclass('schema_migrations') is not null then
                lock table schema_migrations in share row exclusive mode nowait;
            end if;
            acquired := true;
        exception when lock_not_available then
            null;            -- the subtransaction's rollback releases whatever it had taken
        end;

        tick := clock_timestamp();
        elapsed := elapsed + greatest(tick - mark, interval '0');
        mark := tick;
        exit when elapsed >= budget;
        if acquired then
            -- Any later lock wait in this transaction stays bounded, the runner's registration included.
            if nullif(current_setting('lock_timeout'), '0') is null then
                perform set_config('lock_timeout', '30s', true);
            end if;
            return;
        end if;

        perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
    end loop;
    raise exception using
        errcode = 'lock_not_available',
        message = 'M-01: app_users, the retained ledger tables or schema_migrations were not available within ' || budget::text
            || '; nothing was changed - retry when they are idle',
        hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
end
$$;

-- 1. The ledger ----------------------------------------------------------------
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

-- 1a. Recovery boundaries (revision 8) -------------------------------------------
-- Append-only. The newest recorded_at is the current boundary; the stamp
-- trigger (section 7) takes recorded_at from the server clock.
create table if not exists command_ledger_boundaries (
    id integer generated always as identity primary key,
    recorded_at timestamptz not null,
    reason text not null
        constraint command_ledger_boundaries_reason
        check (reason in ('ledger_created', 'restore', 'rollback', 'ledger_repair')),
    recorded_by integer references app_users (id) on delete restrict,
    note text not null,
    constraint command_ledger_boundaries_recorder check ((reason = 'ledger_created') = (recorded_by is null)),
    constraint command_ledger_boundaries_note_present check (length(btrim(note)) > 0)
);

-- 1b. Resolutions of unknown outcomes (revision 8, section 8) ---------------------
create table if not exists command_request_resolutions (
    ledger_id bigint primary key references command_requests (id) on delete restrict,
    resolution text not null
        constraint command_request_resolutions_resolution check (resolution in ('executed', 'not_executed')),
    resolved_by integer not null references app_users (id) on delete restrict,
    resolved_at timestamptz not null default clock_timestamp(),
    evidence text not null,
    constraint command_request_resolutions_evidence_present check (length(btrim(evidence)) > 0)
);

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
begin
    -- This is the single claim-admission instant, not the transaction start.
    -- BEFORE INSERT also runs for INSERT ... ON CONFLICT DO NOTHING, so an
    -- expired replay is refused before the conflict lookup.
    if substr(new.request_id::text, 15, 1) <> '7'
       or substr(new.request_id::text, 20, 1) not in ('8', '9', 'a', 'b') then
        raise exception using errcode = 'P4E03', message = 'request_id_not_uuidv7';
    end if;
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
    -- Revision 8: no execution for an id from before the latest boundary
    -- unless its committed row survived (then the insert conflicts and the
    -- claim replays). Committed rows are visible here; an id with no
    -- committed row is refused rather than waited for.
    if new.kind = 'command' and current_setting('transaction_isolation') <> 'read committed' then
        raise exception using errcode = 'P4E16', message = 'read_committed_required';
    end if;
    if new.kind = 'command' and command_request_before_boundary(new.request_id)
       and not exists (select 1 from command_requests cr
                        where cr.account_id = new.account_id and cr.request_id = new.request_id) then
        raise exception using errcode = 'P4E07', message = 'request_outcome_unknown';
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

-- Revision 8.1: enter the ledger before judging anything by its boundary.
-- ROW EXCLUSIVE is the lock the INSERT takes anyway, so no new lock order
-- arises; taking it first means a boundary being recorded (SHARE) has either
-- committed - and is visible to every later statement under READ COMMITTED -
-- or cannot start until this transaction ends (it is refused with 55P03,
-- NOWAIT). A REPEATABLE READ or SERIALIZABLE snapshot could predate the
-- boundary, so those levels are refused.
-- Revision 8.2: the bounded wait now covers the whole identity arbitration,
-- not only the table lock. When the caller has no lock_timeout (0), it is
-- set to 5 s for the transaction-local scope here and stays in force through
-- the INSERT ... ON CONFLICT, whose wait for an uncommitted original with the
-- same (account_id, request_id) is a lock wait on that transaction. The
-- caller's own non-zero lock_timeout is never changed. The value to restore
-- is returned; command_request_leave_ledger restores it on every normal
-- return. On any error the transaction (or the caller's savepoint) aborts,
-- and PostgreSQL reverts the transaction-local setting with it.
-- lock_timeout bounds each lock wait, not the call: a claim or close can wait
-- once for the table lock and once for the original, so its worst case is
-- about twice the timeout. An overall deadline is the caller's
-- statement_timeout (or transaction_timeout on PostgreSQL 17).
create or replace function command_request_enter_ledger() returns text
language plpgsql as $$
declare
    prior text := current_setting('lock_timeout');
begin
    if current_setting('transaction_isolation') <> 'read committed' then
        raise exception using errcode = 'P4E16', message = 'read_committed_required';
    end if;
    if prior = '0' then
        perform set_config('lock_timeout', '5s', true);
    end if;
    lock table command_requests in row exclusive mode;
    return prior;
end
$$;

create or replace function command_request_leave_ledger(p_prior text) returns void
language plpgsql as $$
begin
    if p_prior = '0' then
        perform set_config('lock_timeout', p_prior, true);
    end if;
end
$$;

-- 6. One identity on every path that returns or acknowledges an outcome --------------
-- The command's own transaction calls command_request_claim after
-- authorize_current and before any operational lock. A conflicting insert
-- waits on the unique key for an in-flight original; after it commits, the
-- stored identity is compared before anything is returned.
create or replace function command_request_claim(
    p_account_id integer, p_request_id uuid, p_command text, p_hash_version smallint, p_request_hash bytea,
    p_aggregate_type text, p_aggregate_id bigint)
returns table (request_state text, claim_id bigint, recorded_result jsonb)
language plpgsql as $$
declare
    existing command_requests;
    prior_lock_timeout text;
begin
    prior_lock_timeout := command_request_enter_ledger();
    insert into command_requests (account_id, request_id, command, hash_version, request_hash,
                                  aggregate_type, aggregate_id)
    values (p_account_id, p_request_id, p_command, p_hash_version, p_request_hash, p_aggregate_type, p_aggregate_id)
    on conflict (account_id, request_id) do nothing
    returning id into claim_id;
    if claim_id is not null then
        perform command_request_leave_ledger(prior_lock_timeout);
        request_state := 'claimed';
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
    if existing.kind = 'closed' then
        raise exception using errcode = 'P4E06', message = 'request_closed';
    end if;
    if existing.hash_version is distinct from p_hash_version
       or existing.request_hash is distinct from p_request_hash then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    perform command_request_leave_ledger(prior_lock_timeout);
    request_state := 'replay';
    claim_id := existing.id;
    recorded_result := existing.result;
    return next;
end
$$;

-- Close: blocks an unresolved id for good, without content, at any age after
-- issue, and returns an outcome only for the same identity. Revision 8: with
-- no row, it answers 'closed' (no execution) only for an id from after the
-- latest boundary; for an older id it blocks and answers 'outcome_unknown'.
create or replace function command_request_close(
    p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text, p_aggregate_id bigint)
returns table (request_state text, recorded_result jsonb)
language plpgsql as $$
declare
    inserted_id bigint;
    existing command_requests;
    tombstone jsonb;
    prior_lock_timeout text;
begin
    -- Revision 8.1: lock first, then judge by the boundary committed now.
    prior_lock_timeout := command_request_enter_ledger();
    tombstone := case when command_request_before_boundary(p_request_id)
                      then jsonb_build_object('closed', true, 'outcome', 'unknown')
                      else jsonb_build_object('closed', true) end;
    insert into command_requests (account_id, request_id, command, kind, aggregate_type, aggregate_id,
                                  result, completed_at)
    values (p_account_id, p_request_id, p_command, 'closed', p_aggregate_type, p_aggregate_id,
            tombstone, clock_timestamp())
    on conflict (account_id, request_id) do nothing
    returning id into inserted_id;
    if inserted_id is not null then
        perform command_request_leave_ledger(prior_lock_timeout);
        request_state := case when tombstone->>'outcome' is not null then 'outcome_unknown' else 'closed' end;
        recorded_result := tombstone;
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
    perform command_request_leave_ledger(prior_lock_timeout);
    select * into request_state, recorded_result from command_request_row_state(existing, 'already_closed');
    return next;
end
$$;

-- Lookup: read-only, takes no lock and never waits. 'no_record' (an id from
-- after the latest boundary) is not proof of non-execution - an original may
-- still be in flight, or a boundary may be committing - and only close gives
-- a definitive answer. 'outcome_unknown': no row, from
-- before the boundary, or an unresolved outcome_unknown block.
create or replace function command_request_lookup(
    p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text, p_aggregate_id bigint)
returns table (request_state text, recorded_result jsonb)
language plpgsql stable as $$
declare
    existing command_requests;
begin
    select * into existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if not found then
        request_state := case when command_request_before_boundary(p_request_id)
                              then 'outcome_unknown' else 'no_record' end;
        return next;
        return;
    end if;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    select * into request_state, recorded_result from command_request_row_state(existing, 'closed');
    return next;
end
$$;

-- The answer a stored row gives: committed, closed, outcome_unknown (an
-- unresolved block from before a boundary) or resolved (with the resolution).
create or replace function command_request_row_state(
    existing command_requests, closed_word text, out request_state text, out recorded_result jsonb)
language plpgsql stable as $$
declare
    resolved command_request_resolutions;
begin
    recorded_result := existing.result;
    if existing.kind = 'command' then
        request_state := 'committed';
        return;
    end if;
    if existing.result->>'outcome' is distinct from 'unknown' then
        request_state := closed_word;
        return;
    end if;
    select * into resolved from command_request_resolutions r where r.ledger_id = existing.id;
    if not found then
        request_state := 'outcome_unknown';
        return;
    end if;
    request_state := 'resolved';
    recorded_result := existing.result || jsonb_build_object('resolution', resolved.resolution,
                                                             'resolved_at', resolved.resolved_at);
end
$$;

-- 7. Recovery boundaries (revision 8) ---------------------------------------------
create or replace function command_request_before_boundary(p_request_id uuid) returns boolean
language sql stable as $$
    -- No boundary at all (never the case after the migration) counts as before.
    select coalesce(command_request_issued_at(p_request_id) < max(b.recorded_at) + interval '5 minutes', true)
      from command_ledger_boundaries b
$$;

create or replace function command_ledger_boundaries_stamp() returns trigger
language plpgsql as $$
declare
    latest_boundary timestamptz;
    latest_admitted timestamptz;
begin
    new.recorded_at := clock_timestamp();
    select max(b.recorded_at) into latest_boundary from command_ledger_boundaries b;
    select max(r.created_at) into latest_admitted from command_requests r;
    if new.recorded_at <= latest_boundary or new.recorded_at <= latest_admitted then
        raise exception using errcode = 'P4E09', message = 'ledger_clock_regression';
    end if;
    return new;
end
$$;

drop trigger if exists trg_command_ledger_boundaries_stamp on command_ledger_boundaries;
create trigger trg_command_ledger_boundaries_stamp
    before insert on command_ledger_boundaries
    for each row execute function command_ledger_boundaries_stamp();

create or replace function command_ledger_append_only() returns trigger
language plpgsql as $$
begin
    raise exception using errcode = 'integrity_constraint_violation',
        message = 'M-01: recovery boundaries and resolutions are append-only';
end
$$;

drop trigger if exists trg_command_ledger_boundaries_immutable on command_ledger_boundaries;
create trigger trg_command_ledger_boundaries_immutable
    before update or delete on command_ledger_boundaries
    for each row execute function command_ledger_append_only();

drop trigger if exists trg_command_ledger_boundaries_truncate on command_ledger_boundaries;
create trigger trg_command_ledger_boundaries_truncate
    before truncate on command_ledger_boundaries
    for each statement execute function command_ledger_append_only();

-- Only an active manager or administrator records a boundary or a resolution.
create or replace function command_ledger_require_resolver(p_user_id integer) returns void
language plpgsql stable as $$
begin
    if not exists (select 1 from app_users u
                    where u.id = p_user_id and u.is_active and u.role in ('manager', 'admin')) then
        raise exception using errcode = 'P4E14', message = 'not_authorized_for_recovery';
    end if;
end
$$;

-- Step 4 of the supported procedure (section 4.12). NOWAIT: refused with
-- 55P03 while any governed transaction holds the ledger, so the boundary is
-- never recorded with an execution in flight; the share lock also keeps new
-- ones out until it commits.
create or replace function command_ledger_record_boundary(p_operator_id integer, p_reason text, p_note text)
returns table (boundary_id integer, recorded_at timestamptz, accepting_from timestamptz)
language plpgsql as $$
declare
    inserted command_ledger_boundaries;
begin
    perform command_ledger_require_resolver(p_operator_id);
    begin
        lock table command_requests, command_request_resolutions in share mode nowait;
    exception when lock_not_available then
        raise exception using errcode = 'lock_not_available', message = 'maintenance_isolation_incomplete',
            hint = 'a governed transaction is still active: stop the deployments, workers and scheduled jobs and end their sessions';
    end;
    insert into command_ledger_boundaries (reason, recorded_by, note)
    values (p_reason, p_operator_id, p_note)
    returning * into inserted;
    boundary_id := inserted.id;
    recorded_at := inserted.recorded_at;
    accepting_from := inserted.recorded_at + interval '5 minutes';
    return next;
end
$$;

-- 8. Authorized, audited resolution of an unknown outcome (revision 8, SD4) ------------
drop trigger if exists trg_command_request_resolutions_immutable on command_request_resolutions;
create trigger trg_command_request_resolutions_immutable
    before update or delete on command_request_resolutions
    for each row execute function command_ledger_append_only();

drop trigger if exists trg_command_request_resolutions_truncate on command_request_resolutions;
create trigger trg_command_request_resolutions_truncate
    before truncate on command_request_resolutions
    for each statement execute function command_ledger_append_only();

-- Only an outcome_unknown block (written by close) can be resolved, once, by
-- an active manager or administrator, with evidence, for the same identity.
-- 'executed': the client marks the operation done. 'not_executed': the
-- client may repeat it, as a new request with a new id.
create or replace function command_request_resolve(
    p_resolver_id integer, p_account_id integer, p_request_id uuid, p_command text, p_aggregate_type text,
    p_aggregate_id bigint, p_resolution text, p_evidence text)
returns table (request_state text, recorded_result jsonb)
language plpgsql as $$
declare
    existing command_requests;
    inserted_id bigint;
begin
    perform command_ledger_require_resolver(p_resolver_id);
    select * into existing from command_requests cr
     where cr.account_id = p_account_id and cr.request_id = p_request_id;
    if not found then
        raise exception using errcode = 'P4E15', message = 'resolution_not_applicable';
    end if;
    if existing.command is distinct from p_command
       or existing.aggregate_type is distinct from p_aggregate_type
       or existing.aggregate_id is distinct from p_aggregate_id then
        raise exception using errcode = 'P4E05', message = 'request_id_reused';
    end if;
    if existing.kind <> 'closed' or existing.result->>'outcome' is distinct from 'unknown' then
        raise exception using errcode = 'P4E15', message = 'resolution_not_applicable';
    end if;
    insert into command_request_resolutions (ledger_id, resolution, resolved_by, evidence)
    values (existing.id, p_resolution, p_resolver_id, p_evidence)
    on conflict (ledger_id) do nothing
    returning ledger_id into inserted_id;
    select * into request_state, recorded_result from command_request_row_state(existing, 'closed');
    if inserted_id is null then
        request_state := 'already_resolved';
    end if;
    return next;
end
$$;

-- 9. The first boundary: the ledger starts here (also after a drop rollback
-- and re-application). Re-running the file adds nothing.
insert into command_ledger_boundaries (reason, note)
select 'ledger_created', 'M-01 ledger created'
 where not exists (select 1 from command_ledger_boundaries);

-- Rollback (owner-approved only; never executed by the migration runner).
-- Canonical copies: docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md, sections
-- 3.3 (default) and 3.4 (destructive). tests/test_m01_record_sync.py keeps
-- these blocks and the forward SQL above identical to the canonical record.
--
-- Default rollback (D6): retain the ledger and deregister the migration only.
-- rollback-retain: begin
-- begin;
-- delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
-- commit;
-- rollback-retain: end
--
-- Destructive rollback: separate written owner approval only. Stop the
-- deployments, workers and the process-jobs.yml workflow first (section 4.12).
-- rollback-drop: begin
-- begin;
-- do $$
-- declare
--     budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
--     elapsed interval := interval '0';
--     mark timestamptz := now();
--     tick timestamptz;
--     acquired boolean;
-- begin
--     loop
--         tick := clock_timestamp();
--         elapsed := elapsed + greatest(tick - mark, interval '0');
--         mark := tick;
--         exit when elapsed >= budget;
--
--         acquired := false;
--         begin
--             lock table app_users, command_requests, command_request_resolutions, command_ledger_boundaries
--                 in access exclusive mode nowait;
--             -- Where this rollback deregisters M-01 (LC-01B.3A-R3): the table, as the
--             -- forward script takes it, and M-01's own row, so the final delete
--             -- cannot wait with the locks above held.
--             lock table schema_migrations in share row exclusive mode nowait;
--             perform 1 from schema_migrations where filename = 'command_request_ledger_migration.sql'
--                 for update nowait;
--             acquired := true;
--         exception when lock_not_available then
--             null;
--         end;
--
--         tick := clock_timestamp();
--         elapsed := elapsed + greatest(tick - mark, interval '0');
--         mark := tick;
--         exit when elapsed >= budget;
--         if acquired then
--             -- Any later lock wait in this transaction stays bounded.
--             if nullif(current_setting('lock_timeout'), '0') is null then
--                 perform set_config('lock_timeout', '30s', true);
--             end if;
--             return;
--         end if;
--
--         perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
--     end loop;
--     raise exception using
--         errcode = 'lock_not_available',
--         message = 'M-01 rollback: app_users, the ledger tables and the schema_migrations registration were not all available within ' || budget::text
--             || '; nothing was changed - retry when they are idle',
--         hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
-- end
-- $$;
-- -- The row-state helper takes the ledger's row type, so it goes before the table.
-- drop function if exists command_request_row_state(command_requests, text);
-- drop table if exists command_request_resolutions;
-- drop table if exists command_requests;
-- drop table if exists command_ledger_boundaries;
-- drop function if exists command_request_resolve(integer, integer, uuid, text, text, bigint, text, text);
-- drop function if exists command_ledger_record_boundary(integer, text, text);
-- drop function if exists command_ledger_require_resolver(integer);
-- drop function if exists command_ledger_append_only();
-- drop function if exists command_ledger_boundaries_stamp();
-- drop function if exists command_request_before_boundary(uuid);
-- drop function if exists command_request_enter_ledger();
-- drop function if exists command_request_leave_ledger(text);
-- drop function if exists command_requests_guard();
-- drop function if exists command_requests_completed();
-- drop function if exists command_requests_stamp();
-- drop function if exists command_request_claim(integer, uuid, text, smallint, bytea, text, bigint);
-- drop function if exists command_request_close(integer, uuid, text, text, bigint);
-- drop function if exists command_request_lookup(integer, uuid, text, text, bigint);
-- drop function if exists command_requests_retained();
-- drop function if exists command_request_window_state(timestamptz, timestamptz);
-- drop function if exists command_request_issued_at(uuid);
-- delete from schema_migrations where filename = 'command_request_ledger_migration.sql';
-- commit;
-- rollback-drop: end
