# Session Handoff

Rolling current-state document (see `CLAUDE.md`'s "Session Handoff"/"Session
Resumption" sections). Replace the content below at each update — this is not
a session log or transcript; stale entries get overwritten, not appended.

## Current branch and exact HEAD

Branch: `phase-10d-owner-operator-management`
Prior HEAD (before this session's work): `cbeea5bfe6e6416abc5f64ffe9916c584c47cffe`
This session's work is committed on top of that HEAD — run `git log -1 --format=%H`
on this branch for the current exact value; do not assume it matches any hash
quoted in an older entry below once a new commit lands.

## Active phase and task

Phase 10D-5E, Codex independent acceptance review remediation at the original
review HEAD `4eeb3782cf88c6982cd8cc8589aacbba705c60ba`. Findings E01–E04 (this
review's own numbering — distinct from the unrelated `B.`-section "E-01
through E-05" 10D-1 plan-review findings elsewhere in `PHASE_10D_1_QA_PREP.md`).

- **E01** (completion-consistency defect): **PASS**, closed.
- **E02** (browser coverage/stability): **PASS**, closed, including the three
  items a follow-up instruction called out as outstanding after the first
  pass (new-enrollment-identity assertion, actual compliance renewal +
  superseded history, Declined assignment history).
- **E03** (live execution/CI): **PASS**, closed, including the follow-up's
  stricter requirements (effective target identity beyond TCP reachability,
  strict-certification-vs-developer-reuse separation, verified rejection
  paths).
- **E04** (database safety): **PASS**, closed, including the follow-up's
  remaining items (overlap-constraint/rollback-audit row correction,
  hardcoded-path/connection-setting removal, direct-DB-test classification).

10D-5D (a separate, earlier subphase) remains **HOLD** — it still lacks an
independent closure entry in `PHASE_10D_1_QA_PREP.md`, unrelated to and
unaffected by this work. 10D-6 (live/production certification) has not been
started.

## Authoritative documentation references

- `docs/architecture/PHASE_10D_1_QA_PREP.md` — the authoritative record of
  every finding, fix, and regression result for this phase. Read this, not
  conversation history, for what was actually done and why. The two most
  recent entries ("Phase 10D-5E — Codex independent acceptance review...E01–
  E04 remediated" and "...outstanding E02–E04 requirements completed...")
  cover this session's work in full detail.
- `docs/architecture/TESTING_MATRIX.md` — mocked-vs-live Playwright
  classification, the port-5433-is-not-disposable correction, and (as of this
  session) the corrected overlap-constraint/rollback-audit integration-test
  rows and the inbox-realtime.spec.ts direct-DB-test classification note.
- `docs/architecture/ROADMAP.md` — phase-level status table, 10D-5E row.
- `docs/SAMPLE_DATA_GUIDE.md` — corrected (this session) to state plainly
  that `127.0.0.1:5433/calitrans_qa` is the persistent operational target,
  not a disposable one.
- `.claude/rules/frontend-web.md` — the two new lessons this session added
  (cross-mutation query invalidation; prebuilt Playwright execution).

## Completed and outstanding findings

Completed: E01, E02, E03, E04 (all four, including both this session's and
the prior session's items — see "Active phase and task" above). No open
finding remains from this Codex review.

Outstanding, disclosed, not blocking: `live-global-setup.ts` requires all
three live targets (Postgres identity, FastAPI identity, Supabase identity)
for the whole `playwright.live.config.ts` run, even though
`inbox-realtime.spec.ts`'s eight "domain event polling"/"command-event
cleanup" tests only need Postgres. Splitting global setup per-test would need
per-project Playwright configuration, judged out of scope for this
remediation (a structural change, not a fix). This makes the live gate
stricter than the bare minimum for those eight tests specifically — never
looser, never unsafe.

Outstanding, disclosed, not blocking: the FastAPI identity check
(`live-global-setup.ts::verifyFastApiTargetIdentity`) can only prove "this is
genuinely the CaliTrans FastAPI app" (via its real `/api/v1/me` 401 auth
contract) — it cannot prove which database that FastAPI process is bound to,
because no such identity-revealing endpoint exists yet
(`TESTING_MATRIX.md`'s own documented gap #4, scoped to Phase 14). A FastAPI
process could, in principle, be running correctly but pointed at a different
Postgres than the one this same gate just verified independently. Closing
this gap requires a new, small FastAPI endpoint — explicitly not built in
this session (no new features in scope).

## Uncommitted changes

None as of this handoff — this entry is written immediately before the
commit that includes it (see "Current branch and exact HEAD" above for how
to find the actual landed commit). If you are reading this and `git status
--short` shows uncommitted work, something started after this handoff was
written; reconcile before continuing, per `CLAUDE.md`'s "Session Resumption".

## Latest test results and unresolved failures

All green, zero unresolved failures, as of this session's final regression
pass:

- Backend: `python -m pytest -q` — 1,690 passed, 208 skipped (unchanged this
  session; no Python file touched). `python -m compileall` clean.
- Frontend: `npx tsc --noEmit` clean. `npm run lint` clean. `npx vitest run`
  — 261 passed, 25 files (unchanged this session).
- Mocked Playwright (`npx playwright test`, prebuilt server, 6 workers): 54
  passed, 54 total. Confirmed across 2 consecutive cold runs this session
  (~46s each — the earlier same-day ~2min runs recorded in `PHASE_10D_1_QA_PREP.md`
  are now read as transient machine contention, not a regression) plus 4
  earlier cold runs in the prior session. Zero retries in any run.
- Live Playwright config (`playwright.live.config.ts`): never executed
  against real infrastructure this session (prohibited). `--list` confirms
  21 tests discovered across 4 files with zero execution. The fail-closed
  gate (`live-global-setup.ts`) was verified rejecting: no opt-in; opt-in
  with a wrong declared identity; opt-in with a correct declared identity
  but an unreachable target. The FastAPI-identity function's own rejection
  logic was verified in isolation against a disposable local dummy HTTP
  server and an unreachable port, torn down immediately after.

## Next executable action

No next action is queued for this Codex-review remediation — all four
findings (E01–E04) are closed per the evidence above. If resuming this
branch:

1. Confirm `git status --short` is clean and `HEAD` matches what this file's
   "Current branch and exact HEAD" section (updated at commit time) says.
2. If picking up 10D-5D's still-missing independent closure entry, or
   starting 10D-6, that is new work outside this remediation's scope — plan
   and record it as its own phase-document entry per `CLAUDE.md`'s
   "Persistent Engineering Context", not as a continuation of this one.

## Scope and safety restrictions

No 10D-6 execution. No persistent QA Postgres access (only reachability/
identity-rejection tests against addresses known to be unreachable or
disposable-and-local were performed). No production access. No regulatory
activation. No PR #19 changes. No push, no merge — every commit this session
is local only, on `phase-10d-owner-operator-management`. No new
application features; all changes are test/CI/doc/config remediation for an
already-approved finding set.
