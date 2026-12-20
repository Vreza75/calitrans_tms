# TMS-ARCH-03 accepted direction

**Status: accepted by the owner on 2026-12-19** (with the DOC-ACCESS-01 instruction, base `9576012`). The TMS-ARCH-03 assessment was delivered in conversation; this file records the decisions the owner accepted and the roadmap reconciled against them. Each initiative below still needs its own approval.

## Decisions

| Area | Decision |
| --- | --- |
| User interface | Next.js (`web/`) is the only future user interface. |
| Streamlit | Retired completely once the web client reaches operational parity. No new Streamlit functionality is added. |
| Accounting | QuickBooks replaces ProfitTools. |
| Email intelligence | BEIE owns it, as recorded in [BEIE_INTEGRATION.md](BEIE_INTEGRATION.md). |
| Operational authority | TMS keeps operational authority and manual workflows that work without BEIE. |

## Consequences

- A Streamlit page is removed only after its web equivalent shows permission, transaction and event parity, has browser tests for the critical path, and has run through one stable release. Admin and diagnostics tools count as workflows, so they need web equivalents too.
- The ProfitTools export stays in service until a QuickBooks replacement is accepted. Existing ProfitTools references (for example in [AUTHENTICATION.md](../AUTHENTICATION.md) and [SYSTEM_INVENTORY.md](../SYSTEM_INVENTORY.md)) describe current behaviour, not the target.
- Every TMS operational action stays possible by hand. BEIE output is input to TMS decisions and never a requirement for them.
- Official load documents and Inbox email evidence keep separate authorization boundaries. Load documents are read through `GET /api/v1/loads/{id}/documents/{id}/content` (`LOAD_VIEW` plus document ownership). Inbox evidence is read through `GET /api/v1/attachments/{ref}/content` (work-item scoped).

## Reconciled roadmap

This replaces the order in [PRODUCTION_READINESS_GAPS.md](../PRODUCTION_READINESS_GAPS.md) "Web migration". Each row is one initiative, and the last column shows which existing item it absorbs, so none is tracked twice. Only DOC-ACCESS-01 is authorized.

| Order | Initiative | Scope | Replaces or absorbs |
| --- | --- | --- | --- |
| 1 | DOC-ACCESS-01 | Web preview and download of official load documents | Web migration item 4 (documents half) |
| 2 | D1 legacy email attachment durability | Durable storage for legacy TMS email attachments, separate from load documents | Reliability item 4 (attachment half) |
| 3 | BEIE-INTAKE-01 | TMS consumes BEIE contract v1 events and evidence | BEIE_INTEGRATION.md "Not yet built" |
| 4 | CORRECTION-FEEDBACK-01 | Dispatcher corrections returned to BEIE as learning input | Same |
| 5 | COMMS-01 | Web customer communications (English and Spanish) | Web migration item 4 (communications half) |
| 6 | BILLING-01 | A. Internal web billing workspace and approval. B. QuickBooks handoff and invoice confirmation. C. Direct integration and payment reconciliation. Retire the ProfitTools export after cutover and reconciliation. | Web migration item 5 (Billing/ProfitTools) |
| 7 | DISPATCH-ADMIN-01 | Web master data, admin and diagnostics, including failed-job and outbox recovery | Web migration item 6; Reliability item 3 |
| 8 | PORT-01 | Port Houston beyond read-only lookups | Integration readiness: Port Houston |
| 9 | MOTIVE-01 | Motive driver and vehicle integration (currently a stub) | Integration readiness: Motive |
| 10 | WEB-RETIRE | Remove Streamlit page by page after parity, then the Streamlit runtime | Web migration items 1 and 6 (fallback wording) |

BILLING-01 A can proceed independently of BEIE intake and QuickBooks access. TMS owns operational billing preparation and approval. QuickBooks owns invoices, payments, accounts receivable, and financial records.

**Progress.**
- DOC-ACCESS-01 is merged (PR #38).
- EI-1A-WEB-01, the Web customer confirmation, is in review as a draft PR. It finishes an existing EI-1A item from [PHASE_EI_PLAN.md](PHASE_EI_PLAN.md) and is not a new initiative. It moves another Streamlit-free operator workflow to the web, part of WEB-RETIRE parity; Streamlit never had a confirmation screen.

Not sequenced, awaiting a decision: WORKER-JOB-HANG-DIAG. Since PR #35, scheduled job 132 reaches the 120 s timeout on every run.
