# EI-EVAL-01A synthetic baseline

**Synthetic performance, not operational accuracy.** Every number below is measured on invented messages written to the labelling guide. It shows how the current rules behave on those messages, not how they perform on Calitrans email.

| Field | Value |
| --- | --- |
| Results generated at | `321b954388b62ecdbdd4aafd14597f74a8fd189a` |
| Dataset | inbox_synthetic_v1 v1.0.0, 71 items, SHA-256 `e37e8d273c2a5e29318bd485bc08b2af59dea14f20e3891e031288e013d38cfa` |
| Taxonomy | v1.0.0, SHA-256 `51bc921ddd2f61bbb09ea9012c871e2c9d5d4fe005338f1a350fad352c173ce8` |
| Pipeline | `services.operations_inbox_service._prepare_operations_email_records`, offline |
| Blocked access attempts | database 108, network 0 |

## Headline results

| Measure | Result |
| --- | --- |
| Intent accuracy | 39.4% (71 items) |
| Intent macro F1 | 0.345 over 19 intents |
| Routing accuracy (department) | 60.6% |
| Critical recall / precision | 25.0% of 8 / 50.0% of 4 flagged |
| Escalation recall | 0.0% of 15 (no escalation signal in the pipeline) |
| Ambiguous items routed to review | 0 of 4 |
| False-archive rate | 0.0% (0 of 65 messages needing action) |
| Language detection accuracy | 73.2% |
| Multiple-intent items: primary correct | 50.0% of 6; secondary intents detected 0 of 6 |

## By language

| Language | Items | Intent accuracy | Intent macro F1 | Routing accuracy | Critical recall |
| --- | --- | --- | --- | --- | --- |
| en | 26 | 50.0% | 0.377 | 69.2% | 25.0% |
| es | 23 | 26.1% | 0.142 | 52.2% | 33.3% |
| mixed | 22 | 40.9% | 0.378 | 59.1% | 0.0% |

## Per intent

Intents marked *new* have no equivalent in the current pipeline, so their recall is 0 by construction.

| Intent | Support | Predicted | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- |
| `new_booking` | 5 | 18 | 0.278 | 1.000 | 0.435 |
| `booking_update` | 3 | 7 | 0.143 | 0.333 | 0.200 |
| `appointment_change` | 4 | 3 | 0.667 | 0.500 | 0.571 |
| `cancellation` | 4 | 2 | 1.000 | 0.500 | 0.667 |
| `status_request` *new* | 6 | 0 | 0.000 | 0.000 | 0.000 |
| `document_request` | 3 | 0 | 0.000 | 0.000 | 0.000 |
| `driver_issue` | 4 | 5 | 0.200 | 0.250 | 0.222 |
| `port_issue` | 3 | 1 | 1.000 | 0.333 | 0.500 |
| `missing_information` | 3 | 0 | 0.000 | 0.000 | 0.000 |
| `quote_request` | 3 | 3 | 1.000 | 1.000 | 1.000 |
| `service_inquiry` *new* | 3 | 0 | 0.000 | 0.000 | 0.000 |
| `invoice` | 5 | 4 | 0.500 | 0.400 | 0.444 |
| `payment_inquiry` *new* | 3 | 0 | 0.000 | 0.000 | 0.000 |
| `billing_dispute` *new* | 4 | 0 | 0.000 | 0.000 | 0.000 |
| `complaint` *new* | 3 | 0 | 0.000 | 0.000 | 0.000 |
| `business_correspondence` | 3 | 2 | 1.000 | 0.667 | 0.800 |
| `general_request` | 6 | 23 | 0.261 | 1.000 | 0.414 |
| `no_action` | 3 | 1 | 1.000 | 0.333 | 0.500 |
| `spam` | 3 | 2 | 1.000 | 0.667 | 0.800 |

## Per department

| Department | Support | Predicted | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- |
| Dispatch | 32 | 39 | 0.795 | 0.969 | 0.873 |
| Customer Service | 6 | 23 | 0.130 | 0.500 | 0.207 |
| Accounting | 11 | 4 | 1.000 | 0.364 | 0.533 |
| Sales | 6 | 0 | 0.000 | 0.000 | 0.000 |
| Management | 6 | 2 | 1.000 | 0.333 | 0.500 |
| Archive | 6 | 3 | 1.000 | 0.500 | 0.667 |
| Human Review | 4 | 0 | 0.000 | 0.000 | 0.000 |

## Intent confusion matrix

Rows are labelled intents; each cell lists what the pipeline predicted and how often. The full matrix is in `results.json`.

| Labelled intent | Predicted (count) |
| --- | --- |
| `appointment_change` | **appointment_change** (2), booking_update (1), new_booking (1) |
| `billing_dispute` | driver_issue (1), general_request (2), invoice (1) |
| `booking_update` | **booking_update** (1), new_booking (2) |
| `business_correspondence` | **business_correspondence** (2), general_request (1) |
| `cancellation` | **cancellation** (2), new_booking (2) |
| `complaint` | driver_issue (1), general_request (2) |
| `document_request` | general_request (1), new_booking (2) |
| `driver_issue` | appointment_change (1), **driver_issue** (1), new_booking (2) |
| `general_request` | **general_request** (6) |
| `invoice` | general_request (3), **invoice** (2) |
| `missing_information` | booking_update (2), new_booking (1) |
| `new_booking` | **new_booking** (5) |
| `no_action` | general_request (2), **no_action** (1) |
| `payment_inquiry` | general_request (2), invoice (1) |
| `port_issue` | booking_update (1), new_booking (1), **port_issue** (1) |
| `quote_request` | **quote_request** (3) |
| `service_inquiry` | general_request (3) |
| `spam` | general_request (1), **spam** (2) |
| `status_request` | booking_update (2), driver_issue (2), new_booking (2) |

## Department confusion matrix

| Labelled department | Predicted (count) |
| --- | --- |
| Accounting | **Accounting** (4), Customer Service (6), Dispatch (1) |
| Archive | **Archive** (3), Customer Service (3) |
| Customer Service | **Customer Service** (3), Dispatch (3) |
| Dispatch | Customer Service (1), **Dispatch** (31) |
| Human Review | Customer Service (4) |
| Management | Customer Service (3), Dispatch (1), **Management** (2) |
| Sales | Customer Service (3), Dispatch (3) |

## Limits of this baseline

- **Existing-load messages called New Booking.** 13 of 30 messages about an existing load were classified as New Booking. Offline, no load can be matched, but this report does not establish why each message was misclassified. Observed errors, controlled-probe evidence and unresolved causes are in `docs/email_intelligence/analysis/inbox_synthetic_v1.md`.
- **New intents.** 5 intents have no pipeline equivalent; their recall is 0 by construction.
- **Synthetic labels.** One labeller wrote and labelled every message; an owner or independent spot-check is pending.

## Conventions

- Synthetic data only: these numbers describe the pipeline on invented messages written to the labelling guide. They are not operational accuracy on real email.
- Intent: the pipeline's final request type for the first record of the message, mapped to taxonomy v1 through each intent's pipeline_type. Billing maps to invoice.
- Department: the pipeline's department_lane mapped through pipeline_department_map. Human Review means the message is routed to review.
- Critical: the priority label the inbox computes for a row (operations_priority_label_for_row) equals Critical.
- Escalation and secondary intents: the current pipeline has no such outputs, so they are predicted as absent.
- Precision of a label that was never predicted is 0. Macro F1 averages labels with gold support. Unmapped predictions count as errors.
- Offline: no attachments; every network and database connection is blocked, so load and customer lookups report unavailable.
