# LC-01B.3A-M01-R2 safety closure: evidence

Closure of the R1 independent certification of draft PR #43 (HOLD: 0 P1, 2 P2, 2 P3) at reviewed head `0e4f353`. Code commits: `ba069a9` (P2-01, P3-01), `543fefc` (P2-02, P3-02) and the commit that adds this folder, which also makes one test helper read its SQL at call time.

The implementer had the certification's summary and task brief, not the complete report. The findings were reproduced from those descriptions.

All runs used disposable, loopback-only PostgreSQL 17.12 and 16.15 with random credentials. There was no production access and no live migration. Docker Hub was unreachable, so the containers ran locally built images, tagged `postgres:17` and `postgres:16`, with the `@embedded-postgres` server builds. The repository's Docker wrapper ran unmodified on 17.12. On 16.15 a copy ran with only the version changed.

| File | What it shows |
|---|---|
| `probe_r2_findings.py` | Measures all four findings at whichever head is checked out |
| `findings_before_pg17.txt`, `findings_before_pg16.txt` | The probe at `0e4f353` |
| `findings_after_pg17.txt`, `findings_after_pg16.txt` | The probe after the fix |
| `counter_checks_pg17.txt` | The new tests against older and mutated SQL: they fail |
| `certification.txt` | Partition results on both versions |
| `probe_adjacent_registration_waits.py`, `adjacent_registration_waits_pg17.txt` | Two neighbouring scripts with the same kind of wait, measured and **not changed** |

## Before and after (both versions)

| Finding | At `0e4f353` | After |
|---|---|---|
| P2-01 | Docker-mapped target refused, with 1 ownership setting committed | Accepted as the server the runner verified. A refusal at any check commits nothing |
| P2-02 | Runner still waiting after 35.8 s; 17 account writes in a row refused | Refused at 30 s; slowest account write 0.01 s; the next run succeeds |
| P3-01 | Unrelated `m01_backup_` schema restored and dropped | Refused; schema and sentinel survive |
| P3-02 | The retry test passes with the defective SQL when it is dispatched 1.3 s late | It fails with the defective SQL at either dispatch time |

## Scope of the P2-02 guarantee

- `schema_migrations` unavailable: nothing is held between attempts, account writes continue, and the script refuses within its budget (`lock_timeout`, or 30 s).
- Any other lock wait up to the commit: bounded by the caller's `lock_timeout`, or 30 s without one. The locks are held during such a wait, so account writes can be blocked for up to that long.
- Not bounded: statement execution and the commit itself (WAL flush, synchronous replication). The runner's own reads of `schema_migrations` before the script can wait, holding no M-01 lock.

## Remaining limitations

- The M-02 migration (through the same runner) and M-01's destructive rollback also write to `schema_migrations` while holding `ACCESS EXCLUSIVE` locks, and wait without bound (`adjacent_registration_waits_pg17.txt`). They are outside the four findings and need an owner decision.
- `docs/architecture/evidence/lc01b3_design/validate_m01_design_sql.py` is dated design evidence. Its check F1 expects no lock on any existing table except `app_users`, so it would now report `schema_migrations`.
- `CERT_PARTITION_SERVER` protects against mistakes and re-routing, not against someone who can forge the runner's whole environment.
- The migration module now takes about 100 s, because three tests wait out the real 30 s default.
