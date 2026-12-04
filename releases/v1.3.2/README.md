# v1.3.2 - WP02 durable command identity, delivery and combined failure evidence

This corrective release publishes the WP02 evidence: retained-session idempotency, versioned delivery
metadata, the combined F03/F07 lost-reply plus exact-sink-boundary run, the F08 missing-limit case and
the verifier negative controls. Earlier tags are unchanged.

## Retained-session command identity

- one `journal_command_identity` row per `(book, client, command)` across all retained sessions, written in the same transaction as the command/receipt/events/outbox; duplicate AFTER restart returns the original business receipt and `retry=true`, a key reused in another session returns `CONFLICT` with no state movement, another client may reuse the textual key;
- legacy migration inventories cross-session collisions before enforcing the identity; the executed report is PASS (`commands=52`, `identity_keys=1`, `legacy_collision_keys=0`, `migration_marker=True`).

## Combined F03/F07 (single fresh dataset and run id)

| Observation | Result |
| --- | --- |
| Post-commit/pre-reply barrier | lost reply witnessed before the active process stopped |
| Retry after promotion | `DUPLICATE`, original order `fx1/3`, executions `fx1/3/1`,`fx1/3/2`, delivery served_by/epoch preserved |
| Fills / remaining | two unique fills, S2 retains 400 lots |
| Raw deliveries | three (F2 republished at a new offset) |
| Turnover / utilization / alerts | **USD 66,000 / 8,250 bps / one 80% warning / zero 100%** |
| F07 sink boundary | connector paused; while paused the repeated delivery was produced and the boundary held: ClickHouse raw rows 2 -> 2; source offsets and consumer position recorded |
| Restart/resume | connector RUNNING; physical raw rows 3, unique canonical 2; consumer position advanced |
| Independent verifiers | core PASS, analytics PASS |

## F08 missing/invalid buyer limit at a live cut

| Observation | Result |
| --- | --- |
| Trade without limit | committed, buy `fx1/3` ACCEPTED |
| Data quality | 1 MISSING_LIMIT rows; 0 limit alerts |
| Verdict | analytics incomplete/FAIL, core journal PASS |
| Restore + replay | turnover USD 66,000, utilization 8,250 bps, one 80% alert, replay analytics PASS |
| Schema compatibility | schema-registry versions unchanged before/after |

## Verifier negative controls

Clean baseline PASS; expected turnover USD 33,000 and USD 99,000, swapped sellers, and the verifier's own swap_sellers/double_count corruptions are all rejected with exit 1 and the relevant checks failing.

## Evidence

- `resilient-core-trading-v1.3.2-evidence.zip` - combined F03/F07 run (barrier markers, receipts, boundary evidence, projection, verifier verdicts), F08 run, identity report, negative-control verdicts and this note.
- committed compact example: `evidence/examples/v1.3.2/`.

## Reproduction

```bash
make wp02-faults
make wp02-f08
make wp02-negative-controls
make identity-report
```
