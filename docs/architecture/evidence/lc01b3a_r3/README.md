# LC-01B.3A-M01-R3 safety closure: evidence

This folder records how the two findings of the R2 independent certification of draft PR #43 were closed. That certification gave HOLD (0 P1, 1 P2, 1 P3) at reviewed head `e2773ac`.

- **Code commits:** `f33297b` (P3-01) and `69a71bb` (P2-03).
- **Review text:** the complete R2 report was not available to the implementer. The PR carries no review or comments, so the findings were reproduced from the task brief.
- **Environment:** every run used disposable, loopback-only PostgreSQL 17.12 and 16.15 clusters with random credentials, in databases provisioned by `scripts/certify_partitioned.py`. There was no production access and no live migration. M-02 was not modified (MIG-SAFETY-01).

| File | What it shows |
|---|---|
| `probe_r3_findings.py` | Measures both findings at whichever head is checked out. It asserts nothing about the outcome, so the same file runs before and after. |
| `findings_before_pg17.txt`, `findings_before_pg16.txt` | The probe at `e2773ac`. |
| `findings_after_pg17.txt`, `findings_after_pg16.txt` | The probe at `69a71bb`. |
| `negative_controls_pg17.txt` | The new tests run with the reviewed rollback SQL and the reviewed restore helper. All nine fail. |
| `affected_suites.txt` | The four M-01 modules, the migration runner and the partition-runner tests on both versions. |

## Before and after (measured on both versions)

| Finding | At `e2773ac` | At `69a71bb` |
|---|---|---|
| **P2-03**, blocked by a table lock or a row lock, default `lock_timeout` | Still waiting after 35 s on `schema_migrations`, holding `app_users` `ACCESS EXCLUSIVE` in 29 of 30 samples. 29 or 30 of 30 account checks refused. Completed only once the blocker was released. | Refused (55P03, "M-01 rollback: …") at 30.0 s. `app_users` held in 0 of 148 samples, 0 of 148 account checks refused, slowest 0.05 s. Ledger present and M-01 still registered. |
| **P2-03**, 500 ms caller timeout | Refused at 0.5 s by PostgreSQL's own lock timeout, after waiting with `app_users` locked. | Refused at 0.5 s by M-01's bounded attempt, holding nothing between attempts. |
| **P3-01**, the backup dropped, or renamed away, and a replacement put under its name while the restore waits | The replacement took over in 0.00 s. Its data was restored (a row that is absent from the genuine backup came back), and the replacement and its sentinel were dropped. | The other session was refused (55P03) after its 2 s timeout. Only the genuine backup was restored, and the replacement and its sentinel are intact. |

In the first run of the probe, its P3-01 replacement was copied from the live ledger. That copy queued behind the restore's own `TRUNCATE`, which hid the defect. The probe now prepares the replacement beforehand. The P3-01 "before" lines come from that corrected probe; the P2-03 lines are from the first run.

## Scope

- The rollback's bounded attempt covers:
  - `app_users` and the three ledger tables (`ACCESS EXCLUSIVE`);
  - `schema_migrations` (`SHARE ROW EXCLUSIVE`);
  - M-01's row (`FOR UPDATE NOWAIT`).
- After that, any lock wait is bounded by the caller's `lock_timeout`, or 30 s for that transaction only, as in R2's forward script. Statement execution and the commit itself are not bounded.
- The backup pin is held from the restore transaction's first statement on the backup until it ends. While a restore holds it, other sessions cannot drop, rename or replace the backup schema or its tables.
