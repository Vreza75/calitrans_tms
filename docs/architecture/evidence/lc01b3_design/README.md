# LC-01B.3 design evidence (M-01)

- `validate_m01_design_sql.py`: runs the forward, retaining-rollback and destructive-rollback SQL exactly as printed in [LC_01B3_M01_REQUEST_LEDGER.md](../../LC_01B3_M01_REQUEST_LEDGER.md) (it reads the blocks after the `<!-- m01:... -->` markers). It runs on a disposable PostgreSQL with synthetic data and checks lock modes, the bounded refusal, ledger integrity, concurrent duplicates, account binding, exact BIGINTs, retention, and both rollbacks with re-application.
- `validation_pg17.txt`, `validation_pg16.txt`: its output on PostgreSQL 17.12 and 16.15. 18 of 18 checks passed on each, and the disposable cluster's cleanup was verified.

Design evidence only. The script is not part of the test suite and must never be pointed at a production database. Implementation (section 6 of the record) converts these checks into integration tests.
