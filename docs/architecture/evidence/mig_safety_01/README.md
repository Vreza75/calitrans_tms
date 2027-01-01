# MIG-SAFETY-01 — M-02 registration contention

Base `fddb7f1c9a0e1450b2f5a3b733dc982d6e4cb4a7`. Synthetic data only. The partition runner created and removed the databases. PostgreSQL reported 17.12 and 16.15, both UTF8. Version 17 used the repository Docker wrapper directly. Version 16 used an external copy targeting postgres:16.15 with the corresponding major check and the same repository working directory.

## Reproduce

Run from the project root with PYTHON pointing to the project interpreter. Use only the wrapper's disposable cluster.

```sh
# On the base, observe the existing real-runner defect.
bash scripts/certify_expanded_suite.sh --only docs/architecture/evidence/lc01b3a_r2/probe_adjacent_registration_waits.py -- -s -k M-02

# On the branch, run the affected suites.
bash scripts/certify_expanded_suite.sh --only tests/test_m02_record_sync.py tests/test_migration_runner.py tests/integration/operations_inbox/test_m02*.py -- -s
```

## Before

On 17.12, after five seconds the runner was still in Lock/relation on the insert of row_revision_migration.sql into schema_migrations. It held AccessExclusiveLock on loads, order_intake and order_intake_drafts. Releasing the blocker allowed the runner to finish. The probe reports observations, so a passing probe alone does not establish safety.

Negative control on the same base with the new contention test only, selected with `-k 600`: four failures (forward table and pending insert, rollback table and row). None demonstrated a lock-free retry sleep. The sequence case passed because the caller already supplied a nonzero PostgreSQL timeout. The default sequence case on the corrected script exercises the new backstop.

## After

Elapsed seconds include connection and runner overhead. A caller setting of zero selects the 30-second default. The runner returns failure on expected forward refusals. The test then checks persisted state and retries. Rollback executes the commented SQL inside one owned transaction.

| Direction and blocker | Caller | PG 17.12 | PG 16.15 |
|---|---|---:|---:|
| Forward, table | 0 | 30.037 | 30.021 |
| Forward, table | 600 ms | 0.622 | 0.627 |
| Forward, pending insert | 600 ms | 0.622 | 0.628 |
| Forward, sequence | 600 ms | 0.637 | 0.644 |
| Forward, sequence | 0 | 30.048 | 30.039 |
| Rollback, table | 600 ms | 0.621 | 0.673 |
| Rollback, row | 600 ms | 0.616 | 0.615 |
| Rollback, row | 0 | 30.014 | 30.016 |

On each version, 54 passed with zero skips across three wrapper invocations. The 8 contention cases and 2 same-session timeout cases ran separately. Existing suites contributed 4 record-sync, 11 lock-budget, 9 lock-order, 9 row-revision and 11 migration-runner tests. All wrappers verified cleanup.

Table and row cases observed the identified migration backend sleeping without protected relation locks and read all three tables while the blocker remained. Sequence cases observed the actual blocker with operational locks held. Each timeout preserved the business rows, revision floor and registration snapshot. Retry succeeded with one registration. Same-session checks covered commit and rollback with zero and two-minute caller settings.

The acquisition budget runs from transaction start. Later waits, including sequence access, are limited individually and may block traffic while the operational locks are held. These limits do not bound statement execution, WAL flush or total commit time. Preliminary runner reads precede the M-02 transaction.

## Limited read-only inventory

The runner inserts the tracking row after each file inside the DDL transaction (scripts/run_migrations.py, lines 174–179). Of 26 ordered files, only M-01 and now M-02 explicitly bound this registration wait in their SQL. Examples of potential exposure on first application or deliberate replay:

- portpro_style_migration.sql:5, dispatch_closeout_migration.sql:9, loads_source_intake_idempotency_migration.sql:23 and multi_container_migration.sql:88 alter loads.
- document_lifecycle_migration.sql:21 alters documents. customer_master_lock_migration.sql:69 drops a trigger on customers.
- load_query_indexes_migration.sql:29–33 builds ordinary indexes on loads and documents, which can block writers.

These are source observations, not independently reproduced incidents. Exposure depends on pre-existing objects and session settings. Already registered files are skipped. No other migration or shared runner behavior changed.
