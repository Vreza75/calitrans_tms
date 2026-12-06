# Production Readiness

Certification criteria for cutting the Next.js/FastAPI stack over as CaliTrans TMS's actual system of record and decommissioning Streamlit Cloud. Owning phase: 14 (`ROADMAP.md`), but several items should be verified incrementally as earlier phases ship rather than batched at the end.

## Current state (as of this audit)

- Streamlit Cloud deployment still exists; `AppShell.tsx`/`WEB_CLIENT.md` copy still frames Streamlit as the operational system, which `PHASE_10B_DISPATCH_PLAN.md` already flags as stale in practice (see `TECH_DEBT.md` #7).
- No APM, uptime monitoring, or structured production-logging audit exists for FastAPI or Next.js.
- No documented backup/restore drill for the production Postgres instance within this repo's docs.
- Realtime (Supabase Broadcast) has no row-level authorization — `REALTIME_EVENTS.md` already documents this as accepted-risk ("payloads are invalidation-oriented, not a data channel," no sensitive data in broadcast metadata) — carry that same invariant forward, don't relax it under production load.
- Live-acceptance E2E coverage exists for Inbox/Dispatch/Load Workspace; does not yet exist for drivers/enrollment/compliance/assignments (Phase 10D), chassis/container operations (Phase 10G), billing/settlements, or Port Houston.

## Certification checklist (do not cut over until all are true)

### Functional parity
- [ ] Every Streamlit page in active dispatcher/manager/accounting use has a Next.js equivalent at functional parity (tracked per-module in Phase 10E/10F plan docs).
- [ ] `tests/test_direct_mutation_scanner.py`'s dead-code assumptions re-verified true immediately before retirement (functions it currently treats as unreachable must still be unreachable).

### Operational monitoring
- [ ] Error tracking wired for both FastAPI (5xx rate, unhandled exceptions) and Next.js (client-side errors).
- [ ] Uptime check on the production API and web deployment.
- [ ] `worker_jobs` queue depth/age alerting (durable queue already exists — `workers/processor.py`; no alerting on a stuck/growing queue exists yet).
- [ ] Domain events / outbox processor failure-rate visibility (`services/outbox_processor.py`) — a silently-failing publisher would degrade realtime invalidation without any user-visible error today.

### Data safety
- [ ] Backup/restore drill performed and documented against the production Postgres instance (not just the disposable QA one).
- [ ] Rollback plan verified for the most recent schema migrations actually applied in production, not merely written.
- [ ] Confirm no plaintext secret (e.g. any legacy `motive_password` value — `TECH_DEBT.md` #4) is exposed anywhere in logs, exports, or admin views before cutover.

### Performance
- [ ] Baseline load/perf numbers captured for the API under realistic CaliTrans volume (10-20 drivers, single-digit concurrent dispatcher users — this is a small-business system; do not over-engineer load testing beyond that actual scale).
- [ ] Confirm the ~150-400ms per-round-trip Supabase connection overhead noted in `BACKEND_BOUNDARY_PHASE_1.md` is still acceptable at production scale, or has been addressed if request volume grew.

### Security
- [ ] `security-reviewer` pass across `api/`, `application/`, `web/lib/auth` before cutover — not per-PR spot checks only.
- [ ] Session token secret (`SESSION_SECRET_KEY`) and `API_AUTH_TOKENS` rotation plan documented.
- [ ] Confirm every state-changing API route still enforces authorization at the `application/` boundary, independent of the frontend (re-run the full authorization test suite, don't assume no regression).

### Owner-operator compliance and dispatch safety (Phase 10D and successors)
- [ ] No owner-operator can be dispatched while an enforced-mandatory compliance item (per RESOLVED-2, `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`) is missing/unverified/expired — verified by a live test against real data shortly before cutover, not just the mocked unit test. Confirmed on **both** `create_assignment` and the existing `apply_transition` Dispatch Board path (`BUSINESS_REQUIREMENTS.md` §11.5) — not just one of them.
- [ ] 90/60/30-day compliance-expiration alert job confirmed running on a real schedule in the target environment (not just passing in test) before cutover, including correct recurrence across a renewal cycle (§11.3).
- [ ] `driver_number` sequence confirmed never reused across at least one real end/re-enroll cycle in the acceptance environment, and the production backfill's numbers match the real-world business numbers collected in 10D-1 (not row-order-invented values).
- [ ] Exactly one active enrollment per person enforced in the production schema (`uq_driver_enrollments_one_active`), not only in QA.
- [ ] Assignment overlap `EXCLUDE` constraint (or its proven-equivalent fallback, per RESOLVED-10's gate) confirmed present and firing in the production schema, not only the QA schema.
- [ ] `assignment_rejection_log` confirmed capturing rejected attempts in production, verified by one live-fired test case, not assumed from the QA test alone.
- [ ] Optimistic-concurrency conflicts on driver/enrollment/compliance edits return a clean conflict response in production, not a raw database error.
- [ ] `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` is confirmed off in production until 10D-5's explicit planned-window UI has shipped — no all-day or other load-date-derived default window is ever reachable from real dispatcher traffic (`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` finding #8). `OWNER_OPERATOR_FEATURES_ENABLED` and the overlap constraints are a separate, earlier gate (§2.14) — do not conflate the two.
- [ ] Production rollback for this phase follows the pre-real-records vs. post-real-records split in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.14 — no drop-based rollback is used once any real enrollment/compliance/assignment record exists.
- [ ] `BUSINESS_REQUIREMENTS.md`'s `[REG-VERIFY]` items touched by shipped functionality (§3.5, §4.7, §9.7) have been verified against the actual regulation or a qualified advisor, not left as assumptions baked into shipped enforcement logic. In particular: no `compliance_item_types` row is flipped to `is_mandatory_for_dispatch = true` in production until its regulatory status is actually confirmed.

### Rollback plan for the cutover itself
- [ ] A documented rollback path exists for some defined window after cutover (redeploy the prior Next.js/FastAPI build, or disable the newly-shipped feature behind its own flag), in case a parity gap surfaces in production that testing missed — this is explicitly a small-business system without a large QA team; a quiet rollback option is cheaper than a confident one-way cutover. **Streamlit is not an acceptable rollback target** (`BUSINESS_REQUIREMENTS.md` §11.11) — it is obsolete and is not kept running, maintained, or treated as a safety net for this or any later phase's cutover.

## Explicitly not required

Per CLAUDE.md's "favor reliability, maintainability... over unnecessary enterprise complexity": this certification does not require a dedicated SRE on-call rotation, multi-region failover, or load testing beyond CaliTrans' actual 10-20-driver scale. Match the certification bar to the business, not to an enterprise template.
