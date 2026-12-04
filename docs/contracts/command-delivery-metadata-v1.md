# Command delivery metadata v1

Business outcome and delivery facts are separate contracts. The durable receipt keeps the original
business fields (`outcome`, `order_id`, `executed_lots`, `remaining_lots`, `cancelled_lots`,
`execution_ids`, `reason`, `request_digest`) and never changes them for a retry. Retry and
serving-node facts are published as a versioned `DeliveryMetadata` block:

| Field | Meaning |
| --- | --- |
| `version` | `1` for this contract; future fields are additive |
| `served_by` | engine owner that durably committed the command (original owner for a duplicate) |
| `epoch` | fence epoch of that commit |
| `retry` | true when the response is a retry of an already committed command |
| `duplicate_delivery` | true when the response resolved a duplicate instead of a new effect |

Compatibility: the stable receipt fields and the top-level scalar `served_by` / `epoch` remain in
place for existing clients; the `delivery` message is additive. A client that ignores it still sees
the original business outcome and stable identifiers. A retry after commit, restart or promotion
returns the original business receipt with `retry=true` and the original `served_by`/`epoch`; a
conflict of a reused key returns `CONFLICT` with `existing_session_id`/`existing_command_seq` and no
new effect.
