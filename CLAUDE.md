# CaliTrans TMS — Claude Code Project Instructions

## Mission

Maintain, review, refactor, and improve the existing CaliTrans TMS application.

Do not rewrite the application from scratch.

Preserve working behavior, database compatibility, email workflows, dispatcher workflows, and Streamlit Cloud deployment unless a change is clearly justified.

Reuse existing services, repositories, UI components, parsers, and AI agents whenever practical.

Make changes in small, testable batches.

---

## Active Repository

Only modify this repository:

`C:\GitHub\calitrans_tms_postgres_upgrade_clean`

Do not modify or copy code from the obsolete repository unless specifically instructed:

`C:\Users\vreza\OneDrive\Documents\GitHub\calitrans_tms_postgres_upgrade`

Before editing code, confirm:

```powershell
git rev-parse --show-toplevel
git branch --show-current
git status --short
git log --oneline -10
```

#Business Context

CaliTrans is a small drayage and transportation company: 10-20 drivers, one dispatcher, one manager, one accounting representative.

The TMS supports: import/export/local-import/local-export container moves, warehouse-to-warehouse transportation, new bookings and booking updates, terminal/gate changes, appointment and PIN requests, driver and delivery status updates, POD and document requests, billing readiness, and customer email communication.

Favor reliability, maintainability, clear workflows, and low operating cost over unnecessary enterprise complexity. The system supports English and Spanish customer communication.

#Current Technology

Do not force a FastAPI or background-worker migration during routine cleanup.

FastAPI and background workers may be recommended as later phases.

#Architecture Rules

Use these responsibilities:

app.py — application entry point and routing
pages_app/ — page orchestration and Streamlit page logic
ui_components/ — reusable Streamlit interface sections
services/ — business workflows and domain logic
application/ — framework-neutral query/command services shared by Streamlit and FastAPI (no streamlit import; see docs/architecture/BACKEND_BOUNDARY_PHASE_1.md)
api/ — FastAPI routers/schemas calling application/, versioned under /api/v1
repositories/ — database queries and persistence
database/ — database configuration, migrations, and compatibility wrappers
models/ — typed domain models when introduced
tests/ — automated regression tests

Rules:

Do not add raw SQL to Streamlit page files.
Do not add Streamlit calls to service or repository modules.
Do not create duplicate helpers without first finding the existing implementation.
Do not create compatibility aliases without documenting why they are required.
Use one canonical classification pipeline.
Use one canonical business-conversation-key function.
Use one canonical pending-order-draft merge function.
Use one canonical work-item completion workflow.
Use one canonical multi-container child-load creation workflow.

State-changing TMS operations must enforce authorization at the application command boundary (application/), not solely through frontend or API route checks.

Do not split files only to reduce line count. Split by responsibility and data flow.

Operations Inbox-specific rules (purpose/workflow, classification precedence, multi-container booking, parsing rules, pending draft rules, conversation/work-item rules, email action center, email sync rules, required reading) live in `.claude/rules/operations-inbox.md` and load automatically when working in that area.

#AI Rules

AI may:

Suggest classification
Suggest next action
Draft customer replies
Support English and Spanish
Learn from dispatcher corrections

AI may not:

Send email without confirmation
Create loads without confirmation
Change operational records without confirmation
Change financial records without confirmation
Replace deterministic parsing for stable customer formats
Merge, deploy, change production databases, or integrate with production systems without explicit user authorization
#Code Review and Dead-Code Rules

Do not remove code merely because it appears unused.

Before deleting code:

Search imports.
Search direct call sites.
Search aliases.
Search dynamic access such as getattr.
Search Streamlit callback keys.
Check routers and deployment entry points.
Check tests.
Check configuration-driven references.

Classify candidates as:

Confirmed dead
Duplicate
Deprecated but referenced
Compatibility shim
Debug-only
Production-required
Uncertain

Delete only confirmed dead or safely consolidated duplicate code.

Pay special attention to:

Root db_client.py
database/db_client.py
Compatibility aliases
Old backup modules
Debug panels
Unused migrations

Operations Inbox-specific dead-code sensitivity (pages_app/operations_inbox.py, services/operations_inbox_service.py, email-sync/parser/attachment/pending-draft/conversation-history/load-matching code) lives in `.claude/rules/operations-inbox.md`.
#Database Safety

Never run destructive database changes without first providing:

Purpose
Migration SQL
Database impact
Existing-data impact
Rollback SQL
Files affected
Test plan

Do not place migration fragments inside page files.

Do not automatically treat ocean rate-sheet charges as CaliTrans customer trucking rates.

Migration versioning/idempotency requirements and worker/script/integration-test specifics live in `.claude/rules/database-safety.md` and load automatically when working in those paths.

#Secrets and Files

Never commit:

.env
.streamlit/secrets.toml
CLAUDE.local.md
.venv/
API keys
Passwords
Database URLs
Customer email attachments
Customer PDF documents
storage/
backups/
__pycache__/
*.pyc
#Required Development Workflow

Before broad changes:

Confirm the repository.
Inspect the current implementation.
Run compile and available tests.
Report findings.
Present a phased plan.
Ask for approval before risky or schema-changing work.
Implement small batches.
Test after each batch.
Commit one concern per commit.

Do not begin with a large rewrite.

Standard Commands
python -m compileall app.py pages_app services ui_components repositories database utils ai_agents ai_core
pytest -q
python -m streamlit run app.py

#Persistent Engineering Context

Before implementing any approved phase or remediation, record its scope, finding IDs, acceptance criteria, baseline HEAD, and restrictions in the authoritative phase document (e.g. the relevant `docs/architecture/PHASE_*_QA_PREP.md` or equivalent). Conversation history is not the authoritative source of engineering requirements — it can be summarized or lost; the phase document cannot.

#Session Handoff

Maintain `docs/architecture/SESSION_HANDOFF.md` as a concise rolling document containing:

Current branch and exact HEAD.
Active phase and task.
Authoritative documentation references.
Completed and outstanding findings.
Uncommitted changes.
Latest test results and unresolved failures.
Next executable action.
Scope and safety restrictions.

Update it after material milestones, before context compaction, when remaining context falls below 30%, and before ending an incomplete session.

Replace obsolete information rather than accumulating transcripts — this is a current-state document, not a session log.

#Session Resumption

Read `SESSION_HANDOFF.md` and its referenced requirements first. Verify HEAD and working-tree status. Resume unfinished work without duplicating completed implementation. Reconcile discrepancies before editing. Never fabricate missing acceptance evidence.

#Development Efficiency

Load only relevant technology rules where configuration permits.
Reference existing Markdown requirements instead of reproducing long prompts.
Keep implementation and independent reviews bounded.
Do not reopen certified architecture without demonstrated regression.
Prefer concise, evidence-based reports.
Context exhaustion does not waive acceptance requirements.

#Verification

Distinguish local implementation PASS, independent acceptance PASS, and production release approval — these are different claims and must not be conflated. Report first-attempt passes, retries, failures, skips, and limitations accurately. Never weaken assertions or bypass safety guards.

#First Audit Response

Before broad code changes, provide:

Current repository root and branch
Git status
Compile result
Test result
Top 10 critical findings
Confirmed duplicate and dead-code candidates
Current Operations Inbox data flow
Database and migration risks
Proposed refactor sequence
Changes requiring approval

Wait for approval before broad refactoring or destructive database work.