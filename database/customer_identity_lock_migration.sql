-- EI-1A review round 5 (F1): serialize customer-master identity changes
-- with Inbox customer-authority decisions.
--
-- Purpose: an Inbox command (confirm customer, update, link, create) decides
-- customer authority from customer-master records sharing a normalized
-- identity key (raw-first label resolution, normalization candidates,
-- confirmed record, load owner). A concurrent rename, insert or delete of a
-- record in that key group could change the decision between validation and
-- commit. Commands take a transaction-scoped SHARED advisory lock per key
-- (repositories.customer_confirmation_repo.lock_customer_identities); this
-- trigger makes every customer-master write take the EXCLUSIVE lock on the
-- old and new name keys, so a write waits for in-flight decisions on those
-- keys and decisions wait for an in-flight write. Only the affected key
-- groups are serialized; there is no table lock.
--
-- Database impact: one SQL function, one trigger function, one trigger on
-- customers. Existing data unchanged. Writes to customers take two advisory
-- locks (microseconds when uncontended).
--
-- Rollback:
--   drop trigger if exists customers_identity_lock on customers;
--   drop function if exists customers_identity_lock();
--   drop function if exists customer_identity_lock_key(text);
-- (Inbox commands fail closed with lookup_unavailable while the key
-- function is missing.)
--
-- Idempotent: create or replace / drop trigger if exists.

-- Every name that customer identity or ingestion normalization can treat as
-- the same customer maps to the same key: NFC, U+200B removed, ASCII
-- letters and digits only, upper case (a superset grouping; hash collisions
-- only serialize more). Keep in step with
-- customer_confirmation_repo.normalization_collision_ids.
create or replace function customer_identity_lock_key(name text) returns integer
language sql stable parallel safe as $$
    select hashtext(upper(regexp_replace(
        normalize(replace(coalesce(name, ''), U&'\200B', ''), NFC), '[^A-Za-z0-9]', '', 'g')))
$$;

create or replace function customers_identity_lock() returns trigger
language plpgsql as $$
declare
    keys integer[] := '{}';
begin
    if tg_op in ('UPDATE', 'DELETE') then
        keys := keys || customer_identity_lock_key(old.company_name);
    end if;
    if tg_op in ('UPDATE', 'INSERT') then
        keys := keys || customer_identity_lock_key(new.company_name);
    end if;
    -- Ascending key order, like the commands' shared locks.
    perform pg_advisory_xact_lock(742101, k) from (select distinct unnest(keys) as k order by 1) ordered;
    return coalesce(new, old);
end
$$;

drop trigger if exists customers_identity_lock on customers;
create trigger customers_identity_lock
    before insert or delete or update of company_name on customers
    for each row execute function customers_identity_lock();
