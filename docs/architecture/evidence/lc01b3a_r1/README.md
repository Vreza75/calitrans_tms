# LC-01B.3A-M01-R1 safety closure: evidence

This folder holds the evidence for the closure of the independent review of draft PR #43. That review found 0 P1, 3 P2 and 2 P3 issues at reviewed head `a99424f`.

All runs used disposable, loopback-only PostgreSQL clusters (17.12 and 16.15) with random credentials. Every cluster was verified removed afterwards. There was no production access and no live migration.

The full review text was not available. Its findings were taken from the task brief.

| File | What it shows |
|---|---|
| `probe_r1_findings.py` | Reproduces all three P2 findings. Run it at the reviewed head from the repository root, under the disposable wrapper. |
| `findings_reviewed_head_pg17.txt`, `findings_reviewed_head_pg16.txt` | The probe's output at `a99424f`: the three findings, reproduced on both versions. |
| `probe_r1_lock_inventory.py` | Lists the relation locks the forward script holds, for a fresh install and for reapplication over a retained ledger. |
| `lock_inventory_reviewed_head_pg17.txt`, `lock_inventory_remediation_pg17.txt` | The inventory before and after the fix. The lock set is the same: the fix takes the strongest locks up front instead of waiting for them later. |
| `counter_check_reviewed_sql_pg17.txt` | The new reapplication tests run against the reviewed SQL. All four fail, because the script queues for a lock and blocks an account writer. |
| `focused_pg16.txt` | The four M-01 modules in runner-provisioned databases on 16.15. |

## Reproduced at the reviewed head (measured, both versions)

- **P2-01.** The scratch guard accepted a URL that names database A with `?dbname=B`.
  - The connection landed in B.
  - The runner installed M-01 in B and nothing in A.
- **P2-02.** The reviewed M-01 tests destroyed sentinels created beforehand:
  - the restore test dropped the existing `m01_backup` schema;
  - every fixture renumbered the existing recovery boundaries (ids 1 and 2 became 5 and 6, then 8 and 9);
  - the destructive-rollback test removed an unrelated committed ledger row;
  - the timed-out-transaction test hung against an existing `m01_outbox` table, and its `finally` dropped that table.
- **P2-03.** Reapplication after the retaining rollback, at the default `lock_timeout`, was still waiting after 3 s:
  - it held `app_users` `SHARE ROW EXCLUSIVE`;
  - it was waiting on `command_requests`: `ACCESS EXCLUSIVE` behind a reader, or `SHARE` behind a writer.
  - The probe cancelled it.

## Closure (measured at the remediation head)

The commits: `7247066` (test-target safety: P2-01, P2-02, P3-01, P3-02) and `b5e5e33` (bounded reapplication locks: P2-03).

- **The four M-01 modules in runner-provisioned databases.**
  - 17.12: target safety 21 tests, migration 13, contracts 28, recovery 21. All passed.
  - 16.15: the same counts, all passed (`focused_pg16.txt`).
- **Reapplication tests against the reviewed SQL.** All four fail (`counter_check_reviewed_sql_pg17.txt`).
- **Lock inventory.** The relations and modes are unchanged (`lock_inventory_*`). All of them are now acquired in section 0 as a single NOWAIT attempt.
- **Hosted CI and the full partitioned certification.** Their results are recorded in PR #43.
