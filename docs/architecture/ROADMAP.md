# CaliTrans TMS — Master Roadmap

**Status as of:** 2026-11-27, `master` @ `978ce8a` (Phase 10C merged, PR #26). 10D rescoped same day after owner-operator business discovery — see `docs/architecture/BUSINESS_REQUIREMENTS.md`.
**Purpose:** single authoritative source for "what's done, what's next, what depends on what." Phase-specific plans live in `docs/architecture/PHASE_*_PLAN.md`; this file indexes them and carries the phases that don't have one yet.

Companion documents (created alongside this roadmap):
- `docs/architecture/BUSINESS_REQUIREMENTS.md` — authoritative, tagged (confirmed/default/open/regulatory-verify) business requirements for the owner-operator/compliance domain.
- `docs/architecture/DEFINITION_OF_DONE.md` — release gate checklist, applies to every phase below.
- `docs/architecture/TESTING_MATRIX.md` — required test coverage by layer/phase.
- `docs/architecture/TECH_DEBT.md` — deferred work and known gaps, cross-referenced from here.
- `docs/architecture/PRODUCTION_READINESS.md` — certification criteria for the eventual Streamlit cutover.

---

## Status legend

| Symbol | Meaning |
|--------|---------|
| ✅ | Shipped on `master` |
| 🚧 | Planned, not started |
| ⏸ | Blocked / waiting on a dependency |

---

## Completed phases (Next.js/FastAPI migration track)

| Phase | Scope | PR | Plan doc |
|-------|-------|----|----------|
| 8 | Read-only API foundation (loads search/detail), Next.js auth + realtime proof | #11 | `WEB_CLIENT.md` |
| 9 | Domain events → Supabase Realtime Broadcast | — | `REALTIME_EVENTS.md`, `OUTBOX.md` |
| 10A | Operations Inbox web migration | #12 | `OPERATIONS_INBOX_WEB.md` |
| 10B | Dispatch Board (Next.js), driver-assignment dropdown | #24, #25 | `PHASE_10B_DISPATCH_PLAN.md` |
| 10C | Load Workspace — edit, notes, documents, communications, timeline | #26 | `PHASE_10C_LOAD_WORKSPACE_PLAN.md` |

Each completed phase followed the same shape: thin FastAPI router over an existing, authorization-gated `application/*` command, then a Next.js screen consuming it — never a parallel reimplementation of business logic.

---

## Remaining roadmap

### 10D — Owner-Operator Management and Compliance 🚧 (final design, 2026-11-27)

**Plan doc:** `docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` (now through its third revision — a 2026-11-27 architecture review, findings D-01 through D-06, caught and corrected a backfill bug that would have reactivated historical/inactive drivers, an ambiguous name-based identity resolution, an eligibility-check race, and a would-be-production-breaking all-day default assignment window). **Requirements doc:** `docs/architecture/BUSINESS_REQUIREMENTS.md` (authoritative; §12 records the review dispositions).

CaliTrans' confirmed model: **10 owner-operators today, growth target 25**, one truck each, working exclusively under CaliTrans' own DOT authority — not a CaliTrans-owned/maintained fleet. Closes the original gap (no driver CRUD beyond a 5-field `create_driver()`, a dead richer implementation in `pages_app/admin.py`) plus the newly-confirmed requirements: driver enrollment numbering with real-number backfill and one-active-enrollment enforcement, truck-replacement history preservation, compliance tracking (default "Pending Verification," never "Valid") with 90/60/30-day recurring expiration alerts gating dispatch eligibility, and assignment accept/decline/completion/release with database-enforced overlap rejection — integrated directly into the *existing* Dispatch Board assignment path (`apply_transition`), not a parallel unprotected one. Built in six bounded subphases:

| Subphase | Scope | Gate |
|---|---|---|
| 10D-0 | Design (this revision) | Human approval |
| 10D-1 | QA safety, `btree_gist` feasibility spike, real driver-number collection, non-destructive migration/rollback drafted and dry-run — bounded prep documented in `docs/architecture/PHASE_10D_1_QA_PREP.md` | ✅ **PASS** — owner decisions resolved, dedicated disposable QA Postgres provisioned and verified (`PHASE_10D_1_QA_PREP.md` SR/SS) |
| 10D-2 | **✅ CLOSED** (certified HEAD `3cea5b752a5d932eb48d08992587cec2a55c803a`, 2026-11-29) — database foundation (`driver_enrollments`, `driver_vehicle_history`, synthetic-manifest backfill) + application layer (canonical `application/drivers/`+`application/enrollments/` commands/queries, `DRIVER_OPERATIONAL_VIEW/EDIT`+`DRIVER_ENROLLMENT_MANAGE` permissions, `api/routers/drivers.py`+`api/routers/enrollments.py`, optimistic concurrency, write-field allowlists). An independent Codex review found 9 P1/P2 defects (caller-suppliable sequence numbers, missing two-writer lock between the API path and the backfill script, non-atomic backfill, a string-equality QA-target guard, lost vehicle data on backfill, scattered legacy-roster-projection writes) — all 9 remediated (`878d755`, `3cea5b7`) and independently re-verified against real QA Postgres (15 integration tests incl. 3 concurrency/atomicity tests, full suite 1627 passed/127 skipped, frontend typecheck clean). See `PHASE_10D_1_QA_PREP.md` §T/§U. | **PASS**, closed — superseded only by a future phase, not reopened by 10D-3+ |
| 10D-3 | **✅ CLOSED** (certified HEAD `1cafc7c7b0ca1bf2d7e6122a2be5d228524b39e4`, 2026-11-29) — `compliance_item_types`, `driver_compliance_items` (renewal-chain history), `driver_compliance_alerts` (90/60/30-day, idempotent), `compliance_requirement_configuration` (singleton regulatory-approval gate, auto-invalidated by trigger on any requirement change); `application/compliance/{models,queries,commands}.py` (`upsert_compliance_item`, `verify_compliance_item`, `verify_vehicle_suitability`, `set_item_type_mandatory`, `get_dispatch_eligibility` — decision ∈ `ELIGIBLE`/`INELIGIBLE`/`UNCONFIGURED`, never vacuously eligible — `run_compliance_alert_sweep`); `DRIVER_COMPLIANCE_VIEW_SUMMARY/VIEW_SENSITIVE/VERIFY` permissions; `api/routers/compliance.py`+schemas; `workers/compliance_handlers.py`+`scripts/enqueue_compliance_alerts.py`. Two independent-review rounds found and closed 3 confirmed defects (vehicle suitability not wired into eligibility; vacuous `eligible=True` on unresolved regulatory config; a resulting roster/detail 500 on any non-compliance-item blocker) — all fixed (`82d177e`, `1cafc7c`) and independently re-verified with real-HTTP evidence against real QA Postgres. See `PHASE_10D_1_QA_PREP.md` §V/§W. | **PASS**, closed — not reopened by 10D-4+ |
| 10D-4 | **✅ ENGINEERING CLOSED** (independently re-verified HEAD `d1b35e19ed2be4948165efc7d81ff3d6b419b8ee`, 2026-11-30) — Assignment safeguards (`driver_assignments` incl. `btree_gist`/`EXCLUDE` overlap + one-outstanding-per-load, `assignment_rejection_log`, `apply_transition` integration, built behind `OWNER_OPERATOR_FEATURES_ENABLED`/`ELIGIBILITY_ENFORCED`, both default off; retires `update_dispatch_assignment`/`apply_legacy_status_update` per owner decision 2). F01–F07 all independently reproduced against a fresh disposable PostgreSQL instance (92 real-Postgres tests, 1,667-test default suite, 100-test frontend suite) — see `PHASE_10D_1_QA_PREP.md` R4A/R4B/R5. Date-driven expiration and the cancel-then-reproposal workflow confirmed to match the approved plan; alert-sweep-vs-sweep concurrency recorded as nonblocking tech debt (`TECH_DEBT.md`), not an open finding. | **Engineering gate: PASS.** **Production release gate: HOLD** — `ELIGIBILITY_ENFORCED`/`FEATURES_ENABLED` activation against a real deployment target still waits on 10D-5 (workspace UI) and 10D-6 (live certification, human sign-off); no regulatory activation performed |
| 10D-5 | Web workspace (roster, compliance, assignment UI; explicit planned-window input ships here, not as a later add-on). **10D-5A ✅ CLOSED** (HEAD `d5b13d6`, 2026-11-30) — workspace nav, `OWNER_OPERATOR_WORKSPACE_VISIBLE`, read-only driver roster. **10D-5B ✅ CLOSED** (HEAD `83c988a`, 2026-11-30, independently accepted after remediation of B01/B02/B03/B04/B05 + session-cache + cross-origin-PATCH review findings) — driver detail workspace, creation, profile/contact edit, availability, enrollment lifecycle (create/end/history/re-enroll), current vehicle/vehicle history/truck replacement, all driving the already-certified 10D-2 commands. **10D-5C ✅ CLOSED** (HEAD `3c18734`, 2026-12-01, independently verified — not only self-reported) — compliance overview/detail workspace, record creation/renewal/verification/rejection, compliance history, 90/60/30-day alerts, current-vehicle suitability verification, server-authoritative eligibility/blocking reasons, role-based sensitive-information protection, all driving the already-certified 10D-3 commands. The C01–C06 remediation (renewal concurrency/locked comparison, decision reversal, effective expiration, current/historical alert accuracy, transactional alert events, in-flight session isolation) was independently reproduced against a fresh disposable PostgreSQL instance and the full frontend suite — see `PHASE_10D_1_QA_PREP.md`'s "Phase 10D-5C engineering closure — independently verified" entry. Two nonblocking items tracked in `TECH_DEBT.md` (#14/#15). **10D-5D HOLD at `a5eb8c8`, local D01–D07 remediation landed at `22e2298`** — the implementation entry's premature PASS was superseded by independent D01–D07 findings; those findings' local remediation (`22e2298`) is itself not yet independently re-verified (no "10D-5D engineering closure — independently verified" entry exists in `PHASE_10D_1_QA_PREP.md`, unlike 10D-5C's). Remediation covers the normal dispatch lifecycle, draft concurrency, Chicago scheduling, assignment refresh, selected identity and conflict recovery. See QA_PREP for the verification and disposition. **10D-5E ✅ mocked browser acceptance complete** (feature freeze, 2026-12-02) — `web/e2e/owner-operator-management.spec.ts` (11 tests) + `assignment-conflict.spec.ts` (8 tests), 19/19 passing, confirmed stable across 3 repeated full runs. Of the original 20 test runs reported in progress, every failure reproduced was a test-file defect (missing route mock, a state-mutation race with query invalidation, an ambiguous multi-match locator, and one test asserting a stale-discard flow the certified D07 design deliberately does not require for an overlap conflict) — zero were demonstrated application defects in the code this subphase's dialogs/pages exercise. `TECH_DEBT.md` #14/#15 closed with real regression coverage (verified by temporarily disabling the guard under test and confirming it fails). Full regression at this entry: backend `pytest -q` **1,690 passed, 208 skipped** (unchanged — no backend code touched); frontend `vitest run` **261 passed, 25 files** (260→261: the one new #14 test); `tsc --noEmit`/`eslint` clean; `python -m compileall` clean. Running the full *existing* mocked `web/e2e/*.spec.ts` suite (not just the two new files) for the first time since 10D-4 surfaced a separate, pre-existing, unrelated regression in `dispatch-board.spec.ts` (3 tests, dating to 10D-4's id-based driver-select change) — tracked as `TECH_DEBT.md` #16. **This entry is mocked-evidence-only, exactly like every 10D-5A–D entry before it** — no live Postgres/FastAPI/Supabase was used; live/transport certification remains 10D-6.

**10D-5E follow-up, same branch, 2026-12-03 — `TECH_DEBT.md` #16 closed, lifecycle test completed, suite stabilized.** Owner approved disposition (a) for #16: `dispatch-board.spec.ts`'s driver fixture now carries a stable `driver_id`, all three affected tests select by that id, and a new dedicated test isolates the no-id `name:` fallback path so it stays covered without being the default. `assignment-conflict.spec.ts`'s full-lifecycle test now actually drives the load through every stage to Completed and the assignment through Release (previously stopped after opening the Transition menu) — every mutation mock updates its own state inside the route handler and the test asserts the resulting UI (status badges, table cells), not just that a request fired. The one remaining timing flake (`owner-operator-management.spec.ts`'s roster-to-detail test) was root-caused via trace analysis, not guessed at: the click and navigation both complete in under 1s even under contention, but the detail route's own JS chunk can take 2s+ to fetch under heavy parallel-worker load before it can mount and fire its first API call — `page.waitForLoadState("networkidle")` now absorbs that (an event wait, not a bigger fixed number) before the assertion. `docs/architecture/TESTING_MATRIX.md`'s `127.0.0.1:5433/calitrans_qa` characterization corrected throughout — it is persistent operational QA infrastructure, not a disposable destructive-test target; `web/playwright.config.ts` now excludes the four live-only specs via `testIgnore` (matching that document's own classification) so the default run is unambiguously mocked-only. Full mocked suite (53 tests, all files except the four live-only ones): 53/53 passed, confirmed across 3 consecutive runs plus one fully-cold-dev-server run (where a single, different, pre-existing test flaked once from the same generic contention class and passed on retry — not a regression, not the target of this fix). Backend pytest 1,690/208 unchanged; frontend vitest 261/25 unchanged; `tsc`/`eslint`/`compileall` clean. 10D-5D remains HOLD, not independently certified by this entry.

**10D-5E Codex independent acceptance review at HEAD `4eeb378`, 2026-12-03 — HOLD, zero P1s, four P2s (E01–E04), all remediated.** E01: `useTransitionLoad`'s invalidation (`web/lib/api/useDispatch.ts`) was missing the assignment-list query — Completed never unlocked Release without a reload/broadcast; fixed by adding it to the shared `useInvalidateLoad` helper, and `assignment-conflict.spec.ts`'s hard-reload stand-in before Release removed, now proving Completed → Released with none. E02: `login-to-load-detail.spec.ts`'s cold-start flake fixed with the same `networkidle` wait TECH_DEBT #16 established; decline/re-enrollment/truck-replacement/compliance tests strengthened to assert resulting UI state after refetch (not just the request sent), each requiring its mock route to actually update state; decline target/version changes now have dedicated coverage (accepting mid-draft invalidates the pinned decline target). Prebuilt Next.js execution (`next build && next start`) and a controlled worker count (6 local/4 CI, not Playwright's CPU-derived default) were evaluated with real measurements and adopted in `web/playwright.config.ts` — see `PHASE_10D_1_QA_PREP.md` for the timing evidence, including an honestly-recorded later slowdown attributed to concurrent machine load, not a regression (every run, fast or slow, passed 54/54 with zero retries). E03: new `web/playwright.live.config.ts` + `web/e2e/live-global-setup.ts` give the live suite its own executable config that fails closed without both an explicit opt-in and a verified-reachable target (tested both failure paths directly); `test:e2e:mocked`/`test:e2e:live` package scripts added; the mocked suite is now a required PR CI job (`.github/workflows/pr-validation.yml`'s new `e2e-mocked` job); live test discovery verified via `--list` with zero tests executed. E04: `TESTING_MATRIX.md`'s prior port-5433 "not disposable" correction was propagated to the files it had missed — `web/e2e/fixtures/qa-sample-data.ts`, all four live-only spec headers, and `docs/SAMPLE_DATA_GUIDE.md`'s setup section — comment/doc-only, every existing database safety guard (identity check, `SYNTHETIC-CALITRANS-QA::` tagging, `assert_safe_target`) left unmodified. Full regression: backend pytest 1,690/208 unchanged, `compileall` clean, frontend `tsc`/`eslint` clean, vitest 261/25 unchanged, mocked Playwright 54/54 across 4 cold runs with zero retries. 10D-5D remains HOLD, unchanged by this entry; no live/production access of any kind. | Mocked E2E passes (10D-5A–C independently verified; 10D-5D local-only; 10D-5E complete, #16 closed, Codex E01–E04 remediated) |

**10D-5D independently passed. 10D-5E E03-A/B and E04-A/B received a bounded correction after the HOLD at `970d9cb`.** Disposable connection pinning, exact service binding, portable Python CI and subprocess credential handling are documented in the latest [QA_PREP entry](PHASE_10D_1_QA_PREP.md). Independent 10D-5E and full 10D-5 engineering acceptance await review. E01/E02 and TECH_DEBT #14-#16 retain closure. | 10D-5D PASS (independent), 10D-5E awaiting independent review |
| 10D-6 | Live certification | Full suite green against real QA Postgres, human sign-off |

See the phase plan for the full schema, permission matrix, and the ten resolved decisions.

### 10G — Chassis and Container Operations 🚧 (new; renamed from the earlier "10D.2" placeholder)

Chassis/container movement tracking, rental-return-deadline tracking, and related charges (`BUSINESS_REQUIREMENTS.md` §7) — confirmed as a real, critical-priority requirement ("dry-run prevention and validated dispatch information") but confirmed as its own phase (RESOLVED-7), not folded into 10D, because it's a larger, independent domain (today chassis is a free-text field on `loads` only; zero rental/return/charge tracking exists). **Renamed from "10D.2" to 10G** specifically so it can't be confused with 10D's own internal 10D-0..10D-6 subphase numbers. No phase plan written yet. Candidate position: after 10D (compliance/assignment model should land first since dispatch eligibility is the more acute gap), before or parallel with 10E.

**Depends on:** nothing structurally from 10D, but shares the same "dispatch eligibility" conceptual surface — sequencing them back-to-back avoids building two separate eligibility-check entry points.

### 10E — Remaining Operational Modules 🚧

Streamlit pages not yet covered by a Next.js equivalent and not already in 10D/10G/10F scope:
- `pages_app/orders_management.py` — remaining pieces beyond what 10C's Load Workspace parity covers (bulk import flows, the `render_booking_review` authorization gap — see Tech Debt — and whatever doesn't collapse into the Load Workspace).
- `pages_app/port_houston_integration.py` — container/booking/PIN lookup and apply-to-load panel.
- `pages_app/billing_profittools.py` — billing readiness / ProfitTools handoff. Now also expected to connect to Phase 10D's settlement requirements (`BUSINESS_REQUIREMENTS.md` §9 — weekly flat-rate settlements, POD-gated payment, deductions, eventual QuickBooks integration, and 10D's `release_assignment` state) — settlement build-out itself is not yet phase-assigned; flag during 10E planning if it needs its own phase instead of folding into billing.
- `pages_app/calendar_view.py`, `pages_app/validation.py`, `pages_app/active_status.py`, `pages_app/dashboard.py` — smaller views, candidates for consolidation into existing Next.js screens rather than 1:1 ports.
- `pages_app/dispatcher_workspace.py` + `ui_components/dispatcher_action_panel.py` ("AI Dispatcher Workspace") — depends on Phase 13 (AI Learning and Dispatch Assistance) for its AI-feedback half; the non-AI half can migrate independently.

**Depends on:** 10D (shares the drivers/enrollment/compliance/assignment data it will reference), 10G if settlement work needs chassis-charge data; the authorization-gap finding in Tech Debt should be resolved before or during this phase regardless of migration order.

### 10F — Streamlit Retirement 🚧

Retire `pages_app/*`, `admin_pages.py`, `app.py`'s Streamlit entry point, and `st.*`-dependent services once 10D/10E reach functional parity. Requires, per module, the same "obsolete Streamlit UI eligible for retirement" classification each prior 10-phase plan already performs (confirmed dead vs. still-imported business logic — business logic in `services/`/`application/` is shared and does not get deleted merely because its UI caller does). Final step: remove the `AppShell.tsx` "Streamlit remains..." banner language (already stale — see `PHASE_10B_DISPATCH_PLAN.md` note) and decommission the Streamlit Cloud deployment. **Streamlit is obsolete and is not treated as a required rollback target for 10D or any later phase** (`BUSINESS_REQUIREMENTS.md` §11.11) — see `PRODUCTION_READINESS.md`.

**Depends on:** 10D, 10E complete. Cannot start until every operational Streamlit page has a Next.js replacement at parity (CLAUDE.md: "preserve... Streamlit Cloud deployment unless a change is clearly justified" — justification is parity, not schedule).

### 11 — Motive Integration 🚧

ELD/telematics integration (driver app, truck location, hours-of-service). Confirmed scope (`BUSINESS_REQUIREMENTS.md` §6): Motive supplies location/activity/HOS data; the TMS remains system of record for enrollment, compliance, assignments, and operational eligibility — this phase is an eligibility *input*, not a parallel tracking system. Columns already reserved on `drivers` (`motive_id`, legacy `motive_password` — write path already removed, see Tech Debt) anticipate this. Needs: API credential storage decision (replace the retired plaintext column with a secrets-manager-backed value, never re-introduce plaintext storage), integration mechanism (API pull/webhook/manual — unresolved, §6.3), a decision on whether HOS/location feeds into `application/compliance::get_dispatch_eligibility` (10D) as a hard block or a soft warning (10D's default proposal: soft warning initially, §6.4), and a sync job pattern consistent with the existing `workers/processor.py` durable-queue design.

**Depends on:** 10D-4 (driver model must carry `motive_id`, and `get_dispatch_eligibility`'s shape must exist before this phase can decide how to feed HOS/location into it).

### 12 — SMS and Communications 🚧

`SMS_ENABLED` gate already exists (`baebb71`); `services/communications/` has a Motive provider stub (`motive_provider.py`) already under test (`tests/test_motive_provider.py`). This phase is the full build-out: outbound dispatch SMS, inbound reply handling, bilingual (English/Spanish) driver-facing messages (`BUSINESS_REQUIREMENTS.md` §8.2 — previously customer-facing only in `CLAUDE.md`, now explicitly extended to drivers), and — confirmed by RESOLVED-6 — the secure driver links themselves for assignment accept/decline and digital BOL/POD submission (§8.3/§8.5; 10D ships only the dispatcher-facing half and the data model this phase's links attach to, not the link mechanism itself), surfaced in the Load Workspace Communications tab (10C) and the eventual Dispatch Board.

**Depends on:** 11 (if SMS is sent via Motive's driver-messaging channel rather than a separate SMS provider — confirm which before planning; `services/communications/base.py` is provider-abstracted either way); 10D-4's assignment model (accept/decline states already exist by then, this phase adds the driver-initiated link path onto them).

### 13 — AI Learning and Dispatch Assistance 🚧

Operations Inbox classification/suggestion AI already exists (`services/operations_ai.py`, `ai_agents/`, `ai_core/`) but dispatcher feedback is not persisted — see memory `feedback-persistence-broken.md`: the feedback write path is a circular wrapper with no actual `INSERT`, so the learning loop never receives corrections today. This phase must fix that persistence gap before any "learns from dispatcher corrections" claim (CLAUDE.md `#AI Rules`) is actually true, then build the Dispatch Assistance half (`pages_app/dispatcher_workspace.py`'s non-UI logic) on top of working feedback capture.

**Depends on:** nothing structurally, but should not be marketed as complete until the feedback-persistence fix lands — currently a correctness gap, not a missing feature.

### 14 — Production Certification and Monitoring 🚧

See `docs/architecture/PRODUCTION_READINESS.md`. Covers: the disposable acceptance environment (Task 3 below), load/perf baseline, error monitoring/alerting for the Next.js+FastAPI stack (nothing exists today beyond test coverage — no APM, no uptime check, no structured prod logging audit), backup/restore drill for Postgres, and a go-live checklist for cutting Streamlit Cloud off in favor of the Next.js deployment.

**Depends on:** 10F (nothing to certify as "production" until Streamlit is no longer the thing dispatchers actually use — if that's already true in practice per the Phase 10B plan's note on stale banner copy, this phase's scope should be re-scoped sooner rather than waiting on 10F's paperwork).

---

## Dependency graph

```
10D (Owner-Operator Mgmt/Compliance, subphases 10D-0..10D-6) ──┬──> 10G (Chassis/Container Ops) ──┐
                                                                │                                   │
                                                                ├──> 10E (Remaining Modules) <──────┘──> 10F (Streamlit Retirement) ──> 14 (Prod Certification)
                                                                │
                                                                └──> 11 (Motive Integration) ──> 12 (SMS/Communications)

13 (AI Learning) ── independent, but blocks "AI learns from corrections" claims until feedback persistence is fixed
```

## Parallel workstreams

These can run concurrently without blocking each other:
- **10D** and **13**'s feedback-persistence fix — disjoint code areas (drivers/compliance vs. operations_inbox AI feedback).
- **11** (Motive) design/credential-storage decision can start as soon as 10D-3/10D-4's `get_dispatch_eligibility` shape ships, in parallel with 10D-5/10D-6.
- **10G** (chassis/container) can be scoped/designed in parallel with 10D's implementation (RESOLVED-7 confirms it's independent) — different tables, no shared code path beyond both referencing `loads`.
- **14**'s acceptance-environment design (Task 3 below) can be scoped now, independent of which functional phase is currently in flight — it's infrastructure planning, not a code dependency.

What must stay sequential: 10D-1's feasibility gate before 10D-4 starts; 10D-4 before 11 (eligibility model must exist before Motive feeds it); RESOLVED-6 (secure links, Phase 12) before 12's driver-facing half can be designed in detail; 10E before 10F (parity gate); 10F before the *final* step of 14 (the actual cutover); 11 before 12 only if SMS routes through Motive (open question, flagged above).
