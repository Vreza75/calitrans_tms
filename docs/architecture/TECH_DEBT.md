# Technical Debt and Deferred Work

Running log, cross-referenced from `docs/architecture/ROADMAP.md`. Entries are findings, not yet-approved fixes — each needs a human decision per CLAUDE.md before any destructive or security-relevant change proceeds.

## Confirmed findings (this audit, 2026-11-27)

### 1. `pages_app/admin.py` — dead code that still receives live security patches

**Classification:** Deprecated but referenced (by habit, not by any router).

`pages_app/router.py` imports `render_master_data_admin` from the **root** `admin_pages.py`, not from `pages_app/admin.py`. `pages_app/admin.py` has no import site anywhere in the repo (`app.py`, `pages_app/router.py`, tests) — it is unreachable from the live app. Despite that, `docs/architecture/BACKEND_BOUNDARY_PHASE_1.md` records that a security fix (removing the `motive_password` write) was applied to `pages_app/admin.py::_upsert_driver()` specifically, meaning this file has been maintained as if live.

- `pages_app/admin.py::_upsert_driver()` writes the full `drivers` column set (license, DOB, truck VIN/year/make/weight/value, hire date, Motive ID, status, notes) via raw `db_client.execute()` — **no `AuthenticatedActor` parameter, no `require_permission` call**. If this file ever gains a real caller again, it is a live authorization bypass, not a found-and-fixed one — the pattern directly mirrors the already-documented `orders_management.py::render_booking_review` gap flagged in `PHASE_10C_LOAD_WORKSPACE_PLAN.md`.
- `tests/test_direct_mutation_scanner.py`'s regex (`update_row_fields|add_row|attach_file_to_row|apply_transition|send_sms`) does **not** catch raw `execute()`/`read_df()` calls, so this file's pattern would not trip that guard even if it were wired back in.
- **Decision needed:** delete `pages_app/admin.py` outright (confirmed dead, and `application/admin/commands.py::create_driver` + the canonical `admin_pages.py::render_drivers_admin` already cover driver creation with proper authorization), or keep it only if Phase 10D's richer field set needs porting from it first. Recommendation: port the useful field list into the canonical `application/drivers/commands.py` this phase introduces, then delete `pages_app/admin.py`. Do not leave it in place receiving further edits under the belief that it's live.

### 2. Canonical driver command is missing most of the `drivers` table

`application/admin/commands.py::create_driver()` (the one authorized, router-wired path) only accepts `driver_name`, `carrier_id`, `phone`, `email`, `truck_number`. The `drivers` table (via `database/drivers_master_data_migration.sql`) also has `dashcam_number`, `connector_type`, `driver_license`, `dob`, `license_plate`, `vin`, `truck_year`, `truck_make`, `truck_weight`, `truck_value`, `hire_date`, `motive_id`, `status`, `notes` — none of these are settable through any authorized path today. The only place that ever wrote them was the now-dead `pages_app/admin.py::_upsert_driver()`. There is also no `update_driver()` command at all — `create_driver()` only inserts. **This is Phase 10D's primary scope**, not a side finding — see `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`.

### 3. No "equipment" entity — truck attributes are embedded 1:1 on `drivers`

Truck fields (`truck_number`, `vin`, `truck_year`, `truck_make`, `truck_weight`, `truck_value`, `license_plate`) live directly on the `drivers` row. There is no trailer/chassis master-data table either — chassis is a free-text field on individual `loads` rows only. This works for CaliTrans' current one-truck-per-driver reality but means a truck can't be reassigned between drivers, tracked while unassigned, or have its own maintenance/compliance history independent of whoever currently drives it. **Flag for a human decision in Phase 10D**: keep the embedded model (lower complexity, matches current fleet size of 10-20 trucks) or introduce a normalized `equipment` table decoupled from `drivers` (schema change — requires the full disclosure CLAUDE.md `#Database Safety` demands, not assumed in this planning pass).

### 4. `drivers.motive_password` column still exists, unused, un-dropped

Per `BACKEND_BOUNDARY_PHASE_1.md`: the app no longer reads, writes, or displays this column (shows "Yes - rotate manually" / "No" only), but the column itself was never dropped and any pre-existing plaintext values were never rotated. Action is manual and outside any phase's automated scope — flagged again here because Phase 11 (Motive Integration) will need a credential-storage answer and must not reintroduce a plaintext column for the new flow.

### 5. AI dispatcher feedback does not persist (blocks Phase 13's stated capability)

Per existing memory (`feedback-persistence-broken.md`): the dispatcher AI feedback write path is a circular wrapper with no actual `INSERT`. CLAUDE.md's `#AI Rules` states the AI "may learn from dispatcher corrections" — today it structurally cannot, because corrections are never saved. This must be fixed before Phase 13 work is described as delivering that capability.

### 6. `tests/integration/` has no tests

Only `__init__.py` exists. See `TESTING_MATRIX.md` — recommend Phase 10D introduces the first real integration test (against the already-existing disposable QA Postgres) rather than deferring again.

### 7. Stale operational narrative in shipped UI copy

`web/components/AppShell.tsx`'s topbar banner and `docs/architecture/WEB_CLIENT.md`'s status line both still describe Streamlit as "the operational system of record" / "full operational surface." Per `PHASE_10B_DISPATCH_PLAN.md`'s own note, this has not been true for some time. Low-risk copy fix, not gating any phase, but should be corrected before or during 10E so the UI stops asserting something false while 10E is actively replacing more of Streamlit.

### 8. `orders_management.py::render_booking_review` authorization gap (previously identified, still open)

Carried over from `PHASE_10C_LOAD_WORKSPACE_PLAN.md`: this function's Save/Mark Missing Info/Mark Verified/Save Notes/Cancel actions call `DispatchDatabaseClient().update_row_fields(...)` directly, with no `AuthenticatedActor` parameter and no authorization check. Confirmed still unreachable in production call paths as of this audit (`tests/test_direct_mutation_scanner.py::test_dead_code_files_are_still_actually_unreachable` still passes), so not an active exploit, but should be patched or deleted before Streamlit retirement (10F) rather than carried forward indefinitely.

### 9. No compliance, enrollment, or assignment data model exists (confirmed by business discovery, 2026-11-27; design finalized same day)

**Classification:** Production-required, not yet built — not dead code, a genuine gap.

Business discovery (`docs/architecture/BUSINESS_REQUIREMENTS.md`) confirmed CaliTrans needs sequential driver numbering (non-reused, truck-swap-stable, with truck-replacement history preserved), compliance tracking defaulting to "Pending Verification" with 90/60/30-day recurring expiration alerts hard-gating dispatch eligibility, and assignment accept/decline/completion/release with database-enforced overlap-conflict rejection — integrated into the Dispatch Board's *existing* assignment path (`apply_transition`), not a parallel unprotected one. A repo-wide check confirmed **none of this exists in any form** today. A second discovery session (same day) resolved all ten structural open questions this left standing. A third pass — an architecture review — then caught and corrected four real design defects in that resolution before any migration was drafted: a backfill that would have silently reactivated historical/inactive drivers as `Active` (D-01), a driver-identity resolution scheme relying on ambiguous name matching (D-05), an eligibility check vulnerable to a check-then-act race (D-02), and an all-day default assignment window that would have broken CaliTrans' confirmed multiple-moves-per-day workflow in production (finding #8). See `BUSINESS_REQUIREMENTS.md` §12 and `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s finalized design, split into six bounded subphases (10D-0 through 10D-6) with a feature-flag-gated production activation. Tracked here until 10D-1 through 10D-6 actually ship.

### 10. `drivers.carrier_id` / `carriers` table — resolved, retained unchanged

**Classification:** Resolved (business decision made; previously uncertain).

Business discovery confirmed owner-operators work exclusively under CaliTrans' own DOT authority (`BUSINESS_REQUIREMENTS.md` §1.4), raising a question about `drivers.carrier_id`/`carriers` (`mc_number`, implying independent motor-carrier identity). **Resolved (RESOLVED-4, `BUSINESS_REQUIREMENTS.md`):** table retained as-is; no separate carrier record required for owner-operators; `carrier_id` stays nullable/unused for them. Removal/repurposing deferred indefinitely — this is a closed decision, not an open one, but no code change follows from it either, so it stays listed here as a no-action-taken item rather than being removed from this log.

### 11. No chassis/container master data exists despite being a stated critical priority

**Classification:** Production-required, not yet built.

`BUSINESS_REQUIREMENTS.md` §7 confirms chassis-rental tracking, return-deadline tracking, and dry-run prevention as critical priorities. Current state: chassis is a free-text field on individual `loads` rows only — no rental/provider/return-deadline/charge tracking anywhere in the schema or code. **Confirmed (RESOLVED-7) as its own phase — Phase 10G** (renamed from the earlier "10D.2" placeholder to avoid colliding with Phase 10D's own 10D-0..10D-6 subphase numbers), see `ROADMAP.md`.

### 12. Two additional live driver/truck-assignment write paths exist beyond `apply_transition` (confirmed, 10D-1 audit, 2026-11-28)

**Classification:** Production-required, live, not dead — a real gap for Phase 10D-4's safeguard coverage, not a hypothetical one.

`application/dispatch/commands.py::update_dispatch_assignment` (called only from `pages_app/dispatch_board.py`'s "Save Status Update" button) and `application/dispatch/commands.py::apply_legacy_status_update` (called only from that page's `_render_legacy_status_tab`) both write `loads."Driver Name"`/`"Truck Assigned"` directly via `db_client.py::update_row_fields`, **without** going through `apply_transition`. Neither has any compliance-eligibility or assignment-overlap awareness, and `apply_legacy_status_update`'s own docstring already documents it as a pre-Phase-5B gap "not fixed here." If Phase 10D-4's eligibility/overlap safeguards are activated (`OWNER_OPERATOR_ELIGIBILITY_ENFORCED=true`) while these two paths remain unconverged, a dispatcher using either Streamlit button bypasses the safeguard entirely. **Disposition (owner decision 2, 2026-11-28 — supersedes the earlier "converge" recommendation):** both functions are to be **retired**, not converged/rebuilt. Dependency verification confirms it's safe — `git grep` finds no caller of either function outside `pages_app/dispatch_board.py`. Sequencing: repoint the Dispatch Board's two call sites at `transition_load`/`apply_transition` first, then delete these two functions (standard Task 3 Streamlit-retirement discipline), before `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` is ever turned on in production — not deleted in any pass before that repointing lands, or the Dispatch Board's Streamlit assignment UI breaks outright. No deletion executed yet. See `docs/architecture/PHASE_10D_1_QA_PREP.md` §C.

### 13. No sweep-vs-sweep concurrency test for the compliance alert job (confirmed, 10D-4 independent review, 2026-11-30)

**Classification:** Nonblocking technical debt — structurally mitigated, not an open correctness finding.

`application/compliance/commands.py::run_compliance_alert_sweep` has a concurrent-sweep-vs-assignment-creation test (`test_alert_sweep_can_run_during_assignment_without_changing_eligibility`), but no test drives two concurrent invocations of the sweep itself against each other. `database/owner_operator_compliance_migration.sql`'s `driver_compliance_alerts unique(compliance_item_id, threshold_days)` constraint plus the sweep's `ON CONFLICT DO NOTHING` insert makes a duplicate-alert race structurally impossible regardless of timing, so this does not block any gate. Worth a dedicated two-thread test for completeness in a future pass. See `PHASE_10D_1_QA_PREP.md` Phase 10D-4R5.

### 14. No dedicated test for `openAttachment`'s session-generation guard under a mid-download credential change (confirmed, 10D-5C independent review, 2026-12-01)

**Classification:** Nonblocking technical debt — low risk, not a demonstrated defect. **Resolved 2026-12-02 (10D-5E).**

`web/lib/api/client.ts::openAttachment` gained the same `assertRequestSession` generation guard as `apiRequest` (10D-5C's C06 remediation), with three call sites (after fetch, after error-body parse, after blob conversion). No test exercises the specific "session changes while an attachment download is in flight" case for this function, unlike `apiRequest`'s own dedicated 200/401 delayed-body tests. The risk is low: any thrown `AbortError` from the guard follows the exact same `catch` block (close the temporary tab, revoke any created blob URL, rethrow) every other already-tested `openAttachment` failure path (network error, non-2xx, popup-blocked) already exercises — so this is a coverage gap, not an unverified code path shape. Add a dedicated test before this path carries meaningful production attachment-download volume.

**Resolution:** `web/tests/open-attachment.test.ts` gained "aborts cleanly if the session changes while the attachment download is in flight, even when the token is reused" — mirrors `api-client.test.ts`'s existing delayed-body pattern, exercising the guard immediately after blob conversion (the one a mid-download credential change actually races against) with a controlled, not-yet-resolved `blob()` promise. Verified to actually catch a regression (temporarily disabled the guard, confirmed the test fails with "promise resolved instead of rejecting", then restored and confirmed `git diff` on `client.ts` is empty) before counting it as closed. Full frontend suite 261 passed/25 files (260→261, this one new test; no other changes).

### 15. Cosmetic React `act()` warning in a 10D-5C compliance test (confirmed, 2026-12-01)

**Classification:** Nonblocking technical debt — cosmetic, test still asserts correctly. **Resolved 2026-12-02 (10D-5E).**

`web/tests/compliance-panel.test.tsx`'s "submits the expected current ID and version alongside the renewal" test logs a React Testing Library `act()` warning (a state update inside `ComplianceItemRow` not wrapped in `act(...)`). The test's assertions still pass and are correct; this is a test-hygiene nit (a `fireEvent`/`waitFor` sequencing gap), not a product defect. Worth cleaning up opportunistically when next touching that file.

**Resolution:** root cause was narrower than "a sequencing gap" — three call sites in this file (the renew-button open, the submit-renewal click, and a separate test's verify-button click) used the raw DOM `.click()` method instead of this codebase's established `fireEvent.click()` convention (29 uses each in `driver-detail-forms.test.tsx`/`assign-driver-dialog.test.tsx`); `fireEvent.click()` wraps the dispatched event in `act(...)`, plain `.click()` does not. Replaced all three with `fireEvent.click()`. Reproduced the warning 3/3 times before the fix, confirmed 0/1 after; all 12 tests in the file still pass.

### 16. `dispatch-board.spec.ts` driver-assignment tests fail against the current `AssignDriverDialog.tsx` (confirmed, 10D-5E full-suite regression pass, 2026-12-02)

**Classification:** Confirmed, demonstrated application-surfacing regression in existing (pre-10D-5E) browser acceptance coverage — not caused by 10D-5E's own changes (only `web/e2e/owner-operator-management.spec.ts` and `assignment-conflict.spec.ts` were touched this phase), not yet fixed, requires an owner decision on disposition before fixing. **Not a 10D-5E deliverable** — found only because this phase ran the full mocked `web/e2e/*.spec.ts` suite for the first time since 10D-4, not just the two new 10D-5E files.

Three tests fail reproducibly in isolation (`--workers=1`, not a parallel-run flake, confirmed by repeated runs): `"dispatcher can assign a driver and the card reflects it after invalidation"`, `"P1 fix: a stale assignment conflict surfaces the server's message and refreshes the board"`, `"P1 fix: a driver can be assigned to a load still at a pre-dispatch status (New)"`. Root cause: `dispatch-board.spec.ts`'s driver fixture (`{ driver_name: "Joe Driver", phone: "5551234567", truck_number: "T-100" }`, no `driver_id`) predates Phase 10D-4; at commit `6b40fe9` (10D-4), `AssignDriverDialog.tsx::optionValue()` changed every `<option>`'s `value` from a plain driver name to an id-based scheme with a `` `name:${driver_name}` `` fallback for the no-id case (`git show ff66f7f:web/components/dispatch/AssignDriverDialog.tsx` confirms the pre-10D-4 dialog used `value={driver.driver_name}` directly). The three tests call `page.getByRole("combobox").selectOption("Joe Driver")`, which Playwright matches only against the option's `value` attribute, not its visible label — so it now looks for an option valued exactly `"Joe Driver"`, which no longer exists (the actual value is `"name:Joe Driver"`).

This is an intentional, approved design change (plan finding D-05: resolve by `driver_id`, never by ambiguous name-matching), not an accidental behavior change — so the fixture/test is what's now out of date, not necessarily the component. **Two possible dispositions, neither implemented here:** (a) update the fixture to carry a `driver_id` (matching 10D-2's "no driver lacks a backfilled id" invariant) and the test's `selectOption` call to use it, or (b) if a `driver_id`-less fixture is intentionally kept to represent the no-id fallback edge case, update `selectOption` to target the new `` `name:Joe Driver` `` value. Left to the owner/reviewer to choose rather than guessed at here, consistent with CLAUDE.md's dead-code/review discipline (don't assume intent, disclose and ask). Also surfaced: `docs/architecture/TESTING_MATRIX.md` mislabeled this file (and two others) as requiring a live backend, which plausibly let this regression go unnoticed for three subphases — corrected in this pass, see `TESTING_MATRIX.md`'s own note.

## Deferred by explicit prior-phase scope decisions (not new findings)

- Motive integration, SMS sending, AI/dispatcher-feedback development — explicitly excluded from Phases 10B/10C; now scheduled as Phases 11/12/13 in `ROADMAP.md`.
- Operations Queue filter/classify/sort still partly Python/Pandas post-load rather than fully pushed into `application.work_items.queries` (`BACKEND_BOUNDARY_PHASE_1.md` Known Limitation #2) — Phase 2 scope there, still open.
- Operations-case update step runs as a separate non-atomic step after the main load-creation transaction (`BACKEND_BOUNDARY_PHASE_1.md` Known Limitation #1) — needs `SAVEPOINT`s, deferred.
- No APM / uptime monitoring / structured production logging audit exists for the Next.js+FastAPI stack — scoped into Phase 14.
