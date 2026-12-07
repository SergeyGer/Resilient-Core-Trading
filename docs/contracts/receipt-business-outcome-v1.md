# Receipt business outcome contract v1

Status: additive to the command-receipt contract introduced in v1.0. No published Protobuf field number
or legacy JSON field changes meaning.

## Problem

A client retry and a `GetCommand` lookup must expose the original business decision of a command. In the
older receipt contract the duplicate paths replaced the stored `outcome` with `DUPLICATE`, so a retry saw
only delivery facts and could not tell whether the command had been accepted or rejected. The business
decision is now persisted next to the legacy outcome and is independent of how a response was delivered.

## Fields

| Field | Values | Meaning |
| --- | --- | --- |
| `outcome` (legacy) | `ACCEPTED`, `REJECTED`, `DUPLICATE`, `CONFLICT` | Legacy response outcome. Existing clients keep their documented behaviour: a retry still sees `DUPLICATE`. |
| `business_outcome` | `ACCEPTED`, `REJECTED`, `UNKNOWN` | The durable business decision for this command identity. Populated on the initial reply, every duplicate path, `GetCommand` and the operator view. |
| `business_outcome_unknown_reason` | reason string | Present only when `business_outcome` is `UNKNOWN`; names the ambiguity instead of guessing. |
| `delivery` | versioned block | Delivery facts, independent of the business decision. |

### Delivery block v1

| Field | Meaning |
| --- | --- |
| `version` | Delivery metadata version; currently `1`. |
| `served_by` / `epoch` | Original commit owner and epoch. Meaning retained from the earlier contract. |
| `retry` | The response was produced for a client retry of a previously committed command. |
| `duplicate_delivery` | This response is a duplicate delivery (stored or concurrent in-batch). |
| `response_served_by` / `response_epoch` | Node and epoch that served this response when known. Separate from the original commit facts. |

The top-level `served_by` and `epoch` fields keep their earlier meaning (original commit facts); the
response node is exposed only through the separately named delivery fields.

## Compatibility

- **Existing clients** decode the response with unchanged field numbers and still read `outcome`; a retry
  continues to show `DUPLICATE` and existing duplicate indicators are unchanged.
- **New clients** read `business_outcome` and the delivery block. A missing or unknown business outcome is
  surfaced explicitly; a client must not infer acceptance from quantities or absence of fills.
- **Older servers** do not send `business_outcome`; the new client reports it as unknown/unspecified rather
  than defaulting to accepted or rejected.
- **Conflict responses** keep legacy `outcome=CONFLICT` and carry `business_outcome=UNKNOWN` with
  `business_outcome_unknown_reason=IDEMPOTENCY_CONFLICT` because no new business decision was made.

## Persistence and historical rows

- The durable receipt written in the same transaction as the command effects contains the business
  decision, order ID, sequence, digest, reason, quantities and ordered execution IDs.
- The `receipt-business-outcome-v1` migration backfills unambiguous historical rows whose legacy outcome is
  `ACCEPTED` or `REJECTED`; it is idempotent and recorded in `journal_migration`.
- A historical row that cannot be classified (for example a stored `DUPLICATE` or a missing outcome) is not
  guessed: reads return `business_outcome=UNKNOWN` with
  `business_outcome_unknown_reason=LEGACY_RECEIPT_WITHOUT_BUSINESS_DECISION`.

## Examples

Accepted retry:

```json
{
  "outcome": "DUPLICATE",
  "business_outcome": "ACCEPTED",
  "order_id": "fx1/3",
  "execution_ids": ["fx1/3/1", "fx1/3/2"],
  "delivery": {
    "version": 1,
    "served_by": "engine-a",
    "epoch": 3,
    "retry": true,
    "duplicate_delivery": true,
    "response_served_by": "engine-a",
    "response_epoch": 3
  }
}
```

Rejected retry keeps `business_outcome=REJECTED` and the original `reason`. The Protobuf contract adds
`business_outcome` (field 17), `business_outcome_unknown_reason` (field 18) and the delivery fields
`response_served_by` (6) / `response_epoch` (7).
