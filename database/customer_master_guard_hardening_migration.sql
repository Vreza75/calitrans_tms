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
-- Rollback
--   alter table customers enable trigger customers_master_write_guard;
--   Then re-grant each TRUNCATE entry the migration revoked: it prints one
--   NOTICE per entry with the exact statement, e.g.
--     set role owner; grant truncate on table customers to app with grant option; reset role;
--   Restore parents before their dependents (the reverse of the notices).
--   After the first statement, Inbox commands refuse customer-authorized
--   mutations (they require ENABLE ALWAYS) until this migration is
--   re-applied.
--
-- Idempotent: a second run finds no TRUNCATE entries and changes nothing.
-- (No percent signs anywhere: the runner passes the file through a DB-API
-- driver that would read them as parameters; RAISE uses USING MESSAGE.)

alter table customers enable always trigger customers_master_write_guard;

do $$
declare
    entry record;
    grantee_sql text;
    steps integer := 0;
    leftover text;
    effective text;
    migration_role text := current_user;
begin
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
end
$$;
