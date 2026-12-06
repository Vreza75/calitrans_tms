# CaliTrans TMS — Business Requirements (Owner-Operator Model)

Authoritative requirements reference for the owner-operator / driver-compliance
domain. Supersedes the fleet/equipment framing in the original
`PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`. Source: dispatcher/owner business
discovery session, 2026-11-27.

Every requirement below is tagged:

- **[CONFIRMED]** — stated directly by the business as fact or hard rule.
- **[DEFAULT]** — not stated explicitly; a reasonable implementation default proposed here, needs sign-off, not a verified business rule.
- **[OPEN]** — a decision only the business can make; no default assumed.
- **[REG-VERIFY]** — touches FMCSA/DOT regulatory territory; must be verified against the actual regulation (or counsel/compliance consultant) before being encoded as an enforced rule, not just assumed from this conversation.

---

## Resolution pass (2026-11-27, second discovery session)

Ten structural decisions below were made by the business/owner to unblock Phase 10D's final design. Each is tagged **[RESOLVED-N]** and referenced inline at the item(s) it closes. Resolving a decision does not delete the original `[OPEN]` tag's context — it's left in place with a `**Resolution:**` line appended, so the reasoning that led to the decision stays visible. Items not listed here remain `[OPEN]`/`[REG-VERIFY]` and are unresolved.

1. **Person/enrollment separation — approved**, with three refinements: preserve existing (real-world) business driver numbers rather than inventing new ones at backfill time; preserve actual roster status and historical records; enforce exactly one active enrollment per person at a time (new invariant); assignments must reference the specific enrollment they were made under, not just the person. Closes §2.5.
2. **Hard-block dispatch** for missing, unverified, or expired *mandatory* compliance — "mandatory" itself is data-driven (a reference table, not hardcoded), and which item types are mandatory is **subject to verified regulatory and business rules** (§4.7/§3.5 stay `[REG-VERIFY]` — this resolution fixes the *enforcement mechanism*, not the *mandatory-item list*, which still needs verification before any item is flagged mandatory in production). Closes §4.6.
3. **Assignment-level planned start/end windows**, used initially for overlap detection — decoupled from (a) the customer's actual appointment time and (b) the actual execution timestamps (real pickup/delivery), which are tracked as separate fields, not conflated with the planned window. Closes §5.4 (planned-window source) but leaves §5.4's time-window *derivation for today's one-click assign-driver dialog, which has no time-window input at all* as a new open implementation question — see `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.4.
4. **`carriers` table retained**, no change. CaliTrans owner-operators do **not** require a separate `carriers` row (confirms §1.4's "exclusive authority" reading) — `drivers.carrier_id` simply stays nullable/unused for owner-operators. Removal/repurposing of the table itself is deferred, not decided now. Closes §1.6.
5. **Permission split approved**: operational driver information (contact/truck-in-use/status) is dispatcher-manageable; compliance *approval* (verification) and enrollment *termination* are management-only. This is a **capability expansion for dispatcher** versus today's system (today `MASTER_DATA_EDIT` excludes dispatcher from all driver fields) — flagged explicitly since it changes an existing role boundary, not just adds a new one. See `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s permission matrix.
6. **Secure driver links preferred over mandatory accounts** — confirmed, not just defaulted. All *external* (driver-initiated) interactions — accept/decline via link, POD/BOL submission — are **Phase 12 scope**, not Phase 10D. Phase 10D builds the dispatcher-facing half only (create assignments, record a driver's response as relayed to the dispatcher by phone/in person) and the data model the secure-link flow will attach to later. Closes §8.4.
7. **Chassis/container operations confirmed as a separate phase** — renamed from the earlier placeholder "10D.2" to **Phase 10G** (sibling to 10A-10F, not a 10D subphase) to avoid colliding with 10D's own internal 10D-0..10D-6 subphase numbering. See `ROADMAP.md`. Closes the sequencing half of §7.4/§7.5 (the schema itself is still that phase's own design work, not resolved here).
8. **Minimal realtime invalidation events approved**: assignment status changes, enrollment status changes, driver availability changes, and driver eligibility changes — all invalidation-only (ids/enums/booleans), **no sensitive payload** (no compliance identifiers, no dates, no PII), consistent with `REALTIME_EVENTS.md`'s existing "broadcast is invalidation-oriented, not a data channel" invariant. Closes the realtime half of the original open-questions list.
9. **Plain sequential integer driver numbers, database-generated, never reused** — a dedicated Postgres sequence object, not an application-computed max+1. Closes §2.6.
10. **PostgreSQL `EXCLUDE` constraint with `btree_gist` is the preferred mechanism** for overlap prevention — **conditional**: feasibility (extension creation permitted) must be verified in the isolated QA Postgres project *before* this design is given final approval, not assumed. If infeasible, the fallback must be proven to provide **equivalent** concurrency protection (not merely "weaker, accepted") — e.g. `SELECT ... FOR UPDATE` row-locking at the enrollment level plus a repeatable concurrency test demonstrating no race under real concurrent load, not just a single-threaded mocked check. See `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.4 and the 10D-1 subphase gate.

## 11. Additional engineering safeguards (confirmed, 2026-11-27 follow-up)

Not business-domain facts — engineering-correctness requirements the business confirmed should hold regardless of implementation details:

11.1 **[CONFIRMED]** Vehicle (truck) replacement history must be preserved — replacing a truck must not overwrite/lose the record of the prior truck used during that enrollment — without this becoming fleet-maintenance tracking (§1.3/§3.2 still stand: no repair/service/depreciation data, just identity-and-suitability snapshots over time).
11.2 **[CONFIRMED]** A compliance item's status must default to "Pending Verification," never "Valid" — nothing is presumed compliant before a human actually checks it.
11.3 **[CONFIRMED]** Document renewal cycles must be tracked so that 90/60/30-day alerts recur correctly for each new cycle (a renewed CDL/medical cert/etc. must not inherit or suppress alert eligibility from its prior cycle, and must not silently fail to alert on its own new expiration).
11.4 **[CONFIRMED]** Assignment lifecycle must include completed and released states, not just Proposed/Accepted/Declined/Cancelled.
11.5 **[CONFIRMED]** Every existing Dispatch Board assignment path (not just new UI built by this phase) must enforce the new canonical eligibility/overlap safeguards — no parallel, unprotected write path may continue to exist once this phase ships.
11.6 **[CONFIRMED]** Optimistic concurrency is required for driver, enrollment, and compliance edits (not just the assignment table's database-level exclusion constraint, which protects a different case).
11.7 **[CONFIRMED]** API responses must use explicit, role-appropriate field allowlists — not one shared DTO with client-side field-hiding.
11.8 **[CONFIRMED]** A rejected (conflicting) assignment attempt must remain auditable even after its own database transaction rolls back — the audit record of the attempt cannot itself live inside the transaction that failed.
11.9 **[CONFIRMED]** Normal enrollment termination must be blocked while the enrollment has unfinished (not completed/released/cancelled/declined) assignments outstanding.
11.10 **[CONFIRMED]** All migration and backfill work must be non-destructive and preserve existing data — recovery/rollback planning must not assume data loss is acceptable.
11.11 **[CONFIRMED]** Streamlit is obsolete and must not be required as a production fallback/rollback target for this or any phase going forward.

## 12. Architecture review pass (2026-11-27, third session — findings D-01 through D-06)

A design review of the resolution pass surfaced six architecture findings before migration drafting could proceed. Full technical treatment (schema, lock ordering, transition matrix) lives in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`; this section records the business-level disposition of each.

12.1 **[CONFIRMED — D-01]** The second discovery session's "every current driver backfills to an Active enrollment" default **contradicted** the original requirement (§2.4) to preserve actual historical/inactive status — a real design bug, not a style preference. Corrected: enrollment *status* (Active/Ended) and day-to-day operational *availability* (Active/Inactive) are now two separate fields. Legacy `drivers.status='Historical'` backfills to an **Ended** enrollment, never Active. Legacy `Inactive` backfills to an Active enrollment with availability=Inactive (still enrolled, not dispatchable). Any current driver record with a null/blank/unrecognized status is **not backfilled automatically** — held for human exception review, no enrollment row created until resolved. No invented dates: `started_at`/`ended_at` populate only from data that already exists (e.g. `hire_date`); unknown stays null, never defaulted to the backfill run date.
12.2 **[CONFIRMED — D-02/D-03]** Concurrency design (lock ordering, transaction boundaries, assignment-lifecycle transition matrix) is a real correctness gap in the prior design, not just added rigor — the prior draft didn't guarantee an eligibility check couldn't go stale between being read and the assignment committing. See the phase plan's full treatment.
12.3 **[CONFIRMED — D-04]** QA rollback (disposable, free to drop) and production rollback (once real records exist, never drop — compatible redeploy, feature flag, forward correction, or verified backup/restore only) are different procedures and must not share a single "drop the new tables" script. Streamlit stays non-required as a fallback, unchanged from §11.11.
12.4 **[CONFIRMED — D-05]** Resolving a driver by name match inside the assignment write path (as the second-session plan proposed) is rejected — ambiguous on a duplicate name, and silently picking the first match is exactly the failure mode to avoid. Resolution moves to `driver_id`/`enrollment_id` at the API/command boundary; name becomes a derived display value, never a lookup key.
12.5 **[CONFIRMED — D-06]** Additional database invariants identified during review (assignment time-range validity, lifecycle-status enum validity, one-Accepted-assignment-per-load, enrollment start/end ordering) are added to the schema; see the phase plan for the constraint-vs-command classification of each.
12.6 **[CONFIRMED]** The permission split (RESOLVED-5) is approved in principle, with the operational/compliance/enrollment boundary restated using the now-separate availability field (12.1), and with an explicit requirement that write-side field allowlists (not just read-side response DTOs) enforce the boundary server-side.
12.7 **[CONFIRMED]** The second session's "default to the whole load-day as the planned window" interim is **rejected as a production mechanism** — CaliTrans explicitly permits multiple nonoverlapping moves per driver per day (§5.2), and an all-day default would make any second same-day assignment always conflict, which is wrong. The explicit planned-window UI input must ship before eligibility/overlap enforcement is activated in production; an all-day default may exist only as a clearly-flagged, non-production QA/test mechanism.
12.8 **[CONFIRMED]** Regulatory items (§3.5, §4.7, §9.7) remain unresolved and `compliance_item_types.is_mandatory_for_dispatch` stays data-driven, defaulting false — restated, no change from the resolution pass.

## 13. 10D-1 preparation pass (2026-11-28, findings E-01 through E-05)

A bounded QA-preparation review of the 10D-1 subphase caught five further corrections before any migration was drafted. Full technical treatment in `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`; `PHASE_10D_1_QA_PREP.md` carries the subphase-specific deliverables (write-path audit, QA isolation assessment, feasibility spike, backfill manifest template, migration spec, concurrency test matrix). Two items raised here are new, unresolved business decisions, not yet defaulted:

13.1 **[RESOLVED — E-04, owner decision 1]** At most one outstanding (`Proposed`/`Accepted`) assignment per load at a time. Approved as final policy, not a pending default.
13.2 **[OPEN — E-05, owner decision 6 reconfirms the deferral]** `INSURANCE` compliance-item ownership (person / vehicle / CaliTrans company policy) remains unclassified and deferred pending business clarification. Not seeded into `compliance_item_types`.
13.3 **[RESOLVED — E-01, owner decision 2]** The second/third driver-assignment write paths (`application/dispatch/commands.py::update_dispatch_assignment`, `apply_legacy_status_update`, both reachable only from Streamlit's Dispatch Board) are to be **retired**, not converged/rebuilt, once dependency verification confirms it's safe (confirmed — neither has a caller outside `pages_app/dispatch_board.py`). Retirement is sequenced after repointing the Dispatch Board's two call sites at `transition_load`, and before `OWNER_OPERATOR_ELIGIBILITY_ENFORCED` is activated. See `PHASE_10D_1_QA_PREP.md` §C.
13.4 **[CONFIRMED — owner decision 5]** Synthetic backfill manifests are sufficient for all 10D-1 through 10D-6 engineering/QA work. The real CaliTrans driver-number/status manifest is required only before any real-data migration (production or a production-derived dataset), not as a blocker for engineering development.
13.5 **[CONFIRMED — owner decision 7]** Dispatch eligibility is re-checked at proposal, acceptance, dispatch release, and reassignment — not only at proposal. See `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.3a.

---

## 1. Fleet and operating model

1.1 **[CONFIRMED]** CaliTrans currently contracts 10 owner-operators; growth target is 25.
1.2 **[CONFIRMED]** One truck per owner-operator — not a many-trucks or many-drivers-per-truck model.
1.3 **[CONFIRMED]** CaliTrans does not own, maintain, or repair trucks. No fleet-maintenance, repair, or depreciation tracking is in scope, ever, for this domain.
1.4 **[CONFIRMED]** Drivers work exclusively for CaliTrans under CaliTrans' own DOT operating authority — owner-operators are not operating under their own separate motor-carrier authority while driving for CaliTrans.
1.5 **[CONFIRMED]** CaliTrans provides the insurance and the Motive (ELD/telematics) subscription/device — not the driver.
1.6 **[OPEN]** Does the existing `carriers` table (schema.sql, referenced by `drivers.carrier_id`, has `mc_number`) represent anything still operationally real under 1.4, or is it a vestige from a prior brokerage/interline model? No code path other than master-data admin screens currently writes or reads it meaningfully for dispatch. Needs a business answer before any schema decision touches it — see §6.
**Resolution [RESOLVED-4]:** retained as-is. No separate carrier record required for CaliTrans owner-operators; `carrier_id` stays nullable/unused for them. Removal/repurposing deferred indefinitely, not decided.

## 2. Driver identity and numbering

2.1 **[CONFIRMED]** Every driver gets a sequential CaliTrans driver number.
2.2 **[CONFIRMED]** Driver numbers are never reused.
2.3 **[CONFIRMED]** If a driver's truck is replaced (same person, new/different truck), the driver keeps their existing driver number.
2.4 **[CONFIRMED]** If a driver leaves and later returns, they receive a **new** driver number (not their old one) — but their historical identity, prior assignments, prior compliance records, and prior financial records must remain intact and traceable, not deleted or orphaned.
2.5 **[DEFAULT]** A single "person" identity record is distinct from the "driver number" record: the person is the durable human identity (name, contact, historical tenure); a driver number is an enrollment/engagement period tied to that person. A returning driver is the same person row, a new driver-number/enrollment row. This is the only way to satisfy 2.2–2.4 simultaneously (number non-reuse + number continuity across truck swaps + historical-record preservation + a genuinely new number on return) without either reusing numbers or losing history. Needs sign-off — see §6, open decision 1.
**Resolution [RESOLVED-1]:** approved, plus: enforce exactly one active enrollment per person (new unique constraint); backfill must preserve each existing driver's *actual* real-world business driver number (collected from the business, not invented from row-id order); assignments reference the specific enrollment, not just the person.
2.6 **[OPEN]** Numbering scheme format — plain sequential integer (1, 2, 3, ...) vs. a prefixed/padded scheme (e.g. `CT-0001`)? No format was specified.
**Resolution [RESOLVED-9]:** plain sequential integer, database-generated via a dedicated sequence, never reused.

## 3. Vehicle (truck) tracking

3.1 **[CONFIRMED]** Track vehicle identity, registration, inspection, and suitability for dispatch.
3.2 **[CONFIRMED]** No fleet maintenance, repair, depreciation, or owned-asset management — explicitly out of scope, permanently (not just deferred).
3.3 **[DEFAULT]** "Suitability for dispatch" is implemented as a derived eligibility check (valid registration, valid/current inspection, matches whatever container-weight/equipment constraints a load needs) rather than a separate manually-set flag — consistent with 3.2's instruction not to build maintenance-style asset management. Needs sign-off.
3.4 **[OPEN]** Exact fields required for "registration" and "inspection" records — registration expiration date and inspection date/result are the minimum implied; whether CaliTrans wants to store inspection documents (photos/PDFs) or just dates/pass-fail is unspecified.
3.5 **[REG-VERIFY]** Federal annual DOT inspection cadence/requirements for a non-owned, driver-provided truck operating under a motor carrier's authority — confirm what CaliTrans is actually required to track/retain versus what the owner-operator is personally responsible for, before building an "inspection compliance" rule that assumes a cadence not actually confirmed here.

## 4. Driver compliance tracking

4.1 **[CONFIRMED]** Track CDL, TWIC, medical certification, insurance, and inspection, plus "applicable compliance requirements" (not fully enumerated in discovery).
4.2 **[CONFIRMED]** Expiration alerts at 90/60/30 days before expiry, for each tracked compliance item that has an expiration date.
4.3 **[CONFIRMED]** Dispatch eligibility restrictions must be enforced based on compliance status — an ineligible driver must not be dispatchable.
4.4 **[OPEN]** Exact enumeration of "applicable compliance requirements" beyond CDL/TWIC/medical/insurance/inspection — e.g. drug & alcohol testing/clearinghouse status, hazmat endorsement (if ever applicable), state-specific permits. The business said "applicable" without a final list.
4.5 **[OPEN]** Alert delivery channel and recipient — dispatcher only, driver too (bilingual, per §8), both, and via what channel (in-app, email, SMS — SMS is Phase 12, not yet built).
4.6 **[DEFAULT]** "Enforce applicable dispatch eligibility restrictions" (4.3) is implemented as a hard block at the assignment command boundary (an expired/missing required compliance item blocks `create_assignment`/accept, not just a UI warning) — mirrors the existing "authorization at the application command boundary" rule already in `CLAUDE.md`. A *non-blocking* warning model (like the existing Phase 10D plan's driver-deactivation warning) is the alternative; needs explicit sign-off since getting this wrong either over-blocks dispatch or lets a non-compliant driver run. See §6, open decision 2.
**Resolution [RESOLVED-2]:** hard block confirmed for missing/unverified/expired **mandatory** items. Compliance items default to "Pending Verification," never "Valid" (§11.2) — nothing is presumed compliant. Which item types count as mandatory is itself data-driven and stays subject to §4.7/§3.5's regulatory verification before being flagged mandatory in production.
4.7 **[REG-VERIFY]** Which of CDL/medical-cert/insurance/inspection are legally mandatory to verify before *every* dispatch versus just mandatory to hold on file — confirm against FMCSA driver-qualification-file requirements rather than assuming "track it" implies "block on it" for every item equally.

## 5. Assignments and dispatch eligibility

5.1 **[CONFIRMED]** Drivers can accept or decline an assignment.
5.2 **[CONFIRMED]** Multiple nonoverlapping assignments — same day or future-dated — are permitted for one driver.
5.3 **[CONFIRMED]** Conflicting (overlapping) assignments must be rejected and logged, not silently allowed or silently dropped.
5.4 **[OPEN]** What defines "overlap" for a load that doesn't currently carry a defined time window (today's `loads` table has date fields — `load_date`, `delivery_need_date`, `lfd` — but no start/end time pair representing "driver is committed from X to Y"). This needs a business definition (e.g. pickup-appointment-time to estimated-delivery-time, or a cruder same-day/different-day rule) before "overlap" can be computed at all.
**Resolution [RESOLVED-3]:** assignment-level planned start/end windows, set at assignment time, used for overlap detection initially. Kept distinct from the customer's actual appointment time and from actual execution (pickup/delivery) timestamps — three separate concepts, not one field reused three ways. Still open: today's one-click Dispatch Board assign-driver dialog has no time-window input at all — see `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` §2.4 for the interim default-window approach pending a UI addition.
5.5 **[DEFAULT]** "Rejected and logged" means the conflicting assignment attempt is refused at the command boundary (not created) and a record of the attempt (who, when, which two assignments conflicted) is persisted for dispatcher visibility/audit — not merely a transient UI error. Needs sign-off.
**Resolution:** confirmed, with an explicit correctness requirement added (§11.8): the audit record must survive even though the conflicting insert's own transaction rolls back — it cannot be written inside that same transaction.
5.6 **[OPEN]** Decline workflow details — can a driver decline after initially accepting, is a reason required/captured, does declining re-open the load for reassignment automatically or require dispatcher action?

## 6. Motive (ELD/telematics)

6.1 **[CONFIRMED]** Motive supplies location, observed driving activity, and Hours-of-Service (HOS) data. CaliTrans does not build its own GPS/HOS tracking.
6.2 **[CONFIRMED]** The TMS's job regarding Motive is enrollment, compliance, assignments, and operational eligibility — i.e., the TMS is the system of record for "is this driver allowed to be dispatched," consuming Motive data as one input, not reimplementing Motive's own tracking.
6.3 **[OPEN]** Integration direction and mechanism — API pull, webhook push, or manual/periodic export — not specified; this is Phase 11 scope (`ROADMAP.md`) and remains a later-phase decision, not something this requirements pass resolves.
6.4 **[DEFAULT]** HOS/location data from Motive informs dispatch eligibility (e.g., a driver near HOS limit shows as a soft warning) rather than being a hard automated dispatch block in the first cut — hard-blocking on a third-party data feed before that feed's reliability is proven in production is higher-risk than warning-and-let-dispatcher-decide. Needs sign-off when Phase 11 is actually planned; recorded here only so Phase 10D's eligibility model doesn't foreclose it.

## 7. Chassis and containers

7.1 **[CONFIRMED]** CaliTrans rents chassis (does not own them).
7.2 **[CONFIRMED]** Track chassis/container movements, return deadlines, and related charges.
7.3 **[CONFIRMED]** "Dry-run prevention and validated dispatch information" are critical priorities — i.e., preventing a driver from being dispatched to a load/location without current, validated chassis/container/appointment data.
7.4 **[OPEN]** Today chassis is a free-text field on individual `loads` rows only (per `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md`'s existing audit) — no chassis master data, no return-deadline tracking, no chassis-rental-charge tracking exists anywhere in the codebase today. This is a materially larger scope item than originally framed in Phase 10D and needs its own schema/workflow design, not a bolt-on to driver/truck records.
7.5 **[DEFAULT]** Chassis/container tracking is modeled as its own domain (`application/chassis/` or similar), referencing `loads` by booking/container number, rather than being folded into driver or vehicle records — chassis are rented per-move, not owned by or permanently tied to a specific driver/truck. Needs sign-off.
**Resolution [RESOLVED-7]:** confirmed as its own phase — **Phase 10G** (sibling to 10A-10F, renamed from the earlier "10D.2" placeholder to avoid colliding with Phase 10D's own 10D-0..10D-6 subphase numbers). The schema/workflow design itself (7.4/7.5's "how") is that phase's own work, not decided here — only the "is it a separate phase" sequencing question is resolved.

## 8. Driver communication

8.1 **[CONFIRMED]** Drivers primarily speak Spanish, with some English.
8.2 **[CONFIRMED]** Bilingual (English/Spanish) communication must be supported — matches existing `CLAUDE.md` business context ("system supports English and Spanish customer communication") now extended explicitly to driver-facing communication, not just customer-facing.
8.3 **[CONFIRMED]** Secure driver links are required (for assignment accept/decline, document submission, etc.) — implies tokenized/signed one-time or time-boxed links, not a full driver login portal, unless 8.4 is answered otherwise.
8.4 **[OPEN]** Whether drivers get actual authenticated accounts (username/password or SSO) versus only secure one-off links per interaction. Materially different build — an account model needs the existing `application/auth/` role system extended with a driver role; a link-only model doesn't.
**Resolution [RESOLVED-6]:** secure links preferred over mandatory accounts — confirmed, not just defaulted. The external (driver-initiated) half of this — the link flow itself, accept/decline via link, POD/BOL submission — is built in **Phase 12**, not Phase 10D. Phase 10D ships only the dispatcher-facing half (create assignments; record a driver's phone/in-person response) and a data model the link flow attaches to later.
8.5 **[CONFIRMED]** Digital BOL/POD submission by drivers must be supported.

## 9. Settlements and payment

9.1 **[CONFIRMED]** Weekly settlements, flat-rate structure.
9.2 **[CONFIRMED]** Rate varies by customer and by negotiated load rate — not a single flat rate across all work.
9.3 **[CONFIRMED]** Signed delivery documentation (POD) is required before payment is released for a load.
9.4 **[CONFIRMED]** Support approved deductions (amounts subtracted from a settlement — e.g. advances, chargebacks; exact categories not enumerated).
9.5 **[CONFIRMED]** Eventual QuickBooks integration is expected — not required now, but settlement records must be structured so that integration is plausible later (e.g. exportable, not trapped in free text).
9.6 **[OPEN]** Deduction categories/types, approval workflow (who approves a deduction before it's applied), and whether settlements are calculated automatically from completed+POD-confirmed loads or remain a manual dispatcher/accounting process assisted by the TMS.
9.7 **[REG-VERIFY]** Owner-operator settlement structures intersect with federal independent-contractor-classification rules (especially given 1.4's "exclusive, under CaliTrans authority" arrangement, which is itself a classification-relevant fact). This is a legal/compliance question outside this document's scope to resolve, flagged so it isn't silently assumed resolved by building a settlement feature.

## 10. AI assistance

10.1 **[CONFIRMED]** AI assistance for this domain (owner-operator management/compliance) is a later phase — not part of the current build.
10.2 This is consistent with existing `CLAUDE.md` `#AI Rules` (AI may suggest, draft, classify; may not create/change operational or financial records without confirmation) — no new AI rule is introduced by this document; the owner-operator domain simply isn't AI-assisted yet.

---

## Summary: status after the resolution pass

All five previously load-bearing decisions are now resolved (see "Resolution pass" near the top of this document, decisions 1/2/3/7/6 respectively). What remains genuinely open or regulatory-only:

- **Still `[OPEN]` (business/product decisions, not yet made):** 2.6 is resolved; §3.4 (registration/inspection field completeness, document storage), §4.4 (full compliance-item enumeration), §4.5 (alert delivery channel/recipient), §5.6 (decline-workflow details), §6.3 (Motive mechanism), §9.6 (deduction categories/settlement automation), and the new implementation question raised by RESOLVED-3 (how today's time-window-less assign-driver dialog gets a planned window before the UI itself is rebuilt — see the phase plan).
- **Still `[REG-VERIFY]` (regulatory/legal, outside this document's authority):** §3.5, §4.7, §9.7, and — new — which compliance item types are actually mandatory-to-block-on under RESOLVED-2 (not yet enumerated; must be verified before any item is flagged mandatory in production).
- **Still deferred to a later phase by design, not unresolved:** §6.4 (Motive HOS as hard-block vs. warning — Phase 11), the chassis/container schema itself (Phase 10G, RESOLVED-7), the secure-link mechanics (Phase 12, RESOLVED-6).

See `PHASE_10D_DRIVER_EQUIPMENT_PLAN.md` for how each resolution is reflected in the schema, permission matrix, and subphase sequencing.
