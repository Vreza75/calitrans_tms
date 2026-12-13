-- EI-1A customer-master guard hardening (review round 7). Runs after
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
--   2. Deny TRUNCATE of customers to every role (least privilege). TRUNCATE
--      is not a business workflow; its privilege check runs before it
--      requests its ACCESS EXCLUSIVE lock, so a denied TRUNCATE can never
--      wait or deadlock with an Inbox command. Superusers keep the ability
--      (PostgreSQL privileges do not bind them); maintenance TRUNCATE must
--      run with no Inbox traffic.
--
-- Database impact: trigger firing mode and the customers ACL only. No
-- table, column, index or data change. INSERT, UPDATE and DELETE privileges
-- are unchanged.
--
-- Rollback:
--   alter table customers enable trigger customers_master_write_guard;
--   grant truncate on table customers to <roles that had it>;
-- After the first statement, Inbox commands refuse customer-authorized
-- mutations (they require ENABLE ALWAYS) until this migration is re-applied.
--
-- Idempotent. (No percent signs: the runner passes the file through a
-- DB-API driver that would read them as parameters.)

alter table customers enable always trigger customers_master_write_guard;

do $$
declare
    acl aclitem[];
    grantee_name text;
begin
    select coalesce(relacl, acldefault('r', relowner)) into acl
    from pg_class where oid = 'customers'::regclass;
    execute 'revoke truncate on table customers from public';
    for grantee_name in
        select distinct pg_get_userbyid(a.grantee)
        from aclexplode(acl) as a
        where a.privilege_type = 'TRUNCATE' and a.grantee <> 0
    loop
        execute 'revoke truncate on table customers from ' || quote_ident(grantee_name);
    end loop;
end
$$;
