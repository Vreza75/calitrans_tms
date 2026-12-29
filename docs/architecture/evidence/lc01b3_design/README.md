# LC-01B.3 design evidence (M-01)

Design evidence only. None of these scripts is part of the test suite, and none may be pointed at a production database. Implementation (section 6 of the record) converts the checks and scenarios into integration and client tests.

| File | What it is |
| --- | --- |
| `probe_m01_r5.py` | **Revision 5.** Probes for the two findings held against revision 4: R5-1, the commit deadline bypassed by `SET CONSTRAINTS ... IMMEDIATE`, plus close and deletion without any lifetime assumption; and R5-2, close identity. It runs against any revision's embedded SQL |
| `r5_probes.txt` | `a661a7d`: both findings reproduced (R5-1b bypass, R5-1c, R5-2a to R5-2d fail). Revision 5: 9 of 9 met on PostgreSQL 17.12 and 16.15 |
| `validation_r5_pg17.txt`, `validation_r5_pg16.txt` | **Revision 5:** the validator gives **45 of 45** on 17.12 and 16.15. It includes retention (K1, K2), lifetime independence (Y1, Y2) and identity on every path (I1 to I13). Storage is 422 bytes per row |
| `validate_m01_design_sql.py` | Runs the forward, retaining-rollback and destructive-rollback SQL exactly as printed in [LC_01B3_M01_REQUEST_LEDGER.md](../../LC_01B3_M01_REQUEST_LEDGER.md) (it reads the blocks after the `<!-- m01:... -->` markers) on a disposable PostgreSQL with synthetic data |
| `validation_r4_pg17.txt`, `validation_r4_pg16.txt` | *(Revision 4, superseded)* Revision 4 results: **40 of 40** checks on PostgreSQL 17.12 and 16.15, cleanup verified. They include the admission instant (E6 to E9), the commit deadline and closed claims (X1 to X8), and storage measured at 422 bytes per ledger row |
| `probe_m01_admission.py` | *(Revisions 2 to 4: it predates the `NOT NULL` aggregate identity, so it does not run against revision 5.)* Claim-admission, commit-deadline and unresolved-identity probes A to G, run against the SQL embedded in a revision of the record (`git show <ref>:docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md`) |
| `p2_closure_probes.txt` | Probe results on PostgreSQL 17.12:<br>• `e219f10`: the reviewed defect reproduced (A), and C, D and E fail;<br>• revision 3 (`ac5dd1d`): A to C closed, D and E open;<br>• revision 4: 7 of 7 met, on 17.12 and 16.15 |
| `contract_scenarios.py` | Synthetic contract scenarios for P2-02 (S0 to S14, updated in revision 5: retention, no deadline, identity) and P2-03 (R1 to R9): a reference model, not runtime code. It is not named `test_*.py`, so CI does not collect it; run it with `python -m pytest docs/architecture/evidence/lc01b3_design/contract_scenarios.py` |
| `contract_scenarios_result.txt` | Its result at revision 5: 24 of 24 passed (S0 to S14, R1 to R9) |
| `p2_closure_pg17.txt` | The owner's revision 3 results (32 of 32 on 17.12, with the independent `e219f10` probe); retained |
| `validation_pg17.txt`, `validation_pg16.txt` | Revision 2 baseline (28 of 28); retained for comparison |
