# Session Handoff

## WEB-INBOX-01 (2026-12-08)

The draft branch `fix/web-inbox-01-nullable-ids` (from master `566abb0`)
fixes the pre-existing HTTP 500 in `GET /api/v1/work-items` on pages that mix
null and populated `matched_load_id`/`case_id` (`int(NaN)`) or received times
(`NaT`).

- **Change:** response-model construction only; no change to SQL,
  classification, matching or approval.
- **Results:** disposable PostgreSQL 194 passed; live browser 1 passed;
  backend 1,611 passed, 231 skipped.
- **Still outstanding:** the PostgreSQL 17 wrapper.
- **Separate from PR #29.**

**BIGINT precision (2026-12-10).** Review at `024b512` returned HOLD on one
P2. On a mixed page, `pandas.read_sql` held the nullable BIGINT columns as
float64, so `9007199254740993` was returned as `9007199254740992`.

- The two Web list queries now return exact SQLAlchemy rows
  (`db_client.read_records`).
- Identifier builders accept only integers or `None`, and refuse floats.
- The JSON integer contract is unchanged.

Evidence:
- First attempt at `024b512`: 6 failed.
- After the fix: disposable PostgreSQL 16, 201 passed (CASE suites 49).
- Browser: 2 passed.
- Backend: 1,616 passed, 238 skipped.
- Web: vitest 96 passed.

**Web Inbox identifier contract (2026-12-10).** Reproduced in Chromium at
`50f6581`: Update Load sent `9007199254740996` for matched load
`9007199254740995`. The neighbouring load was written and the work item
re-linked to it. Four service `int_or_none` helpers also rounded through
`float`.

- Web Inbox BIGINT IDs now cross the API as decimal strings and stay exact
  ints internally.
- Invalid or out-of-range IDs return 422 before any command.
- The service helpers convert exactly.
- The client never applies `Number()` to an identifier.
- **Compatibility:** Web Inbox response IDs are now JSON strings. Request
  JSON integers up to 2^53 − 1 are still accepted.

Evidence:
- Browser: 4 passed.
- Disposable PostgreSQL 16: 211 passed (CASE suites 49).
- Backend: 1,723 passed.
- Web: vitest 116 passed.

Still open:
- the PostgreSQL 17 wrapper;
- integer IDs in the Loads, Dispatch and realtime APIs;
- the remaining repository float helpers;
- the Streamlit record set.

**Certification follow-up (2026-12-10).** Certification of `b9fd62f`
confirmed the BIGINT correction and raised two findings, both fixed.

1. **Negative zero.** `"-0"` was accepted and cached under a different key
   from realtime's `"0"`. The strict boundary now rejects it, browser
   navigation canonicalizes it to `"0"`, and realtime invalidation uses the
   canonical key.
2. **Oversized text.** The four service helpers raised `ValueError` past
   4,300 digits. They now never raise, and anything beyond BIGINT is
   `None`.

Seeded property tests (no new dependency):
- Python: 23 (7 failed on `b9fd62f`).
- Web: 6 (3 failed on `b9fd62f`).

Other results:
- Browser: 5 passed.
- Disposable PostgreSQL 16: 211 passed (CASE suites 49).
- Backend: 1,746 passed.
- Web: vitest 122 passed.

Documented separately, not fixed: the pre-existing `1e309` HTTP 500 in the
shared 422 envelope (reproduces on `566abb0`).

**Invalid identifier became an unlink (2026-12-11).** Review of `3d7e459`
returned HOLD.

- **Defect:** `update_operations_case(linked_load_id="9223372036854775808")`
  committed a closed, reassigned and unlinked case with a note, history
  and events. On `566abb0`, PostgreSQL rejected the value and rolled back.
- **Fix:** `_supplied_bigint_id` at the command boundary.
  - Explicitly missing (None/NaN/blank) still unlinks.
  - Valid values are exact.
  - Anything else raises `InvalidIdentifierError` before any write.
  - `int_or_none` stays non-throwing for readers.
- **Other helper call sites:** inspected, all no-op or `coalesce` on
  `None`.

Evidence:
- New snapshot tests: 31 (11 fail on `3d7e459`, 11 on `566abb0`).
- Disposable PostgreSQL 16: 242 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

**NumPy missing values (2026-12-11).** Review of `64eca7e` returned HOLD.

- **Defect:** `np.float32("nan")` and `np.datetime64("NaT")` raised
  `InvalidIdentifierError` where `3d7e459` unlinked.
- **Fix:** missing is now any scalar for which `pd.isna` is true (the same
  set as `int_or_none`); array-likes are still rejected. All other rules
  are unchanged.

Evidence:
- Snapshot tests: 60 (7 fail on `64eca7e`).
- Disposable PostgreSQL 16: 271 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

**NumPy durations (2026-12-11).** Review of `bb8fe11` returned HOLD.

- **Defect:** `np.timedelta64(7, "ns")` (and the `M`, `Y` and generic
  units) passed the integral check and relinked the case to load 7. Other
  units raised a raw `TypeError`.
- **Fix:** every non-missing `datetime64`/`timedelta64` is rejected before
  the integral branch. NaT still unlinks, and integers stay exact.

Evidence:
- Snapshot tests: 98 (12 fail on `bb8fe11`).
- Disposable PostgreSQL 16: 309 passed (CASE suites 49).
- Browser: 5 passed.
- Backend: 1,746 passed.
- Web: vitest 122 passed.

See [WEB_INBOX_01_NULLABLE_IDS.md](WEB_INBOX_01_NULLABLE_IDS.md).

## EI-PREREQ-01

The dedicated branch `feat/ei-prereq-01-movement-identity` is based on
`978ce8abdd69dac47fa155cb29b4147542bb5371`. See the
[approval contract and deployment plan](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
The existing [EI-1A checkpoint](https://github.com/Vreza75/calitrans_tms/tree/746397200eb3a9979151af9eb55a22eb83804cd4)
retains its separate HOLD. The prerequisite does not close P1-01 or P1-02.
Phase 10D history and PR #19/#27 are separate.

**PR #28 review remediation (2026-12-07).** Independent review at reviewed
HEAD `a87b9b205` returned HOLD on two findings; both remediated on this
branch - see [EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md)'s
"PR #28 review remediation" entry for full detail. P1: the pending draft
panel's `ai_suggestion` `NameError` (missing `_ops_extract_ai_reply_draft`
function boundary) is fixed and covered by a full-panel `AppTest`. P2:
`approve_container_movements` can no longer write children for a cancelled
draft or a rejected/duplicate/cancelled intake - lifecycle state is checked
before any business write, with tests for the cancelled/rejected/duplicate
states plus a valid-first-approval-then-exact-retry case.

Local implementation PASS: compile clean, full backend `pytest -q` is
**1,609 passed, 127 skipped** (no regressions vs. the prior 1,604/120
baseline; the 7 new PostgreSQL-gated cases skip the same way every other
case in `test_movement_approval.py` does without a scratch database).
**Disposable PostgreSQL certification (`scripts/certify_ei_prereq01.sh`) is
still outstanding** - Docker Desktop's Linux engine would not come up in
this session's environment (persistent `500 Internal Server Error` through
two full restarts), so the new P2 lifecycle tests and the new full-panel
AppTest have not yet run against a live disposable PostgreSQL instance.
This is an environment limitation, not a result - do not treat it as a
pass. Next session: retry `bash scripts/certify_ei_prereq01.sh` once Docker
Desktop is healthy, and record the real pass/fail counts here before
calling this remediation closed.

**PR #28 second remediation (2026-12-07).** Review at `32d32c7` returned
HOLD on the remaining P2 (incomplete lifecycle denylist, unprotected existing
links). `approve_container_movements` now uses an explicit allowlist of
persisted pending states for first approval, rejects any existing
intake/draft load pointer or intake load communication, and verifies the
complete committed mapping and pointers before returning IDs on retry - see
"PR #28 second remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
Full backend: 1,609 passed, 178 skipped. Disposable PostgreSQL (local
PostgreSQL 16 cluster, Docker Hub unreachable): 84 passed, 3 deselected -
this also supersedes the outstanding item above, since the earlier P1/P2
cases are part of that run. The PostgreSQL 17 Docker wrapper is still
unexecuted for this change. Next: independent re-review; consider the P3
draft-upsert status reset noted in that document.

**PR #28 third remediation (2026-12-08).** Review at `90ee8af` returned HOLD
on one P2: approval ignored `request_type`. `approve_container_movements`
now requires a persisted `New Booking` or `Pending Order Reply` on the
approving intake and on the draft's origin and latest intakes. The check runs
under the existing locks, before any write, and exact retries are unchanged.
See "PR #28 third remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md).
Full backend: 1,609 passed, 209 skipped. Disposable PostgreSQL 16: 115 passed.

**Still open:**
- `scripts/certify_ei_prereq01.sh` (PostgreSQL 17 Docker) has not run;
  every container registry is blocked here. Run it where Docker Hub is
  reachable.
- The separately documented P3 later-email draft reset.

**PR #28 fourth remediation (2026-12-08).** Reproduced with the real
dispatcher save plus a revisit of the original booking email: the revisit
persists `request_stage = 'Initial Order Request'` on a confirmed draft, and
approval was refused. That canonical pending stage is now eligible; no other
check changed. 15 regressions were added (see "PR #28 fourth remediation" in
[EI_PREREQ_01_MOVEMENT_APPROVAL.md](EI_PREREQ_01_MOVEMENT_APPROVAL.md)).
Disposable PostgreSQL 16: 130 passed. Full backend: 1,609 passed, 224
skipped.

**Still open:**
- the PostgreSQL 17 Docker wrapper run;
- the separately documented P3 later-email draft reset.

Restrictions unchanged: no merge, no EI-1A start, no production/persistent
QA access, no PR #19/#27 change, no EI-1B/C/D.
