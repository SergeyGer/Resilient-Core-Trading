# Runbook: Lost client reply

**Applies to:** v0.1 for the read-only diagnostics, v0.2 and later for the gateway retry path.

A trade committed and the client received no reply. The client must not create a new order.

## Signal(s)

- The client reports `DEADLINE_EXCEEDED` or `UNAVAILABLE`, or no response at all, while the
  operator view shows the order as filled.
- The ambiguous-request counter is greater than zero for the client.
- A retry is attempted and the client asks whether to use a new command ID.
- The run verdict is BLOCKED because a client intent has no terminal observation.

## Read-only diagnostics

`JOURNAL_DSN` is the journal connection of the active profile. The engine reads `JOURNAL_URL`,
`JOURNAL_USER` and `JOURNAL_PASSWORD`; the core profile defaults to the loopback journal on port
55432, database `resilient`. `ENGINE` is the built engine jar.

```bash
export JOURNAL_DSN="postgresql://${JOURNAL_USER:-resilient}@127.0.0.1:55432/resilient"
export PGPASSWORD="${JOURNAL_PASSWORD:-resilient-local}"   # synthetic local credential
ENGINE="java -jar services/engine/target/resilient-engine.jar"

# 1. Was there a durable receipt for this exact client and command ID?
psql "$JOURNAL_DSN" -c "
  SELECT command_seq,
         receipt->>'outcome'       AS outcome,
         receipt->>'order_id'      AS order_id,
         receipt->>'executed_lots' AS executed_lots,
         receipt->>'remaining_lots' AS remaining_lots,
         receipt->'execution_ids'  AS execution_ids
  FROM journal_command
  WHERE client_id = 'B' AND command_id = 'buy-0001';"

# 2. Who owns the book, and at which epoch and sequence?
psql "$JOURNAL_DSN" -c "
  SELECT owner, epoch, lease_expiry, last_sequence, last_book_hash
  FROM journal_book
  WHERE book_id = 'EURUSD' AND session_id = 'fx1';"

# 3. What did the command record, in order?
psql "$JOURNAL_DSN" -c "
  SELECT event_index, event_id, event_type, payload
  FROM journal_event
  WHERE book_id = 'EURUSD' AND session_id = 'fx1' AND command_seq = 3
  ORDER BY event_index;"

# 4. The order as committed storage reports it.
$ENGINE get-order --client B --order-id fx1/3 --book EURUSD --session fx1

# 5. Verify the run and read the verdict code.
make verify RUN_ID=<run-id>; echo "exit=$?"
```

Exit code `0` is PASS, `1` is FAIL, `2` is BLOCKED. An absent receipt at read time does not mean
the command failed; it means the read happened before the commit became visible.

## Supported recovery action

1. Do **not** submit a new command ID. A new ID is a new order.
2. Retry the identical command, with the same `client_id` and `command_id`, through the gateway or
   with `$ENGINE place` using the original arguments. The browser adapter preserves the exact
   command ID on its retry button; a CLI retry must do the same.
3. If the receipt exists, the retry returns the stored receipt including the original ordered
   execution IDs. If the receipt does not exist and the original attempt is confirmed not
   committed, the identical retry is the first execution and is safe.
4. If the writer changed, let the gateway retry discovery with its bounded backoff and the same
   command ID. Do not point a client at an old epoch manually.

Do not delete or edit journal rows, and do not issue a compensating order to "fix" the position.

## Proof that recovery succeeded

- Exactly one receipt exists for `(B, buy-0001)`, with `outcome` `ACCEPTED` or `DUPLICATE`, order
  `fx1/3` and `execution_ids` `["fx1/3/1", "fx1/3/2"]`.
- The journal holds one buy order for the session, at 600 executed lots and `FILLED` status, and
  no additional order for the client.
- The two executions still sum to 6,600,000 cents; S2 still shows 400 open lots.
- The export's `state.json` hashes to the same value as `book_hash.txt`, and the verifier returns
  0 over the export, with a complete reconciliation.

## Escalation and rollback

- If the retry returns a different order ID, a different execution ID or an
  `IDEMPOTENCY_CONFLICT` for the same payload, stop. That is an identity failure, not a client
  problem: preserve the run directory, the client trace and the receipt row, and escalate.
- There is no rollback of a committed receipt. If a demo must start over, use a new namespace
  (`engine reset` on an identified demo namespace) and leave the evidence in place.
