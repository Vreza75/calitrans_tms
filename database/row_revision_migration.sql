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

-- Rollback (run only after the application code that reads row_revision has
-- been rolled back; one transaction). It first takes the three tables
-- and the registration together, so no writer is in flight or can
-- commit while it runs: the floor it then samples covers every revision
-- ever issued (R2-P2-02). It records the floor before dropping anything
-- and keeps row_revision_floor: that table is the rollback/reapply
-- safeguard. Drop it only with written owner approval, and only if M-02
-- will never be applied again to this database. Its wait is bounded
-- exactly as above (R4): lock_timeout, else 30 s, from the transaction's
-- start; past it, it fails with 55P03 - roll the transaction back (psql
-- needs an explicit rollback after an error) and nothing has changed.
--
-- begin;
-- do $$
-- declare
--     budget interval := coalesce(nullif(current_setting('lock_timeout'), '0')::interval, interval '30 seconds');
--     elapsed interval := interval '0';   -- only ever grows (see "Budget" above)
--     mark timestamptz := now();          -- the budget counts from the transaction's start
--     tick timestamptz;
--     acquired boolean;
-- begin
--     loop
--         -- Before every attempt, the first and every retry.
--         tick := clock_timestamp();
--         elapsed := elapsed + greatest(tick - mark, interval '0');
--         mark := tick;
--         exit when elapsed >= budget;
--
--         acquired := false;
--         begin
--             lock table order_intake_drafts, order_intake, loads in access exclusive mode nowait;
--             lock table schema_migrations in share row exclusive mode nowait;
--             perform 1 from schema_migrations where filename = 'row_revision_migration.sql'
--                 for update nowait;
--             acquired := true;
--         exception when lock_not_available then
--             null;  -- the subtransaction released whatever this attempt took
--         end;
--
--         -- After the attempt, failed or successful: a success past the budget
--         -- is refused too (the locks go with the transaction's rollback).
--         tick := clock_timestamp();
--         elapsed := elapsed + greatest(tick - mark, interval '0');
--         mark := tick;
--         exit when elapsed >= budget;
--         if acquired then
--             if current_setting('lock_timeout') = '0' then
--                 perform set_config('lock_timeout', '30s', true);
--             end if;
--             return;
--         end if;
--
--         -- Back off holding none of the attempted locks, never past the budget.
--         perform pg_sleep(least(0.05, extract(epoch from budget - elapsed)));
--     end loop;
--     raise exception using
--         errcode = 'lock_not_available',
--         message = 'M-02: operational tables and schema_migrations registration were not all acquired within '
--             || budget::text || '; nothing was changed - retry when they are idle',
--         hint = 'Roll back this transaction if your client has not; raise lock_timeout to wait longer.';
-- end
-- $$;
-- insert into row_revision_floor (singleton, floor_revision)
-- select true, greatest(
--     coalesce((select max(row_revision) from loads), 0),
--     coalesce((select max(row_revision) from order_intake), 0),
--     coalesce((select max(row_revision) from order_intake_drafts), 0))
-- on conflict (singleton) do update
--     set floor_revision = greatest(row_revision_floor.floor_revision, excluded.floor_revision),
--         recorded_at = now();
-- drop trigger if exists trg_loads_row_revision on loads;
-- drop trigger if exists trg_order_intake_row_revision on order_intake;
-- drop trigger if exists trg_order_intake_drafts_row_revision on order_intake_drafts;
-- drop function if exists bump_row_revision();
-- alter table loads drop constraint if exists loads_row_revision_positive;
-- alter table order_intake drop constraint if exists order_intake_row_revision_positive;
-- alter table order_intake_drafts drop constraint if exists order_intake_drafts_row_revision_positive;
-- alter table loads drop column if exists row_revision;
-- alter table order_intake drop column if exists row_revision;
-- alter table order_intake_drafts drop column if exists row_revision;
-- delete from schema_migrations where filename = 'row_revision_migration.sql';
-- commit;
