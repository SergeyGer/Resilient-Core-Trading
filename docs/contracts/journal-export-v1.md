# Journal export contract v1

The engine exports an immutable run directory (`export` subcommand). The Python verifier and
the operator console read this contract, not the engine source. The export is the independent
evidence of record for a run.

## Directory layout

| File | Content |
| --- | --- |
| `manifest.json` | Run identity, configuration, final position and book hash |
| `book_position.json` | Owner, epoch, lease expiry, last committed sequence, last book hash |
| `receipts.jsonl` | One JSON receipt per processed command, in command sequence order |
| `events.jsonl` | One JSON order event per line, in `(command_seq, event_index)` order |
| `commands.jsonl` | One JSON command record per committed command, in sequence order |
| `state.json` | Final canonical book document (see `canonical-book-v1.md`) |
| `book_hash.txt` | SHA-256 of the canonical book document, hex, no newline |
| `snapshots.jsonl` | Snapshot metadata: sequence, checksum and expected canonical hash |
| `timings.json` | Wall-clock measurements captured by the engine (monotonic clock) |

All JSON is UTF-8 with LF line endings. Integer fields are JSON numbers. No timestamps are
included in business payloads; `committed_at` is recorded separately as an engine timestamp.

## `manifest.json`

```json
{
  "export_schema_version": 1,
  "book_id": "EURUSD",
  "session_id": "fx1",
  "engine_version": "0.1.0",
  "git_sha": "<40-hex or 'unknown'>",
  "fixture_id": "two-fill",
  "last_sequence": 3,
  "book_hash": "<64-hex sha256>",
  "command_count": 3,
  "event_count": 8,
  "receipt_count": 3,
  "snapshot_count": 2,
  "first_command_seq": 1,
  "last_command_seq": 3
}
```

## `receipts.jsonl`

One line per command that reached durable storage:

```json
{
  "schema_version": 1,
  "command_seq": 3,
  "operation": "PlaceLimit",
  "client_id": "B",
  "command_id": "buy-0001",
  "book_id": "EURUSD",
  "session_id": "fx1",
  "outcome": "ACCEPTED",
  "order_id": "fx1/3",
  "executed_lots": 600,
  "remaining_lots": 0,
  "execution_ids": ["fx1/3/1", "fx1/3/2"],
  "reason": null,
  "request_digest": "<64-hex sha256>"
}
```

`outcome` values:

| Outcome | Meaning |
| --- | --- |
| `ACCEPTED` | New command committed and applied |
| `DUPLICATE` | Same client + command ID and same payload; the stored original receipt is returned (identical to the original up to `outcome`) |
| `REJECTED` | Business rejection committed with a stable reason; no order state change unless the reason says otherwise |
| `CONFLICT` | Same client + command ID with a different canonical payload; no state change |

Stable `reason` values for v0.1: `SELF_MATCH`, `INVALID_PRICE_TICKS`, `INVALID_QUANTITY_LOTS`,
`INVALID_SIDE`, `OUT_OF_RANGE`, `UNKNOWN_ORDER`, `NOT_ORDER_OWNER`, `ORDER_NOT_OPEN`,
`IDEMPOTENCY_CONFLICT`.

A cancel receipt uses `cancelled_lots` and no `execution_ids` entries for prior fills
(`execution_ids` is `[]`; prior fills remain in the journal and are read through `GetOrder`).

## `events.jsonl`

Every event carries the journal identity required by the specification:

```json
{
  "schema_version": 1,
  "book_id": "EURUSD",
  "session_id": "fx1",
  "command_seq": 3,
  "event_index": 4,
  "event_id": "fx1/3/4",
  "event_type": "TradeExecuted",
  "payload": { "...": "event-specific" }
}
```

`event_id` is `session_id + "/" + command_seq + "/" + event_index`, with `event_index` starting
at 1 for each command. Event types and payload fields:

| `event_type` | Payload fields |
| --- | --- |
| `OrderAccepted` | `order_id`, `account`, `side`, `price_ticks`, `quantity_lots`, `client_id`, `command_id` |
| `TradeExecuted` | `execution_id`, `order_id` (taker), `maker_order_id`, `buyer`, `seller`, `price_ticks`, `quantity_lots`, `fill_ordinal` |
| `OrderCancelled` | `order_id`, `account`, `reason`, `cancelled_lots` |
| `OrderRejected` | `order_id` (nullable), `account`, `reason`, `operation` |

`OrderRejected` is used for committed business rejections of a cancel or a placement that
already reached a terminal state. A reject at the API boundary before the journal (invalid
principal, malformed field) is not a journal event.

## `commands.jsonl`

```json
{
  "command_seq": 2,
  "operation": "PlaceLimit",
  "client_id": "S2",
  "command_id": "sell-s2-0001",
  "request_digest": "<64-hex sha256>",
  "canonical_request": {"...": "validated domain fields, dictionary-key sorted"}
}
```

## `state.json`

The final canonical book document defined in `canonical-book-v1.md`.

## Snapshot metadata (`snapshots.jsonl`)

```json
{"snapshot_seq": 2, "checksum": "<64-hex sha256 of payload>", "canonical_hash": "<64-hex sha256 of canonical book>", "order_count": 2}
```

## Clock rules

Engine timings use `System.nanoTime()` for same-process intervals. Cross-process evidence uses
host wall-clock timestamps with a recorded skew bound in `manifest.json` when the driver
measures a fault. `committed_at` values are evidence metadata, never business inputs.
