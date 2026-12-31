# Migration registration inventory

Read-only review of the 26 entries in [MIGRATION_ORDER](../../../../scripts/run_migrations.py), the SQL rollback blocks and [customer ACL restoration](../../../../scripts/restore_customer_acl.py). The baseline is `fddb7f1c9a0e1450b2f5a3b733dc982d6e4cb4a7`. Only the M-02 classification changes in this PR.

## Method and limits

For each normal first application, check whether the transaction takes a lock that blocks business activity on a pre-existing table, then reaches the runner's tracking INSERT without bounding that wait. With the default `lock_timeout = 0`, a concurrent SHARE lock allows the runner's preliminary reads but blocks its INSERT. DDL locks last through that INSERT. The same conflict can affect a DELETE. See PostgreSQL's [lock conflicts and duration](https://www.postgresql.org/docs/17/explicit-locking.html), [ALTER TABLE lock modes](https://www.postgresql.org/docs/17/sql-altertable.html) and [referenced tables in foreign keys](https://www.postgresql.org/docs/17/sql-createtable.html).

“Confirmed equivalent exposure” below means the SQL and runner establish this lock path. Only M-02 was exercised under contention here. The affected lock modes differ. Adding columns can block reads and writes. Ordinary index creation, triggers and foreign keys can block writes even when plain reads continue. A recorded migration is skipped. Nonstandard replays over partially installed or manually altered objects remain unverified.

## Forward registrations

Names below omit the `.sql` extension. Each row classifies all listed files.

| File | Classification | Existing object or reason |
|---|---|---|
| `schema` | Not applicable | Empty bootstrap |
| `portpro_style_migration`, `dispatch_closeout_migration`, `multi_container_migration`, `loads_source_intake_idempotency_migration`, `source_movement_identity_migration` | Confirmed equivalent exposure | ALTER on loads |
| `order_intake_migration`, `port_houston_integration_migration` | Confirmed equivalent exposure | Foreign keys to loads |
| `operations_email_workflow_migration`, `operations_fast_triage_migration` | Confirmed equivalent exposure | ALTER on order_intake |
| `dispatcher_workspace_migration` | Confirmed equivalent exposure | Foreign keys to order_intake, operations_cases and loads |
| `drivers_master_data_migration` | Confirmed equivalent exposure | ALTER on drivers |
| `communications_foundation_migration` | Confirmed equivalent exposure | ALTER on dispatch_messages |
| `document_lifecycle_migration` | Confirmed equivalent exposure | ALTER on documents |
| `load_query_indexes_migration` | Confirmed equivalent exposure | Ordinary indexes on loads and documents |
| `operations_ai_feedback_idempotency_migration` | Confirmed equivalent exposure | ALTER on operations_ai_feedback |
| `customer_master_lock_migration`, `customer_master_guard_hardening_migration` | Confirmed equivalent exposure | Trigger creation or firing-mode change on customers |
| `company_memory`, `ai_usage_log_migration`, `app_users_migration`, `outbox_migration`, `worker_jobs_migration`, `domain_events_migration` | Not applicable | Only newly created relations on first installation |
| `row_revision_migration` | Protected in this PR | Confirmed equivalent exposure at base. See [measurements](README.md). |
| `command_request_ledger_migration` | Protected | M-01 reserves registration and bounds later waits |

## Deregistrations

| Path | Classification | Reason |
|---|---|---|
| M-02 rollback | Protected in this PR | Previously exposed. Reserves table and target row before floor capture. |
| M-01 destructive rollback | Protected | Table and target row acquired with the ledger locks |
| M-01 retaining rollback | Not applicable | Deletes only the registration, without operational DDL |
| `scripts/restore_customer_acl.py` apply path | Confirmed equivalent exposure | Restores the trigger mode on customers before deleting the registration. A table or registration-row blocker can prolong the customer write lock. |
| Other rollback comments and ACL plan-only mode | Not applicable | No tracking write in those paths |

## Owner disposition

Separate review is warranted for the 17 other forward paths and customer ACL restoration. Prioritize paths that alter existing operational tables and any planned ACL restoration. No change to these files or to the shared runner is included.
