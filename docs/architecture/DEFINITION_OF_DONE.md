# Definition of Done / Release Gates

Applies to every phase in `docs/architecture/ROADMAP.md`. A phase is not "done" until every applicable item below is checked — not merely implemented.

## Every phase (no exceptions)

- [ ] `python -m compileall -q app.py pages_app services ui_components repositories database utils ai_agents ai_core application api` — clean.
- [ ] `pytest -q` — full suite green (not just the touched area).
- [ ] No new raw SQL in a Streamlit page file (CLAUDE.md `#Architecture Rules`).
- [ ] No new Streamlit import in `services/`, `application/`, or `repositories/`.
- [ ] Any new state-changing operation enforces authorization in `application/` via `require_permission`/`require_role` — not only at the API route or frontend layer.
- [ ] No duplicate canonical function introduced (classification, business-conversation-key, pending-draft merge, work-item completion, multi-container child-load creation, or any new "one canonical X" this phase introduces) — grep for an existing implementation first.
- [ ] Dead-code classification performed (CLAUDE.md `#Code Review and Dead-Code Rules`) before any deletion; only confirmed-dead or safely-consolidated duplicates removed.
- [ ] No destructive DB change without: purpose, migration SQL, DB impact, existing-data impact, rollback SQL, files affected, test plan — disclosed and approved before execution.
- [ ] Migration SQL (if any) is versioned, idempotent where practical, documented, committed.
- [ ] No secret, credential, or customer document committed (`.env`, `secrets.toml`, attachments, PDFs, `storage/`, `backups/`).
- [ ] If `web/lib/api/generated.ts` consumers changed: `npm run api:generate` re-run, diff reviewed, not hand-edited.
- [ ] Phase plan doc written/updated under `docs/architecture/PHASE_*_PLAN.md`, including an "obsolete Streamlit UI eligible for retirement" section if the phase has a Streamlit counterpart.
- [ ] Human approval obtained before broad refactoring or any schema-changing work, per CLAUDE.md `#Required Development Workflow`.
- [ ] A database-generated identity/numbering column (a sequence, `bigserial`, etc.) is never accepted as caller input on a create endpoint/command — the request schema has no such field at all (`extra="forbid"` on the Pydantic model, not just "ignored if present"). If more than one process can allocate from the same generator (e.g. a live API path and an offline backfill/batch script), they share one explicit lock (advisory or row-level) so a collision is structurally impossible, not just untested — verified by a real concurrency test, not code inspection (origin: Phase 10D-2 Codex findings #1/#2, `PHASE_10D_1_QA_PREP.md` §U).
- [ ] Any script or worker capable of connecting to a database fails closed on the database's *actually-resolved* identity (e.g. `db_client.database_identity()`), not a raw configured-URL string comparison, before opening any connection — a routing override (DNS, a `host=` query param, a `PGHOST*` env var) must not be able to defeat the guard (origin: finding #7).
- [ ] A migration/backfill/batch script validates its entire input before writing anything — one invalid record rejects the whole batch; it never partially applies the valid records and reports the bad one in an errors list (origin: finding #6).
- [ ] A denormalized or legacy projection of an authoritative write (a read-model column, a superseded-but-still-read table) is synchronized through one shared helper, called in the same transaction as the authoritative write — not reimplemented inline, with drifting logic, at each call site (origin: finding #5).
- [ ] **Consumer-contract regression**: every HTTP route a changed domain model's shape can reach is actually exercised through a real request (a `TestClient` call hitting the real route, not only a direct call to the underlying application function) — a richer/changed return shape from a shared query/service is a breaking change for every *existing, unrelated* route that consumes it until proven otherwise, not only for the route the change was made for (origin: Phase 10D-3's `_eligibility_summary` regression — `GET /api/v1/drivers`/`GET /api/v1/drivers/{id}` had zero HTTP-level test coverage and silently 500'd on a model shape change made for a different endpoint).
- [ ] **Default-state regression**: at least one test exercises the system's actual out-of-the-box default state (every flag/config at its real default, not a test-arranged "happy path" configuration) — a bug that only manifests before any configuration/approval/verification has happened is the one most likely to ship unnoticed, precisely because most tests arrange the configured-and-passing state first (same origin as above — the crash only occurred in the default, nothing-approved-yet state).
- [ ] **Mixed/empty-collection regression**: a changed function that returns or consumes a collection (list/dict of reasons, items, flags) has at least one test asserting correct behavior when that collection is empty and at least one asserting correct behavior when it holds more than one, non-uniform entry — never assume index `[0]` or a single-element shape stays valid once a sibling change widens what the collection can legitimately contain (same origin).
- [ ] **Engineering closure vs. production release gate stay recorded separately**: a phase that independently reproduces all its findings' closure evidence (code + live tests) is "engineering closed" — that status is recorded as its own entry, not conflated with a production-release/regulatory-activation gate, which can remain HOLD for reasons entirely outside engineering scope (a later dependent subphase, human sign-off, regulatory approval). Never let a passing independent review silently imply production activation (origin: Phase 10D-4 independent review, `PHASE_10D_1_QA_PREP.md` R4B/R5 — the review explicitly reconciled both without conflating them).

## Web/Next.js phases additionally

- [ ] New mutation goes through the existing `application/*/commands.py` canonical command — a new API router/endpoint is a thin wrapper, not a second business-logic implementation.
- [ ] Mutation hook follows the established pattern (`useMutation` + `apiClient`, `ApiError`-verbatim surfacing, realtime invalidation via `invalidationMap.ts`) rather than inventing a new one.
- [ ] Client-side permission gating (`hasPermission(...)`) is cosmetic only — the server-side `require_permission`/`require_role` call is the actual boundary and must exist independently.
- [ ] New realtime-relevant mutation publishes/consumes the matching domain event (`REALTIME_EVENTS.md` channel contract) if other phases' invalidation already expects it.
- [ ] New or changed UI tested in a real browser against the dev server (feature's golden path + at least one edge case), not just type-checked.
- [ ] **Edit-start snapshot timing**: a multi-field edit form that carries an optimistic-concurrency token (`expected_updated_at`/`expected_version`) pins that token at the *first user input change*, not at mount or at the most recent prop value — an untouched field always re-derives from the live prop (so a background realtime refresh keeps showing current data), but once editing has started the pinned token is never silently swapped by that same refresh. Verified by a test that refreshes the underlying record mid-draft and asserts the stale token, not the refreshed one, reaches the API (origin: Phase 10D-5B review findings B01/B02, `PHASE_10D_1_QA_PREP.md`).
- [ ] **Supersession is an edit of current state**: require an explicit expected current ID/version or expected absence, compare under the write lock, and keep the first-insert uniqueness guard. Verify real races against renewal and verification decisions.
- [ ] **Conflict recovery requires explicit discard**: on a stale-draft 409, the draft and its pinned token stay exactly as submitted — save stays disabled — until the user explicitly discards. A new edit after discard captures a freshly pinned token; nothing auto-retries with a silently refreshed version. A single-action mutation with no multi-field draft (e.g. a verify/reject button) is exempt from needing a pinned snapshot at all — read the version directly from the latest query data at click time instead of storing one, since there is no draft to protect from going stale (origin: same findings).
- [ ] Verify complete lifecycle accessibility through mounted consumers. Reason-bearing actions pin identity and version on first input. Scheduling forms label their operational timezone, reject gaps and require explicit fold selection. Assert direct post-mutation query refresh without realtime delivery.
- [ ] **Route/query gating evaluates every guard before firing**: a page or hook that depends on a feature-visibility flag, a permission, and a validated route param (e.g. a positive safe-integer id) checks all of them together before any fetch or realtime subscription starts — never fetch-then-check. Verified by a test asserting zero network calls for the hidden, unauthorized, and invalid-param cases (origin: finding B03).
- [ ] **Session cache isolation**: the persistent query-cache client is cleared (not merely invalidated) at sign-out and at any credential/role change — verified by a same-tab test that signs in as a different role and asserts the prior role's cached detail/sensitive data is evicted. Delayed 401 and success responses from an obsolete request session must neither sign out nor populate the new session (10D-5C C06).
- [ ] Any new HTTP verb (`PATCH`/`PUT`/`DELETE`) a frontend mutation newly starts consuming cross-origin is added to the backend CORS allowed-methods config in the same change — not discovered reactively from a failed preflight (origin: finding "Cross-origin PATCH").

## Database/schema-changing phases additionally

- [ ] Rollback SQL tested, not just written.
- [ ] Idempotency verified (`IF NOT EXISTS` / `ON CONFLICT` patterns or equivalent) — migration can run twice safely.
- [ ] No migration fragment placed inside a page file.
- [ ] Integration tests exercising the migration run only against synthetic data / a disposable database, never a production dump or connection string.

## Security-sensitive phases additionally (auth, payments, driver PII, Motive credentials)

- [ ] `security-reviewer` pass completed; CRITICAL/HIGH findings resolved before merge.
- [ ] No plaintext secret storage introduced or reintroduced (see the already-retired `drivers.motive_password` write path — do not add a new equivalent for any future integration).
- [ ] PII fields (driver license, DOB, compliance item identifiers) have an explicit access-control answer: who can read them, not just who can write them.

## Owner-operator / compliance / assignment phases additionally (Phase 10D and successors)

- [ ] Every `[OPEN]` or `[REG-VERIFY]` item in `BUSINESS_REQUIREMENTS.md` touched by the subphase has an explicit resolution recorded before implementation — not silently defaulted. For 10D specifically, cross-check against the "Resolved decisions" / "Still open or regulatory-only" split in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`.
- [ ] `driver_number` uniqueness and non-reuse verified by a test that performs an end/re-enroll cycle, not just a single-insert happy path. Backfilled numbers for pre-existing drivers match the real-world business numbers collected in 10D-1, not row-order-invented values.
- [ ] Exactly one active enrollment per person enforced by a database constraint (`uq_driver_enrollments_one_active`), not only an application-level check.
- [ ] Truck replacement preserves the prior truck's full record in `driver_vehicle_history` (not overwritten in place) — verified by a test that replaces a truck and then re-queries the prior record.
- [ ] A new compliance item defaults to "Pending Verification," never "Valid"/"Verified," on insert — verified by a test, not just code inspection. A renewal inserts a new row (new id) rather than updating `expires_on` in place.
- [ ] 90/60/30-day alert generation is idempotent and independently correct across a renewal cycle (a renewed item's alerts are not suppressed by its prior cycle's already-triggered alerts). Identify current versus superseded alerts and verify that new rows and their nonsensitive invalidation event commit or roll back together.
- [ ] Dispatch-eligibility hard-block enforcement is enforced in `application/` at the assignment command boundary **and** inside the existing `apply_transition` path the Dispatch Board actually calls — not only a new, separate endpoint nothing in production uses yet.
- [ ] Assignment overlap/conflict rejection is tested against a real database constraint (`tests/integration/`), not only a mocked application-layer check. If the `btree_gist`/`EXCLUDE` approach proved infeasible in 10D-1's spike, the fallback's equivalence is proven by a concurrency test demonstrating no race under genuinely concurrent requests — not accepted as a documented weaker guarantee.
- [ ] A rejected (conflicting) assignment attempt is still auditable after its own transaction rolls back — verified by a test that triggers the conflict and then queries `assignment_rejection_log` in a fresh connection.
- [ ] Enrollment termination is blocked while the enrollment has any assignment in `Proposed`/`Accepted` — verified by a test, with the blocking load ids surfaced in the error.
- [ ] Driver/enrollment/compliance edits enforce optimistic concurrency (`expected_updated_at`/`expected_version`) — verified by a test that submits a stale expected value and asserts a conflict, not a silent overwrite.
- [ ] API responses use the role-appropriate allowlist DTO for the caller's actual permission (`DriverOperationalOut` vs. `DriverSensitiveOut`, `ComplianceSummaryOut` vs. `ComplianceDetailOut`) — verified by asserting a dispatcher-scoped response never contains a manager/admin-only field, not by trusting the UI to hide it.
- [ ] No fleet maintenance/repair/depreciation feature introduced under any framing — this is a permanent exclusion (`BUSINESS_REQUIREMENTS.md` §1.3/§3.2), not a deferred one; flag and stop if a task seems to require it.
- [ ] `motive_password` and any future Motive credential remain write-never/non-plaintext — re-verified, not assumed carried forward.
- [ ] No Streamlit fallback/rollback dependency introduced for this phase — Streamlit is obsolete (`BUSINESS_REQUIREMENTS.md` §11.11); do not add a certification item requiring it.
- [ ] Backfilling a legacy `Historical` driver never produces an `Active` enrollment, and a null/unrecognized legacy status produces no enrollment row at all (held for human review) — verified by a test, not just the mapping table in the plan doc (D-01).
- [ ] Driver/enrollment/compliance assignment identity is resolved by `driver_id`/`enrollment_id` at every write boundary — a grep for name-based driver lookup inside any command or router returns nothing (D-05).
- [ ] Every pairwise interaction in the concurrency design (assignment creation vs. compliance verify/reject/expire/mandatory-flip/enrollment-termination) has a real-PostgreSQL concurrency test, run with genuinely concurrent connections — not a mocked/single-threaded substitute (D-02).
- [ ] Every disallowed cell in the assignment lifecycle transition matrix is tested and confirmed to leave the row's status unchanged (D-03).
- [ ] The four `OWNER_OPERATOR_*` flags (`WORKSPACE_VISIBLE`, `FEATURES_ENABLED`, `ELIGIBILITY_ENFORCED`, `MAINTENANCE_MODE`) exist and are verified independently — `ELIGIBILITY_ENFORCED=false` restores pre-phase compliance-check behavior; `MAINTENANCE_MODE=true` freezes new-domain writes; neither can touch the overlap constraint, which has no flag. `ELIGIBILITY_ENFORCED=false` is documented as a last resort, not a default incident response (`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.14).
- [ ] No all-day (or other load-date-derived) default assignment window is reachable from production dispatcher traffic — confirmed by a test that a flag-on, no-explicit-window call is rejected, not silently defaulted (finding #8).
- [ ] Production rollback plan for this phase distinguishes pre-real-records (conditionally droppable) from post-real-records (never dropped — flag/redeploy/forward-correction/backup-restore only) (D-04).

## Release gate summary

| Gate | Blocks merge? |
|------|----------------|
| Compile + full test suite | Yes |
| Authorization boundary in `application/` | Yes |
| Dead-code classification before deletion | Yes |
| Destructive DB change without disclosure | Yes — hard block |
| Missing phase plan doc | Yes |
| Tech debt introduced without a `TECH_DEBT.md` entry | Yes |
| Stale/cosmetic UI copy (e.g. banner text) | No — track in Tech Debt, don't block |
