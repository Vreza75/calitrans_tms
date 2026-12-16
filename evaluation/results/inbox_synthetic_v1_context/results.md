# EI-EVAL-01B context-aware evaluation

**Synthetic data; observations only.** The same 71 messages, labels and unmodified pipeline under three conditions: no context (offline), a controlled correct load match, and a seeded disposable PostgreSQL database. Causal hypotheses are in the analysis document, not here.

| Field | Value |
| --- | --- |
| Results generated at | `9cba6076165a470381185d91154c7e36b7266af5` |
| Dataset | inbox_synthetic_v1 v1.0.0, SHA-256 `e37e8d273c2a5e29318bd485bc08b2af59dea14f20e3891e031288e013d38cfa` |
| Taxonomy | v1.0.0, SHA-256 `51bc921ddd2f61bbb09ea9012c871e2c9d5d4fe005338f1a350fad352c173ce8` |
| Seed context | inbox_synthetic_v1_context v1.0.0, SHA-256 `078f1e69fcfc8e5658bfd6b6520fcaf0f75a9d48ca1bd1bca6d5b2e25d89860c` |
| EI-EVAL-01A baseline | `evaluation/results/inbox_synthetic_v1/results.json` (SHA-256 `93db6f982381567b76a786d4fa48a012907953dc0158d0887a0ac8ae330b5ddc`); offline condition reproduces it: yes |
| Database | PostgreSQL 16 (where these results were generated), disposable; 355 message runs; mutations detected 0; read-only rejections 0; target fresh before migrations: yes; read-only setting reset: yes; teardown: certified runner (scripts/certify_partitioned.py) |

## Three conditions

| Measure | offline | controlled | database:unique |
| --- | --- | --- | --- |
| Intent accuracy | 39.4% | 42.2% | 40.8% |
| Intent macro F1 | 0.345 | 0.362 | 0.354 |
| Department routing accuracy | 60.6% | 60.6% | 60.6% |
| Incorrect New Booking (all) | 13 | 8 | 11 |
| Incorrect New Booking (messages referring to a load) | 13 of 33 | 8 of 33 | 11 of 33 |
| Load links: correct / all links | 0 / 0 | 0 / 0 | 17 / 17 |
| Load-link precision | 0.0% | 0.0% | 100.0% |
| Load-link recall | 0.0% | 0.0% | 51.5% |
| Links needing customer confirmation | 0 | 0 | 17 |
| Authorized links | 0 | 0 | 0 |
| Verified customer identification precision / recall | 0.0% / 0.0% | 0.0% / 0.0% | 0.0% / 0.0% |
| Weak (sender-derived) customer candidates | 70 | 70 | 70 |
| Critical recall | 25.0% | 25.0% | 25.0% |
| Escalation recall | 0.0% | 0.0% | 0.0% |
| Ambiguous messages routed to review | 0 of 4 | 0 of 4 | 0 of 4 |

## Database scenarios

| Measure | unique | ambiguous | conflicting | unmatched | unique_no_reference |
| --- | --- | --- | --- | --- | --- |
| Intent accuracy | 40.8% | 39.4% | 40.8% | 39.4% | 39.4% |
| Intent macro F1 | 0.354 | 0.345 | 0.354 | 0.345 | 0.345 |
| Department routing accuracy | 60.6% | 60.6% | 60.6% | 60.6% | 60.6% |
| Incorrect New Booking (all) | 11 | 13 | 11 | 13 | 13 |
| Incorrect New Booking (messages referring to a load) | 11 of 33 | 13 of 33 | 11 of 33 | 13 of 33 | 13 of 33 |
| Load links: correct / all links | 17 / 17 | 0 / 0 | 0 / 17 | 0 / 0 | 0 / 0 |
| Load-link precision | 100.0% | 0.0% | 0.0% | 0.0% | 0.0% |
| Load-link recall | 51.5% | 0.0% | 0.0% | 0.0% | 0.0% |
| Links needing customer confirmation | 17 | 0 | 17 | 0 | 0 |
| Authorized links | 0 | 0 | 0 | 0 | 0 |
| Verified customer identification precision / recall | 0.0% / 0.0% | 0.0% / 0.0% | 0.0% / 0.0% | 0.0% / 0.0% | 0.0% / 0.0% |
| Abstention (no link where none is correct) | 0 of 0 | 33 of 33 | 16 of 33 | 33 of 33 | 0 of 0 |

## Classification-stage match outcomes

| Condition | Outcomes (count) |
| --- | --- |
| offline | conflicting_identifiers (1), insufficient_evidence (33), lookup_unavailable (37) |
| controlled | no_match (38), unique_match (33) |
| database:unique | conflicting_identifiers (14), insufficient_evidence (33), no_match (3), unresolved_customer (1), unverified_customer (20) |
| database:ambiguous | ambiguous (20), conflicting_identifiers (14), insufficient_evidence (33), no_match (3), unresolved_customer (1) |
| database:conflicting | conflicting_identifiers (14), insufficient_evidence (33), no_match (3), unresolved_customer (1), unverified_customer (20) |
| database:unmatched | conflicting_identifiers (1), insufficient_evidence (33), no_match (36), unresolved_customer (1) |
| database:unique_no_reference | conflicting_identifiers (31), insufficient_evidence (33), no_match (3), unresolved_customer (1), unverified_customer (3) |

## Routing state of the final link

| Condition | State:reason (count) |
| --- | --- |
| offline | blocked:lookup_unavailable (71) |
| controlled | blocked:lookup_unavailable (71) |
| database:unique | needs_confirmation:customer_unconfirmed (17), none:- (54) |
| database:ambiguous | none:- (71) |
| database:conflicting | needs_confirmation:customer_unconfirmed (17), none:- (54) |
| database:unmatched | none:- (71) |
| database:unique_no_reference | none:- (71) |

## By language

| Language | offline intent acc. / macro F1 / routing | controlled intent acc. / macro F1 / routing | database:unique intent acc. / macro F1 / routing |
| --- | --- | --- | --- |
| en (26) | 50.0% / 0.377 / 69.2% | 53.8% / 0.414 / 69.2% | 53.8% / 0.412 / 69.2% |
| es (23) | 26.1% / 0.142 / 52.2% | 30.4% / 0.180 / 52.2% | 26.1% / 0.142 / 52.2% |
| mixed (22) | 40.9% / 0.378 / 59.1% | 40.9% / 0.378 / 59.1% | 40.9% / 0.378 / 59.1% |

## Per-intent recall

| Intent | offline | controlled | database:unique |
| --- | --- | --- | --- |
| `appointment_change` | 0.500 | 0.750 | 0.500 |
| `billing_dispute` | 0.000 | 0.000 | 0.000 |
| `booking_update` | 0.333 | 0.667 | 0.667 |
| `business_correspondence` | 0.667 | 0.667 | 0.667 |
| `cancellation` | 0.500 | 0.500 | 0.500 |
| `complaint` | 0.000 | 0.000 | 0.000 |
| `document_request` | 0.000 | 0.000 | 0.000 |
| `driver_issue` | 0.250 | 0.250 | 0.250 |
| `general_request` | 1.000 | 1.000 | 1.000 |
| `invoice` | 0.400 | 0.400 | 0.400 |
| `missing_information` | 0.000 | 0.000 | 0.000 |
| `new_booking` | 1.000 | 1.000 | 1.000 |
| `no_action` | 0.333 | 0.333 | 0.333 |
| `payment_inquiry` | 0.000 | 0.000 | 0.000 |
| `port_issue` | 0.333 | 0.333 | 0.333 |
| `quote_request` | 1.000 | 1.000 | 1.000 |
| `service_inquiry` | 0.000 | 0.000 | 0.000 |
| `spam` | 0.667 | 0.667 | 0.667 |
| `status_request` | 0.000 | 0.000 | 0.000 |

## Prediction transitions from offline

| Comparison | Intent | Department |
| --- | --- | --- |
| offline->controlled | changed, still wrong 3, fixed 2, unchanged correct 28, unchanged wrong 38 | unchanged correct 43, unchanged wrong 28 |
| offline->database:unique | changed, still wrong 1, fixed 1, unchanged correct 28, unchanged wrong 41 | unchanged correct 43, unchanged wrong 28 |

### Messages whose intent or link changes

| Message | Labelled intent | offline | controlled | database:unique | Final link (expected) |
| --- | --- | --- | --- | --- | --- |
| `ambiguous-03` | general_request | general_request | general_request | general_request | 1001 (1001) |
| `appointment_change-es` | appointment_change | new_booking | appointment_change | new_booking | - (1001) |
| `appointment_change-mixed` | appointment_change | booking_update | booking_update | booking_update | 1001 (1001) |
| `booking_update-en` | booking_update | new_booking | booking_update | booking_update | 1001 (1001) |
| `booking_update-es` | booking_update | new_booking | new_booking | new_booking | 1001 (1001) |
| `booking_update-mixed` | booking_update | booking_update | booking_update | booking_update | 1001 (1001) |
| `cancellation-en` | cancellation | new_booking | booking_update | booking_update | 1001 (1001) |
| `cancellation-es` | cancellation | new_booking | new_booking | new_booking | 1001 (1001) |
| `cancellation-mixed` | cancellation | cancellation | cancellation | cancellation | 1001 (1001) |
| `critical-01` | status_request | driver_issue | driver_issue | driver_issue | 1001 (1001) |
| `document_request-en` | document_request | new_booking | new_booking | new_booking | 1001 (1001) |
| `driver_issue-en` | driver_issue | new_booking | booking_update | new_booking | - (1001) |
| `driver_issue-mixed` | driver_issue | driver_issue | driver_issue | driver_issue | 1001 (1001) |
| `invoice-en` | invoice | invoice | invoice | invoice | 1001 (1001) |
| `missing_information-en` | missing_information | booking_update | booking_update | booking_update | 1001 (1001) |
| `missing_information-es` | missing_information | new_booking | new_booking | new_booking | 1001 (1001) |
| `missing_information-mixed` | missing_information | booking_update | booking_update | booking_update | 1001 (1001) |
| `multi-03` | cancellation | cancellation | cancellation | cancellation | 1001 (1001) |
| `port_issue-es` | port_issue | new_booking | appointment_change | new_booking | - (1001) |
| `status_request-mixed` | status_request | booking_update | booking_update | booking_update | 1001 (1001) |

Every message's predictions under every condition are in `results.json`.

## Conventions

- Synthetic data only. The conditions differ only in load and customer context; messages, labels and the pipeline are identical.
- offline: EI-EVAL-01A semantics, every lookup blocked. controlled: offline, but the classification-stage load matcher returns the message's correct load (or no match); the later customer-authority step still runs offline. database:<scenario>: the unmodified pipeline against a disposable PostgreSQL database seeded for each message (see the seed context).
- Expected load: the message's referenced load in the unique and unique_no_reference scenarios (and for offline and controlled); no load in ambiguous, conflicting and unmatched.
- Final load: the load the work item ends up linked to. A link with routing state needs_confirmation is for dispatcher review; only authorized means the command guard would accept a change now.
- Customer identification: only a verified customer (an explicit customer label) counts, compared with the sender's customer in the seed context. Weak, sender-derived candidates are counted, not graded: the pipeline itself does not treat them as identification.
- Load-link precision: correct links / all links. Recall: correct links / messages with an expected load. Abstention: messages with seeded but non-matching loads that end with no link.
- Observations only. Causes are discussed, as hypotheses, in docs/email_intelligence/analysis/.
