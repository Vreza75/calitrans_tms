# Operations Inbox taxonomy v1

Status: **approved**, version 1.0.0. The owner (Vreza75) approved it on 2026-12-15 in the EI-EVAL-01A task conversation, choosing every recommended option: "Approve as drafted"; quote requests and service inquiries to Sales; billing split into three; status requests to Dispatch. Requirements reference: the accepted EI-GAP-01 assessment, sections 3 and 8.

The machine-readable taxonomy is [`evaluation/taxonomy/inbox_v1.json`](../../evaluation/taxonomy/inbox_v1.json). That file is canonical for identifiers; this page explains them. Change both together.

Each message gets **one primary intent** for its current text, not quoted history. The primary intent sets the **expected department**. Five attributes describe the rest. The taxonomy describes the business. It does not describe what today's classifier can produce: five intents have no equivalent in the current pipeline (`status_request`, `service_inquiry`, `payment_inquiry`, `billing_dispute`, `complaint`) and are expected to show zero recall in the first baseline.

## Intents

| Intent ID | Meaning | Department | Current pipeline type |
| --- | --- | --- | --- |
| `new_booking` | A new order, booking or container move to set up | Dispatch | New Booking |
| `booking_update` | Changed or added details for an existing booking or load (dates, address, references) | Dispatch | Booking Update |
| `appointment_change` | A pickup or delivery appointment, gate or terminal change for an existing load | Dispatch | Appointment Update |
| `cancellation` | Cancel a booking, container or appointment | Dispatch | Cancellation |
| `status_request` | Where a driver, container or delivery is; ETA questions | Dispatch | **new** |
| `document_request` | Send a POD, BOL, interchange or other load document | Dispatch | POD Request |
| `driver_issue` | Driver or truck problem: breakdown, no-show, late driver, accident | Dispatch | Driver Issue |
| `port_issue` | Port or terminal problem: holds, closures, rejected gate transaction | Dispatch | Port Issue |
| `missing_information` | Calitrans or the customer needs information to proceed | Customer Service | Missing Information |
| `quote_request` | Price for a lane or service | Sales | Quote Request |
| `service_inquiry` | Whether or how Calitrans can provide a service, with no specific lane priced | Sales | **new** |
| `invoice` | Send, correct or explain an invoice | Accounting | Billing |
| `payment_inquiry` | Payment status, remittance, payment terms | Accounting | **new** (today: Billing) |
| `billing_dispute` | Disagreement with a charge or invoice amount | Accounting | **new** (today: Billing) |
| `complaint` | Dissatisfaction with Calitrans service or staff | Management | **new** |
| `business_correspondence` | Vendors, insurance, legal, HR and other non-shipment business | Management | Business Communication |
| `general_request` | A customer request that fits no other intent | Customer Service | Customer Request |
| `no_action` | Notifications, auto-replies, thank-you notes, FYI copies | Archive | No Action / FYI |
| `spam` | Marketing, solicitations, phishing | Archive | Spam/Marketing |

## Attributes

| Attribute | Values | Rule |
| --- | --- | --- |
| `language` | `en`, `es`, `mixed` | Language of the current message. `mixed` means both languages appear in the current message. A quoted reply in another language does not make it mixed. |
| `critical` | true or false | Same-business-day risk: last free day today, driver waiting or stuck, gate closed, truck down with a load, cutoff or appointment today, or a customer threatening to stop using Calitrans. |
| `escalate` | true or false | Management (Margie) must see it: every complaint, every billing dispute, legal or insurance threats, and critical exceptions that put service or charges at risk. |
| `needs_review` | true or false | One primary intent or department cannot be decided from the message alone. The expected department is then **Human Review**. |
| `secondary_intents` | intent IDs | Other intents in the same current message, in order of appearance |

Escalation is an attribute, not a department: a complaint goes to Management, and an escalated driver issue still goes to Dispatch, with Margie made aware.

## Mapping for evaluation

- The current pipeline's request type maps to an intent through the "Current pipeline type" column. *Billing* maps to `invoice`. The placeholder type *Other* (an unclassified item) maps to no intent, so a prediction of it counts as an error.
- Pipeline departments map one-to-one; *Archive / FYI* and *Spam* both map to **Archive**.
- Each intent's `beie_intent` in the JSON file is its BEIE ADR-017 general intent (BEIE draft PR #22). This keeps labels compatible with BEIE without any integration.

## Owner decisions (2026-12-15)

| Decision | Choice |
| --- | --- |
| Intents and attributes | Approved as drafted |
| Quote requests and service inquiries | Sales |
| Billing | Split into `invoice`, `payment_inquiry` and `billing_dispute` |
| Status requests | Dispatch |

A later change to this taxonomy is a new version (1.1.0 or 2.0.0) with its own approval. Datasets record the taxonomy version they were labelled against.
