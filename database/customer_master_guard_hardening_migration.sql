-- EI-1A customer-master guard hardening (review rounds 7 and 8). Runs after
-- customer_master_lock_migration.sql. Owner approval required.
--
-- Purpose
--   1. Make the customers_master_write_guard statement trigger fire ALWAYS,
--      including in sessions with session_replication_role = replica
--      (which would otherwise skip an ordinary trigger).
--      Inbox commands verify this exact state in every transaction
--      (repositories.customer_confirmation_repo.require_customer_master_guard)
--      and refuse customer-authorized mutations if the guard is missing,
--      disabled or altered.
--   2. Deny TRUNCATE of customers to every non-superuser role (least
--      privilege). TRUNCATE is not a business workflow; its privilege check
--      runs before it requests its ACCESS EXCLUSIVE lock, so a denied
--      TRUNCATE can never wait or deadlock with an Inbox command.
--      Superusers keep the ability (PostgreSQL privileges do not bind them);
--      maintenance TRUNCATE must run with no Inbox traffic.
--
-- ACL design (round 8: dependency-safe, no CASCADE)
--   A TRUNCATE grant made WITH GRANT OPTION can have dependent grants (the
--   grantee re-granted it). Revoking the parent first fails with 2BP01
--   (dependent privileges exist); CASCADE would silently remove whatever
--   depends on it. Instead every TRUNCATE grant on customers is revoked
--   individually, leaves first (a grant whose grantee has made no TRUNCATE
--   grant of its own), each as its own grantor: REVOKE only removes grants
--   made by the role that runs it, so the migration SETs ROLE to the
--   grantor for that one statement (PostgreSQL 16/17 accept REVOKE ...
--   GRANTED BY only for the current user). Only the TRUNCATE privilege is
--   touched; INSERT, UPDATE, DELETE and every other privilege, and every
--   other table, are unchanged.
--   Unsupported configurations fail the whole migration (one transaction,
--   nothing changed) with a clear message:
--     * a grant the migration role may not revoke (it must be a superuser,
--       or be able to SET ROLE to each grantor);
--     * circular TRUNCATE grants;
--     * any non-superuser role still able to TRUNCATE customers afterwards
--       (checked as the effective privilege, role inheritance included).
--
-- The migration role is restored after each statement; the runner's own
-- role is unchanged when the migration ends.
--
-- Database impact: trigger firing mode and the TRUNCATE entries of the
-- customers ACL only. No table, column, index or data change.
--
-- Rollback evidence (CTMS-DB-MIGRATION-RECOVERY)
--   Before changing anything, the migration records, in the same
--   transaction, the complete pre-migration customers ACL (every grantor,
--   grantee, privilege and grant option), the raw stored ACL and the guard
--   trigger's firing mode, in customer_acl_rollback_executions /
--   customer_acl_rollback_entries. The execution row carries the
--   transaction id, the same transaction that records the schema_migrations
--   row, so the evidence belongs to exactly this execution, and the migration
--   refuses to finish unless the evidence covers every entry it revokes.
--   It commits atomically with the change or not at all. The evidence
--   tables are append-only (UPDATE, DELETE and TRUNCATE raise, for every
--   role, including under session_replication_role = replica) and only
--   their owner holds any privilege on them.
--
-- Role identity (ARCH-31-04)
--   Names alone do not identify a principal: a role can be renamed and its
--   former name given to another role. The evidence therefore also records
--   the database, table and table-owner OIDs, and for every entry the
--   grantor and grantee role OIDs (0 for PUBLIC) next to their names at
--   capture. Every tuple comparison here uses the OIDs. The restore tool
--   accepts the evidence only while each recorded OID still exists with
--   its recorded name, and verifies the restored ACL by OID.

-- Rollback (operator workflow)
--   python scripts/restore_customer_acl.py --database-url ...            (plan)
--   python scripts/restore_customer_acl.py --database-url ... --apply    (restore)
--   It reads the evidence of the installed execution only, validates every
--   recorded identity (refusing renamed, deleted or replaced roles, a
--   replaced table or owner, another database: no writes),
--   re-grants every revoked TRUNCATE entry as its original grantor, parents
--   first, restores the trigger's firing mode, removes this migration's
--   schema_migrations row and verifies, in the same transaction, that the
--   customers ACL and trigger mode equal the evidence exactly. Otherwise it
--   changes nothing. Inbox commands then refuse customer-authorized
--   mutations (they require ENABLE ALWAYS) until the migration is
--   re-applied. The NOTICE per revoked entry remains a human-readable
--   copy.
--
-- Idempotent: a second run finds no TRUNCATE entries and changes nothing.
-- (No percent signs anywhere: the runner passes the file through a DB-API
-- driver that would read them as parameters; RAISE uses USING MESSAGE.)

-- transaction_started_at is now(), the transaction start: identical to the
-- schema_migrations row's applied_at when the runner applies this file.
-- With xact_id (that row's xmin) it binds the evidence to that exact
-- installation (scripts/restore_customer_acl.py, ARCH-31-01).
create table if not exists customer_acl_rollback_executions (
    execution_id uuid primary key default gen_random_uuid(),
    migration text not null,
    xact_id xid8 not null default pg_current_xact_id(),
    transaction_started_at timestamptz not null default now(),
    captured_at timestamptz not null default clock_timestamp(),
    captured_by text not null default current_user,
    table_owner text not null,
    database_oid oid,              -- ARCH-31-04 identity columns (see Role identity above)
    table_oid oid,
    table_owner_oid oid,
    stored_acl text,               -- pg_class.relacl exactly as stored (null: the default ACL)
    guard_trigger_enabled text,    -- pg_trigger.tgenabled before the migration (null: no trigger)
    entry_count integer not null
);

create table if not exists customer_acl_rollback_entries (
    execution_id uuid not null references customer_acl_rollback_executions (execution_id),
    position integer not null,
    grantor text not null,
    grantee text not null,         -- PUBLIC for the public pseudo-role
    grantor_oid oid,               -- pg_authid oid of grantor (ARCH-31-04)
    grantee_oid oid,               -- pg_authid oid of grantee; 0 for PUBLIC
    privilege text not null,
    is_grantable boolean not null,
    revoked_by_migration boolean not null,
    primary key (execution_id, position)
);

-- ARCH-31-04: evidence tables created by an earlier version of this file
-- gain the identity columns. Their old rows keep nulls there, which
-- scripts/restore_customer_acl.py refuses (no identity, no restoration).
alter table customer_acl_rollback_executions add column if not exists database_oid oid;
alter table customer_acl_rollback_executions add column if not exists table_oid oid;
alter table customer_acl_rollback_executions add column if not exists table_owner_oid oid;
alter table customer_acl_rollback_entries add column if not exists grantor_oid oid;
alter table customer_acl_rollback_entries add column if not exists grantee_oid oid;

create or replace function customer_acl_rollback_append_only() returns trigger
language plpgsql as $$
begin
    raise exception using errcode = 'insufficient_privilege',
        message = 'customer ACL rollback evidence is append-only';
end
$$;

-- One statement-level trigger per table: it fires once per UPDATE, DELETE
-- or TRUNCATE statement, before any row is touched, and refuses it.
drop trigger if exists customer_acl_rollback_executions_append_only on customer_acl_rollback_executions;
create trigger customer_acl_rollback_executions_append_only
    before update or delete or truncate on customer_acl_rollback_executions
    for each statement execute function customer_acl_rollback_append_only();
drop trigger if exists customer_acl_rollback_entries_append_only on customer_acl_rollback_entries;
create trigger customer_acl_rollback_entries_append_only
    before update or delete or truncate on customer_acl_rollback_entries
    for each statement execute function customer_acl_rollback_append_only();
alter table customer_acl_rollback_executions enable always trigger customer_acl_rollback_executions_append_only;
alter table customer_acl_rollback_entries enable always trigger customer_acl_rollback_entries_append_only;

-- Only the owner may touch the evidence: revoke every grant (e.g. from
-- default privileges) and verify no other non-superuser role can modify it.
do $$
declare
    evidence regclass;
    holder text;
begin
    foreach evidence in array array['customer_acl_rollback_executions'::regclass,
                                    'customer_acl_rollback_entries'::regclass] loop
        execute 'revoke all on table ' || evidence || ' from public';
        for holder in
            select distinct pg_get_userbyid(a.grantee)
            from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
            where c.oid = evidence and a.grantee <> 0 and a.grantee <> c.relowner
        loop
            execute 'revoke all on table ' || evidence || ' from ' || quote_ident(holder);
        end loop;
        select string_agg(quote_ident(r.rolname), ', ' order by r.rolname) into holder
        from pg_roles r, pg_class c
        where c.oid = evidence and not r.rolsuper and r.oid <> c.relowner
          -- Predefined roles (pg_write_all_data, ...) cannot log in; a
          -- role that is a member of one is checked on its own.
          and left(r.rolname, 3) <> 'pg_'
          and (has_table_privilege(r.oid, evidence, 'INSERT') or has_table_privilege(r.oid, evidence, 'UPDATE')
               or has_table_privilege(r.oid, evidence, 'DELETE') or has_table_privilege(r.oid, evidence, 'TRUNCATE')
               or has_table_privilege(r.oid, evidence, 'TRIGGER'));
        if holder is not null then
            raise exception using errcode = 'insufficient_privilege',
                message = 'customer_master_guard_hardening: roles can modify the rollback evidence in '
                    || evidence || ': ' || holder || '.';
        end if;
    end loop;
end
$$;

do $$
declare
    execution uuid;
    entry record;
    grantee_sql text;
    steps integer := 0;
    leftover text;
    effective text;
    migration_role text := current_user;
    stored text;
    before_lock text[];
    locked text[];
    owner_privilege text;
    revoked text[] := '{}';
    recorded text[];
    remaining text[];
begin
    -- 0. Freeze the customers ACL until commit (ARCH-31-01). GRANT and
    -- REVOKE take no table lock; they update the table's pg_class row.
    -- Re-granting the owner a privilege it already holds changes nothing,
    -- but updates that row, which this transaction then holds until it
    -- ends: a concurrent GRANT or REVOKE on customers waits (and then
    -- fails with "tuple concurrently updated"); one already in flight
    -- makes this migration fail instead. Either way nobody changes the
    -- ACL between the capture below and commit.
    select c.relacl::text into stored from pg_class c where c.oid = 'customers'::regclass;
    before_lock := array(select a.grantor::oid::text || '|' || a.grantee::oid::text || '|'
                     || a.privilege_type || '|' || a.is_grantable::text
                 from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
                 where c.oid = 'customers'::regclass);
    select a.privilege_type into owner_privilege
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = 'customers'::regclass and a.grantee = c.relowner and a.grantor = c.relowner
    order by a.privilege_type limit 1;
    if owner_privilege is null then
        raise exception using errcode = 'insufficient_privilege',
            message = 'customer_master_guard_hardening: unsupported ACL configuration: the owner of customers '
                || 'holds no privilege on it.';
    end if;
    execute 'grant ' || owner_privilege || ' on table customers to '
        || quote_ident((select pg_get_userbyid(relowner) from pg_class where oid = 'customers'::regclass));
    locked := array(select a.grantor::oid::text || '|' || a.grantee::oid::text || '|'
                     || a.privilege_type || '|' || a.is_grantable::text
                 from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
                 where c.oid = 'customers'::regclass);
    if not (locked @> before_lock and before_lock @> locked
            and cardinality(locked) = cardinality(before_lock)) then
        raise exception using errcode = 'serialization_failure',
            message = 'customer_master_guard_hardening: the customers ACL changed concurrently; nothing was '
                || 'changed. Retry the migration.';
    end if;

    -- 1. Rollback evidence: the complete pre-migration ACL and trigger mode.
    insert into customer_acl_rollback_executions
        (migration, table_owner, database_oid, table_oid, table_owner_oid, stored_acl,
         guard_trigger_enabled, entry_count)
    select 'customer_master_guard_hardening_migration.sql', pg_get_userbyid(c.relowner),
           (select d.oid from pg_database d where d.datname = current_database()), c.oid, c.relowner, stored,
           (select t.tgenabled::text from pg_trigger t
            where t.tgrelid = c.oid and t.tgname = 'customers_master_write_guard' and not t.tgisinternal),
           (select count(*) from aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))))
    from pg_class c where c.oid = 'customers'::regclass
    returning execution_id into execution;

    insert into customer_acl_rollback_entries
        (execution_id, position, grantor, grantee, grantor_oid, grantee_oid, privilege, is_grantable,
         revoked_by_migration)
    select execution,
           row_number() over (order by pg_get_userbyid(a.grantor),
                                       case when a.grantee = 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end,
                                       a.privilege_type),
           pg_get_userbyid(a.grantor),
           case when a.grantee = 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end,
           a.grantor, a.grantee,
           a.privilege_type, a.is_grantable, a.privilege_type = 'TRUNCATE'
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = 'customers'::regclass;

    -- The recorded tuples must be exactly the frozen ACL (not just as many),
    -- compared by role identity (OIDs; 0 is PUBLIC), not by name.
    -- (Tuples are unique, so equal cardinality plus mutual containment is set equality.)
    recorded := array(select grantor_oid::text || '|' || grantee_oid::text || '|' || privilege || '|' || is_grantable::text
                      from customer_acl_rollback_entries where execution_id = execution);
    if not (recorded @> locked and locked @> recorded and cardinality(recorded) = cardinality(locked)) then
        raise exception using errcode = 'internal_error',
            message = 'customer_master_guard_hardening: rollback evidence does not match the ACL; nothing was changed.';
    end if;

    -- 2. Fire the guard ALWAYS.
    execute 'alter table customers enable always trigger customers_master_write_guard';

    -- 3. Revoke every TRUNCATE grant (round 8, dependency-safe).
    loop
        -- The next leaf: a TRUNCATE grant whose grantee has granted
        -- TRUNCATE to no one else. Deterministic order.
        select a.grantor, a.grantee, a.is_grantable into entry
        from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
        where c.oid = 'customers'::regclass and a.privilege_type = 'TRUNCATE'
          and not exists (
              select 1 from aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as b
              where b.privilege_type = 'TRUNCATE' and b.grantor = a.grantee and b.grantee <> a.grantee)
        order by a.grantee, a.grantor
        limit 1;
        exit when not found;

        steps := steps + 1;
        if steps > 10000 then
            raise exception using errcode = 'program_limit_exceeded',
                message = 'customer_master_guard_hardening: TRUNCATE grants on customers did not converge.';
        end if;

        grantee_sql := case when entry.grantee = 0 then 'public' else quote_ident(pg_get_userbyid(entry.grantee)) end;
        raise notice using message = 'customer_master_guard_hardening: revoking TRUNCATE on customers from '
            || grantee_sql || ' granted by ' || quote_ident(pg_get_userbyid(entry.grantor))
            || '. Rollback, as that grantor: set role ' || quote_ident(pg_get_userbyid(entry.grantor))
            || '; grant truncate on table customers to ' || grantee_sql
            || case when entry.is_grantable then ' with grant option' else '' end || '; reset role;';
        begin
            -- REVOKE removes only the grants made by the current role: act
            -- as the grantor for this statement (SET LOCAL is undone with
            -- the subtransaction if it fails).
            execute 'set local role ' || quote_ident(pg_get_userbyid(entry.grantor));
            execute 'revoke truncate on table customers from ' || grantee_sql;
            revoked := revoked || (entry.grantor::oid::text || '|' || entry.grantee::oid::text
                || '|TRUNCATE|' || entry.is_grantable::text);
            execute 'set local role ' || quote_ident(migration_role);
        exception when insufficient_privilege or invalid_grantor then
            raise exception using errcode = 'insufficient_privilege',
                message = 'customer_master_guard_hardening: unsupported ACL configuration: role '
                    || quote_ident(current_user) || ' cannot revoke TRUNCATE on customers granted by '
                    || quote_ident(pg_get_userbyid(entry.grantor)) || ' to ' || grantee_sql
                    || '. Run the migration as a superuser or as a role that can SET ROLE to that grantor.';
        end;

        -- Progress guard: the entry must be gone (REVOKE only warns when it
        -- revokes nothing).
        if exists (
            select 1 from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
            where c.oid = 'customers'::regclass and a.privilege_type = 'TRUNCATE'
              and a.grantor = entry.grantor and a.grantee = entry.grantee) then
            raise exception using errcode = 'insufficient_privilege',
                message = 'customer_master_guard_hardening: unsupported ACL configuration: TRUNCATE on customers '
                    || 'granted by ' || quote_ident(pg_get_userbyid(entry.grantor)) || ' to ' || grantee_sql
                    || ' could not be revoked by ' || quote_ident(current_user) || '.';
        end if;
    end loop;

    -- Entries left now form a cycle of delegated grants.
    select string_agg(quote_ident(pg_get_userbyid(a.grantee)) || ' granted by '
                      || quote_ident(pg_get_userbyid(a.grantor)), ', ' order by a.grantee, a.grantor)
      into leftover
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = 'customers'::regclass and a.privilege_type = 'TRUNCATE';
    if leftover is not null then
        raise exception using errcode = 'dependent_privilege_descriptors_still_exist',
            message = 'customer_master_guard_hardening: unsupported ACL configuration: circular TRUNCATE grants '
                || 'on customers: ' || leftover || '.';
    end if;

    -- Effective privilege, role inheritance included: no non-superuser
    -- role may be able to TRUNCATE customers.
    select string_agg(quote_ident(rolname), ', ' order by rolname) into effective
    from pg_roles
    where not rolsuper and has_table_privilege(oid, 'customers'::regclass, 'TRUNCATE');
    if effective is not null then
        raise exception using errcode = 'insufficient_privilege',
            message = 'customer_master_guard_hardening: unsupported ACL configuration: roles that can still '
                || 'TRUNCATE customers: ' || effective || '.';
    end if;

    -- 4. Exact tuples before commit: the grants revoked are exactly the
    -- recorded TRUNCATE grants, and what remains is exactly the recorded
    -- ACL without them.
    recorded := array(select grantor_oid::text || '|' || grantee_oid::text || '|' || privilege || '|' || is_grantable::text
             from customer_acl_rollback_entries
             where execution_id = execution and revoked_by_migration);
    if not (revoked @> recorded and recorded @> revoked and cardinality(revoked) = cardinality(recorded)) then
        raise exception using errcode = 'internal_error',
            message = 'customer_master_guard_hardening: revoked grants differ from the rollback evidence.';
    end if;
    remaining := array(select a.grantor::oid::text || '|' || a.grantee::oid::text || '|'
                     || a.privilege_type || '|' || a.is_grantable::text
                 from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
                 where c.oid = 'customers'::regclass);
    recorded := array(select grantor_oid::text || '|' || grantee_oid::text || '|' || privilege || '|' || is_grantable::text
             from customer_acl_rollback_entries
             where execution_id = execution and not revoked_by_migration);
    if not (remaining @> recorded and recorded @> remaining and cardinality(remaining) = cardinality(recorded)) then
        raise exception using errcode = 'internal_error',
            message = 'customer_master_guard_hardening: the final ACL differs from the rollback evidence.';
    end if;
end
$$;
