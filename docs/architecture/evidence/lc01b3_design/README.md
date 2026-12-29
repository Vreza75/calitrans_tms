# LC-01B.3 design evidence (M-01)

- `validate_m01_design_sql.py`: runs the forward, retaining-rollback and destructive-rollback SQL exactly as printed in [LC_01B3_M01_REQUEST_LEDGER.md](../../LC_01B3_M01_REQUEST_LEDGER.md) (it reads the blocks after the `<!-- m01:... -->` markers). It runs on a disposable PostgreSQL with synthetic data and checks lock modes, the bounded refusal, M-02 untouched, ledger integrity, UUIDv7 expiration and clock skew, server-side stamping, the retention guard and 7-day purge, concurrent duplicates, account binding, exact BIGINTs, storage per row (ledger against tombstone), and both rollbacks with re-application.
- `validation_pg17.txt`, `validation_pg16.txt`: revision 2 baseline output on PostgreSQL 17.12 and 16.15. 28 of 28 checks passed on each; retained for comparison.
- `p2_closure_pg17.txt`: revision 3 results on PostgreSQL 17.12, including the independent prior-head late-claim reproduction and 32 of 32 revised SQL checks. The revised SQL has not been re-run on 16.15.

Design evidence only. The script is not part of the test suite and must never be pointed at a production database. Implementation (section 6 of the record) converts these checks into integration tests.
