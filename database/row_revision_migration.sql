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
-- Lock order (LC-01B.2-R2-CLOSURE, R2-P2-02): this file and its rollback
-- take the three table locks first, together, in one order - loads,
-- order_intake, order_intake_drafts - then touch row_revision_floor. The
-- ALTER/DROP statements need ACCESS EXCLUSIVE anyway, so taking it up
-- front adds no lock strength; it removes lock upgrades and the reverse
-- drop order that could deadlock the two scripts or a writer. Ordinary
-- reads and writes are unaffected once the transaction commits.

-- 0. Lock order: all three tables, before anything else -----------------
lock table loads, order_intake, order_intake_drafts in access exclusive mode;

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
-- been rolled back; one transaction). It first locks the three tables -
-- same order as above - so no writer is in flight or can commit while it
-- runs: the floor it then samples covers every revision ever issued
-- (R2-P2-02). It records the floor before dropping anything and keeps
-- row_revision_floor: that table is the rollback/reapply safeguard. Drop
-- it only with written owner approval, and only if M-02 will never be
-- applied again to this database. The lock waits for open transactions on
-- those tables; set lock_timeout for the session if the wait must be
-- bounded (a timeout rolls the whole rollback back, changing nothing).
--
-- begin;
-- lock table loads, order_intake, order_intake_drafts in access exclusive mode;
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
