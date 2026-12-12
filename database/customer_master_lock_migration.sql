-- EI-1A customer-master serialization (review round 6 design).
--
-- Replaces the round-5 customer_identity_lock_migration.sql (per-name row
-- trigger, never deployed; it could deadlock). A new file name, so a
-- database that ever applied the round-5 file still runs this one, which
-- drops the round-5 objects first.
--
-- Purpose
--   Inbox customer-authority decisions (confirm customer, update, link,
--   create) read customer-master records: raw-first label resolution,
--   normalization candidates, the confirmed record and the load owner. A
--   concurrent INSERT (phantom), rename into or out of an identity group,
--   DELETE or TRUNCATE must not change those records between a decision's
--   validation and its commit.
--
-- Design (no cyclic lock dependency)
--   * One transaction-scoped advisory lock, class 742101 / key 0, guards
--     customer-master identity.
--   * Every Inbox decision takes it SHARED, right after its intake row lock
--     and before any load or customer row lock
--     (repositories.customer_confirmation_repo.lock_customer_master_shared,
--     bounded wait, then a retryable 409 customer_master_busy). Decisions
--     never block each other.
--   * Every statement that can change customer identity runs this
--     STATEMENT-level BEFORE trigger, which fires before the statement
--     locks or touches any row. It only TRIES the lock EXCLUSIVE
--     (pg_try_advisory_xact_lock) and never waits for it: if a decision
--     holds it, the write fails at once with SQLSTATE 55P03
--     (lock_not_available, retryable). A trigger that never waits cannot
--     close a wait cycle, whatever rows (loads, customers) the writer
--     already holds. The round-5 design waited inside a ROW trigger, after
--     PostgreSQL had already locked the row: decision (advisory, waits for
--     row) vs. writer (row, waits for advisory) deadlocked.
--   * Application writers take the lock EXCLUSIVE first, with a bounded
--     wait (lock_customer_master_for_write), so they wait for in-flight
--     decisions instead of failing; the trigger then re-acquires it at once.
--   * The lock is held to commit, so a decision either commits before a
--     write starts or starts after it commits and sees the result.
--
-- Scope: INSERT (including INSERT ... ON CONFLICT), UPDATE OF company_name,
-- DELETE, TRUNCATE on customers. Updates of other columns are unaffected.
--
-- Database impact: one trigger function, one statement trigger. No table,
-- column, index or data change. Drops the round-5 objects if present.
--
-- Rollback (restores the pre-EI-1A behaviour; Inbox decisions then still
-- take their shared lock, but nothing serializes customer writes):
--   drop trigger if exists customers_master_write_guard on customers;
--   drop function if exists customer_master_write_guard();
--
-- Idempotent: drop ... if exists / create or replace.

drop trigger if exists customers_identity_lock on customers;
drop function if exists customers_identity_lock();
drop function if exists customer_identity_lock_key(text);

create or replace function customer_master_write_guard() returns trigger
language plpgsql as $$
begin
    if not pg_try_advisory_xact_lock(742101, 0) then
        raise exception 'customer master is in use by an Inbox customer-authority decision; retry the write'
            using errcode = '55P03',
                  hint = 'Take pg_advisory_xact_lock(742101, 0) at the start of the transaction to wait instead.';
    end if;
    return null;
end
$$;

drop trigger if exists customers_master_write_guard on customers;
create trigger customers_master_write_guard
    before insert or update of company_name or delete or truncate on customers
    for each statement execute function customer_master_write_guard();
