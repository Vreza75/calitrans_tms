# MIG-SAFETY-01 — M-02 registration contention

Approved base `fddb7f1c9a0e1450b2f5a3b733dc982d6e4cb4a7`. This is implementation evidence for independent review. The [M-02 contract](../../M02_ROW_REVISIONS.md#1d-mig-safety-01--registration-and-deregistration) contains the executable forward block and the rollback. See the [measurement extract](measurements.txt) and [separate inventory](inventory.md).

## Actual runner, default timeout

| PostgreSQL | SQL | Observation | Samples holding operational locks | Timed-out load updates |
|---|---|---|---:|---:|
| 17.12 | Approved base | Still queued at 31.142 s, cancelled by probe | 84/84 | 84/84 |
| 16.15 | Approved base | Still queued at 31.192 s, cancelled by probe | 84/84 | 84/84 |
| 17.12 | Fixed | Refused at 30.027 s | 0/141 | 0/141 |
| 16.15 | Fixed | Refused at 30.031 s | 0/140 | 0/140 |

The same disposable probe ran before and after. Timings start after identifying the runner backend and include sampling overhead. The slowest successful update took 4.61 ms on 17.12 and 8.55 ms on 16.15.

1. In a fresh partition claimed by `m01_support.owned_target()`, run all files via `scripts.run_migrations.run`. Insert the synthetic load MIG01, update it once, then execute the committed M-02 rollback in one transaction. Confirm zero M-02 registrations, floor 2 and zero revision columns.
2. In a separate transaction hold `LOCK TABLE schema_migrations IN SHARE MODE`. Start the actual runner with the default `lock_timeout`. Use its unique application name to resolve the PID in this database.
3. Sample that PID's active wait and granted `AccessExclusiveLock` relations in `pg_stat_activity` and `pg_locks`. On each observed wait attempt a load update with a local 150 ms timeout, then roll back the update. Allow 200 ms between probes. Cancel only the identified runner if still active at the 31 s observation cutoff.
4. The base queued at the tracking INSERT with locks on loads, order_intake and order_intake_drafts. The fix backed off in the acquisition loop. After cancellation or refusal both kept MIG01, floor 2, no revision columns and no registration. Release the blocker and retry. Both registered once and restored all three columns.

## Regression evidence

The maintained [registration tests](../../../../tests/integration/operations_inbox/test_m02_registration.py) check attempts against a held table lock, uncommitted registration, registration update, row-only lock and sequence lock. They identify the worker in the current database, observe server wait state before release, exercise writes on all three tables and compare business rows, floor, trigger identities and registrations across refusal. A separate successful retry releases the blocker only after an observed back-off with no target locks. The existing budget suite checks already-expired transactions and late acquisition in both directions.

On 17.12, copying just this test module into a detached checkout of the approved base produced **10 failures and 3 passes**. The seven table/row refusals and the in-flight retry caught a queued backend retaining operational locks. Both default timeout checks saw zero instead of 30 s. The explicit 500 ms sequence wait and two nonzero caller settings already worked at base.

| Maintained module | 17.12 | 16.15 |
|---|---:|---:|
| M-02 registration | 13 | 13 |
| M-02 lock budget | 11 | 11 |
| M-02 lock order | 9 | 9 |
| M-02 row revisions and rollback | 9 | 9 |
| Migration runner | 11 | 11 |
| **Passed, no skips** | **53** | **53** |

Counts combine focused invocations and count the final registration module once. The lock-order and budget modules reported an existing Starlette test-client deprecation warning. Another 83 tests passed without a database across M-02 and M-01 record consistency, URL safety and harness safety.

## Reproduction and limits

Use the existing disposable certification runner with `--only` and these paths, on each requested PostgreSQL version.

```text
tests/integration/operations_inbox/test_m02_registration.py
tests/integration/operations_inbox/test_m02_lock_budget.py
tests/integration/operations_inbox/test_m02_lock_order.py
tests/integration/operations_inbox/test_m02_row_revision_migration.py
tests/test_migration_runner.py
```

These runs used temporary Windows PostgreSQL binaries on loopback with fresh data directories, random credentials, SCRAM and synthetic data. The launcher passed the system identifier from each cluster's control file to `scripts/certify_partitioned.py`. It mapped the unavailable Windows SIGHUP to SIGBREAK in the launcher process only. The partition runner verified the cluster, issued database authorizations and checked cleanup. Disposable clusters used fsync off. Results assess contention and transaction outcomes, not crash durability or production timing.

The default or caller budget covers the complete NOWAIT acquisition loop. After acquisition each later lock wait is bounded separately. An isolated sequence blocker can still hold up writes during that wait. Neither statement runtime nor commit duration is capped. The runner and migration order are unchanged. PR #43's M-01 database evidence is carried forward. No full-system certification was repeated. Hosted CI is recorded on the draft PR so it can refer to the exact commit.
